import json
from io import StringIO
from threading import local
from unittest.mock import patch

import pytest
from allauth.account.models import EmailAddress
from allauth.core.context import request_context
from allauth.socialaccount.models import SocialAccount, SocialApp
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied
from django.core.management import call_command
from django.test import Client

from crush_lu.consent_middleware import CrushConsentMiddleware
from crush_lu.models import CrushProfile, UserDataConsent
from maxlooking.models import POLICY_VERSION, MaxLookingConsent
from powerup_identity import services as identity
from powerup_identity.services import Platform, has_membership

pytestmark = pytest.mark.django_db


@pytest.fixture
def pilot(settings):
    settings.DJANGO_ENV = "staging"
    settings.POWERUP_IDENTITY_ENABLED = True


@pytest.fixture
def member(django_user_model):
    user = django_user_model.objects.create_user(
        "test-id", "id@example.org", "test-pass"
    )
    EmailAddress.objects.create(
        user=user, email=user.email, verified=True, primary=True
    )
    return user


@pytest.fixture
def ml_request(rf, member):
    request = rf.post("/withdraw/", HTTP_HOST="test.maxlooking.lu")
    request.urlconf = "azureproject.urls_maxlooking"
    request.user = member
    return request


@pytest.mark.parametrize(
    "env,flag", [("production", True), ("staging", False), ("", True)]
)
def test_pilot_closed(settings, env, flag, ml_request):
    settings.DJANGO_ENV = env
    settings.POWERUP_IDENTITY_ENABLED = flag
    assert not identity.enabled()
    with pytest.raises(PermissionDenied):
        identity.leave_current_platform(ml_request, Platform.MAXLOOKING)


def test_independent_memberships(pilot, member):
    gate = CrushConsentMiddleware(lambda request: None)
    assert not has_membership(AnonymousUser(), Platform.CRUSH)
    assert not has_membership(member, "unknown")
    assert not gate.has_crushlu_consent(member)
    UserDataConsent.objects.filter(user=member).update(crushlu_consent_given=True)
    assert gate.has_crushlu_consent(member)
    assert not has_membership(member, Platform.MAXLOOKING)
    record = MaxLookingConsent.objects.create(user=member, policy_version="old")
    assert not has_membership(member, Platform.MAXLOOKING)
    record.policy_version = POLICY_VERSION
    record.save()
    UserDataConsent.objects.filter(user=member).update(crushlu_banned=True)
    assert not gate.has_crushlu_consent(member)
    assert has_membership(member, Platform.MAXLOOKING)
    member.is_active = False
    assert not has_membership(member, Platform.MAXLOOKING)
    member.is_active = True
    EmailAddress.objects.filter(user=member).update(verified=False)
    assert not has_membership(member, Platform.MAXLOOKING)


def test_existing_login_and_withdrawal(pilot, member):
    UserDataConsent.objects.filter(user=member).update(crushlu_consent_given=True)
    client = Client(HTTP_HOST="test.maxlooking.lu")
    response = client.post(
        "/accounts/login/",
        {"login": member.email, "password": "test-pass"},
        follow=True,
    )
    assert response.request["PATH_INFO"] == "/consent/"
    assert not CrushProfile.objects.filter(user=member).exists()
    assert not MaxLookingConsent.objects.filter(user=member).exists()
    client.post("/consent/", {"version": POLICY_VERSION, "adult": "on", "agree": "on"})
    assert client.get("/profile/").status_code == 200
    assert (
        client.post("/withdraw/", {"deletion_type": "full_account"}).status_code == 302
    )
    assert not has_membership(member, Platform.MAXLOOKING)
    assert has_membership(member, Platform.CRUSH)
    member.refresh_from_db()
    assert member.is_active and member.check_password("test-pass")
    assert client.get("/profile/").url == "/consent/"


def test_scope_and_method(pilot, ml_request):
    with pytest.raises(PermissionDenied):
        identity.leave_current_platform(ml_request, Platform.CRUSH)
    ml_request.method = "GET"
    with pytest.raises(PermissionDenied):
        identity.leave_current_platform(ml_request, Platform.MAXLOOKING)
    ml_request.method = "POST"
    ml_request.urlconf = "azureproject.urls_crush"
    with pytest.raises(PermissionDenied):
        identity.leave_current_platform(ml_request, Platform.CRUSH)
    ml_request.META["HTTP_HOST"] = "test.crush.lu"
    with patch("crush_lu.views_account.delete_crushlu_profile_only") as leave:
        identity.leave_current_platform(ml_request, Platform.CRUSH)
        leave.assert_called_once_with(ml_request.user)


@pytest.mark.parametrize("provider", ["google", "facebook", "microsoft", "luxid"])
@pytest.mark.parametrize(
    "environment,pilot_enabled",
    [("staging", True), ("staging", False), ("production", False)],
)
def test_stale_worker_flag_cannot_create_profile(
    settings, ml_request, provider, monkeypatch, environment, pilot_enabled
):
    settings.DJANGO_ENV = environment
    settings.POWERUP_IDENTITY_ENABLED = pilot_enabled
    if environment == "production":
        settings.MAXLOOKING_PRODUCTION_ENABLED = True
        ml_request.META["HTTP_HOST"] = "maxlooking.lu"
    state = local()
    setattr(state, f"is_crush_{provider}_login", True)
    monkeypatch.setattr("crush_lu.signals._thread_local", state)
    with request_context(ml_request):
        SocialAccount.objects.create(
            user=ml_request.user, provider=provider, uid="private-id"
        )
    assert not CrushProfile.objects.filter(user=ml_request.user).exists()


def test_audit_is_read_only(member, django_assert_num_queries):
    UserDataConsent.objects.filter(user=member).delete()
    MaxLookingConsent.objects.create(user=member, policy_version=POLICY_VERSION)
    SocialApp.objects.create(
        provider="google", client_id="private-client", secret="private-secret"
    )
    SocialAccount.objects.create(provider="google", uid="private-id", user=member)
    output = StringIO()
    with django_assert_num_queries(4) as queries:
        call_command("audit_powerup_identity", stdout=output)
    assert all(
        q["sql"].lstrip().upper().startswith("SELECT") for q in queries.captured_queries
    )
    raw = output.getvalue()
    assert member.email not in raw and "private-" not in raw
    report = json.loads(raw)
    assert report["google_application_count"] == 1
    counts = report["active_accounts"]
    assert counts["missing_consent_record"] >= 1
    assert counts["maxlooking_members"] == counts["social_login"] == 1
    assert not UserDataConsent.objects.filter(user=member).exists()
