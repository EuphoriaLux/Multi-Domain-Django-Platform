"""Private eight-phone rehearsals must never change a regular hunt."""

from datetime import timedelta

import pytest
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from crush_lu.models import EventRegistration
from crush_lu.models.crush_cache import (
    CacheHunt,
    CacheStationAttempt,
    CacheTeamProgress,
)
from crush_lu.services import cache_rotations
from crush_lu.services.cache_christmas import setup_christmas_hunt
from crush_lu.tests.test_cache_rehearsal import _make_coach, _make_user

pytestmark = [pytest.mark.django_db, pytest.mark.urls("azureproject.urls_crush")]


def _url(action, event=None):
    return reverse("crush_lu:cache_" + action, args=[event.pk] if event else [])


@pytest.fixture
def coach(client, settings, monkeypatch):
    cache.clear()
    monkeypatch.setenv("DJANGO_ENV", "staging")
    settings.DEBUG = False
    settings.CRUSH_CACHE_ENABLED = True
    # Both factory helpers grant consent and verify the account's email.
    user = _make_coach("market-host")
    client.force_login(user)
    return user


@pytest.fixture
def draft(client, coach):
    response = client.post(_url("rehearsal_christmas"))
    assert response.status_code == 302
    hunt = CacheHunt.objects.get(created_by=coach, rotation_mode=True)
    assert response.url == _url("coach_dashboard", hunt.event)
    return hunt.event


def test_coach_creates_one_private_draft_and_keeps_the_same_code(client, coach, draft):
    assert draft.event_type == "crush_cache" and draft.max_participants == 8
    assert not draft.is_published and draft.is_private_invitation
    assert draft.invitation_code and draft.cache_hunt.status == "draft"
    assert draft.coaches.filter(user=coach).exists()
    assert draft.cache_hunt.stations.count() == 4
    assert not EventRegistration.objects.filter(event=draft).exists()
    code = draft.invitation_code
    dashboard = _url("coach_dashboard", draft)
    response = client.get(dashboard)
    assert code.encode() in response.content
    assert "no-store" in response["Cache-Control"]
    assert _url("rehearsal_join", draft).encode() in response.content
    assert client.get(_url("coach_state_api", draft)).json()["rehearsal_count"] == 0
    retry = client.post(_url("rehearsal_christmas"))
    assert retry.status_code == 302 and retry.url == dashboard
    assert CacheHunt.objects.filter(created_by=coach, rotation_mode=True).count() == 1
    draft.refresh_from_db()
    assert draft.invitation_code == code


def test_member_cannot_create_a_rehearsal_or_read_the_code(client, draft):
    client.force_login(_make_user("market-visitor"))
    response = client.post(_url("rehearsal_christmas"))
    assert response.status_code in (302, 403, 404)
    assert CacheHunt.objects.filter(rotation_mode=True).count() == 1
    assert (
        draft.invitation_code.encode()
        not in client.get(_url("coach_dashboard", draft)).content
    )
    join = _url("rehearsal_join", draft)
    form = client.get(join)
    assert form.status_code == 200 and b'name="code"' in form.content
    assert draft.invitation_code.encode() not in form.content
    rejected = client.post(join, {"code": "INCORRECT-CODE"})
    assert rejected.status_code == 200
    assert draft.invitation_code.encode() not in rejected.content
    assert not EventRegistration.objects.filter(event=draft).exists()


def test_join_requires_login_and_confirms_each_person_only_once(client, draft):
    join = _url("rehearsal_join", draft)
    payload = {"code": draft.invitation_code}
    client.logout()
    assert client.post(join, payload).status_code == 302
    assert not EventRegistration.objects.filter(event=draft).exists()
    member = _make_user("market-member")
    client.force_login(member)
    for _ in range(2):
        response = client.post(join, payload)
        assert response.status_code == 302 and response.url == _url("lobby", draft)
    registration = EventRegistration.objects.get(event=draft)
    assert registration.user == member and registration.status == "confirmed"
    assert registration.checked_in_at is None
    assert draft.invitation_code.encode() not in client.get(response.url).content


@pytest.fixture
def full(client, draft, coach):
    for i in range(8):
        client.force_login(_make_user(f"market-seat-{i}"))
        response = client.post(
            _url("rehearsal_join", draft), {"code": draft.invitation_code}
        )
        assert response.status_code == 302 and response.url == _url("lobby", draft)
    client.force_login(coach)
    return draft


def test_ninth_phone_cannot_take_a_seat(client, full):
    assert client.get(_url("coach_state_api", full)).json()["rehearsal_count"] == 8
    extra = _make_user("market-extra")
    client.force_login(extra)
    response = client.post(_url("rehearsal_join", full), {"code": full.invitation_code})
    assert response.status_code == 200
    seats = EventRegistration.objects.filter(event=full)
    assert seats.count() == 8 and not seats.filter(user=extra).exists()


def test_expired_code_is_not_reused(client, draft, coach):
    draft.invitation_expires_at = timezone.now() - timedelta(minutes=1)
    draft.save(update_fields=["invitation_expires_at"])
    client.force_login(_make_user("market-late"))
    assert (
        client.post(
            _url("rehearsal_join", draft), {"code": draft.invitation_code}
        ).status_code
        == 200
    )
    assert not EventRegistration.objects.filter(event=draft).exists()
    client.force_login(coach)
    response = client.post(_url("rehearsal_christmas"))
    assert response.status_code == 302 and response.url != _url(
        "coach_dashboard", draft
    )


def test_only_host_can_simulate_arrivals_without_changing_gps_or_clock(
    client, coach, full, monkeypatch
):
    hunt = full.cache_hunt
    first, second, *_ = hunt.ordered_stations()
    arrive = _url("rehearsal_arrive", full)
    payload = {"station_id": first.pk}
    attempts = CacheStationAttempt.objects.filter(station__hunt=hunt)
    client.post(arrive, payload)
    assert not attempts.filter(arrived_at__isnull=False).exists()
    for action in ("coach_auto_teams", "coach_start"):
        assert client.post(_url(action, full)).status_code == 302
    hunt.refresh_from_db()
    assert hunt.is_live
    dashboard = _url("coach_dashboard", full)
    assert full.invitation_code.encode() not in client.get(dashboard).content
    player = EventRegistration.objects.filter(event=full).first().user
    for outsider in (player, _make_coach("market-other-coach")):
        client.force_login(outsider)
        client.post(arrive, payload)
        assert not attempts.filter(arrived_at__isnull=False).exists()

    client.force_login(coach)
    assert client.get(arrive).status_code == 405
    response = client.post(arrive, payload)
    assert response.status_code == 302 and response.url == dashboard
    arrivals = dict(first.attempts.values_list("team_id", "arrived_at"))
    assert len(arrivals) == 2 and all(arrivals.values())
    client.post(arrive, payload)
    assert dict(first.attempts.values_list("team_id", "arrived_at")) == arrivals
    progress = CacheTeamProgress.objects.filter(team__hunt=hunt)
    assert (
        progress.filter(
            last_lat=None, last_lng=None, last_accuracy=None, last_position_at=None
        ).count()
        == 2
    )

    client.force_login(player)
    sync = _url("rotation_sync", full)
    current = max(arrivals.values())
    monkeypatch.setattr(cache_rotations, "now", lambda: current)
    for number in (1, 2):
        assert client.post(sync, {"start_round": number}).json()["round"] == number
        current += timedelta(minutes=5)
    assert (
        client.post(sync, {"leave_station": first.pk}).json()["station_id"] == second.pk
    )
    client.force_login(coach)
    client.post(arrive, payload)
    assert not second.attempts.filter(arrived_at__isnull=False).exists()
    assert progress.filter(current_station=second).count() == 2


def test_regular_christmas_hunt_rejects_rehearsal_actions(client, coach, sample_event):
    sample_event.event_type = "crush_cache"
    sample_event.max_participants = 8
    sample_event.is_published = False
    sample_event.is_private_invitation = True
    sample_event.invitation_code = "REGULAR-INVITATION"
    sample_event.save()
    sample_event.coaches.add(coach.crushcoach)
    hunt, _ = setup_christmas_hunt(sample_event.pk, coach.crushcoach.pk)
    join = _url("rehearsal_join", sample_event)
    assert client.get(join).status_code == 404
    assert client.post(join, {"code": sample_event.invitation_code}).status_code == 404
    station = hunt.ordered_stations().first()
    response = client.post(
        _url("rehearsal_arrive", sample_event), {"station_id": station.pk}
    )
    assert response.status_code == 404
    assert not station.attempts.exists()
    assert not EventRegistration.objects.filter(event=sample_event).exists()


@pytest.mark.parametrize("reason", ["production", "disabled"])
def test_private_rehearsal_routes_fail_closed(
    client, draft, settings, monkeypatch, reason
):
    if reason == "production":
        monkeypatch.setenv("DJANGO_ENV", "production")
    else:
        settings.CRUSH_CACHE_ENABLED = False
    assert client.post(_url("rehearsal_christmas")).status_code == 404
    join = _url("rehearsal_join", draft)
    assert client.get(join).status_code == 404
    assert client.post(join, {"code": draft.invitation_code}).status_code == 404
    station = draft.cache_hunt.ordered_stations().first()
    response = client.post(_url("rehearsal_arrive", draft), {"station_id": station.pk})
    assert response.status_code == 404
    assert not station.attempts.exists()
    assert not EventRegistration.objects.filter(event=draft).exists()
    assert (
        draft.invitation_code.encode()
        not in client.get(_url("coach_dashboard", draft)).content
    )
