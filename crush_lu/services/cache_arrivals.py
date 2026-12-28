"""Who is still walking to their stop, and the coach's word when GPS fails."""

from django.db import transaction
from django.utils import timezone

from crush_lu.geo import haversine_m
from crush_lu.models.crush_cache import (
    CacheHunt,
    CacheStationAttempt,
    CacheTeamProgress,
)

from .cache_rotations import roster


def on_the_way(hunt):
    """Teams whose current stop is still locked, for the coach's page.

    ``distance_m`` is where the phone last was, so the coach can tell a team
    at the edge of the zone from one that has not walked there yet.
    """
    if not hunt.is_live:
        return []
    progress = list(
        CacheTeamProgress.objects.filter(
            team__hunt=hunt, is_finished=False, current_station__isnull=False
        )
        .select_related("team", "current_station")
        .order_by("team__created_at", "team_id")
    )
    attempts = {
        (attempt.team_id, attempt.station_id): attempt
        for attempt in CacheStationAttempt.objects.filter(
            team__hunt=hunt, completed_at__isnull=True
        ).select_related("station")
    }
    teams = []
    for entry in progress:
        station = entry.current_station
        attempt = attempts.get((entry.team_id, station.pk)) or CacheStationAttempt(
            team=entry.team, station=station
        )
        if attempt.is_unlocked:
            continue
        distance = None
        if entry.last_lat is not None and station.latitude is not None:
            distance = round(
                haversine_m(
                    entry.last_lat,
                    entry.last_lng,
                    station.latitude,
                    station.longitude,
                )
            )
        teams.append(
            {
                "team_id": entry.team_id,
                "team_name": entry.team.name,
                "team_color": entry.team.color,
                "station_id": station.pk,
                "station_name": station.name,
                "distance_m": distance,
            }
        )
    return teams


@transaction.atomic
def mark_arrived(hunt, team_id, station_id):
    """Open a team's current stop on the coach's word. Returns the team or None.

    ``station_id`` is the stop the coach saw on the page: a team that has moved
    on since then must not have its next stop opened by a late tap.
    """
    # Same hunt -> progress -> attempt lock order as the GPS endpoint.
    hunt = CacheHunt.objects.select_for_update().get(pk=hunt.pk)
    if not hunt.is_live or hunt.event.is_cancelled:
        return None
    if hunt.rotation_mode and (
        not hunt.rotation_roster or roster(hunt) != hunt.rotation_roster
    ):
        return None
    progress = (
        CacheTeamProgress.objects.select_for_update()
        .filter(
            team_id=team_id,
            team__hunt=hunt,
            current_station_id=station_id,
            is_finished=False,
        )
        .first()
    )
    if progress is None:
        return None
    attempt, _created = CacheStationAttempt.objects.get_or_create(
        team_id=progress.team_id, station_id=progress.current_station_id
    )
    if attempt.is_unlocked:
        return None
    now = timezone.now()
    if attempt.station.requires_gps and attempt.arrived_at is None:
        attempt.arrived_at = now
    if attempt.station.requires_qr and attempt.scanned_at is None:
        attempt.scanned_at = now
    attempt.save(update_fields=["arrived_at", "scanned_at"])
    return progress.team
