"""The Mandate gateway: the only path from an agent to a payment provider.

purchase() runs, in order:
  1. verify the agent's signed request (which agent, fresh, not replayed)
  2. verify the user's signed Intent Mandate (active, delegated to this agent)
  3. obtain and verify a merchant-signed Cart Mandate (prices come from the merchant)
  4. evaluate policy and reserve budget in one serialised transaction
  5. derive the Payment Mandate; its id is the provider's idempotency key
  6. hand it to the payment rail the mandate names (app/rails: UPI, card, PayPal, ...):
     autonomous capture with a saved wallet, or an approval link for the buyer
Every step lands in the hash-chained audit log. The rail only moves money the checks allowed.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import uuid
from collections.abc import Mapping
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from .catalog import LocalCatalog, Merchant, UnknownProduct
from .crypto import Identity, SignatureError, canonical_json, sha256_hex, verify_jws
from .ledger import COMMITTED_STATES, Ledger
from .models import CartMandate, Constraints, IntentMandate, PaymentMandate, PurchaseRequest, utcnow
from .policy import Decision, budget_window, day_window, evaluate
from .rails import NOT_CAPTURED, OrderResult, PaymentError, PaymentRail

if TYPE_CHECKING:
    from .keystore import KeyStore

REQUEST_MAX_AGE = timedelta(minutes=5)
MAX_FUTURE_SKEW = timedelta(seconds=30)  # agent clocks may run slightly ahead of ours
BLOCK_WINDOW = timedelta(hours=24)  # the circuit breaker counts blocked attempts this far back
# A nonce seen at time T came with issued_at <= T + MAX_FUTURE_SKEW, so any replay after
# T + MAX_FUTURE_SKEW + REQUEST_MAX_AGE is already rejected as stale. Past that the nonce
# is dead weight. The extra margin covers small clock adjustments on this server.
NONCE_RETENTION = REQUEST_MAX_AGE + MAX_FUTURE_SKEW + timedelta(minutes=5)

# Sweeper timings (see cleanup()).
# Far longer than any provider call can take (PayPal: 2 attempts x 30 s timeout + token fetch), so an
# order still `reserved` after this belongs to a process that died mid-purchase.
STUCK_AFTER = timedelta(minutes=10)
# A capture call takes at most ~95 s (see STUCK_AFTER). A `capturing` order younger than
# this is assumed to have a capture in flight, so nobody starts a second one.
CAPTURE_IN_FLIGHT = timedelta(minutes=2)
# Approvals expire after `approval_timeout`; the sweeper waits this much longer, so a
# capture that started just before the deadline finishes before the budget is released.
APPROVAL_GRACE = STUCK_AFTER
# How long after a payment became unclear (measured from that moment, not from the
# purchase) before asking the provider about it, so a capture still being processed has landed.
OUTCOME_CHECK_DELAY = STUCK_AFTER
# Providers retry webhook deliveries (PayPal: up to 3 days); remember event ids a bit longer.
WEBHOOK_RETENTION = timedelta(days=7)
_NOT_CAPTURED = NOT_CAPTURED  # order states in which no money has moved (app/rails/base.py)

log = logging.getLogger(__name__)


# The one user that exists until accounts do (roadmap step 4). The server holds its key.
DEMO_USER_ID = "u_demo"
# A visitor of the public demo: "v_" + the 32 hex digits of their browser's private id. Each has
# a key of their own (server-held, sealed like the others), so their mandates are theirs alone.
VISITOR_USER = re.compile(r"v_[0-9a-f]{32}")


def agent_id_for(did: str) -> str:
    """Stable agent id from its key, so every process registers the same id."""
    return "ag_" + sha256_hex(did)[:16]


def verify_mandate_jws(token: str) -> tuple[dict[str, Any], str]:
    """Check an intent mandate's signature, and that it names its own signer as issuer.

    The signature alone proves which key signed; the issuer field is who the mandate claims
    to be from. They must agree, or a mandate could be signed by one key while saying it
    speaks for someone else. Whether that key may sign for the mandate's owner is checked
    against the key registry by MandateGateway.verify_mandate.
    """
    payload, signer = verify_jws(token)
    if not isinstance(payload, dict) or payload.get("issuer") != signer:
        raise SignatureError("mandate issuer does not match its signer")
    return payload, signer


def _result(status: str, **kw: Any) -> dict:
    return {"status": status, **kw}


def _dig(d: Any, *keys: str) -> Any:
    """d[k1][k2]..., or None if any level is missing or not a dict (webhook bodies vary)."""
    for k in keys:
        if not isinstance(d, dict):
            return None
        d = d.get(k)
    return d


def _decimal(v: Any) -> Decimal | None:
    try:
        return Decimal(str(v)) if v is not None else None
    except ArithmeticError:
        return None


class MandateNotActive(Exception):
    """The mandate can't be changed: it was revoked or already replaced by a newer version."""


class MandateGateway:
    def __init__(
        self,
        ledger: Ledger,
        catalog: LocalCatalog,
        user: Identity,
        agent: Identity,
        merchant_identity: Identity,
        vault_enabled: bool = False,
        approval_timeout: timedelta = timedelta(hours=3),
        *,
        rails: Mapping[str, PaymentRail] | None = None,
        paypal: PaymentRail | None = None,
        keys: KeyStore | None = None,
    ):
        """rails: the payment rails offered, in order of preference (app/rails.make_rails).
        paypal: shorthand for rails={"paypal": paypal}, as older callers and tests pass it.
        keys: where visitors' keys are made and kept; without it only the demo user can sign."""
        if rails is None:
            if paypal is None:
                raise ValueError("MandateGateway needs at least one payment rail")
            rails = {"paypal": paypal}
        self.rails: dict[str, PaymentRail] = dict(rails)
        self.ledger = ledger
        self.catalog = catalog
        self.user = user
        self.agent = agent
        self.merchant = Merchant(catalog, merchant_identity)
        self.vault_enabled = vault_enabled
        self.approval_timeout = approval_timeout
        self.keys = keys
        self._signers: dict[str, Identity] = {}
        self._signers_lock = threading.Lock()
        # The server-held user and agent keys belong to the built-in demo user. Registering
        # is idempotent, so the web server and the MCP server can both do it at start-up.
        self.user_id = DEMO_USER_ID
        ledger.ensure_user(DEMO_USER_ID, "Demo user", is_demo=True)
        ledger.register_user_key(user.did, DEMO_USER_ID, "Server-held demo key", custody="server")
        ledger.register_agent(agent_id_for(agent.did), DEMO_USER_ID, agent.did, "Built-in agent", custody="server")
        self.assign_owners()

    # ------------------------------------------------------------------ rails
    @property
    def paypal(self) -> PaymentRail:
        """The PayPal rail (its webhooks and the checkout simulator need it by name)."""
        return self.rails["paypal"]

    @paypal.setter
    def paypal(self, rail: PaymentRail) -> None:
        self.rails["paypal"] = rail

    def rail_for(self, order: dict) -> PaymentRail:
        """The rail an order was paid with. Raises PaymentError (never acted) if this server no
        longer offers it, so the order is held rather than lost."""
        rail = self.rails.get(order.get("rail") or "paypal")
        if rail is None:
            raise PaymentError(f"This order was paid with {order.get('rail')}, which this server no longer offers.")
        return rail

    # ------------------------------------------------------------------ mandates
    def signer_for(self, user_id: str) -> Identity:
        """The key that signs `user_id`'s mandates: the demo user's, or a visitor's own. A
        visitor's key is made, sealed and registered to them the first time they sign, so
        someone who only looks around leaves nothing behind."""
        if user_id == self.user_id:
            return self.user
        if not VISITOR_USER.fullmatch(user_id) or self.keys is None:
            raise KeyError(f"no signing key for {user_id}")
        with self._signers_lock:
            if (cached := self._signers.get(user_id)) is not None:
                return cached
        identity = self.keys.identity(f"visitor:{user_id[2:]}")
        self.ledger.ensure_user(user_id, "Demo visitor", is_demo=True)
        self.ledger.register_user_key(identity.did, user_id, "Server-held visitor key", custody="server")
        with self._signers_lock:
            if len(self._signers) >= 2000:  # a small cache; a miss only costs one database read
                self._signers.clear()
            self._signers[user_id] = identity
        return identity

    def create_mandate(self, description: str, constraints: Constraints, valid_days: int = 30, agent_did: str | None = None,
                       *, supersedes: str | None = None, valid_from: datetime | None = None, user_id: str | None = None) -> dict:
        """Sign a mandate with the key of `user_id` (default: the demo user), who then owns it."""
        owner = user_id or self.user_id
        signer = self.signer_for(owner)
        now = utcnow()
        intent = IntentMandate(
            id="im_" + uuid.uuid4().hex[:16],
            issuer=signer.did,
            agent=agent_did or self.agent.did,
            description=description,
            constraints=constraints,
            valid_from=valid_from or now,
            valid_until=now + timedelta(days=valid_days),
            supersedes=supersedes,
        )
        jws = signer.sign(intent.model_dump(mode="json"))
        self.ledger.save_mandate(intent.id, jws, user_id=owner, issuer_did=intent.issuer, agent_did=intent.agent)
        self.ledger.append_event("mandate.signed", {"intent": intent.model_dump(mode="json"), "intent_hash": sha256_hex(jws)}, intent.id)
        return {"mandate_id": intent.id, "jws": jws, "intent": intent.model_dump(mode="json")}

    def amend_mandate(self, mandate_id: str, description: str, constraints: Constraints, valid_days: int = 30) -> dict:
        """Change a mandate's limits: sign a new version that names the old one, and retire the old.

        Spending under earlier versions still counts against the new one (see lineage), and the
        new version keeps the old start date, so a weekly or monthly budget keeps its periods:
        changing limits can never be used to reset what has been spent. Purchases still waiting
        for approval under the old version are cancelled, since they were checked against limits
        that no longer apply.
        """
        old, row = self.load_intent(mandate_id)
        if not self.ledger.transition_mandate(mandate_id, "active", "superseded"):
            raise MandateNotActive(mandate_id)
        try:
            new = self.create_mandate(description, constraints, valid_days, agent_did=old.agent,
                                      supersedes=mandate_id, valid_from=old.valid_from, user_id=row["user_id"])
        except Exception:
            self.ledger.transition_mandate(mandate_id, "superseded", "active")
            raise
        cancelled = [o["provider_order_id"] for o in self.ledger.orders_in_status(("awaiting_approval",))
                     if o["mandate_id"] == mandate_id and o["provider_order_id"]]
        for order_id in cancelled:
            self.cancel(order_id)
        self.ledger.append_event("mandate.amended", {"from": mandate_id, "to": new["mandate_id"], "cancelled_orders": cancelled},
                                 new["mandate_id"])
        return {**new, "supersedes": mandate_id, "cancelled_orders": cancelled}

    def lineage(self, mandate_id: str) -> list[str]:
        """This mandate and every earlier version of it, newest first.

        Each link comes from a verified, signed `supersedes`; the walk stops at a version that
        is missing or doesn't verify. Including more versions only ever counts more spending.
        """
        ids: list[str] = []
        current: str | None = mandate_id
        while current and current not in ids and len(ids) < 100:
            ids.append(current)
            try:
                intent, _ = self.load_intent(current)
            except (KeyError, SignatureError):
                break
            current = intent.supersedes
        return ids

    def revoke_mandate(self, mandate_id: str) -> dict:
        row = self.ledger.get_mandate(mandate_id)
        if not row:
            raise KeyError(mandate_id)
        self.ledger.set_mandate_status(mandate_id, "revoked")
        self.ledger.append_event("mandate.revoked", {"by": row["issuer_did"]}, mandate_id)
        return {"mandate_id": mandate_id, "status": "revoked"}

    def _maybe_pause(self, intent: IntentMandate, mandate_id: str, now: datetime, conn: Any) -> None:
        """The circuit breaker: after pause_after_blocks blocked attempts within BLOCK_WINDOW, pause
        the agent. Runs in the purchase's transaction, so parallel refusals count exactly."""
        limit = intent.constraints.pause_after_blocks
        if limit is None or self.ledger.is_paused(mandate_id, conn):
            return
        blocks = self.ledger.recent_blocks(mandate_id, now - BLOCK_WINDOW, conn)
        if blocks >= limit:
            self.ledger.append_event("mandate.paused", {"blocked_attempts": blocks, "limit": limit}, mandate_id)
            log.warning("Paused the agent on mandate %s after %d blocked attempts", mandate_id, blocks)

    def resume_mandate(self, mandate_id: str) -> dict:
        """Let the agent buy again after the circuit breaker paused it. Blocked attempts before
        this no longer count toward the next pause."""
        row = self.ledger.get_mandate(mandate_id)
        if not row:
            raise KeyError(mandate_id)
        with self.ledger.transaction() as conn:
            if self.ledger.is_paused(mandate_id, conn):
                self.ledger.append_event("mandate.resumed", {"by": row["issuer_did"]}, mandate_id)
        return {"mandate_id": mandate_id, "paused": False}

    def verify_mandate(self, row: dict) -> tuple[dict[str, Any], str]:
        """A stored mandate is genuine only if it is signed by an active key of its owner.

        The owner column alone proves nothing: the key registry has to agree. The row's id and
        its copied issuer and agent columns must match the signed contents too, so an edited
        row (or one mandate's JWS stored under another's id) is caught, not trusted.
        """
        payload, signer = verify_mandate_jws(row["jws"])
        key = self.ledger.get_user_key(signer)
        if key is None or key["revoked_at"] is not None or row["user_id"] is None or key["user_id"] != row["user_id"]:
            raise SignatureError("mandate is not signed by an active key of its owner")
        if payload.get("id") != row["id"] or row["issuer_did"] != signer or row["agent_did"] != payload.get("agent"):
            raise SignatureError("mandate record does not match its signed contents")
        return payload, signer

    def _still_verifies(self, row: dict | None) -> bool:
        try:
            return row is not None and bool(self.verify_mandate(row))
        except SignatureError:
            return False

    def load_intent(self, mandate_id: str) -> tuple[IntentMandate, dict]:
        row = self.ledger.get_mandate(mandate_id)
        if not row:
            raise KeyError(mandate_id)
        payload, _ = self.verify_mandate(row)
        return IntentMandate.model_validate(payload), row

    def assign_owners(self) -> dict:
        """Give mandates from before owners existed their owner: whoever holds the signing key.

        Each signature is verified first. Old red-team mandates (from before attacks ran on a
        throwaway gateway) are quarantined. Mandates signed by a key nobody has registered stay
        unowned: hidden and unspendable, but kept, and assigned if that key is registered later.
        """
        counts = {"assigned": 0, "quarantined": 0, "unowned": 0}
        for row in self.ledger.unowned_mandates():
            try:
                payload, signer = verify_mandate_jws(row["jws"])
            except Exception as exc:  # noqa: BLE001  (one bad row must never stop start-up)
                log.warning("Mandate %s does not verify (%s); leaving it without an owner.", row["id"], exc)
                counts["unowned"] += 1
                continue
            if payload.get("description") == "Red-team mandate":
                counts["quarantined"] += self.ledger.quarantine_mandate(row["id"])
                continue
            key = self.ledger.get_user_key(signer)
            agent = payload.get("agent")
            if key is None or key["revoked_at"] is not None or not isinstance(agent, str):
                counts["unowned"] += 1
                continue
            counts["assigned"] += self.ledger.assign_owner(row["id"], key["user_id"], signer, agent)
        if any(counts.values()):
            log.info("Mandate owners: %(assigned)d assigned, %(quarantined)d old red-team mandates quarantined, "
                     "%(unowned)d signed by unregistered keys left hidden", counts)
        return counts

    def budget(self, mandate_id: str) -> dict:
        """What's left. For a weekly or monthly budget the figures cover the current period only."""
        intent, row = self.load_intent(mandate_id)
        ids = self.lineage(mandate_id)
        now = utcnow()
        start, end = budget_window(intent, now)
        day_start, day_end = day_window(intent, now)
        usage = self.ledger.usage(ids, period_start=start, day_start=day_start)
        committed = usage.committed
        captured = self.ledger.captured(ids, since=start)
        total = intent.constraints.total_max
        c = intent.constraints
        return {
            "total_max": str(total),
            "captured": str(captured),
            "committed": str(committed),
            "remaining": str(max(total - committed, Decimal("0.00"))),
            "status": row["status"],
            "wallet_saved": bool(row["vault_id"]),
            "period": intent.constraints.budget_period,
            "period_start": start.isoformat() if start else None,
            "resets_at": end.isoformat() if end else None,
            # the daily limits, category caps and circuit breaker, as they stand now
            "purchases_today": usage.purchases_today,
            "spent_today": str(usage.spent_today),
            "day_resets_at": day_end.isoformat(),
            "by_category": {k: str(v) for k, v in usage.by_category.items() if k in c.category_caps},
            "paused": self.ledger.is_paused(mandate_id),
            "recent_blocks": self.ledger.recent_blocks(mandate_id, now - BLOCK_WINDOW) if c.pause_after_blocks else 0,
        }

    # ------------------------------------------------------------------ agent side
    def sign_request(self, mandate_id: str, product_id: str, quantity: int, agent: Identity | None = None, cart_jws: str | None = None) -> str:
        """Helper used by the in-process agent: sign a purchase request with the agent key."""
        req = PurchaseRequest(
            mandate_id=mandate_id,
            product_id=product_id,
            quantity=quantity,
            nonce=uuid.uuid4().hex,
            issued_at=utcnow(),
            cart_jws=cart_jws,
        )
        return (agent or self.agent).sign(req.model_dump(mode="json"))

    def quote(self, mandate_id: str, product_id: str, quantity: int) -> dict:
        """Ask the merchant for a signed cart without buying (lets the agent check a price)."""
        intent, _ = self.load_intent(mandate_id)
        cart, cart_jws = self.merchant.build_cart(intent.id, product_id, quantity, intent.constraints.currency)
        return {"cart": cart.model_dump(mode="json"), "cart_jws": cart_jws}

    # ------------------------------------------------------------------ purchase
    def purchase(self, request_jws: str) -> dict:
        # 1. Agent identity and request freshness
        try:
            req_payload, agent_did = verify_jws(request_jws)
            req = PurchaseRequest.model_validate(req_payload)
        except (SignatureError, ValueError) as exc:
            self.ledger.append_event("purchase.rejected", {"rule": "request.signature", "error": str(exc)})
            return _result("denied", reasons=[f"Request signature invalid: {exc}"], rules=["request.signature"])

        mandate_id = req.mandate_id

        def reject(rule: str, reason: str, **extra: Any) -> dict:
            self.ledger.append_event("purchase.denied", {"rule": rule, "reason": reason, "agent": agent_did, "product_id": req.product_id, "quantity": req.quantity, **extra}, mandate_id)
            return _result("denied", reasons=[reason], rules=[rule])

        now = utcnow()
        if not (now - REQUEST_MAX_AGE <= req.issued_at <= now + MAX_FUTURE_SKEW):
            return reject("request.stale", "Purchase request is too old or from the future.")

        # 2. User-signed intent
        try:
            intent, row = self.load_intent(mandate_id)
        except KeyError:
            return reject("mandate.unknown", f"No mandate {mandate_id}.")
        except SignatureError as exc:
            return reject("mandate.signature", f"Mandate signature invalid: {exc}")
        except ValidationError:
            # Signed, but with a rule this gateway doesn't understand: never skip it (fail closed).
            return reject("mandate.unsupported", "The mandate has a rule this gateway doesn't understand, so nothing can be bought under it.")
        if row["status"] == "superseded":
            return reject("mandate.superseded", "This mandate was replaced by a newer version with different limits.")
        if row["status"] != "active":
            return reject("mandate.revoked", f"Mandate is {row['status']}.")
        if agent_did != intent.agent:
            return reject("agent.not_delegated", "This agent is not the one the user delegated the mandate to.")
        # The payment rail is part of what the user signed, so the agent can't choose another.
        rail_name = intent.constraints.payment_rail
        rail = self.rails.get(rail_name)
        if rail is None:
            return reject("rail.unavailable", f"This mandate pays with {rail_name}, which this server doesn't offer.")
        if intent.constraints.currency not in rail.currencies:
            return reject("rail.currency", f"{rail.label} can't charge in {intent.constraints.currency}.")

        # 3. Merchant-signed cart, in the currency the mandate was signed in
        if intent.constraints.currency != self.catalog.currency:
            return reject("cart.currency", f"This store sells in {self.catalog.currency}, but the mandate is in {intent.constraints.currency}.")
        try:
            if req.cart_jws:
                cart_payload, merchant_did = verify_jws(req.cart_jws, expected_signer=self.merchant.identity.did)
                cart = CartMandate.model_validate(cart_payload)
                cart_jws = req.cart_jws
                item = cart.items[0] if cart.items else None
                if len(cart.items) != 1 or item is None or item.product_id != req.product_id or item.quantity != req.quantity:
                    return reject("cart.request_mismatch", "Signed cart does not match the requested product and quantity.")
            else:
                cart, cart_jws = self.merchant.build_cart(intent.id, req.product_id, req.quantity, intent.constraints.currency)
        except UnknownProduct:
            return reject("product.unknown", f"Unknown product {req.product_id}.")
        except SignatureError as exc:
            return reject("cart.signature", f"Cart is not signed by the merchant: {exc}")

        # Every version of this mandate, and the current budget period: worked out before the
        # transaction, since both come from signed, unchanging records.
        versions = self.lineage(mandate_id)
        period_start, _ = budget_window(intent, now)
        day_start, _ = day_window(intent, now)

        intent_hash = sha256_hex(row["jws"])
        cart_hash = sha256_hex(cart_jws)
        pm = PaymentMandate(
            id=sha256_hex(intent_hash + cart_hash),
            intent_id=intent.id,
            intent_hash=intent_hash,
            cart_id=cart.id,
            cart_hash=cart_hash,
            agent=agent_did,
            amount=cart.total,
            currency=cart.currency,
            created_at=now,
        )

        # 4. Policy + reservation, atomically
        with self.ledger.transaction() as conn:
            existing = self.ledger.get_order_by_payment_mandate(pm.id, conn)
            if existing:
                # Same intent + same signed cart: idempotent replay, never a second charge.
                self.ledger.append_event("purchase.idempotent_replay", {"payment_mandate_id": pm.id}, mandate_id, existing["provider_order_id"])
                return _result("duplicate", reasons=["This exact cart was already submitted; no new charge."], rules=["payment.idempotent"],
                               order_id=existing["provider_order_id"], order_status=existing["status"], amount=existing["amount"])
            # Scoped to the signing agent: one agent's nonce can't block another's request.
            if not self.ledger.use_nonce(f"{agent_did}|{req.nonce}", conn):
                decision = Decision("deny", ["Request nonce already used (replayed request)."], ["request.replay"])
            else:
                usage = self.ledger.usage(versions, conn, period_start=period_start, day_start=day_start)
                usage.paused = self.ledger.is_paused(mandate_id, conn)
                decision = evaluate(intent, cart, usage.committed, now, usage)
            if decision.outcome == "deny":
                self.ledger.append_event("purchase.denied", {
                    "decision": decision.to_dict(), "agent": agent_did, "cart": cart.model_dump(mode="json"),
                }, mandate_id)
                self._maybe_pause(intent, mandate_id, now, conn)
                return _result("denied", reasons=decision.reasons, rules=decision.rules, amount=str(cart.total),
                               product=cart.items[0].name if cart.items else None)
            use_vault = self.vault_enabled and decision.outcome == "allow" and bool(row["vault_id"])
            self.ledger.insert_order(
                conn,
                payment_mandate_id=pm.id,
                mandate_id=mandate_id,
                amount=str(cart.total),
                currency=cart.currency,
                status="reserved",
                step_up=1 if decision.outcome == "step_up" else 0,
                cart_jws=cart_jws,
                request_jws=request_jws,
                decision=canonical_json(decision.to_dict()),
                vault_payment=1 if use_vault else 0,  # the sweeper needs to know after a crash
                rail=rail_name,
            )
            self.ledger.append_event("purchase.reserved", {
                "decision": decision.to_dict(), "payment_mandate": pm.model_dump(mode="json"), "cart": cart.model_dump(mode="json"),
            }, mandate_id, pm.id)

        # 5. The payment rail
        save_wallet = self.vault_enabled and decision.outcome == "allow" and not row["vault_id"]
        created: OrderResult | None = None
        try:
            res = created = rail.create_order(cart, pm.id, pm.id, vault_id=row["vault_id"] if use_vault else None, save_wallet=save_wallet)
            if use_vault and res.status != "COMPLETED":
                res = rail.capture(res.order_id, pm.id)
        except PaymentError as exc:
            if use_vault and exc.ambiguous:
                # A saved-wallet payment needs no buyer step, so the provider may have charged
                # even though we got no answer. Releasing the budget could let the agent spend the
                # same money twice, so hold it (and refuse cancel) until checked with the provider.
                # Retrying with the same request id later returns the real outcome.
                # Conditional: a webhook may already have recorded the real capture meanwhile.
                if not self.ledger.transition(pm.id, "reserved", status="outcome_unknown",
                                              provider_order_id=created.order_id if created else None) and created:
                    self.ledger.transition(pm.id, "outcome_unknown", provider_order_id=created.order_id)
                self.ledger.append_event("payment.outcome_unknown", {
                    "rail": rail_name, "error": str(exc), "status": exc.status, "details": exc.details,
                    "provider_order_id": created.order_id if created else None, "amount": str(cart.total),
                }, mandate_id, pm.id)
                return _result("error", amount=str(cart.total), rules=["payment.outcome_unknown"], reasons=[
                    f"{rail.label} didn't confirm this saved-wallet payment, so the amount stays reserved until it's checked with {rail.label}."])
            # The provider certainly did nothing, or nothing was charged: without a saved wallet,
            # money only moves when we call capture, which we haven't.
            self.ledger.transition(pm.id, "reserved", status="failed")  # unless already moved on
            self.ledger.append_event("payment.error", {"rail": rail_name, "error": str(exc), "status": exc.status, "details": exc.details}, mandate_id, pm.id)
            return _result("error", reasons=[f"{rail.label} error: {exc}"], rules=["payment.error"])

        product = cart.items[0].name
        if res.status == "COMPLETED":
            if self.ledger.transition(pm.id, "reserved", provider_order_id=res.order_id, status="captured", capture_id=res.capture_id):
                self.ledger.append_event("payment.captured", {"rail": rail_name, "order_id": res.order_id, "capture_id": res.capture_id, "amount": str(cart.total), "autonomous": True}, mandate_id, res.order_id)
            elif (self.ledger.get_order_by_payment_mandate(pm.id) or {}).get("status") != "captured":
                # The sweeper moved it on while the provider answered. Money moved: record the truth.
                self.ledger.update_order(pm.id, provider_order_id=res.order_id, status="captured", capture_id=res.capture_id)
                self.ledger.append_event("payment.late_capture", {"rail": rail_name, "order_id": res.order_id, "amount": str(cart.total)}, mandate_id, res.order_id)
            return _result("captured", order_id=res.order_id, capture_id=res.capture_id, amount=str(cart.total), product=product,
                           reasons=decision.reasons, rules=decision.rules, autonomous=True, rail=rail_name)

        if not self.ledger.transition(pm.id, "reserved", provider_order_id=res.order_id, status="awaiting_approval", approve_url=res.approve_url):
            # The sweeper expired this order while the provider was answering (the process stalled
            # for minutes). Its budget may already be spent elsewhere, so don't revive it.
            # Nothing was charged: without a saved wallet, money only moves on our capture.
            self.ledger.append_event("payment.order_abandoned", {"rail": rail_name, "order_id": res.order_id, "reason": f"order expired before {rail.label} answered"}, mandate_id, pm.id)
            return _result("error", reasons=[f"This purchase expired before {rail.label} answered. Nothing was charged; please try again."], rules=["order.expired"])
        self.ledger.append_event("payment.order_created", {"rail": rail_name, "order_id": res.order_id, "status": res.status, "step_up": decision.outcome == "step_up"}, mandate_id, res.order_id)
        status = "step_up_required" if decision.outcome == "step_up" else "awaiting_approval"
        return _result(status, order_id=res.order_id, approve_url=res.approve_url, amount=str(cart.total), product=product,
                       reasons=decision.reasons, rules=decision.rules, rail=rail_name)

    # ------------------------------------------------------------------ approval
    def complete_approval(self, provider_order_id: str) -> dict:
        order = self.ledger.get_order(provider_order_id)
        if not order:
            raise KeyError(provider_order_id)
        if order["status"] == "captured":
            return _result("captured", order_id=provider_order_id, capture_id=order["capture_id"], amount=order["amount"])
        pm_id, status = order["payment_mandate_id"], order["status"]
        row = self.ledger.get_mandate(order["mandate_id"])
        refusal = None
        # `capturing` = an earlier capture got no reliable answer. Retrying is safe: the
        # capture's idempotency key is the same, so the provider can't capture twice.
        if status not in ("awaiting_approval", "capturing"):
            # Leave the status alone: it may be outcome_unknown, whose budget must stay held.
            refusal = "order is not waiting for approval"
        elif row and row["status"] != "active":
            if status == "awaiting_approval":  # a `capturing` order stays held until checked
                self.ledger.transition(pm_id, "awaiting_approval", status="cancelled")
            refusal = "mandate revoked"
        elif not self._still_verifies(row):
            # e.g. its key was revoked since the purchase: treat it like a revoked mandate.
            if status == "awaiting_approval":
                self.ledger.transition(pm_id, "awaiting_approval", status="cancelled")
            refusal = "mandate no longer verifies"
        elif utcnow() - datetime.fromisoformat(order["created_at"]) > self.approval_timeout:
            if status == "awaiting_approval":
                self.ledger.transition(pm_id, "awaiting_approval", status="expired")
            refusal = "approval window passed"
        elif status == "capturing" and utcnow() - datetime.fromisoformat(order["updated_at"]) < CAPTURE_IN_FLIGHT:
            # Another capture (e.g. from the webhook) is running right now: don't start a second.
            return _result("processing", order_id=provider_order_id, amount=order["amount"],
                           reasons=["The payment is being completed."])
        # Claim the order before calling the provider, so neither the sweeper nor cancel() can
        # release its budget while the capture is in flight.
        elif not self.ledger.transition(pm_id, status, status="capturing"):
            # Someone else (the webhook or the return URL) got there first. Report their
            # progress instead of a refusal: the buyer's payment is going through.
            current = self.ledger.get_order_by_payment_mandate(pm_id) or {}
            if current.get("status") == "captured":
                return _result("captured", order_id=provider_order_id, capture_id=current["capture_id"], amount=order["amount"])
            if current.get("status") == "capturing":
                return _result("processing", order_id=provider_order_id, amount=order["amount"],
                               reasons=["The payment is being completed."])
            refusal = "order changed while starting the capture"
        if refusal:
            self.ledger.append_event("payment.capture_refused", {"reason": refusal}, order["mandate_id"], provider_order_id)
            return _result("denied", reasons=[f"Order is no longer payable ({refusal})."], rules=["order.not_payable"])
        label = order["rail"]  # the rail's own name, if it is still offered (see below)
        try:
            rail = self.rail_for(order)
            label = rail.label
            res = rail.capture(provider_order_id, pm_id)
        except PaymentError as exc:
            if status == "awaiting_approval" and not exc.ambiguous:
                self.ledger.transition(pm_id, "capturing", status="awaiting_approval")  # the provider certainly didn't capture
            # Otherwise it stays `capturing` (budget held): retry, or the sweeper asks the provider.
            self.ledger.append_event("payment.error", {"rail": order["rail"], "error": str(exc), "status": exc.status, "details": exc.details, "ambiguous": exc.ambiguous}, order["mandate_id"], provider_order_id)
            return _result("error", reasons=[f"{label} error: {exc}"], rules=["payment.error"])
        if not self.ledger.transition(pm_id, "capturing", status="captured", capture_id=res.capture_id):
            latest = self.ledger.get_order_by_payment_mandate(pm_id)
            if latest and latest["status"] == "captured":  # a webhook recorded it first
                return _result("captured", order_id=provider_order_id, capture_id=latest["capture_id"], amount=order["amount"])
            # The process stalled so long that the sweeper moved the order on. Money did
            # move, so record the truth anyway and leave a trace for review.
            self.ledger.update_order(pm_id, status="captured", capture_id=res.capture_id)
            self.ledger.append_event("payment.late_capture", {"rail": order["rail"], "order_id": provider_order_id, "amount": order["amount"]}, order["mandate_id"], provider_order_id)
        if res.vault_id:
            self.ledger.set_vault_id(order["mandate_id"], res.vault_id)
            self.ledger.append_event("payment.wallet_saved", {"vault_id_hash": sha256_hex(res.vault_id)}, order["mandate_id"], provider_order_id)
        self.ledger.append_event("payment.captured", {"rail": order["rail"], "order_id": provider_order_id, "capture_id": res.capture_id, "amount": order["amount"], "autonomous": False}, order["mandate_id"], provider_order_id)
        return _result("captured", order_id=provider_order_id, capture_id=res.capture_id, amount=order["amount"])

    # ------------------------------------------------------------------ PayPal webhooks
    def handle_webhook(self, event: Any) -> dict:
        """Apply a PayPal webhook event. The caller MUST have verified it with PayPal first.

        Only PayPal sends webhooks so far (each rail will route its own here). They are how we
        learn about things that happen at PayPal without us: a buyer who
        approved but never came back, a payment we got no answer about, refunds. Every
        handler is idempotent, and event ids are remembered because PayPal retries.
        """
        if not isinstance(event, dict) or not isinstance(event.get("id"), str) or not event["id"]:
            return {"action": "ignored", "reason": "not a webhook event"}
        event_id, event_type = event["id"], event.get("event_type")
        if not self.ledger.claim_webhook(event_id):
            return {"action": "duplicate"}
        resource = event.get("resource") if isinstance(event.get("resource"), dict) else {}
        handlers = {
            "CHECKOUT.ORDER.APPROVED": self._wh_order_approved,
            "PAYMENT.CAPTURE.COMPLETED": self._wh_capture_completed,
            "PAYMENT.CAPTURE.DENIED": self._wh_capture_denied,
            "PAYMENT.CAPTURE.REFUNDED": lambda res, eid: self._wh_money_returned(res, eid, "payment.refunded"),
            "PAYMENT.CAPTURE.REVERSED": lambda res, eid: self._wh_money_returned(res, eid, "payment.reversed"),
        }
        handler = handlers.get(event_type) if isinstance(event_type, str) else None
        try:
            return handler(resource, event_id) if handler else {"action": "ignored", "reason": f"{event_type} is not used"}
        except Exception:
            self.ledger.forget_webhook(event_id)  # so PayPal's retry runs it again
            raise

    def _order_for_payment(self, res: dict) -> dict | None:
        """Our order for a capture/refund resource: by custom_id (= Payment Mandate id), then
        by PayPal order id, then by capture id (refunds point at their capture)."""
        pm_id = res.get("custom_id")
        if isinstance(pm_id, str) and pm_id and (order := self.ledger.get_order_by_payment_mandate(pm_id)):
            return order
        order_id = _dig(res, "supplementary_data", "related_ids", "order_id")
        if isinstance(order_id, str) and order_id and (order := self.ledger.get_order(order_id)):
            return order
        for link in res.get("links") or []:
            if (isinstance(link, dict) and link.get("rel") == "up" and isinstance(link.get("href"), str)
                    and (order := self.ledger.get_order_by_capture(link["href"].rstrip("/").rsplit("/", 1)[-1]))):
                return order
        return None

    def _wh_order_approved(self, res: dict, event_id: str) -> dict:
        """The buyer approved on PayPal but may never have come back to /paypal/return."""
        order = self.ledger.get_order(res["id"]) if isinstance(res.get("id"), str) else None
        if not order:
            return {"action": "ignored", "reason": "no matching order"}
        if order["status"] != "awaiting_approval":
            # Includes `capturing`: a capture is already running (usually the buyer's return
            # URL, which PayPal fires at the same moment). Never start a second one.
            return {"action": "none", "status": order["status"]}
        self.ledger.append_event("payment.webhook", {"rail": "paypal", "event_type": "CHECKOUT.ORDER.APPROVED", "event_id": event_id},
                                 order["mandate_id"], order["provider_order_id"])
        # Same checks as the return URL: mandate still active, inside the approval window.
        return {"action": "capture", "result": self.complete_approval(order["provider_order_id"])}

    def _wh_capture_completed(self, res: dict, event_id: str) -> dict:
        """PayPal says money moved. That is the truth, whatever state we thought the order was in."""
        order = self._order_for_payment(res)
        if not order:
            log.warning("PayPal capture %s matches no order", res.get("id"))
            return {"action": "ignored", "reason": "no matching order"}
        pm_id, prev = order["payment_mandate_id"], order["status"]
        capture_id = res.get("id") if isinstance(res.get("id"), str) else None
        if prev == "captured":
            if capture_id and not order["capture_id"]:
                self.ledger.update_order(pm_id, capture_id=capture_id)
            return {"action": "none", "status": "captured"}
        fields: dict[str, Any] = {"status": "captured", "capture_id": capture_id}
        related = _dig(res, "supplementary_data", "related_ids", "order_id")
        if not order["provider_order_id"] and isinstance(related, str) and related:
            fields["provider_order_id"] = related  # e.g. an unclear saved-wallet create
        self.ledger.update_order(pm_id, **fields)
        provider_amount = _dig(res, "amount", "value")
        payload = {"rail": order["rail"], "order_id": fields.get("provider_order_id", order["provider_order_id"]), "capture_id": capture_id,
                   "amount": order["amount"], "provider_amount": provider_amount, "previous_status": prev,
                   "source": "webhook", "event_id": event_id}
        if provider_amount is not None and _decimal(provider_amount) != Decimal(order["amount"]):
            payload["amount_mismatch"] = True
        # Captured after we had released its budget: the mandate may now be over its limit.
        # Should never happen; recorded loudly so it can be investigated.
        released = prev not in COMMITTED_STATES
        self.ledger.append_event("payment.capture_after_release" if released else "payment.captured", payload,
                                 order["mandate_id"], payload["order_id"] or pm_id)
        if released:
            log.error("PayPal captured order %s after its budget was released (%s)", pm_id, prev)
        return {"action": "recorded_capture", "previous_status": prev}

    def _wh_capture_denied(self, res: dict, event_id: str) -> dict:
        order = self._order_for_payment(res)
        if not order:
            return {"action": "ignored", "reason": "no matching order"}
        prev = order["status"]
        if prev == "outcome_unknown":  # the unclear payment never happened
            moved = self.ledger.transition(order["payment_mandate_id"], prev, status="failed")
        elif prev == "captured" and order["capture_id"] and res.get("id") == order["capture_id"]:
            # We recorded this capture while PayPal still had it PENDING; it was then denied,
            # so no money moved after all.
            moved = self.ledger.transition(order["payment_mandate_id"], prev, status="failed")
        elif prev == "capturing":  # the buyer can still be asked to pay
            moved = self.ledger.transition(order["payment_mandate_id"], prev, status="awaiting_approval")
        else:
            return {"action": "none", "status": prev}
        if moved:
            self.ledger.append_event("payment.capture_denied", {"previous_status": prev, "event_id": event_id},
                                     order["mandate_id"], order["provider_order_id"] or order["payment_mandate_id"])
        return {"action": "recorded_denial" if moved else "none", "previous_status": prev}

    def _wh_money_returned(self, res: dict, event_id: str, event_type: str) -> dict:
        """Refund or chargeback. Audit only: the amount stays counted against the budget
        (never over-spends). Giving budget back on refunds is a product decision (roadmap #12)."""
        order = self._order_for_payment(res)
        if not order:
            return {"action": "ignored", "reason": "no matching order"}
        self.ledger.append_event(event_type, {"provider_id": res.get("id"), "amount": _dig(res, "amount", "value"),
                                              "status": res.get("status"), "event_id": event_id},
                                 order["mandate_id"], order["provider_order_id"] or order["payment_mandate_id"])
        return {"action": "recorded", "event": event_type}

    # ------------------------------------------------------------------ housekeeping
    # ------------------------------------------------------------------ Razorpay (UPI and card) webhooks
    UPI_EVENTS = ("payment.authorized", "order.paid", "payment.captured")
    RAZORPAY_RAILS = ("upi", "card")  # one Razorpay account, one webhook, for both

    def handle_upi_event(self, event: Any) -> dict:
        """A Razorpay webhook whose signature was verified. The buyer approved in their UPI
        app or with their bank, possibly without coming back to us: finish the approval the
        way the return page would. complete_approval re-checks the mandate, asks Razorpay and
        captures, so the event's own contents are never trusted for money; it only names the order."""
        if not isinstance(event, dict):
            return {"ignored": "not an event"}
        kind = event.get("event")
        payment = _dig(event, "payload", "payment", "entity") or {}
        order_id = (payment.get("order_id") if isinstance(payment, dict) else None) or _dig(event, "payload", "order", "entity", "id")
        if kind not in self.UPI_EVENTS or not isinstance(order_id, str):
            return {"ignored": kind}
        order = self.ledger.get_order(order_id)
        if not order or order["rail"] not in self.RAZORPAY_RAILS:
            return {"ignored": "unknown order"}
        self.ledger.append_event("payment.webhook", {"rail": order["rail"], "event_type": kind,
                                                     "payment_id": payment.get("id") if isinstance(payment, dict) else None},
                                 order["mandate_id"], order_id)
        if order["status"] == "captured":
            return {"handled": kind, "status": "captured"}
        return {"handled": kind, "status": self.complete_approval(order_id)["status"]}

    def cleanup(self, now: datetime | None = None) -> dict:
        """Periodic housekeeping, run by app.cleanup_job. Safe to call any time, from any process.

        - Drop nonces old enough that their requests can no longer pass the freshness
          check (not logged: it changes no mandate, order or money).
        - Release budget held by orders that can no longer turn into a payment: stuck
          `reserved` orders and approvals that were never given.
        - Ask the payment provider what happened to `outcome_unknown` payments and record the answer.

        It never starts a payment, and every order change is conditional on the status it
        read, so it cannot overwrite a capture or another sweeper that got there first.
        """
        now = now or utcnow()
        result = {"nonces_pruned": self.ledger.prune_nonces(now - NONCE_RETENTION),
                  "webhooks_pruned": self.ledger.prune_webhooks(now - WEBHOOK_RETENTION),
                  "orders_expired": 0, "outcomes_held": 0, "outcomes_resolved": 0}
        for order in self.ledger.orders_in_status(("reserved", "awaiting_approval", "capturing", "outcome_unknown")):
            try:
                key = self._sweep_order(order, now)
            except Exception:  # one bad order (or a provider hiccup) must not stop the rest
                log.exception("sweeping order %s failed", order["payment_mandate_id"])
                continue
            if key:
                result[key] += 1
        return result

    def _sweep_order(self, order: dict, now: datetime) -> str | None:
        """Move one stale order on, if it is safe to. Returns the result counter to bump."""
        pm_id, mandate_id, status = order["payment_mandate_id"], order["mandate_id"], order["status"]
        age = now - datetime.fromisoformat(order["created_at"])  # since the purchase
        in_status = now - datetime.fromisoformat(order["updated_at"])  # since its last change

        if status == "reserved" and age > STUCK_AFTER:
            # The process died between reserving budget and hearing back from the provider.
            maybe_wallet = order["vault_payment"]
            if maybe_wallet is None:  # row from before vault_payment existed: guess cautiously
                row = self.ledger.get_mandate(mandate_id)
                maybe_wallet = self.vault_enabled and not order["step_up"] and row and row["vault_id"]
            if maybe_wallet:  # the provider may have charged the saved wallet before the crash
                if self.ledger.transition(pm_id, "reserved", status="outcome_unknown"):
                    self.ledger.append_event("payment.outcome_unknown", {"reason": "process stopped during a saved-wallet payment", "amount": order["amount"]}, mandate_id, pm_id)
                    return "outcomes_held"
            elif self.ledger.transition(pm_id, "reserved", status="expired"):
                self.ledger.append_event("order.expired", {"reason": "stuck before the payment provider answered", "amount": order["amount"]}, mandate_id, pm_id)
                return "orders_expired"

        elif status == "awaiting_approval" and age > self.approval_timeout + APPROVAL_GRACE:
            # Never approved. Without our capture call no money moves, so release the budget.
            if self.ledger.transition(pm_id, "awaiting_approval", status="expired"):
                self.ledger.append_event("order.expired", {"reason": "not approved in time", "amount": order["amount"]}, mandate_id, order["provider_order_id"])
                return "orders_expired"

        elif status in ("outcome_unknown", "capturing") and in_status > OUTCOME_CHECK_DELAY and order["provider_order_id"]:
            # Ask the provider (read only). Without an order id there's nothing safe to ask:
            # re-sending the payment could charge now. Those wait for webhooks or a human.
            res = self.rail_for(order).lookup(order["provider_order_id"])
            if res is None:
                return None  # the provider gave us this id, so a 404 means something odd: keep holding
            if res.status == "COMPLETED":
                moved = self.ledger.transition(pm_id, status, status="captured", capture_id=res.capture_id)
                outcome = "captured"
            elif res.status in _NOT_CAPTURED:
                # A stalled capture goes back to waiting (the approval timeout still applies);
                # an unclear saved-wallet payment that never happened has failed.
                moved = self.ledger.transition(pm_id, status, status="awaiting_approval" if status == "capturing" else "failed")
                outcome = "not_captured"
            else:
                return None
            if moved:
                self.ledger.append_event("payment.outcome_resolved", {"rail": order["rail"], "outcome": outcome, "provider_status": res.status, "capture_id": res.capture_id, "amount": order["amount"]}, mandate_id, order["provider_order_id"])
                return "outcomes_resolved"
        return None

    def cancel(self, provider_order_id: str) -> dict:
        order = self.ledger.get_order(provider_order_id)
        if not order:
            raise KeyError(provider_order_id)
        # Conditional, so a capture that lands at the same moment is never overwritten.
        # Only `awaiting_approval` can be cancelled: `reserved` orders have no provider id yet,
        # and `capturing`/`outcome_unknown` may already have moved money.
        if self.ledger.transition(order["payment_mandate_id"], "awaiting_approval", status="cancelled"):
            self.ledger.append_event("payment.cancelled", {"order_id": provider_order_id}, order["mandate_id"], provider_order_id)
            return _result("cancelled", order_id=provider_order_id)
        current = self.ledger.get_order(provider_order_id)
        return _result(current["status"] if current else order["status"], order_id=provider_order_id,
                       reasons=["This order can no longer be cancelled."])

    # ------------------------------------------------------------------ evidence
    def evidence(self, provider_order_id: str) -> dict:
        """Everything needed to settle a dispute about this payment, verifiable offline."""
        order = self.ledger.get_order(provider_order_id)
        if not order:
            raise KeyError(provider_order_id)
        mandate = self.ledger.get_mandate(order["mandate_id"])
        if not mandate:  # an order always has its mandate; a damaged database is a missing record, not a crash
            raise KeyError(provider_order_id)
        intent_payload, user_did = self.verify_mandate(mandate)
        cart_payload, merchant_did = verify_jws(order["cart_jws"], expected_signer=self.merchant.identity.did)
        req_payload, agent_did = verify_jws(order["request_jws"])
        return {
            "rail": order["rail"],
            "provider_order_id": provider_order_id,
            "capture_id": order["capture_id"],
            "status": order["status"],
            "amount": order["amount"],
            "currency": order["currency"],
            "payment_mandate_id": order["payment_mandate_id"],
            "decision": json.loads(order["decision"]),
            "intent_mandate": {"signed_by": user_did, "jws": mandate["jws"], "payload": intent_payload},
            "cart_mandate": {"signed_by": merchant_did, "jws": order["cart_jws"], "payload": cart_payload},
            "agent_request": {"signed_by": agent_did, "jws": order["request_jws"], "payload": req_payload},
            "hash_links": {
                "intent_hash": sha256_hex(mandate["jws"]),
                "cart_hash": sha256_hex(order["cart_jws"]),
                "payment_mandate_id_matches": sha256_hex(sha256_hex(mandate["jws"]) + sha256_hex(order["cart_jws"])) == order["payment_mandate_id"],
            },
            "audit_events": self.ledger.events(ref=provider_order_id) + self.ledger.events(ref=order["payment_mandate_id"]),
            "audit_chain": self.ledger.verify_chain(),
            "generated_at": utcnow().isoformat(),
        }
