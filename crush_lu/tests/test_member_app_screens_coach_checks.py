"""The verification channel and the real-person checks in the member app
(``crush_lu/api_member_app_screens_coach_checks.py``)."""

import json
import os
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.utils import timezone

from crush_lu.models import (
    CallAttempt,
    ConnectRealPersonCheck,
    CrushProfile,
    ProfileSubmission,
    ScreeningSlot,
)
from crush_lu.real_person_check_rules import REQUIRED_CHECKLIST_KEYS
from crush_lu.services.real_person_check import claim_check
from crush_lu.services.verification_appointments import arrange_appointment
from crush_lu.services.verification_funnel import (
    claim_video_request,
    request_verification,
)
from crush_lu.tests.real_person_check_helpers import make_coach, make_member, profile_of
from crush_lu.tests.test_crush_connect import _grant_consent
from crush_lu.tests.test_member_app_api import APP_FIXTURES, _shape
from crush_lu.tests.test_member_app_booking import LANGUAGES
from crush_lu.tests.test_member_app_screens import (
    _app,
    _buttons,
    _get,
    _kind,
    _post,
    _tap,
    _words,
)
from crush_lu.tests.test_member_app_screens_coach import coach_page
from crush_lu.tests.test_member_app_screens_extras import _fields

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

CHANNEL = "/en/coach/channel/"
# The names of the ticks, which nobody reads.
TICKS = [f"tick_{key}" for key in REQUIRED_CHECKLIST_KEYS["video"]]
BADGES = CHANNEL + "?work=badges"


@pytest.fixture(autouse=True)
def app_on(settings):
    cache.clear()
    settings.DEBUG = True  # a video call without a server for it
    settings.MEMBER_APP_API_ENABLED = True
    settings.CONNECT_REAL_PERSON_CHECK_ENABLED = True
    settings.CONNECT_REAL_PERSON_BADGE_VISIBLE = True
    settings.CONNECT_VIDEO_VERIFICATION_MODE = "public"
    settings.CONNECT_WEEK_HUMAN_VERIFICATION_REQUIRED = True
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    settings.CRUSH_CONNECT_LAUNCHED = True


class Team:
    def __init__(self):
        self.coach = make_coach("app_coach")
        self.coach_user = self.coach.user
        _grant_consent(self.coach_user)

    def member(self, name="lea", number="352621123456"):
        user = make_member(name)
        CrushProfile.objects.filter(user=user).update(
            phone_number=f"+{number}", phone_verified=True, approved_at=timezone.now()
        )
        user.refresh_from_db()
        return user


@pytest.fixture
def team(db):
    return Team()


@pytest.fixture
def badge(team):
    """A check of a member who asked for nothing."""
    team.lea = team.member()
    team.check = claim_check(team.coach, profile_of(team.lea).pk)
    return team


@pytest.fixture
def video(team):
    """A check that a member asked for, to open Connect Week."""
    team.lea = team.member()
    team.check = claim_video_request(team.coach, request_verification(team.lea).pk)
    return team


def _check(team, query=""):
    return f"/en/coach/real-person-checks/{team.check.pk}/{query}"


def _text(screen):
    return " ".join(_words(screen["blocks"]))


def _saved(team):
    team.check.refresh_from_db()
    return team.check


# --------------------------------------------------------------------------
# The same words as the pages
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_requests(team, language):
    request_verification(team.member())
    new = team.member("ina", "352621123457")
    CrushProfile.objects.filter(user=new).update(
        verification_status="pending", event_languages=["en"], bio="Hello"
    )
    old = timezone.now() - timedelta(hours=60)
    waiting = ProfileSubmission.objects.create(
        profile=profile_of(new), coach=None, status="pending"
    )
    ProfileSubmission.objects.filter(pk=waiting.pk).update(submitted_at=old)
    screen = coach_page(team, CHANNEL, language)
    assert len([p for p in _kind(screen, "panel") if p["path"]]) == 2
    coach_page(team, CHANNEL + "?sort=match&lang=en&age_min=20", language)


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("path", [CHANNEL + "?region=Paris", BADGES])
def test_the_other_lists(badge, path, language):
    badge.member("mia", "352621123458")
    coach_page(badge, path, language)


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("query", ["", "?medium=video", "?medium=voice"])
def test_a_check_for_a_badge(badge, query, language):
    CallAttempt.objects.create(
        profile=profile_of(badge.lea),
        real_person_check=badge.check,
        coach=badge.coach,
        result="failed",
        failure_reason="no_answer",
        notes="Later",
    )
    coach_page(badge, _check(badge, query), language, but=TICKS)


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("minutes", [None, 5, 2000])
def test_a_check_for_connect_week(video, minutes, language):
    if minutes:
        start = timezone.now() + timedelta(minutes=minutes)
        arrange_appointment(video.coach, video.check.pk, start)
    coach_page(video, _check(video), language, but=TICKS)


@pytest.mark.parametrize("status", ["open", "passed"])
def test_a_check_that_is_over(badge, status):
    ConnectRealPersonCheck.objects.filter(pk=badge.check.pk).update(
        status=status,
        medium="voice",
        decided_at=timezone.now(),
        notes="Friendly",
        lease_expires_at=timezone.now() - timedelta(minutes=1),
    )
    screen = coach_page(badge, _check(badge), but=TICKS)
    assert "Release this member" not in _buttons(screen)
    assert "Friendly" in _text(screen)


# --------------------------------------------------------------------------
# What a coach can do there
# --------------------------------------------------------------------------


def test_claim_from_the_lists(team):
    check = request_verification(team.member())
    app = _app(team.coach_user)
    answer = _tap(app, _get(app, CHANNEL), "Claim video request")
    assert answer["path"] == f"/en/coach/real-person-checks/{check.pk}/"
    check.refresh_from_db()
    assert check.coach == team.coach

    team.member("mia", "352621123458")
    answer = _tap(app, _get(app, BADGES), "Claim")
    assert answer["path"].startswith("/en/coach/real-person-checks/")
    assert _get(app, "/en/coach/real-person-checks/")["path"] == BADGES


def test_find_a_request(team):
    app = _app(team.coach_user)
    asked = {"filter": True, "lang": "", "region": "Esch", "age_min": "25"}
    path = _post(app, CHANNEL, asked).json()["path"]
    assert path == CHANNEL + "?region=Esch&age_min=25"
    assert _fields(_get(app, path))["region"]["value"] == "Esch"


def test_log_a_contact(badge):
    app = _app(badge.coach_user)
    screen = _get(app, _check(badge))
    answer = _tap(app, screen, "I sent an SMS")
    assert answer["message"].startswith("Contact attempt logged.")
    action = _buttons(screen)["Log failed attempt"]
    sent = {**action["data"], "failure_reason": "no_answer", "notes": "Voicemail"}
    _post(app, action["send"], sent)
    results = badge.check.call_attempts.order_by("pk").values_list("result", "notes")
    assert list(results) == [("sms_sent", ""), ("failed", "Voicemail")]


def test_grant_a_badge(badge):
    app = _app(badge.coach_user)
    screen = _get(app, _check(badge, "?medium=voice"))
    names = [name for name in _fields(screen) if name.startswith("tick_")]
    assert "tick_live_camera" not in names
    action = _buttons(screen)["Grant the voice badge"]
    assert "Other members will see the badge." in action["question"]["text"]

    ticks = dict.fromkeys(names, True)
    missing = {**action["data"], **ticks, names[0]: False}
    refused = _post(app, action["send"], missing)
    assert refused.status_code == 409
    assert refused.json()["message"].startswith("Tick every item on the checklist")
    assert _saved(badge).status == "open"

    answer = _post(app, action["send"], {**action["data"], **ticks}).json()
    assert answer["message"].startswith("Voice check passed for")
    assert _saved(badge).medium == "voice"


def test_video_needs_the_camera_too(badge):
    screen = _get(_app(badge.coach_user), _check(badge, "?medium=video"))
    names = _fields(screen)
    assert {"tick_live_camera", "tick_face_matches_photo"} <= set(names)
    assert _buttons(screen)["Grant the video badge"]["data"]["photo_key"]


@pytest.mark.parametrize(
    "button, status",
    [
        ("Could not reach them", "unreachable"),
        ("They declined", "declined"),
        ("Looks fake", "suspected_fake"),
    ],
)
def test_not_a_pass(badge, button, status):
    app = _app(badge.coach_user)
    action = _buttons(_get(app, _check(badge)))[button]
    assert bool(action["question"]) == (button == "Looks fake")
    sent = {**action["data"], "failure_reason": "no_answer", "notes": "Hm"}
    answer = _post(app, action["send"], sent).json()
    assert answer["path"] == "/en/coach/real-person-checks/"
    assert _saved(badge).status == status


def test_give_a_member_back(badge):
    app = _app(badge.coach_user)
    answer = _tap(app, _get(app, _check(badge)), "Release this member")
    assert answer["message"].startswith("You released")
    assert _saved(badge).status != "open"


def test_agree_a_time_and_cancel_it(video):
    app = _app(video.coach_user)
    action = _buttons(_get(app, _check(video)))["Save agreed appointment"]
    start = timezone.localtime() + timedelta(days=2)
    when = {"start_at": start.strftime("%Y-%m-%dT%H:%M"), "minutes": "20"}
    refused = _post(app, action["send"], {**when, "start_at": ""})
    assert refused.status_code == 409
    assert refused.json()["message"]
    assert _post(app, action["send"], when).json()["path"] == _check(video)
    slot = ScreeningSlot.objects.get()
    assert slot.end_at - slot.start_at == timedelta(minutes=20)

    _tap(app, _get(app, _check(video)), "Cancel appointment")
    slot.refresh_from_db()
    assert slot.status != "booked"


def test_the_call_itself_is_in_the_browser(video, settings):
    settings.VIDEO_CALL_ENABLED = True
    start = timezone.now() + timedelta(minutes=5)
    arrange_appointment(video.coach, video.check.pk, start)
    screen = _get(_app(video.coach_user), _check(video))
    if "Video call in Crush.lu" in json.dumps(screen):
        assert _buttons(screen)["Video call"]["browser"]


# --------------------------------------------------------------------------
# The app's own tests
# --------------------------------------------------------------------------


def test_the_screens_the_app_is_tested_with_look_like_real_ones(badge):
    badge.member("mia", "352621123458")
    request_verification(badge.member("ina", "352621123459"))
    app = _app(badge.coach_user)
    screens = {
        name: {"path": path, "screen": _get(app, path), "answers": []}
        for name, path in {
            "requests": CHANNEL,
            "badges": BADGES,
            "check": _check(badge, "?medium=video"),
        }.items()
    }
    file = APP_FIXTURES / "coach_checks.json"
    if os.getenv("WRITE_APP_FIXTURES"):
        file.write_text(json.dumps(screens, indent=1, ensure_ascii=False) + "\n")
    assert _shape(json.loads(file.read_text())) == _shape(screens)
