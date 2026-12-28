"""What a coach sees of the Wonderland journeys, in the member app
(``crush_lu/api_member_app_screens_coach_journeys.py``)."""

import json
import os
from datetime import date, timedelta

import pytest
from django.core.cache import cache
from django.utils import timezone

from crush_lu.models import (
    ChallengeAttempt,
    ChapterProgress,
    JourneyChallenge,
    JourneyConfiguration,
    JourneyGift,
    JourneyProgress,
)
from crush_lu.tests.test_crush_connect import _make_user
from crush_lu.tests.test_member_app_api import APP_FIXTURES, _shape
from crush_lu.tests.test_member_app_booking import LANGUAGES
from crush_lu.tests.test_member_app_screens import (
    _app,
    _buttons,
    _get,
    _kind,
    _send,
)
from crush_lu.tests.test_member_app_screens_coach import coach_page, make_team

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

JOURNEYS = "/en/coach/journeys/"


@pytest.fixture(autouse=True)
def app_on(settings):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True


@pytest.fixture
def team():
    """Lea is in the second chapter of the journey that Ben gave to her."""
    team = make_team()
    ben = _make_user(username="ben", gender="M", preferred_genders=["F"])
    lea = _make_user(username="lea", gender="F", preferred_genders=["M"])
    JourneyGift.objects.create(
        sender=ben,
        recipient_name="Lea",
        date_first_met=date(2024, 2, 14),
        location_first_met="Luxembourg City",
        sender_message="For you.",
    ).claim(lea)
    team.journey = JourneyConfiguration.objects.get(journey_type="wonderland")
    team.progress = JourneyProgress.objects.get_or_create(
        journey=team.journey, user=lea
    )[0]
    team.done = {
        number: ChapterProgress.objects.update_or_create(
            journey_progress=team.progress,
            chapter=team.journey.chapters.get(chapter_number=number),
            defaults={"is_completed": number < 6, "points_earned": 100},
        )[0]
        for number in range(1, 7)
    }
    return team


def _challenge(team, **which):
    return JourneyChallenge.objects.filter(
        chapter__journey=team.journey, **which
    ).first()


def _try(team, challenge, answer, is_correct=False, **more):
    return ChallengeAttempt.objects.create(
        chapter_progress=team.done[challenge.chapter.chapter_number],
        challenge=challenge,
        user_answer=answer,
        is_correct=is_correct,
        **more,
    )


@pytest.fixture
def answered(team):
    """An answer of every kind."""
    team.riddle = _challenge(team, challenge_type="riddle")
    for _time in range(6):
        _try(team, team.riddle, "A cat", hints_used=[1])
    team.choice = _challenge(team, challenge_type="multiple_choice")
    _try(team, team.choice, "A", is_correct=True, points_earned=1)
    team.sorting = _challenge(team, challenge_type="timeline_sort")
    _try(team, team.sorting, "1,0", is_correct=True, points_earned=90)
    team.open = _challenge(team, challenge_type="open_text")
    _try(team, team.open, "The evening by the river.", True, points_earned=100)
    JourneyProgress.objects.filter(pk=team.progress.pk).update(
        started_at=timezone.now() - timedelta(days=3),
        final_response="yes",
        final_response_at=timezone.now(),
        is_completed=True,
    )
    return team


def _journey(team):
    return f"{JOURNEYS}{team.journey.pk}/edit/"


def _edit(challenge):
    return f"{JOURNEYS}challenge/{challenge.pk}/edit/"


def _report(team):
    return f"{JOURNEYS}progress/{team.progress.pk}/"


# --------------------------------------------------------------------------
# The same words as the pages
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_journeys(team, language):
    screen = coach_page(team, JOURNEYS, language)
    numbers = [tile["title"] for tile in _kind(screen, "tiles")[0]["items"]]
    challenges = JourneyChallenge.objects.filter(chapter__journey=team.journey)
    assert numbers == ["1", "0", "6", str(challenges.count())]


def test_no_journeys_yet(team):
    JourneyConfiguration.objects.update(is_active=False)
    screen = coach_page(team, JOURNEYS)
    assert not _kind(screen, "panel")


def test_nobody_has_started(team):
    team.progress.delete()
    coach_page(team, JOURNEYS)


@pytest.mark.parametrize("language", LANGUAGES)
def test_what_is_in_a_journey(team, language):
    screen = coach_page(team, _journey(team), language)
    assert len(_kind(screen, "panel")) == 6


def test_a_chapter_without_challenges(team):
    team.journey.chapters.get(chapter_number=1).challenges.all().delete()
    coach_page(team, _journey(team))


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("which", ["riddle", "choice", "open"])
def test_a_challenge(answered, which, language):
    coach_page(answered, _edit(getattr(answered, which)), language)


@pytest.mark.parametrize("language", LANGUAGES)
def test_how_far_a_member_is(answered, language):
    coach_page(answered, _report(answered), language)


def test_the_report_of_a_member_who_has_not_started(team):
    coach_page(team, _report(team))


# --------------------------------------------------------------------------
# What the buttons do
# --------------------------------------------------------------------------


def _save(team, challenge, **answers):
    app = _app(team.coach_user)
    screen = _get(app, _edit(challenge))
    asked = {
        field["name"]: field["value"]
        for form in _kind(screen, "form")
        for section in form["sections"]
        for field in section["fields"]
    }
    action = _buttons(screen)["Save Changes"]
    return _send(app, action["send"], {**action["data"], **asked, **answers})


def test_changing_a_challenge(answered):
    riddle = answered.riddle
    before = JourneyChallenge.objects.filter(pk=riddle.pk).values().get()
    answer = _save(answered, riddle)
    assert answer["path"] == _journey(answered)
    assert JourneyChallenge.objects.filter(pk=riddle.pk).values().get() == before

    _save(answered, riddle, question="Who am I?", hint_1_cost="5")
    riddle.refresh_from_db()
    assert (riddle.question, riddle.hint_1_cost) == ("Who am I?", 5)


def test_points_must_be_numbers(answered):
    answer = _save(answered, answered.riddle, points_awarded="many", question="New")
    assert answer["message"] == "Points must be valid numbers."
    answered.riddle.refresh_from_db()
    assert answered.riddle.question != "New"


def test_only_for_coaches(team):
    member = _app(team._member("Mia").user)
    challenge = _edit(_challenge(team, challenge_type="riddle"))
    for path in (JOURNEYS, _journey(team), challenge, _report(team)):
        assert _get(member, path)["path"] == "/en/dashboard/"


# --------------------------------------------------------------------------
# What the app is tested with
# --------------------------------------------------------------------------


def test_the_screens_the_app_is_tested_with_look_like_real_ones(answered):
    """``WRITE_APP_FIXTURES=1`` writes them again."""
    paths = {
        "coachJourneys": JOURNEYS,
        "coachJourney": _journey(answered),
        "coachChallenge": _edit(answered.choice),
        "coachJourneyReport": _report(answered),
    }
    app = _app(answered.coach_user)
    current = {
        name: {"path": path, "screen": _get(app, path)} for name, path in paths.items()
    }
    fixture = APP_FIXTURES / "coach_journeys.json"
    if os.environ.get("WRITE_APP_FIXTURES"):
        fixture.write_text(
            json.dumps(current, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    stored = json.loads(fixture.read_text(encoding="utf-8"))
    assert _shape(stored) == _shape(current)
