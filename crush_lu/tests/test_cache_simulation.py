"""The staging simulator uses synthetic players and leaves real rehearsals alone."""

import json
from collections import Counter
from itertools import combinations, pairwise

import pytest
from django.urls import reverse
from django.utils.translation import gettext, override

from crush_lu.geo import bearing_deg, haversine_m
from crush_lu.models import EventRegistration, MeetupEvent
from crush_lu.models.crush_cache import (
    CacheHunt,
    CacheStationAttempt,
    CacheTeam,
    CacheTeamMember,
    CacheTeamProgress,
)
from crush_lu.services import cache_private_rehearsal
from crush_lu.services.cache_christmas import MARKETS
from crush_lu.services.cache_simulation import build_simulation
from crush_lu.tests.test_cache_rehearsal import _make_coach, _make_user

pytestmark = [pytest.mark.django_db, pytest.mark.urls("azureproject.urls_crush")]


@pytest.fixture
def coach(client, monkeypatch, settings):
    monkeypatch.setenv("DJANGO_ENV", "staging")
    settings.DEBUG = False
    settings.CRUSH_CACHE_ENABLED = True
    user = _make_coach("simulation-coach")
    client.force_login(user)
    return user


@pytest.fixture
def simulation_url():
    return reverse("crush_lu:cache_rehearsal_simulation")


def _event_state():
    return [
        list(model.objects.order_by("pk").values())
        for model in (
            MeetupEvent,
            EventRegistration,
            CacheHunt,
            CacheTeam,
            CacheTeamMember,
            CacheTeamProgress,
            CacheStationAttempt,
        )
    ]


def test_simulation_is_read_only_and_contains_no_private_event_data(
    client, coach, simulation_url, mailoutbox
):
    hunt = cache_private_rehearsal.prepare(coach.crushcoach)
    player = _make_user("private-player")
    player.first_name = "PrivateTestAttendee"
    player.save(update_fields=["first_name"])
    code = hunt.event.invitation_code
    assert cache_private_rehearsal.join(hunt, player, code)
    before = _event_state()
    mailoutbox.clear()

    assert simulation_url == "/en/coach/cache-rehearsal/simulation/"
    response = client.get(simulation_url, {"event_id": hunt.event_id})
    assert response.status_code == 200
    assert "no-store" in response["Cache-Control"]
    assert response.context["simulation"] == build_simulation()
    for secret in (code, player.email, player.first_name, hunt.event.title):
        assert secret.encode() not in response.content
    assert client.post(simulation_url, {"event_id": hunt.event_id}).status_code == 405
    assert _event_state() == before
    assert not mailoutbox


def test_coach_can_open_simulation_from_hub_and_private_draft(
    client, coach, simulation_url
):
    hunt = cache_private_rehearsal.prepare(coach.crushcoach)
    for url in (
        reverse("crush_lu:cache_rehearsal"),
        reverse("crush_lu:cache_coach_dashboard", args=[hunt.event_id]),
    ):
        response = client.get(url)
        assert response.status_code == 200
        assert f'href="{simulation_url}"'.encode() in response.content


@pytest.mark.parametrize("reason", ["disabled", "production"])
def test_simulation_is_hidden_before_login_outside_enabled_staging(
    client, coach, simulation_url, monkeypatch, settings, reason
):
    if reason == "production":
        monkeypatch.setenv("DJANGO_ENV", "production")
    else:
        settings.CRUSH_CACHE_ENABLED = False
    assert client.get(simulation_url).status_code == 404
    client.logout()
    assert client.get(simulation_url).status_code == 404


@pytest.mark.parametrize("viewer", ["anonymous", "member", "inactive_coach"])
def test_simulation_requires_an_active_coach(client, coach, simulation_url, viewer):
    if viewer == "anonymous":
        client.logout()
    elif viewer == "member":
        client.force_login(_make_user("simulation-member"))
    else:
        coach.crushcoach.is_active = False
        coach.crushcoach.save(update_fields=["is_active"])
    response = client.get(simulation_url)
    assert response.status_code == 302
    target = "login" if viewer == "anonymous" else "dashboard"
    assert response.url.split("?")[0] == reverse(f"crush_lu:{target}")


def test_all_37_attendance_plans_are_complete_and_balanced(django_assert_num_queries):
    with django_assert_num_queries(0):
        simulation = build_simulation()
        json.dumps(simulation)
    players = simulation["players"]
    genders = {player["id"]: player["gender"] for player in players}
    assert sorted(genders) == list("ABCDEFGH")
    assert len({player["name"] for player in players}) == len(players) == 8
    assert Counter(genders.values()) == {"F": 4, "M": 4}
    plans = simulation["plans"]
    assert set(plans) == {
        "".join(group) for size in (6, 7, 8) for group in combinations("ABCDEFGH", size)
    }
    assert plans["ABCDEFGH"] == [list("ABCD"), list("EFGH")]
    for present, teams in plans.items():
        assert sorted(teams[0] + teams[1]) == list(present)
        assert list(map(len, teams)) == {6: [3, 3], 7: [4, 3], 8: [4, 4]}[len(present)]
        for team in teams:
            counts = Counter(genders[player] for player in team)
            assert 1 <= counts["F"] <= 2 and 1 <= counts["M"] <= 2


@pytest.mark.parametrize("size", [6, 7, 8])
def test_each_schedule_covers_the_four_markets_and_every_pair_once(size):
    simulation = build_simulation()
    assert simulation["round_seconds"] == 300 and simulation["change_seconds"] == 60
    rounds = simulation["schedules"][str(size)]
    markets = [1, 1, 2, 3, 4] if size == 6 else [1, 1, 2, 2, 3, 3, 4]
    assert [row["market"] for row in rounds] == markets
    seats = "ABCDEFGH"[:size]
    meetings, solos = [], []
    for number, row in enumerate(rounds, start=1):
        assert row["number"] == number
        assert row["place"] and row["name"] and row["hint"]
        assert row["card"]["title"] and row["card"]["instructions"]
        pairs, solo = row["pairs"], row["solo"]
        assert all(len(pair) == 2 for pair in pairs)
        assert sorted("".join(pairs) + (solo or "")) == list(seats)
        meetings.extend(tuple(sorted(pair)) for pair in pairs)
        if size == 7:
            assert solo in seats
            assert row["solo_card"]["title"] and row["solo_card"]["instructions"]
            solos.append(solo)
        else:
            assert solo is None and row["solo_card"] is None
    assert sorted(meetings) == list(combinations(seats, 2))
    assert sorted(solos) == (list(seats) if size == 7 else [])


def test_simulated_compass_starts_south_and_follows_the_market_route():
    legs = build_simulation()["legs"]
    assert len(legs) == len(MARKETS) == 4
    for leg in legs:
        assert isinstance(leg["distance_m"], int) and leg["distance_m"] >= 1
        assert isinstance(leg["bearing"], int) and 0 <= leg["bearing"] < 360
    assert MARKETS[0][4] < legs[0]["distance_m"] < 150
    assert legs[0]["bearing"] <= 45 or legs[0]["bearing"] >= 315
    for leg, (start, end) in zip(legs[1:], pairwise(MARKETS), strict=True):
        coords = (*start[2:4], *end[2:4])
        assert leg == {
            "distance_m": round(haversine_m(*coords)),
            "bearing": round(bearing_deg(*coords)) % 360,
        }


@pytest.mark.parametrize("language", ["en", "fr", "de"])
def test_simulated_finale_has_localized_team_clues_and_all_answers(language):
    with override(language):
        simulation = build_simulation()
        assert simulation["clues"] == [
            gettext("I travel from face to face without taking a single step."),
            gettext("People often say cheese to bring me out in a photo."),
        ]
    assert sorted(simulation["answers"]) == sorted(
        [
            "smile",
            "a smile",
            "the smile",
            "sourire",
            "un sourire",
            "le sourire",
            "lächeln",
            "ein lächeln",
            "das lächeln",
            "laecheln",
        ]
    )
