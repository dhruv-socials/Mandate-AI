"""Browser smoke tests: a real server on a free port, its own data folder, and one browser.

The server runs in mock mode with no Anthropic key. Both its stores are seeded through the API:
the US store (/us) with one mandate, a purchase waiting for approval, one that completed and one
the gateway blocked; the Indian store (/in) with one rupee mandate and a purchase waiting.

The browser is, in order: CHROME_PATH, the installed Chrome, or Playwright's own Chromium
(`playwright install chromium`). With none available the tests skip, unless REQUIRE_BROWSER=1
(as in CI), which turns a missing browser into a failure.
"""

import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _seed(base: str, mandate: dict, products: tuple[str, ...]) -> None:
    with httpx.Client(base_url=base, timeout=20) as c:
        m = c.post("/api/mandates", json={"max_quantity_per_item": 3, "valid_days": 30, "budget_period": "once",
                                         "allowed_categories": ["groceries", "household"], **mandate})
        m.raise_for_status()
        mandate_id = m.json()["mandate_id"]
        for product_id in products:
            c.post("/api/purchase", json={"mandate_id": mandate_id, "product_id": product_id, "quantity": 1})


@contextmanager
def _running_server(data_dir: Path, **env_extra: str) -> Iterator[str]:
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    # PUBLIC_BASE_URL: the checkout simulators' links must come back to this server
    env = {**os.environ, "DATA_DIR": str(data_dir), "PAYPAL_MODE": "mock", "UPI_MODE": "mock", "ANTHROPIC_API_KEY": "", "DEMO_MODE": "1",
           "CLEANUP_INTERVAL_SECONDS": "0", "PUBLIC_BASE_URL": base, **env_extra}
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
    )
    try:
        for _ in range(100):
            if proc.poll() is not None:
                raise RuntimeError(f"server exited: {proc.stderr.read().decode(errors='replace') if proc.stderr else ''}")
            try:
                if httpx.get(f"{base}/healthz", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.2)
        else:
            raise RuntimeError("server did not start")
        yield base
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


@pytest.fixture(scope="session")
def site(tmp_path_factory) -> Iterator[str]:
    """One server with both stores seeded."""
    with _running_server(tmp_path_factory.mktemp("data")) as base:
        # The US store, paid with PayPal: one paid-or-waiting, one waiting and one blocked purchase
        _seed(f"{base}/us", {"description": "Kitchen restock for the month", "total_max": "120", "per_txn_max": "60",
                             "step_up_above": "12"}, ("gro-dal-2kg", "gro-rice-5kg", "gc-visa-500"))
        # The Indian store: rupees, the Indian catalogue, paid with UPI. One purchase waiting
        _seed(f"{base}/in", {"description": "Kirana for the month", "total_max": "12000", "per_txn_max": "6000",
                             "step_up_above": "1200"}, ("gro-rice-5kg",))
        yield base


@pytest.fixture(scope="session")
def server(site) -> str:
    return f"{site}/us"


@pytest.fixture(scope="session")
def rupee_server(site) -> str:
    return f"{site}/in"


def _launch(pw):
    required = os.getenv("REQUIRE_BROWSER") == "1"
    attempts = []
    if os.getenv("CHROME_PATH"):
        attempts.append({"executable_path": os.environ["CHROME_PATH"]})
    attempts += [{"channel": "chrome"}, {}]
    errors = []
    for kw in attempts:
        try:
            return pw.chromium.launch(headless=True, **kw)
        except Exception as exc:  # noqa: BLE001 (try the next one)
            errors.append(f"{kw or 'bundled chromium'}: {str(exc).splitlines()[0]}")
    msg = "no browser for the UI tests: " + "; ".join(errors)
    if required:
        pytest.fail(msg)
    pytest.skip(msg)


@pytest.fixture(scope="session")
def browser():
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as pw:
        b = _launch(pw)
        yield b
        b.close()


class App:
    """One page of the app, with the console errors it logged."""

    def __init__(self, browser, base: str, width: int, height: int, theme: str):
        self.base = base
        self.context = browser.new_context(viewport={"width": width, "height": height},
                                           is_mobile=width < 600, has_touch=width < 600)
        # the theme, and motion off so nothing is caught mid-animation
        self.context.add_init_script(
            f"localStorage.setItem('mandate.theme', '{theme}');"
            "localStorage.setItem('mandate.profile', JSON.stringify({motion: false}));"
        )
        self.page = self.context.new_page()
        self.page.emulate_media(reduced_motion="reduce")
        self.errors: list[str] = []
        self.page.on("console", lambda m: m.type == "error" and self.errors.append(m.text))
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))

    def open(self, route: str) -> "App":
        self.page.goto(f"{self.base}/#/{route}")
        self.page.wait_for_function("document.documentElement.dataset.app === 'ready'")
        self.page.evaluate("document.fonts.ready")
        return self

    def go(self, route: str) -> None:
        """Move within the app, as a link would."""
        self.page.evaluate(f"location.hash = '#/{route}'")
        self.page.wait_for_selector(f"#v-{route.split('?')[0]}:not([hidden])")

    def focused(self) -> str:
        return self.page.evaluate("""() => { const a = document.activeElement;
          if (!a || a === document.body) return 'BODY';
          if (a.id) return '#' + a.id;
          const d = Object.entries(a.dataset).map(([k, v]) => `${k}=${v}`).join(',');
          return a.tagName + (d ? `[${d}]` : a.name ? `[name=${a.name}]` : ''); }""")


def _app_factory(browser, base: str):
    opened: list[App] = []

    def make(width: int = 1440, height: int = 900, theme: str = "light") -> App:
        a = App(browser, base, width, height, theme)
        opened.append(a)
        return a

    return make, opened


@pytest.fixture
def app(browser, server):
    make, opened = _app_factory(browser, server)
    yield make
    for a in opened:
        a.context.close()


@pytest.fixture
def rupee_app(browser, rupee_server):
    make, opened = _app_factory(browser, rupee_server)
    yield make
    for a in opened:
        a.context.close()
