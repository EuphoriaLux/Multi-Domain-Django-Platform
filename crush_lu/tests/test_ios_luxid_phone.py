"""The signed-in iOS phone step opens a private LuxID sheet, not a second login."""

import re
import time
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from allauth.socialaccount.models import SocialApp
from allauth.socialaccount.providers.base import AuthProcess
from django.contrib.auth.models import Group, User
from django.contrib.sites.models import Site
from django.test import Client, RequestFactory
from django.utils import timezone

from crush_lu.api_ios_app import _PHONE_RETURN
from crush_lu.models import CrushProfile, IOSNativeAuthCode, PlaygroundAccount
from crush_lu.models.profiles import UserDataConsent
from crush_lu.native_sign_out import ISSUER_SESSION_KEY
from crush_lu.providers.luxid.provider import LuxIDProvider
from crush_lu.providers.luxid.views import LuxIDOAuth2Adapter
from crush_lu.services import playground_sso as sso

pytestmark = pytest.mark.django_db

BEGIN = "/api/mobile/ios/luxid/phone/"
STAGING = "crushluiosstaging://auth"
HEADERS = {"HTTP_X_CRUSH_CLIENT": "ios-app"}


@pytest.fixture(autouse=True)
def staging(settings):
    settings.DJANGO_ENV = "staging"
    settings.IOS_AUTH_REDIRECT_URIS = [STAGING]
    settings.CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": str(time.monotonic_ns()),
        }
    }


def native_session(app):
    session = app.session
    session["crush_ios_app"] = True
    session.save()


@pytest.fixture
def member(client):
    user = User.objects.create_user(username="test-ios-phone", email="ios@example.com")
    user.groups.add(Group.objects.create(name="Crush iOS staging testers"))
    UserDataConsent.objects.update_or_create(
        user=user, defaults={"crushlu_consent_given": True}
    )
    CrushProfile.objects.update_or_create(
        user=user, defaults={"welcome_seen_at": timezone.now()}
    )
    client.force_login(user)
    native_session(client)
    return user


def begin(app, language="en", **extra):
    return app.post(
        BEGIN,
        {"language": language, **extra},
        content_type="application/json",
        **HEADERS,
    )


def sheet_path(app, language="en"):
    response = begin(app, language)
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    assert set(response.json()) == {"code"}
    code = response.json()["code"]
    assert re.fullmatch(r"[a-zA-Z0-9_-]{43}", code)
    return f"{BEGIN}{language}/{code}/"


@pytest.mark.parametrize("language", ["en", "fr", "de"])
def test_private_sheet_connects_same_member_then_signals_reload_once(
    client, member, language
):
    phone = f"/{language}/onboarding/phone/"
    path = sheet_path(client, language)
    assert _PHONE_RETURN not in client.session
    browser = Client()
    opened = browser.get(path)
    assert opened.status_code == 302
    assert "no-store" in opened["Cache-Control"]
    assert opened["Referrer-Policy"] == "no-referrer"
    redirect = urlsplit(opened.url)
    assert redirect.path == "/accounts/luxid/login/"
    assert parse_qs(redirect.query) == {"process": ["connect"], "next": [phone]}
    assert browser.session["_auth_user_id"] == str(member.pk)
    assert browser.session["crush_ios_app"] is True
    assert ISSUER_SESSION_KEY not in browser.session
    assert client.get(phone).status_code == 200
    returned = browser.get(phone)
    assert returned.url == "crushluiosstaging://luxid-return"
    assert "no-store" in returned["Cache-Control"]
    assert browser.get(phone).status_code == 200
    assert browser.get(path).status_code == 400
    assert Client().get(path).status_code == 400
    assert not member.socialaccount_set.exists()
    assert not member.crushprofile.phone_verified


def test_requires_native_post_with_authenticated_csrf(member):
    assert begin(Client()).status_code == 401
    app = Client(enforce_csrf_checks=True)
    app.force_login(member)
    assert app.get(BEGIN).status_code == 405
    assert begin(app).status_code == 403
    form = app.get("/en/onboarding/phone/")
    csrf = re.search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', form.content)
    assert csrf
    app.defaults["HTTP_X_CSRFTOKEN"] = csrf[1].decode()
    assert begin(app).status_code == 403
    native_session(app)
    assert begin(app).status_code == 200


def test_only_valid_language_and_no_caller_url(client, member):
    assert begin(client, "xx").status_code == 400
    assert begin(client, next="//example.com").status_code == 400
    assert begin(client, redirect_uri="crushlu://auth").status_code == 400
    assert client.post(BEGIN, {"language": "en"}, **HEADERS).status_code == 400
    assert not IOSNativeAuthCode.objects.exists()


def test_staging_tester_required_at_issue_and_exchange(client, member):
    path = sheet_path(client)
    member.groups.clear()
    assert begin(client).status_code == 403
    browser = Client()
    assert browser.get(path).status_code == 403
    assert "_auth_user_id" not in browser.session


def test_issued_ticket_cannot_restore_logged_out_member(client, member):
    path = sheet_path(client)
    client.logout()
    browser = Client()
    assert browser.get(path).status_code == 400
    assert "_auth_user_id" not in browser.session


def test_issuing_is_rate_limited_per_member(client, member):
    for _ in range(10):
        assert begin(client).status_code == 200
    assert begin(client).status_code == 429
    assert IOSNativeAuthCode.objects.count() == 10


def test_original_coach_freshness_is_preserved(client, member, settings, monkeypatch):
    settings.COACH_PLAYGROUND_SSO_SECRET = "s" * 48
    settings.COACH_PLAYGROUND_SSO_ISSUER = "https://crush.lu"
    monkeypatch.setenv("DJANGO_ENV", "staging")
    PlaygroundAccount.objects.create(
        user=member, kind="coach", production_account_id=111
    )
    original = int(time.time()) - 3600
    session = client.session
    session[sso.SIGNED_IN_AT_SESSION_KEY] = original
    session.save()
    browser = Client()
    assert browser.get(sheet_path(client)).status_code == 302
    assert browser.session[sso.SIGNED_IN_AT_SESSION_KEY] == original


def test_not_interchangeable_with_sign_in_or_wrong_language(client, member):
    other = IOSNativeAuthCode.issue(member, STAGING)
    browser = Client()
    assert browser.get(f"{BEGIN}en/{other}/").status_code == 400
    path = sheet_path(client)
    code = path.split("/")[-2]
    assert browser.get(f"/api/mobile/ios/auth/complete/{code}/").status_code == 400
    assert browser.get(f"{BEGIN}de/{code}/").status_code == 400
    assert "_auth_user_id" not in browser.session
    assert browser.get(path).status_code == 302


def test_cannot_switch_sheet_user(client, member):
    browser = Client()
    other = User.objects.create_user(username="other", email="other@example.com")
    UserDataConsent.objects.update_or_create(
        user=other, defaults={"crushlu_consent_given": True}
    )
    browser.force_login(other)
    assert browser.get(sheet_path(client)).status_code == 400
    assert browser.session["_auth_user_id"] == str(other.pk)
    assert _PHONE_RETURN not in browser.session


@pytest.mark.parametrize("change", ["expired", "user", "language", "query"])
def test_return_requires_same_user_fresh_marker_and_exact_destination(
    client, member, change
):
    browser = Client()
    assert browser.get(sheet_path(client)).status_code == 302
    phone = "/en/onboarding/phone/"
    session = browser.session
    if change == "expired":
        session[_PHONE_RETURN]["expires"] = 0
    elif change == "user":
        session[_PHONE_RETURN]["user"] = member.pk + 1
    elif change == "language":
        phone = "/fr/onboarding/phone/"
    else:
        phone += "?next=//example.com"
    session.save()
    assert browser.get(phone).status_code == 200
    assert _PHONE_RETURN not in browser.session


def test_production_uses_only_the_configured_production_scheme(
    client, member, settings
):
    settings.DJANGO_ENV = "production"
    assert begin(client).status_code == 400
    settings.IOS_AUTH_REDIRECT_URIS = ["crushlu://auth"]
    browser = Client()
    assert browser.get(sheet_path(client)).status_code == 302
    assert browser.get("/en/onboarding/phone/").url == "crushlu://luxid-return"


@pytest.mark.parametrize(
    "outcome",
    ["success", "no_phone", "conflict", "access_denied", "temporarily_unavailable"],
)
def test_luxid_callback_returns_to_app_only_after_allauth(
    client, member, outcome, settings
):
    settings.SITE_ID = None
    browser = Client(HTTP_HOST="test.crush.lu")
    opened = browser.get(sheet_path(client, "fr"), secure=True)
    assert opened.status_code == 302
    start = RequestFactory().post(opened.url, HTTP_HOST="test.crush.lu", secure=True)
    start.session = browser.session
    start.user = member
    app = SocialApp.objects.create(provider="luxid", client_id="qa", name="LuxID")
    site, _ = Site.objects.get_or_create(domain="test.crush.lu")
    app.sites.add(site)
    key = LuxIDProvider(start, app=app).stash_redirect_state(
        start, AuthProcess.CONNECT, "/fr/onboarding/phone/"
    )
    start.session.save()
    result = (
        {"error": outcome}
        if outcome in ("access_denied", "temporarily_unavailable")
        else {"code": "test"}
    )
    claims = dict(
        sub="ios-new-subject",
        email=member.email,
        given_name="Test",
        family_name="Member",
        phone_number="+352621000001",
        locale="fr",
    )
    if outcome == "no_phone":
        claims.pop("phone_number")
    elif outcome == "conflict":
        holder = User.objects.create_user(username="holder")
        CrushProfile.objects.create(
            user=holder, phone_number=claims["phone_number"], phone_verified=True
        )
    with (
        patch.object(LuxIDOAuth2Adapter, "get_client"),
        patch.object(
            LuxIDOAuth2Adapter,
            "get_access_token_data",
            return_value={"access_token": "fixture", "id_token": "fixture"},
        ),
        patch.object(LuxIDOAuth2Adapter, "_decode_id_token", return_value=claims),
    ):
        response = browser.get(
            "/accounts/luxid/login/callback/",
            {"state": key, "next": "https://example.com/", **result},
            secure=True,
        )
    linked = outcome in ("success", "no_phone")
    signal = "luxid-return" if linked else "luxid-incomplete"
    assert response.url == f"crushluiosstaging://{signal}"
    assert _PHONE_RETURN not in browser.session
    assert client.session["_auth_user_id"] == str(member.pk)
    assert member.socialaccount_set.exists() == linked
    assert CrushProfile.objects.get(user=member).phone_verified == (
        outcome == "success"
    )
