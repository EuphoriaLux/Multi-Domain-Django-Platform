import re
from urllib.parse import urlsplit

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialToken
from django.core.cache import cache
from django.test import Client

from crush_lu.models import CrushProfile, UserDataConsent
from maxlooking.models import POLICY_VERSION, MaxLookingConsent
from powerup_identity.routing import PRODUCTION, STAGING

HOST = STAGING.host

pytestmark = pytest.mark.django_db

PASSWORD = "private-password-511"
PROOF = {"old_password": PASSWORD}
LOGIN = "/accounts/login/"
HOME = "/account/"
RESET = "/accounts/password/reset/"


@pytest.fixture
def member(django_user_model):
    user = django_user_model.objects.create_user("member", "id@example.org", PASSWORD)
    EmailAddress.objects.create(
        user=user, email=user.email, verified=True, primary=True
    )
    return user


@pytest.fixture
def browser(settings):
    cache.clear()
    settings.DJANGO_ENV = "staging"
    settings.POWERUP_ID_DASHBOARD_ENABLED = True
    yield Client(HTTP_HOST=HOST)
    cache.clear()


def signin(browser, user):
    return browser.post(
        LOGIN,
        {"login": user.email, "password": PASSWORD, "next": "https://crush.lu/"},
        secure=True,
    )


@pytest.fixture
def signed(browser, member):
    assert signin(browser, member).url == HOME
    return browser


def test_closed(browser, settings):
    assert browser.get(HOME).status_code == 404
    for host in ("crush.lu", "test.crush.lu", "test.maxlooking.lu", "test.power-up.lu"):
        response = browser.get(HOME, secure=True, HTTP_HOST=host)
        assert b"Power-Up ID" not in response.content
    for env, flag in [("production", True), ("staging", False)]:
        settings.DJANGO_ENV = env
        settings.POWERUP_ID_DASHBOARD_ENABLED = flag
        for path in (HOME, LOGIN, RESET):
            assert browser.get(path, secure=True).status_code == 404


def test_requires_portal_login(browser, member):
    assert browser.get(HOME, secure=True).url == LOGIN
    assert browser.get(LOGIN, secure=True).status_code == 200
    browser.force_login(member)
    assert browser.get(HOME, secure=True).url == LOGIN
    assert browser.get("/accounts/signup/", secure=True).status_code == 404


@pytest.mark.parametrize("reason", ["unverified", "staff_unverified", "inactive"])
def test_ineligible(browser, member, reason):
    if reason == "unverified":
        EmailAddress.objects.update(verified=False)
    elif reason == "staff_unverified":
        EmailAddress.objects.update(verified=False)
        member.is_staff = True
    else:
        member.is_active = False
    member.save()
    signin(browser, member)
    assert "_auth_user_id" not in browser.session
    assert browser.get(HOME, secure=True).url == LOGIN


def test_membership_is_host_private(signed, member):
    response = signed.get(HOME, secure=True)
    assert response.status_code == 200
    assert b"id@example.org" in response.content
    assert b"Crush.lu" not in response.content and b"MaxLooking" not in response.content
    assert not CrushProfile.objects.filter(user=member).exists()
    assert not MaxLookingConsent.objects.exists()
    assert response["Referrer-Policy"] == "same-origin"
    assert b'<meta name="referrer"' not in response.content
    assert "no-store" in response["Cache-Control"]
    UserDataConsent.objects.filter(user=member).update(crushlu_consent_given=True)
    MaxLookingConsent.objects.create(user=member, policy_version=POLICY_VERSION)
    page = signed.get(HOME, secure=True).content
    assert b"https://test.crush.lu/en/id/data/" in page
    assert b"https://test.maxlooking.lu/profile/" in page
    UserDataConsent.objects.filter(user=member).update(crushlu_banned=True)
    MaxLookingConsent.objects.update(policy_version="expired")
    page = signed.get(HOME, secure=True).content
    assert b"Crush.lu" not in page and b"MaxLooking" not in page


@pytest.mark.parametrize("crush", [True, False])
def test_service_cards_are_independent(signed, member, crush):
    if crush:
        UserDataConsent.objects.filter(user=member).update(crushlu_consent_given=True)
    else:
        MaxLookingConsent.objects.create(user=member, policy_version=POLICY_VERSION)
    page = signed.get(HOME, secure=True).content
    assert (b"https://test.crush.lu/en/id/data/" in page) is crush
    assert (b"https://test.crush.lu/en/id/account/" in page) is crush
    assert (b"ghost.webp" in page) is crush
    assert (b"https://test.maxlooking.lu/profile/#membership" in page) is not crush
    assert (b"camera.webp" in page) is not crush


def test_name_proof_and_product_lock(signed, member):
    assert b"/account/name/" in signed.get(HOME, secure=True).content
    signed.post("/account/name/", {"first_name": "Wrong"}, secure=True)
    member.refresh_from_db()
    assert not member.first_name
    signed.post("/account/name/", {**PROOF, "first_name": "Jamie"}, secure=True)
    member.refresh_from_db()
    assert member.first_name == "Jamie"
    CrushProfile.objects.create(user=member)
    assert b"/account/name/" not in signed.get(HOME, secure=True).content
    assert (
        signed.post(
            "/account/name/", {**PROOF, "first_name": "No"}, secure=True
        ).status_code
        == 403
    )
    member.refresh_from_db()
    assert member.first_name == "Jamie"


def test_primary(signed, member, django_user_model):
    other = django_user_model.objects.create_user("other")
    foreign = EmailAddress.objects.create(
        user=other, email="other@example.org", verified=True
    )
    own = EmailAddress.objects.create(user=member, email="second@example.org")
    page = signed.get(HOME, secure=True).content
    assert own.email.encode() not in page and foreign.email.encode() not in page
    for address in [foreign, own]:
        assert (
            signed.post(f"/account/email/{address.pk}/", PROOF, secure=True).status_code
            == 404
        )
    own.verified = True
    own.save()
    assert own.email.encode() in signed.get(HOME, secure=True).content
    assert (
        signed.post(f"/account/email/{own.pk}/", PROOF, secure=True).status_code == 302
    )
    member.refresh_from_db()
    assert member.email == own.email
    assert signed.get(HOME, secure=True).status_code == 200


def test_disconnect(signed, member, django_user_model):
    other = django_user_model.objects.create_user("other")
    foreign = SocialAccount.objects.create(user=other, provider="google", uid="foreign")
    protected = SocialAccount.objects.create(
        user=member, provider="luxid", uid="protected"
    )
    own = SocialAccount.objects.create(
        user=member,
        provider="google",
        uid="private-uid",
        extra_data={"email": "secret@example.org"},
    )
    SocialToken.objects.create(account=own, token="hidden-token")
    page = signed.get(HOME, secure=True).content
    assert b"Google" in page
    assert b"/account/name/" not in page
    assert f"/account/disconnect/{own.pk}/".encode() in page
    assert f"/account/disconnect/{protected.pk}/".encode() not in page
    assert all(
        value not in page
        for value in (b"secret@example.org", b"private-uid", b"hidden-token")
    )
    for link in (foreign, protected):
        assert (
            signed.post(
                f"/account/disconnect/{link.pk}/", PROOF, secure=True
            ).status_code
            == 404
        )
    path = f"/account/disconnect/{own.pk}/"
    assert signed.get(path, secure=True).status_code == 405
    signed.post(path, {}, secure=True)
    assert SocialAccount.objects.filter(pk=own.pk).exists()
    signed.post(path, PROOF, secure=True)
    assert not SocialAccount.objects.filter(pk=own.pk).exists()
    assert not SocialToken.objects.exists()
    assert SocialAccount.objects.count() == 2


def test_change_password_and_logout(signed, member):
    other = Client(HTTP_HOST=HOST)
    signin(other, member)
    new = "breeze-horizon-example-507"
    signed.post(
        "/account/password/",
        {**PROOF, "new_password1": new, "new_password2": new},
        secure=True,
    )
    member.refresh_from_db()
    assert member.check_password(new)
    assert signed.get(HOME, secure=True).status_code == 200
    assert other.get(HOME, secure=True).url == LOGIN
    signed.post("/accounts/logout/", secure=True)
    assert signed.get(HOME, secure=True).url == LOGIN


def test_reset_verified_only(browser, member, mailoutbox):
    member.set_unusable_password()
    member.save()
    for email in ["unknown@example.org", member.email]:
        assert browser.post(RESET, {"email": email}, secure=True).status_code == 302
    assert len(mailoutbox) == 1
    body = mailoutbox[0].body
    assert "Power-Up ID" in body and "crush.lu" not in body
    url = urlsplit(re.search(r"https?://\S+", body).group())
    assert url.hostname == HOST
    path = browser.get(url.path, secure=True).url
    new = "remote-violet-morning-876"
    assert (
        browser.post(
            path, {"password1": new, "password2": new}, secure=True
        ).status_code
        == 302
    )
    member.refresh_from_db()
    assert member.check_password(new)


def test_csrf_and_expiry(signed, monkeypatch):
    strict = Client(HTTP_HOST=HOST, enforce_csrf_checks=True)
    strict.cookies = signed.cookies
    assert (
        strict.post(
            "/account/name/", PROOF, secure=True, HTTP_ORIGIN="https://" + HOST
        ).status_code
        == 403
    )
    session = signed.session
    session["powerup_id_entered"] = [int(session["_auth_user_id"]), 0]
    session.save()
    assert signed.get(HOME, secure=True).url == LOGIN


def test_staging_link_only(browser, member, rf, settings):
    from django.template import Context, Template

    template = Template("{% load powerup_id %}{% identity_url %}")
    for host in ("test.crush.lu", "test.maxlooking.lu", "crush.lu", "maxlooking.lu"):
        request = rf.get("/", HTTP_HOST=host)
        request.user = member
        link = template.render(Context({"request": request}))
        assert bool(link) == host.startswith("test.")
    settings.DJANGO_ENV = "production"
    request = rf.get("/", HTTP_HOST="test.crush.lu")
    request.user = member
    assert not template.render(Context({"request": request}))


@pytest.mark.parametrize(
    "env,flag", [("staging", True), ("production", False), ("", True)]
)
def test_production_closed_before_site_creation(browser, settings, env, flag):
    from django.contrib.sites.models import Site

    settings.DJANGO_ENV = env
    settings.POWERUP_ID_DASHBOARD_ENABLED = flag
    for path in (HOME, LOGIN, RESET, "/accounts/google/login/callback/"):
        assert (
            browser.get(path, secure=True, HTTP_HOST=PRODUCTION.host).status_code == 404
        )
    assert not Site.objects.filter(domain=PRODUCTION.host).exists()


@pytest.mark.parametrize(
    "portal,enabled,visible",
    [(PRODUCTION, False, False), (PRODUCTION, True, True), (STAGING, False, True)],
)
def test_login_only_promotes_available_services(
    browser, settings, portal, enabled, visible
):
    settings.DJANGO_ENV = "staging" if portal.staging else "production"
    settings.MAXLOOKING_PRODUCTION_ENABLED = enabled
    page = browser.get(LOGIN, secure=True, HTTP_HOST=portal.host)
    assert page.status_code == 200
    assert b"Crush.lu" in page.content
    assert (b"MaxLooking" in page.content) is visible
    assert (b"camera.webp" in page.content) is visible


def test_production_dashboard_and_links(browser, member, rf, settings, mailoutbox):
    from powerup_identity.templatetags.powerup_id import identity_url

    settings.DJANGO_ENV = "production"
    client = Client(HTTP_HOST=PRODUCTION.host)
    assert client.get(LOGIN).status_code == 404
    assert b"Staging" not in client.get(LOGIN, secure=True).content
    assert client.post(RESET, {"email": member.email}, secure=True).status_code == 302
    assert (
        urlsplit(re.search(r"https?://\S+", mailoutbox[0].body).group()).hostname
        == PRODUCTION.host
    )
    assert signin(client, member).url == HOME
    UserDataConsent.objects.filter(user=member).update(crushlu_consent_given=True)
    MaxLookingConsent.objects.create(user=member, policy_version=POLICY_VERSION)
    settings.MAXLOOKING_PRODUCTION_ENABLED = False
    assert b"maxlooking.lu" not in client.get(HOME, secure=True).content
    settings.MAXLOOKING_PRODUCTION_ENABLED = True
    page = client.get(HOME, secure=True).content
    assert b"https://crush.lu/en/id/data/" in page
    assert b"https://maxlooking.lu/profile/" in page
    assert b"Staging" not in page and b"https://test." not in page
    for host in (PRODUCTION.crush, PRODUCTION.maxlooking):
        request = rf.get("/", secure=True, HTTP_HOST=host)
        request.user = member
        assert identity_url({"request": request}) == "https://id.power-up.lu/account/"
