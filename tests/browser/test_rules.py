"""The optional mandate rules in the browser: the form's More rules section, the signed record,
and the circuit breaker's paused notice. On a server of its own, so the shared one keeps its data."""
from collections.abc import Iterator

import httpx
import pytest

from tests.browser.conftest import App, _running_server

pytestmark = pytest.mark.browser


@pytest.fixture(scope="module")
def india(tmp_path_factory) -> Iterator[str]:
    with _running_server(tmp_path_factory.mktemp("rules")) as base:
        yield f"{base}/in"


def test_more_rules_are_signed_and_shown_in_rupees(browser, india):
    a = App(browser, india, 1440, 900, "light")
    try:
        a.open("mandates")
        a.page.click("#v-mandates [data-new-mandate]")
        a.page.wait_for_selector("#drawer:not([hidden])")
        sign = a.page.evaluate("getComputedStyle(document.querySelector('.money-field'), '::before').content")
        assert sign == '"₹"'  # not a dollar sign in the Indian store
        assert not a.page.is_visible('input[name="max_purchases_per_day"]')  # closed until opened
        a.page.click(".more-rules > summary")
        assert "India Standard Time" in a.page.inner_text(".more-rules")
        assert a.page.input_value('input[name="pause_after_blocks"]') == "5"
        a.page.fill('input[name="max_purchases_per_day"]', "2")
        a.page.fill('input[name="cap_groceries"]', "2500")
        a.page.click('.toggle-chip:has(input[value="fresh-basket"])')
        a.page.click("#drawer [type=submit]")
        a.page.wait_for_selector("#drawer", state="hidden")
        a.go("mandates")
        record = a.page.inner_text("#v-mandates .record")
        assert "Purchases a day" in record and "0 made today" in record
        assert "Groceries limit" in record and "₹2,500.00" in record
        assert "Annapurna Kirana Store" in record and "After 5 blocked attempts" in record
        assert a.errors == []
    finally:
        a.context.close()


def test_a_paused_agent_is_shown_on_home_and_resumed(browser, india):
    with httpx.Client(base_url=india, timeout=20) as c:
        m = c.post("/api/mandates", json={"description": "Pauses fast", "total_max": "6000", "per_txn_max": "3000", "step_up_above": "2000",
                                         "allowed_categories": ["groceries"], "pause_after_blocks": 1}).json()["mandate_id"]
        c.post("/api/purchase", json={"mandate_id": m, "product_id": "elec-laptop"})  # blocked once: paused
    a = App(browser, india, 1440, 900, "light")
    try:
        a.open("home")
        a.page.wait_for_selector(".home-notice.is-stop")
        assert "Your agent is paused" in a.page.inner_text(".home-notice")
        a.page.click(".home-notice [data-resume]")
        a.page.wait_for_selector(".home-notice.is-stop", state="detached")
        assert "can buy again" in a.page.inner_text("#toasts")
        assert a.errors == []
    finally:
        a.context.close()
