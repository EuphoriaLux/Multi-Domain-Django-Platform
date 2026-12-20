"""One shared clock per market, independent of workers, sockets and phone clocks."""

from collections import Counter
from datetime import timedelta

from django.db import transaction
from django.utils.timezone import now
from django.utils.translation import gettext as _

from crush_lu.models.crush_cache import (
    CacheHunt,
    CacheStationAttempt,
    CacheTeamMember,
    CacheTeamProgress,
)
from crush_lu.models.events import EventRegistration
from crush_lu.models.moderation import UserBlock
from .cache_christmas import MARKETS, round_content, station_hint

ROUND_SECONDS = 300
CHANGE_SECONDS = 60
SEATS = "ABCDEFGH"
ROUNDS = (
    ("AB", "CD", "EF", "GH"),
    ("AC", "BD", "EG", "FH"),
    ("AD", "BC", "EH", "FG"),
    ("AE", "BF", "CG", "DH"),
    ("AF", "BG", "CH", "DE"),
    ("AG", "BH", "CE", "DF"),
    ("AH", "BE", "CF", "DG"),
)
BY_MARKET = tuple(market[-1] for market in MARKETS)
PLAYING = ("confirmed", "attended")
TEAM_QUOTAS = {"F": 2, "M": 2}


def partner_for(number, seat):
    pair = next(pair for pair in ROUNDS[number - 1] if seat in pair)
    return pair.replace(seat, "")


def _compatible(ids):
    # Every person will meet every other person. Don't disclose who blocked whom.
    return (
        len(ids) == len(set(ids)) == 8
        and not UserBlock.objects.filter(
            blocker_id__in=ids, blocked_id__in=ids
        ).exists()
    )


def roster(hunt):
    """Use stable ordering and bind slots to memberships, not names or phones."""
    if hunt.allow_self_join or hunt.team_size_max != 4:
        return []
    teams = list(hunt.teams.order_by("pk").values_list("pk", flat=True))
    if len(teams) != 2:
        return []
    balanced = hunt.event.cache_balanced_teams
    fields = ("team_id", "pk", "registration_id", "registration__user_id")
    if balanced:
        fields += ("registration__user__crushprofile__gender",)
    rows = list(
        hunt.memberships.filter(
            registration__event_id=hunt.event_id,
            registration__status__in=PLAYING,
            registration__user__is_active=True,
        )
        .exclude(registration__user__groups__name="crushlu_banned")
        .order_by("team_id", "pk")
        .values_list(*fields)
    )
    if [row[0] for row in rows] != [teams[0]] * 4 + [teams[1]] * 4:
        return []
    if balanced and any(
        Counter(row[4] for row in rows[start : start + 4]) != TEAM_QUOTAS
        for start in (0, 4)
    ):
        return []
    if not _compatible([row[3] for row in rows]):
        return []
    # Gender is only used for validation. Never persist it in rotation_roster.
    return [list(row[:4]) for row in rows]


def readiness(hunt, stations):
    return [
        {
            "label": _("Market route"),
            "detail": _("Four GPS stops with 2, 2, 2 and 1 challenges."),
            "ok": [s.order for s in stations] == [1, 2, 3, 4]
            and all(
                s.unlock_mode == "gps" and len(s.challenges.all()) == len(numbers)
                for s, numbers in zip(stations, BY_MARKET)
            ),
            "blocking": True,
        },
        {
            "label": _("Rotation teams"),
            "detail": (
                _("Each team needs two women and two men.")
                if hunt.event.cache_balanced_teams
                else _("Two coach-assigned teams of four eligible players.")
            ),
            "ok": bool(roster(hunt)),
            "blocking": True,
        },
    ]


@transaction.atomic
def assign_teams(hunt):
    """Coach-triggered placement. Never reshuffle an existing eligible player."""
    hunt = CacheHunt.objects.select_for_update().get(pk=hunt.pk)
    return _assign_locked(hunt)


@transaction.atomic
def reconcile_balanced_teams(event_id):
    """Bring the published beta's draft teams up to date after a roster change."""
    hunt = (
        CacheHunt.objects.select_for_update()
        .filter(event_id=event_id, production_beta=True, status="draft")
        .first()
    )
    if not hunt or not hunt.event.is_published or not hunt.event.cache_balanced_teams:
        return False
    return _assign_locked(hunt)


def _assign_locked(hunt):
    if (
        not hunt.rotation_mode
        or hunt.status != "draft"
        or hunt.event.is_cancelled
        or (hunt.production_beta and not hunt.event.is_published)
    ):
        return False
    teams = list(hunt.teams.order_by("pk"))
    if len(teams) != 2 or hunt.team_size_max != 4 or hunt.allow_self_join:
        return False
    eligible = EventRegistration.objects.filter(
        event_id=hunt.event_id, status__in=PLAYING, user__is_active=True
    ).exclude(user__groups__name="crushlu_banned")
    if hunt.event.cache_balanced_teams:
        return _fill_balanced_teams(hunt, teams, eligible)
    if hunt.memberships.exists():
        return False
    checked_in = eligible.filter(status="attended")
    pool = checked_in if checked_in.count() >= 8 else eligible
    players = list(pool.order_by("?")[:9])
    if not _compatible([player.user_id for player in players]):
        return False
    CacheTeamMember.objects.bulk_create(
        [
            CacheTeamMember(hunt=hunt, team=teams[i // 4], registration=player)
            for i, player in enumerate(players)
        ]
    )
    return True


def _fill_balanced_teams(hunt, teams, eligible):
    """Only add seats for a complete group. Preserve valid draft assignments."""
    players = list(
        eligible.order_by("?").values_list(
            "pk", "user_id", "user__crushprofile__gender"
        )[:9]
    )
    if len(players) > 8:
        # A truncated query must never evict someone from an overbooked event.
        return False
    # Preserve the random draw order within each pool. The remaining players
    # keep their team when someone cancels and a replacement takes that seat.
    by_registration = {reg_id: gender for reg_id, _, gender in players}
    seated = dict(hunt.memberships.values_list("registration_id", "team_id"))
    stale = seated.keys() - by_registration.keys()
    if stale:
        hunt.memberships.filter(registration_id__in=stale).delete()
    if not _compatible([user_id for _, user_id, _ in players]):
        return False

    slots = {
        gender: [team.pk for team in teams for _ in range(count)]
        for gender, count in TEAM_QUOTAS.items()
    }
    for reg_id, gender in by_registration.items():
        if gender not in slots:
            return False
        if reg_id in seated:
            if seated[reg_id] not in slots[gender]:
                return False
            slots[gender].remove(seated[reg_id])

    additions = []
    for reg_id, gender in by_registration.items():
        if reg_id in seated:
            continue
        if not slots[gender]:
            return False
        additions.append(
            CacheTeamMember(
                hunt=hunt, team_id=slots[gender].pop(), registration_id=reg_id
            )
        )
    if additions:
        CacheTeamMember.objects.bulk_create(additions)
    return True


def _ms(timestamp):
    return int(timestamp.timestamp() * 1000)


def _phase(start, timestamp, numbers):
    """Deadlines are anchored to the last team arrival, never to a poll."""
    cursor = start
    for number in numbers:
        if timestamp < cursor:
            return "change", number, cursor
        deadline = cursor + timedelta(seconds=ROUND_SECONDS)
        if timestamp < deadline:
            return "round", number, deadline
        cursor = deadline + timedelta(seconds=CHANGE_SECONDS)
    return "complete", numbers[-1], deadline


def _advance(progress, station, target, timestamp):
    team_ids = [p.team_id for p in progress]
    CacheStationAttempt.objects.filter(
        team_id__in=team_ids, station=station, completed_at__isnull=True
    ).update(completed_at=timestamp)
    CacheTeamProgress.objects.filter(team_id__in=team_ids).update(
        current_station=target,
        is_finished=target is None,
        finished_at=None if target else timestamp,
    )


def coach_snapshot(hunt):
    """Read the same deadlines as the phones without advancing anyone via GET."""
    blocked = {"phase": "blocked"}
    if (
        not hunt.rotation_roster
        or hunt.event.is_cancelled
        or roster(hunt) != hunt.rotation_roster
    ):
        return blocked
    stations = list(
        CacheTeamProgress.objects.filter(
            team__hunt=hunt, is_finished=False
        ).values_list("current_station__order", "current_station_id")
    )
    if (
        len(stations) != 2
        or stations[0] != stations[1]
        or stations[0][0] not in range(1, 5)
    ):
        return blocked
    order, station_id = stations[0]
    arrivals = list(
        CacheStationAttempt.objects.filter(
            team__hunt=hunt,
            station__hunt=hunt,
            station__order=order,
            arrived_at__isnull=False,
        ).values_list("arrived_at", flat=True)
    )
    if len(arrivals) < 2:
        return {
            "phase": "navigate",
            "arrived_teams": len(arrivals),
            "station_id": station_id,
        }
    timestamp = now()
    phase, number, deadline = _phase(max(arrivals), timestamp, BY_MARKET[order - 1])
    if phase == "complete":
        return (
            {"phase": "finale"}
            if order == 4
            else {"phase": "navigate", "arrived_teams": 0}
        )
    return {
        "phase": phase,
        "round": number,
        "pairs": ROUNDS[number - 1],
        "title": round_content(number)["title"],
        "remaining_ms": _ms(deadline) - _ms(timestamp),
    }


@transaction.atomic
def synchronize(hunt, member, answer=None):
    """POST-only. Serialize the two shared progress writes across all workers.

    The clock keeps running offline. Crossing a market boundary advances both
    teams atomically, then waits for fresh location fixes for the new market.
    Only the requesting player's current partner is ever returned.
    """
    hunt = CacheHunt.objects.select_for_update().get(pk=hunt.pk)
    timestamp = now()
    data = {
        "ok": True,
        "phase": "blocked",
        "server_ms": _ms(timestamp),
        "ends_ms": None,
        "partner": None,
        "challenge": None,
        "round": None,
        "seat": "",
        "solved": False,
        "arrived_teams": 0,
        "clue": "",
    }
    if not hunt.rotation_mode or hunt.status == "draft" or hunt.event.is_cancelled:
        return data
    if hunt.status == "finished":
        data.update(
            phase="finished",
            solved=CacheTeamProgress.objects.filter(
                team__hunt=hunt, is_finished=True
            ).count()
            == 2,
        )
        return data
    seats = roster(hunt)
    if not seats or seats != hunt.rotation_roster:
        return data
    seat_key = [
        member.team_id,
        member.pk,
        member.registration_id,
        member.registration.user_id,
    ]
    if seat_key not in seats:
        return data
    seat = SEATS[seats.index(seat_key)]
    team_ids = [seats[0][0], seats[4][0]]
    progress = list(
        CacheTeamProgress.objects.select_for_update()
        .filter(team_id__in=team_ids, is_finished=False)
        .order_by("team_id")
    )
    stations = list(hunt.stations.order_by("order"))
    if (
        len(progress) != 2
        or progress[0].current_station_id != progress[1].current_station_id
        or [s.order for s in stations] != [1, 2, 3, 4]
        or any(s.unlock_mode != "gps" for s in stations)
    ):
        return data
    station = next(
        (s for s in stations if s.pk == progress[0].current_station_id), None
    )
    if not station:
        return data
    arrivals = dict(
        CacheStationAttempt.objects.filter(
            station=station, team_id__in=team_ids, arrived_at__isnull=False
        ).values_list("team_id", "arrived_at")
    )
    data.update(
        seat=seat,
        station=station.order,
        station_name=station.name,
        station_id=station.pk,
        hint=station.intro_text or station_hint(station.order),
        arrived_teams=len(arrivals),
    )
    if len(arrivals) < 2:
        data["phase"] = "waiting" if member.team_id in arrivals else "navigate"
        return data

    phase, number, deadline = _phase(
        max(arrivals.values()), timestamp, BY_MARKET[station.order - 1]
    )
    if phase != "complete":
        other = partner_for(number, seat)
        other_id, other_user = seats[SEATS.index(other)][2:]
        first_name = (
            EventRegistration.objects.filter(
                pk=other_id,
                user_id=other_user,
                event_id=hunt.event_id,
                status__in=PLAYING,
            )
            .values_list("user__first_name", flat=True)
            .first()
        )
        if first_name is None:
            return data
        data.update(
            phase=phase,
            round=number,
            ends_ms=_ms(deadline),
            partner={"seat": other, "name": first_name.strip() or _("Attendee")},
            challenge=round_content(number) if phase == "round" else None,
        )
        return data

    if station.order < 4:
        target = stations[station.order]
        _advance(progress, station, target, deadline)
        data.update(
            just_advanced=True,
            phase="navigate",
            station=target.order,
            station_id=target.pk,
            station_name=target.name,
            hint=target.intro_text or station_hint(target.order),
            arrived_teams=0,
        )
        return data

    data.update(
        phase="finale",
        clue=(
            _("I travel from face to face without taking a single step.")
            if member.team_id == team_ids[0]
            else _("People often say cheese to bring me out in a photo.")
        ),
    )
    if answer is None:
        return data
    if answer.strip().casefold() not in {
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
    }:
        data["incorrect"] = True
        return data
    _advance(progress, station, None, timestamp)
    hunt.status = "finished"
    hunt.finished_at = timestamp
    hunt.rotation_roster = None
    hunt.save(update_fields=["status", "finished_at", "updated_at", "rotation_roster"])
    data.update(phase="finished", solved=True, clue="", just_finished=True)
    return data
