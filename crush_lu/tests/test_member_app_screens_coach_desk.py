"""The coaches' settings, profile, past reviews and team in the member app
(``crush_lu/api_member_app_screens_coach_desk.py``)."""

import io
import json
import os
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.utils import timezone
from PIL import Image

from crush_lu.models import CoachingOffer, CoachSession, ProfileSubmission
from crush_lu.tests.test_member_app_api import APP_FIXTURES, _shape
from crush_lu.tests.test_member_app_booking import LANGUAGES
from crush_lu.tests.test_member_app_screens import (
    _address,
    _app,
    _buttons,
    _get,
    _kind,
    _post,
    _tap,
    _words,
)
from crush_lu.tests.test_member_app_screens_coach import coach_page, make_team
from crush_lu.tests.test_member_app_screens_extras import _fields

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

SETTINGS = "/en/coach/settings/"
PROFILE = "/en/coach/profile/edit/"
HISTORY = "/en/coach/verifications/"
SESSIONS = "/en/coach/sessions/"
TEAM = "/en/coach/team-stats/"

DAY = {"mon": "monday", "tue": "tuesday"}


@pytest.fixture(autouse=True)
def app_on(settings, tmp_path):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True
    settings.MEDIA_ROOT = tmp_path


@pytest.fixture
def team():
    team = make_team()
    coach = team.coach
    coach.availability_windows = [
        {"day": "monday", "start": "18:00", "end": "20:00", "label": "Evenings"},
        {"day": "friday", "start": "12:00", "end": "12:30", "label": ""},
    ]
    coach.save()
    return team


def _saved(coach):
    coach.refresh_from_db()
    return coach


def _text(screen):
    return " ".join(_words(screen["blocks"]))


# --------------------------------------------------------------------------
# The same words as the pages
# --------------------------------------------------------------------------


@pytest.fixture
def offer(team):
    offer = CoachingOffer.objects.create(
        title="First date coaching", duration_minutes=45, is_active=True
    )
    offer.coaches.add(team.coach)
    return offer


@pytest.fixture
def past(team):
    """Reviews of every kind, and a session."""
    now = timezone.now()
    for number, status in enumerate(
        ("approved", "rejected", "revision", "recontact_coach")
    ):
        ProfileSubmission.objects.create(
            profile=team._member(f"Member{number}"),
            coach=team.coach,
            status=status,
            reviewed_at=now - timedelta(days=number),
        )
    CoachSession.objects.create(
        coach=team.coach,
        user=team._member("Hana").user,
        session_type="onboarding",
        scheduled_at=now,
        completed_at=now,
        notes="Went well.",
    )
    ProfileSubmission.objects.create(
        profile=team._member("Ina"), coach=None, status="pending"
    )
    return team


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("path", [SETTINGS, PROFILE, HISTORY, SESSIONS, TEAM])
def test_the_words_of_the_page(past, offer, path, language):
    # The page has the browser's own button for that.
    photo = ["Upload Photo", "Foto hochladen", "Téléverser une photo"]
    coach_page(past, path, language, but=photo if path == PROFILE else ())


@pytest.mark.parametrize("path", [HISTORY + "?status=rejected&gender=M", SESSIONS])
def test_nothing_there_yet(team, path):
    coach_page(team, path)


def test_settings_of_a_coach_without_hours(team, offer):
    team.coach.availability_windows = []
    team.coach.save()
    screen = coach_page(team, SETTINGS)
    assert "No weekly hours yet." in _text(screen)


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------


def _settings_answers(**answers):
    return {
        "working_mode": "hybrid",
        "coaching_offers": [],
        "is_away": False,
        "away_until": "",
        "max_active_reviews": "12",
        "coaching_offers_shown": "1",
        **answers,
    }


def test_save_the_settings(team, offer):
    app = _app(team.coach_user)
    screen = _get(app, SETTINGS)
    assert _fields(screen)["coaching_offers"]["value"] == [str(offer.pk)]
    sent = _settings_answers(is_away=True, away_until="2027-02-01T09:00")
    action = _buttons(screen)["Save settings"]
    assert action["data"] == {"coaching_offers_shown": "1"}
    answer = _post(app, action["send"], sent).json()
    assert answer["message"] == "Settings updated."
    coach = _saved(team.coach)
    assert (coach.working_mode, coach.max_active_reviews) == ("hybrid", 12)
    assert coach.is_away
    assert timezone.localtime(coach.away_until).hour == 9
    assert not offer.coaches.exists()
    assert _fields(_get(app, SETTINGS))["away_until"]["value"] == "2027-02-01T09:00"


def test_settings_that_do_not_fit_together(team):
    team.coach.availability_windows = []
    team.coach.save()
    app = _app(team.coach_user)
    answer = _post(app, SETTINGS, _settings_answers(working_mode="booking")).json()
    shown = _kind(answer["screen"], "form")[-1]
    assert "requires at least one availability window" in shown["error"]
    assert _saved(team.coach).working_mode != "booking"


def test_weekly_hours(team):
    app = _app(team.coach_user)
    add = "/en/coach/settings/availability/add/"
    hours = {"days": ["monday", "tuesday"], "start": "10:00", "end": "11:00"}
    answer = _post(app, add, hours).json()
    assert answer["message"].startswith("Saved. Your hours save on their own")
    assert len(_saved(team.coach).availability_windows) == 4

    refused = _post(app, add, hours)
    assert refused.status_code == 409
    words = "Monday: these hours overlap ones you already have."
    assert refused.json()["message"] == words

    change = "/en/coach/settings/availability/0/update/"
    _post(app, change, {"start": "08:00", "end": "09:00", "label": "Early"})
    first = _saved(team.coach).availability_windows[0]
    assert (first["start"], first["label"]) == ("08:00", "Early")


def test_hours_that_were_removed_can_come_back(team):
    app = _app(team.coach_user)
    answer = _post(app, "/en/coach/settings/availability/0/remove/", {}).json()
    assert len(_saved(team.coach).availability_windows) == 1
    shown = answer["screen"]
    assert "Removed Monday 18:00–20:00." in _text(shown)
    # Not to the address of the button that removed them.
    assert _buttons(shown)["Save settings"]["send"] == _address(SETTINGS)
    _tap(app, shown, "Undo")
    windows = _saved(team.coach).availability_windows
    assert [window["label"] for window in windows] == ["Evenings", ""]


# --------------------------------------------------------------------------
# The coach's profile
# --------------------------------------------------------------------------


def _picture(kind="PNG"):
    file = io.BytesIO()
    Image.new("RGB", (300, 300), "purple").save(file, kind)
    file.seek(0)
    file.name = f"me.{kind.lower()}"
    return file


def _profile_answers(**answers):
    names = [
        f"{part}_{code}" for part in ("bio", "specializations") for code in LANGUAGES
    ]
    return {
        "phone_number": "+352 621 000 111",
        "spoken_languages": ["en", "fr"],
        **dict.fromkeys(names, ""),
        **answers,
    }


def test_edit_the_coach_profile(team):
    app = _app(team.coach_user)
    answer = _post(app, PROFILE, _profile_answers(bio_en="I listen.")).json()
    assert answer["message"] == "Coach profile updated successfully!"
    assert answer["path"] == "/en/coach/dashboard/"
    coach = _saved(team.coach)
    assert (coach.bio_en, coach.spoken_languages) == ("I listen.", ["en", "fr"])

    long = _post(app, PROFILE, _profile_answers(bio_en="x" * 501)).json()
    assert "500" in _fields(long["screen"])["bio_en"]["error"]
    assert _saved(team.coach).bio_en == "I listen."


def test_a_new_photo_leaves_the_rest_as_it_is(team):
    app = _app(team.coach_user)
    _post(app, PROFILE, _profile_answers(bio_en="I listen."))
    photo = _kind(_get(app, PROFILE), "photoChoice")[0]
    assert (photo["url"], photo["action"]["button"]) == (None, "Upload Photo")

    answer = app.post(photo["action"]["send"], {"photo": _picture()}).json()
    assert answer == {
        "message": "Coach profile updated successfully!",
        "path": None,
        "back": False,
        "screen": None,
    }
    coach = _saved(team.coach)
    assert coach.photo
    assert (coach.bio_en, coach.spoken_languages) == ("I listen.", ["en", "fr"])
    photo = _kind(_get(app, PROFILE), "photoChoice")[0]
    assert photo["url"].startswith("http")

    text = io.BytesIO(b"not a picture")
    text.name = "me.png"
    refused = app.post(photo["action"]["send"], {"photo": text})
    assert refused.status_code == 409
    assert "image" in refused.json()["message"]


# --------------------------------------------------------------------------
# Reviews and the team
# --------------------------------------------------------------------------


def test_look_for_a_past_review(past):
    app = _app(past.coach_user)
    asked = {"filter": True, "status": "rejected", "gender": "all", "date_from": ""}
    path = _post(app, HISTORY, asked).json()["path"]
    assert path == HISTORY + "?status=rejected&gender=all"
    panels = _kind(_get(app, path), "panel")
    assert [panel["title"] for panel in panels] == ["Member1"]
    assert panels[0]["path"].startswith("/en/coach/member/")


def test_take_a_waiting_review(team):
    waiting = ProfileSubmission.objects.create(
        profile=team._member("Ina"), coach=None, status="pending"
    )
    app = _app(team.coach_user)
    answer = _tap(app, _get(app, TEAM), "Claim")
    assert answer["message"] == "Profile claimed successfully"
    assert answer["path"] == f"/en/coach/verify/{waiting.profile_id}/"
    waiting.refresh_from_db()
    assert waiting.coach == team.coach

    again = _post(app, "/api/coach/team/claim/", {"submission_id": 999999})
    assert again.status_code in (404, 409)


def test_the_older_pages_have_a_newer_place(team):
    profile = team._profile("ana@example.com", name="Ana")
    review = ProfileSubmission.objects.create(
        profile=profile, coach=team.coach, status="pending"
    )
    app = _app(team.coach_user)
    old = _get(app, f"/en/coach/review/{review.pk}/")
    assert old["path"] == f"/en/coach/verify/{profile.pk}/"
    assert _get(app, "/en/coach/profiles/")["path"] == "/en/coach/unverified/"
    review.status, review.reviewed_at = "approved", timezone.now()
    review.save()
    closed = _get(app, f"/en/coach/review/{review.pk}/")
    assert closed["path"] == "/en/coach/channel/"
    assert "already been reviewed" in closed["message"]


# --------------------------------------------------------------------------
# The app's own tests
# --------------------------------------------------------------------------


def test_the_screens_the_app_is_tested_with_look_like_real_ones(past, offer):
    app = _app(past.coach_user)
    screens = {
        name: {"path": path, "screen": _get(app, path), "answers": []}
        for name, path in {
            "coachSettings": SETTINGS,
            "coachProfile": PROFILE,
            "history": HISTORY,
            "sessions": SESSIONS,
            "team": TEAM,
        }.items()
    }
    file = APP_FIXTURES / "coach_desk.json"
    if os.getenv("WRITE_APP_FIXTURES"):
        file.write_text(json.dumps(screens, indent=1, ensure_ascii=False) + "\n")
    assert _shape(json.loads(file.read_text())) == _shape(screens)
