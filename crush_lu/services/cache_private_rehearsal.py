"""Private eight-person rehearsal on staging. No public event or invitations."""

import secrets
from datetime import timedelta

from django.db import transaction
from django.http import Http404
from django.utils import timezone

from crush_lu.models import CrushCoach, EventRegistration, MeetupEvent
from crush_lu.models.crush_cache import (
    CacheHunt,
    CacheStationAttempt,
    CacheTeamProgress,
    JOIN_CODE_ALPHABET,
)
from crush_lu.models.moderation import UserBlock

from .cache_christmas import setup_christmas_hunt
from .cache_rehearsal import REHEARSAL_TITLE_PREFIX, cache_rehearsal_enabled
from .cache_rotations import PLAYING, roster

TITLE = REHEARSAL_TITLE_PREFIX + "Crush Cache · Noël à huit"


def is_private_rehearsal(hunt):
    if not hunt.rotation_mode or not cache_rehearsal_enabled():
        return False
    event = hunt.event
    return (
        event.title_en == TITLE
        and event.event_type == "crush_cache"
        and event.is_private_invitation
        and not event.is_published
        and not event.is_cancelled
        and not event.registration_fee
        and event.max_participants == 8
        and bool(event.invitation_code)
    )


def is_host(hunt, user):
    return (
        is_private_rehearsal(hunt)
        and hunt.created_by_id == user.pk
        and hunt.event.coaches.filter(
            user=user, is_active=True, user__is_active=True
        ).exists()
    )


@transaction.atomic
def prepare(coach):
    """One active practice room per coach, including on a double submit."""
    if not cache_rehearsal_enabled():
        raise Http404
    coach = CrushCoach.objects.select_for_update().get(pk=coach.pk, is_active=True)
    now = timezone.now()
    existing = (
        CacheHunt.objects.filter(
            created_by_id=coach.user_id,
            rotation_mode=True,
            status__in=["draft", "live"],
            event__title_en=TITLE,
            event__coaches=coach,
            event__invitation_expires_at__gt=now,
            event__is_cancelled=False,
        )
        .select_related("event")
        .order_by("-pk")
        .first()
    )
    if existing and is_private_rehearsal(existing):
        return existing
    expires = now + timedelta(days=7)
    event = MeetupEvent.objects.create(
        title_en=TITLE,
        title_fr=TITLE,
        title_de=TITLE,
        description_en="Private rehearsal for eight players.",
        description_fr="Répétition privée pour huit personnes.",
        description_de="Private Probe für acht Personen.",
        event_type="crush_cache",
        location="Luxembourg",
        address="Place de Paris",
        date_time=expires,
        registration_deadline=expires,
        registration_fee=0,
        max_participants=8,
        max_invited_guests=8,
        is_published=False,
        is_private_invitation=True,
        invitation_code="".join(secrets.choice(JOIN_CODE_ALPHABET) for _ in range(10)),
        invitation_expires_at=expires,
    )
    event.coaches.add(coach)
    hunt, _ = setup_christmas_hunt(event.pk, coach.pk)
    return hunt


def registrations(hunt):
    return EventRegistration.objects.filter(event_id=hunt.event_id, status__in=PLAYING)


@transaction.atomic
def join(hunt, user, code):
    # Serialize admission with the coach assigning teams and starting the walk.
    hunt = CacheHunt.objects.select_for_update().get(pk=hunt.pk)
    if not is_private_rehearsal(hunt):
        raise Http404
    if registrations(hunt).filter(user=user).exists():
        return True
    event = hunt.event
    if (
        hunt.status != "draft"
        or not event.invitation_expires_at
        or event.invitation_expires_at <= timezone.now()
        or not secrets.compare_digest(
            code.strip().upper().encode(), event.invitation_code.encode()
        )
        or not user.is_active
        or user.groups.filter(name="crushlu_banned").exists()
        or hunt.memberships.exists()
        or EventRegistration.objects.filter(event=event, user=user).exists()
    ):
        return False
    players = list(registrations(hunt).values_list("user_id", flat=True))
    if (
        len(players) >= 8
        or UserBlock.objects.filter(blocker=user, blocked_id__in=players).exists()
        or UserBlock.objects.filter(blocker_id__in=players, blocked=user).exists()
    ):
        return False
    # A rehearsal seat must not trigger registration emails, Wallet updates
    # or the first-attendance workflow. The tester opts in from their phone.
    EventRegistration.objects.bulk_create(
        [EventRegistration(event=event, user=user, status="confirmed")]
    )
    return True


@transaction.atomic
def simulate_arrival(hunt, user, station_id):
    """Mark both teams present for an indoor test without faking coordinates."""
    hunt = CacheHunt.objects.select_for_update().get(pk=hunt.pk)
    if not is_host(hunt, user):
        raise Http404
    if (
        not hunt.is_live
        or not hunt.rotation_roster
        or roster(hunt) != hunt.rotation_roster
    ):
        return
    progress = list(
        CacheTeamProgress.objects.select_for_update()
        .filter(team__hunt=hunt, is_finished=False)
        .order_by("team_id")
    )
    if len(progress) != 2 or not all(
        p.current_station_id and str(p.current_station_id) == station_id
        for p in progress
    ):
        return
    arrived = timezone.now()
    changed = False
    for p in progress:
        attempt, created = CacheStationAttempt.objects.get_or_create(
            team_id=p.team_id,
            station_id=p.current_station_id,
            defaults={"arrived_at": arrived},
        )
        changed |= created
        if attempt.arrived_at is None:
            attempt.arrived_at = arrived
            attempt.save(update_fields=["arrived_at"])
            changed = True
    return changed
