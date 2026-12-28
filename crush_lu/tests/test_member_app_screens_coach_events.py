"""The coaches' events in the member app
(``crush_lu/api_member_app_screens_coach_events.py``)."""

import json
import os
from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.cache import cache
from django.utils import timezone

from crush_lu.models import (
    CrushSpark,
    EventConnection,
    EventFeedback,
    EventRegistration,
    MeetupEvent,
    ProfileSubmission,
    QuizEvent,
)
from crush_lu.services.curated_group_workflow import generate_group_projection
from crush_lu.tests.test_coach_curated_groups import CoachCuratedGroupsPanelTests
from crush_lu.tests.test_member_app_api import APP_FIXTURES, _shape
from crush_lu.tests.test_member_app_booking import LANGUAGES
from crush_lu.tests.test_member_app_screens import _app, _get, _kind, _tap, _words
from crush_lu.tests.test_member_app_screens_coach import coach_page, make_team

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

EVENTS = "/en/coach/events/"


@pytest.fixture(autouse=True)
def app_on(settings):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True


@pytest.fixture
def team():
    return make_team()


def _text(screen):
    return " ".join(_words(screen["blocks"]))


def make_event(team, title="Quiz Night", **fields):
    now = timezone.now()
    fields = {
        "event_type": "quiz_night",
        "date_time": now + timedelta(hours=3),
        "registration_deadline": now + timedelta(hours=1),
        "max_participants": 30,
        "registration_fee": Decimal("12.00"),
        **fields,
    }
    return MeetupEvent.objects.create(
        title=title,
        description="x",
        location="Atmos",
        address="1 Rue de la Poste",
        canton="Luxembourg",
        is_published=True,
        **fields,
    )


def book(team, event, name, status="confirmed", **fields):
    member = team._member(name)
    return EventRegistration.objects.create(
        event=event, user=member.user, status=status, **fields
    )


@pytest.fixture
def evening(team):
    """An event ahead with guests of every kind."""
    now = timezone.now()
    event = make_event(
        team,
        is_private_invitation=True,
        enable_activity_voting=True,
        max_participants_m=1,
        max_participants_f=15,
        has_food_component=True,
        allow_plus_ones=True,
    )
    QuizEvent.objects.create(event=event, created_by=team.coach_user)
    book(team, event, "Ana", payment_confirmed=True, dietary_restrictions="No nuts")
    book(team, event, "Ben", status="pending", attendance_check_sent_at=now)
    book(team, event, "Cleo", status="attended", checked_in_at=now)
    book(team, event, "Dan", status="waitlist")
    book(team, event, "Eve", status="cancelled", cancelled_at=now)
    book(
        team,
        event,
        "Fay",
        bringing_guest=True,
        guest_name="Gus",
        menu_option_name="White wines",
        menu_option_price=Decimal("25.00"),
        waitlist_promoted_at=now,
        promotion_notice="failed",
    )
    team.evening = event
    return team


@pytest.fixture
def over(team):
    """An event that is over, with everything that follows."""
    now = timezone.now()
    event = make_event(
        team, "Mixer", event_type="mixer", date_time=now - timedelta(days=2)
    )
    hana = book(team, event, "Hana", status="attended", checked_in_at=event.date_time)
    ivo = book(team, event, "Ivo", status="attended", checked_in_at=event.date_time)
    book(team, event, "Jan")
    ProfileSubmission.objects.create(
        profile=hana.user.crushprofile, coach=team.coach, status="approved"
    )
    EventConnection.objects.create(
        event=event, requester=hana.user, recipient=ivo.user, status="accepted"
    )
    CrushSpark.objects.create(
        event=event, sender=ivo.user, recipient=hana.user, status="pending_review"
    )
    for guest, score in ((hana, 10), (ivo, 5)):
        EventFeedback.objects.create(
            event=event,
            user=guest.user,
            nps_score=score,
            would_recommend=score > 5,
            what_worked="The quiz",
            what_to_improve="More time",
        )
    team.over = event
    return team


@pytest.fixture
def curated(team):
    """A curated evening with a pool of applicants."""
    builder = CoachCuratedGroupsPanelTests()
    team.curated = builder.make_event()
    builder.make_applicants(team.curated)
    builder.make_applicant(team.curated, 50, with_preference=False)
    return team


# --------------------------------------------------------------------------
# The same words as the pages
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
def test_all_events(evening, over, curated, language):
    coach_page(evening, EVENTS, language)


def test_no_events(team):
    MeetupEvent.objects.all().delete()
    screen = coach_page(team, EVENTS)
    assert "No upcoming events. Past Events No past events yet." in _text(screen)


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("query", ["", "?status=waitlist", "?status=cancelled"])
def test_an_event_ahead(evening, query, language):
    coach_page(evening, f"{EVENTS}{evening.evening.pk}/{query}", language)


@pytest.mark.parametrize("language", LANGUAGES)
def test_an_event_that_is_over(over, language):
    # Two elements on the page.
    score = ["7.5/10", "7,5/10"]
    coach_page(over, f"{EVENTS}{over.over.pk}/", language, but=score)


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("is_generated", [False, True])
def test_the_groups_of_a_curated_evening(curated, is_generated, language):
    if is_generated:
        generate_group_projection(curated.curated)
    # The number has a column of its own on the page.
    rounds = [
        f"{word} {number}"
        for word in ("Round", "Runde", "Ronde")
        for number in range(1, 6)
    ]
    path = f"{EVENTS}{curated.curated.pk}/?status=groups"
    coach_page(curated, path, language, but=rounds)


# --------------------------------------------------------------------------
# What the coach does there
# --------------------------------------------------------------------------


def test_who_never_came(over):
    app = _app(over.coach_user)
    path = f"{EVENTS}{over.over.pk}/"
    screen = _get(app, path)
    answer = _tap(app, screen, "Mark as no-show")
    assert answer["message"] == "Marked 1 registration as no-show."
    states = over.over.eventregistration_set.values_list("status", flat=True)
    assert sorted(states) == ["attended", "attended", "no_show"]
    assert "Mark as no-show" not in json.dumps(_get(app, path))


def test_choose_whom_to_see(evening):
    app = _app(evening.coach_user)
    [tabs] = _kind(_get(app, f"{EVENTS}{evening.evening.pk}/"), "tabs")
    titles = [item["title"] for item in tabs["items"]]
    assert titles == [
        "All 5",
        "Confirmed 2",
        "Checked in 1",
        "Pending payment 1",
        "Waitlist 1",
        "Cancelled 1",
    ]
    cancelled = _get(app, tabs["items"][-1]["path"])
    assert "Eve" in _text(cancelled)
    assert "Ana" not in _text(cancelled)


# --------------------------------------------------------------------------
# The app's own tests
# --------------------------------------------------------------------------


def test_the_screens_the_app_is_tested_with_look_like_real_ones(evening, over, curated):
    """``WRITE_APP_FIXTURES=1`` writes them again."""
    paths = {
        "coachEvents": EVENTS,
        "coachEvent": f"{EVENTS}{evening.evening.pk}/",
        "coachEventOver": f"{EVENTS}{over.over.pk}/",
        "coachGroups": f"{EVENTS}{curated.curated.pk}/?status=groups",
    }
    app = _app(evening.coach_user)
    current = {
        name: {"path": path, "screen": _get(app, path), "answers": []}
        for name, path in paths.items()
    }
    fixture = APP_FIXTURES / "coach_events.json"
    if os.environ.get("WRITE_APP_FIXTURES"):
        fixture.write_text(
            json.dumps(current, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    stored = json.loads(fixture.read_text(encoding="utf-8"))
    assert _shape(stored) == _shape(current)
