"""No offer of the web app to someone who is signing in from an app.

The apps sign in through a tab of the phone's browser, opened at
``/api/mobile/<platform>/auth/handoff/``. Chrome offers to install the web app
on any page that links a manifest, so a member of the Play Store app was asked
to install Crush.lu a second time in the middle of the sign-in (Tom, 2026-12-29).
"""

import time

import pytest
from allauth.socialaccount.models import SocialApp
from django.contrib.sites.models import Site

from crush_lu.mobile_auth import SESSION_KEY
from crush_lu.tests.test_prompt_queue import _make_eligible_member

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

MANIFEST_LINK = 'rel="manifest"'
REDIRECT = {"redirect_uri": "crushlu://auth"}
# How each app opens the tab: (platform, query).
APPS = {
    "android-shell": ("android", REDIRECT),
    "flutter-android": ("android", {**REDIRECT, "code_challenge": "a" * 43}),
    "ios-shell": ("ios", REDIRECT),
    "flutter-ios": ("ios", {**REDIRECT, "code_challenge": "a" * 43}),
}


@pytest.fixture
def crush_client(client, settings):
    settings.IOS_AUTH_REDIRECT_URIS = ["crushlu://auth"]
    settings.ANDROID_AUTH_REDIRECT_URIS = ["crushlu://auth"]
    settings.ALLOWED_HOSTS = [*settings.ALLOWED_HOSTS, "crush.lu"]
    client.defaults["HTTP_HOST"] = "crush.lu"
    app = SocialApp.objects.create(
        provider="google", name="Google", client_id="test-id", secret="test-secret"
    )
    app.sites.set(Site.objects.all())
    return client


def _html(response):
    assert response.status_code == 200
    return response.content.decode()


def _open_login_tab(crush_client, app):
    platform, query = APPS[app]
    return crush_client.get(f"/api/mobile/{platform}/auth/handoff/", query, follow=True)


@pytest.mark.parametrize("app", APPS)
def test_pages_of_the_login_tab_link_no_manifest(crush_client, app):
    login = _open_login_tab(crush_client, app)
    assert login.redirect_chain
    assert "/accounts/google/login/" in _html(login)
    assert MANIFEST_LINK not in _html(login)
    # The pages a member can reach from there, still signed out.
    for path in ("/accounts/google/login/", "/en/signup/", "/accounts/password/reset/"):
        assert MANIFEST_LINK not in _html(crush_client.get(path, follow=True)), path


@pytest.mark.parametrize("app", APPS)
def test_member_in_the_login_tab_sees_no_install_card(crush_client, app):
    _open_login_tab(crush_client, app)
    flag = crush_client.session[SESSION_KEY]
    crush_client.force_login(_make_eligible_member("tab@example.com"))
    session = crush_client.session
    session[SESSION_KEY] = flag
    session.save()
    html = _html(crush_client.get("/en/events/"))
    assert MANIFEST_LINK not in html
    assert 'id="pwa-install-banner"' not in html
    assert "js/pwa-install" not in html


def test_website_visitor_keeps_the_offer(crush_client):
    assert MANIFEST_LINK in _html(crush_client.get("/accounts/login/"))
    crush_client.force_login(_make_eligible_member("web@example.com"))
    html = _html(crush_client.get("/en/events/"))
    assert MANIFEST_LINK in html
    assert 'id="pwa-install-banner"' in html


def test_offer_returns_after_an_abandoned_login_tab(crush_client):
    _open_login_tab(crush_client, "android-shell")
    session = crush_client.session
    session[SESSION_KEY] = {**session[SESSION_KEY], "expires": time.time() - 1}
    session.save()
    assert MANIFEST_LINK in _html(crush_client.get("/accounts/login/"))


def test_offer_returns_once_the_sign_in_is_done(crush_client):
    _open_login_tab(crush_client, "android-shell")
    crush_client.force_login(_make_eligible_member("done@example.com"))
    back = crush_client.get("/api/mobile/android/auth/handoff/", REDIRECT)
    assert back["Location"].startswith("crushlu://auth?")
    html = _html(crush_client.get("/en/events/"))
    assert MANIFEST_LINK in html
    assert 'id="pwa-install-banner"' in html


def test_manifest_names_the_android_app(crush_client, settings):
    """Chrome then makes no offer on any page while that app is installed."""
    settings.ANDROID_APP_PACKAGE = "lu.crush.app.staging"
    manifest = crush_client.get("/manifest.json").json()
    assert manifest["related_applications"] == [
        {"platform": "play", "id": "lu.crush.app.staging"}
    ]
    # Whoever has no app is still offered the web app.
    assert manifest["prefer_related_applications"] is False
