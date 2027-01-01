"""Runtime configuration, read from environment variables (see .env.example)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

try:  # optional: load a local .env if python-dotenv is installed
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover
    pass


_DATA = Path(__file__).resolve().parent.parent / "data"


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env(name: str, default: str = "") -> str:
    """A setting pasted into a dashboard, without the spaces or line break a copy often brings."""
    return os.getenv(name, default).strip()


def _mode(name: str, default: str) -> str:
    return _env(name, default).lower()


def _vercel_url() -> str:
    """The site's own address on Vercel, when PUBLIC_BASE_URL isn't set: the production
    domain in production, otherwise the branch's preview address."""
    if os.getenv("VERCEL_ENV") == "production":
        host = os.getenv("VERCEL_PROJECT_PRODUCTION_URL", "")
    else:
        host = os.getenv("VERCEL_BRANCH_URL") or os.getenv("VERCEL_URL", "")
    return f"https://{host}" if host else ""


@dataclass(frozen=True)
class Settings:
    paypal_mode: str = _mode("PAYPAL_MODE", "mock")  # "mock" or "sandbox"
    paypal_client_id: str = _env("PAYPAL_CLIENT_ID")
    paypal_client_secret: str = _env("PAYPAL_CLIENT_SECRET")
    paypal_base_url: str = _env("PAYPAL_BASE_URL", "https://api-m.sandbox.paypal.com")
    # Id of the webhook registered for {PUBLIC_BASE_URL}/paypal/webhook. Empty = webhooks rejected.
    paypal_webhook_id: str = _env("PAYPAL_WEBHOOK_ID")
    # A sandbox personal (buyer) account to show on the payment step, so visitors can approve
    # without an account of their own. Shown to everyone: only ever a sandbox login.
    paypal_sandbox_buyer_email: str = _env("PAYPAL_SANDBOX_BUYER_EMAIL")
    paypal_sandbox_buyer_password: str = _env("PAYPAL_SANDBOX_BUYER_PASSWORD")
    # Saving the buyer's PayPal wallet requires "Save payment methods" to be enabled
    # for the sandbox app. Off by default: every order then goes through PayPal approval.
    vault_enabled: bool = _bool("VAULT_ENABLED", False)
    # Each browser gets a private sandbox: its own mandates, orders and signing key, and a
    # "Start over" button. On by default on Vercel (the public demo); off elsewhere, where the
    # web app and the MCP server share the one demo user.
    visitor_sandboxes: bool = _bool("VISITOR_SANDBOXES", bool(os.getenv("VERCEL")))
    public_base_url: str = (os.getenv("PUBLIC_BASE_URL") or _vercel_url() or "http://localhost:8000").rstrip("/")
    # The server runs two stores (app/stores.py): the Indian store at /in, the product being
    # built, and the US demo at /us. This one answers paths without a prefix, and / opens it.
    default_store: str = os.getenv("DEFAULT_STORE", "in").strip().lower()
    # Payment rails this server offers, in order of preference. A new mandate signs one of
    # them: the first that can charge the store's currency, unless the person picks another.
    payment_rails: tuple[str, ...] = tuple(r.strip().lower() for r in os.getenv("PAYMENT_RAILS", "upi,card,paypal").split(",") if r.strip())
    # "mock": an offline UPI checkout simulator. "test": real UPI checkout through Razorpay test mode.
    upi_mode: str = _mode("UPI_MODE", "mock")
    # Cards through the same Razorpay account: "mock" or "test". Follows UPI_MODE unless set.
    card_mode: str = _mode("CARD_MODE", _mode("UPI_MODE", "mock"))
    # Razorpay test keys (dashboard > Account & Settings > API keys); only rzp_test_ keys are accepted.
    razorpay_key_id: str = _env("RAZORPAY_KEY_ID")
    razorpay_key_secret: str = _env("RAZORPAY_KEY_SECRET")
    razorpay_base_url: str = _env("RAZORPAY_BASE_URL", "https://api.razorpay.com")
    # Secret of the webhook registered for {PUBLIC_BASE_URL}/in/upi/webhook (UPI and card events). Empty = webhooks rejected.
    razorpay_webhook_secret: str = _env("RAZORPAY_WEBHOOK_SECRET")
    brand_name: str = os.getenv("BRAND_NAME", "Mandate Demo Store")

    anthropic_api_key: str = os.getenv("ANTHROPIC_API_KEY", "")
    anthropic_model: str = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5-5")
    agent_max_turns: int = int(os.getenv("AGENT_MAX_TURNS", "12"))
    hardened_prompt: bool = _bool("HARDENED_PROMPT", True)

    # Demo mode: everyone using the app is the built-in demo user, whose keys the server
    # holds. There are no accounts yet, so with it off the user API answers 401.
    demo_mode: bool = _bool("DEMO_MODE", True)

    # Key-encryption key that seals the server's signing keys in the database (base64 of
    # 32 random bytes: python -m app.keystore new-kek). Empty: demo mode generates one in
    # DATA_DIR/keys/kek; without demo mode the app refuses to start.
    mandate_kek: str = os.getenv("MANDATE_KEK", "")
    data_dir: Path = Path(os.getenv("DATA_DIR", "./var"))
    # Postgres for the records (postgres://...; Vercel's Neon integration sets it). Empty: SQLite
    # files in DATA_DIR. With Postgres each store keeps its tables in the schema
    # {DATABASE_SCHEMA_PREFIX}{store code}, so several deployments can share one database.
    database_url: str = os.getenv("DATABASE_URL", "").strip()
    database_schema_prefix: str = os.getenv("DATABASE_SCHEMA_PREFIX", "store_").strip().lower()
    # The secret Vercel Cron sends to /api/cron/cleanup. Empty: that endpoint refuses every call.
    cron_secret: str = os.getenv("CRON_SECRET", "").strip()
    # How often the background cleanup job runs (app/cleanup_job.py). 0 turns it off.
    cleanup_interval_seconds: float = float(os.getenv("CLEANUP_INTERVAL_SECONDS", "300"))
    # An order not approved on PayPal within this time expires and its budget is released.
    approval_timeout_minutes: float = float(os.getenv("APPROVAL_TIMEOUT_MINUTES", "180"))
    # The US store's catalogue. The Indian store's is data/catalog-in.json.
    catalog_path: Path = Path(os.getenv("CATALOG_PATH", str(_DATA / "catalog.json")))


settings = Settings()
