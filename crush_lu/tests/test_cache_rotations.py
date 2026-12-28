"""Cross-team timing, GPS boundaries and privacy for the market walk."""

from datetime import timedelta
from itertools import combinations

import pytest
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from crush_lu.models import EventRegistration
from crush_lu.models.crush_cache import CacheStationAttempt, CacheTeamProgress
from crush_lu.models.moderation import UserBlock
from crush_lu.services import cache_rotations as rotations
from crush_lu.services.cache_christmas import setup_christmas_hunt
from crush_lu.tests.test_cache_rehearsal import _make_user
from crush_lu.tests.test_crush_cache import _grant_consent

pytestmark = pytest.mark.django_db


def url(hunt, action, *ids):
    return reverse("crush_lu:cache_" + action, args=[hunt.event_id, *ids])


@pytest.fixture
def walk(settings, sample_event, coach_user, client):
    cache.clear()
    settings.ROOT_URLCONF = "azureproject.urls_crush"
    settings.CRUSH_CACHE_ENABLED = True
    coach, profile = coach_user
    _grant_consent(coach)
    sample_event.event_type = "crush_cache"
    sample_event.max_participants = 8
    sample_event.save()
    sample_event.coaches.add(profile)
    hunt, _ = setup_christmas_hunt(sample_event.pk, profile.pk)
    for index in range(8):
        player = _make_user(f"partner-{index}")
        player.first_name = f"Player {index}"
        player.save(update_fields=["first_name"])
        EventRegistration.objects.create(
            user=player, event=sample_event, status="confirmed"
        )
    client.force_login(coach)
    return hunt


@pytest.fixture
def live(client, walk):
    for action in ("coach_auto_teams", "coach_start"):
        response = client.post(url(walk, action))
        assert response.status_code == 302
    walk.refresh_from_db()
    assert walk.is_live
    return walk


def members(hunt):
    return list(
        hunt.memberships.select_related("registration__user").order_by("team_id", "pk")
    )


def position(client, hunt, station, **kwargs):
    return client.post(
        url(hunt, "position_api"),
        {
            "station_id": station.pk,
            "accuracy": 5,
            "lat": float(station.latitude),
            "lng": float(station.longitude),
            **kwargs,
        },
        content_type="application/json",
    )


def test_schedule_is_a_complete_round_robin():
    meetings = []
    for number in range(1, 8):
        for seat in rotations.SEATS:
            other = rotations.partner_for(number, seat)
            assert rotations.partner_for(number, other) == seat
            if seat < other:
                meetings.append((seat, other))
    assert sorted(meetings) == list(combinations("ABCDEFGH", 2))


def test_coach_assigns_two_teams_once_and_freezes_seats(client, walk):
    dashboard = url(walk, "coach_dashboard")
    assert client.get(dashboard).status_code == 200
    client.post(url(walk, "coach_start"))
    walk.refresh_from_db()
    assert not walk.is_live
    client.post(url(walk, "coach_auto_teams"))
    frozen = rotations.roster(walk)
    assert len(frozen) == 8
    for action in (
        "coach_auto_teams",
        "coach_start",
        "coach_start",
        "coach_auto_teams",
    ):
        client.post(url(walk, action))
    walk.refresh_from_db()
    assert walk.rotation_roster == rotations.roster(walk) == frozen
    assert walk.teams.count() == 2
    assert CacheTeamProgress.objects.filter(team__hunt=walk).count() == 2


def test_registration_can_wait_in_lobby_before_assignment(client, walk):
    coach = walk.created_by
    player = EventRegistration.objects.filter(event=walk.event).first().user
    client.force_login(player)
    assert client.get(url(walk, "state_api")).json()["assigned"] is False
    assert b"join-code-input" not in client.get(url(walk, "lobby")).content
    assert client.post(url(walk, "coach_auto_teams")).status_code == 302
    assert not walk.memberships.exists()
    client.force_login(coach)
    client.post(url(walk, "coach_auto_teams"))
    client.force_login(player)
    assert client.get(url(walk, "state_api")).json()["assigned"] is True
    assert b'id="copy-join-code"' not in client.get(url(walk, "lobby")).content
    client.post(url(walk, "leave_team"))
    assert walk.memberships.count() == 8


def test_ticket_opens_lobby_only_for_eligible_players(client, walk, settings):
    registration = EventRegistration.objects.filter(event=walk.event).first()
    client.force_login(registration.user)
    ticket = reverse("crush_lu:event_ticket", args=[walk.event_id])
    link = url(walk, "lobby").encode()
    for status in ("confirmed", "attended", "pending"):
        EventRegistration.objects.filter(pk=registration.pk).update(status=status)
        response = client.get(ticket)
        assert response.status_code == 200
        assert (link in response.content) == (status != "pending")
    settings.CRUSH_CACHE_ENABLED = False
    EventRegistration.objects.filter(pk=registration.pk).update(status="confirmed")
    assert link not in client.get(ticket).content


@pytest.mark.parametrize("reason", ["pending", "cancelled", "blocked"])
def test_failed_auto_assignment_does_not_create_partial_teams(client, walk, reason):
    a, b = list(EventRegistration.objects.filter(event=walk.event)[:2])
    if reason == "blocked":
        UserBlock.objects.create(blocker=a.user, blocked=b.user)
    else:
        EventRegistration.objects.filter(pk=a.pk).update(status=reason)
    client.post(url(walk, "coach_auto_teams"))
    assert not walk.memberships.exists()
    assert not rotations.roster(walk)


def test_one_gps_fix_per_team_shared_clock_and_stale_callbacks(
    client, live, monkeypatch
):
    a, b, _, _, e, *_ = members(live)
    first, second, *_ = live.ordered_stations()
    sync = url(live, "rotation_sync")
    client.force_login(a.registration.user)
    assert client.get(sync).status_code == 405
    assert client.post(sync).json()["phase"] == "navigate"
    assert not position(client, live, first, accuracy=220).json()["accepted"]
    assert client.post(sync).json()["arrived_teams"] == 0
    assert position(client, live, first).json()["arrived"]
    waiting = client.post(sync).json()
    assert waiting["phase"] == "waiting" and not waiting["partner"]
    client.force_login(e.registration.user)
    assert client.post(sync).json()["phase"] == "navigate"
    assert position(client, live, first).json()["arrived"]
    start = max(first.attempts.values_list("arrived_at", flat=True))
    client.force_login(a.registration.user)
    for elapsed, phase, number, end in (
        (0, "round", 1, 300),
        (299, "round", 1, 300),
        (300, "change", 2, 360),
        (359, "change", 2, 360),
        (360, "round", 2, 660),
        (659, "round", 2, 660),
    ):
        monkeypatch.setattr(
            rotations, "now", lambda: start + timedelta(seconds=elapsed)
        )
        result = client.post(sync, {"answer": "sourire", "round": 7, "seat": "H"})
        assert "no-store" in result["Cache-Control"]
        state = result.json()
        assert state["seat"] == "A" and state["phase"] == phase
        assert state["round"] == number
        assert state["ends_ms"] - state["server_ms"] == (end - elapsed) * 1000
        assert state["partner"]["seat"] == ("B" if number == 1 else "C")
        assert "@" not in result.content.decode()
        assert "last_lat" not in state and "last_lng" not in state
        if number == 1:
            assert state["partner"]["name"] == b.registration.user.first_name
    # Neither a classic answer nor a replayed GPS request can skip a stop.
    challenge = first.challenges.first()
    assert (
        client.post(url(live, "answer_api", challenge.pk), {"answer": "x"}).status_code
        == 404
    )
    assert client.post(url(live, "hint_api", challenge.pk, 1)).status_code == 404
    monkeypatch.setattr(rotations, "now", lambda: start + timedelta(seconds=660))
    for _ in range(2):
        data = client.post(sync).json()
        assert data["phase"] == "navigate" and data["station"] == 2
        assert data["arrived_teams"] == 0
    assert position(client, live, first).status_code == 409
    assert not second.attempts.exists()
    assert CacheTeamProgress.objects.filter(current_station=second).count() == 2
    assert first.attempts.filter(completed_at__isnull=False).count() == 2


def test_cancelled_member_block_and_flag_do_not_leak_partner(client, live, settings):
    a, b, *_ = members(live)
    sync = url(live, "rotation_sync")
    client.force_login(_make_user("outsider"))
    assert client.post(sync).status_code == 403
    client.force_login(a.registration.user)
    settings.CRUSH_CACHE_ENABLED = False
    assert client.post(sync).status_code == 404
    settings.CRUSH_CACHE_ENABLED = True
    assert client.post(sync, HTTP_X_CRUSH_CLIENT="ios-app").status_code == 404
    UserBlock.objects.create(blocker=b.registration.user, blocked=a.registration.user)
    assert client.post(sync).json()["phase"] == "blocked"
    UserBlock.objects.all().delete()
    EventRegistration.objects.filter(pk=b.registration_id).update(status="cancelled")
    state = client.post(sync).json()
    assert state["phase"] == "blocked" and state["partner"] is None
    client.force_login(b.registration.user)
    assert client.post(sync).status_code == 403


def test_finale_is_collective_and_retry_safe(client, live, monkeypatch):
    a, _, _, _, e, *_ = members(live)
    sync = url(live, "rotation_sync")
    current = timezone.now()
    monkeypatch.setattr(rotations, "now", lambda: current)
    client.force_login(a.registration.user)
    for station in live.ordered_stations():
        for team in live.teams.all():
            CacheStationAttempt.objects.create(
                team=team, station=station, arrived_at=current
            )
        current += timedelta(minutes=11)
        state = client.post(sync).json()
    assert state["phase"] == "finale"
    assert client.post(sync, {"answer": "wrong"}).json()["incorrect"]
    client.force_login(e.registration.user)
    assert client.post(sync).json()["clue"] != state["clue"]
    assert client.post(sync, {"answer": " Un SOURIRE "}).json()["solved"]
    client.force_login(a.registration.user)
    result = client.post(sync, {"answer": "smile"}).json()
    assert result["phase"] == "finished" and result["solved"]
    assert (
        CacheTeamProgress.objects.filter(team__hunt=live, is_finished=True).count() == 2
    )
    assert (
        CacheStationAttempt.objects.filter(
            station__hunt=live, completed_at__isnull=False
        ).count()
        == 8
    )


def test_coach_finishing_early_is_not_a_win(client, live):
    client.post(url(live, "coach_finish"))
    client.force_login(members(live)[0].registration.user)
    result = client.post(url(live, "rotation_sync")).json()
    assert result["phase"] == "finished" and not result["solved"]


def test_coach_sees_same_pairs_and_deadline_without_advancing(
    client, live, monkeypatch
):
    endpoint = url(live, "coach_state_api")
    station = live.ordered_stations().first()
    assert client.get(endpoint).json()["rotation"] == {
        "phase": "navigate",
        "arrived_teams": 0,
        "station_id": station.pk,
    }
    start = timezone.now()
    for team in live.teams.all():
        CacheStationAttempt.objects.create(team=team, station=station, arrived_at=start)
    for seconds, phase, pairs, left in (
        (60, "round", ["AB", "CD", "EF", "GH"], 240),
        (315, "change", ["AC", "BD", "EG", "FH"], 45),
        (370, "round", ["AC", "BD", "EG", "FH"], 290),
    ):
        monkeypatch.setattr(
            rotations, "now", lambda: start + timedelta(seconds=seconds)
        )
        state = client.get(endpoint).json()["rotation"]
        assert state["phase"] == phase
        assert state["pairs"] == pairs
        assert state["remaining_ms"] == left * 1000
    monkeypatch.setattr(rotations, "now", lambda: start + timedelta(seconds=660))
    assert client.get(endpoint).json()["rotation"]["phase"] == "navigate"
    assert CacheTeamProgress.objects.filter(current_station=station).count() == 2
    client.force_login(members(live)[0].registration.user)
    assert client.get(endpoint).status_code == 403


def test_no_position_updates_after_arrival_or_cancellation(client, live):
    a, _, _, _, e, *_ = members(live)
    station = live.ordered_stations().first()
    client.force_login(a.registration.user)
    assert position(client, live, station).json()["arrived"]
    progress = CacheTeamProgress.objects.get(team=a.team)
    last_fix = progress.last_position_at
    duplicate = position(client, live, station, lat=48, lng=5)
    assert duplicate.json()["arrived"] and not duplicate.json()["accepted"]
    progress.refresh_from_db()
    assert (
        progress.last_position_at == last_fix and progress.last_lat == station.latitude
    )
    live.event.is_cancelled = True
    live.event.save(update_fields=["is_cancelled"])
    client.force_login(e.registration.user)
    assert position(client, live, station).status_code == 403
    assert client.post(url(live, "rotation_sync")).json()["phase"] == "blocked"
    assert CacheTeamProgress.objects.get(team=e.team).last_position_at is None


def confirm_arrival(client, hunt, team, station):
    return client.post(
        url(hunt, "coach_mark_arrived"),
        {"team_id": team.pk, "station_id": station.pk},
    )


def test_round_starts_when_the_coach_confirms_the_second_team(client, live):
    first = live.ordered_stations().first()
    one, two = live.teams.order_by("pk")
    walker = one.members.first().registration.user
    client.force_login(walker)
    assert position(client, live, first).json()["arrived"]
    client.force_login(live.created_by)
    state = client.get(url(live, "coach_state_api")).json()
    assert [t["team_id"] for t in state["on_the_way"]] == [two.pk]
    assert state["rotation"]["phase"] == "navigate"

    confirm_arrival(client, live, two, first)
    state = client.get(url(live, "coach_state_api")).json()
    assert state["on_the_way"] == [] and state["rotation"]["phase"] == "round"


def test_coach_cannot_confirm_a_changed_group(client, live):
    first = live.ordered_stations().first()
    registration_id = members(live)[0].registration_id
    EventRegistration.objects.filter(pk=registration_id).update(status="cancelled")
    assert rotations.roster(live) != live.rotation_roster
    for each in live.teams.all():
        confirm_arrival(client, live, each, first)
    assert not CacheStationAttempt.objects.filter(arrived_at__isnull=False).exists()
