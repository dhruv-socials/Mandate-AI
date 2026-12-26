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
    # The demo branch: every payment goes through the offline checkout simulator, which moves no
    # money. There are no provider settings, so nothing here can reach a real payment provider.
    # Saving the buyer's wallet (simulated): later in-limit purchases pay without a step.
    vault_enabled: bool = _bool("VAULT_ENABLED", False)
    public_base_url: str = (os.getenv("PUBLIC_BASE_URL") or _vercel_url() or "http://localhost:8000").rstrip("/")
    # The demo runs one store, the US demo store (app/stores.py), at / and /us.
    default_store: str = "us"
    # Payment rails this server offers, in order of preference. A new mandate signs one of
    # them: the first that can charge the store's currency, unless the person picks another.
    payment_rails: tuple[str, ...] = tuple(r.strip().lower() for r in os.getenv("PAYMENT_RAILS", "paypal").split(",") if r.strip())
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
    # How often the background cleanup job runs (app/cleanup_job.py). 0 turns it off.
    cleanup_interval_seconds: float = float(os.getenv("CLEANUP_INTERVAL_SECONDS", "300"))
    # An order not approved on PayPal within this time expires and its budget is released.
    approval_timeout_minutes: float = float(os.getenv("APPROVAL_TIMEOUT_MINUTES", "180"))
    # The demo store's catalogue.
    catalog_path: Path = Path(os.getenv("CATALOG_PATH", str(_DATA / "catalog.json")))


settings = Settings()
