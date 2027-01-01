"""The public demo's private sandboxes in the browser: a new visitor starts empty and private,
and Start over empties the demo again. On a server of its own with VISITOR_SANDBOXES on."""
from collections.abc import Iterator

import pytest

from tests.browser.conftest import App, _running_server

pytestmark = pytest.mark.browser


@pytest.fixture(scope="module")
def public_demo(tmp_path_factory) -> Iterator[str]:
    with _running_server(tmp_path_factory.mktemp("sandbox"), VISITOR_SANDBOXES="1") as base:
        yield f"{base}/in"


def test_a_visitor_starts_private_and_can_start_over(browser, public_demo):
    a = App(browser, public_demo, 1440, 900, "light")
    other = App(browser, public_demo, 1440, 900, "light")  # another browser: its own cookies
    try:
        a.open("home")
        assert "private to your browser" in a.page.inner_text("#v-home .onboard")
        a.page.click("#v-home [data-new-mandate]")
        a.page.wait_for_selector("#drawer:not([hidden])")
        a.page.click("#drawer [type=submit]")
        a.page.wait_for_selector("#drawer", state="hidden")
        a.page.wait_for_selector("#v-home .home-grid")

        other.open("home")
        assert other.page.is_visible("#v-home .onboard")  # the first browser's mandate isn't here

        a.go("profile")
        assert "Signs mandates with" in a.page.inner_text(".profile-sub")
        a.page.click("[data-reset-sandbox]")
        a.page.wait_for_selector("#drawer:not([hidden])")
        a.page.click("[data-reset-confirm]")
        a.page.wait_for_function("document.documentElement.dataset.app === 'ready' && !!document.querySelector('#v-home .onboard')")
        assert a.errors == [] and other.errors == []
    finally:
        a.context.close()
        other.context.close()
