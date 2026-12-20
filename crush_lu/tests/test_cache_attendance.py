"""Coach attendance checks leave event registration and queues untouched."""

import pytest
from django.contrib.auth.models import Group

from crush_lu.models import CrushProfile, EventRegistration
from crush_lu.models.moderation import UserBlock
from crush_lu.services.cache_attendance import (
    applies,
    prepare_start,
    preview,
    valid_split,
)
from crush_lu.services.cache_rotations import assign_teams
from crush_lu.tests.test_cache_balanced_teams import beta  # noqa: F401
from crush_lu.tests.test_cache_rehearsal import _make_user
from crush_lu.tests.test_cache_rotations import walk  # noqa: F401

pytestmark = pytest.mark.django_db


@pytest.fixture
def pilot(beta):  # noqa: F811
    beta.event.eventregistration_set.update(status="confirmed")
    return beta


def _attend(hunt, women, men):
    registrations = hunt.event.eventregistration_set
    for gender, count in (("F", women), ("M", men)):
        ids = list(
            registrations.filter(user__crushprofile__gender=gender)
            .order_by("pk")
            .values_list("pk", flat=True)[:count]
        )
        registrations.filter(pk__in=ids).update(status="attended")


def _seats(hunt):
    return dict(hunt.memberships.values_list("registration_id", "team_id"))


@pytest.mark.parametrize("women,men", [(4, 4), (4, 3), (3, 4), (4, 2), (2, 4), (3, 3)])
def test_allocate_from_check_ins_without_draft_seats(pilot, women, men):
    _attend(pilot, women, men)
    registrations = pilot.event.eventregistration_set
    before = dict(registrations.values_list("pk", "status"))
    plan = preview(pilot)
    assert plan["can_start"] and plan["count"] == women + men
    assert preview(pilot) == plan
    assert not _seats(pilot)
    assert prepare_start(pilot, plan["token"])
    assert _seats(pilot).keys() == {
        pk for pk, status in before.items() if status == "attended"
    }
    assert dict(registrations.values_list("pk", "status")) == before
    genders = [
        list(
            team.members.values_list(
                "registration__user__crushprofile__gender", flat=True
            )
        )
        for team in pilot.teams.order_by("pk")
    ]
    assert [len(team) for team in genders] == plan["team_sizes"]
    assert valid_split(genders)
    for code in ("F", "M"):
        assert abs(genders[0].count(code) - genders[1].count(code)) <= 1


@pytest.mark.parametrize("absent_team,moves", [(0, 1), (1, 0)])
def test_seven_keep_as_many_original_assignments_as_possible(pilot, absent_team, moves):
    assert assign_teams(pilot)
    before = _seats(pilot)
    _attend(pilot, 4, 4)
    absent = pilot.teams.order_by("pk")[absent_team].members.first().registration
    EventRegistration.objects.filter(pk=absent.pk).update(status="confirmed")
    present = pilot.event.eventregistration_set.filter(status="attended").first()
    UserBlock.objects.create(blocker=absent.user, blocked=present.user)
    token = preview(pilot)["token"]
    assert prepare_start(pilot, token)
    after = _seats(pilot)
    assert after.keys() == before.keys() - {absent.pk}
    assert sum(team != before[pk] for pk, team in after.items()) == moves


@pytest.mark.parametrize(
    "change",
    [
        "banned",
        "inactive",
        "blocked",
        "cap",
        "unknown",
        "overbooked",
        "unpublished",
        "cancelled",
        "finished",
    ],
)
def test_start_rechecks_safety_before_modifying_memberships(pilot, change):
    assert assign_teams(pilot)
    _attend(pilot, 3, 3)
    before = _seats(pilot)
    token = preview(pilot)["token"]
    assert token
    a, b = pilot.event.eventregistration_set.filter(
        status="attended", user__crushprofile__gender="F"
    )[:2]
    if change == "banned":
        a.user.groups.add(Group.objects.get_or_create(name="crushlu_banned")[0])
    elif change == "inactive":
        a.user.is_active = False
        a.user.save(update_fields=["is_active"])
    elif change == "blocked":
        UserBlock.objects.create(blocker=a.user, blocked=b.user)
    elif change in ("cap", "unknown"):
        CrushProfile.objects.filter(user=a.user).update(
            gender="M" if change == "cap" else "P"
        )
    elif change == "overbooked":
        extra = _make_user("ninth-holder")
        CrushProfile.objects.create(user=extra, gender="M")
        EventRegistration.objects.create(
            user=extra, event=pilot.event, status="confirmed"
        )
    elif change == "unpublished":
        pilot.event.is_published = False
        assert applies(pilot)
    elif change == "cancelled":
        pilot.event.is_cancelled = True
    else:
        pilot.status = "finished"
    assert not preview(pilot)["can_start"]
    assert not prepare_start(pilot, token)
    assert _seats(pilot) == before


def test_invalid_token_does_not_remove_absent_players(pilot):
    assert assign_teams(pilot)
    _attend(pilot, 3, 3)
    before = _seats(pilot)
    for token in [None, "", 42, preview(pilot)["token"] + "x"]:
        assert not prepare_start(pilot, token)
    assert _seats(pilot) == before


def test_valid_split_rejects_bad_codes_order_and_uneven_genders():
    assert not valid_split([list("FFM"), list("FFMM")])
    assert not valid_split([list("FFM"), list("FMP")])
    assert not valid_split([list("FFF"), list("FMM")])
    assert not valid_split([list("FFMM"), list("FM")])
