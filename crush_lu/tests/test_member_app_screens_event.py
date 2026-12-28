"""The screen "More about this event" in the member app
(``crush_lu/api_member_app_screens_event.py``)."""

import re
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone

from crush_lu.models import CrushCoach, CrushProfile, EventMenuOption
from crush_lu.tests import test_curated_group_surfaces as curated
from crush_lu.tests.test_crush_connect import _make_user
from crush_lu.tests.test_member_app_api import _book, _event
from crush_lu.tests.test_member_app_booking import LANGUAGES
from crush_lu.tests.test_member_app_screens import (
    _address,
    _app,
    _assert_page_says,
    _buttons,
    _get,
    _kind,
    _tap,
    _words,
)

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

VIEWS = "crush_lu.views_events"


@pytest.fixture(autouse=True)
def app_on(settings):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True


@pytest.fixture
def lea():
    return _make_user(username="lea", gender="F", preferred_genders=["M"])


def _path(event):
    return f"/en/events/{event.pk}/"


def _assert_says(user, event, language, but=()):
    screen = _get(_app(user), _path(event), language)
    _assert_page_says(user, _path(event), screen, language, but=but)
    return screen


def _text(screen):
    return " ".join(_words(screen["blocks"]))


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize(
    "more",
    [
        {},
        {"event_type": "single_parents"},
        {"event_type": "speed_dating", "min_age": 25, "max_age": 40},
        {"event_type": "mixer", "enable_activity_voting": True},
        {"event_type": "crush_cache", "max_participants": 8},
        {"date_time": timezone.now() - timedelta(minutes=10)},
        {"date_time": timezone.now() - timedelta(days=9)},
    ],
)
def test_an_event_says_what_the_page_says(lea, more, language):
    _assert_says(lea, _event(**more), language)


@pytest.mark.parametrize("language", LANGUAGES)
def test_a_member_with_a_place(lea, language):
    event = _event()
    _book(lea, event)
    screen = _assert_says(lea, event, language)
    titles = [item["title"] for item in _kind(screen, "links")[0]["items"]]
    assert len(titles) == 4


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_lobby_of_an_event(lea, language):
    event = _event()
    assert "Lobby" not in _text(_get(_app(lea), _path(event), language))
    with patch(
        "crush_lu.services.event_lobby.lobby_feature_enabled", return_value=True
    ):
        screen = _assert_says(lea, event, language)
    assert "Lobby" in _text(screen)


def test_the_event_in_a_calendar(lea):
    start = timezone.now().replace(microsecond=0) + timedelta(days=7)
    event = _event(date_time=start, duration_minutes=90, title="Wine & cheese")
    _book(lea, event)
    google, _outlook, _yahoo, apple = _kind(_get(_app(lea), _path(event)), "links")[0][
        "items"
    ]
    asked = parse_qs(urlsplit(google["path"]).query)
    assert asked["text"] == ["Wine & cheese"]
    ends = start + timedelta(minutes=90)
    assert asked["dates"] == [f"{start:%Y%m%dT%H%M%SZ}/{ends:%Y%m%dT%H%M%SZ}"]
    assert asked["details"][0].endswith(_path(event))
    assert "Café Saga" in asked["location"][0]
    assert apple["path"] == f"{_path(event)}calendar/"


def test_sending_the_confirmation_again(lea):
    event = _event()
    registration = _book(lea, event)
    app = _app(lea)
    answer = _tap(app, _get(app, _path(event)), "Email not there? Send it again")
    assert "Confirmation sent" in answer["message"]
    assert (answer["path"], len(mail.outbox)) == (None, 1)
    registration.status = "waitlist"
    registration.save()
    assert "Email not there? Send it again" not in _buttons(_get(app, _path(event)))


def test_an_event_that_is_not_for_everybody(lea):
    event = _event(is_private_invitation=True)
    assert _app(lea).get(_address(_path(event))).status_code == 404


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_coaches_of_an_event(lea, language):
    event = _event()
    for name in ("Tina", "Ravi"):
        user = get_user_model().objects.create_user(name, first_name=name)
        event.coaches.add(
            CrushCoach.objects.create(
                user=user, specializations="Shy people", is_active=name == "Tina"
            )
        )
    screen = _assert_says(lea, event, language)
    assert [block["coach"]["name"] for block in _kind(screen, "coach")] == ["Tina"]


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("has_minimum", [True, False])
def test_the_formulas_of_a_tasting(lea, has_minimum, language):
    event = _event(event_type="wine_tasting")
    _small, big, _dry = (
        EventMenuOption.objects.create(
            event=event,
            name=name,
            description=f"{name} glasses",
            price=Decimal(price),
            sort_order=order,
            is_minimum=has_minimum and name == "Big",
            exempt_from_minimum=name == "Dry",
        )
        for order, (name, price) in enumerate(
            [("Small", "12"), ("Big", "16.50"), ("Dry", "6")]
        )
    )
    _book(lea, event, menu_option=big)
    screen = _assert_says(lea, event, language)
    names = [row["title"] for row in _kind(screen, "rows")[0]["items"]]
    assert names == (["Big", "Dry"] if has_minimum else ["Big", "Small", "Dry"])


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("taken", [1, 2])
def test_places_for_women_and_men(lea, taken, language):
    event = _event(
        event_type="speed_dating",
        max_participants_m=2,
        max_participants_f=2,
        max_participants_nb=0,
    )
    for number in range(taken):
        _book(_make_user(username=f"f{number}", gender="F"), event)
    with override_settings(CRUSH_EVENT_SEATS_PUBLIC_FROM_PERCENT=0):
        screen = _assert_says(lea, event, language)
    if language == "en":
        assert ("waitlist" in _text(screen)) == (taken == 2)


# --------------------------------------------------------------------------
# An evening with groups
# --------------------------------------------------------------------------


@pytest.fixture
def evening():
    helper = curated.CuratedMemberInsightTests()
    helper.setUp()
    return helper


OUTLOOK = {
    "interest_state": "collecting",
    "application_open": True,
    "already_applied": False,
    "selection_closed": False,
    "group_size": 6,
    "planned_groups": 1,
    "max_groups": 2,
    "parallel_groups_possible": True,
    "viewer_match": None,
    "several_first_timers": False,
    "mostly_verified": False,
    "group": None,
}


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize(
    "more",
    [
        {},
        {"interest_state": "exploring", "planned_groups": 2},
        {"planned_groups": None, "already_applied": True},
        {"planned_groups": None, "parallel_groups_possible": False},
        {"group_size": None, "application_open": False},
        {"application_open": False, "selection_closed": True},
        {"viewer_match": "profile_incomplete", "several_first_timers": True},
        {"viewer_match": "few", "mostly_verified": True},
        {"viewer_match": "half"},
        {"viewer_match": "evening"},
        {"viewer_match": "multiple"},
    ],
)
@pytest.mark.parametrize("fee", ["0", "15"])
def test_how_groups_are_made(evening, more, fee, language):
    evening.event.registration_fee = Decimal(fee)
    evening.event.save()
    with patch(f"{VIEWS}._curated_member_outlook", return_value={**OUTLOOK, **more}):
        _assert_says(evening.viewer, evening.event, language)


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("own", [(30, 40), (60, 70), None])
@pytest.mark.parametrize("has_applied", [True, False])
def test_the_ages_a_member_meets(evening, has_applied, own, language):
    event, viewer = evening.event, evening.viewer
    event.min_age, event.max_age = 25, 50
    event.save()
    if own:
        CrushProfile.objects.filter(user=viewer).update(
            preferred_age_min=own[0], preferred_age_max=own[1]
        )
    if has_applied:
        preference = evening._apply(viewer).preference
        preference.preferred_age_min, preference.preferred_age_max = own or (18, 99)
        preference.save()
    screen = _assert_says(viewer, event, language)
    own_ages = re.search("30(-| und | à )40", _text(screen))
    assert bool(own_ages) == (own == (30, 40))


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("is_locked", [True, False])
def test_the_group_of_a_member(evening, is_locked, language):
    event, _mine, others, _group = evening._select_viewer()
    if is_locked:
        evening._lock(event)
    screen = _assert_says(evening.viewer, event, language)
    said = _text(screen)
    assert not any(other.user.first_name in said for other in others)
    if language == "en":
        assert ("Round 1: table" in said) == is_locked


def test_what_the_event_screen_shares(lea):
    event = _event()
    detail = _app(lea).get(f"/api/app/v1/events/{event.pk}/").json()
    assert f"/events/{event.pk}/" in detail["shareUrl"]
