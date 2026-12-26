"""Payment rails: the providers that move the money, behind one interface (base.PaymentRail).

The gateway checks every purchase against the signed mandate first, then hands it to the rail
the mandate names. Adding a provider means adding a rail here; the checks don't change.
"""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from ..config import settings
from .base import NOT_CAPTURED, OrderResult, PaymentError, PaymentRail
from .mock import MockRail, MockUPI
from .paypal import MockPayPal, PayPalError, SandboxPayPal, make_paypal
from .razorpay import RazorpayError, RazorpayUPI

__all__ = ["NOT_CAPTURED", "MockPayPal", "MockRail", "MockUPI", "OrderResult", "PayPalError", "PaymentError",
           "PaymentRail", "RazorpayError", "RazorpayUPI", "SandboxPayPal", "default_rail", "make_paypal", "make_rails", "make_upi"]

KNOWN = ("upi", "paypal")


def make_upi(data_dir: Path | None = None, site_url: str | None = None) -> MockUPI | RazorpayUPI:
    """The UPI rail: Razorpay in test mode (UPI_MODE=test), or the offline mock."""
    if settings.upi_mode == "test":
        # An approved payment we never capture is refunded shortly after the approval window
        # (plus the sweeper's grace) has closed.
        return RazorpayUPI(settings.razorpay_key_id, settings.razorpay_key_secret, base_url=settings.razorpay_base_url,
                           webhook_secret=settings.razorpay_webhook_secret,
                           hold_minutes=int(settings.approval_timeout_minutes) + 20, site_url=site_url)
    if settings.upi_mode != "mock":
        raise PaymentError(f"UPI_MODE={settings.upi_mode!r} is not available; use mock or test")
    return MockUPI(data_dir / "mock_upi.db" if data_dir is not None else None, site_url=site_url)


def make_rails(data_dir: Path | None = None, names: tuple[str, ...] | None = None, *,
               site_url: str | None = None) -> dict[str, PaymentRail]:
    """The rails a store offers (PAYMENT_RAILS), in order of preference. site_url is the store's
    address (e.g. {PUBLIC_BASE_URL}/in), which approve and return links point at."""
    makers: dict[str, Callable[[Path | None, str | None], PaymentRail]] = {"upi": make_upi, "paypal": make_paypal}
    rails: dict[str, PaymentRail] = {}
    for name in names if names is not None else settings.payment_rails:
        if name not in makers:
            raise PaymentError(f"Unknown payment rail {name!r}. Options: {', '.join(KNOWN)}")
        rails[name] = makers[name](data_dir, site_url)
    if not rails:
        raise PaymentError("PAYMENT_RAILS names no rail")
    return rails


def default_rail(rails: dict[str, PaymentRail], currency: str) -> str | None:
    """The first offered rail that can charge in this currency, or None if none can."""
    return next((name for name, rail in rails.items() if currency in rail.currencies), None)
