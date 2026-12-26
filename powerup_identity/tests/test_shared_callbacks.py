"""Exercise both apps' real allauth callback flows without contacting providers."""

import json
from threading import local
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialApp, SocialToken
from allauth.socialaccount.providers.apple.apple_session import (
    APPLE_SESSION_COOKIE_NAME,
)
from allauth.socialaccount.providers.apple.client import AppleOAuth2Client
from allauth.socialaccount.providers.apple.views import AppleOAuth2Adapter
from django.contrib.sites.models import Site
from django.core.cache import cache
from django.test import Client

from crush_lu import signals
from crush_lu.models import CrushProfile, OAuthState
from maxlooking.models import MaxLookingConsent
from powerup_identity.routing import STAGING

LOGIN = "/accounts/login/"
EMAIL = "callback-member@example.org"
UID = "123456"
TOKEN_HOSTS = {
    "apple": "appleid.apple.com",
    "google": "oauth2.googleapis.com",
    "microsoft": "login.microsoftonline.com",
    "facebook": "graph.facebook.com",
}
PROFILE_HOSTS = {
    "google": "www.googleapis.com",
    "microsoft": "graph.microsoft.com",
    "facebook": "graph.facebook.com",
}
pytestmark = [
    pytest.mark.django_db,
    pytest.mark.parametrize("host", [STAGING.host, STAGING.maxlooking]),
    pytest.mark.parametrize("provider", TOKEN_HOSTS),
]


@pytest.fixture
def browser(host, settings, monkeypatch):
    settings.SITE_ID = None
    settings.DJANGO_ENV = "staging"
    settings.POWERUP_ID_DASHBOARD_ENABLED = True
    settings.POWERUP_ID_SOCIAL_PROVIDERS = set(TOKEN_HOSTS)
    monkeypatch.setattr(signals, "_thread_local", local())
    cache.clear()
    Site.objects.clear_cache()
    yield Client(HTTP_HOST=host, enforce_csrf_checks=True)
    cache.clear()
    Site.objects.clear_cache()


@pytest.fixture
def app(provider):
    app = SocialApp.objects.create(
        provider=provider,
        name="Fixture",
        client_id="fixture-client",
        secret="fixture-secret",
        key="fixture-team",
        settings={"certificate_key": "fixture"},
    )
    for domain in (STAGING.host, STAGING.maxlooking, STAGING.crush):
        site, _ = Site.objects.get_or_create(domain=domain, defaults={"name": domain})
        app.sites.add(site)
    return app


@pytest.fixture
def exchanges(monkeypatch, provider, host, scenario):
    """Keep token parsing, complete_login and provider field extraction real."""
    calls = []
    claims = {
        "google": {"id": UID, "email": EMAIL, "verified_email": True},
        "apple": {"sub": UID, "email": EMAIL, "email_verified": True},
        "microsoft": {"id": UID, "mail": EMAIL, "userPrincipalName": EMAIL},
        "facebook": {"id": UID, "email": EMAIL},
    }[provider]

    def send(session, request, **kwargs):
        url = urlsplit(request.url)
        assert url.scheme == "https"
        response = requests.Response()
        response.status_code = 200
        response.headers["Content-Type"] = "application/json"
        if not calls:
            assert url.hostname == TOKEN_HOSTS[provider]
            assert url.path.endswith(("/token", "/access_token"))
            form = parse_qs(request.body or url.query)
            assert form["code"] == ["fixture-code"]
            assert form["client_id"] == ["fixture-client"]
            assert form["redirect_uri"] == [
                f"https://{host}/accounts/{provider}/login/callback/"
            ]
            calls.append("token")
            data = {"access_token": "fixture-token"}
            if provider == "apple":
                data["id_token"] = "fixture-identity"
            if scenario == "exchange_error":
                response.status_code = 400
                data = {"error": "invalid_grant"}
        else:
            assert calls == ["token"]
            assert url.hostname == PROFILE_HOSTS[provider]
            assert request.method == "GET"
            calls.append("profile")
            data = claims
        response._content = json.dumps(data).encode()
        return response

    monkeypatch.setattr(requests.Session, "send", send)
    if provider == "apple":
        # No real Apple signing key, identity token or public key lookup in tests.
        monkeypatch.setattr(
            AppleOAuth2Client, "generate_client_secret", lambda self: "fixture"
        )
        monkeypatch.setattr(
            AppleOAuth2Adapter,
            "get_verified_identity_data",
            staticmethod(lambda provider, token: claims),
        )
    return calls


def complete(browser, provider, host, scenario):
    start = f"/accounts/{provider}/login/"
    assert browser.get(LOGIN, secure=True).status_code == 200
    response = browser.post(
        start,
        {"csrfmiddlewaretoken": browser.cookies["csrftoken"].value},
        secure=True,
        HTTP_ORIGIN=f"https://{host}",
    )
    assert response.status_code == 302
    params = parse_qs(urlsplit(response.url).query)
    callback = start + "callback/"
    assert params["redirect_uri"] == [f"https://{host}{callback}"]
    state = params["state"][0]
    assert not OAuthState.objects.filter(state_id=state).exists()
    data = {"state": state}
    if scenario == "denied":
        data["error"] = "access_denied"
    else:
        data["code"] = "fixture-code"
    if provider != "apple":
        return browser.get(callback, data, secure=True)

    # A cross-site form_post lacks the Lax login session. Send the temporary
    # Apple cookie back alongside that session only on the same-site finish.
    post = Client(HTTP_HOST=host, enforce_csrf_checks=True)
    response = post.post(
        callback, data, secure=True, HTTP_ORIGIN="https://appleid.apple.com"
    )
    assert response.status_code == 302
    assert urlsplit(response.url).netloc == host
    assert urlsplit(response.url).path == callback + "finish/"
    browser.cookies[APPLE_SESSION_COOKIE_NAME] = post.cookies[
        APPLE_SESSION_COOKIE_NAME
    ].value
    finish = browser.get(response.url, secure=True)
    if scenario not in {"denied", "exchange_error"}:
        store = finish.wsgi_request.apple_login_session
        assert not store.exists(post.cookies[APPLE_SESSION_COOKIE_NAME].value)
    return finish


@pytest.mark.parametrize(
    "scenario",
    [
        "linked",
        "new",
        "email_collision",
        "denied",
        "exchange_error",
        "unverified",
        "inactive",
        "staff",
        "unverified_staff",
    ],
)
def test_shared_callback(
    browser, host, provider, scenario, app, exchanges, django_user_model, mailoutbox
):
    account = None
    if scenario != "new":
        user = django_user_model.objects.create_user(
            "member",
            EMAIL,
            "fixture-password",
            is_active=scenario != "inactive",
            is_staff=scenario in {"staff", "unverified_staff"},
        )
        EmailAddress.objects.create(
            user=user,
            email=EMAIL,
            verified=scenario not in {"unverified", "unverified_staff"},
            primary=True,
        )
        if scenario != "email_collision":
            account = SocialAccount.objects.create(
                user=user, provider=provider, uid=UID, extra_data={"original": True}
            )
            SocialToken.objects.create(app=app, account=account, token="initial")

    count = django_user_model.objects.count()
    response = complete(browser, provider, host, scenario)
    assert response.status_code == 302
    if scenario == "denied":
        assert exchanges == []
    elif scenario == "exchange_error" or provider == "apple":
        assert exchanges == ["token"]
    else:
        assert exchanges == ["token", "profile"]

    signup = host == STAGING.maxlooking and scenario == "new"
    assert django_user_model.objects.count() == count + int(signup)
    assert SocialAccount.objects.count() == int(account is not None or signup)
    assert not MaxLookingConsent.objects.exists()
    assert not CrushProfile.objects.exists()
    if signup:
        user = SocialAccount.objects.get(provider=provider, uid=UID).user
    # MaxLooking keeps its own moderation login. ID viewer sessions have no
    # Django authentication, including after a successful provider callback.
    view_only = scenario == "staff" and host == STAGING.host and provider != "apple"
    linked = scenario == "linked" or (
        scenario == "staff" and host == STAGING.maxlooking
    )
    if account:
        original_login = account.last_login
        account.refresh_from_db()
        token = SocialToken.objects.get(account=account)
        if linked and host == STAGING.maxlooking:
            assert token.token == "fixture-token"
            assert account.extra_data.get("sub" if provider == "apple" else "id") == UID
        else:
            assert token.token == "initial"
            assert account.extra_data == {"original": True}
            assert account.last_login == original_login
    if view_only:
        assert "_auth_user_id" not in browser.session
        assert response.url == "/account/"
        page = browser.get(response.url, secure=True)
        assert page.status_code == 200 and EMAIL.encode() in page.content
        assert page.wsgi_request.user.is_anonymous
        assert b"/account/password/" not in page.content
        assert not user.data_consent.crushlu_consent_given
    elif linked or signup:
        assert int(browser.session["_auth_user_id"]) == user.pk
        assert not user.data_consent.crushlu_consent_given
        if host == STAGING.host:
            assert response.url == "/account/"
            assert browser.get(response.url, secure=True).status_code == 200
            assert browser.session.get_expiry_age() == 900
        else:
            assert response.url == "/profile/"
            assert browser.get(response.url, secure=True).url == "/consent/"
    else:
        assert "_auth_user_id" not in browser.session
        if scenario == "email_collision" and host == STAGING.maxlooking:
            # allauth sends a private existing-account notice instead of
            # disclosing the collision or automatically connecting the UID.
            assert response.url == "/accounts/confirm-email/"
            assert len(mailoutbox) == 1
            assert mailoutbox[0].to == [EMAIL]
            assert "An account already exists" in mailoutbox[0].body
            assert f"https://{host}/accounts/password/reset/" in mailoutbox[0].body
        elif scenario == "inactive" and host == STAGING.maxlooking:
            assert response.url == "/accounts/inactive/"
        else:
            assert response.url == LOGIN
        if scenario == "email_collision":
            user.refresh_from_db()
            assert user.check_password("fixture-password")
