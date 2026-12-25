"""The stores one server runs: the US store at /us and the Indian store at /in.

Each store has its own currency, catalogue and data folder (its own mandates, orders, audit
log, keys and simulated payment records), and its own gateway (container.get_gateway). A
request picks its store by its path prefix; the web app strips the prefix and records the
store in a context variable for the request. Paths without a prefix use DEFAULT_STORE.
"""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from . import config

_DATA = Path(__file__).resolve().parent.parent / "data"


@dataclass(frozen=True)
class Store:
    code: str          # the path prefix without its slash: "us", "in"
    name: str          # "US store"
    short: str         # "US", for the store switch
    currency: str      # every mandate signed in this store is in this currency
    catalog_path: Path
    subdir: str        # data folder under DATA_DIR; "" = DATA_DIR itself

    @property
    def prefix(self) -> str:
        return f"/{self.code}"


def stores() -> dict[str, Store]:
    """Every store, in the order the app lists them. Read fresh so a reloaded config counts."""
    s = config.settings
    return {
        # The US store keeps DATA_DIR itself, so data from before stores existed stays in it.
        "us": Store("us", "US store", "US", "USD", s.catalog_path, ""),
        "in": Store("in", "Indian store", "India", "INR", _DATA / "catalog-in.json", "in"),
    }


def default_store() -> Store:
    all_stores = stores()
    return all_stores.get(config.settings.default_store) or all_stores["us"]


def by_currency(currency: str) -> Store | None:
    return next((st for st in stores().values() if st.currency == currency), None)


_current: ContextVar[str | None] = ContextVar("mandate_store", default=None)


def current_store() -> Store:
    """The store of the request being handled; the default store outside a request."""
    code = _current.get()
    return stores()[code] if code else default_store()


def use_store(code: str | None):
    """Make `code` the current store; returns the token for _current.reset()."""
    return _current.set(code)


def reset_store(token) -> None:
    _current.reset(token)


def split_path(path: str) -> tuple[str | None, str]:
    """('in', '/api/state') for '/in/api/state'; (None, path) when it names no store."""
    for code in stores():
        if path == f"/{code}" or path.startswith(f"/{code}/"):
            return code, path[len(code) + 1:]
    return None, path
