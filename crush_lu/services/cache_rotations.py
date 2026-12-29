"""One shared round for the whole group, started by a tap and timed by the server.

Five minutes run from the tap that started a round. Nothing else happens by
itself: the group decides when the next round starts and when it walks on, so
the game can never be ahead of the people playing it.
"""

from collections import Counter
from dataclasses import dataclass
from datetime import timedelta

from django.db import transaction
from django.utils.timezone import now
from django.utils.translation import gettext as _

from crush_lu.models.crush_cache import (
    CacheHunt,
    CacheStation,
    CacheStationAttempt,
    CacheTeamMember,
    CacheTeamProgress,
)
from crush_lu.models.events import EventRegistration
from crush_lu.models.moderation import UserBlock
from . import cache_attendance
from .cache_christmas import MARKETS, round_content, solo_content, station_hint

ROUND_SECONDS = 300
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
# With six players the teams walk together from the first market. With
# seven, the person who would have met H gets the solo card once.
SIX_ROUNDS = (
    ("AB", "CD", "EF"),
    ("AC", "BE", "DF"),
    ("AD", "BF", "CE"),
    ("AE", "BD", "CF"),
    ("AF", "BC", "DE"),
)
SIX_BY_MARKET = ((1, 2), (3,), (4,), (5,))
SIX_CARDS = (1, 2, 3, 5, 7)
PLAYING = ("confirmed", "attended")
TEAM_QUOTAS = {"F": 2, "M": 2}


def _round(number, size):
    pairs = (SIX_ROUNDS if size == 6 else ROUNDS)[number - 1]
    if size == 7:
        solo = next(pair.replace("H", "") for pair in pairs if "H" in pair)
        return tuple(pair for pair in pairs if "H" not in pair), solo
    return pairs, None


def partner_for(number, seat, size=8):
    pairs, solo = _round(number, size)
    if seat == solo:
        return None
    return next(pair.replace(seat, "") for pair in pairs if seat in pair)


def _card(number, size):
    return round_content(SIX_CARDS[number - 1] if size == 6 else number)


def _hint(station, size):
    if size < 8:
        return station_hint(station.order, size)
    return station.intro_text or station_hint(station.order)


def _compatible(ids, size=8):
    # Every person will meet every other person. Don't disclose who blocked whom.
    return (
        size in (6, 7, 8)
        and len(ids) == len(set(ids)) == size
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
    active_plan = cache_attendance.applies(hunt) and hunt.status == "live"
    fields = ("team_id", "pk", "registration_id", "registration__user_id")
    if balanced:
        fields += ("registration__user__crushprofile__gender",)
    rows = list(
        hunt.memberships.filter(
            registration__event_id=hunt.event_id,
            registration__status__in=("attended",) if active_plan else PLAYING,
            registration__user__is_active=True,
        )
        .exclude(registration__user__groups__name="crushlu_banned")
        .order_by("team_id", "pk")
        .values_list(*fields)
    )
    if active_plan:
        groups = [[row[4] for row in rows if row[0] == team] for team in teams]
        if sum(map(len, groups)) != len(rows) or not cache_attendance.valid_split(
            groups
        ):
            return []
    else:
        if [row[0] for row in rows] != [teams[0]] * 4 + [teams[1]] * 4:
            return []
        if balanced and any(
            Counter(row[4] for row in rows[start : start + 4]) != TEAM_QUOTAS
            for start in (0, 4)
        ):
            return []
    if not _compatible([row[3] for row in rows], size=len(rows)):
        return []
    # Gender is only used for validation. Never persist it in rotation_roster.
    seats = [list(row[:4]) for row in rows]
    # A smaller group is a choice at launch only. A later cancellation
    # cannot silently turn eight players into a new seven-player game.
    if (
        active_plan
        and hunt.rotation_roster is not None
        and seats != hunt.rotation_roster
    ):
        return []
    return seats


def readiness(hunt, stations, plan=None):
    if plan is not None:
        detail = _("%(count)d checked in. Start with 6, 7 or 8 players.") % plan
        ready = plan["can_start"]
    else:
        detail = (
            _("Each team needs two women and two men.")
            if hunt.event.cache_balanced_teams
            else _("Two coach-assigned teams of four eligible players.")
        )
        ready = bool(roster(hunt))
    return [
        {
            "label": _("Market route"),
            "detail": (
                _("Four GPS stops with five or seven rounds, depending on attendance.")
                if plan is not None
                else _("Four GPS stops with 2, 2, 2 and 1 challenges.")
            ),
            "ok": [s.order for s in stations] == [1, 2, 3, 4]
            and all(
                s.unlock_mode == "gps" and len(s.challenges.all()) == len(numbers)
                for s, numbers in zip(stations, BY_MARKET)
            ),
            "blocking": True,
        },
        {
            "label": _("Rotation teams"),
            "detail": detail,
            "ok": ready,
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


@dataclass
class _Standing:
    """Where the whole group is. Both teams are always on the same leg."""

    seats: list
    progress: list
    stations: list
    station: CacheStation
    arrivals: dict

    @property
    def size(self):
        return len(self.seats)

    @property
    def markets(self):
        return SIX_BY_MARKET if self.size == 6 else BY_MARKET

    @property
    def next_station(self):
        """The market after this one, None at the last."""
        return next((s for s in self.stations if s.order > self.station.order), None)


def _standing(hunt, *, lock=False):
    """None when the coach has to sort something out first."""
    if (
        not hunt.rotation_roster
        or hunt.event.is_cancelled
        or roster(hunt) != hunt.rotation_roster
    ):
        return None
    seats = hunt.rotation_roster
    team_ids = [seats[0][0], seats[-1][0]]
    progress = CacheTeamProgress.objects.filter(
        team_id__in=team_ids, is_finished=False
    ).order_by("team_id")
    progress = list(progress.select_for_update() if lock else progress)
    stations = list(hunt.stations.order_by("order"))
    if (
        len(progress) != 2
        or progress[0].current_station_id != progress[1].current_station_id
        or [s.order for s in stations] != [1, 2, 3, 4]
        or any(s.unlock_mode != "gps" for s in stations)
    ):
        return None
    station = next(
        (s for s in stations if s.pk == progress[0].current_station_id), None
    )
    if not station:
        return None
    arrivals = dict(
        CacheStationAttempt.objects.filter(
            station=station, team_id__in=team_ids, arrived_at__isnull=False
        ).values_list("team_id", "arrived_at")
    )
    return _Standing(seats, progress, stations, station, arrivals)


def _phase(hunt, standing, timestamp):
    """``(phase, round, deadline)`` once both teams are at a market.

    Only ``round`` has a deadline. ``change`` waits for a tap to start the round
    it names, ``leave`` for a tap to walk to the next market.
    """
    numbers = standing.markets[standing.station.order - 1]
    number = hunt.rotation_round
    if number not in numbers:
        return "change", numbers[0], None
    deadline = hunt.rotation_round_started_at + timedelta(seconds=ROUND_SECONDS)
    if timestamp < deadline:
        return "round", number, deadline
    if number != numbers[-1]:
        return "change", number + 1, None
    return ("leave" if standing.next_station else "finale"), None, None


def _advance(standing, target, timestamp):
    team_ids = [p.team_id for p in standing.progress]
    CacheStationAttempt.objects.filter(
        team_id__in=team_ids, station=standing.station, completed_at__isnull=True
    ).update(completed_at=timestamp)
    CacheTeamProgress.objects.filter(team_id__in=team_ids).update(
        current_station=target,
        is_finished=target is None,
        finished_at=None if target else timestamp,
    )


def coach_snapshot(hunt):
    """What the phones see, for the coach. A GET never moves anyone."""
    standing = _standing(hunt)
    if standing is None:
        return {"phase": "blocked"}
    if len(standing.arrivals) < 2:
        return {
            "phase": "navigate",
            "arrived_teams": len(standing.arrivals),
            "station_id": standing.station.pk,
        }
    timestamp = now()
    phase, number, deadline = _phase(hunt, standing, timestamp)
    if phase == "finale":
        return {"phase": phase}
    if phase == "leave":
        return {"phase": phase, "station_id": standing.station.pk}
    pairs, solo = _round(number, standing.size)
    return {
        "phase": phase,
        "round": number,
        "player_count": standing.size,
        "total_rounds": standing.markets[-1][-1],
        "pairs": pairs,
        "solo": solo,
        "title": _card(number, standing.size)["title"],
        "remaining_ms": _ms(deadline) - _ms(timestamp) if deadline else None,
    }


@transaction.atomic
def go_on(hunt, *, start_round=None, leave_station=None):
    """Someone tapped: start a round, or send both teams to the next market.

    A tap names what its screen offered. When the group has moved on since, by
    another phone's tap or while this one was on its way, it changes nothing.
    Returns whether it did.
    """
    hunt = CacheHunt.objects.select_for_update().get(pk=hunt.pk)
    if not hunt.rotation_mode or not hunt.is_live:
        return False
    standing = _standing(hunt, lock=True)
    if standing is None or len(standing.arrivals) < 2:
        return False
    timestamp = now()
    phase, number, _deadline = _phase(hunt, standing, timestamp)
    if phase == "change" and start_round == number:
        hunt.rotation_round = number
        hunt.rotation_round_started_at = timestamp
        hunt.save(
            update_fields=["rotation_round", "rotation_round_started_at", "updated_at"]
        )
        return True
    if phase == "leave" and leave_station == standing.station.pk:
        _advance(standing, standing.next_station, timestamp)
        return True
    return False


@transaction.atomic
def synchronize(hunt, member, answer=None):
    """What this player's phone shows now. POST-only.

    Serialized with the taps and arrivals across all workers. Only the
    requesting player's current partner is ever returned.
    """
    hunt = CacheHunt.objects.select_for_update().get(pk=hunt.pk)
    timestamp = now()
    data = {
        "ok": True,
        "phase": "blocked",
        "server_ms": _ms(timestamp),
        "ends_ms": None,
        "partner": None,
        "solo": False,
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
    standing = _standing(hunt, lock=True)
    seat_key = [
        member.team_id,
        member.pk,
        member.registration_id,
        member.registration.user_id,
    ]
    if standing is None or seat_key not in standing.seats:
        return data
    seats, size, station = standing.seats, standing.size, standing.station
    seat = SEATS[seats.index(seat_key)]
    data.update(
        seat=seat,
        player_count=size,
        total_rounds=standing.markets[-1][-1],
        station=station.order,
        station_name=station.name,
        station_id=station.pk,
        hint=_hint(station, size),
        arrived_teams=len(standing.arrivals),
    )
    if len(standing.arrivals) < 2:
        data["phase"] = "waiting" if member.team_id in standing.arrivals else "navigate"
        return data

    phase, number, deadline = _phase(hunt, standing, timestamp)
    if phase == "leave":
        data["phase"] = phase
        return data
    if phase != "finale":
        shared = {
            "phase": phase,
            "round": number,
            "ends_ms": _ms(deadline) if deadline else None,
        }
        other = partner_for(number, seat, size)
        if other is None:
            data.update(
                shared,
                solo=True,
                challenge=solo_content(number) if phase == "round" else None,
            )
            return data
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
            shared,
            partner={"seat": other, "name": first_name.strip() or _("Attendee")},
            challenge=_card(number, size) if phase == "round" else None,
        )
        return data

    data.update(
        phase="finale",
        clue=(
            _("I travel from face to face without taking a single step.")
            if member.team_id == seats[0][0]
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
    _advance(standing, None, timestamp)
    hunt.status = "finished"
    hunt.finished_at = timestamp
    hunt.rotation_roster = None
    hunt.save(update_fields=["status", "finished_at", "updated_at", "rotation_roster"])
    data.update(phase="finished", solved=True, clue="", just_finished=True)
    return data
