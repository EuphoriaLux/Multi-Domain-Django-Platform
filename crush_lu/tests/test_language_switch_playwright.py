"""Exercise the language controls on both prefixed and neutral routes."""

import pytest
from playwright.sync_api import expect

pytestmark = [pytest.mark.playwright, pytest.mark.django_db(transaction=True)]


@pytest.fixture
def origin(live_server, settings):
    settings.DEBUG = True
    settings.SESSION_COOKIE_SECURE = False
    settings.CSRF_COOKIE_SECURE = False
    url = live_server.url.replace("localhost", "crush.localhost")
    settings.CSRF_TRUSTED_ORIGINS = [url]
    return url


def test_reset_language_switch_stays_on_allauth_route(page, origin):
    page.set_extra_http_headers({"Accept-Language": "en"})
    page.goto(origin + "/fr/login/")
    page.locator('a[href="/accounts/password/reset/"]').click()
    expect(page.locator("h1")).to_contain_text("Réinitialisez votre mot de passe")
    menu = page.locator('[x-data="languageSwitcher"]').first
    menu.locator("button[aria-haspopup]").click()
    menu.locator('form:has(input[value="de"]) button').click()
    expect(page.locator("h1")).to_contain_text("Setze dein Passwort zurück")
    expect(page).to_have_url(origin + "/accounts/password/reset/")


@pytest.mark.parametrize("saved_language", [None, "en"])
def test_mobile_language_switch_preserves_a_single_query_string(
    page, origin, settings, saved_language
):
    page.set_viewport_size({"width": 390, "height": 844})
    cookie = settings.LANGUAGE_COOKIE_NAME
    if saved_language:
        page.context.add_cookies(
            [{"name": cookie, "value": saved_language, "url": origin}]
        )
    query = "?next=/fr/events/33/&source=site"
    page.goto(origin + "/fr/login/" + query)
    cookies = {c["name"]: c["value"] for c in page.context.cookies()}
    assert cookies[cookie] == (saved_language or "fr")
    page.locator(".discovery-nav select").select_option("de")
    expect(page).to_have_url(origin + "/de/login/" + query)
    expect(page.locator("html")).to_have_attribute("lang", "de")
    cookies = {c["name"]: c["value"] for c in page.context.cookies()}
    assert cookies[cookie] == "de"
