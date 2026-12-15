"""Playwright: UX Wave 4 WP7b footer and FAQ behaviour in a real browser.

* Signed-in phones keep help, legal links and imprint in the drawer, with a
  compact footer fallback if scripts fail. Desktop keeps the full footer.
* 1-10 — the Support FAQ items open on tap.

Excluded from the default run (``-m "not playwright"`` in pytest.ini). Run:
    pytest -m playwright crush_lu/tests/test_ux_wave4_support_footer_playwright.py -n 0
"""

import json

import pytest

pytest.importorskip("playwright")

from django.conf import settings  # noqa: E402
from django.test import Client  # noqa: E402

pytestmark = [pytest.mark.playwright, pytest.mark.django_db(transaction=True)]

PHONE = {"width": 390, "height": 844}
DESKTOP = {"width": 1440, "height": 900}
DECLINED = json.dumps({"essential": True, "analytics": False, "marketing": False})


def _member_page(browser, live_server, viewport, *, javascript=True):
    from crush_lu.tests.test_profile_edit_connect_card import _make_member

    user = _make_member("wp7b-pw@example.com")
    client = Client()
    client.force_login(user)
    context = browser.new_context(viewport=viewport, java_script_enabled=javascript)
    context.add_cookies(
        [
            {
                "name": settings.SESSION_COOKIE_NAME,
                "value": client.cookies[settings.SESSION_COOKIE_NAME].value,
                "url": live_server.url,
            },
            {"name": "cookie_consent", "value": DECLINED, "url": live_server.url},
        ]
    )
    page = context.new_page()
    page.goto(f"{live_server.url}/en/support/")
    page.wait_for_load_state("load")
    return page


def test_member_phone_footer_fallback_clears_tabs_without_js(browser, live_server):
    page = _member_page(browser, live_server, PHONE, javascript=False)
    compact = page.locator("footer nav[aria-label]").first
    page.evaluate("() => window.scrollTo(0, document.documentElement.scrollHeight)")
    page.wait_for_timeout(400)
    assert compact.is_visible()
    links = compact.locator("a")
    assert links.count() == 4
    nav_top = page.evaluate(
        "() => document.querySelector('.bottom-nav').getBoundingClientRect().top"
    )
    last_line = page.evaluate(
        "() => document.querySelector('footer nav[aria-label] p')"
        ".getBoundingClientRect().bottom"
    )
    assert last_line <= nav_top, (last_line, nav_top)
    # The footer itself clears the tabs. Don't reserve a second bar above it.
    assert page.locator("main.mobile-main").evaluate(
        "main => parseFloat(getComputedStyle(main).paddingBottom) <= 24"
    )
    # The full four-column footer stays desktop-only for members.
    assert not page.locator("footer .grid").first.is_visible()


def test_member_phone_drawer_keeps_support_legal_and_imprint(browser, live_server):
    page = _member_page(browser, live_server, PHONE)
    assert not page.locator("footer.site-footer-member").is_visible()
    trigger = page.get_by_role("button", name="Open menu")
    trigger.click()
    panel = page.locator("#mobile-drawer-panel")
    panel.wait_for(state="visible")
    assert trigger.get_attribute("aria-expanded") == "true"
    for path in (
        "support",
        "privacy-policy",
        "terms-of-service",
        "child-safety-standards",
    ):
        link = panel.locator(f'a[href="/en/{path}/"]').first
        link.scroll_into_view_if_needed()
        assert link.is_visible()
        assert link.bounding_box()["height"] >= 44
    assert "10 rue des Bons Malades" in panel.inner_text()
    page.keyboard.press("Escape")
    panel.wait_for(state="hidden")

    # FAQ items open on tap.
    first = page.locator("details").first
    assert first.get_attribute("open") is None
    first.locator("summary").click()
    assert first.get_attribute("open") is not None


def test_member_desktop_footer_is_the_full_footer(browser, live_server):
    page = _member_page(browser, live_server, DESKTOP)
    assert not page.locator("footer nav[aria-label]").first.is_visible()
    assert page.locator("footer .grid").first.is_visible()
