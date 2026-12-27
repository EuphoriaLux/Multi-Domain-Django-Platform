"""The coach's word when GPS fails, arrival zones, and opening a team hunt."""

import pytest
from django.contrib.auth.models import User
from django.contrib.messages import get_messages
from django.urls import reverse
from django.utils import timezone

from crush_lu.models import EventRegistration, MeetupEvent
from crush_lu.models.crush_cache import (
    CacheHunt,
    CacheStation,
    CacheStationAttempt,
    CacheTeam,
    CacheTeamMember,
    CacheTeamProgress,
)
from crush_lu.models.moderation import UserBlock
from crush_lu.services import cache_arrivals
from crush_lu.tests.test_cache_rehearsal import _make_coach, _make_user
from crush_lu.tests.test_cache_rotations import url
from crush_lu.tests.test_crush_cache import (  # noqa: F401
    GELLE_FRA,
    _isolate_ratelimit_counters,
    _start_hunt,
    cache_enabled,
    coach_user,
    hunt,
    player,
    registration,
    stations,
    team,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def live(client, hunt, stations, team, coach_user):  # noqa: F811
    _start_hunt(hunt)
    client.force_login(coach_user)
    return hunt


def mark(client, hunt, team, station):  # noqa: F811
    return client.post(
        url(hunt, "coach_mark_arrived"),
        {"team_id": team.pk, "station_id": station.pk},
    )


def test_coach_opens_the_stop_for_a_team_without_gps(
    client, live, team, stations, player  # noqa: F811
):
    dashboard = client.get(url(live, "coach_dashboard")).content.decode()
    assert url(live, "coach_mark_arrived") in dashboard
    assert "Is Team Test at Gëlle Fra?" in dashboard
    row = client.get(url(live, "coach_state_api")).json()["on_the_way"]
    assert [r["station_name"] for r in row] == ["Gëlle Fra"]
    assert row[0]["distance_m"] is None

    client.force_login(player)
    assert client.get(url(live, "state_api")).json()["unlocked"] is False
    client.force_login(live.created_by)
    response = mark(client, live, team, stations[0])
    assert response.status_code == 302
    assert "marked as arrived" in str(list(get_messages(response.wsgi_request))[0])

    attempt = CacheStationAttempt.objects.get(team=team, station=stations[0])
    assert attempt.is_unlocked and attempt.completed_at is None
    assert client.get(url(live, "coach_state_api")).json()["on_the_way"] == []
    # The phone learns it from its regular check, without any GPS signal.
    client.force_login(player)
    assert client.get(url(live, "state_api")).json()["unlocked"] is True
    assert b"What is golden" in client.get(url(live, "play")).content


def test_a_late_tap_never_moves_or_opens_another_stop(
    client, live, team, stations  # noqa: F811
):
    mark(client, live, team, stations[0])
    arrived = CacheStationAttempt.objects.get(team=team).arrived_at
    mark(client, live, team, stations[0])
    assert CacheStationAttempt.objects.get(team=team).arrived_at == arrived

    CacheStation.objects.filter(pk=stations[1].pk).update(
        unlock_mode="gps", latitude=GELLE_FRA[0], longitude=GELLE_FRA[1]
    )
    # The team is still at the first stop; the page must not open the second.
    mark(client, live, team, stations[1])
    assert not CacheStationAttempt.objects.filter(station=stations[1]).exists()
    assert client.post(url(live, "coach_mark_arrived"), {}).status_code == 404


@pytest.mark.parametrize("mode", ["gps", "qr", "gps_qr"])
def test_the_coach_replaces_gps_and_a_lost_qr_sticker(
    client, live, team, stations, mode  # noqa: F811
):
    CacheStation.objects.filter(pk=stations[0].pk).update(unlock_mode=mode)
    mark(client, live, team, stations[0])
    attempt = CacheStationAttempt.objects.get(team=team, station=stations[0])
    assert attempt.is_unlocked
    assert (attempt.arrived_at is None) == (mode == "qr")
    assert (attempt.scanned_at is None) == (mode == "gps")


def test_only_a_coach_of_a_live_hunt_can_confirm(
    client, live, team, stations, player  # noqa: F811
):
    client.force_login(player)
    mark(client, live, team, stations[0])
    assert not CacheStationAttempt.objects.filter(arrived_at__isnull=False).exists()
    client.force_login(live.created_by)
    for change in ({"status": "finished"}, {"status": "draft"}):
        CacheHunt.objects.filter(pk=live.pk).update(**change)
        mark(client, live, team, stations[0])
    CacheHunt.objects.filter(pk=live.pk).update(status="live")
    MeetupEvent.objects.filter(pk=live.event_id).update(is_cancelled=True)
    mark(client, live, team, stations[0])
    assert not CacheStationAttempt.objects.filter(arrived_at__isnull=False).exists()


def test_distance_tells_a_near_miss_from_a_team_that_never_walked(
    client, live, team, stations  # noqa: F811
):
    CacheTeamProgress.objects.filter(team=team).update(
        last_lat=GELLE_FRA[0] + 0.002, last_lng=GELLE_FRA[1]
    )
    (row,) = cache_arrivals.on_the_way(live)
    assert 215 <= row["distance_m"] <= 230
    assert b"222 m away" in client.get(url(live, "coach_dashboard")).content


def test_readiness_flags_zones_that_are_too_small_or_overlap(
    hunt, stations  # noqa: F811
):
    def zones():
        (check,) = [
            c for c in hunt.readiness_check() if str(c["label"]) == "Arrival zones"
        ]
        assert not check["blocking"]
        return check["ok"], str(check["detail"])

    assert CacheStation._meta.get_field("radius_meters").default == 100
    assert zones() == (False, "Gëlle Fra: only 25 m")
    CacheStation.objects.filter(pk=stations[0].pk).update(radius_meters=100)
    assert zones()[0]
    CacheStation.objects.filter(pk=stations[1].pk).update(
        unlock_mode="gps",
        latitude=GELLE_FRA[0] + 0.0007,
        longitude=GELLE_FRA[1],
        radius_meters=100,
    )
    assert zones() == (False, "Pont Adolphe: reaches back to Gëlle Fra")


def test_blocked_members_never_share_a_team(
    client, hunt, stations, team, player, coach_user  # noqa: F811
):
    blocked = _make_user("blockedmate")
    UserBlock.objects.create(blocker=player, blocked=blocked)
    EventRegistration.objects.create(event=hunt.event, user=blocked, status="attended")
    client.force_login(blocked)
    response = client.post(url(hunt, "join_team"), {"join_code": team.join_code})
    assert not hunt.memberships.filter(registration__user=blocked).exists()
    message = str(list(get_messages(response.wsgi_request))[0])
    assert "block" not in message.lower() and team.name not in message

    CacheTeam.objects.all().delete()
    CacheHunt.objects.filter(pk=hunt.pk).update(team_size_max=4)
    for index in range(4):
        EventRegistration.objects.create(
            event=hunt.event, user=_make_user(f"mate-{index}"), status="attended"
        )
    client.force_login(coach_user)
    client.post(url(hunt, "coach_auto_teams"))
    seats = dict(
        CacheTeamMember.objects.values_list("registration__user_id", "team_id")
    )
    assert len(seats) == 6 and seats[player.pk] != seats[blocked.pk]


# --- Production -------------------------------------------------------------


@pytest.fixture
def production(monkeypatch, settings, hunt, coach_user):  # noqa: F811
    monkeypatch.setenv("DJANGO_ENV", "production")
    settings.CRUSH_CACHE_ENABLED = False
    settings.IOS_NATIVE_CACHE_ENABLED = False
    hunt.event.coaches.add(coach_user.crushcoach)
    return hunt


def test_team_hunt_is_dark_on_production_until_it_is_opened(
    client, production, stations, team, player, coach_user  # noqa: F811
):
    scan = reverse("crush_lu:cache_qr_scan", args=[stations[0].qr_token])
    ticket = reverse("crush_lu:event_ticket", args=[production.event_id])
    lobby = url(production, "lobby")
    client.force_login(coach_user)
    assert client.get(url(production, "coach_dashboard")).status_code == 404
    assert client.post(url(production, "coach_start")).status_code == 404
    client.force_login(player)
    assert client.get(lobby).status_code == 404
    assert client.get(scan).status_code == 404
    assert lobby.encode() not in client.get(ticket).content

    CacheHunt.objects.filter(pk=production.pk).update(open_in_production=True)
    assert client.get(lobby).status_code == 200
    assert lobby.encode() in client.get(ticket).content
    assert client.get(scan).status_code == 302
    client.force_login(coach_user)
    client.post(url(production, "coach_start"))
    production.refresh_from_db()
    assert production.is_live

    # Not a player, not this event's coach, or inside the iPhone app.
    client.force_login(_make_user("outsider"))
    assert client.get(lobby).status_code == client.get(scan).status_code == 404
    client.force_login(_make_coach("othercoach"))
    assert mark(client, production, team, stations[0]).status_code == 404
    client.force_login(player)
    assert client.get(lobby, HTTP_X_CRUSH_CLIENT="ios-app").status_code == 404


@pytest.mark.parametrize(
    "change", [{"is_published": False}, {"is_cancelled": True}, {"event_type": "mixer"}]
)
def test_an_opened_hunt_still_needs_a_running_event(
    client, production, team, player, change  # noqa: F811
):
    CacheHunt.objects.filter(pk=production.pk).update(open_in_production=True)
    MeetupEvent.objects.filter(pk=production.event_id).update(**change)
    client.force_login(player)
    assert client.get(url(production, "lobby")).status_code == 404


def test_only_a_superuser_opens_one_complete_team_hunt(
    client, production, stations  # noqa: F811
):
    changelist = "/crush-admin/crush_lu/cachehunt/"
    superuser = User.objects.create_superuser("root", "root@test.com", "x")
    superuser.last_login = timezone.now()
    superuser.save()

    def run(action):
        response = client.post(
            changelist, {"action": action, "_selected_action": [production.pk]}
        )
        production.refresh_from_db()
        return response.status_code, production.open_in_production

    client.force_login(superuser)
    stations[1].challenges.all().delete()
    assert run("open_cache_hunt")[1] is False
    stations[1].delete()
    assert run("open_cache_hunt")[1] is True
    # A copy starts closed, because the switch is not a form field.
    assert not CacheHunt._meta.get_field("open_in_production").editable
    assert run("close_cache_hunt")[1] is False

    CacheHunt.objects.filter(pk=production.pk).update(rotation_mode=True)
    assert run("open_cache_hunt")[1] is False
    CacheHunt.objects.filter(pk=production.pk).update(rotation_mode=False)
    User.objects.filter(pk=superuser.pk).update(is_superuser=False)
    assert run("open_cache_hunt")[1] is False


def test_each_game_has_its_own_name(hunt, client, coach_user):  # noqa: F811
    event = hunt.event
    assert (hunt.game_name, event.get_event_type_display()) == (
        "Crush Cache",
        "Crush Cache Hunt",
    )
    client.force_login(coach_user)
    detail = reverse("crush_lu:coach_event_detail", args=[event.pk])
    assert b"Crush Cache Control" in client.get(detail).content
    CacheHunt.objects.filter(pk=hunt.pk).update(rotation_mode=True)
    walk = MeetupEvent.objects.get(pk=event.pk)
    assert walk.cache_hunt.game_name == walk.get_event_type_display() == "Crush Walk"
    assert b"Crush Walk Control" in client.get(detail).content
