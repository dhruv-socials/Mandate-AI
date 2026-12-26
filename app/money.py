"""Amounts as people read them, in the deployment's currency."""
from __future__ import annotations

from decimal import Decimal

SYMBOLS = {"USD": "$", "INR": "₹", "EUR": "€", "GBP": "£"}


def money_text(amount: str | Decimal, currency: str) -> str:
    """$1,234.50, or ₹1,23,456.00 with Indian digit grouping (lakh, crore)."""
    value = Decimal(str(amount)).quantize(Decimal("0.01"))
    whole, cents = f"{abs(value):.2f}".split(".")
    if currency == "INR" and len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        pairs: list[str] = []
        while len(head) > 2:
            pairs.insert(0, head[-2:])
            head = head[:-2]
        whole = ",".join([head, *pairs, tail])
    else:
        whole = f"{int(whole):,}"
    symbol = SYMBOLS.get(currency, "")
    sign = "-" if value < 0 else ""
    return f"{sign}{symbol}{whole}.{cents}" if symbol else f"{sign}{whole}.{cents} {currency}"
