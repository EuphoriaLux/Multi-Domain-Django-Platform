"""Signing out in the app must not leave the phone's browser signed in.

Two clients stand for the two cookie jars on one phone: ``browser`` is the login
sheet (which shares Safari's or Chrome's cookies), ``app`` is the app's WebView.
"""

from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client

from crush_lu.models import IOSNativeAuthCode
from crush_lu.native_sign_out import ISSUER_SESSION_KEY

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

User = get_user_model()
CALLBACK = "crushlu://auth"


@pytest.fixture(params=["ios", "android"])
def platform(request, settings):
    settings.IOS_AUTH_REDIRECT_URIS = [CALLBACK]
    settings.ANDROID_AUTH_REDIRECT_URIS = [CALLBACK]
    return request.param


def _user(name):
    return User.objects.create_user(
        username=f"{name}@example.com",
        email=f"{name}@example.com",
        password="test-pass-123",
    )


@pytest.fixture
def member(db):
    return _user("sign-out")


@pytest.fixture
def browser(member):
    client = Client(HTTP_HOST="crush.lu")
    client.force_login(member)
    return client


@pytest.fixture
def app():
    return Client(HTTP_HOST="crush.lu")


def _handoff(client, platform):
    return client.get(
        f"/api/mobile/{platform}/auth/handoff/", {"redirect_uri": CALLBACK}
    )


def _sign_in(browser, app, platform):
    """What the shells do: get a code in the browser, redeem it in the app."""
    callback = _handoff(browser, platform)["Location"]
    code = parse_qs(urlparse(callback).query)["code"][0]
    response = app.get(f"/api/mobile/{platform}/auth/complete/{code}/")
    assert response.status_code == 302
    return code


def _signed_in(client):
    return "_auth_user_id" in client.session


def _asks_for_login(response):
    return response.status_code == 302 and "/login/" in response["Location"]


def test_login_after_signing_out_in_the_app_asks_for_an_account(browser, app, platform):
    _sign_in(browser, app, platform)
    assert _signed_in(app)

    app.post("/en/logout/")

    assert not _signed_in(app)
    assert _asks_for_login(_handoff(browser, platform))


def test_a_browser_signed_in_before_the_app_was_opened_is_signed_out_too(
    browser, app, platform
):
    # force_login in the fixture is exactly that: no handoff started this login.
    _sign_in(browser, app, platform)

    app.post("/en/logout/")

    assert not _signed_in(browser)


def test_signing_out_in_the_browser_leaves_the_app_signed_in(browser, app, platform):
    _sign_in(browser, app, platform)

    browser.post("/en/logout/")

    assert _signed_in(app)


def test_other_devices_stay_signed_in(browser, app, platform, member):
    laptop = Client(HTTP_HOST="crush.lu")
    laptop.force_login(member)
    _sign_in(browser, app, platform)

    app.post("/en/logout/")

    assert _signed_in(laptop)


def test_someone_else_signed_in_since_is_left_alone(browser, app, platform):
    _sign_in(browser, app, platform)
    # Same browser session row, now another account.
    other = _user("sign-out-other")
    session = browser.session
    session["_auth_user_id"] = str(other.pk)
    session.save()

    app.post("/en/logout/")

    assert _signed_in(browser)


def test_signing_in_again_links_the_new_browser_login(browser, app, platform, member):
    _sign_in(browser, app, platform)
    app.post("/en/logout/")
    browser.force_login(member)
    _sign_in(browser, app, platform)

    app.post("/en/logout/")

    assert _asks_for_login(_handoff(browser, platform))


def test_a_page_session_made_from_the_app_ends_the_whole_chain(browser, app, platform):
    """A session can issue codes too; the chain goes back to the browser."""
    _sign_in(browser, app, platform)
    page = Client(HTTP_HOST="crush.lu")
    _sign_in(app, page, platform)

    page.post("/en/logout/")

    assert not _signed_in(app)
    assert not _signed_in(browser)


def test_sign_out_still_works_when_the_cache_lost_the_link(browser, app, platform):
    callback = _handoff(browser, platform)["Location"]
    code = parse_qs(urlparse(callback).query)["code"][0]
    cache.clear()
    app.get(f"/api/mobile/{platform}/auth/complete/{code}/")
    assert _signed_in(app)
    assert ISSUER_SESSION_KEY not in app.session

    app.post("/en/logout/")

    assert not _signed_in(app)


def test_sign_out_survives_an_error_while_ending_the_login(browser, app, platform):
    _sign_in(browser, app, platform)

    with patch(
        "crush_lu.native_sign_out.end_issuing_sessions", side_effect=RuntimeError
    ):
        app.post("/en/logout/")

    assert not _signed_in(app)


def test_the_browser_session_key_never_leaves_the_server(browser, app, platform):
    response = _handoff(browser, platform)

    assert browser.session.session_key not in response["Location"]


def test_a_code_issued_without_a_request_has_no_link(app, platform, member):
    code = IOSNativeAuthCode.issue(member, CALLBACK)

    app.get(f"/api/mobile/{platform}/auth/complete/{code}/")

    assert _signed_in(app)
    assert ISSUER_SESSION_KEY not in app.session
