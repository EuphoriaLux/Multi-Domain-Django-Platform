import re
from threading import local
from urllib.parse import urlsplit

import pytest
from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from django.test import Client

from maxlooking.models import POLICY_VERSION, MaxLookingConsent

pytestmark = pytest.mark.django_db

EMAIL = "member@example.org"
PASSWORD = "outside-misty-violet-7733"
AGREE = {"adult": "on", "agree": "on", "version": POLICY_VERSION}


@pytest.fixture
def ml_client():
    return Client(HTTP_HOST="maxlooking.lu")


@pytest.fixture
def member():
    user = get_user_model().objects.create_user("member", EMAIL, PASSWORD)
    EmailAddress.objects.create(user=user, email=EMAIL, primary=True, verified=True)
    return user


def assert_private(response):
    directives = {part.strip() for part in response.get("Cache-Control", "").split(",")}
    assert {"private", "no-store"} <= directives


@pytest.mark.parametrize(
    "path",
    [
        "/accounts/login/",
        "/accounts/signup/",
        "/accounts/logout/",
        "/accounts/inactive/",
        "/accounts/confirm-email/",
        "/accounts/password/reset/",
        "/accounts/password/reset/done/",
        "/accounts/password/reset/key/done/",
    ],
)
def test_account_pages_are_private(ml_client, member, path):
    if path == "/accounts/logout/":
        ml_client.force_login(member)
    response = ml_client.get(path)
    assert response.status_code == 200
    assert_private(response)


def test_signup_and_confirmation(ml_client, mailoutbox, monkeypatch):
    # A previous social auth attempt on this worker cannot grant dating consent.
    state = local()
    state.oauth_consent_data = {"crushlu_consent": True}
    monkeypatch.setattr("crush_lu.signals._thread_local", state)
    email = "new-member@example.org"
    response = ml_client.post(
        "/accounts/signup/",
        {"email": email, "password1": PASSWORD, "password2": PASSWORD},
        follow=True,
    )
    assert response.status_code == 200
    assert len(mailoutbox) == 1
    message = mailoutbox[0]
    assert "MaxLooking" in message.subject
    link = re.search(
        r"https?://maxlooking.lu/accounts/confirm-email/\S+", message.body
    )[0]
    path = urlsplit(link).path
    response = ml_client.get(path)
    assert response.status_code == 200
    assert_private(response)
    assert ml_client.post(path, follow=True).status_code == 200
    user = get_user_model().objects.get(email=email)
    assert user.emailaddress_set.get().verified
    assert not user.data_consent.crushlu_consent_given
    assert not hasattr(user, "crushprofile")
    assert not hasattr(user, "email_preference")
    from crush_lu.models import CrushProfile, EmailPreference

    CrushProfile.objects.create(user=user)
    assert EmailPreference.objects.filter(user=user).exists()
    assert not MaxLookingConsent.objects.exists()


def test_shared_login(ml_client, member):
    response = ml_client.post(
        "/accounts/login/", {"login": EMAIL, "password": PASSWORD}, follow=True
    )
    assert response.status_code == 200
    assert response.request["PATH_INFO"] == "/consent/"
    assert not hasattr(member, "crushprofile")
    assert not MaxLookingConsent.objects.exists()


@pytest.mark.parametrize(
    "host",
    [
        "maxlooking.lu",
        "test.maxlooking.lu",
        "www.maxlooking.lu",
        "maxlooking.localhost:8000",
    ],
)
def test_domains(host):
    client = Client(HTTP_HOST=host)
    assert b"MaxLooking" in client.get("/").content
    assert client.get("/accounts/signup/").status_code == 200
    assert client.get("/profile/").url.startswith("/accounts/login/")
    assert client.get("/healthz/").status_code == 200


@pytest.mark.parametrize(
    "env,enabled,host,expected",
    [
        ("production", False, "maxlooking.lu", 404),
        ("production", True, "maxlooking.lu", 200),
        ("production", True, "test.maxlooking.lu", 404),
        ("staging", False, "test.maxlooking.lu", 200),
        ("staging", True, "maxlooking.lu", 404),
        ("", False, "maxlooking.lu", 404),
        ("prod", True, "maxlooking.lu", 404),
        ("Staging", True, "test.maxlooking.lu", 404),
    ],
)
def test_beta_release_gate(settings, env, enabled, host, expected):
    settings.DJANGO_ENV = env
    settings.MAXLOOKING_PRODUCTION_ENABLED = enabled
    client = Client(HTTP_HOST=host)
    for path in ("/", "/accounts/login/", "/accounts/signup/"):
        assert client.get(path, secure=True).status_code == expected


def test_opt_in_and_withdraw(ml_client, member):
    consent = member.data_consent
    consent.crushlu_consent_given = True
    consent.save()
    ml_client.force_login(member)
    assert ml_client.get("/consent/").status_code == 200
    for invalid in (
        {},
        {"adult": "on"},
        {"agree": "on", "version": POLICY_VERSION},
        {**AGREE, "version": "old"},
    ):
        assert ml_client.post("/consent/", invalid).status_code == 200
    assert not MaxLookingConsent.objects.exists()
    for _ in range(2):
        assert ml_client.post("/consent/", AGREE).url == "/profile/"
    assert ml_client.get("/profile/").status_code == 200
    period = MaxLookingConsent.objects.get()
    assert ml_client.get("/withdraw/").status_code == 405
    assert ml_client.post("/withdraw/").url == "/consent/"
    assert ml_client.get("/profile/").url == "/consent/"
    period.refresh_from_db()
    assert period.withdrawn_at
    consent.refresh_from_db()
    assert consent.crushlu_consent_given
    assert ml_client.post("/consent/", AGREE).url == "/profile/"
    assert MaxLookingConsent.objects.count() == 2
    assert ml_client.post("/accounts/logout/").url == "/"
    assert ml_client.get("/profile/").url.startswith("/accounts/login/")


def test_old_version(ml_client, member):
    old = MaxLookingConsent.objects.create(user=member, policy_version="old")
    ml_client.force_login(member)
    assert ml_client.get("/profile/").url == "/consent/"
    assert ml_client.post("/consent/", AGREE).url == "/profile/"
    old.refresh_from_db()
    assert old.withdrawn_at


def test_unverified(ml_client, member):
    member.email = "pending@example.org"
    member.save(update_fields=["email"])
    member.emailaddress_set.update(verified=False, email=member.email)
    ml_client.force_login(member)
    ml_client.post("/consent/", AGREE)
    assert not MaxLookingConsent.objects.exists()


def test_password_reset(ml_client, member, mailoutbox):
    response = ml_client.post(
        "/accounts/password/reset/", {"email": EMAIL}, follow=True
    )
    assert response.status_code == 200
    link = re.search(
        r"https?://maxlooking.lu/accounts/password/reset/key/\S+", mailoutbox[0].body
    )[0]
    # Guard the redirect from the emailed token URL as well as the password form.
    redirect = ml_client.get(urlsplit(link).path)
    assert redirect.status_code == 302
    assert_private(redirect)
    response = ml_client.get(redirect.url)
    assert response.status_code == 200
    assert_private(response)
    password = "new-" + PASSWORD
    response = ml_client.post(
        response.request["PATH_INFO"],
        {"password1": password, "password2": password},
        follow=True,
    )
    assert response.status_code == 200
    member.refresh_from_db()
    assert member.check_password(password)


def test_sign_in_form_and_existing_signup(ml_client, member, mailoutbox):
    assert b'name="login"' in ml_client.get("/accounts/login/").content
    assert b'name="password1"' in ml_client.get("/accounts/signup/").content
    response = ml_client.post(
        "/accounts/signup/",
        {"email": EMAIL, "password1": PASSWORD, "password2": PASSWORD},
        follow=True,
    )
    assert response.status_code == 200
    assert get_user_model().objects.filter(email=EMAIL).count() == 1
    assert not MaxLookingConsent.objects.exists()
    assert "MaxLooking" in mailoutbox[0].body


def test_csrf_required(member):
    client = Client(HTTP_HOST="maxlooking.lu", enforce_csrf_checks=True)
    client.force_login(member)
    for path in ("/consent/", "/withdraw/"):
        assert client.post(path, AGREE).status_code == 403
    assert not MaxLookingConsent.objects.exists()


def test_social_entry_points(ml_client):
    home = ml_client.get("/")
    assert b'href="/accounts/signup/"' in home.content
    assert b'href="/demo/"' in home.content
    assert b"maxlooking/demo.js" not in home.content
    assert (
        ml_client.get("/accounts/login/").content.count(
            b'href="/accounts/password/reset/"'
        )
        == 1
    )
    demo = ml_client.get("/demo/?pick=A")
    assert demo.status_code == 200
    assert b"maxlooking/demo.js" in demo.content
    assert b"simulated votes" in demo.content
    assert ml_client.post("/demo/", {"pick": "A"}).status_code == 405
    assert not MaxLookingConsent.objects.exists()
