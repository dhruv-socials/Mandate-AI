"""Cards in the Indian store, in the browser: the form's Pays with choice, the signed record, and
the approval step that opens the card checkout. On a server of its own, so the shared one keeps its data."""
from collections.abc import Iterator

import pytest

from tests.browser.conftest import App, _running_server

pytestmark = pytest.mark.browser


@pytest.fixture(scope="module")
def india(tmp_path_factory) -> Iterator[str]:
    with _running_server(tmp_path_factory.mktemp("card")) as base:
        yield f"{base}/in"


def test_a_mandate_signed_to_pay_by_card_is_paid_at_the_card_checkout(browser, india):
    a = App(browser, india, 1440, 900, "light")
    try:
        a.open("mandates")
        a.page.click("#v-mandates [data-new-mandate]")
        a.page.wait_for_selector("#drawer:not([hidden])")
        assert a.page.is_checked('input[name="payment_rail"][value="upi"]')  # UPI is the default
        a.page.click('.toggle-chip:has(input[value="card"])')
        a.page.click("#drawer [type=submit]")
        a.page.wait_for_selector("#drawer", state="hidden")
        a.go("mandates")
        assert "Card" in a.page.inner_text("#v-mandates .record")

        a.page.evaluate("""async () => {
            const s = await (await fetch("api/state")).json();
            await fetch("api/purchase", {method: "POST", headers: {"Content-Type": "application/json"},
              body: JSON.stringify({mandate_id: s.mandates[0].id, product_id: "gro-rice-5kg"})});
        }""")
        a.open("approvals")
        a.page.click("[data-approve]")
        a.page.wait_for_selector("#drawer:not([hidden])")
        assert "The card checkout opens next" in a.page.inner_text("#drawer")
        a.page.click("#drawer a.btn-paypal:has-text('Pay by card')")
        a.page.wait_for_selector("text=Card checkout simulator")
        a.page.click("button[value=approve]")
        a.page.wait_for_function("document.documentElement.dataset.app === 'ready'")
        a.page.wait_for_selector("#toasts :text('paid by card')")
        assert a.errors == []
    finally:
        a.context.close()
