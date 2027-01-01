"""Joining in the member app: the welcome, the phone number, the coaches, the
profile and getting verified (``crush_lu/api_member_app_screens_joining.py``)."""

import json
import os
from datetime import timedelta
from unittest.mock import patch

import pytest
from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount, SocialApp
from django.contrib.sites.models import Site
from django.core.cache import cache
from django.utils import timezone

from crush_lu.models import (
    CrushProfile,
    PhoneOTP,
    PremiumMembership,
    ProfileSubmission,
)
from crush_lu.onboarding import INTENT_PROBE_CHOICES
from crush_lu.services.whatsapp import WhatsAppSendResult
from crush_lu.tests.real_person_check_helpers import make_member
from crush_lu.tests.test_coaching_offers import _second_coach
from crush_lu.tests.test_crush_connect import _get_coach
from crush_lu.tests.test_event_lobby import _make_event
from crush_lu.tests.test_member_app_api import APP_FIXTURES, _shape
from crush_lu.tests.test_member_app_booking import LANGUAGES
from crush_lu.tests.test_member_app_screens import (
    _app,
    _assert_page_says,
    _buttons,
    _get,
    _kind,
    _post,
    _tap,
    _words,
)
from crush_lu.tests.test_pending_member_photos import _jpeg
from crush_lu.tests.test_verification_nudges import make_pending_user

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

ENTRY = "/en/onboarding/"
WELCOME = "/en/welcome/"
PHONE = "/en/onboarding/phone/"
COACHES = "/en/onboarding/coach-intro/"
PROFILE = "/en/create-profile/"
VERIFY = "/en/id/verify/"
REJECTED = "/en/profile/rejected/"
DASHBOARD = "/en/dashboard/"
NUMBER = "+352621123456"


@pytest.fixture(autouse=True)
def app_on(settings):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True


@pytest.fixture
def whatsapp(settings):
    """Codes can be sent. The fake keeps the last one."""
    settings.META_WHATSAPP_ACCESS_TOKEN = "x"
    settings.META_PHONE_NUMBER_ID = "x"
    with patch(
        "crush_lu.services.whatsapp.send_otp",
        return_value=WhatsAppSendResult(ok=True, wa_message_id="m"),
    ) as send:
        yield send


def _luxid_app():
    app = SocialApp.objects.create(
        provider="luxid", name="LuxID", client_id="test", secret="test"
    )
    app.sites.add(*Site.objects.all())


def _link_luxid(user):
    # Without what the sign-in does with a linked account.
    SocialAccount.objects.bulk_create(
        [SocialAccount(user=user, provider="luxid", uid=f"lux-{user.pk}")]
    )


def _joiner(name="nora", **state):
    """Has seen the welcome and nothing else, unless ``state`` says so."""
    fresh = {
        "date_of_birth": None,
        "gender": "",
        "location": "",
        "completion_status": "not_started",
        "verification_status": "incomplete",
        "phone_verified": False,
        "welcome_seen_at": timezone.now(),
        "submitted_hours_ago": None,
    }
    user = make_pending_user(name, **{**fresh, **state})
    EmailAddress.objects.create(
        user=user, email=user.email, verified=True, primary=True
    )
    return user


CONFIRMED = {"phone_verified": True, "phone_number": NUMBER}


def _builder(name="nora", **state):
    """Builds the profile now."""
    return _joiner(name, coach_intro_seen_at=timezone.now(), **{**CONFIRMED, **state})


def _filled(name="nora", **state):
    return _builder(
        name,
        **{
            "date_of_birth": timezone.now().date() - timedelta(days=30 * 365),
            "gender": "F",
            "location": "canton-luxembourg",
            "event_languages": ["en", "fr"],
            **state,
        },
    )


def _waiting(name="nora", **state):
    """Has submitted the profile."""
    done = {"verification_status": "pending", "completion_status": "submitted"}
    return _filled(name, **{**done, **state})


def _review(user, coach=None, **state):
    return ProfileSubmission.objects.create(
        profile=user.crushprofile, coach=coach, **state
    )


def _text(screen):
    return "\n".join(_words(screen["blocks"]))


def _questions(screen):
    return {
        field["name"]: field
        for form in _kind(screen, "form")
        for section in form["sections"]
        for field in section["fields"]
    }


def _submit(app, screen, **answers):
    """Sends the form of a screen as the app does."""
    [form] = _kind(screen, "form")
    fields = {name: field["value"] for name, field in _questions(screen).items()}
    assert set(answers) <= set(fields)
    response = _post(
        app, form["submit"]["send"], {**form["submit"]["data"], **fields, **answers}
    )
    assert response.status_code == 200, response.content
    return response.json()


def _errors(screen):
    return {
        name: field["error"]
        for name, field in _questions(screen).items()
        if field["error"]
    }


# --------------------------------------------------------------------------
# Which step comes next
# --------------------------------------------------------------------------


def test_every_step_leads_to_the_one_that_is_missing():
    user = _joiner(welcome_seen_at=None)
    app, profile = _app(user), user.crushprofile
    assert _get(app, ENTRY)["path"] == WELCOME
    assert _get(app, PHONE)["path"] == WELCOME

    CrushProfile.objects.filter(pk=profile.pk).update(welcome_seen_at=timezone.now())
    for path in (ENTRY, COACHES):
        assert _get(app, path)["path"] == PHONE
    assert _get(app, PROFILE)["path"] == ENTRY

    CrushProfile.objects.filter(pk=profile.pk).update(**CONFIRMED)
    assert _get(app, ENTRY)["path"] == COACHES
    assert "blocks" in _get(app, COACHES)
    assert _get(app, ENTRY)["path"] == PROFILE
    assert _get(app, VERIFY)["path"] == PROFILE

    profile.refresh_from_db()
    profile.verification_status = "pending"
    profile.save()
    assert _get(app, ENTRY)["path"] == VERIFY

    CrushProfile.objects.filter(pk=profile.pk).update(verification_status="rejected")
    for path in (ENTRY, VERIFY):
        assert _get(app, path)["path"] == REJECTED


def test_addresses_that_only_lead_on():
    app = _app(_waiting())
    assert _get(app, "/en/onboarding/screening-call/")["path"]
    assert _get(app, "/en/profile/preferences/")["path"] == DASHBOARD
    for path in (ENTRY, COACHES, REJECTED):
        assert _post(app, path).status_code == 400


# --------------------------------------------------------------------------
# Welcome
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("intent", ["", *dict(INTENT_PROBE_CHOICES)])
def test_the_welcome(intent, language):
    user = _joiner(welcome_seen_at=None, intent_probe=intent)
    screen = _get(_app(user), WELCOME, language)
    title = _kind(screen, "heading")[0]["text"]
    _assert_page_says(user, WELCOME, screen, language, but=title.split("\n"))
    assert "Nora" in title and "<" not in title
    assert user.crushprofile.welcome_seen_at is None
    user.crushprofile.refresh_from_db()
    assert user.crushprofile.welcome_seen_at


def test_the_answer_to_the_welcome():
    user = _joiner()
    app = _app(user)
    screen = _get(app, WELCOME)
    answer = _tap(app, screen, str(dict(INTENT_PROBE_CHOICES)["events"]))
    assert answer["path"] is None
    user.crushprofile.refresh_from_db()
    assert user.crushprofile.intent_probe == "events"
    chosen = [
        action["data"]["intent"]
        for action in _buttons(_get(app, WELCOME)).values()
        if action["look"] == "main"
    ]
    assert chosen == ["events"]
    for wrong in ("x", None, ["events"], {}):
        assert _post(app, WELCOME, {"intent": wrong}).status_code == 400


def test_an_address_that_is_not_confirmed():
    user = _joiner()
    EmailAddress.objects.update(verified=False)
    screen = _get(_app(user), WELCOME)
    _assert_page_says(user, WELCOME, screen, but=("Hi Nora,", "welcome to Crush.lu."))
    [card] = _kind(screen, "card")
    assert user.email in card["text"] and "<" not in card["text"]
    assert card["actions"][0]["path"].endswith("sub=settings")


# --------------------------------------------------------------------------
# Phone number
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("has_luxid", [False, True])
@pytest.mark.parametrize("has_whatsapp", [False, True])
def test_confirming_a_number(has_whatsapp, has_luxid, language, request):
    if has_whatsapp:
        request.getfixturevalue("whatsapp")
    user = _joiner()
    if has_luxid:
        _link_luxid(user)
    screen = _get(_app(user), PHONE, language)
    [sms] = [a for a in _buttons(screen).values() if a.get("browser")]
    assert sms["path"] == PHONE.replace("/en/", f"/{language}/")
    # Without WhatsApp the page has a field for the number and "Verify".
    but = () if has_whatsapp else (sms["button"],)
    _assert_page_says(user, PHONE, screen, language, but=but)
    assert bool(_kind(screen, "form")) == has_whatsapp


def test_unrestricted_whatsapp_is_listed_on_page_and_in_app(settings, whatsapp):
    settings.WHATSAPP_OTP_ALLOWED_COUNTRY_CODES = []
    user = _joiner()
    screen = _get(_app(user), PHONE)
    assert "WhatsApp · All calling codes" in _text(screen)
    _assert_page_says(user, PHONE, screen, "en")


@pytest.mark.parametrize("language", LANGUAGES)
def test_a_number_that_is_confirmed(language):
    user = _joiner(**CONFIRMED)
    screen = _get(_app(user), PHONE, language)
    _assert_page_says(user, PHONE, screen, language)
    assert NUMBER in _text(screen) and not _kind(screen, "form")


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_code(language, whatsapp):
    user = _joiner()
    PhoneOTP.objects.create(
        user=user,
        phone_number=NUMBER,
        code_hash="x",
        channel=PhoneOTP.Channel.WHATSAPP,
        expires_at=timezone.now() + timedelta(minutes=2),
    )
    app = _app(user)
    # The app was closed while the member looked at WhatsApp.
    screen = _get(app, PHONE, language)
    sent_to = _kind(screen, "text")[0]["text"].split("\n")[0]
    _assert_page_says(user, PHONE, screen, language, but=(sent_to, "Verification code"))
    assert NUMBER in sent_to
    PhoneOTP.objects.update(expires_at=timezone.now())
    assert "phone_number" in _questions(_get(app, PHONE, language))


def test_from_the_number_to_the_code_and_on(whatsapp):
    user = _joiner()
    app = _app(user)
    screen = _get(app, PHONE)
    assert _questions(screen)["phone_number"]["value"] == "+352 "

    answer = _submit(app, screen, phone_number="+352 621 123 456")
    code = whatsapp.call_args.args[1]
    screen = answer["screen"]
    assert answer["message"] and set(_questions(screen)) == {"code"}

    wrong = "000000" if code != "000000" else "111111"
    screen = _submit(app, screen, code=wrong)["screen"]
    assert _errors(screen)["code"]

    screen = _tap(app, screen, "Change phone number")["screen"]
    assert set(_questions(screen)) == {"phone_number"}

    screen = _submit(app, _get(app, PHONE), code=code)
    assert screen["path"] == ENTRY
    user.crushprofile.refresh_from_db()
    assert user.crushprofile.phone_verified
    assert user.crushprofile.phone_number == NUMBER
    # Sent once more: the first answer was lost on the way.
    assert _post(app, PHONE, {"phone_number": NUMBER, "code": code}).json()["path"]
    answer = _post(app, PHONE, {"phone_number": NUMBER}).json()
    assert "already verified" in answer["message"]


def test_a_number_that_cannot_be_used(whatsapp):
    _waiting("other")
    app = _app(_joiner())
    screen = _submit(app, _get(app, PHONE), phone_number="12")["screen"]
    assert _errors(screen) == {"phone_number": "A valid phone number is required"}
    assert _questions(screen)["phone_number"]["value"] == "12"

    screen = _submit(app, screen, phone_number=NUMBER)["screen"]
    assert "already associated" in _errors(screen)["phone_number"]
    assert "already linked to another account" in _text(screen)
    assert whatsapp.call_count == 0
    for wrong in ({}, {"phone_number": 1}, {"phone_number": NUMBER, "code": 1}):
        assert _post(app, PHONE, wrong).status_code == 400


def test_a_verified_member_without_a_number(whatsapp):
    user = _waiting(
        verification_status="verified", is_approved=True, phone_verified=False
    )
    CrushProfile.objects.update(welcome_seen_at=None)
    screen = _get(_app(user), PHONE)
    assert _kind(screen, "steps") == []
    [sms] = [a for a in _buttons(screen).values() if a.get("browser")]
    assert sms["path"] == "/en/id/profile/?section=contact"


# --------------------------------------------------------------------------
# The coaches
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("who", ["new", "old", "luxid"])
def test_the_coaches(who, language):
    _luxid_app()
    _get_coach()
    _second_coach("Ben")
    user = _joiner(**CONFIRMED)
    if who == "old":
        user.date_joined -= timedelta(days=90)
        user.save()
    if who == "luxid":
        _link_luxid(user)
    screen = _get(_app(user), COACHES, language)
    _assert_page_says(user, COACHES, screen, language)
    assert (NUMBER in _text(screen)) == (who == "new")
    [faces] = _kind(screen, "coaches")
    assert "Ben" in [coach["name"] for coach in faces["items"]]
    assert list(_buttons(screen).values())[-1]["path"].endswith("/create-profile/")
    user.crushprofile.refresh_from_db()
    assert user.crushprofile.coach_intro_seen_at


# --------------------------------------------------------------------------
# The profile
# --------------------------------------------------------------------------


def _section(number, path=PROFILE):
    return f"{path}?section={number}"


def _where(screen):
    """Which section it is: words on the page that have elements around them."""
    return _kind(screen, "steps")[-1]["label"]


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("number", [1, 2, 3, 4])
def test_the_sections_of_the_profile(number, language):
    user = _filled(photo_1="users/1/photos/test.jpg")
    screen = _get(_app(user), _section(number), language)
    born = "" if number != 4 else _kind(screen, "rows")[0]["items"][4]["text"]
    _assert_page_says(user, PROFILE, screen, language, but=(born, _where(screen)))
    assert _kind(screen, "steps")[1]["step"] == number


def test_building_the_profile():
    user = _builder()
    app = _app(user)
    # Nothing can be skipped before the basics are there.
    screen = _get(app, _section(3))
    fields = _questions(screen)
    assert fields["event_languages"]["value"] == ["en"]
    assert fields["date_of_birth"]["first"] < fields["date_of_birth"]["last"]

    screen = _submit(app, screen)["screen"]
    assert _errors(screen) or _kind(screen, "form")[0]["error"]
    answer = _submit(
        app,
        screen,
        date_of_birth="1995-03-04",
        gender="F",
        location="canton-luxembourg",
        event_languages=["en", "lu"],
    )
    assert answer["path"] == _section(2)

    screen = _get(app, answer["path"])
    fields = _questions(screen)
    assert fields["ask_me_about"]["within"] == "interests_new"
    interests = [option["value"] for option in fields["interests_new"]["options"][:3]]
    quality = fields["qualities_ids"]["options"][0]["value"]
    answer = _submit(
        app,
        screen,
        qualities_ids=[quality],
        interests_new=interests,
        ask_me_about=[interests[0]],
        event_vibe=fields["event_vibe"]["options"][0]["value"],
    )
    assert answer["path"] == _section(3)

    screen = _get(app, answer["path"])
    [photos] = _kind(screen, "ownPhotos")
    assert [photo["photo"] for photo in photos["items"]] == [None] * 3
    answer = _submit(app, screen, show_exact_age=True)
    assert answer["path"] == _section(4)

    profile = CrushProfile.objects.get(user=user)
    assert (profile.gender, profile.location) == ("F", "canton-luxembourg")
    assert str(profile.date_of_birth) == "1995-03-04"
    assert profile.event_languages == ["en", "lu"]
    assert [str(t.pk) for t in profile.qualities.all()] == [quality]
    assert {str(i.pk) for i in profile.interests_new.all()} == set(interests)
    assert [str(pk) for pk in profile.ask_me_about] == [interests[0]]
    assert profile.event_vibe
    assert (profile.show_full_name, profile.show_exact_age) == (False, True)

    screen = _get(app, answer["path"])
    text = _text(screen)
    assert "4 Mar 1995" in text and "Luxembourg" in text and NUMBER in text
    answer = _tap(app, screen, "Submit Profile")
    assert answer["path"] == VERIFY
    profile.refresh_from_db()
    assert profile.verification_status == "pending"
    assert "blocks" in _get(app, VERIFY)


def test_a_wrong_answer_stays_on_the_screen():
    app = _app(_filled())
    screen = _get(app, _section(1))
    screen = _submit(app, screen, date_of_birth="2020-01-01", gender="M")["screen"]
    assert _kind(screen, "form")[0]["error"] or _errors(screen)
    assert _questions(screen)["gender"]["value"] == "M"

    screen = _submit(app, _get(app, _section(1)), event_languages=[])["screen"]
    assert _questions(screen)["event_languages"]["value"] == []
    for wrong in ({}, {"section": 5}, {"section": "1"}):
        assert _post(app, PROFILE, wrong).status_code == 400
    for wrong in ("0", "5", "x"):
        assert _kind(_get(app, _section(wrong)), "steps")[1]["step"] == 4


def test_photos_while_joining():
    app = _app(_filled())
    answer = app.post("/api/app/v1/id/photos/1/", {"photo": _jpeg()})
    assert answer.status_code == 200, answer.content
    [photos] = _kind(_get(app, _section(3)), "ownPhotos")
    assert photos["items"][0]["photo"]["url"]
    [rows] = _kind(_get(app, _section(4)), "rows")
    assert len(rows["items"][0]["photos"]) == 1
    assert _post(app, "/api/app/v1/id/photos/1/remove/").status_code == 200
    assert _kind(_get(app, _section(3)), "ownPhotos")[0]["items"][0]["photo"] is None
    # The editor of the profile is for later.
    assert app.get("/api/app/v1/id/profile/").json()["path"].endswith(PROFILE)


def test_the_address_has_to_be_confirmed_to_submit():
    user = _filled()
    EmailAddress.objects.update(verified=False)
    app = _app(user)
    answer = _tap(app, _get(app, _section(4)), "Submit Profile")
    assert answer["path"].endswith("sub=settings") and answer["message"]
    assert "blocks" in _get(app, answer["path"])


@pytest.mark.parametrize("language", LANGUAGES)
def test_changing_the_profile_while_waiting(language):
    user = _waiting()
    path = f"{PROFILE}?edit=1"
    screen = _get(_app(user), path, language)
    _assert_page_says(user, path, screen, language, but=(_where(screen),))
    [steps] = _kind(screen, "steps")
    assert steps["step"] == 4
    back = list(_buttons(screen).values())[-1]
    assert back["path"].endswith("section=3&edit=1") and back["instead"]
    assert _get(_app(user), PROFILE)["path"] == VERIFY


def test_what_a_coach_wants_changed():
    user = _waiting()
    _review(user, status="revision", feedback_to_user="Please smile.")
    app = _app(user)
    screen = _get(app, PROFILE)
    _assert_page_says(user, PROFILE, screen, but=(_where(screen),))
    assert _kind(screen, "card")[0]["text"] == "Please smile."


# --------------------------------------------------------------------------
# Getting verified
# --------------------------------------------------------------------------


def _new(**state):
    return _waiting(**state)


def _long_waiting(name="nora", **state):
    user = _waiting(name, **state)
    user.date_joined -= timedelta(days=90)
    user.save()
    return user


def _linked():
    user = _long_waiting()
    _link_luxid(user)
    return user


def _asked_for_a_call():
    user = _long_waiting()
    _review(user)
    return user


def _with_coach(name="nora", phone_number=NUMBER, **state):
    user = _long_waiting(name, phone_number=phone_number)
    _review(user, _coach(), **state)
    return user


def _coach():
    coach = _get_coach()
    coach.phone_number = "+352 691 000 000"
    coach.save()
    coach.user.first_name, coach.user.last_name = "Claire", "Muller"
    coach.user.save()
    return coach


def _entry_event():
    event = _make_event(starts_in_minutes=5 * 24 * 60)
    event.registration_deadline = event.date_time
    event.profile_requirement = "completed"
    event.save()


def _premium_first():
    user = _long_waiting()
    PremiumMembership.objects.create(user=user, coach=_coach(), status="pending")
    return user


SITUATIONS = {
    "new": _new,
    "waiting": _long_waiting,
    "luxid": _linked,
    "call": _asked_for_a_call,
    "coach": _with_coach,
    "note": lambda: _with_coach(candidate_note="After six, please."),
    "looked at": lambda: _with_coach(status="under_review"),
    "revision": lambda: _with_coach(status="revision", feedback_to_user="Smile."),
    "approved": lambda: _with_coach(status="approved"),
    "recontact": lambda: _with_coach(status="recontact_coach"),
    "paused": lambda: _with_coach(is_paused=True),
    "premium": _premium_first,
}


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("has_luxid_app", [False, True])
@pytest.mark.parametrize("situation", SITUATIONS)
def test_getting_verified(situation, has_luxid_app, language, settings):
    settings.VERIFICATION_COACH_CALL_REQUESTS_ENABLED = True
    if has_luxid_app:
        _luxid_app()
    user = SITUATIONS[situation]()
    _entry_event()
    with patch("crush_lu.signals._execute_luxid_direct_verify", return_value=False):
        screen = _get(_app(user), VERIFY, language)
        # A script of the page writes the note.
        _assert_page_says(user, VERIFY, screen, language, but=("After six, please.",))
    assert _kind(screen, "steps")[0]["step"] == 5


def test_premium_is_not_named_on_an_iphone():
    user = _long_waiting()
    assert "Premium" in _text(_get(_app(user), VERIFY))
    screen = _get(_app(user, "ios"), VERIFY)
    _assert_page_says(user, VERIFY, screen, platform="ios")
    assert "Premium" not in _text(screen)


def test_asking_for_a_call(settings):
    settings.VERIFICATION_COACH_CALL_REQUESTS_ENABLED = True
    user = _long_waiting()
    app = _app(user)
    answer = _tap(app, _get(app, VERIFY), "Request a call with a Coach")
    assert answer["path"] is None and "Request sent" in answer["message"]
    assert ProfileSubmission.objects.get(profile__user=user).status == "pending"
    assert "Request a call with a Coach" not in _buttons(_get(app, VERIFY))
    assert _post(app, VERIFY, {}).status_code == 400

    for _attempt in range(4):
        _post(app, VERIFY, {"call": True})
    answer = _post(app, VERIFY, {"call": True})
    assert answer.status_code == 409 and answer.json()["message"]


def test_a_note_for_the_coach():
    user = _with_coach()
    app = _app(user)
    screen = _get(app, VERIFY)
    assert _kind(screen, "fold")[0]["title"] == "Send a note to your coach"
    screen = _submit(app, screen, note="Short")["screen"]
    assert "between 10 and 500" in _errors(screen)["note"]
    assert _questions(screen)["note"]["value"] == "Short"
    assert len(_kind(screen, "fold")) == 1

    answer = _submit(app, screen, note="After six, please.")
    assert answer["message"] == "Note sent to your coach"
    assert ProfileSubmission.objects.get().candidate_note == "After six, please."
    assert "After six, please." in _text(_get(app, VERIFY))
    assert _post(app, VERIFY, {"note": 1}).status_code == 400


# --------------------------------------------------------------------------
# Getting verified on video, for Connect Week
# --------------------------------------------------------------------------


@pytest.fixture
def video(settings):
    settings.DEBUG = True
    settings.CONNECT_REAL_PERSON_CHECK_ENABLED = True
    settings.CONNECT_VIDEO_VERIFICATION_MODE = "public"
    settings.CONNECT_WEEK_HUMAN_VERIFICATION_REQUIRED = True
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    settings.CRUSH_CONNECT_LAUNCHED = True
    member = make_member("video_member")
    CrushProfile.objects.filter(user=member).update(approved_at=timezone.now())
    member.refresh_from_db()
    return member


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("platform", ["android", "ios"])
def test_the_video_verification(video, platform, language):
    app = _app(video, platform)
    screen = _get(app, VERIFY, language)
    _assert_page_says(video, VERIFY, screen, language, platform)
    [ask] = [a for a in _buttons(screen).values() if a.get("data") == {"video": True}]
    assert _post(app, ask["send"], ask["data"]).status_code == 200

    screen = _get(app, VERIFY, language)
    _assert_page_says(video, VERIFY, screen, language, platform)
    [cancel] = [
        a for a in _buttons(screen).values() if a.get("data") == {"cancel": True}
    ]
    assert _post(app, cancel["send"], cancel["data"]).status_code == 200
    assert ask in _buttons(_get(app, VERIFY, language)).values()
    assert _post(app, VERIFY, {}).status_code == 400


def test_a_video_verification_that_cannot_be_asked_for(video, settings):
    app = _app(video)
    screen = _get(app, VERIFY)
    settings.CONNECT_VIDEO_VERIFICATION_MODE = "off"
    action = _buttons(screen)["Request a video verification"]
    answer = _post(app, action["send"], action["data"])
    assert answer.status_code == 409
    assert "could not be saved" in answer.json()["message"]


# --------------------------------------------------------------------------
# Not approved
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("feedback", ["", "This is not a photo of you."])
def test_not_approved(feedback, language):
    user = _waiting(verification_status="rejected")
    _review(user, status="rejected", feedback_to_user=feedback)
    screen = _get(_app(user), REJECTED, language)
    _assert_page_says(user, REJECTED, screen, language)
    assert feedback in _text(screen)
    assert _get(_app(_waiting("other", phone_number="+352621000009")), REJECTED)["path"]


# --------------------------------------------------------------------------
# For the app's own tests
# --------------------------------------------------------------------------


def test_the_screens_the_app_is_tested_with_look_like_real_ones(whatsapp, settings):
    settings.VERIFICATION_COACH_CALL_REQUESTS_ENABLED = True
    _luxid_app()
    _get_coach()
    _second_coach("Ben")
    screens = {}

    def keep(name, user, path, *sent):
        app = _app(user)
        screens[name] = {
            "path": path,
            "screen": _get(app, path),
            "answers": [_post(app, path, data).json() for data in sent],
        }

    joiner = _joiner()
    keep("welcome", joiner, WELCOME, {"intent": "events"})
    code = {"phone_number": NUMBER}
    keep("phone", joiner, PHONE, code, {**code, "code": ""})
    keep("coachIntro", _joiner("ada", **CONFIRMED), COACHES)
    builder = _filled("ida", phone_number="+352621000003")
    CrushProfile.objects.filter(user=builder).update(photo_1="users/1/photos/test.jpg")
    # What the app sends is tested above.
    keep("basics", builder, _section(1))
    keep("identity", builder, _section(2))
    keep("photos", builder, _section(3))
    keep("review", builder, _section(4))
    keep("verify", _waiting("eva", phone_number="+352621000004"), VERIFY)
    keep("coach", _with_coach(name="ola", phone_number="+352621000005"), VERIFY)

    file = APP_FIXTURES / "joining.json"
    if os.getenv("WRITE_APP_FIXTURES"):
        file.write_text(json.dumps(screens, indent=1, ensure_ascii=False) + "\n")
    assert _shape(json.loads(file.read_text())) == _shape(screens)
