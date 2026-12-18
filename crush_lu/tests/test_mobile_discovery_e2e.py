from urllib.parse import urlparse

import pytest
from django.core.cache import cache
from playwright.sync_api import expect

from .test_mobile_discovery import fill, make_event, poll


@pytest.mark.playwright
@pytest.mark.django_db(transaction=True)
def test_mobile_states(page, live_server_url, tmp_path):
    page.route(
        "**/*",
        lambda route: (
            route.continue_()
            if urlparse(route.request.url).hostname
            == urlparse(live_server_url).hostname
            else route.abort()
        ),
    )
    page.set_viewport_size({"width": 360, "height": 740})

    def check(state):
        cache.clear()
        page.goto(live_server_url + "/en/")
        page.screenshot(path=str(tmp_path / f"{state}.png"))
        expect(page.locator(f'[data-home-state="{state}"]')).to_be_visible()
        expect(page.locator("[data-discovery-action]")).to_be_in_viewport()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    check("empty")
    expect(page.locator(".compact-consent")).to_be_visible()
    page.locator("#cookie-btn-decline").click()
    poll()
    check("poll")
    page.set_viewport_size({"width": 390, "height": 844})
    fill(make_event())
    check("full")
    new = make_event("Quiz Night | Café Saga, Belval", days=9)
    check("open")
    page.locator("[data-discovery-action]").click()
    assert f"/events/{new.pk}/" in page.url
