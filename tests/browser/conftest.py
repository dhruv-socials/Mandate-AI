"""Browser smoke tests: a real server on a free port, its own data folder, and one browser.

The server runs in mock PayPal mode with no Anthropic key, seeded through the API with one
mandate, a purchase waiting for approval, one that completed and one the gateway blocked.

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
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _seed(base: str) -> None:
    with httpx.Client(base_url=base, timeout=20) as c:
        m = c.post("/api/mandates", json={
            "description": "Kitchen restock for the month", "total_max": "120", "per_txn_max": "60",
            "step_up_above": "12", "max_quantity_per_item": 3, "valid_days": 30,
            "allowed_categories": ["groceries", "household"], "budget_period": "once",
        })
        m.raise_for_status()
        mandate_id = m.json()["mandate_id"]
        for product_id in ("gro-dal-2kg", "gro-rice-5kg", "gc-visa-500"):  # completes, waits, blocked
            c.post("/api/purchase", json={"mandate_id": mandate_id, "product_id": product_id, "quantity": 1})


@pytest.fixture(scope="session")
def server(tmp_path_factory) -> Iterator[str]:
    port = _free_port()
    env = {**os.environ, "DATA_DIR": str(tmp_path_factory.mktemp("data")), "PAYPAL_MODE": "mock",
           "ANTHROPIC_API_KEY": "", "DEMO_MODE": "1", "CLEANUP_INTERVAL_SECONDS": "0"}
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
    )
    base = f"http://127.0.0.1:{port}"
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
        _seed(base)
        yield base
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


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


@pytest.fixture
def app(browser, server):
    opened: list[App] = []

    def make(width: int = 1440, height: int = 900, theme: str = "light") -> App:
        a = App(browser, server, width, height, theme)
        opened.append(a)
        return a

    yield make
    for a in opened:
        a.context.close()
