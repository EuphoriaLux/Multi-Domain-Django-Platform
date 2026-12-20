"""Two balanced Christmas teams, drafted once and reconciled on seat changes."""

from collections import Counter

import pytest

from crush_lu.models import CrushProfile, EventRegistration
from crush_lu.models.moderation import UserBlock
from crush_lu.services.cache_attendance import preview
from crush_lu.services.cache_rotations import (
    assign_teams,
    reconcile_balanced_teams,
    roster,
)
from crush_lu.tests.test_cache_rehearsal import _make_user
from crush_lu.tests.test_cache_rotations import url, walk  # noqa: F401

pytestmark = pytest.mark.django_db


@pytest.fixture
def beta(walk):  # noqa: F811
    event = walk.event
    event.max_participants_f = event.max_participants_m = 4
    event.max_participants_nb = 0
    event.registration_fee = 0
    event.save()
    walk.production_beta = True
    walk.save(update_fields=["production_beta"])
    for reg, gender in zip(
        event.eventregistration_set.order_by("pk"), "FFFFMMMM", strict=True
    ):
        CrushProfile.objects.create(user_id=reg.user_id, gender=gender)
    return walk


def _check_balance(hunt):
    assert len(roster(hunt)) == 8
    for team in hunt.teams.all():
        genders = team.members.values_list(
            "registration__user__crushprofile__gender", flat=True
        )
        assert Counter(genders) == {"F": 2, "M": 2}


def _seats(hunt):
    return dict(hunt.memberships.values_list("registration_id", "team_id"))


def _start_checked_in(hunt, client):
    hunt.event.eventregistration_set.filter(status="confirmed").update(
        status="attended"
    )
    client.post(url(hunt, "coach_start"), {"attendance_token": preview(hunt)["token"]})


def test_auto_and_coach_placement_do_not_reshuffle(beta, client):
    assert reconcile_balanced_teams(beta.event_id)
    _check_balance(beta)
    first = roster(beta)
    assert all(len(row) == 4 and all(isinstance(v, int) for v in row) for row in first)
    assert reconcile_balanced_teams(beta.event_id)
    assert assign_teams(beta)
    assert roster(beta) == first
    _start_checked_in(beta, client)
    beta.refresh_from_db()
    assert beta.is_live and beta.rotation_roster == first


def test_start_recovers_a_missed_assignment_without_waiting_for_a_signal(beta, client):
    assert not beta.memberships.exists()
    _start_checked_in(beta, client)
    beta.refresh_from_db()
    assert beta.is_live and beta.rotation_roster == roster(beta)
    _check_balance(beta)


def test_start_refuses_an_extra_confirmation_even_with_eight_valid_seats(beta, client):
    assert reconcile_balanced_teams(beta.event_id)
    before = roster(beta)
    extra = _make_user("ninth-confirmation")
    CrushProfile.objects.create(user=extra, gender="F")
    EventRegistration.objects.create(event=beta.event, user=extra, status="confirmed")
    _start_checked_in(beta, client)
    beta.refresh_from_db()
    assert beta.status == "draft" and beta.rotation_roster is None
    assert roster(beta) == before


@pytest.mark.parametrize("gender", ["F", "M"])
def test_only_the_replaced_registration_changes_team_membership(beta, gender):
    candidate = _make_user("waiting")
    CrushProfile.objects.create(user=candidate, gender=gender)
    waiting = EventRegistration.objects.create(
        user=candidate, event=beta.event, status="waitlist"
    )
    assert reconcile_balanced_teams(beta.event_id)
    original = _seats(beta)
    assert waiting.pk not in original

    leaving = beta.event.eventregistration_set.filter(
        status="confirmed", user__crushprofile__gender=gender
    ).first()
    vacancy = original.pop(leaving.pk)
    EventRegistration.objects.filter(pk=leaving.pk).update(status="cancelled")
    assert not reconcile_balanced_teams(beta.event_id)
    assert _seats(beta) == original
    assert not roster(beta)

    EventRegistration.objects.filter(pk=waiting.pk).update(status="confirmed")
    assert reconcile_balanced_teams(beta.event_id)
    assert _seats(beta) == {**original, waiting.pk: vacancy}
    _check_balance(beta)


@pytest.mark.parametrize(
    "reason", ["missing", "unknown", "wrong_count", "waitlist", "blocked", "extra"]
)
def test_incomplete_or_incompatible_pool_gets_no_partial_allocation(beta, reason):
    a, b = list(
        beta.event.eventregistration_set.filter(user__crushprofile__gender="F")[:2]
    )
    if reason == "missing":
        CrushProfile.objects.filter(user_id=a.user_id).delete()
    elif reason == "unknown":
        CrushProfile.objects.filter(user_id=a.user_id).update(gender="P")
    elif reason == "wrong_count":
        CrushProfile.objects.filter(user_id=a.user_id).update(gender="M")
    elif reason == "waitlist":
        EventRegistration.objects.filter(pk=a.pk).update(status="waitlist")
    elif reason == "blocked":
        UserBlock.objects.create(blocker=a.user, blocked=b.user)
    else:
        extra = _make_user("overbooked")
        CrushProfile.objects.create(user=extra, gender="M")
        EventRegistration.objects.create(
            event=beta.event, user=extra, status="confirmed"
        )
    assert not reconcile_balanced_teams(beta.event_id)
    assert not assign_teams(beta)
    assert not beta.memberships.exists()


@pytest.mark.parametrize(
    "reason", ["unpublished", "cancelled", "other_hunt", "no_cap", "live", "finished"]
)
def test_auto_placement_respects_pilot_boundaries(beta, reason):
    if reason == "unpublished":
        beta.event.is_published = False
    elif reason == "cancelled":
        beta.event.is_cancelled = True
    elif reason == "other_hunt":
        beta.production_beta = False
    elif reason == "no_cap":
        beta.event.max_participants_nb = None
    else:
        beta.status = reason
    beta.event.save()
    beta.save()
    assert not reconcile_balanced_teams(beta.event_id)
    assert not beta.memberships.exists()


def test_manual_seating_cannot_bypass_balance_at_start(beta, client):
    assert assign_teams(beta)
    left, right = beta.teams.order_by("pk")
    a = left.members.filter(registration__user__crushprofile__gender="F").first()
    b = right.members.filter(registration__user__crushprofile__gender="M").first()
    left.members.filter(pk=a.pk).update(team=right)
    right.members.filter(pk=b.pk).update(team=left)
    assert not roster(beta)
    assert not reconcile_balanced_teams(beta.event_id)
    _start_checked_in(beta, client)
    beta.refresh_from_db()
    assert beta.status == "draft" and beta.rotation_roster is None


def test_live_cancellation_preserves_frozen_membership_and_stops_play(beta, client):
    assert reconcile_balanced_teams(beta.event_id)
    _start_checked_in(beta, client)
    beta.refresh_from_db()
    assert beta.is_live
    original = _seats(beta)
    EventRegistration.objects.filter(pk=next(iter(original))).update(status="cancelled")
    assert not reconcile_balanced_teams(beta.event_id)
    assert _seats(beta) == original
    assert not roster(beta)
