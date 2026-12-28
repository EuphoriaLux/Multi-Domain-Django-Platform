"""The member app's API: PKCE sign-in, the WebView bridge, events and tickets."""

import base64
import hashlib
import json
import os
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import pytest
from allauth.socialaccount.models import SocialApp
from django.conf import settings
from django.contrib.auth.models import Group, User
from django.contrib.sessions.models import Session
from django.contrib.sites.models import Site
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from crush_lu.mobile_auth import challenge_for_verifier, handoff_url
from crush_lu.models import (
    AndroidAppDevice,
    CrushProfile,
    EventRegistration,
    IOSAppDevice,
    IOSNativeAuthCode,
    MeetupEvent,
)
from crush_lu.models.profiles import UserDataConsent

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

API = "/api/app/v1"
EXCHANGE = f"{API}/auth/exchange/"
CALLBACK = "crushlu://auth"
VERIFIER = "v" * 64
CHALLENGE = (
    base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest())
    .rstrip(b"=")
    .decode()
)
UA = {"ios": "CrushLUApp/2.0", "android": "CrushLUAndroid/2.0"}


@pytest.fixture(autouse=True)
def app_api(settings):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True
    settings.IOS_AUTH_REDIRECT_URIS = [CALLBACK]
    settings.ANDROID_AUTH_REDIRECT_URIS = [CALLBACK]


def _member(name, *, consent=True):
    user = User.objects.create_user(
        username=f"{name}@example.com",
        email=f"{name}@example.com",
        first_name=name.title(),
    )
    UserDataConsent.objects.update_or_create(
        user=user, defaults={"crushlu_consent_given": consent}
    )
    CrushProfile.objects.create(
        user=user, date_of_birth="1992-05-01", gender="F", location="Luxembourg"
    )
    return user


@pytest.fixture
def member():
    return _member("lea")


@pytest.fixture
def app(member):
    """The app, signed in."""
    client = Client(HTTP_USER_AGENT=UA["android"])
    client.force_login(member)
    return client


def _event(**overrides):
    fields = {
        "title": "Quiz Night",
        "description": "Bring friends.",
        "event_type": "quiz_night",
        "location": "Café Saga",
        "address_street": "rue du Nord",
        "address_number": "7",
        "address_postcode": "2229",
        "address_town": "Luxembourg",
        "canton": "Luxembourg",
        "date_time": timezone.now() + timedelta(days=7),
        "registration_deadline": timezone.now() + timedelta(days=5),
        "max_participants": 20,
        "is_published": True,
    }
    fields.update(overrides)
    return MeetupEvent.objects.create(**fields)


def _book(user, event, status="confirmed", **fields):
    return EventRegistration.objects.create(
        user=user, event=event, status=status, **fields
    )


def _handoff(browser, platform, **params):
    return browser.get(
        f"/api/mobile/{platform}/auth/handoff/", {"redirect_uri": CALLBACK, **params}
    )


def _code(browser, platform="android"):
    response = _handoff(browser, platform, code_challenge=CHALLENGE)
    assert response.status_code == 302
    query = parse_qs(urlparse(response["Location"]).query)
    assert set(query) == {"code"}, "no complete_url: it would refuse this code"
    return query["code"][0]


def _exchange(app, code, platform="android", verifier=VERIFIER, **kwargs):
    return app.post(
        EXCHANGE,
        {"platform": platform, "code": code, "codeVerifier": verifier},
        content_type="application/json",
        **kwargs,
    )


# --------------------------------------------------------------------------
# Switch
# --------------------------------------------------------------------------


def test_everything_is_404_while_switched_off(app, settings):
    settings.MEMBER_APP_API_ENABLED = False
    for path in ("/config/", "/home/", "/events/", "/bookings/"):
        response = app.get(API + path)
        assert response.status_code == 404, path
        assert response.json() == {"code": "not_available"}
    assert _exchange(app, "anything").status_code == 404


def test_config_is_public_and_never_cached(client, settings):
    settings.MEMBER_APP_MIN_SUPPORTED_VERSION = "2.1.0"
    response = client.get(f"{API}/config/")
    assert response.json()["minSupportedVersion"] == "2.1.0"
    assert "no-store" in response["Cache-Control"]


@pytest.mark.parametrize(
    "platform, staging, url",
    [
        (
            "android",
            False,
            "https://play.google.com/store/apps/details?id=lu.crush.app",
        ),
        ("ios", False, "https://apps.apple.com/lu/app/crush-lu/id1"),
        ("android", True, ""),
        ("ios", True, ""),
    ],
)
def test_where_a_newer_version_comes_from(client, settings, platform, staging, url):
    settings.ANDROID_APP_PACKAGE = "lu.crush.app"
    settings.IOS_APP_STORE_URL = "https://apps.apple.com/lu/app/crush-lu/id1"
    with patch("crush_lu.native_staging.enabled", return_value=staging):
        response = client.get(f"{API}/config/", headers={"user-agent": UA[platform]})
    assert response.json()["storeUrl"] == url


# --------------------------------------------------------------------------
# Crash reports
# --------------------------------------------------------------------------


def _crash(client, report):
    return client.post(
        f"{API}/crash/",
        report,
        content_type="application/json",
        headers={"user-agent": UA["android"]},
    )


def test_a_crash_report_goes_into_the_log(member, caplog):
    app = Client(enforce_csrf_checks=True)
    app.force_login(member)
    response = _crash(
        app,
        {
            "error": "StateError",
            "message": "Bad state: No element",
            "stack": "#0 first\n#1 second" + "x" * 9000,
            "version": 2,
            "name": "Lea",
        },
    )
    assert response.status_code == 200
    [line] = [r.getMessage() for r in caplog.records if "[APP-CRASH]" in r.msg]
    report = json.loads(line.removeprefix("[APP-CRASH] "))
    assert "\n" not in line
    assert len(report.pop("stack")) == 4000
    # Only what a report is made of, and nothing about the member.
    assert report == {
        "error": "StateError",
        "message": "Bad state: No element",
        "platform": "android",
    }


def test_a_crash_report_needs_no_sign_in_but_a_limit(client):
    assert client.post(f"{API}/crash/", {"error": "x"}).status_code == 400
    assert _crash(client, {"message": "x"}).status_code == 400
    cache.clear()
    answers = [_crash(client, {"error": "x"}).status_code for _ in range(21)]
    assert answers == [200] * 20 + [429]


# --------------------------------------------------------------------------
# Sign-in
# --------------------------------------------------------------------------


@pytest.mark.parametrize("platform", ["ios", "android"])
def test_code_and_verifier_become_a_session(client, member, settings, platform):
    client.force_login(member)
    app = Client(HTTP_USER_AGENT=UA[platform], enforce_csrf_checks=True)

    response = _exchange(app, _code(client, platform), platform)

    assert response.status_code == 200
    assert response.json()["member"]["firstName"] == "Lea"
    assert settings.CSRF_COOKIE_NAME in response.cookies
    cookie = response.cookies[settings.SESSION_COOKIE_NAME]
    assert cookie["httponly"]
    assert cookie["max-age"] == settings.MEMBER_APP_SESSION_AGE
    assert app.get(f"{API}/home/").status_code == 200


def test_app_session_keeps_its_long_life_when_renewed(client, member, settings):
    client.force_login(member)
    app = Client(HTTP_USER_AGENT=UA["android"])
    _exchange(app, _code(client))
    key = app.cookies[settings.SESSION_COOKIE_NAME].value
    app.get(f"{API}/home/")

    later = timezone.now() + timedelta(days=30)
    with patch("django.utils.timezone.now", return_value=later), patch(
        "time.time", return_value=later.timestamp()
    ):
        assert app.get(f"{API}/home/").status_code == 200

    left = Session.objects.get(session_key=key).expire_date - later
    assert left > timedelta(seconds=settings.MEMBER_APP_SESSION_AGE - 60)
    member.refresh_from_db()
    assert member.last_login == later


def test_wrong_verifier_is_refused_and_leaves_the_code_usable(client, member):
    client.force_login(member)
    code = _code(client)
    thief, app = Client(), Client()

    for verifier in ("w" * 64, "short", ""):
        assert _exchange(thief, code, verifier=verifier).status_code == 400
    assert "_auth_user_id" not in thief.session
    assert _exchange(app, code).status_code == 200


def test_web_complete_url_cannot_spend_an_app_code(client, member):
    """Another app that caught the callback has the code but no verifier."""
    client.force_login(member)
    code = _code(client)
    thief = Client()
    thief.get(f"/api/mobile/android/auth/complete/{code}/")
    assert "_auth_user_id" not in thief.session


def test_verifier_does_not_open_a_code_issued_without_a_challenge(member):
    code = IOSNativeAuthCode.issue(member, CALLBACK)
    app = Client()
    assert _exchange(app, code).status_code == 400
    assert "_auth_user_id" not in app.session


def test_code_works_once(client, member):
    client.force_login(member)
    code = _code(client)
    first, second = Client(), Client()
    assert _exchange(first, code).status_code == 200
    assert _exchange(second, code).status_code == 400
    # The app may repeat its own request when the answer got lost.
    assert _exchange(first, code).status_code == 200


def test_exchange_refuses_a_form_post(client, member):
    client.force_login(member)
    app = Client()
    data = {"platform": "android", "code": _code(client), "codeVerifier": VERIFIER}
    assert app.post(EXCHANGE, data).status_code == 400
    assert "_auth_user_id" not in app.session


@pytest.mark.parametrize("body", ["", "[]", '{"platform": "android"}', "\\xff"])
def test_exchange_refuses_a_malformed_body(client, body):
    response = client.post(EXCHANGE, body, content_type="application/json")
    assert response.status_code == 400
    assert response.json() == {"code": "invalid_request"}


@pytest.mark.parametrize("platform", ["ios", "android"])
@pytest.mark.parametrize("challenge", ["", "short", "x" * 44, "x" * 42 + "&"])
def test_handoff_refuses_a_malformed_challenge(client, member, platform, challenge):
    client.force_login(member)
    response = _handoff(client, platform, code_challenge=challenge)
    assert response.status_code == 400
    assert not IOSNativeAuthCode.objects.exists()


@pytest.mark.parametrize("platform", ["ios", "android"])
def test_challenge_survives_the_login_page(client, member, platform):
    response = _handoff(client, platform, code_challenge=CHALLENGE)
    login_next = parse_qs(urlparse(response["Location"]).query)["next"][0]
    assert parse_qs(urlparse(login_next).query)["code_challenge"] == [CHALLENGE]

    client.force_login(member)
    callback = client.get(login_next)
    code = parse_qs(urlparse(callback["Location"]).query)["code"][0]
    assert _exchange(Client(), code, platform).status_code == 200


def test_challenge_matches_the_rfc_7636_example():
    assert (
        challenge_for_verifier("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk")
        == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
    )


def test_sign_out_ends_the_session(app):
    assert app.post(f"{API}/auth/sign-out/").status_code == 200
    response = app.get(f"{API}/home/")
    assert (response.status_code, response.json()) == (401, {"code": "signed_out"})


def test_posts_need_the_csrf_token(client, member, settings):
    client.force_login(member)
    app = Client(enforce_csrf_checks=True)
    _exchange(app, _code(client))
    assert app.post(f"{API}/auth/sign-out/").status_code == 403
    token = app.cookies[settings.CSRF_COOKIE_NAME].value
    response = app.post(f"{API}/auth/sign-out/", HTTP_X_CSRFTOKEN=token)
    assert response.status_code == 200


# --------------------------------------------------------------------------
# Staging: testers only
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "platform,callback,group",
    [
        ("ios", "crushluiosstaging://auth", "Crush iOS staging testers"),
        ("android", "crushlustaging://auth", "Crush Android staging testers"),
    ],
)
def test_staging_app_admits_testers_only(settings, member, platform, callback, group):
    settings.DJANGO_ENV = "staging"
    settings.IOS_AUTH_REDIRECT_URIS = ["crushluiosstaging://auth"]
    settings.ANDROID_AUTH_REDIRECT_URIS = ["crushlustaging://auth"]
    browser = Client()
    params = {"redirect_uri": callback, "code_challenge": CHALLENGE}
    login = browser.get(f"/api/mobile/{platform}/auth/handoff/", params)
    target = parse_qs(urlparse(login["Location"]).query)["next"][0]
    assert target == handoff_url(platform, callback, CHALLENGE)

    browser.force_login(member)
    assert browser.get(target).status_code == 403
    testers = Group.objects.create(name=group)
    member.groups.add(testers)
    callback_url = urlparse(browser.get(target)["Location"])
    code = parse_qs(callback_url.query)["code"][0]

    app = Client(HTTP_USER_AGENT=UA[platform])
    member.groups.remove(testers)
    assert _exchange(app, code, platform).status_code == 403
    assert "_auth_user_id" not in app.session

    member.groups.add(testers)
    code = parse_qs(urlparse(browser.get(target)["Location"]).query)["code"][0]
    assert _exchange(app, code, platform).status_code == 200
    assert app.get(f"{API}/home/").status_code == 200
    assert _open_page(app, "/en/events/", Client()) == "/browser/en/events/"


# --------------------------------------------------------------------------
# crush.lu pages in the phone's browser
# --------------------------------------------------------------------------


def _open_page(app, target, browser):
    """Opens the one-time address. What comes back is where it leads."""
    response = app.post(
        f"{API}/auth/web-session/", {"next": target}, content_type="application/json"
    )
    assert response.status_code == 200, response.content
    url = urlparse(response.json()["url"])
    return browser.get(f"{url.path}?{url.query}")["Location"]


def test_a_page_opens_signed_in_with_its_own_session(app, member, settings):
    browser = Client()
    target = _open_page(app, "/fr/events/?type=mixer", browser)
    assert target == "/browser/fr/events/?type=mixer"
    assert browser.session["_auth_user_id"] == str(member.pk)
    name = settings.SESSION_COOKIE_NAME
    assert browser.cookies[name].value != app.cookies[name].value


def test_a_page_in_the_browser_is_the_same_page(app, member):
    browser = Client()
    target = _open_page(app, "/fr/privacy-policy/?from=app", browser)
    page = browser.get(target)
    assert page.status_code == 200
    assert page.wsgi_request.get_full_path() == "/fr/privacy-policy/?from=app"
    assert page.wsgi_request.user == member
    assert page["Content-Language"] == "fr"


def test_other_sites_do_not_know_the_address(member, settings):
    settings.MEMBER_APP_API_ENABLED = False
    assert Client().get("/browser/fr/privacy-policy/").status_code == 404


@pytest.mark.parametrize(
    "platform, flag, counts_as_app",
    [("android", "crush_android_app", False), ("ios", "crush_ios_app", True)],
)
def test_the_browser_is_not_the_app(member, platform, flag, counts_as_app):
    """The Android app sends members there for what it does not sell. Apple does
    not even want a way to it."""
    app = Client(HTTP_USER_AGENT=UA[platform])
    app.force_login(member)
    browser = Client()
    browser.force_login(member)
    session = browser.session
    session[flag] = True
    session.save()
    _open_page(app, "/en/premium/", browser)
    assert (browser.session.get(flag) is True) == counts_as_app


def test_linking_an_account_begins_signed_in_in_the_browser(app, member):
    luxid = SocialApp.objects.create(provider="luxid", name="LuxID", client_id="x")
    luxid.sites.set(Site.objects.all())
    target = "/accounts/luxid/login/?process=connect"
    browser = Client()
    page = browser.get(_open_page(app, target, browser))
    assert page.status_code == 200
    assert page.context["process"] == "connect"
    assert page.context["user"] == member


@pytest.mark.parametrize(
    "target",
    [
        "https://evil.example/",
        "//evil.example/",
        "/\\\\evil.example",
        "events/",
        5,
        None,
    ],
)
def test_the_bridge_opens_local_pages_only(app, target):
    response = app.post(
        f"{API}/auth/web-session/", {"next": target}, content_type="application/json"
    )
    assert response.status_code == 400


def test_completion_ignores_a_foreign_next(member):
    code = IOSNativeAuthCode.issue(member, CALLBACK)
    response = Client().get(
        f"/api/mobile/android/auth/complete/{code}/", {"next": "//evil.example/"}
    )
    assert response["Location"] == "/en/dashboard/?source=android_app"


def test_the_bridge_needs_a_signed_in_app(client):
    response = client.post(
        f"{API}/auth/web-session/", {"next": "/en/"}, content_type="application/json"
    )
    assert response.status_code == 401


def test_pages_in_the_app_leave_the_bars_to_the_app(member):
    browser, webview = (
        Client(HTTP_USER_AGENT=agent)
        for agent in (UA["android"], UA["android"] + " CrushMember/2.0")
    )
    hidden = ".bottom-nav,body>footer{display:none!important}"
    for client, expected in ((browser, False), (webview, True)):
        client.force_login(member)
        html = client.get("/en/events/", HTTP_HOST="crush.lu").content.decode()
        assert (hidden in html) is expected


def test_tabs_open_real_pages(app):
    tabs = app.get(f"{API}/home/").json()["tabs"]
    assert set(tabs) == {
        "connect",
        "coaching",
        "crushId",
        "notifications",
        "dashboard",
    }
    for path in tabs.values():
        assert app.get(path).status_code in (200, 302), path


# --------------------------------------------------------------------------
# Bans and consent come from the website's middleware
# --------------------------------------------------------------------------


def test_banned_member_gets_no_data_but_can_sign_out(app, member):
    UserDataConsent.objects.filter(user=member).update(crushlu_banned=True)
    response = app.get(f"{API}/home/")
    assert (response.status_code, response.json()) == (
        403,
        {"error": "banned", "path": "/en/account/banned/"},
    )
    assert app.post(f"{API}/auth/sign-out/").status_code == 200


def test_member_without_consent_can_still_open_the_consent_page():
    user = _member("noconsent", consent=False)
    app = Client(HTTP_USER_AGENT=UA["android"])
    app.force_login(user)
    assert app.get(f"{API}/home/").status_code == 403
    assert _open_page(app, "/en/dashboard/", Client()) == "/browser/en/dashboard/"


# --------------------------------------------------------------------------
# Events
# --------------------------------------------------------------------------


def _titles(client):
    return [item["title"] for item in client.get(f"{API}/events/").json()["items"]]


def test_signed_out_visitor_sees_events_without_the_address(client):
    event = _event()
    for data in (
        client.get(f"{API}/events/").json()["items"][0],
        client.get(f"{API}/events/{event.pk}/").json(),
    ):
        assert data["place"] == {
            "name": "Luxembourg",
            "address": None,
            "canton": "Luxembourg",
        }
        assert "Saga" not in str(data) and "Nord" not in str(data)


def test_member_sees_address_booking_and_open_seats(app, member):
    event = _event()
    data = app.get(f"{API}/events/{event.pk}/").json()
    assert data["place"]["name"] == "Café Saga"
    assert "rue du Nord" in data["place"]["address"]
    assert (data["availability"], data["booking"]) == ("open", None)
    assert data["hasTicket"] is False
    assert data["bookPath"].endswith(f"/events/{event.pk}/register/")

    _book(member, event)
    data = app.get(f"{API}/events/{event.pk}/").json()
    assert data["booking"]["code"] == "confirmed"
    assert data["hasTicket"] is True


def test_times_are_luxembourg_times(app):
    event = _event(
        date_time=datetime(2027, 7, 1, 17, 0, tzinfo=dt_timezone.utc),
        registration_deadline=datetime(2027, 1, 18, 11, 0, tzinfo=dt_timezone.utc),
    )
    data = app.get(f"{API}/events/{event.pk}/").json()
    assert data["startsAt"] == "2027-07-01T19:00:00+02:00"
    assert data["bookingClosesAt"] == "2027-01-18T12:00:00+01:00"


def test_availability_follows_the_website(app, member):
    full = _event(title="Full", max_participants=1)
    _book(_member("tom2"), full)
    closed = _event(
        title="Closed", registration_deadline=timezone.now() - timedelta(hours=1)
    )
    assert app.get(f"{API}/events/{full.pk}/").json()["availability"] == "waitlist"
    assert app.get(f"{API}/events/{closed.pk}/").json()["availability"] == "closed"


def test_low_bookings_are_never_shown(app):
    """Seat counts stay hidden below the public threshold (PR #1452)."""
    event = _event(max_participants=20)
    assert app.get(f"{API}/events/{event.pk}/").json()["spotsLeft"] is None
    assert app.get(f"{API}/events/").json()["items"][0]["spotsLeft"] is None


def test_last_seats_are_shown(app):
    event = _event(max_participants=4)
    for number in range(3):
        _book(_member(f"guest{number}"), event)
    assert app.get(f"{API}/events/{event.pk}/").json()["spotsLeft"] == 1
    assert app.get(f"{API}/events/").json()["items"][0]["spotsLeft"] == 1


def test_price_is_formatted_for_the_language(app):
    paid, free = _event(registration_fee=15), _event(registration_fee=0)
    path = f"{API}/events/{paid.pk}/"
    assert app.get(path, HTTP_ACCEPT_LANGUAGE="en").json()["price"] == "€15"
    assert app.get(path, HTTP_ACCEPT_LANGUAGE="de").json()["price"] == "15 €"
    assert app.get(f"{API}/events/{free.pk}/").json()["price"] is None


def test_private_event_is_for_invited_members(app, member, client):
    event = _event(title="Private", is_private_invitation=True)
    for viewer in (client, app):
        assert _titles(viewer) == []
        response = viewer.get(f"{API}/events/{event.pk}/")
        assert (response.status_code, response.json()) == (404, {"code": "not_found"})

    event.invited_users.add(member)
    assert _titles(app) == ["Private"]
    assert app.get(f"{API}/events/{event.pk}/").status_code == 200


def test_unpublished_and_past_events_are_not_listed(app):
    draft = _event(title="Draft", is_published=False)
    _event(title="Over", date_time=timezone.now() - timedelta(days=3))
    assert _titles(app) == []
    assert app.get(f"{API}/events/{draft.pk}/").status_code == 404


def test_crush_cache_is_hidden_in_the_iphone_app(member, settings):
    event = _event(title="Cache", event_type="crush_cache")
    ios = Client(HTTP_USER_AGENT=UA["ios"])
    ios.force_login(member)
    android = Client(HTTP_USER_AGENT=UA["android"])
    android.force_login(member)
    assert (_titles(ios), _titles(android)) == ([], ["Cache"])
    assert ios.get(f"{API}/events/{event.pk}/").status_code == 404


def test_labels_follow_the_app_language(app):
    event = _event(event_type="speed_dating")
    path = f"{API}/events/{event.pk}/"
    german = app.get(path, HTTP_ACCEPT_LANGUAGE="de").json()
    assert german["webPath"].startswith("/de/")
    french = app.get(path, HTTP_ACCEPT_LANGUAGE="fr").json()
    assert french["webPath"].startswith("/fr/")


# --------------------------------------------------------------------------
# Bookings, ticket, home
# --------------------------------------------------------------------------


def test_bookings_split_into_upcoming_and_past(app, member):
    soon, later = _event(title="Soon"), _event(
        title="Later", date_time=timezone.now() + timedelta(days=30)
    )
    over = _event(title="Over", date_time=timezone.now() - timedelta(days=3))
    gone = _event(title="Gone")
    for event in (later, soon):
        _book(member, event)
    _book(member, over, "attended")
    _book(member, gone, "cancelled")
    _book(_member("other"), _event(title="Not mine"))

    data = app.get(f"{API}/bookings/").json()
    assert [b["event"]["title"] for b in data["upcoming"]] == ["Soon", "Later"]
    assert [b["event"]["title"] for b in data["past"]] == ["Over"]
    assert data["upcoming"][0]["hasTicket"] is True

    home = app.get(f"{API}/home/").json()
    assert home["nextBooking"]["event"]["title"] == "Soon"
    assert home["member"]["firstName"] == "Lea"
    assert home["unreadNotifications"] == 0


def test_ticket_says_when_payment_is_due(app, member):
    event = _event(registration_fee=15)
    registration = _book(member, event, "pending")
    path = f"{API}/events/{event.pk}/ticket/"
    assert app.get(path).json()["paymentDue"] is True
    registration.payment_confirmed = True
    registration.save()
    assert app.get(path).json()["paymentDue"] is False


def test_ticket_carries_the_code_a_coach_scans(app, member):
    event = _event()
    registration = _book(member, event)
    data = app.get(f"{API}/events/{event.pk}/ticket/").json()
    page = app.get(f"/en/events/{event.pk}/ticket/")
    assert page.context["checkin_url"] == data["checkinUrl"]
    assert data["number"] == f"#{registration.pk}"
    assert (data["checkedIn"], data["table"], data["paymentDue"]) == (
        False,
        None,
        False,
    )


@pytest.mark.parametrize("status", ["waitlist", "cancelled", "no_show"])
def test_no_ticket_without_a_seat(app, member, status):
    event = _event()
    _book(member, event, status)
    assert app.get(f"{API}/events/{event.pk}/ticket/").status_code == 404


def test_ticket_of_someone_else_is_not_served(app):
    event = _event()
    _book(_member("other"), event)
    assert app.get(f"{API}/events/{event.pk}/ticket/").status_code == 404


# --------------------------------------------------------------------------
# Contract with the app
# --------------------------------------------------------------------------

APP_FIXTURES = Path(settings.BASE_DIR) / "mobile" / "app" / "test" / "fixtures"


def _shape(value):
    """Keys and JSON types, without the values."""
    if isinstance(value, dict):
        return {key: _shape(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_shape(item) for item in value]
    return type(value).__name__


def test_the_apps_test_data_looks_like_real_answers(app, member):
    """The app's own tests run on these files. If this fails, the API changed:
    old versions of the app still read the old shape, so add fields rather
    than rename them, and update the files with the new ones."""
    start = timezone.now() + timedelta(days=7)
    booked = _event(date_time=start, registration_fee=15, languages=["en", "fr"])
    _event(
        title="Mixer",
        event_type="mixer",
        date_time=start + timedelta(days=1),
        max_participants=4,
    )
    _book(member, booked)
    _book(_member("other"), booked)
    past = _event(title="Past", date_time=timezone.now() - timedelta(days=9))
    _book(member, past, "attended")

    for name, path in {
        "home": "/home/",
        "events": "/events/",
        "event": f"/events/{booked.pk}/",
        "bookings": "/bookings/",
        "ticket": f"/events/{booked.pk}/ticket/",
    }.items():
        answer = app.get(API + path).json()
        file = APP_FIXTURES / f"{name}.json"
        if os.getenv("WRITE_APP_FIXTURES"):
            file.write_text(json.dumps(answer, indent=2, ensure_ascii=False) + "\n")
        assert _shape(json.loads(file.read_text())) == _shape(answer), name


@pytest.mark.parametrize(
    "platform, model, address",
    [
        (
            "android",
            AndroidAppDevice,
            {"registrationToken": "token-1", "packageName": "lu.crush.app"},
        ),
        (
            "ios",
            IOSAppDevice,
            {
                "deviceToken": "token-1",
                "bundleId": "lu.crush.app",
                "environment": "production",
            },
        ),
    ],
)
def test_the_phone_gets_pushes_until_the_member_signs_out(
    member, platform, model, address
):
    """What `mobile/app/lib/src/push.dart` sends, with the CSRF check on."""
    app = Client(HTTP_USER_AGENT=UA[platform], enforce_csrf_checks=True)
    app.force_login(member)
    app.cookies["csrftoken"] = "c" * 32
    headers = {"X-CSRFToken": "c" * 32}

    response = app.post(
        f"/api/mobile/{platform}/devices/register/",
        {**address, "appVersion": "2.0.0", "appBuild": "7"},
        content_type="application/json",
        headers=headers,
    )
    assert response.status_code == 200, response.content
    device = model.objects.get(user=member)
    assert (device.enabled, device.app_build) == (True, "7")

    assert app.post(f"{API}/auth/sign-out/", headers=headers).status_code == 200
    device.refresh_from_db()
    assert not device.enabled
