"""Confirm and seat the Christmas beta's actual attendees at the coach's start."""

from collections import Counter
from itertools import combinations

from django.core.signing import Signer
from django.db import transaction
from django.db.models import F
from django.utils.crypto import constant_time_compare

from crush_lu.models.crush_cache import CacheTeamMember
from crush_lu.models.events import EventRegistration

# The rotation schedule numbers the seats of the first team first.
_TEAM_SIZES = {6: (3, 3), 7: (4, 3), 8: (4, 4)}


def applies(hunt):
    return bool(
        hunt.production_beta and hunt.rotation_mode and hunt.event.cache_balanced_teams
    )


def valid_split(genders_by_team):
    """For teams of three or four, this cap splits each gender within one."""
    sizes = tuple(len(team) for team in genders_by_team)
    return sizes in _TEAM_SIZES.values() and all(
        1 <= team.count("F") <= 2
        and 1 <= team.count("M") <= 2
        and team.count("F") + team.count("M") == len(team)
        for team in genders_by_team
    )


def _allocation(attending, teams, seated):
    """Try at most 70 splits. Keep as many players as possible on their team."""
    count = len(attending)
    first, second = teams
    best, fewest_moves = None, count + 1
    for left in combinations(attending, _TEAM_SIZES[count][0]):
        groups = [
            [attending[pk] for pk in left],
            [gender for pk, gender in attending.items() if pk not in left],
        ]
        if not valid_split(groups):
            continue
        proposed = {pk: first if pk in left else second for pk in attending}
        moves = sum(
            pk in seated and seated[pk] != team for pk, team in proposed.items()
        )
        if not moves:
            return proposed
        # A full group has no absences to compensate for. Never silently
        # override unsafe manual seating when all eight people are here.
        if count < 8 and moves < fewest_moves:
            best, fewest_moves = proposed, moves
    return best


def _snapshot(hunt, *, lock=False):
    from .cache_rotations import PLAYING, _compatible

    registrations = (
        EventRegistration.objects.filter(event_id=hunt.event_id, status__in=PLAYING)
        .annotate(gender=F("user__crushprofile__gender"), active=F("user__is_active"))
        .order_by("pk")
    )
    if lock:
        # The profile is a nullable join. PostgreSQL must lock only registrations.
        registrations = registrations.select_for_update(of=("self",))
    holders = list(
        registrations.values_list(
            "pk", "user_id", "status", "gender", "active", named=True
        )
    )
    present = [row for row in holders if row.status == "attended"]
    count = len(present)
    result = {
        "count": count,
        "can_start": False,
        "token": "",
        "team_sizes": list(_TEAM_SIZES.get(count, (0, 0))),
        "rounds": {6: 5, 7: 7, 8: 7}.get(count, 0),
    }
    genders = Counter(row.gender for row in holders)
    if (
        not applies(hunt)
        or not hunt.event.is_published
        or hunt.event.is_cancelled
        or hunt.status != "draft"
        or hunt.allow_self_join
        or hunt.team_size_max != 4
        or count not in _TEAM_SIZES
        or len(holders) > 8
        or len({row.user_id for row in holders}) != len(holders)
        or set(genders) != {"F", "M"}
        or max(genders.values()) > 4
        or any(not row.active for row in present)
        or EventRegistration.objects.filter(
            pk__in=[row.pk for row in present], user__groups__name="crushlu_banned"
        ).exists()
        or not _compatible([row.user_id for row in present], size=count)
    ):
        return result, None

    teams = list(hunt.teams.order_by("pk").values_list("pk", flat=True))
    if len(teams) != 2:
        return result, None
    memberships = hunt.memberships.order_by("pk")
    if lock:
        memberships = memberships.select_for_update(of=("self",))
    seated = {}
    for reg_id, team_id, event_id in memberships.values_list(
        "registration_id", "team_id", "registration__event_id"
    ):
        if event_id != hunt.event_id or team_id not in teams:
            return result, None
        seated[reg_id] = team_id
    plan = _allocation({row.pk: row.gender for row in present}, teams, seated)
    if plan:
        # The form discloses neither attendee IDs nor genders. A same-count
        # substitution must invalidate the coach's previous confirmation.
        roster = ",".join(
            f"{row.pk}/{row.user_id}/{row.gender}/{plan[row.pk]}" for row in present
        )
        signature = Signer(salt=__name__).signature(
            f"{hunt.pk}:{hunt.event_id}:{roster}"
        )
        result.update(can_start=True, token=signature)
    return result, plan


def preview(hunt):
    """Read-only roster summary for the coach's start confirmation."""
    summary, plan = _snapshot(hunt)
    return {**summary, "assignments": plan or {}}


@transaction.atomic
def prepare_start(hunt, token):
    """Caller holds event and hunt locks until the live roster is frozen."""
    if not isinstance(token, str) or not token:
        return False
    summary, plan = _snapshot(hunt, lock=True)
    if not plan or not constant_time_compare(token, summary["token"]):
        return False

    # Release only absent players' draft memberships, never their registration.
    hunt.memberships.exclude(registration_id__in=plan).delete()
    current = {row.registration_id: row for row in hunt.memberships.all()}
    moves, additions = [], []
    for reg_id, team_id in plan.items():
        member = current.get(reg_id)
        if member is None:
            additions.append(
                CacheTeamMember(hunt=hunt, team_id=team_id, registration_id=reg_id)
            )
        elif member.team_id != team_id:
            member.team_id = team_id
            moves.append(member)
    if moves:
        CacheTeamMember.objects.bulk_update(moves, ["team"])
    if additions:
        CacheTeamMember.objects.bulk_create(additions)
    return True
