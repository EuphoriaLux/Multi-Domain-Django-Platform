"""The app's own buttons for LuxID, Google, Facebook, Microsoft and Apple."""

from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from allauth.socialaccount.models import SocialAccount, SocialApp
from django.contrib.sites.models import Site

from crush_lu.mobile_auth import SESSION_KEY
from crush_lu.tests.test_facebook_sign_in import CHROME, _facebook_page
from crush_lu.tests.test_mobile_auth_handoff_chain import (
    User,
    _finish_provider_login,
    _follow_until_scheme_redirect,
)
from crush_lu.tests.test_mobile_auth_handoff_chain import crush_client as crush_client
from crush_lu.tests.test_mobile_auth_handoff_chain import google_user as google_user

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

PAGES = {
    "apple": "appleid.apple.com",
    "facebook": "www.facebook.com",
    "google": "accounts.google.com",
    "luxid": "login.luxid.example",
    "microsoft": "login.microsoftonline.com",
}


@pytest.fixture
def providers(google_user):
    for name in PAGES:
        if name == "google":
            continue
        app = SocialApp.objects.create(
            provider=name,
            name=name,
            client_id=f"{name}-id",
            secret="secret",
            settings={"server_url": f"https://{PAGES[name]}"},
        )
        app.sites.set(Site.objects.all())


def _tap(client, provider, platform="android", headers=None, **query):
    """The browser that the app opens when a member taps a button."""
    query = {
        "redirect_uri": "crushlu://auth",
        "code_challenge": "a" * 43,
        "provider": provider,
        **query,
    }
    return client.get(
        f"/api/mobile/{platform}/auth/handoff/", query, headers=headers or {}
    )


def _config(client):
    return client.get("/api/app/v1/config/").json()["signInWith"]


def _is_sign_in_page(response):
    page = urlsplit(response["Location"])
    return response.status_code == 302 and (page.netloc, page.path) in [
        ("", "/accounts/login/"),
        ("", "/en/login/"),
    ]


def test_the_app_learns_the_buttons_of_the_websites_sign_in_page(
    crush_client, providers, settings
):
    settings.MEMBER_APP_API_ENABLED = True
    assert _config(crush_client) == [
        "luxid",
        "apple",
        "facebook",
        "google",
        "microsoft",
    ]
    SocialApp.objects.exclude(provider="google").delete()
    assert _config(crush_client) == ["google"]


@pytest.mark.parametrize("platform", ["android", "ios"])
@pytest.mark.parametrize("name", PAGES)
def test_a_tap_leads_straight_to_the_providers_page(
    crush_client, providers, name, platform
):
    config = {
        "authorization_endpoint": "https://login.luxid.example/authorize",
        "token_endpoint": "https://login.luxid.example/token",
    }
    with patch("django.core.cache.cache.get", return_value=config):
        response = _tap(crush_client, name, platform)
    page = urlsplit(response["Location"])
    assert (response.status_code, page.netloc) == (302, PAGES[name])
    callback = parse_qs(page.query)["redirect_uri"][0]
    assert callback.endswith(f"crush.lu/accounts/{name}/login/callback/")


@pytest.mark.parametrize("platform", ["android", "ios"])
def test_the_way_back_ends_in_the_app(crush_client, google_user, platform):
    page = urlsplit(_tap(crush_client, "google", platform)["Location"])
    state = parse_qs(page.query)["state"][0]
    hops = _follow_until_scheme_redirect(
        crush_client, _finish_provider_login(crush_client, state)
    )
    assert hops[-1].startswith("crushlu://auth?code=")
    assert crush_client.session["_auth_user_id"] == str(google_user.pk)
    # Coming back must not lead to Google once more.
    assert all("provider=" not in hop for hop in hops)


def test_android_chrome_keeps_facebooks_page_in_the_browser(crush_client, providers):
    response = _tap(crush_client, "facebook", headers={"user-agent": CHROME})
    assert _facebook_page(response["Location"]).startswith("https://www.facebook.com/")


@pytest.mark.parametrize("provider", ["myspace", ""])
def test_otherwise_the_sign_in_page_opens(crush_client, google_user, provider):
    assert _is_sign_in_page(_tap(crush_client, provider))
    assert SESSION_KEY in crush_client.session


def test_chrome_calls_a_page_that_an_app_opened_cross_site(crush_client, google_user):
    """Seen in Chrome 113 on Android 14, so that header can't be the one to ask."""
    response = _tap(crush_client, "google", headers={"sec-fetch-site": "cross-site"})
    assert urlsplit(response["Location"]).netloc == "accounts.google.com"


def test_nothing_is_ever_linked_to_who_is_signed_in(crush_client, google_user):
    SocialAccount.objects.all().delete()
    somebody = User.objects.create_user("somebody", "somebody@example.com")
    crush_client.force_login(somebody)
    page = _tap(crush_client, "google", anew="1", process="connect")["Location"]
    _finish_provider_login(crush_client, parse_qs(urlsplit(page).query)["state"][0])
    assert SocialAccount.objects.get().user == google_user


def test_signed_in_in_the_browser_already(crush_client, google_user):
    crush_client.force_login(google_user)
    response = _tap(crush_client, "google")
    assert response["Location"].startswith("crushlu://auth?code=")


def test_after_signing_out_in_the_app_the_member_picks_the_account(
    crush_client, google_user
):
    somebody = User.objects.create_user("somebody", "somebody@example.com")
    crush_client.force_login(somebody)

    page = urlsplit(_tap(crush_client, "google", anew="1")["Location"])
    query = parse_qs(page.query)
    assert page.netloc == "accounts.google.com"
    assert query["prompt"] == ["select_account"]

    response = _finish_provider_login(crush_client, query["state"][0])
    hops = _follow_until_scheme_redirect(crush_client, response)
    assert hops[-1].startswith("crushlu://auth?code=")
    assert crush_client.session["_auth_user_id"] == str(google_user.pk)
