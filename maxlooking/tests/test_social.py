from urllib.parse import parse_qs, urlsplit

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialApp
from allauth.socialaccount.providers.apple.views import AppleOAuth2Adapter
from allauth.socialaccount.providers.facebook.views import FacebookOAuth2Adapter
from allauth.socialaccount.providers.google.views import GoogleOAuth2Adapter
from allauth.socialaccount.providers.microsoft.views import MicrosoftGraphOAuth2Adapter
from django.contrib.sites.models import Site
from django.core.cache import cache
from django.test import Client

from crush_lu.models import CrushProfile, OAuthState
from maxlooking.models import POLICY_VERSION, MaxLookingConsent

pytestmark = pytest.mark.django_db

ADAPTERS = {
    "google": GoogleOAuth2Adapter,
    "facebook": FacebookOAuth2Adapter,
    "microsoft": MicrosoftGraphOAuth2Adapter,
    "apple": AppleOAuth2Adapter,
}
EMAIL = "member@example.org"


@pytest.fixture
def ml_client(settings):
    settings.SITE_ID = None  # Use production host-based site resolution.
    # Site rows roll back between tests, unlike middleware caches.
    cache.clear()
    Site.objects.clear_cache()
    yield Client(HTTP_HOST="maxlooking.lu")
    cache.clear()
    Site.objects.clear_cache()


def configure(provider, domain="maxlooking.lu"):
    site, _ = Site.objects.get_or_create(domain=domain, defaults={"name": domain})
    app = SocialApp.objects.create(
        provider=provider,
        name=provider,
        client_id="sample-client",
        secret="test",
        key="test",
        settings={"certificate_key": "fixture"},
    )
    app.sites.add(site)
    return app


def begin(ml_client, provider):
    response = ml_client.post(
        f"/accounts/{provider}/login/?process=connect&next=/moderation/"
    )
    assert response.status_code == 302
    params = parse_qs(urlsplit(response.url).query)
    assert params["client_id"] == ["sample-client"]
    assert (
        urlsplit(params["redirect_uri"][0]).path
        == f"/accounts/{provider}/login/callback/"
    )
    state = params["state"][0]
    assert not OAuthState.objects.filter(state_id=state).exists()
    return state


def finish(ml_client, provider, monkeypatch, state=None, **claims):
    state = state or begin(ml_client, provider)
    adapter = ADAPTERS[provider]
    # Stub only the provider network boundary. Exercise allauth's real state,
    # account resolution, signals, login, and redirect handling.
    monkeypatch.setattr(
        adapter,
        "get_access_token_data",
        lambda *a, **kw: {"access_token": "fixture", "id_token": "fixture"},
    )
    if provider == "apple":
        monkeypatch.setattr(adapter, "get_verified_identity_data", lambda *a, **kw: {})

    def complete(self, request, *args, **kwargs):
        data = {
            "id": "123",
            "sub": "123",
            "email": EMAIL,
            "email_verified": True,
            "mail": EMAIL,
            "userPrincipalName": EMAIL,
            **claims,
        }
        return self.get_provider().sociallogin_from_response(request, data)

    monkeypatch.setattr(adapter, "complete_login", complete)
    url = f"/accounts/{provider}/login/callback/"
    payload = {"state": state, "code": "test"}
    if provider == "apple":
        response = ml_client.post(url, payload)
        return ml_client.get(response.url)
    return ml_client.get(url, payload)


@pytest.mark.parametrize("provider", ADAPTERS)
def test_new_social_member(ml_client, provider, monkeypatch):
    configure(provider)
    for page in ("login", "signup"):
        response = ml_client.get(f"/accounts/{page}/")
        assert f'action="/accounts/{provider}/login/"'.encode() in response.content
    response = finish(ml_client, provider, monkeypatch)
    assert response.url == "/profile/"
    user = SocialAccount.objects.get(provider=provider).user
    assert int(ml_client.session["_auth_user_id"]) == user.pk
    assert not user.data_consent.crushlu_consent_given
    assert not CrushProfile.objects.filter(user=user).exists()
    assert not MaxLookingConsent.objects.filter(user=user).exists()
    assert ml_client.get("/photos/").url == "/consent/"


@pytest.mark.parametrize("provider", ["google", "facebook"])
def test_shared_identity(ml_client, provider, monkeypatch, django_user_model):
    configure(provider)
    user = django_user_model.objects.create_user(
        "existing", email=EMAIL, password="original"
    )
    EmailAddress.objects.create(user=user, email=EMAIL, verified=True, primary=True)
    response = finish(ml_client, provider, monkeypatch)
    assert response.status_code == 302
    assert "_auth_user_id" not in ml_client.session
    assert not SocialAccount.objects.exists()
    user.refresh_from_db()
    assert user.check_password("original")
    assert not MaxLookingConsent.objects.exists()
    assert django_user_model.objects.filter(email=EMAIL).count() == 1


@pytest.fixture
def signed_in(ml_client, django_user_model):
    user = django_user_model.objects.create_user(
        "member", email=EMAIL, password="original"
    )
    EmailAddress.objects.create(user=user, email=EMAIL, verified=True, primary=True)
    MaxLookingConsent.objects.create(user=user, policy_version=POLICY_VERSION)
    ml_client.post("/accounts/login/", {"login": EMAIL, "password": "original"})
    assert int(ml_client.session["_auth_user_id"]) == user.pk
    return user


def start_link(client, provider):
    response = client.post(f"/accounts/link/{provider}/")
    return parse_qs(urlsplit(response.url).query)["state"][0]


@pytest.mark.parametrize("provider", ["google", "facebook"])
def test_explicit_link(ml_client, signed_in, provider, monkeypatch):
    configure(provider)
    assert b"Link a sign-in method" in ml_client.get("/profile/").content
    state = start_link(ml_client, provider)
    assert finish(ml_client, provider, monkeypatch, state=state).url == "/profile/"
    assert SocialAccount.objects.get(provider=provider).user == signed_in
    assert not signed_in.data_consent.crushlu_consent_given
    assert not CrushProfile.objects.filter(user=signed_in).exists()
    signed_in.refresh_from_db()
    assert signed_in.check_password("original")
    ml_client.logout()
    assert finish(ml_client, provider, monkeypatch).url == "/profile/"
    assert int(ml_client.session["_auth_user_id"]) == signed_in.pk


@pytest.mark.parametrize(
    "reason", ["wrong_email", "unverified", "withdrawn", "owned", "expired"]
)
def test_refuse_link(ml_client, signed_in, monkeypatch, django_user_model, reason):
    configure("google")
    state = start_link(ml_client, "google")
    claims = {}
    if reason == "wrong_email":
        claims["email"] = "different@example.org"
    if reason == "unverified":
        claims["email_verified"] = False
    if reason == "withdrawn":
        ml_client.post("/withdraw/")
    if reason == "expired":
        monkeypatch.setattr("maxlooking.social.recent_login", lambda req: False)
    if reason == "owned":
        other = django_user_model.objects.create_user("other")
        SocialAccount.objects.create(
            user=other, provider="google", uid="123", extra_data={"old": True}
        )
    finish(ml_client, "google", monkeypatch, state=state, **claims)
    assert int(ml_client.session["_auth_user_id"]) == signed_in.pk
    assert not SocialAccount.objects.filter(user=signed_in).exists()
    if reason == "owned":
        assert SocialAccount.objects.get(user=other).extra_data == {"old": True}


def test_site_and_csrf(ml_client):
    configure("google", "crush.lu")
    configure("apple", "crush.lu")
    assert b"Continue with" not in ml_client.get("/accounts/login/").content
    assert ml_client.post("/accounts/google/login/").url == "/accounts/login/"
    assert ml_client.get("/accounts/google/login/callback/").url == "/accounts/login/"
    configure("google")
    assert ml_client.get("/accounts/google/login/").status_code == 405
    strict = Client(HTTP_HOST="maxlooking.lu", enforce_csrf_checks=True)
    assert strict.post("/accounts/google/login/").status_code == 403
    assert ml_client.get("/accounts/google/login/token/").status_code == 404
    assert ml_client.get("/accounts/luxid/login/").status_code == 404
    configure("google")
    assert b"Continue with Google" not in ml_client.get("/accounts/login/").content


def test_cancelled_and_stale_state(ml_client):
    configure("google")
    state = begin(ml_client, "google")
    url = "/accounts/google/login/callback/"
    response = ml_client.get(
        url, {"state": state, "error": "access_denied"}, follow=True
    )
    assert b"Sign-in cancelled" in response.content
    assert (
        ml_client.get(url, {"state": state, "code": "invalid"}).url
        == "/accounts/login/"
    )
    assert "_auth_user_id" not in ml_client.session


@pytest.mark.parametrize(
    ("provider", "claims"),
    [
        ("facebook", {"email": None}),
        ("google", {"email_verified": False}),
        ("apple", {"email_verified": False}),
        ("microsoft", {"userPrincipalName": "someone@unrelated.example"}),
    ],
)
def test_unproven_email(ml_client, provider, claims, monkeypatch):
    configure(provider)
    assert finish(ml_client, provider, monkeypatch, **claims).url == "/accounts/login/"
    assert "_auth_user_id" not in ml_client.session
    assert not SocialAccount.objects.filter(provider=provider).exists()


def test_link_existing_apps_is_explicit_and_idempotent(ml_client):
    from django.core.management import call_command
    from django.core.management.base import CommandError

    app = configure("google", "crush.lu")
    ml_client.get("/")
    args = ["link_maxlooking_providers", "--site", "maxlooking.lu", "google"]
    call_command(*args)
    assert not app.sites.filter(domain="maxlooking.lu").exists()
    with pytest.raises(CommandError):
        call_command(*args, "facebook", "--apply")
    assert not app.sites.filter(domain="maxlooking.lu").exists()
    call_command(*args, "--apply")
    call_command(*args, "--apply")
    assert app.sites.count() == 2
    assert b"Continue with Google" in ml_client.get("/accounts/login/").content
    assert (
        b"Continue with Google"
        not in Client(HTTP_HOST="test.maxlooking.lu").get("/accounts/login/").content
    )


def test_provider_without_email_can_use_existing_link(
    ml_client, monkeypatch, django_user_model
):
    configure("facebook")
    user = django_user_model.objects.create_user("linked", email=EMAIL)
    EmailAddress.objects.create(user=user, email=EMAIL, verified=True, primary=True)
    SocialAccount.objects.create(user=user, provider="facebook", uid="123")
    assert finish(ml_client, "facebook", monkeypatch, email=None).url == "/profile/"
    assert int(ml_client.session["_auth_user_id"]) == user.pk


def test_staff_email_is_not_auto_connected(ml_client, monkeypatch, django_user_model):
    configure("google")
    user = django_user_model.objects.create_user("staff", email=EMAIL, is_staff=True)
    EmailAddress.objects.create(user=user, email=EMAIL, verified=True, primary=True)
    response = finish(ml_client, "google", monkeypatch)
    assert response.status_code in (200, 302)
    assert "_auth_user_id" not in ml_client.session
    assert not SocialAccount.objects.filter(user=user).exists()


def test_other_browser_cannot_finish_login(ml_client):
    configure("google")
    state = begin(ml_client, "google")
    other = Client(HTTP_HOST="maxlooking.lu")
    response = other.get(
        "/accounts/google/login/callback/", {"state": state, "code": "unused"}
    )
    assert response.url == "/accounts/login/"
    assert "_auth_user_id" not in other.session


def test_staging_callback_uses_staging_host(ml_client):
    configure("facebook", "test.crush.lu")
    staging = Client(HTTP_HOST="test.maxlooking.lu")
    staging.get("/")
    from django.core.management import call_command

    call_command(
        "link_maxlooking_providers",
        "--site",
        "test.maxlooking.lu",
        "facebook",
        "--apply",
    )
    assert b"Continue with Facebook" not in ml_client.get("/accounts/login/").content
    response = staging.post("/accounts/facebook/login/", secure=True)
    params = parse_qs(urlsplit(response.url).query)
    assert params["redirect_uri"] == [
        "https://test.maxlooking.lu/accounts/facebook/login/callback/"
    ]


def test_wrong_facebook_app_does_not_refresh_link(
    ml_client, monkeypatch, django_user_model
):
    from allauth.socialaccount.models import SocialToken

    configure("facebook")
    other = configure("facebook", "crush.lu")
    user = django_user_model.objects.create_user("other", email=EMAIL)
    EmailAddress.objects.create(user=user, email=EMAIL, verified=True, primary=True)
    link = SocialAccount.objects.create(user=user, provider="facebook", uid="123")
    SocialToken.objects.create(app=other, account=link, token="old")
    finish(ml_client, "facebook", monkeypatch)
    assert "_auth_user_id" not in ml_client.session
    link.refresh_from_db()
    assert link.extra_data == {}
    assert SocialToken.objects.get(account=link).token == "old"


def test_link_needs_post_csrf_and_recent_login(ml_client, signed_in):
    configure("google")
    path = "/accounts/link/google/"
    assert ml_client.get(path).status_code == 405
    strict = Client(HTTP_HOST="maxlooking.lu", enforce_csrf_checks=True)
    strict.force_login(signed_in)
    assert strict.post(path).status_code == 403
    ml_client.logout()
    ml_client.force_login(signed_in)
    assert ml_client.post(path).url == "/profile/"
