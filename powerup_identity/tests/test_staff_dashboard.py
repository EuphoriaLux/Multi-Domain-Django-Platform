"""Staff can view their own ID without signing into Django or changing credentials."""

import re
import secrets
import time
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY
from django.contrib.auth.signals import user_logged_in
from django.core.cache import cache
from django.test import Client

from powerup_identity.routing import STAGING

pytestmark = pytest.mark.django_db

LOGIN = "/accounts/login/"
HOME = "/account/"
LOGOUT = "/accounts/logout/"
RESET = "/accounts/password/reset/"
PASSWORD = secrets.token_urlsafe(32)
NEW_PASSWORD = secrets.token_urlsafe(32)
AUTH_KEYS = {SESSION_KEY, BACKEND_SESSION_KEY, HASH_SESSION_KEY}


@pytest.fixture
def browser(settings):
    settings.DJANGO_ENV = "staging"
    settings.POWERUP_ID_DASHBOARD_ENABLED = True
    cache.clear()
    yield Client(HTTP_HOST=STAGING.host)
    cache.clear()


@pytest.fixture
def staff(django_user_model):
    user = django_user_model.objects.create_user(
        "operator", "owner@example.org", PASSWORD, first_name="Morgan", is_staff=True
    )
    EmailAddress.objects.create(
        user=user, email=user.email, verified=True, primary=True
    )
    return user


def signin(browser, user):
    response = browser.post(
        LOGIN,
        {
            "login": user.email,
            "password": PASSWORD,
            "next": f"https://{STAGING.crush}/crush-admin/",
        },
        secure=True,
    )
    assert response.status_code == 302 and response.url == HOME
    assert AUTH_KEYS.isdisjoint(browser.session.keys())


@pytest.mark.parametrize("roles", [(True, False), (True, True), (False, True)])
def test_staff_view_self_without_django_login(browser, staff, roles, django_user_model):
    staff.is_staff, staff.is_superuser = roles
    staff.save(update_fields=["is_staff", "is_superuser"])
    other = django_user_model.objects.create_user("other", "other@example.org")
    SocialAccount.objects.create(user=other, provider="facebook", uid="other")
    original_login = staff.last_login
    previous_session = browser.session.session_key
    receiver = Mock()
    user_logged_in.connect(receiver, weak=False)
    try:
        signin(browser, staff)
    finally:
        user_logged_in.disconnect(receiver)
    receiver.assert_not_called()
    staff.refresh_from_db()
    assert staff.last_login == original_login
    assert (staff.is_staff, staff.is_superuser) == roles
    assert browser.session.session_key != previous_session
    assert browser.session.get_expiry_age() == 900
    assert browser.get(LOGIN, secure=True).url == HOME
    response = browser.get(HOME, {"user": other.pk, "pk": other.pk}, secure=True)
    assert response.status_code == 200
    assert response.wsgi_request.user.is_anonymous
    assert b"Morgan" in response.content and staff.email.encode() in response.content
    assert other.email.encode() not in response.content
    assert b"Facebook" not in response.content
    assert b"crush-admin" not in response.content
    assert "no-store" in response["Cache-Control"]
    assert AUTH_KEYS.isdisjoint(browser.session.keys())


def test_session_does_not_authorize_crush_admin(browser, staff):
    signin(browser, staff)
    response = browser.get("/crush-admin/", HTTP_HOST=STAGING.crush, secure=True)
    assert response.wsgi_request.user.is_anonymous
    assert response.status_code == 302 and "login" in response.url


@pytest.mark.parametrize("action", ["name", "password", "primary", "disconnect"])
def test_staff_cannot_edit_even_with_correct_password(browser, staff, action):
    extra = EmailAddress.objects.create(
        user=staff, email="secondary@example.org", verified=True
    )
    linked = SocialAccount.objects.create(user=staff, provider="google", uid="fixture")
    signin(browser, staff)
    page = browser.get(HOME, secure=True).content
    assert b"Google" in page and LOGOUT.encode() in page
    assert b"old_password" not in page
    paths = {
        "name": "/account/name/",
        "password": "/account/password/",
        "primary": f"/account/email/{extra.pk}/",
        "disconnect": f"/account/disconnect/{linked.pk}/",
    }
    assert all(path.encode() not in page for path in paths.values())
    response = browser.post(
        paths[action],
        {
            "old_password": PASSWORD,
            "first_name": "Changed",
            "new_password1": NEW_PASSWORD,
            "new_password2": NEW_PASSWORD,
        },
        secure=True,
    )
    assert response.status_code == 403 or (
        response.status_code == 302 and response.url == LOGIN
    )
    staff.refresh_from_db()
    extra.refresh_from_db()
    assert staff.first_name == "Morgan" and staff.email == "owner@example.org"
    assert not extra.primary
    assert staff.check_password(PASSWORD)
    assert SocialAccount.objects.filter(pk=linked.pk, user=staff).exists()


def test_staff_session_expires_without_sliding(browser, staff, monkeypatch):
    start = time.time()
    monkeypatch.setattr(time, "time", lambda: start)
    signin(browser, staff)
    monkeypatch.setattr(time, "time", lambda: start + 899)
    assert browser.get(HOME, secure=True).status_code == 200
    monkeypatch.setattr(time, "time", lambda: start + 900)
    assert browser.get(HOME, secure=True).url == LOGIN


def test_staff_logout_requires_csrf_and_invalidates_session(browser, staff, settings):
    signin(browser, staff)
    strict = Client(HTTP_HOST=STAGING.host, enforce_csrf_checks=True)
    strict.cookies = browser.cookies
    assert (
        strict.post(
            LOGOUT, secure=True, HTTP_ORIGIN=f"https://{STAGING.host}"
        ).status_code
        == 403
    )
    assert browser.get(HOME, secure=True).status_code == 200
    previous = browser.session.session_key
    assert browser.post(LOGOUT, secure=True).url == LOGIN
    assert browser.get(HOME, secure=True).url == LOGIN
    browser.cookies[settings.SESSION_COOKIE_NAME] = previous
    assert browser.get(HOME, secure=True).url == LOGIN


@pytest.mark.parametrize(
    "change", ["role", "inactive", "unverified", "email", "password"]
)
def test_staff_identity_is_rechecked(browser, staff, change):
    signin(browser, staff)
    if change == "role":
        staff.is_staff = False
    elif change == "inactive":
        staff.is_active = False
    elif change == "unverified":
        EmailAddress.objects.filter(user=staff).update(verified=False)
    elif change == "email":
        staff.email = "replacement@example.org"
        EmailAddress.objects.filter(user=staff).update(email=staff.email)
    else:
        staff.set_password(NEW_PASSWORD)
    staff.save()
    assert browser.get(HOME, secure=True).url == LOGIN


@pytest.mark.parametrize("roles", [(True, False), (False, True)])
def test_staff_recovery_never_sends_reset(browser, staff, mailoutbox, roles):
    staff.is_staff, staff.is_superuser = roles
    staff.save(update_fields=["is_staff", "is_superuser"])
    assert browser.post(RESET, {"email": staff.email}, secure=True).status_code == 302
    assert not mailoutbox


def test_reset_started_before_promotion_is_rejected(browser, staff, mailoutbox):
    staff.is_staff = False
    staff.save(update_fields=["is_staff"])
    assert browser.post(RESET, {"email": staff.email}, secure=True).status_code == 302
    url = urlsplit(re.search(r"https?://\S+", mailoutbox[0].body)[0])
    assert url.hostname == STAGING.host
    form_path = browser.get(url.path, secure=True).url
    staff.is_staff = True
    staff.save(update_fields=["is_staff"])
    response = browser.post(
        form_path,
        {"password1": NEW_PASSWORD, "password2": NEW_PASSWORD},
        secure=True,
    )
    assert response.status_code == 404
    staff.refresh_from_db()
    assert staff.check_password(PASSWORD)
    assert AUTH_KEYS.isdisjoint(browser.session.keys())
