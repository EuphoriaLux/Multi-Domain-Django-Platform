"""The production pilot is a single explicit grant, independent of the broad flag."""

from unittest.mock import AsyncMock

import pytest
from asgiref.sync import async_to_sync
from django.urls import reverse

from crush_lu.consumers import CacheHuntConsumer
from crush_lu.models import EventRegistration, MeetupEvent
from crush_lu.models.crush_cache import CacheHunt
from crush_lu.services.cache_access import production_scope
from crush_lu.tests.test_cache_rehearsal import _make_coach, _make_user
from crush_lu.tests.test_cache_rotations import members, url, walk  # noqa: F401

pytestmark = pytest.mark.django_db


@pytest.fixture
def pilot(walk, monkeypatch, settings):  # noqa: F811
    monkeypatch.setenv("DJANGO_ENV", "production")
    settings.CRUSH_CACHE_ENABLED = False
    settings.IOS_NATIVE_CACHE_ENABLED = False
    CacheHunt.objects.filter(pk=walk.pk).update(production_beta=True)
    MeetupEvent.objects.filter(pk=walk.event_id).update(is_published=False)
    walk.refresh_from_db()
    return walk


def socket_allowed(hunt, user, *, ios=False):
    consumer = CacheHuntConsumer()
    consumer.hunt_id = hunt.pk
    consumer.scope = {"session": {"crush_ios_app": ios}}
    return CacheHuntConsumer.__dict__["_can_join"].func(consumer, user)


def test_azure_without_a_slot_name_is_restricted(monkeypatch, settings):
    monkeypatch.delenv("DJANGO_ENV", raising=False)
    monkeypatch.setenv("WEBSITE_HOSTNAME", "example.azurewebsites.net")
    assert production_scope()
    monkeypatch.setenv("DJANGO_ENV", "staging")
    assert not production_scope()
    settings.DJANGO_ENV = "production"
    assert production_scope()


@pytest.mark.parametrize("reason", ["unassigned", "unpublished", "disabled"])
def test_existing_socket_stops_sending_gps_when_access_ends(pilot, reason, monkeypatch):
    # Keep pytest's transaction open while Channels switches sync/async contexts.
    monkeypatch.setattr("channels.db.close_old_connections", lambda: None)
    MeetupEvent.objects.filter(pk=pilot.event_id).update(is_published=True)
    consumer = CacheHuntConsumer()
    consumer.hunt_id = pilot.pk
    consumer.scope = {"user": pilot.created_by}
    consumer.send_json = AsyncMock()
    consumer.close = AsyncMock()
    position = async_to_sync(consumer.cache_position)
    update = {"data": {"lat": 49.6, "lng": 6.1}}
    position(update)
    consumer.send_json.assert_awaited_once_with({"type": "position", **update})
    consumer.close.assert_not_awaited()

    if reason == "unassigned":
        pilot.event.coaches.clear()
    elif reason == "unpublished":
        MeetupEvent.objects.filter(pk=pilot.event_id).update(is_published=False)
    else:
        CacheHunt.objects.filter(pk=pilot.pk).update(production_beta=False)
    consumer.send_json.reset_mock()
    position(update)
    consumer.send_json.assert_not_awaited()
    consumer.close.assert_awaited_once()


def test_only_assigned_coach_can_preview_unpublished_pilot(pilot, client):
    dashboard = url(pilot, "coach_dashboard")
    state = url(pilot, "coach_state_api")
    detail = reverse("crush_lu:coach_event_detail", args=[pilot.event_id])
    assert dashboard.encode() in client.get(detail).content
    response = client.get(dashboard)
    assert response.status_code == 200 and response.context["cache_read_only"]
    assert client.get(state).status_code == 200
    assert not socket_allowed(pilot, pilot.created_by)
    for action in ("coach_auto_teams", "coach_start", "coach_finish"):
        assert client.post(url(pilot, action)).status_code == 404
    assert not pilot.memberships.exists()
    pilot.refresh_from_db()
    assert pilot.status == "draft"

    client.force_login(_make_coach("anothercoach"))
    assert client.get(dashboard).status_code == client.get(state).status_code == 404
    assert dashboard.encode() not in client.get(detail).content
    client.force_login(pilot.created_by)
    pilot.event.coaches.clear()
    assert client.get(dashboard).status_code == 404


def test_draft_rejects_even_confirmed_members(pilot, client):
    registration = EventRegistration.objects.filter(event=pilot.event).first()
    client.force_login(registration.user)
    for action in ("event_detail", "event_ticket"):
        link = reverse("crush_lu:" + action, args=[pilot.event_id])
        assert client.get(link).status_code == 404
    for action in ("lobby", "state_api", "play", "coach_dashboard", "scanner"):
        assert client.get(url(pilot, action)).status_code == 404
    for action in ("rotation_sync", "position_api", "manual_code"):
        assert client.post(url(pilot, action)).status_code == 404
    assert not socket_allowed(pilot, registration.user)
    registration.refresh_from_db()
    assert not registration.checkin_token


@pytest.mark.parametrize(
    "change",
    [
        {"production_beta": False},
        {"rotation_mode": False},
        {"max_participants": 12},
        {"event_type": "mixer"},
        {"is_cancelled": True},
    ],
)
def test_global_flag_does_not_grant_access(pilot, client, settings, change):
    settings.CRUSH_CACHE_ENABLED = True
    MeetupEvent.objects.filter(pk=pilot.event_id).update(is_published=True)
    if "production_beta" in change or "rotation_mode" in change:
        CacheHunt.objects.filter(pk=pilot.pk).update(**change)
    else:
        MeetupEvent.objects.filter(pk=pilot.event_id).update(**change)
    assert client.get(url(pilot, "coach_dashboard")).status_code == 404
    assert not socket_allowed(pilot, pilot.created_by)
    assert client.post(url(pilot, "coach_auto_teams")).status_code == 404
    assert client.get(reverse("crush_lu:cache_rehearsal")).status_code == 404
    assert client.post(reverse("crush_lu:cache_rehearsal_christmas")).status_code == 404
    token = pilot.stations.first().qr_token
    assert (
        client.get(reverse("crush_lu:cache_qr_scan", args=[token])).status_code == 404
    )
    player = EventRegistration.objects.filter(event=pilot.event).first().user
    client.force_login(player)
    assert client.get(url(pilot, "lobby")).status_code == 404
    ticket = reverse("crush_lu:event_ticket", args=[pilot.event_id])
    assert url(pilot, "lobby").encode() not in client.get(ticket).content


def test_setup_cannot_create_another_hunt(pilot, client, sample_event, settings):
    settings.CRUSH_CACHE_ENABLED = True
    # A coach can still have an eligible event but no pilot grant.
    sample_event.pk = None
    sample_event.save()
    sample_event.coaches.add(pilot.created_by.crushcoach)
    setup = reverse("crush_lu:coach_cache_christmas_setup", args=[sample_event.pk])
    detail = reverse("crush_lu:coach_event_detail", args=[sample_event.pk])
    assert setup.encode() not in client.get(detail).content
    assert client.post(setup).status_code == 404
    assert not CacheHunt.objects.filter(event=sample_event).exists()


def test_publish_opens_only_the_eligible_roster_and_assigned_coach(pilot, client):
    MeetupEvent.objects.filter(pk=pilot.event_id).update(is_published=True)
    dashboard = url(pilot, "coach_dashboard")
    assert not client.get(dashboard).context["cache_read_only"]
    assert socket_allowed(pilot, pilot.created_by)
    ios = {"HTTP_X_CRUSH_CLIENT": "ios-app"}
    assert client.get(dashboard, **ios).status_code == 404
    assert not socket_allowed(pilot, pilot.created_by, ios=True)
    assert client.post(url(pilot, "coach_auto_teams")).status_code == 302
    assert client.post(url(pilot, "coach_start")).status_code == 302
    pilot.refresh_from_db()
    assert pilot.is_live

    member = members(pilot)[0]
    player = member.registration.user
    client.force_login(player)
    assert socket_allowed(pilot, player)
    assert not socket_allowed(pilot, player, ios=True)
    ticket = reverse("crush_lu:event_ticket", args=[pilot.event_id])
    lobby = url(pilot, "lobby")
    assert lobby.encode() in client.get(ticket).content
    assert lobby.encode() not in client.get(ticket, **ios).content
    assert client.get(lobby).status_code == 302
    assert client.get(lobby, **ios).status_code == 404
    assert client.get(dashboard).status_code == 404
    assert client.post(url(pilot, "rotation_sync")).status_code == 200
    EventRegistration.objects.filter(pk=member.registration_id).update(status="pending")
    assert client.get(lobby).status_code == 404
    assert not socket_allowed(pilot, player)
    client.force_login(_make_user("nonplayer"))
    assert client.get(lobby).status_code == 404
