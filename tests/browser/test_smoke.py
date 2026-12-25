"""The app in a real browser: every page loads, keyboard focus lands where it should, and
the checks that only a browser can see hold (layout on phones, the card in dark mode).
Run with `pytest -m browser tests/browser`; see conftest.py for the browser it uses."""

import pytest

pytestmark = pytest.mark.browser

ROUTES = ["home", "agent", "approvals", "activity", "mandates", "security", "profile"]


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("width,height", [(1440, 900), (390, 844)])
def test_every_page_loads_without_errors(app, theme, width, height):
    a = app(width, height, theme).open("home")
    for route in ROUTES:
        a.go(route)
        title = a.page.text_content("#page-title") or ""
        assert title.strip(), f"{route} has no heading"
    assert a.page.evaluate("document.documentElement.dataset.theme") == theme
    assert a.errors == []


def test_nav_enter_moves_focus_to_the_heading(app):
    a = app().open("home")
    a.page.focus('#nav a[data-nav="activity"]')
    a.page.keyboard.press("Enter")
    a.page.wait_for_selector("#v-activity:not([hidden])")
    a.page.wait_for_function("document.activeElement.id === 'page-title'")
    assert "Activity" in a.page.title()


def test_activity_filter_keeps_focus(app):
    a = app().open("activity")
    a.page.focus('[data-filter="paid"]')
    a.page.keyboard.press("Enter")
    a.page.wait_for_function("document.querySelector('[data-filter=\"paid\"]').getAttribute('aria-pressed') === 'true'")
    assert "filter=paid" in a.focused()


def test_receipt_drawer_makes_the_page_inert_and_gives_focus_back(app):
    a = app().open("activity")
    a.page.focus("#v-activity [data-open-order]")
    a.page.keyboard.press("Enter")
    a.page.wait_for_selector("#drawer:not([hidden])")
    assert a.page.evaluate("document.querySelector('.app').inert") is True
    a.page.keyboard.press("Escape")
    a.page.wait_for_selector("#drawer", state="hidden")
    assert "openOrder=" in a.focused()
    assert a.page.evaluate("document.querySelector('.app').inert") is False


def test_mandate_form_shows_the_error_under_the_field_and_posts_nothing(app):
    a = app().open("mandates")
    posts: list[str] = []
    a.page.on("request", lambda r: r.method == "POST" and posts.append(r.url))
    a.page.click("#v-mandates [data-new-mandate]")
    a.page.wait_for_selector("#drawer:not([hidden])")
    a.page.fill('input[name="per_txn_max"]', "500")
    a.page.fill('input[name="total_max"]', "100")
    a.page.click("#drawer [type=submit]")
    a.page.wait_for_selector(".form-error")
    assert a.page.get_attribute('input[name="per_txn_max"]', "aria-invalid") == "true"
    assert a.page.evaluate("document.activeElement.name") == "per_txn_max"
    assert posts == []


def test_decline_asks_first_and_keep_it_changes_nothing(app):
    a = app().open("approvals")
    posts: list[str] = []
    a.page.on("request", lambda r: r.method == "POST" and posts.append(r.url))
    assert "Lapses" in (a.page.text_content("#v-approvals .appr-meta") or "")
    a.page.click("#v-approvals [data-decline-ask]")
    a.page.wait_for_selector("#drawer:not([hidden])")
    assert a.page.text_content("#drawer-title") == "Decline this purchase?"
    a.page.click("#drawer [data-close]")
    a.page.wait_for_selector("#drawer", state="hidden")
    assert posts == []
    assert "declineAsk=" in a.focused()


def test_a_block_is_explained_in_plain_words_with_a_next_step(app):
    a = app().open("activity")
    a.page.click("#v-activity [data-open-denial]")
    a.page.wait_for_selector("#drawer .reasons")
    reasons = a.page.inner_text("#drawer .reasons")
    assert "no mandate allows" in reasons
    assert "gift_cards" not in reasons
    assert a.page.inner_text("#drawer .next-step").strip()


def test_activity_narrows_to_one_mandate_from_its_link(app):
    a = app().open("mandates")
    href = a.page.get_attribute(".mrow-end a.link", "href") or ""
    a.page.click(".mrow-end a.link")
    a.page.wait_for_selector("#v-activity:not([hidden])")
    assert href.endswith(a.page.input_value("#act-mandate") or "-")


def test_an_expired_mandate_is_shown_as_expired(app):
    a = app().open("mandates")
    a.page.evaluate("() => { const later = Date.now() + 400 * 864e5; Date.now = () => later; }")
    a.go("home")
    a.page.wait_for_function("/expired/i.test(document.querySelector('.home-notice')?.innerText || '')")
    a.go("mandates")
    buttons = a.page.eval_on_selector_all(".mandate-actions .btn", "els => els.map(e => e.textContent.trim())")
    assert "Renew" in buttons
    assert a.page.query_selector(".danger-zone") is None


def test_top_bar_fits_at_900(app):
    a = app(900, 800).open("home")
    right = a.page.evaluate("document.querySelector('#avatar').getBoundingClientRect().right")
    assert right <= 900


@pytest.mark.parametrize("width,height", [(320, 568), (390, 844)])
def test_phone_composer_sits_above_the_tab_bar(app, width, height):
    a = app(width, height).open("agent")
    box = a.page.evaluate("""() => ({ prompt: document.querySelector('#prompt-box').getBoundingClientRect().bottom,
                                     tabbar: document.querySelector('#tabbar').getBoundingClientRect().top })""")
    assert box["prompt"] <= box["tabbar"]


def test_phone_rows_wrap_instead_of_cutting_off(app):
    a = app(390, 844).open("activity")
    r = a.page.eval_on_selector("#act-list .row .row-sub",
                                "x => ({ ws: getComputedStyle(x).whiteSpace, cut: x.scrollWidth > x.clientWidth + 1 })")
    assert r == {"ws": "normal", "cut": False}


def test_the_card_stays_light_in_dark_mode(app):
    a = app(theme="dark").open("home")
    card = a.page.eval_on_selector("#v-home .mcard", "c => { const s = getComputedStyle(c); return [s.colorScheme, s.getPropertyValue('--ink').trim()] }")
    page_ink = a.page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--ink').trim()")
    assert card == ["light", "#141322"]
    assert page_ink.lower() != "#141322"


def test_an_indian_purchase_is_approved_over_upi_and_receipted_in_rupees(rupee_app):
    """Approve a waiting purchase in the Indian store: the sheet, the UPI simulator, the receipt."""
    a = rupee_app().open("approvals")
    assert "₹1,499.00" in (a.page.text_content("#v-approvals .appr-amt") or "")
    a.page.click("#v-approvals [data-approve]")
    a.page.wait_for_selector("#drawer:not([hidden])")
    a.page.click("#drawer a.btn-paypal")  # "Continue to UPI"
    a.page.wait_for_url("**/mock-upi/approve/**")
    assert "UPI checkout simulator" in a.page.title()
    assert "₹1,499.00" in a.page.inner_text("main") and "Annapurna Kirana Store" in a.page.inner_text("main")
    a.page.click("button[value=approve]")
    a.page.wait_for_function("document.documentElement.dataset.app === 'ready'")
    a.page.wait_for_selector(".toast", state="attached")
    assert "paid with UPI" in a.page.inner_text("#toasts")
    a.go("activity")
    a.page.click("#v-activity [data-open-order]")
    a.page.wait_for_selector("#drawer .receipt-amount")
    receipt = a.page.inner_text("#drawer")
    assert "₹1,499.00" in receipt and "Paid with" in receipt and "UPI" in receipt
    assert a.errors == []


def test_the_store_switch_moves_between_two_separate_stores(app):
    """The top bar names the store you're in; each store has its own currency and its own books."""
    a = app().open("activity")
    assert a.page.get_attribute("#store-switch [aria-current]", "href") == "/us/"
    assert "Prepaid Gift Card, $500" in a.page.inner_text("#v-activity")
    a.page.click("#store-switch a[href='/in/']")
    a.page.wait_for_url("**/in/")
    a.page.wait_for_function("document.documentElement.dataset.app === 'ready'")
    assert a.page.get_attribute("#store-switch [aria-current]", "href") == "/in/"
    assert "Indian store" in a.page.title() and "₹" in a.page.inner_text("#v-home")
    a.go("activity")
    assert "$500" not in a.page.inner_text("#v-activity")  # the US store's blocked gift card stays in the US store
    a.page.click("#env-card a[href='/us/']")  # the footer offers the other store too
    a.page.wait_for_url("**/us/")
    assert a.errors == []
