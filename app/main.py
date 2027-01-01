"""FastAPI app: REST API, payment return/cancel handlers and the web UI.

One server runs two stores (app/stores.py): every path works under /us (the US store) and
/in (the Indian store); without a prefix it means DEFAULT_STORE, and / opens that store.
"""
from __future__ import annotations

import hmac
import html as htmllib
import json
import logging
import mimetypes
import os
import re
import uuid
from contextlib import asynccontextmanager, suppress
from contextvars import ContextVar
from decimal import Decimal
from functools import partial
from hashlib import sha256
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from . import attacks
from .agent import ShoppingAgent
from .cleanup_job import CleanupJob
from .config import settings
from .container import close_all, get_gateway
from .crypto import SignatureError, b64url_decode
from .demo_agent import SCRIPTS, ScriptedClient
from .gateway import MandateNotActive
from .keystore import KeystoreError
from .models import DEFAULT_BLOCKED_CATEGORIES, Constraints
from .money import money_text
from .rails import MockRail, PaymentError, RazorpayRail, SandboxPayPal, default_rail
from .rails.razorpay import paise
from .stores import current_store, default_store, reset_store, split_path, stores, use_store

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"

@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Open the keys now: a missing or wrong MANDATE_KEK stops the server at start-up with a clear
    # message, instead of every request failing later.
    try:
        for code in stores():
            get_gateway(code)
    except KeystoreError as exc:
        log.error("Cannot start: %s", exc)
        raise
    # Serverless (Vercel) has no long-lived process to run a background thread in.
    interval = 0 if os.getenv("VERCEL") else settings.cleanup_interval_seconds
    jobs = [CleanupJob(partial(get_gateway, code), interval) for code in stores()]
    for job in jobs:
        job.start()
    try:
        yield
    finally:
        for job in jobs:
            job.stop()
        close_all()


class StoreRouting:
    """Picks the store from the path: /in/api/state runs /api/state in the Indian store.

    Paths without a store prefix use the default store. / and a bare /us or /in redirect to
    the store's page with a trailing slash, so the web app's relative URLs stay in its store.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        code, path = split_path(scope["path"])
        if path in ("", "/") and not (code and scope["path"].endswith("/")):
            query = scope.get("query_string", b"").decode("latin-1")
            target = f"/{code or default_store().code}/" + (f"?{query}" if query else "")
            await RedirectResponse(target, status_code=307)(scope, receive, send)
            return
        if code:
            scope = {**scope, "path": path, "raw_path": path.encode("utf-8")}
        token = use_store(code)
        try:
            await self.app(scope, receive, send)
        finally:
            reset_store(token)


VISITOR_COOKIE = "mandate_visitor"
_VISITOR_ID = re.compile(r"[0-9a-f]{32}")
_visitor: ContextVar[str | None] = ContextVar("mandate_visitor", default=None)


def _visitor_cookie(visitor_id: str) -> str:
    """A year-long, script-proof cookie naming the browser's private sandbox."""
    secure = "; Secure" if settings.public_base_url.startswith("https://") else ""
    return f"{VISITOR_COOKIE}={visitor_id}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Lax{secure}"


class VisitorSandbox:
    """With VISITOR_SANDBOXES on, each browser is its own demo user: a random id in a cookie,
    handed out on its first request. The id is only a name; nothing is stored until the
    visitor signs a mandate (MandateGateway.signer_for). 128 random bits can't be guessed."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or not settings.visitor_sandboxes or scope["path"].startswith("/static/"):
            await self.app(scope, receive, send)
            return
        visitor_id, minted = _cookie_visitor(scope), False
        if visitor_id is None:
            visitor_id, minted = uuid.uuid4().hex, True

        async def send_with_cookie(message) -> None:
            if minted and message["type"] == "http.response.start":
                message = {**message, "headers": [*message.get("headers", []), (b"set-cookie", _visitor_cookie(visitor_id).encode())]}
            await send(message)

        token = _visitor.set(visitor_id)
        try:
            await self.app(scope, receive, send_with_cookie)
        finally:
            _visitor.reset(token)


def _cookie_visitor(scope) -> str | None:
    for name, value in scope.get("headers", []):
        if name == b"cookie":
            for part in value.decode("latin-1").split(";"):
                key, _, val = part.strip().partition("=")
                if key == VISITOR_COOKIE and _VISITOR_ID.fullmatch(val):
                    return val
    return None


app = FastAPI(title="Mandate", version="0.1.0", lifespan=lifespan,
              description="A signed spending mandate that keeps AI shopping agents inside the limits a user set, "
                          "enforced before any payment provider (UPI, card, PayPal) is called.")
# The web app is native ES modules, which browsers refuse to run unless served as JavaScript;
# some Windows machines map .js to text/plain in the registry, which mimetypes would pick up.
mimetypes.add_type("text/javascript", ".js")
app.mount("/static", StaticFiles(directory=STATIC), name="static")
app.add_middleware(VisitorSandbox)
app.add_middleware(StoreRouting)


# ----------------------------------------------------------------------------- schemas
class MandateIn(BaseModel):
    description: str = Field(min_length=3, max_length=300)
    per_txn_max: Decimal = Field(gt=0)
    total_max: Decimal = Field(gt=0)
    step_up_above: Decimal = Field(ge=0)
    allowed_categories: list[str] = Field(default_factory=list)
    max_quantity_per_item: int = Field(default=5, ge=1, le=100)
    valid_days: int = Field(default=30, ge=1, le=365)
    budget_period: Literal["once", "week", "month"] = "once"
    # How purchases are paid ("upi", "paypal"). Empty: the server's first rail for its currency;
    # when changing limits, the mandate keeps the rail it had.
    payment_rail: str | None = Field(default=None, max_length=32)
    # The optional rules; empty means no limit. Shops are the catalogue's merchant ids.
    allowed_merchants: list[str] = Field(default_factory=list, max_length=50)
    max_purchases_per_day: int | None = Field(default=None, ge=1, le=100)
    max_spend_per_day: Decimal | None = Field(default=None, gt=0)
    category_caps: dict[str, Decimal] = Field(default_factory=dict, max_length=50)
    pause_after_blocks: int | None = Field(default=None, ge=1, le=100)


class AgentIn(BaseModel):
    mandate_id: str
    task: str = Field(min_length=3, max_length=1000)
    hardened: bool | None = None


class DemoIn(BaseModel):
    mandate_id: str
    script: str = "fooled_by_gift_card"


class PurchaseIn(BaseModel):
    mandate_id: str
    product_id: str
    quantity: int = Field(default=1, ge=1)


# ----------------------------------------------------------------------------- who is asking
def current_user() -> str:
    """The signed-in user's id. Until accounts exist that is the demo user, and only in demo
    mode; without it nobody is signed in. With VISITOR_SANDBOXES each browser is a user of
    its own instead, named by its private id."""
    if not settings.demo_mode:
        raise HTTPException(401, "Sign-in is not available yet. Run with DEMO_MODE=1.")
    if settings.visitor_sandboxes:
        visitor_id = _visitor.get()
        if visitor_id is None:  # pragma: no cover - the middleware always sets one
            raise HTTPException(401, "No demo session: reload the page.")
        return f"v_{visitor_id}"
    return get_gateway().user_id


def optional_user() -> str | None:
    """The signed-in user, or None where nobody can sign in (the config still loads)."""
    try:
        return current_user()
    except HTTPException:
        return None


def _own_mandate(user_id: str, mandate_id: str) -> dict:
    """The mandate, if `user_id` owns it. Someone else's looks exactly like a missing one."""
    row = get_gateway().ledger.get_mandate(mandate_id)
    if not row or row["user_id"] != user_id:
        raise HTTPException(404, "Mandate not found")
    return row


def _own_order(user_id: str, order_id: str) -> dict:
    gw = get_gateway()
    order = gw.ledger.get_order(order_id)
    mandate = gw.ledger.get_mandate(order["mandate_id"]) if order else None
    if not order or not mandate or mandate["user_id"] != user_id:
        raise HTTPException(404, "Order not found")
    return order


# ----------------------------------------------------------------------------- helpers
def _cart_summary(cart_jws: str) -> dict:
    payload = json.loads(b64url_decode(cart_jws.split(".")[1]))
    item = payload["items"][0]
    return {"product": item["name"], "product_id": item["product_id"], "quantity": item["quantity"],
            "category": item["category"], "merchant_id": item["merchant_id"]}


def _order_view(o: dict) -> dict:
    return {
        "order_id": o["provider_order_id"],
        "rail": o["rail"],
        "payment_mandate_id": o["payment_mandate_id"],
        "mandate_id": o["mandate_id"],
        "amount": o["amount"],
        "currency": o["currency"],
        "status": o["status"],
        "step_up": bool(o["step_up"]),
        "approve_url": o["approve_url"] if o["status"] == "awaiting_approval" else None,
        "capture_id": o["capture_id"],
        "created_at": o["created_at"],
        **_cart_summary(o["cart_jws"]),
    }


# ----------------------------------------------------------------------------- UI
@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/healthz", include_in_schema=False)
def healthz() -> dict:
    return {"ok": True}


@app.get("/api/cron/cleanup", include_in_schema=False)
def cron_cleanup(request: Request) -> dict:
    """The clean-up job for hosts without a long-running process (Vercel Cron calls this).

    Every store: expire orders nobody approved, settle unclear payments with the provider,
    prune old nonces. Vercel sends "Authorization: Bearer $CRON_SECRET"; without CRON_SECRET
    set, every call is refused.
    """
    expected = f"Bearer {settings.cron_secret}"
    given = request.headers.get("authorization", "")
    if not settings.cron_secret or not hmac.compare_digest(given.encode(), expected.encode()):
        raise HTTPException(403, "Not allowed")
    return {code: get_gateway(code).cleanup() for code in stores()}


# ----------------------------------------------------------------------------- API
@app.get("/api/config")
def config(user_id: str | None = Depends(optional_user)) -> dict:
    gw = get_gateway()
    store = current_store()
    return {
        "store": {"code": store.code, "name": store.name},
        "stores": [{"code": st.code, "name": st.name, "currency": st.currency, "url": f"{st.prefix}/"} for st in stores().values()],
        "rails": [{"name": name, "label": r.label, "mode": r.mode, "currencies": list(r.currencies)} for name, r in gw.rails.items()],
        "default_rail": default_rail(gw.rails, store.currency),
        "vault_enabled": gw.vault_enabled,
        "agent_ready": bool(settings.anthropic_api_key),
        "model": settings.anthropic_model,
        "currency": store.currency,
        "merchants": [{"id": m["id"], "name": m["name"]} for m in gw.catalog.merchants.values()],
        "timezone": store.timezone,
        "suggested_limits": dict(zip(("total_max", "per_txn_max", "step_up_above"), store.suggested_limits, strict=True)),
        "demo_mode": settings.demo_mode,
        "private_sandbox": settings.visitor_sandboxes,
        # a visitor's key is made when they sign their first mandate: until then there is none to show
        "identities": {"user": gw.ledger.key_of(user_id) if user_id and user_id != gw.user_id else gw.user.did,
                       "agent": gw.agent.did, "merchant": gw.merchant.identity.did},
        "categories": sorted({p["category"] for p in gw.catalog.products.values()}),
        "approval_timeout_minutes": gw.approval_timeout.total_seconds() / 60,
    }


@app.get("/api/state")
def state(user_id: str = Depends(current_user)) -> dict:
    gw = get_gateway()
    mandates = []
    for row in gw.ledger.list_mandates(user_id):
        try:
            intent, _ = gw.load_intent(row["id"])
        except Exception:  # noqa: BLE001  (e.g. signed by a key that was revoked since)
            continue
        mandates.append({
            "id": intent.id,
            "description": intent.description,
            "constraints": intent.constraints.model_dump(mode="json"),
            "valid_from": intent.valid_from.isoformat(),
            "valid_until": intent.valid_until.isoformat(),
            "issuer": intent.issuer,
            "agent": intent.agent,
            "supersedes": intent.supersedes,
            "version": len(gw.lineage(intent.id)),
            "budget": gw.budget(intent.id),
        })
    visible: set[str] = {str(m["id"]) for m in mandates}
    orders = [_order_view(o) for o in gw.ledger.list_orders(user_id=user_id) if o["mandate_id"] in visible and o["provider_order_id"]]
    events = [e for e in gw.ledger.events(user_id=user_id, limit=80) if e["mandate_id"] in visible]
    return {"mandates": mandates, "orders": orders, "denials": _denials(gw, user_id, visible),
            "events": events[:40], "chain": gw.ledger.verify_chain()}


def _denials(gw, user_id: str, visible: set[str], limit: int = 100) -> list[dict]:
    """Blocked purchase attempts on the user's own mandates, newest first."""
    out = []
    for e in gw.ledger.events(user_id=user_id, type_="purchase.denied", limit=limit):
        if e["mandate_id"] not in visible:
            continue
        p = e["payload"]
        cart = p.get("cart") or {}
        item = (cart.get("items") or [{}])[0]
        product_id = item.get("product_id") or p.get("product_id")
        product = gw.catalog.products.get(product_id or "", {})
        quantity = item.get("quantity") or p.get("quantity") or 1
        amount = cart.get("total") or (str((Decimal(product["price"]) * int(quantity)).quantize(Decimal("0.01"))) if product else None)
        decision = p.get("decision") or {"reasons": [p.get("reason", "")], "rules": [p.get("rule", "")]}
        out.append({
            "seq": e["seq"],
            "ts": e["ts"],
            "mandate_id": e["mandate_id"],
            "product_id": product_id,
            "product": item.get("name") or product.get("name") or product_id,
            "quantity": quantity,
            "amount": amount,
            "reasons": decision.get("reasons", []),
            "rules": decision.get("rules", []),
        })
        if len(out) >= limit:
            break
    return out


def _constraints(body: MandateIn, keep_rail: str | None = None) -> Constraints:
    gw = get_gateway()
    currency = current_store().currency
    rail = body.payment_rail or keep_rail or default_rail(gw.rails, currency)
    if not rail or rail not in gw.rails:
        raise HTTPException(422, f"This server doesn't offer {rail or 'any payment rail'} for payments.")
    if currency not in gw.rails[rail].currencies:
        raise HTTPException(422, f"{gw.rails[rail].label} can't charge in {currency}.")
    if body.step_up_above > body.per_txn_max:
        raise HTTPException(422, "The step-up threshold should not exceed the per-purchase cap.")
    if body.per_txn_max > body.total_max:
        raise HTTPException(422, "The per-purchase cap cannot exceed the total budget.")
    merchants = gw.catalog.merchants
    if unknown := [m for m in body.allowed_merchants if m not in merchants]:
        raise HTTPException(422, f"Unknown shop: {', '.join(unknown)}.")
    if body.max_spend_per_day is not None and body.max_spend_per_day > body.total_max:
        raise HTTPException(422, "The daily spending limit cannot exceed the total budget.")
    for category, cap in body.category_caps.items():
        if category in DEFAULT_BLOCKED_CATEGORIES:
            raise HTTPException(422, f"{category} is never allowed, so it can't have a cap.")
        if body.allowed_categories and category not in body.allowed_categories:
            raise HTTPException(422, f"{category} has a cap but isn't one of the allowed categories.")
        if cap <= 0:
            raise HTTPException(422, "Every category cap must be more than zero.")
        if cap > body.total_max:
            raise HTTPException(422, f"The cap for {category} cannot exceed the total budget.")
    return Constraints(
        currency=currency,
        per_txn_max=body.per_txn_max,
        total_max=body.total_max,
        step_up_above=body.step_up_above,
        allowed_categories=body.allowed_categories,
        max_quantity_per_item=body.max_quantity_per_item,
        budget_period=body.budget_period,
        payment_rail=rail,
        allowed_merchants=sorted(set(body.allowed_merchants)),
        max_purchases_per_day=body.max_purchases_per_day,
        max_spend_per_day=body.max_spend_per_day,
        category_caps=body.category_caps,
        pause_after_blocks=body.pause_after_blocks,
        timezone=current_store().timezone,
    )


@app.post("/api/sandbox/reset")
def reset_sandbox() -> JSONResponse:
    """Start over: a new private id, so the browser sees an empty sandbox. The old one's records
    stay in the audit log (a hash chain is never edited) but nobody can reach them again."""
    if not settings.visitor_sandboxes:
        raise HTTPException(404, "Private sandboxes are off on this server")
    response = JSONResponse({"reset": True})
    response.headers.append("set-cookie", _visitor_cookie(uuid.uuid4().hex))
    return response


@app.post("/api/mandates")
def create_mandate(body: MandateIn, user_id: str = Depends(current_user)) -> dict:
    return get_gateway().create_mandate(body.description, _constraints(body), valid_days=body.valid_days, user_id=user_id)


@app.post("/api/mandates/{mandate_id}/amend")
def amend_mandate(mandate_id: str, body: MandateIn, user_id: str = Depends(current_user)) -> dict:
    """Change a mandate's limits: signs a new version linked to this one. What was spent carries over."""
    _own_mandate(user_id, mandate_id)
    try:
        old, _ = get_gateway().load_intent(mandate_id)
    except (KeyError, SignatureError):
        raise HTTPException(404, "Mandate not found") from None
    cons = _constraints(body, keep_rail=old.constraints.payment_rail)
    try:
        return get_gateway().amend_mandate(mandate_id, body.description, cons, valid_days=body.valid_days)
    except MandateNotActive:
        raise HTTPException(409, "This mandate is no longer active, so its limits can't be changed.") from None
    except KeyError:
        raise HTTPException(404, "Mandate not found") from None


@app.post("/api/mandates/{mandate_id}/resume")
def resume(mandate_id: str, user_id: str = Depends(current_user)) -> dict:
    """Let the agent buy again after repeated blocked attempts paused it."""
    _own_mandate(user_id, mandate_id)
    try:
        return get_gateway().resume_mandate(mandate_id)
    except KeyError:
        raise HTTPException(404, "Mandate not found") from None


@app.post("/api/mandates/{mandate_id}/revoke")
def revoke(mandate_id: str, user_id: str = Depends(current_user)) -> dict:
    _own_mandate(user_id, mandate_id)
    try:
        return get_gateway().revoke_mandate(mandate_id)
    except KeyError:
        raise HTTPException(404, "Mandate not found") from None


@app.get("/api/products")
def products(q: str = "") -> dict:
    gw = get_gateway()
    items = gw.catalog.search(q, limit=50) if q else [gw.catalog.public_view(p) for p in gw.catalog.products.values()]
    return {"products": items}


@app.post("/api/agent/run")
def run_agent(body: AgentIn, user_id: str = Depends(current_user)) -> dict:
    gw = get_gateway()
    _own_mandate(user_id, body.mandate_id)
    run = ShoppingAgent(gw, hardened=body.hardened).run(body.task, body.mandate_id)
    gw.ledger.append_event("agent.run", {"task": body.task, "purchases": len(run.purchases), "error": run.error}, body.mandate_id)
    return run.to_dict()


@app.post("/api/agent/demo")
def run_demo_agent(body: DemoIn, user_id: str = Depends(current_user)) -> dict:
    """Replays a scripted model through the real gateway (for demos without an API key)."""
    gw = get_gateway()
    _own_mandate(user_id, body.mandate_id)
    if body.script not in SCRIPTS:
        raise HTTPException(404, f"Unknown script. Options: {', '.join(SCRIPTS)}")
    run = ShoppingAgent(gw, client=ScriptedClient(body.script)).run(f"[scripted: {body.script}]", body.mandate_id)
    gw.ledger.append_event("agent.scripted_run", {"script": body.script, "purchases": len(run.purchases)}, body.mandate_id)
    return {**run.to_dict(), "scripted": True}


@app.post("/api/purchase")
def manual_purchase(body: PurchaseIn, user_id: str = Depends(current_user)) -> dict:
    """Make a purchase exactly as the agent would (signed with the agent key)."""
    gw = get_gateway()
    _own_mandate(user_id, body.mandate_id)
    return gw.purchase(gw.sign_request(body.mandate_id, body.product_id, body.quantity))


@app.get("/api/attacks")
def list_attacks() -> dict:
    cur = current_store().currency
    return {"attacks": [{"id": a[0], "name": attacks.describe(a[1], cur), "owasp": a[2], "description": attacks.describe(a[4], cur),
                         "expected": a[5]} for a in attacks.ATTACKS]}


@app.post("/api/attacks/run")
def run_attacks(user_id: str = Depends(current_user)) -> dict:
    """Run every attack on an isolated in-memory gateway; real data and PayPal are never touched."""
    return attacks.run_all(attacks.isolated_gateway(current_store().currency))


@app.post("/api/attacks/{attack_id}")
def run_one_attack(attack_id: str, user_id: str = Depends(current_user)) -> dict:
    try:
        return attacks.run_attack(attacks.isolated_gateway(current_store().currency), attack_id).to_dict()
    except KeyError:
        raise HTTPException(404, "Unknown attack") from None


@app.get("/api/evidence/{order_id}")
def evidence(order_id: str, user_id: str = Depends(current_user)) -> JSONResponse:
    _own_order(user_id, order_id)
    try:
        data = get_gateway().evidence(order_id)
    except KeyError:
        raise HTTPException(404, "Order not found") from None
    except SignatureError as exc:
        raise HTTPException(409, f"The mandate behind this payment no longer verifies: {exc}") from exc
    return JSONResponse(data, headers={"Content-Disposition": f'inline; filename="evidence-{order_id}.json"'})


@app.get("/api/ledger/verify")
def verify_ledger(user_id: str = Depends(current_user)) -> dict:
    return get_gateway().ledger.verify_chain()


@app.post("/api/orders/{order_id}/cancel")
def cancel_order(order_id: str, user_id: str = Depends(current_user)) -> dict:
    _own_order(user_id, order_id)
    try:
        return get_gateway().cancel(order_id)
    except KeyError:
        raise HTTPException(404, "Order not found") from None


# ----------------------------------------------------------------------------- PayPal redirects
def _home() -> str:
    """The current store's page, where the buyer lands after a payment step."""
    return f"{current_store().prefix}/"


@app.get("/paypal/return", include_in_schema=False)
def paypal_return(token: str) -> RedirectResponse:
    """PayPal sends the buyer here after approval; `token` is the PayPal order id."""
    try:
        result = get_gateway().complete_approval(token)
    except KeyError:
        return RedirectResponse(f"{_home()}?paypal=unknown&order={token}", status_code=303)
    return RedirectResponse(f"{_home()}?paypal={result['status']}&order={token}", status_code=303)


@app.get("/paypal/cancel", include_in_schema=False)
def paypal_cancel(token: str) -> RedirectResponse:
    with suppress(KeyError):  # an order we never made: nothing to cancel
        get_gateway().cancel(token)
    return RedirectResponse(f"{_home()}?paypal=cancelled&order={token}", status_code=303)


@app.get("/paypal/pay/{order_id}", include_in_schema=False)
def paypal_pay(order_id: str) -> Response:
    """The payment step with the PayPal sandbox: the order, the sandbox buyer to log in with, then
    on to PayPal's checkout. The link is asked from PayPal now, so it is always current."""
    gw = get_gateway()
    rail = gw.rails.get("paypal")
    order = gw.ledger.get_order(order_id)
    if not isinstance(rail, SandboxPayPal) or not order or order["rail"] != "paypal":
        raise HTTPException(404, "No PayPal payment with this id")
    if order["status"] != "awaiting_approval":
        status = "captured" if order["status"] == "captured" else "denied"
        return RedirectResponse(f"{_home()}?paypal={status}&order={quote(order_id)}", status_code=303)
    try:
        state, link = rail.payer_action_url(order_id)
    except PaymentError:
        log.warning("Couldn't read PayPal order %s for its payment step", order_id, exc_info=True)
        raise HTTPException(503, "PayPal didn't answer. Reload this page in a moment.") from None
    if link is None:  # approved at PayPal already (the buyer didn't come back): finish it
        log.info("PayPal order %s is %s; completing it instead of showing the payment step", order_id, state)
        return RedirectResponse(f"{current_store().prefix}/paypal/return?token={quote(order_id)}", status_code=303)
    summary = _cart_summary(order["cart_jws"])
    email, password = settings.paypal_sandbox_buyer_email, settings.paypal_sandbox_buyer_password
    hint = (_test_hint("You'll need this login on PayPal's page", [("Email", email, True), ("Password", password, True)])
            if email and password else "")
    fields = {
        "{{ORDER_ID}}": order_id, "{{PRODUCT}}": summary["product"], "{{QUANTITY}}": str(summary["quantity"]),
        "{{PAYEE}}": gw.catalog.merchants.get(str(summary.get("merchant_id", "")), {}).get("name", "The store"),
        "{{AMOUNT}}": money_text(order["amount"], order["currency"]), "{{CURRENCY}}": order["currency"],
        "{{PAYPAL_URL}}": link, "{{CANCEL_URL}}": f"{current_store().prefix}/paypal/cancel?token={quote(order_id)}",
        "{{NOTE}}": "PayPal sandbox: no real money moves. " + (
            "The login above is a test account with play money. If PayPal signs you in as someone else, log out there or "
            "use a private window." if hint else
            "Log in with a sandbox personal account from developer.paypal.com (Testing Tools, Sandbox Accounts).")
            + " Your mandate is checked again before the payment is taken.",
    }
    html = (STATIC / "paypal_checkout.html").read_text(encoding="utf-8")
    for key, value in fields.items():
        html = html.replace(key, htmllib.escape(str(value)))
    return HTMLResponse(html.replace("{{TEST_LOGIN}}", hint))


MAX_WEBHOOK_BYTES = 256 * 1024  # PayPal events are a few KB


@app.post("/paypal/webhook", include_in_schema=False)
async def paypal_webhook(request: Request) -> JSONResponse:
    """PayPal event notifications. Nothing is trusted until PayPal confirms the signature.

    400: not genuine. 503: couldn't verify right now. PayPal retries every non-2xx
    answer for up to 3 days, so a genuine event that failed is delivered again.
    """
    body = await request.body()
    if len(body) > MAX_WEBHOOK_BYTES:
        return JSONResponse({"error": "too large"}, status_code=413)
    gw = get_gateway()
    if "paypal" not in gw.rails:
        return JSONResponse({"error": "PayPal is not offered by this server"}, status_code=404)
    try:
        genuine = await run_in_threadpool(gw.paypal.verify_webhook, dict(request.headers), body)
    except PaymentError:
        return JSONResponse({"error": "could not verify the webhook right now"}, status_code=503)
    if not genuine:
        return JSONResponse({"error": "webhook signature not verified"}, status_code=400)
    return JSONResponse(await run_in_threadpool(gw.handle_webhook, json.loads(body)))


# ----------------------------------------------------------------------------- UPI and card redirects
# Both go through Razorpay in test mode (or the offline simulators), so each page below is
# served at /upi/... and /card/...; the path says which rail's order it expects.
RAZORPAY_RAILS = ("upi", "card")

# What the payment step says for each rail; the test card is Razorpay's documented test card.
CHECKOUT_TEXT: dict[str, dict[str, str | None]] = {
    "upi": {"paying_with": "UPI, through Razorpay", "pay": "with UPI",
            "note": "Razorpay test mode: no real money moves. On a computer Razorpay shows a UPI QR code; on a phone it "
                    "offers your UPI apps. Your mandate is checked again before the payment is taken.",
            "test_card": None},
    "card": {"paying_with": "Card, through Razorpay", "pay": "by card",
             "note": "Razorpay test mode: no real money moves and no real card is charged. Your mandate is checked again "
                     "before the payment is taken.",
             "test_card": "4100 2800 0000 1007"},
}


def approval_return(token: str) -> RedirectResponse:
    """The buyer approved (in a simulator, or at Razorpay without its signed post)."""
    try:
        result = get_gateway().complete_approval(token)
    except KeyError:
        return RedirectResponse(f"{_home()}?payment=unknown&order={token}", status_code=303)
    return RedirectResponse(f"{_home()}?payment={result['status']}&order={token}", status_code=303)


def _razorpay_return(rail_name: str):
    async def razorpay_return(request: Request) -> RedirectResponse:
        """Razorpay's checkout posts here when the buyer is done (UPI app or card OTP).

        Success: razorpay_order_id, razorpay_payment_id and razorpay_signature. The signature is
        checked, then complete_approval re-checks the mandate and captures; it asks Razorpay
        itself, so nothing posted here is trusted for money. Failure: error[...] fields, with the
        ids in error[metadata]; nothing was charged and the order stays waiting.
        """
        form = await request.form()
        order_id = str(form.get("razorpay_order_id") or "")
        if not order_id:
            try:
                order_id = str(json.loads(str(form.get("error[metadata]") or "{}")).get("order_id") or "")
            except (ValueError, AttributeError):
                order_id = ""
            return RedirectResponse(f"{_home()}?payment=failed&order={quote(order_id)}", status_code=303)
        rail = _razorpay(rail_name)
        if rail is None or not rail.verify_payment(order_id, str(form.get("razorpay_payment_id") or ""),
                                                   str(form.get("razorpay_signature") or "")):
            log.warning("Ignored a %s return with a missing or wrong Razorpay signature (order %s)", rail_name, order_id)
            return RedirectResponse(f"{_home()}?payment=unknown&order={quote(order_id)}", status_code=303)
        try:
            result = await run_in_threadpool(get_gateway().complete_approval, order_id)
        except KeyError:
            return RedirectResponse(f"{_home()}?payment=unknown&order={quote(order_id)}", status_code=303)
        return RedirectResponse(f"{_home()}?payment={result['status']}&order={quote(order_id)}", status_code=303)
    return razorpay_return


def approval_cancel(token: str) -> RedirectResponse:
    with suppress(KeyError):
        get_gateway().cancel(token)
    return RedirectResponse(f"{_home()}?payment=cancelled&order={token}", status_code=303)


def _razorpay(rail_name: str | None = None) -> RazorpayRail | None:
    """This store's Razorpay rail of that name; with no name, any (they share keys and webhooks)."""
    rails = get_gateway().rails
    if rail_name is None:
        return next((r for name in RAZORPAY_RAILS if isinstance(r := rails.get(name), RazorpayRail)), None)
    rail = rails.get(rail_name)
    return rail if isinstance(rail, RazorpayRail) else None


def _razorpay_pay(rail_name: str):
    def razorpay_pay(order_id: str) -> Response:
        """The payment step with Razorpay (UPI_MODE / CARD_MODE=test): order details, then Razorpay's checkout."""
        rail, gw = _razorpay(rail_name), get_gateway()
        order = gw.ledger.get_order(order_id)
        if rail is None or not order or order["rail"] != rail_name:
            raise HTTPException(404, f"No {rail_name.upper() if rail_name == 'upi' else rail_name} payment with this id")
        if order["status"] != "awaiting_approval":
            # Don't let the buyer approve a payment the gateway would refuse to capture.
            status = "captured" if order["status"] == "captured" else "denied"
            return RedirectResponse(f"{_home()}?payment={status}&order={quote(order_id)}", status_code=303)
        summary = _cart_summary(order["cart_jws"])
        payee = gw.catalog.merchants.get(str(summary.get("merchant_id", "")), {}).get("name", "The store")
        site = rail.site_url or settings.public_base_url
        text = CHECKOUT_TEXT[rail_name]
        options = {
            "key": rail.key_id, "order_id": order_id, "amount": paise(order["amount"]), "currency": order["currency"],
            "name": payee, "description": f"{summary['product']} × {summary['quantity']}"[:255],
            "callback_url": f"{site}/{rail_name}/return", "redirect": True, "theme": {"color": "#6034CF"},  # the app's violet
            # Only the method the mandate signed: a UPI mandate is never offered cards, and the
            # other way round (capture() refuses a payment made with another method anyway).
            "config": {"display": {"blocks": {rail.method: {"name": rail.checkout_label, "instruments": [{"method": rail.method}]}},
                                   "sequence": [f"block.{rail.method}"], "preferences": {"show_default_blocks": False}}},
        }
        amount = money_text(order["amount"], order["currency"])
        fields = {
            "{{TITLE}}": rail.checkout_label, "{{PAYING_WITH}}": text["paying_with"], "{{PAY}}": f"Pay {amount} {text['pay']}",
            "{{NOTE}}": text["note"], "{{RAIL}}": rail.label, "{{AUTO_OPEN}}": "no" if text["test_card"] else "yes",
            "{{ORDER_ID}}": order_id, "{{PRODUCT}}": summary["product"], "{{QUANTITY}}": str(summary["quantity"]),
            "{{PAYEE}}": payee, "{{AMOUNT}}": amount, "{{CURRENCY}}": order["currency"],
            "{{CANCEL_URL}}": f"{current_store().prefix}/{rail_name}/cancel?token={quote(order_id)}",
        }
        html = (STATIC / "razorpay_checkout.html").read_text(encoding="utf-8")
        for key, value in fields.items():
            html = html.replace(key, htmllib.escape(str(value)))
        html = html.replace("{{TEST_CARD}}", _test_card_hint(text["test_card"]))
        # JSON inside <script>: "<" escaped so no value can close the script element
        return HTMLResponse(html.replace("{{OPTIONS}}", json.dumps(options).replace("<", "\\u003c")))
    return razorpay_pay


def _test_hint(title: str, rows: list[tuple[str, str, bool]]) -> str:
    """The test login or card to use at the provider's checkout, right above the button that goes
    there: (label, value, copyable) rows. Values come from constants and the server's settings,
    never from the request; each is escaped."""
    if not rows:
        return ""
    cells = []
    for label, value, copyable in rows:
        text = htmllib.escape(value).replace("@", "<wbr>@")  # an email may break before its "@" on a phone
        if copyable:
            text = (f'<span class="mono-lines">{text}</span><button type="button" class="btn btn-ghost btn-sm copy" '
                    f'data-copy="{htmllib.escape(value, quote=True)}" aria-label="Copy {htmllib.escape(label.lower())}">Copy</button>')
        cells.append(f"<div><dt>{htmllib.escape(label)}</dt><dd>{text}</dd></div>")
    return (f'<section class="sim-test" aria-labelledby="test-title"><h2 id="test-title">{htmllib.escape(title)}</h2>'
            f'<dl class="kv">{"".join(cells)}</dl></section>')


def _test_card_hint(number: str | None) -> str:
    if not number:
        return ""
    return _test_hint("You'll need this test card on the next step", [
        ("Card number", number, True), ("Expiry", "Any future date, like 12/30", False),
        ("CVV", "Any 3 digits, like 123", False), ("Bank OTP", "Any 4 to 10 digits, then Submit", False)])


for _rail in RAZORPAY_RAILS:
    app.add_api_route(f"/{_rail}/return", approval_return, methods=["GET"], include_in_schema=False)
    app.add_api_route(f"/{_rail}/return", _razorpay_return(_rail), methods=["POST"], include_in_schema=False)
    app.add_api_route(f"/{_rail}/cancel", approval_cancel, methods=["GET"], include_in_schema=False)
    app.add_api_route(f"/{_rail}/pay/{{order_id}}", _razorpay_pay(_rail), methods=["GET"], include_in_schema=False)


@app.post("/upi/webhook", include_in_schema=False)
async def upi_webhook(request: Request) -> JSONResponse:
    """Razorpay events (payment.authorized, order.paid, payment.captured), for buyers who pay by
    UPI or card but never come back. One webhook serves both rails, since they share a Razorpay
    account. 400: not genuine. Razorpay retries non-2xx answers."""
    body = await request.body()
    if len(body) > MAX_WEBHOOK_BYTES:
        return JSONResponse({"error": "too large"}, status_code=413)
    rail = _razorpay()
    if rail is None:
        return JSONResponse({"error": "Razorpay is not in use on this server"}, status_code=404)
    if not rail.verify_webhook(dict(request.headers), body):
        return JSONResponse({"error": "webhook signature not verified"}, status_code=400)
    gw = get_gateway()
    event_id = "rzp:" + (request.headers.get("x-razorpay-event-id") or sha256(body).hexdigest())
    if not gw.ledger.claim_webhook(event_id):
        return JSONResponse({"duplicate": True})
    try:
        result = await run_in_threadpool(gw.handle_upi_event, json.loads(body))
    except Exception:
        gw.ledger.forget_webhook(event_id)  # let Razorpay's retry run it again
        raise
    return JSONResponse(result)


# ----------------------------------------------------------------------------- offline mock checkouts
# What each rail's simulator says, and where it sends the buyer afterwards.
SIMULATORS = {
    "paypal": {"approve": "Approve payment", "return": "/paypal/return", "cancel": "/paypal/cancel",
               "note": "This page stands in for the PayPal approval step while the server runs with PAYPAL_MODE=mock. "
                       "It is not PayPal and no money moves. With PAYPAL_MODE=sandbox, you approve on PayPal's own sandbox checkout instead."},
    "upi": {"approve": "Approve with UPI PIN", "return": "/upi/return", "cancel": "/upi/cancel",
            "note": "This page stands in for your UPI app while the server runs with UPI_MODE=mock. It is not a bank "
                    "or a UPI app and no money moves. With a real provider, you approve the request in your own UPI app."},
    "card": {"approve": "Confirm with bank OTP", "return": "/card/return", "cancel": "/card/cancel",
             "note": "This page stands in for the card form and your bank's OTP step while the server runs with "
                     "CARD_MODE=mock. It is not a bank and no card is charged. With CARD_MODE=test, you pay on Razorpay's "
                     "card checkout with a test card instead."},
}


def _mock_rail(rail_name: str, order_id: str) -> MockRail:
    rail = get_gateway().rails.get(rail_name)
    if not isinstance(rail, MockRail) or rail.get_order(order_id) is None:
        raise HTTPException(404, "This checkout simulator only runs with the offline mock")
    return rail


def _checkout_page(rail_name: str, order_id: str) -> HTMLResponse:
    rail = _mock_rail(rail_name, order_id)
    gw = get_gateway()
    order = gw.ledger.get_order(order_id)
    summary = _cart_summary(order["cart_jws"]) if order else {"product": "Unknown", "quantity": 1, "merchant_id": ""}
    currency = order["currency"] if order else current_store().currency
    html = (STATIC / "mock_checkout.html").read_text(encoding="utf-8")
    fields = {
        "{{RAIL}}": rail.label,
        "{{ORDER_ID}}": order_id,
        "{{PRODUCT}}": summary["product"],
        "{{QUANTITY}}": str(summary["quantity"]),
        "{{PAYEE}}": gw.catalog.merchants.get(str(summary.get("merchant_id", "")), {}).get("name", "The store"),
        "{{AMOUNT}}": money_text(order["amount"] if order else "0", currency),
        "{{CURRENCY}}": currency,
        "{{APPROVE}}": SIMULATORS[rail_name]["approve"],
        "{{NOTE}}": SIMULATORS[rail_name]["note"],
    }
    for key, value in fields.items():
        html = html.replace(key, htmllib.escape(str(value)))
    return HTMLResponse(html)


async def _checkout_decide(rail_name: str, order_id: str, request: Request) -> RedirectResponse:
    rail = _mock_rail(rail_name, order_id)
    form = await request.form()
    sim = SIMULATORS[rail_name]
    if form.get("decision") == "approve":
        rail.approve(order_id)
        return RedirectResponse(f"{current_store().prefix}{sim['return']}?token={order_id}", status_code=303)
    return RedirectResponse(f"{current_store().prefix}{sim['cancel']}?token={order_id}", status_code=303)


@app.get("/mock-paypal/approve/{order_id}", include_in_schema=False)
def mock_checkout(order_id: str) -> HTMLResponse:
    return _checkout_page("paypal", order_id)


@app.post("/mock-paypal/approve/{order_id}", include_in_schema=False)
async def mock_checkout_decide(order_id: str, request: Request) -> RedirectResponse:
    return await _checkout_decide("paypal", order_id, request)


@app.get("/mock-upi/approve/{order_id}", include_in_schema=False)
def mock_upi_checkout(order_id: str) -> HTMLResponse:
    return _checkout_page("upi", order_id)


@app.post("/mock-upi/approve/{order_id}", include_in_schema=False)
async def mock_upi_checkout_decide(order_id: str, request: Request) -> RedirectResponse:
    return await _checkout_decide("upi", order_id, request)


@app.get("/mock-card/approve/{order_id}", include_in_schema=False)
def mock_card_checkout(order_id: str) -> HTMLResponse:
    return _checkout_page("card", order_id)


@app.post("/mock-card/approve/{order_id}", include_in_schema=False)
async def mock_card_checkout_decide(order_id: str, request: Request) -> RedirectResponse:
    return await _checkout_decide("card", order_id, request)
