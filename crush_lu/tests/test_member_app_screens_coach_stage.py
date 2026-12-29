"""What a coach controls during an event in the member app
(``crush_lu/api_member_app_screens_coach_stage.py``)."""

import json
import os
import re
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.core.cache import cache
from django.utils import timezone

from crush_lu.models import (
    CacheTeamProgress,
    CrushCoach,
    EventVotingSession,
    GlobalActivityOption,
    PresentationQueue,
)
from crush_lu.tests.test_member_app_api import APP_FIXTURES, _shape
from crush_lu.tests.test_member_app_booking import LANGUAGES
from crush_lu.tests.test_member_app_cache import (  # noqa: F401
    _book,
    _member,
    _team,
    event,
    hunt,
    lea,
    paul,
    walk,
)
from crush_lu.tests.test_member_app_screens import (
    _app,
    _buttons,
    _get,
    _kind,
    _tap,
    _words,
)
from crush_lu.tests.test_member_app_screens_coach import coach_page, make_team
from crush_lu.tests.test_member_app_screens_coach_events import book, make_event

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]


@pytest.fixture(autouse=True)
def app_on(settings):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True
    settings.CRUSH_CACHE_ENABLED = True
    settings.CHANNEL_LAYERS = {}


def _text(screen):
    return " ".join(_words(screen["blocks"]))


# --------------------------------------------------------------------------
# Presentations
# --------------------------------------------------------------------------


@pytest.fixture
def stage():
    """Three members who present themselves, before the first of them starts."""
    team = make_team()
    # The walk's coach has the same address.
    type(team.coach_user).objects.filter(pk=team.coach_user.pk).update(
        username="panel@example.com", email="panel@example.com"
    )
    now = timezone.now()
    team.event = make_event(team, title="Mixer", date_time=now - timedelta(hours=1))
    style, _made = GlobalActivityOption.objects.get_or_create(
        activity_type="presentation_style",
        activity_variant="music",
        defaults={"display_name": "With Favorite Music", "description": "A song"},
    )
    team.voting = EventVotingSession.objects.create(
        event=team.event,
        voting_start_time=now - timedelta(minutes=45),
        voting_end_time=now - timedelta(minutes=15),
        winning_presentation_style=style,
    )
    for number, name in enumerate(["Ana", "Ben", "Cleo"], 1):
        member = book(team, team.event, name, status="attended").user
        PresentationQueue.objects.create(
            event=team.event, user=member, presentation_order=number
        )
    ana = PresentationQueue.objects.get(presentation_order=1).user.crushprofile
    ana.event_vibe = type(ana)._meta.get_field("event_vibe").choices[0][0]
    ana.save()
    team.path = f"/en/coach/events/{team.event.pk}/presentations/control/"
    team.app = _app(team.coach_user)
    return team


def _go_on(stage, button):
    answer = _tap(stage.app, _get(stage.app, stage.path), button)
    return answer["message"]


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("state", ["ready", "on", "over", "voting", "no queue"])
def test_the_words_of_the_control_panel(stage, state, language):
    queue = PresentationQueue.objects.all()
    if state == "on":
        queue.filter(presentation_order=1).update(status="presenting")
    elif state == "over":
        queue.update(status="completed")
    elif state in ("voting", "no queue"):
        queue.delete()
    if state == "voting":
        now = timezone.now()
        stage.voting.voting_end_time = now + timedelta(minutes=15)
        stage.voting.is_active = True
        stage.voting.save()
    coach_page(
        stage,
        stage.path,
        language,
        # Its script asks this, in English only.
        but=[
            "Advance to the next presenter?",
            "Zur nächsten Vorstellung wechseln?",
            "Passer à la présentation suivante ?",
            "Yes",
            "Ja",
            "Oui",
        ],
    )


def test_one_after_the_other(stage):
    assert _go_on(stage, "Start Presentations →") == "Now presenting: Ana"
    screen = _get(stage.app, stage.path)
    assert "Presentation #1 of 3" in _text(screen)
    assert "0 / 3 Completed" in _text(screen)
    assert _go_on(stage, "Next Presenter →") == "Now presenting: Ben"
    _go_on(stage, "Next Presenter →")
    assert _go_on(stage, "Next Presenter →") == "All presentations completed!"
    screen = _get(stage.app, stage.path)
    assert "All Presentations Completed!" in _text(screen)
    [queue] = _kind(screen, "rows")
    assert [row["note"] for row in queue["items"]] == ["✓ DONE"] * 3


# --------------------------------------------------------------------------
# A hunt of teams
# --------------------------------------------------------------------------


@pytest.fixture
def city(hunt, lea, paul):  # noqa: F811
    """A team of two at the first of three stations, before the start."""
    coach = CrushCoach.objects.create(user=_member("leader"), is_active=True)
    hunt.event.coaches.add(coach)
    foxes = _team(hunt, lea, paul)
    return SimpleNamespace(
        coach_user=coach.user,
        app=_app(coach.user),
        hunt=hunt,
        foxes=foxes,
        path=f"/en/events/{hunt.event_id}/cache/coach/",
    )


def _hunt_screen(team):
    return _get(team.app, team.path)


def _names_on_map(screen):
    """The page has them in its script, without the number before them."""
    [drawn] = _kind(screen, "map")
    return [place["name"] for place in drawn["places"]]


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("status", ["draft", "live", "finished"])
def test_the_words_of_the_hunt_control(city, status, language):
    if status != "draft":
        _tap(city.app, _hunt_screen(city), "▶ Start Hunt")
    if status == "finished":
        type(city.hunt).objects.update(status="finished")
    coach_page(city, city.path, language, but=_names_on_map(_hunt_screen(city)))


def test_only_the_coaches_of_the_hunt_control_it(city, lea):  # noqa: F811
    answer = _get(_app(lea), city.path)
    assert answer["message"] == "You are not a coach for this event."


def test_run_a_hunt(city):
    screen = _hunt_screen(city)
    assert "Finish Hunt" not in " ".join(_buttons(screen))
    assert screen["refresh"] == 30
    answer = _tap(city.app, screen, "▶ Start Hunt")
    assert answer["message"] == "The hunt is live — good luck to all teams!"
    assert answer["path"] == city.path

    screen = _hunt_screen(city)
    [walking] = [
        panel
        for panel in _kind(screen, "panel")
        if "Mark as arrived" in _buttons(panel)
    ]
    assert "Gëlle Fra · No GPS signal yet" in _text(walking)
    arrived = _buttons(walking)["Mark as arrived"]
    assert arrived["question"]["text"] == "Is The Foxes at Gëlle Fra?"
    answer = _tap(city.app, walking, "Mark as arrived")
    assert answer["message"] == "The Foxes is marked as arrived."
    screen = _hunt_screen(city)
    assert "Mark as arrived" not in _buttons(screen)

    answer = _tap(city.app, screen, "■ Finish Hunt")
    assert answer["message"] == "The hunt is finished."
    screen = _hunt_screen(city)
    assert screen["refresh"] is None
    assert [*_buttons(screen)] == ["🖨 QR sheet (PDF)", "👥 View attendees"]


def test_the_map_of_a_hunt(city):
    _tap(city.app, _hunt_screen(city), "▶ Start Hunt")
    screen = _hunt_screen(city)
    # The bar has no place on the map.
    assert _names_on_map(screen) == ["1. Gëlle Fra", "3. Pont Adolphe"]
    [drawn] = _kind(screen, "map")
    assert drawn["people"] == []
    CacheTeamProgress.objects.update(last_lat="49.61", last_lng="6.13")
    [drawn] = _kind(_hunt_screen(city), "map")
    [foxes] = drawn["people"]
    assert (foxes["name"], foxes["lat"]) == ("The Foxes", 49.61)


def test_form_teams_of_who_is_left(city):
    _book(_member("zoe"), city.hunt.event, "attended")
    screen = _hunt_screen(city)
    answer = _tap(city.app, screen, "👥 Auto-form teams (1)")
    assert answer["message"] == "Placed 1 attendees into 1 teams."
    assert "Teams (2)" in _text(_hunt_screen(city))


# --------------------------------------------------------------------------
# The walk with changing partners
# --------------------------------------------------------------------------


@pytest.fixture
def markets(walk):  # noqa: F811
    walk.coach_user = walk.coach.user
    walk.app = _app(walk.coach_user)
    walk.path = f"/en/events/{walk.event.pk}/cache/coach/"
    return walk


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("state", ["draft", "navigate", "change", "leave"])
def test_the_words_of_the_walk_control(markets, state, language):
    if state != "draft":
        markets.start()
    script = _names_on_map(_hunt_screen(markets))
    if state == "leave":
        markets.play_market()
        script += [
            "That was the last round here",
            "Das war die letzte Runde hier",
            "C'était le dernier tour ici",
        ]
    elif state == "change":
        for seat in "AE":
            markets.arrive(seat)
        # The page's script puts these together.
        screen = _get(markets.app, markets.path, language)
        words = [*_words(screen["blocks"])]
        now = [line for line in words if re.search(r" / 7 · |^A–B · ", line)]
        assert len(now) == 2
        script += now
    elif state == "navigate":
        words = {
            "en": "Teams here 0 / 2",
            "de": "Teams vor Ort 0 / 2",
            "fr": "Équipes arrivées 0 / 2",
        }
        script.append(words[language])
    coach_page(markets, markets.path, language, but=script)


def test_follow_the_rounds(markets):
    markets.start()
    assert "Teams here 0 / 2" in _text(_hunt_screen(markets))
    for seat in "AE":
        markets.arrive(seat)
    for number in (1, 2):
        screen = _hunt_screen(markets)
        assert screen["refresh"] == 4
        assert f"Round {number} / 7" in _text(screen)
        assert _kind(screen, "clock") == []
        _tap(markets.app, screen, "Start the round")
        running = _hunt_screen(markets)
        assert "Start the round" not in _buttons(running)
        [left] = _kind(running, "clock")
        assert (left["text"], left["seconds"]) == ("", 300)
        # A player was faster.
        answer = _tap(markets.app, screen, "Start the round")
        assert answer["message"] == "The group has already moved on."
        markets.wait(300)
    screen = _hunt_screen(markets)
    assert "That was the last round here" in _text(screen)
    _tap(markets.app, screen, "Go to the next market")
    assert "Teams here 0 / 2" in _text(_hunt_screen(markets))


def test_start_with_who_is_there(markets):
    evening = markets.event
    evening.max_participants_f = evening.max_participants_m = 4
    evening.max_participants_nb = 0
    evening.registration_fee = 0
    evening.save()
    type(markets.hunt).objects.update(production_beta=True)
    seats = evening.eventregistration_set.order_by("pk")
    seats.filter(pk=seats.first().pk).update(status="confirmed")
    names = _names_on_map(_hunt_screen(markets))
    screen = coach_page(markets, markets.path, but=names)
    assert "Checked in 7 / 8" in _text(screen)
    answer = _tap(markets.app, screen, "▶ Start with available participants")
    assert "The hunt is live" in answer["message"]

    type(markets.hunt).objects.update(status="draft")
    seats.update(status="confirmed")
    screen = _hunt_screen(markets)
    assert "▶ Start with available participants" not in _buttons(screen)


# --------------------------------------------------------------------------
# The app's own tests
# --------------------------------------------------------------------------


def test_the_screens_the_app_is_tested_with_look_like_real_ones(stage, city, markets):
    """``WRITE_APP_FIXTURES=1`` writes them again."""
    current = {
        "presentationsReady": {
            "path": stage.path,
            "screen": _get(stage.app, stage.path),
        }
    }
    _go_on(stage, "Start Presentations →")
    current["presentationsOn"] = {
        "path": stage.path,
        "screen": _get(stage.app, stage.path),
    }
    current["huntReady"] = {"path": city.path, "screen": _hunt_screen(city)}
    _tap(city.app, _hunt_screen(city), "▶ Start Hunt")
    CacheTeamProgress.objects.update(last_lat="49.61", last_lng="6.13")
    current["huntOn"] = {"path": city.path, "screen": _hunt_screen(city)}
    markets.start()
    for seat in "AE":
        markets.arrive(seat)
    current["walkWaits"] = {"path": markets.path, "screen": _hunt_screen(markets)}
    markets.state("A", start_round=1)
    current["walkOn"] = {"path": markets.path, "screen": _hunt_screen(markets)}
    fixture = APP_FIXTURES / "coach_stage.json"
    if os.environ.get("WRITE_APP_FIXTURES"):
        fixture.write_text(
            json.dumps(current, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    stored = json.loads(fixture.read_text(encoding="utf-8"))
    assert _shape(stored) == _shape(current)
