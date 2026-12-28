"""One policy for the Crush Cache web views, entry buttons and WebSockets."""

import os

from django.conf import settings

from crush_lu.ios_app_utils import ios_cache_suppressed
from crush_lu.models import CrushCoach, EventRegistration

from .cache_christmas import can_host_christmas_walk
from .cache_rotations import PLAYING


def production_scope():
    """Only explicit staging and local development can use the general switch."""
    env = os.getenv("DJANGO_ENV")
    slot = getattr(settings, "DJANGO_ENV", None)
    if "production" in (slot, env):
        return True
    if slot or "WEBSITE_HOSTNAME" in os.environ:
        return (slot or env) != "staging"
    return False


def enabled(hunt=None, *, allow_draft=False):
    """An unscoped check can never open setup, rehearsal or QR scans in production."""
    if not production_scope():
        return getattr(settings, "CRUSH_CACHE_ENABLED", False)
    if not hunt or not (hunt.event.is_published or allow_draft):
        return False
    if hunt.rotation_mode:
        return hunt.production_beta and can_host_christmas_walk(hunt.event)
    return hunt.open_in_production and can_host_team_hunt(hunt.event)


def can_host_team_hunt(event):
    return event.event_type == "crush_cache" and not event.is_cancelled


def can_manage(user, hunt):
    """Production always requires current assignment, even for the creator."""
    if not production_scope():
        from .cache_rehearsal import is_rehearsal_cache_host

        if hunt.created_by_id == user.pk or is_rehearsal_cache_host(hunt, user):
            return True
    return CrushCoach.objects.filter(
        user=user, user__is_active=True, is_active=True, assigned_events=hunt.event_id
    ).exists()


def eligible_registrations(hunt, user):
    """Only active, confirmed players can see the production beta, even its lobby."""
    registrations = EventRegistration.objects.filter(
        event_id=hunt.event_id, user=user, user__is_active=True, status__in=PLAYING
    ).exclude(user__groups__name="crushlu_banned")
    if (
        hunt.production_beta
        and hunt.status != "draft"
        and hunt.event.cache_balanced_teams
    ):
        # A late check-in must not open the map, chat or the live roster.
        registrations = registrations.filter(
            status="attended", cache_memberships__hunt=hunt
        )
    return registrations


def show_entry(request, event, registration):
    """Override the generic template flag for the actual event being viewed."""
    if ios_cache_suppressed(request):
        return False
    if not production_scope():
        return enabled()
    return bool(
        registration
        and registration.status in PLAYING
        and enabled(getattr(event, "cache_hunt", None))
        and eligible_registrations(event.cache_hunt, request.user).exists()
    )
