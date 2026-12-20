"""Staff changes must preserve both fixed pools in an eight-person walk."""

import pytest
from django.db.models import QuerySet

from crush_lu.models import CrushProfile, EventRegistration, MeetupEvent
from crush_lu.services.registration_confirmation import confirm_registrations
from crush_lu.tests.test_checkin_door_actions import (
    _make_attendee,
    _make_coach,
    _make_event,
    _promote_url,
)

pytestmark = [pytest.mark.django_db, pytest.mark.urls("azureproject.urls_crush")]


@pytest.fixture
def walk(client):
    coach = _make_coach()
    client.force_login(coach.user)
    event = _make_event(starts_in_minutes=60)
    event.event_type = "crush_cache"
    event.max_participants = 8
    event.max_participants_f = event.max_participants_m = 4
    event.max_participants_nb = 0
    event.profile_requirement = "approved"
    event.save()
    event.coaches.add(coach)
    return event


def _register(event, name, gender="F", status="waitlist"):
    user = _make_attendee(f"{name}@example.com")
    CrushProfile.objects.filter(user=user).update(
        gender=gender, verification_status="verified"
    )
    return EventRegistration.objects.create(event=event, user=user, status=status)


def test_door_respects_each_pool_and_event_lock_order(client, walk, monkeypatch):
    for i in range(4):
        _register(walk, f"seated{i}", status="confirmed")
    woman = _register(walk, "first-woman")
    man = _register(walk, "first-man", gender="M")

    # SQLite does not take row locks. Check the actual ORM order used on Postgres.
    locked = []
    fetch = QuerySet._fetch_all

    def record(qs):
        if qs.query.select_for_update and qs.model in (MeetupEvent, EventRegistration):
            locked.append(qs.model)
        return fetch(qs)

    monkeypatch.setattr(QuerySet, "_fetch_all", record)
    assert client.post(_promote_url(walk, woman)).status_code == 409
    assert locked.index(MeetupEvent) < locked.index(EventRegistration)
    woman.refresh_from_db()
    assert woman.status == "waitlist" and woman.checked_in_at is None
    assert client.post(_promote_url(walk, man)).status_code == 200
    man.refresh_from_db()
    assert man.status == "attended"


@pytest.mark.parametrize("reason", ["draft", "unverified", "unknown", "zero_pool"])
def test_door_rechecks_current_eligibility(client, walk, reason):
    row = _register(walk, "walk-up")
    profile = CrushProfile.objects.filter(user=row.user)
    if reason == "draft":
        MeetupEvent.objects.filter(pk=walk.pk).update(is_published=False)
    elif reason == "unverified":
        profile.update(verification_status="pending")
    else:
        profile.update(gender="NB" if reason == "zero_pool" else "")
    assert client.post(_promote_url(walk, row)).status_code == 409
    row.refresh_from_db()
    assert row.status == "waitlist" and row.checked_in_at is None


@pytest.mark.parametrize("status", ["waitlist", "cancelled", "no_show"])
def test_bulk_confirm_cannot_bypass_balanced_waitlists(walk, status):
    waiting = _register(walk, "waiting", status=status)
    ordinary = _register(_make_event(), "ordinary")
    selected = EventRegistration.objects.filter(pk__in=[ordinary.pk, waiting.pk])
    result = confirm_registrations(selected)
    assert result.entries[0][0] == "error"
    waiting.refresh_from_db()
    ordinary.refresh_from_db()
    assert waiting.status == status
    assert ordinary.status == "waitlist"


def test_uncapped_cache_keeps_existing_bulk_action(walk):
    walk.max_participants_f = walk.max_participants_m = walk.max_participants_nb = None
    walk.save()
    waiting = _register(walk, "ordinary")
    confirm_registrations(EventRegistration.objects.filter(pk=waiting.pk))
    waiting.refresh_from_db()
    assert waiting.status == "confirmed"
