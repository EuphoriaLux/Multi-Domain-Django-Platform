"""Browser check for the Connect subnav on the narrowest phones (UX Wave 4 ·
WP10, PR #1091 review). Font metrics determine whether the four FR tabs
and counts fit at 320px. A freshly loaded Chats page must start
with its current tab fully visible, not clipped at ``scrollLeft = 0``.

Run with:
    pytest crush_lu/tests/test_ux_wave4_connect_nav_playwright.py -m playwright
"""

import pytest

pytest.importorskip("playwright")

from crush_lu.tests.test_connect_review_choice_playwright import (  # noqa: E402
    _log_in,
)
from crush_lu.tests.test_crush_connect import _grant_consent, _make_user  # noqa: E402
from crush_lu.tests.test_ux_wave4_connect_nav import _connect_activity  # noqa: E402

pytestmark = [pytest.mark.playwright, pytest.mark.django_db(transaction=True)]


@pytest.mark.parametrize("width", [320, 280])
def test_current_tab_is_visible_on_narrow_phones_fr(page, live_server, settings, width):
    settings.CRUSH_CONNECT_LAUNCHED = True
    me = _make_user(username="nav_pw_320")
    _connect_activity(me)
    _grant_consent(me)
    _log_in(page, live_server, me)
    page.set_viewport_size({"width": width, "height": 640})

    response = page.goto(f"{live_server.url}/fr/crush-connect/week/chats/")
    assert response is not None and response.ok
    page.wait_for_load_state("load")

    nav = page.locator("nav.connect-local-nav")
    tab = nav.locator('a[aria-current="page"]')
    assert tab.inner_text().startswith("Chats")
    strip, current = nav.bounding_box(), tab.bounding_box()
    overflow = nav.evaluate("n => n.scrollWidth - n.clientWidth")

    if width == 280:
        # Exercise the scroll path even on machines where all four tabs fit at 320px.
        assert overflow > 0
    if overflow > 0:
        assert nav.evaluate("n => n.scrollLeft") > 0
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert current["x"] >= strip["x"] - 0.5
    assert current["x"] + current["width"] <= strip["x"] + strip["width"] + 0.5
