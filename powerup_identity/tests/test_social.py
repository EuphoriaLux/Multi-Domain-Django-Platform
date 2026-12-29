from threading import local
from urllib.parse import parse_qs, urlsplit

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialApp, SocialToken
from allauth.socialaccount.providers.apple.client import AppleOAuth2Client
from allauth.socialaccount.providers.apple.views import AppleOAuth2Adapter
from allauth.socialaccount.providers.facebook.views import FacebookOAuth2Adapter
from allauth.socialaccount.providers.google.views import GoogleOAuth2Adapter
from allauth.socialaccount.providers.microsoft.views import MicrosoftGraphOAuth2Adapter
from django.contrib.sites.models import Site
from django.core.cache import cache
from django.test import Client

from crush_lu import signals
from crush_lu.models import CrushProfile, OAuthState
from crush_lu.providers.luxid.views import LuxIDOAuth2Adapter
from maxlooking.models import MaxLookingConsent
from powerup_identity.routing import PRODUCTION, STAGING

HOST = STAGING.host

pytestmark = pytest.mark.django_db
LOGIN = "/accounts/login/"
START = "/accounts/google/login/"
ADAPTERS = {
    "google": GoogleOAuth2Adapter,
    "facebook": FacebookOAuth2Adapter,
    "microsoft": MicrosoftGraphOAuth2Adapter,
    "apple": AppleOAuth2Adapter,
    "luxid": LuxIDOAuth2Adapter,
}


@pytest.fixture
def portal_client(settings, monkeypatch):
    # Product signup signals keep origin flags on the worker thread. Seed
    # existing links outside any previous test's Crush signup context.
    monkeypatch.setattr(signals, "_thread_local", local())
    settings.SITE_ID = None
    settings.DJANGO_ENV = "staging"
    settings.POWERUP_ID_DASHBOARD_ENABLED = True
    settings.POWERUP_ID_SOCIAL_PROVIDERS = set(ADAPTERS)
    monkeypatch.setattr(
        LuxIDOAuth2Adapter,
        "openid_config",
        {
            "authorization_endpoint": "https://login-uat.luxid.lu/authorize",
            "token_endpoint": "https://login-uat.luxid.lu/token",
        },
    )
    cache.clear()
    Site.objects.clear_cache()
    yield Client(HTTP_HOST=HOST)
    cache.clear()
    Site.objects.clear_cache()


def configure(key, host=HOST):
    site, _ = Site.objects.get_or_create(domain=host, defaults={"name": host})
    app = SocialApp.objects.create(
        provider=key,
        name=key,
        client_id="pilot",
        secret="test",
        key="test",
        settings={
            "certificate_key": "fixture",
            "server_url": "https://login-uat.luxid.lu",
        },
    )
    app.sites.add(site)
    return app


def begin(client, key, host=HOST):
    path = f"/accounts/{key}/login/"
    response = client.post(
        path + "?process=connect&next=https://crush.lu/&scope=bogus", secure=True
    )
    params = parse_qs(urlsplit(response.url).query)
    assert params["client_id"] == ["pilot"]
    assert params["redirect_uri"] == [f"https://{host}{path}callback/"]
    assert "bogus" not in response.url
    state = params["state"][0]
    assert not OAuthState.objects.filter(state_id=state).exists()
    return state


def finish(client, key, monkeypatch, state):
    adapter = ADAPTERS[key]
    monkeypatch.setattr(
        AppleOAuth2Client if key == "apple" else adapter,
        "get_access_token" if key == "apple" else "get_access_token_data",
        lambda *a, **kw: {"access_token": "sample", "id_token": "sample"},
    )
    claims = {
        "id": "123",
        "sub": "123",
        "email": "id@example.org",
        "email_verified": True,
        "mail": "id@example.org",
    }
    if key == "apple":
        monkeypatch.setattr(
            adapter, "get_verified_identity_data", lambda *a, **kw: claims
        )
    else:

        def complete(self, request, *args, **kwargs):
            return self.get_provider().sociallogin_from_response(request, claims)

        monkeypatch.setattr(adapter, "complete_login", complete)
    url = f"/accounts/{key}/login/callback/"
    data = {"code": "fixture", "state": state, "next": "https://crush.lu/"}
    if key == "apple":
        response = client.post(url, data, secure=True)
        assert urlsplit(response.url).path == url + "finish/"
        return client.get(response.url, secure=True)
    return client.get(url, data, secure=True)


@pytest.fixture
def member(django_user_model):
    user = django_user_model.objects.create_user("test", "id@example.org")
    EmailAddress.objects.create(
        user=user, email=user.email, verified=True, primary=True
    )
    return user


@pytest.mark.parametrize("key", ADAPTERS)
def test_linked_member(portal_client, key, monkeypatch, member):
    app = configure(key)
    account = SocialAccount.objects.create(
        user=member, provider=key, uid="123", extra_data={"original": True}
    )
    token = SocialToken.objects.create(account=account, app=app, token="unchanged")
    page = portal_client.get(LOGIN, secure=True)
    assert f'action="/accounts/{key}/login/"'.encode() in page.content
    assert page.content.count(b"Continue with ") == 1
    state = begin(portal_client, key)
    response = finish(portal_client, key, monkeypatch, state)
    assert response.url == "/account/"
    assert portal_client.get(response.url, secure=True).status_code == 200
    assert portal_client.session.get_expiry_age() == 900
    token.refresh_from_db()
    account.refresh_from_db()
    assert account.extra_data == {"original": True}
    assert token.token == "unchanged"
    assert not CrushProfile.objects.filter(user=member).exists()
    assert not MaxLookingConsent.objects.filter(user=member).exists()


@pytest.mark.parametrize(
    "reason", ["unknown", "staff_unlinked", "unverified", "inactive", "other_app"]
)
def test_no_signup_link_or_account_switch(portal_client, member, monkeypatch, reason):
    key = "facebook" if reason == "other_app" else "google"
    configure(key)
    if reason not in ("unknown", "staff_unlinked"):
        link = SocialAccount.objects.create(user=member, provider=key, uid="123")
        if reason == "other_app":
            SocialToken.objects.create(
                account=link, app=configure(key, "test.crush.lu"), token="fixture"
            )
    if reason == "staff_unlinked":
        member.is_staff = True
    if reason == "inactive":
        member.is_active = False
    member.save()
    if reason == "unverified":
        EmailAddress.objects.filter(user=member).update(verified=False)
    count = type(member).objects.count()
    response = finish(portal_client, key, monkeypatch, begin(portal_client, key))
    assert response.url == LOGIN
    assert "_auth_user_id" not in portal_client.session
    assert type(member).objects.count() == count
    assert SocialAccount.objects.filter(user=member).exists() == (
        reason not in ("unknown", "staff_unlinked")
    )


@pytest.mark.parametrize("role", ["is_staff", "is_superuser"])
@pytest.mark.parametrize(
    "change",
    ["unlink", "reassign_uid", "disable", "withdraw_app", "client_change", "logout"],
)
def test_staff_social_view(portal_client, member, monkeypatch, settings, role, change):
    setattr(member, role, True)
    member.save(update_fields=[role])
    app = configure("google")
    link = SocialAccount.objects.create(user=member, provider="google", uid="123")
    state = begin(portal_client, "google")
    response = finish(portal_client, "google", monkeypatch, state)
    assert response.url == "/account/"
    assert "_auth_user_id" not in portal_client.session
    assert portal_client.session.get_expiry_age() == 900
    page = portal_client.get(response.url, secure=True)
    assert page.status_code == 200 and member.email.encode() in page.content
    assert page.wsgi_request.user.is_anonymous
    assert b"/account/disconnect/" not in page.content
    assert portal_client.post(START, secure=True).status_code == 404
    if change == "unlink":
        link.delete()
    elif change == "reassign_uid":
        link.uid = "changed"
        link.save(update_fields=["uid"])
    elif change == "disable":
        settings.POWERUP_ID_SOCIAL_PROVIDERS = set()
    elif change == "withdraw_app":
        app.sites.clear()
    elif change == "client_change":
        app.client_id = "replacement"
        app.save(update_fields=["client_id"])
    else:
        assert portal_client.post("/accounts/logout/", secure=True).url == LOGIN
    assert portal_client.get("/account/", secure=True).url == LOGIN
    assert "_auth_user_id" not in portal_client.session


def test_progressive_buttons(portal_client, settings):
    configure("luxid", "test.crush.lu")
    configure("google")
    configure("facebook")
    settings.POWERUP_ID_SOCIAL_PROVIDERS = set()
    page = portal_client.get(LOGIN, secure=True).content
    assert b"Continue with" not in page and b"or use email" not in page
    assert page.count(b"Forgot password?") == 1
    assert portal_client.post(START, secure=True).status_code == 404
    settings.POWERUP_ID_SOCIAL_PROVIDERS = {"google", "luxid"}
    page = portal_client.get(LOGIN, secure=True).content
    assert b"Continue with Google" in page and page.count(b"Continue with") == 1
    assert portal_client.post("/accounts/luxid/login/", secure=True).status_code == 404
    assert portal_client.get(START, secure=True).status_code == 405
    assert (
        Client(HTTP_HOST=HOST, enforce_csrf_checks=True)
        .post(START, secure=True)
        .status_code
        == 403
    )
    settings.DJANGO_ENV = "production"
    assert portal_client.post(START, secure=True).status_code == 404


@pytest.mark.parametrize(
    "reason", ["hidden", "missing", "duplicate", "global", "apple", "luxid"]
)
def test_invalid_config(portal_client, settings, reason):
    key = reason if reason in ADAPTERS else "google"
    app = configure(key)
    if reason == "duplicate":
        configure(key)
    elif reason == "missing":
        app.secret = ""
    elif reason == "global":
        app.sites.clear()
        settings.SOCIALACCOUNT_PROVIDERS = {
            key: {"APP": {"client_id": "global", "secret": "test"}}
        }
    else:
        app.settings = {"hidden": reason == "hidden"}
    app.save()
    assert b"Continue with" not in portal_client.get(LOGIN, secure=True).content
    assert portal_client.post(f"/accounts/{key}/login/", secure=True).status_code == 404


def test_state_is_local_single_use_and_bound_to_app(
    portal_client, settings, member, monkeypatch
):
    app = configure("google")
    SocialAccount.objects.create(user=member, provider="google", uid="123")
    state = begin(portal_client, "google")
    assert finish(Client(HTTP_HOST=HOST), "google", monkeypatch, state).url == LOGIN
    configure("facebook")
    assert finish(portal_client, "facebook", monkeypatch, state).url == LOGIN
    app.client_id = "replacement"
    app.save()
    assert finish(portal_client, "google", monkeypatch, state).url == LOGIN
    app.client_id = "pilot"
    app.save()
    assert finish(portal_client, "google", monkeypatch, state).url == LOGIN
    state = begin(portal_client, "google")
    settings.POWERUP_ID_SOCIAL_PROVIDERS = set()
    assert finish(portal_client, "google", monkeypatch, state).status_code == 404
    assert "_auth_user_id" not in portal_client.session


def test_apple_recovery_does_not_assign_portal_client(portal_client, rf):
    from allauth.socialaccount.adapter import get_adapter

    app = configure("apple")
    site, _ = Site.objects.get_or_create(domain="test.crush.lu")
    request = rf.get("/", HTTP_HOST=site.domain, secure=True)
    request.site = site
    assert "apple" not in [p.id for p in get_adapter(request).list_providers(request)]
    assert list(app.sites.values_list("domain", flat=True)) == [HOST]
    # The existing product client remains available.
    product = configure("apple", site.domain)
    assert [
        p.app.pk
        for p in get_adapter(request).list_providers(request)
        if p.id == "apple"
    ] == [product.pk]


def test_cancel_consumes_state_and_keeps_recovery(portal_client, monkeypatch, member):
    configure("google")
    SocialAccount.objects.create(user=member, provider="google", uid="123")
    state = begin(portal_client, "google")
    result = portal_client.get(
        START + "callback/",
        {"state": state, "error": "access_denied", "error_description": "private"},
        secure=True,
    )
    assert result.url == LOGIN
    page = portal_client.get(LOGIN, secure=True).content
    assert b"private" not in page and b"reset your password" in page
    assert finish(portal_client, "google", monkeypatch, state).url == LOGIN
    assert "_auth_user_id" not in portal_client.session


def test_google_form_preserves_origin_and_requires_csrf(portal_client):
    configure("google")
    client = Client(HTTP_HOST=HOST, enforce_csrf_checks=True)
    page = client.get(LOGIN, secure=True)
    assert page["Referrer-Policy"] == "same-origin"
    assert b'<meta name="referrer"' not in page.content
    token = page.context["csrf_token"]
    for origin in ("null", "https://example.org", f"https://{HOST}"):
        response = client.post(
            START, {"csrfmiddlewaretoken": str(token)}, secure=True, HTTP_ORIGIN=origin
        )
        if origin == f"https://{HOST}":
            assert response.status_code == 302
            assert urlsplit(response.url).hostname == "accounts.google.com"
        else:
            assert response.status_code == 403


@pytest.mark.parametrize("key", ["google", "facebook", "microsoft", "apple"])
def test_production_linked_member(portal_client, settings, key, member, monkeypatch):
    settings.DJANGO_ENV = "production"
    configure(key, PRODUCTION.host)
    SocialAccount.objects.create(user=member, provider=key, uid="123")
    client = Client(HTTP_HOST=PRODUCTION.host)
    state = begin(client, key, PRODUCTION.host)
    assert finish(client, key, monkeypatch, state).url == "/account/"
    assert client.get("/account/", secure=True).status_code == 200


def test_production_excludes_staging_clients_and_luxid_uat(portal_client, settings):
    settings.DJANGO_ENV = "production"
    configure("google", STAGING.host)
    configure("luxid", PRODUCTION.host)
    client = Client(HTTP_HOST=PRODUCTION.host)
    assert b"Continue with" not in client.get(LOGIN, secure=True).content
    for key in ("google", "luxid"):
        assert client.post(f"/accounts/{key}/login/", secure=True).status_code == 404
