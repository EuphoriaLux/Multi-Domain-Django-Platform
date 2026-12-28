"""
Crush Cache gameplay views — GPS + QR scavenger hunt at events.

Flow: lobby (join/create team) → play (navigate → arrive/scan → answer
challenges → next station) → finish. A coach dashboard starts/finishes
the hunt and follows a live leaderboard + team map.

All mutations happen over HTTP (HTMX posts) and broadcast via the channel
layer, mirroring views_checkin.py; CacheHuntConsumer is a read-only relay.
"""

import json
import logging
import uuid
from functools import wraps

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.conf import settings
from django.contrib import messages
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST, require_http_methods

from .decorators import coach_required, crush_login_required, ratelimit
from .geo import bearing_deg, haversine_m
from .ios_app_utils import ios_cache_suppressed
from .models import EventRegistration
from .models.crush_cache import (
    CacheChallenge,
    CacheChallengeAttempt,
    CacheHunt,
    CacheStation,
    CacheStationAttempt,
    CacheTeam,
    CacheTeamMember,
    CacheTeamProgress,
)

from .models.events import SEAT_HOLDING_STATUSES, MeetupEvent
from .models.moderation import UserBlock
from .services import (
    cache_access,
    cache_arrivals,
    cache_attendance,
    cache_private_rehearsal,
    cache_rotations,
)

logger = logging.getLogger(__name__)

# Positions with worse reported accuracy than this are ignored outright —
# they carry no locational information worth acting on.
MAX_ACCEPTED_ACCURACY_M = 200
# Cap on how much reported GPS inaccuracy widens the arrival tolerance.
# Without it, a spoofer could claim accuracy=5000 and be "within range"
# of every station from their couch.
ACCURACY_TOLERANCE_CAP_M = 50


# =============================================================================
# Helpers
# =============================================================================


class HuntRefusal(Exception):
    """Why a player's step does not count, in their language."""

    def __init__(self, text, level=messages.ERROR):
        super().__init__(text)
        self.text = text
        self.level = level


def _cache_enabled(request=None, hunt=None, *, allow_draft=False):
    if request is not None and ios_cache_suppressed(request):
        return False
    return cache_access.enabled(hunt, allow_draft=allow_draft)


def _load_hunt(event_id, request, *, allow_draft=False):
    hunt = get_object_or_404(
        CacheHunt.objects.select_related("event"), event_id=event_id
    )
    if not _cache_enabled(request, hunt, allow_draft=allow_draft):
        raise Http404
    return hunt


def _get_hunt_or_404(event_id, request):
    hunt = _load_hunt(event_id, request)
    if (
        cache_access.production_scope()
        and not cache_access.eligible_registrations(hunt, request.user).exists()
    ):
        raise Http404
    return hunt


def _coach_hunt(event_id, request):
    """Keep local coach redirects, hide even the existence of the production draft."""
    hunt = _load_hunt(event_id, request, allow_draft=request.method in ("GET", "HEAD"))
    if cache_access.can_manage(request.user, hunt):
        return hunt
    if cache_access.production_scope():
        raise Http404
    return None


def _get_registration(hunt, user):
    """The user's active registration for the hunt's event, or None."""
    statuses = cache_rotations.PLAYING if hunt.rotation_mode else SEAT_HOLDING_STATUSES
    return EventRegistration.objects.filter(
        event=hunt.event, user=user, status__in=statuses
    ).first()


def _get_membership(hunt, user):
    """The user's team membership, only while their registration is active.

    Cancelled/no-show registrations keep their CacheTeamMember row (history)
    but lose all gameplay access — every player endpoint gates on this.
    """
    statuses = cache_rotations.PLAYING if hunt.rotation_mode else SEAT_HOLDING_STATUSES
    return (
        CacheTeamMember.objects.filter(
            hunt=hunt,
            team__hunt=hunt,
            registration__event_id=hunt.event_id,
            registration__user=user,
            registration__status__in=statuses,
        )
        .select_related("team", "registration")
        .first()
    )


def _groups_without_blocks(registrations, size):
    """Even groups of at most ``size``, never pairing members with a block.

    Someone who fits nowhere gets a group of their own, which the coach sees.
    """
    ids = [registration.user_id for registration in registrations]
    blocks = {
        frozenset(pair)
        for pair in UserBlock.objects.filter(
            blocker_id__in=ids, blocked_id__in=ids
        ).values_list("blocker_id", "blocked_id")
    }
    groups = [[] for _index in range(-(-len(registrations) // size))]
    for registration in registrations:
        free = [
            group
            for group in groups
            if len(group) < size
            and not any(
                frozenset((registration.user_id, other.user_id)) in blocks
                for other in group
            )
        ]
        if free:
            min(free, key=len).append(registration)
        else:
            groups.append([registration])
    return groups


def _first_station(hunt):
    return hunt.stations.order_by("order").first()


def _ensure_progress(hunt, team):
    """Create the team's progress row pointing at station 1.

    Called at hunt start for existing teams and lazily for teams formed
    after the coach pressed start.
    """
    progress, created = CacheTeamProgress.objects.get_or_create(
        team=team,
        defaults={
            "current_station": _first_station(hunt),
            "started_at": timezone.now() if hunt.is_live else None,
        },
    )
    if hunt.is_live and progress.started_at is None:
        progress.started_at = timezone.now()
        if progress.current_station is None and not progress.is_finished:
            progress.current_station = _first_station(hunt)
        progress.save(update_fields=["started_at", "current_station"])
    return progress


def _broadcast_cache(hunt_id, msg_type, data, coach_only=False):
    """Broadcast a hunt update over the channel layer.

    msg_type is the consumer handler in dotted form, e.g. "cache.progress".
    Player positions go only to the coach group — teams never see each
    other's location.
    """
    channel_layer = get_channel_layer()
    if not channel_layer:
        return
    group = f"cache_{hunt_id}_coach" if coach_only else f"cache_{hunt_id}"
    try:
        async_to_sync(channel_layer.group_send)(group, {"type": msg_type, "data": data})
    except Exception:
        logger.exception("Failed to broadcast %s for hunt %s", msg_type, hunt_id)


def _challenge_states(attempt):
    """Ordered list of (challenge, challenge_attempt-or-None) for a station."""
    attempts_by_challenge = {
        ca.challenge_id: ca for ca in attempt.challenge_attempts.all()
    }
    return [
        (challenge, attempts_by_challenge.get(challenge.id))
        for challenge in attempt.station.challenges.order_by("challenge_order")
    ]


def _play_context(hunt, membership):
    """Build the full re-entrant state for the play screen.

    Whatever happened before (refresh, phone swap, mid-challenge), the
    current state derives entirely from progress + attempt timestamps.
    """
    team = membership.team
    progress = _ensure_progress(hunt, team)

    context = {
        "hunt": hunt,
        "event": hunt.event,
        "team": team,
        "membership": membership,
        "progress": progress,
        "station": None,
        "attempt": None,
        "challenge_states": [],
        "current_challenge": None,
        "current_challenge_attempt": None,
        "station_count": hunt.stations.count(),
        "show_target_coords": hunt.navigation_mode == "map",
    }

    if progress.is_finished or hunt.status == "finished":
        return context

    station = progress.current_station
    if station is None:
        return context

    attempt, _ = CacheStationAttempt.objects.get_or_create(team=team, station=station)
    states = _challenge_states(attempt)
    current = next(((c, ca) for c, ca in states if not (ca and ca.is_correct)), None)
    current_attempt = current[1] if current else None
    needs_gps = station.requires_gps and attempt.arrived_at is None
    context.update(
        {
            "station": station,
            "attempt": attempt,
            "challenge_states": states,
            "current_challenge": current[0] if current else None,
            "current_challenge_attempt": current_attempt,
            "current_hints_used": (
                (current_attempt.hints_used or []) if current_attempt else []
            ),
            "needs_gps": needs_gps,
            # Target coordinates reach the client ONLY in map mode
            "show_map": (
                hunt.navigation_mode == "map"
                and needs_gps
                and station.latitude is not None
            ),
            "completed_stations_json": json.dumps(
                [
                    {
                        "name": s.name,
                        "lat": float(s.latitude) if s.latitude is not None else None,
                        "lng": float(s.longitude) if s.longitude is not None else None,
                        "order": s.order,
                    }
                    for s in hunt.stations.filter(
                        attempts__team=team, attempts__completed_at__isnull=False
                    ).order_by("order")
                ]
            ),
        }
    )
    return context


def _render_play_content(request, hunt, membership, extra=None):
    """The single HTMX-swappable play region — every mutation returns it.

    `extra` carries transient, response-only context (celebration,
    answer-feedback and rate-limit flags) on top of the re-entrant
    DB-derived state — a refresh always lands back on plain derived state.
    """
    context = _play_context(hunt, membership)
    if extra:
        context.update(extra)
    return render(request, "crush_lu/cache/_play_content.html", context)


# =============================================================================
# Player views — lobby & teams
# =============================================================================


@crush_login_required
def cache_lobby(request, event_id):
    """Team formation screen shown before (and during) the hunt."""
    hunt = _get_hunt_or_404(event_id, request=request)
    registration = _get_registration(hunt, request.user)
    membership = _get_membership(hunt, request.user) if registration else None

    if membership and (
        hunt.status == "finished"
        or (hunt.is_live and request.GET.get("view") != "lobby")
    ):
        return redirect("crush_lu:cache_play", event_id=event_id)

    teams = hunt.teams.prefetch_related(
        "members__registration__user__crushprofile"
    ).order_by("created_at")

    from .services.cache_rehearsal import (
        cache_rehearsal_enabled,
        resolve_rehearsal_actor,
    )

    rehearsal_actor = (
        resolve_rehearsal_actor(request) if cache_rehearsal_enabled() else None
    )

    return render(
        request,
        "crush_lu/cache/lobby.html",
        {
            "hunt": hunt,
            "event": hunt.event,
            "registration": registration,
            "membership": membership,
            "teams": teams,
            "cache_rehearsal_can_leave": rehearsal_actor is not None,
        },
    )


def join_team(hunt, user, *, code="", name=""):
    """Join the team with this code, or start one with this name.

    Shared with the member app (``api_member_app_cache``)."""
    registration = _get_registration(hunt, user)
    if registration is None:
        raise HuntRefusal(_("You must be registered for this event to play."))
    if hunt.status == "finished":
        raise HuntRefusal(_("This hunt has already finished."))
    if hunt.rotation_mode or not hunt.allow_self_join:
        # Coach forms ALL teams for this hunt — joining by code would let
        # anyone with a leaked code alter coach-made rosters.
        raise HuntRefusal(_("Teams are formed by the coach for this hunt."))
    if _get_membership(hunt, user):
        raise HuntRefusal(_("You are already in a team."), messages.INFO)

    code = code.strip().upper()
    name = name.strip()
    try:
        with transaction.atomic():
            if code:
                # Lock the team row so two concurrent joins can't both pass
                # the capacity check for the last remaining slot.
                team = hunt.teams.select_for_update().filter(join_code=code).first()
                if team is None:
                    raise HuntRefusal(_("No team found with that code."))
                if team.member_count() >= hunt.team_size_max:
                    raise HuntRefusal(_("That team is already full."))
                if team.members.filter(
                    registration__user__in=UserBlock.objects.blocked_ids_for(user)
                ).exists():
                    # Never say why: that would disclose who blocked whom.
                    raise HuntRefusal(
                        _("You can't join this team. Please ask your coach.")
                    )
            elif name:
                color = CacheTeam.COLOR_CHOICES[
                    hunt.teams.count() % len(CacheTeam.COLOR_CHOICES)
                ][0]
                team = CacheTeam.objects.create(hunt=hunt, name=name[:100], color=color)
            else:
                raise HuntRefusal(_("Enter a join code or a new team name."))

            CacheTeamMember.objects.create(
                hunt=hunt, team=team, registration=registration
            )
    except IntegrityError:
        raise HuntRefusal(_("You are already in a team."), messages.INFO) from None
    return team


@crush_login_required
@require_POST
def cache_join_team(request, event_id):
    """Join an existing team by code, or create a new one."""
    hunt = _get_hunt_or_404(event_id, request=request)
    try:
        team = join_team(
            hunt,
            request.user,
            code=request.POST.get("join_code", ""),
            name=request.POST.get("team_name", ""),
        )
    except HuntRefusal as refusal:
        messages.add_message(request, refusal.level, refusal.text)
        return redirect("crush_lu:cache_lobby", event_id=event_id)

    messages.success(request, _("You joined %(team)s!") % {"team": team.name})
    if hunt.is_live:
        return redirect("crush_lu:cache_play", event_id=event_id)
    return redirect("crush_lu:cache_lobby", event_id=event_id)


def leave_team(hunt, user, *, is_rehearsing=False):
    """Leave the team while the hunt hasn't started (or in a staging
    rehearsal). False without one. Shared with the member app."""
    if hunt.status != "draft" and not is_rehearsing:
        raise HuntRefusal(_("Teams are locked once the hunt has started."))
    if hunt.rotation_mode or (not hunt.allow_self_join and not is_rehearsing):
        raise HuntRefusal(_("Teams are formed by the coach for this hunt."))
    membership = _get_membership(hunt, user)
    if membership is None:
        return False
    team = membership.team
    membership.delete()
    # Remove empty self-created teams so stale codes don't linger
    if not team.members.exists():
        team.delete()
    return True


@crush_login_required
@require_POST
def cache_leave_team(request, event_id):
    """Leave the current team — only while the hunt hasn't started (or staging rehearsal)."""
    hunt = _get_hunt_or_404(event_id, request=request)
    from .services.cache_rehearsal import (
        cache_rehearsal_enabled,
        resolve_rehearsal_actor,
    )

    is_rehearsal_actor = (
        cache_rehearsal_enabled() and resolve_rehearsal_actor(request) is not None
    )

    try:
        if leave_team(hunt, request.user, is_rehearsing=is_rehearsal_actor):
            messages.success(request, _("You left the team."))
    except HuntRefusal as refusal:
        messages.add_message(request, refusal.level, refusal.text)
    return redirect("crush_lu:cache_lobby", event_id=event_id)


# =============================================================================
# Player views — gameplay
# =============================================================================


@crush_login_required
def cache_play(request, event_id):
    """The main play screen — a server-rendered state machine."""
    hunt = _get_hunt_or_404(event_id, request=request)
    membership = _get_membership(hunt, request.user)

    if membership is None:
        messages.info(request, _("Join a team first."))
        return redirect("crush_lu:cache_lobby", event_id=event_id)

    if hunt.status == "draft":
        messages.info(request, _("The hunt hasn't started yet."))
        return redirect("crush_lu:cache_lobby", event_id=event_id)

    if hunt.rotation_mode:
        return render(
            request,
            "crush_lu/cache/rotations.html",
            {
                "hunt": hunt,
                "event": hunt.event,
                "team": membership.team,
                "membership": membership,
            },
        )

    from .services.cache_rehearsal import (
        cache_rehearsal_enabled,
        maybe_daily_reset_team,
        resolve_rehearsal_actor,
    )

    rehearsal_actor = (
        resolve_rehearsal_actor(request) if cache_rehearsal_enabled() else None
    )
    if rehearsal_actor is not None:
        _prog, did_reset = maybe_daily_reset_team(hunt, membership.team)
        if did_reset:
            messages.info(request, _("New day — your run was reset to Station 1."))

    context = _play_context(hunt, membership)
    if rehearsal_actor is not None:
        context["cache_rehearsal_toolbar"] = True
        context["rehearsal_is_coach"] = rehearsal_actor[0].pk == rehearsal_actor[1].pk
    if context["progress"].is_finished or hunt.status == "finished":
        # Only the finish screen shows the leaderboard — the play screen
        # and its HTMX swaps don't, so _play_context skips the query.
        context["leaderboard"] = hunt.get_leaderboard()
        if hunt.status != "finished":
            # Baseline for the finish page's standings poll: mirror the
            # cache_state_api payload so the first poll compares against
            # the rendered page instead of becoming the baseline itself
            # (which would swallow any change in the first interval).
            context["state_snapshot"] = {
                "status": hunt.status,
                "leaderboard": hunt.get_serialized_leaderboard(),
            }
        return render(request, "crush_lu/cache/finish.html", context)
    return render(request, "crush_lu/cache/play.html", context)


def _broadcast_standings(hunt):
    _broadcast_cache(
        hunt.pk,
        "cache.leaderboard",
        {"leaderboard": hunt.get_serialized_leaderboard()},
    )


def sync_walk(hunt, membership, answer=None):
    """``cache_rotations.synchronize``, and everyone hears of the end.
    Shared with the member app."""
    state = cache_rotations.synchronize(hunt, membership, answer)
    if state.pop("just_finished", False):
        _broadcast_cache(hunt.pk, "cache.status", {"status": "finished"})
        _broadcast_standings(hunt)
    return state


def move_walk_on(hunt, *, start_round=None, leave_station=None):
    """``cache_rotations.go_on``, and the coach's page follows at once.
    Shared with the member app."""
    if start_round is None and leave_station is None:
        return False
    moved = cache_rotations.go_on(
        hunt, start_round=start_round, leave_station=leave_station
    )
    if moved:
        _broadcast_standings(hunt)
    return moved


def _tapped(post):
    """Which step a form offered when it was tapped."""

    def number(name):
        try:
            return int(post[name])
        except (KeyError, ValueError):
            return None

    return {name: number(name) for name in ("start_round", "leave_station")}


@crush_login_required
@require_POST
@never_cache
@ratelimit(key="user", rate="60/m", method="POST", block=False)
def cache_rotation_sync(request, event_id):
    """Re-enter from any phone, even after losing every live notification."""
    if getattr(request, "limited", False):
        return JsonResponse({"ok": False, "error": "rate_limited"}, status=429)
    hunt = _get_hunt_or_404(event_id, request=request)
    if not hunt.rotation_mode:
        raise Http404
    member = _get_membership(hunt, request.user)
    if not member:
        return JsonResponse({"ok": False, "error": "no_team"}, status=403)
    move_walk_on(hunt, **_tapped(request.POST))
    return JsonResponse(sync_walk(hunt, member, request.POST.get("answer")))


@crush_login_required
def cache_scanner(request, event_id):
    """Camera QR scanner (html5-qrcode), mirroring the Advent scanner."""
    hunt = _get_hunt_or_404(event_id, request=request)
    if _get_membership(hunt, request.user) is None:
        messages.info(request, _("Join a team first."))
        return redirect("crush_lu:cache_lobby", event_id=event_id)
    return render(
        request,
        "crush_lu/cache/scanner.html",
        {"hunt": hunt, "event": hunt.event},
    )


@crush_login_required
def cache_qr_scan(request, token):
    """Destination of a scanned station QR code.

    The token only identifies the station — authorization is the scanning
    user's team state. Many teams scan the same physical sticker.
    """
    station = get_object_or_404(
        CacheStation.objects.select_related("hunt__event"), qr_token=token
    )
    # In production this also hides a closed hunt from anyone not playing it.
    _get_hunt_or_404(station.hunt.event_id, request=request)
    return _process_station_scan(request, station)


def station_for_code(hunt, code):
    """The hunt's station with this printed code or QR code, or None. Shared
    with the member app."""
    code = code.strip()
    if not code:
        return None
    # A pasted QR URL or raw UUID still works; otherwise treat the
    # input as the printed short code. Both scoped to this hunt.
    try:
        token = uuid.UUID(code.rstrip("/").rsplit("/", 1)[-1])
    except ValueError:
        return hunt.stations.filter(manual_code=code.upper()).first()
    return hunt.stations.filter(qr_token=token).first()


UNKNOWN_CODE = gettext_lazy(
    "That code doesn't match any station of this hunt — check the "
    "characters printed under the QR code."
)


@crush_login_required
@require_POST
@ratelimit(key="user", rate="20/m", method="POST")
def cache_manual_code(request, event_id):
    """Manual fallback for the QR scanner: type the short code printed
    under the QR (or paste a full token URL/UUID) instead of scanning."""
    hunt = _get_hunt_or_404(event_id, request=request)
    if _get_membership(hunt, request.user) is None:
        messages.error(request, _("Join a team first, then enter the code again."))
        return redirect("crush_lu:cache_lobby", event_id=event_id)

    station = station_for_code(hunt, request.POST.get("code", ""))
    if station is None:
        messages.error(request, UNKNOWN_CODE)
        return redirect("crush_lu:cache_scanner", event_id=event_id)

    return _process_station_scan(request, station)


def _process_station_scan(request, station):
    """Shared body of the QR-scan and manual-code endpoints."""
    event_id = station.hunt.event_id
    try:
        notice = scan_station(station, request.user)
    except HuntRefusal as refusal:
        messages.add_message(request, refusal.level, refusal.text)
        return redirect("crush_lu:cache_lobby", event_id=event_id)
    if notice:
        messages.add_message(request, *notice)
    return redirect("crush_lu:cache_play", event_id=event_id)


def scan_station(station, user):
    """Record the scan for the user's team if this is their current station.

    Returns ``(message level, text)`` for the play screen, or None once the
    team has finished. Refused while the member cannot play at all. Shared with
    the member app."""
    hunt = station.hunt
    if hunt.rotation_mode:
        raise Http404

    membership = _get_membership(hunt, user)
    if membership is None:
        raise HuntRefusal(_("Join a team first, then scan the code again."))
    if not hunt.is_live:
        raise HuntRefusal(
            _("The hunt isn't running right now — this code will work once it starts.")
        )

    name = {"station": station.name}
    progress = _ensure_progress(hunt, membership.team)
    with transaction.atomic():
        # Lock CacheTeamProgress before touching CacheStationAttempt to match
        # reset_team_run / gameplay (progress -> attempts) and prevent races.
        progress = (
            CacheTeamProgress.objects.select_for_update().filter(pk=progress.pk).first()
        )
        if progress is None:
            raise HuntRefusal(_("Join a team first, then scan the code again."))
        if progress.is_finished:
            return None

        if progress.current_station_id != station.id:
            already_done = CacheStationAttempt.objects.filter(
                team=membership.team, station=station, completed_at__isnull=False
            ).exists()
            if already_done:
                return (
                    messages.INFO,
                    _("Your team already completed %(station)s.") % name,
                )
            return (
                messages.WARNING,
                _("That's not your current station — keep following your clue!"),
            )

        attempt, _created = CacheStationAttempt.objects.get_or_create(
            team=membership.team, station=station
        )
        if attempt.scanned_at is None:
            now = timezone.now()
            CacheStationAttempt.objects.filter(
                pk=attempt.pk, scanned_at__isnull=True
            ).update(scanned_at=now)
            attempt.scanned_at = now  # reflect the write for the is_unlocked check
            if attempt.is_unlocked:
                return (
                    messages.SUCCESS,
                    _("Code scanned — %(station)s unlocked!") % name,
                )
            # A gps_qr station scanned before the team has arrived: the scan is
            # recorded, but GPS arrival is still required — don't claim it's
            # unlocked when it isn't.
            return (
                messages.INFO,
                _("Code scanned — now reach the location to unlock %(station)s.")
                % name,
            )
        if attempt.is_unlocked:
            return (
                messages.INFO,
                _("Already scanned — your challenges await below."),
            )
        return (
            messages.INFO,
            _("Already scanned — now reach the location to unlock %(station)s.") % name,
        )


@crush_login_required
@require_POST
@ratelimit(key="user", rate="60/m", method="POST", block=False)
def cache_position_api(request, event_id):
    """Receive a GPS fix, decide arrival server-side, feed the coach map.

    The client never decides "arrived", and for compass/hidden navigation
    modes the response carries distance/bearing only — never raw
    coordinates a player could feed into a map app.

    Rate limit: the client throttles itself to one POST per 3 s (20/min),
    but the same user with the page open twice (task-switcher reopen,
    duplicated tab) doubles that — 60/m keeps the brute-force guard
    without refusing honest players. block=False so a refusal is our own
    JSON 429 the client backs off from, never django-ratelimit's HTML 403,
    which players' browsers used to treat as fatal.
    """
    if getattr(request, "limited", False):
        return JsonResponse({"ok": False, "error": "rate_limited"}, status=429)

    hunt = _get_hunt_or_404(event_id, request=request)
    membership = _get_membership(hunt, request.user)
    if membership is None:
        return JsonResponse({"ok": False, "error": "no_team"}, status=403)

    try:
        payload = json.loads(request.body)
    except ValueError:
        payload = None
    answer, status = record_position(hunt, membership, payload)
    return JsonResponse(answer, status=status)


def record_position(hunt, membership, payload):
    """One GPS fix of a team: ``(answer, HTTP status)``. See
    ``cache_position_api``; shared with the member app."""

    def refused(error, status):
        return {"ok": False, "error": error}, status

    try:
        lat = float(payload["lat"])
        lng = float(payload["lng"])
        accuracy = float(payload.get("accuracy", 0))
    except (AttributeError, KeyError, TypeError, ValueError):
        return refused("bad_payload", 400)

    if not (-90 <= lat <= 90 and -180 <= lng <= 180 and accuracy >= 0):
        return refused("bad_payload", 400)

    if not hunt.is_live or (hunt.rotation_mode and hunt.event.is_cancelled):
        return refused("not_live", 403)

    progress = _ensure_progress(hunt, membership.team)
    if progress.is_finished:
        return refused("finished", 403)

    if accuracy > MAX_ACCEPTED_ACCURACY_M:
        return {"ok": True, "accepted": False, "reason": "accuracy"}, 200

    now = timezone.now()
    response = {"ok": True, "accepted": True, "arrived": False, "unlocked": False}

    with transaction.atomic():
        if hunt.rotation_mode:
            # Same hunt -> progress lock order as synchronize(). Reject stale
            # callbacks before touching the coach map or a later station.
            locked = CacheHunt.objects.select_for_update().get(pk=hunt.pk)
            if (
                not locked.is_live
                or locked.event.is_cancelled
                or not locked.rotation_roster
                or cache_rotations.roster(locked) != locked.rotation_roster
            ):
                return refused("not_ready", 409)
        # Serialize with reset_team_run / gameplay using the same
        # CacheTeamProgress -> CacheStationAttempt lock order so a concurrent
        # reset cannot delete the attempt mid-arrival or race with stale station state.
        progress = (
            CacheTeamProgress.objects.select_for_update().filter(pk=progress.pk).first()
        )
        if progress is None:
            return refused("no_team", 403)
        if progress.is_finished:
            return refused("finished", 403)

        if (
            hunt.rotation_mode
            and payload.get("station_id") != progress.current_station_id
        ):
            return refused("stale_station", 409)
        if (
            hunt.rotation_mode
            and CacheStationAttempt.objects.filter(
                team=membership.team,
                station_id=progress.current_station_id,
                arrived_at__isnull=False,
            ).exists()
        ):
            return (
                {"ok": True, "accepted": False, "arrived": True, "unlocked": True},
                200,
            )
        CacheTeamProgress.objects.filter(pk=progress.pk).update(
            last_lat=lat, last_lng=lng, last_accuracy=accuracy, last_position_at=now
        )

        station = progress.current_station
        if station is not None:
            attempt, _created = CacheStationAttempt.objects.get_or_create(
                team=membership.team, station=station
            )

            if station.latitude is not None and station.longitude is not None:
                distance = haversine_m(lat, lng, station.latitude, station.longitude)
                if hunt.navigation_mode in ("map", "compass"):
                    response["distance_m"] = round(distance)
                    response["bearing"] = round(
                        bearing_deg(lat, lng, station.latitude, station.longitude)
                    )

                if (
                    station.requires_gps
                    and attempt.arrived_at is None
                    and distance
                    <= station.radius_meters + min(accuracy, ACCURACY_TOLERANCE_CAP_M)
                ):
                    CacheStationAttempt.objects.filter(
                        pk=attempt.pk, arrived_at__isnull=True
                    ).update(arrived_at=now)
                    try:
                        attempt.refresh_from_db()
                    except CacheStationAttempt.DoesNotExist:
                        # Attempt was removed concurrently (e.g. reset on a
                        # backend without row locks); treat as pre-arrival.
                        return (
                            {
                                "ok": True,
                                "accepted": True,
                                "arrived": False,
                                "unlocked": False,
                            },
                            200,
                        )
                    response["arrived"] = True

            response["arrived"] = response["arrived"] or attempt.arrived_at is not None
            response["unlocked"] = attempt.is_unlocked

    _broadcast_cache(
        hunt.id,
        "cache.position",
        {
            "team_id": membership.team_id,
            "team_name": membership.team.name,
            "team_color": membership.team.color,
            "lat": lat,
            "lng": lng,
            "accuracy": accuracy,
            "at": now.isoformat(),
        },
        coach_only=True,
    )

    return response, 200


def answer_challenge(hunt, team, user, challenge, answer, photo=None):
    """Judge one answer and move the team on. Shared with the member app.

    ``result`` says what became of it: ``correct``, ``wrong``, or why it was not
    judged at all: ``stale`` (the team is elsewhere by now), ``locked``,
    ``solved`` or ``no_photo``. With ``correct`` also whether that completed the
    station and the hunt, and with how many points.

    Concurrency: any team member may answer; the progress row is locked
    and the (station_attempt, challenge) unique constraint makes the
    first correct submission win.
    """
    now = timezone.now()
    outcome = {
        "result": "wrong",
        "station_completed": False,
        "hunt_completed": False,
        "station_points": 0,
    }

    with transaction.atomic():
        progress = CacheTeamProgress.objects.select_for_update().get(team=team)
        if progress.is_finished or progress.current_station_id != challenge.station_id:
            return {**outcome, "result": "stale"}

        attempt, _created = CacheStationAttempt.objects.get_or_create(
            team=team, station=challenge.station
        )
        if not attempt.is_unlocked:
            return {**outcome, "result": "locked"}

        ca, _created = CacheChallengeAttempt.objects.get_or_create(
            station_attempt=attempt, challenge=challenge
        )
        if ca.is_correct:
            return {**outcome, "result": "solved"}

        answer = answer.strip()
        if challenge.challenge_type == "photo_task" and photo is None:
            return {**outcome, "result": "no_photo"}

        ca.last_answer = answer[:2000]
        ca.attempts_count += 1
        ca.answered_by = user
        if photo is not None:
            ca.photo = photo

        if challenge.check_answer(answer):
            outcome["result"] = "correct"
            ca.is_correct = True
            ca.points_earned = max(0, challenge.points_awarded - ca.hint_cost_total())
            ca.answered_at = now
            progress.total_points += ca.points_earned
        ca.save()

        if outcome["result"] == "correct":
            total_challenges = challenge.station.challenges.count()
            correct_count = attempt.challenge_attempts.filter(is_correct=True).count()
            if correct_count >= total_challenges:
                outcome["station_completed"] = True
                attempt.completed_at = now
                attempt.points_earned = (
                    attempt.challenge_attempts.aggregate(Sum("points_earned"))[
                        "points_earned__sum"
                    ]
                    or 0
                )
                attempt.save(update_fields=["completed_at", "points_earned"])
                outcome["station_points"] = attempt.points_earned

                next_station = (
                    hunt.stations.filter(order__gt=challenge.station.order)
                    .order_by("order")
                    .first()
                )
                if next_station:
                    progress.current_station = next_station
                else:
                    outcome["hunt_completed"] = True
                    progress.current_station = None
                    progress.is_finished = True
                    progress.finished_at = now
        progress.save()

    if outcome["result"] == "correct":
        if outcome["station_completed"]:
            _broadcast_cache(
                hunt.id,
                "cache.progress",
                {
                    "team_id": team.id,
                    "team_name": team.name,
                    "station_order": challenge.station.order,
                    "station_name": challenge.station.name,
                    "points": progress.total_points,
                    "is_finished": outcome["hunt_completed"],
                },
            )
        _broadcast_standings(hunt)
    return outcome


def _challenge_of(hunt, challenge_id):
    return get_object_or_404(
        CacheChallenge.objects.select_related("station"),
        pk=challenge_id,
        station__hunt=hunt,
    )


@crush_login_required
@require_POST
@ratelimit(key="user", rate="20/m", method="POST", block=False)
def cache_answer_api(request, event_id, challenge_id):
    """Submit an answer for the current station (HTMX form post).

    A concurrent duplicate re-renders as "already answered" (see
    ``answer_challenge``).

    Rate-limited per user: without it a multiple-choice challenge is
    brute-forceable in seconds (position API is likewise capped). We ask
    the decorator not to block (``block=False``) and handle the limit
    here: this form swaps ``#play-content``, and HTMX ignores a bare 429,
    so a blocking response would just make the button silently stop
    working. Re-rendering the panel with a visible notice instead — and
    returning before the attempt row is touched, so a throttled post never
    counts against the team.
    """
    hunt = _get_hunt_or_404(event_id, request=request)
    if hunt.rotation_mode:
        raise Http404
    membership = _get_membership(hunt, request.user)
    if membership is None:
        return redirect("crush_lu:cache_lobby", event_id=event_id)
    if not hunt.is_live:
        return _render_play_content(request, hunt, membership)
    if getattr(request, "limited", False):
        return _render_play_content(
            request, hunt, membership, extra={"rate_limited": True}
        )

    challenge = _challenge_of(hunt, challenge_id)
    outcome = answer_challenge(
        hunt,
        membership.team,
        request.user,
        challenge,
        request.POST.get("answer", ""),
        request.FILES.get("photo"),
    )

    extra = None
    if outcome["result"] == "stale":
        # Stale form — another member advanced the team meanwhile
        if request.headers.get("HX-Request") == "true":
            return HttpResponse(status=200, headers={"HX-Refresh": "true"})
    elif outcome["result"] == "no_photo":
        messages.error(request, _("Please take a photo to complete this task."))
    elif outcome["result"] == "wrong":
        extra = {"just_wrong": True}
    elif outcome["station_completed"]:
        # Render an in-flow celebration instead of an abrupt HX-Refresh;
        # its "Continue" link does the full reload that refreshes the
        # stale play shell (map, target coords). A manual refresh in the
        # meantime simply lands on the next station's derived state.
        extra = {
            "celebrated_station": challenge.station,
            "celebrated_points": outcome["station_points"],
            "hunt_completed": outcome["hunt_completed"],
        }
    elif outcome["result"] == "correct":
        # Correct but more challenges remain at this station: flash the
        # success before showing the next challenge.
        extra = {
            "just_correct": True,
            "just_correct_message": challenge.success_message,
        }
    return _render_play_content(request, hunt, membership, extra=extra)


def reveal_hint(team, challenge, number):
    """Show the team a hint of their current challenge. False when they are at
    another station by now. Shared with the member app.

    The cost is deducted at scoring time (Journey semantics), so peeking is
    free until the team actually answers."""
    with transaction.atomic():
        progress = CacheTeamProgress.objects.select_for_update().get(team=team)
        if progress.is_finished or progress.current_station_id != challenge.station_id:
            return False

        attempt, _created = CacheStationAttempt.objects.get_or_create(
            team=team, station=challenge.station
        )
        if not attempt.is_unlocked:
            return True

        ca, _created = CacheChallengeAttempt.objects.get_or_create(
            station_attempt=attempt, challenge=challenge
        )
        if not ca.is_correct and number not in (ca.hints_used or []):
            ca.hints_used = sorted((ca.hints_used or []) + [number])
            ca.save(update_fields=["hints_used"])
    return True


@crush_login_required
@require_POST
def cache_hint_api(request, event_id, challenge_id, hint_number):
    """Reveal a hint (see ``reveal_hint``)."""
    hunt = _get_hunt_or_404(event_id, request=request)
    if hunt.rotation_mode:
        raise Http404
    membership = _get_membership(hunt, request.user)
    if membership is None:
        return redirect("crush_lu:cache_lobby", event_id=event_id)
    if not hunt.is_live or hint_number not in (1, 2, 3):
        return _render_play_content(request, hunt, membership)

    challenge = _challenge_of(hunt, challenge_id)
    if (
        challenge.get_hint(hint_number)
        and not reveal_hint(membership.team, challenge, hint_number)
        and request.headers.get("HX-Request") == "true"
    ):
        return HttpResponse(status=200, headers={"HX-Refresh": "true"})
    return _render_play_content(request, hunt, membership)


@crush_login_required
@never_cache
def cache_state_api(request, event_id):
    """Polling fallback for clients whose WebSocket won't connect."""
    hunt = _get_hunt_or_404(event_id, request=request)
    membership = _get_membership(hunt, request.user)
    if hunt.rotation_mode and _get_registration(hunt, request.user):
        return JsonResponse(
            {"ok": True, "status": hunt.status, "assigned": membership is not None}
        )
    if membership is None:
        return JsonResponse({"ok": False, "error": "no_team"}, status=403)
    if hunt.status != "draft":
        progress = _ensure_progress(hunt, membership.team)
        current_station_id = progress.current_station_id
        is_finished = progress.is_finished
        attempt = (
            CacheStationAttempt.objects.filter(
                team=membership.team, station_id=current_station_id
            )
            .select_related("station")
            .first()
        )
        unlocked = attempt is not None and attempt.is_unlocked
    else:
        current_station_id = None
        is_finished = False
        unlocked = False
    return JsonResponse(
        {
            "ok": True,
            "status": hunt.status,
            "current_station_id": current_station_id,
            "unlocked": unlocked,
            "is_finished": is_finished,
            "leaderboard": hunt.get_serialized_leaderboard(),
        }
    )


# =============================================================================
# Coach views
# =============================================================================


@crush_login_required
@never_cache
def cache_coach_dashboard(request, event_id):
    """Live control room: readiness, start/finish, leaderboard, team map."""
    hunt = _coach_hunt(event_id, request)
    if hunt is None:
        messages.error(request, _("You are not a coach for this event."))
        return redirect("crush_lu:dashboard")

    teams = hunt.teams.prefetch_related(
        "members__registration__user__crushprofile"
    ).order_by("created_at")

    stations = list(hunt.ordered_stations())
    map_data = {
        "stations": [
            {
                "order": s.order,
                "name": s.name,
                "lat": float(s.latitude) if s.latitude is not None else None,
                "lng": float(s.longitude) if s.longitude is not None else None,
                "radius": s.radius_meters,
            }
            for s in stations
        ],
        "teams": [
            {
                "id": t.id,
                "name": t.name,
                "color": t.color,
                "lat": (
                    float(t.progress.last_lat)
                    if hasattr(t, "progress") and t.progress.last_lat is not None
                    else None
                ),
                "lng": (
                    float(t.progress.last_lng)
                    if hasattr(t, "progress") and t.progress.last_lng is not None
                    else None
                ),
            }
            for t in teams.select_related("progress")
        ],
    }

    # The "View attendees" link targets coach_event_detail, which is
    # @coach_required — but local and staging hunts also admit the hunt's
    # creator even when they aren't an active coach, and for them that
    # link would only bounce back with a coach-access error.
    from .models import CrushCoach

    viewer_is_coach = CrushCoach.objects.filter(
        user=request.user, is_active=True
    ).exists()

    if hunt.rotation_mode and hunt.rotation_roster:
        letters = {
            entry[1]: letter
            for entry, letter in zip(hunt.rotation_roster, cache_rotations.SEATS)
        }
        for team in teams:
            for member in team.members.all():
                member.rotation_seat = letters.get(member.pk)

    checked_in_plan = (
        cache_attendance.preview(hunt)
        if hunt.status == "draft" and cache_attendance.applies(hunt)
        else None
    )
    if checked_in_plan:
        # Show the proposed groups in place of tentative assignments made
        # at sign-up. No names or registration IDs go into the start form.
        assignments = checked_in_plan["assignments"]
        players = (
            EventRegistration.objects.filter(
                event=hunt.event, pk__in=assignments, status="attended"
            )
            .select_related("user__crushprofile")
            .order_by("pk")
        )
        for team in teams:
            team.proposed_players = [
                reg for reg in players if assignments[reg.pk] == team.pk
            ]
    practice = {}
    if cache_private_rehearsal.is_host(hunt, request.user):
        practice["private_rehearsal"] = True
        if hunt.status == "draft":
            from .qr_utils import HAS_QRCODE, generate_qr_code_base64

            practice["rehearsal_count"] = cache_private_rehearsal.registrations(
                hunt
            ).count()
            practice["rehearsal_url"] = request.build_absolute_uri(
                reverse("crush_lu:cache_rehearsal_join", args=[hunt.event_id])
            )
            # Only the URL is scannable. Keep the code out of logs and history.
            if HAS_QRCODE:
                practice["rehearsal_qr"] = generate_qr_code_base64(
                    practice["rehearsal_url"]
                )

    return TemplateResponse(
        request,
        "crush_lu/cache/coach_dashboard.html",
        {
            **practice,
            "cache_read_only": cache_access.production_scope()
            and not hunt.event.is_published,
            "hunt": hunt,
            "event": hunt.event,
            "teams": teams,
            "stations": stations,
            "checked_in_plan": checked_in_plan,
            "active_player_count": len(hunt.rotation_roster or []),
            "readiness": hunt.readiness_check(checked_in_plan=checked_in_plan),
            "leaderboard": hunt.get_leaderboard(),
            "on_the_way": cache_arrivals.on_the_way(hunt),
            "map_data_json": json.dumps(map_data),
            "viewer_is_coach": viewer_is_coach,
            "unassigned_count": EventRegistration.objects.filter(
                event=hunt.event, status__in=SEAT_HOLDING_STATUSES
            )
            .exclude(cache_memberships__hunt=hunt)
            .count(),
        },
    )


@crush_login_required
@require_POST
@transaction.atomic
def cache_coach_start(request, event_id):
    """Start the hunt: draft → live, initialize every team's progress."""
    hunt = _coach_hunt(event_id, request)
    if hunt is None:
        messages.error(request, _("You are not a coach for this event."))
        return redirect("crush_lu:dashboard")

    if hunt.rotation_mode:
        # Serialize starts with registrations and coach promotions. Lock the
        # event first and re-read the published state before mutating teams.
        MeetupEvent.objects.select_for_update().get(pk=event_id)
        hunt = CacheHunt.objects.select_for_update().get(pk=hunt.pk)
        if (
            hunt.event.is_cancelled
            or not _cache_enabled(request, hunt)
            or not cache_access.can_manage(request.user, hunt)
        ):
            raise Http404
    if not hunt.can_transition_to("live"):
        messages.error(
            request,
            _("Cannot start a hunt in status '%(status)s'.")
            % {"status": hunt.get_status_display()},
        )
        return redirect("crush_lu:cache_coach_dashboard", event_id=event_id)

    blocking_failures = [
        check
        for check in hunt.readiness_check()
        if check.get("blocking") and not check["ok"]
    ]
    if blocking_failures:
        messages.error(
            request,
            _("Cannot start — fix these first: %(issues)s")
            % {
                "issues": "; ".join(
                    f"{check['label']}: {check['detail']}"
                    for check in blocking_failures
                )
            },
        )
        return redirect("crush_lu:cache_coach_dashboard", event_id=event_id)

    checked_in = cache_attendance.applies(hunt)
    # A coach may still have the check-in preview open after an admin
    # changes the event limits. Never start the full roster from that form.
    preview_submitted = "attendance_token" in request.POST
    if checked_in != preview_submitted or (
        checked_in
        and not cache_attendance.prepare_start(hunt, request.POST["attendance_token"])
    ):
        messages.error(request, _("Review the current check-ins before starting."))
        return redirect("crush_lu:cache_coach_dashboard", event_id=event_id)

    now = timezone.now()
    hunt.status = "live"
    hunt.started_at = now
    fields = ["status", "started_at", "updated_at"]
    if hunt.rotation_mode:
        hunt.rotation_roster = cache_rotations.roster(hunt)
        if not hunt.rotation_roster:
            if checked_in:
                transaction.set_rollback(True)
            messages.error(request, _("Check the two teams before starting."))
            return redirect("crush_lu:cache_coach_dashboard", event_id=event_id)
        fields.append("rotation_roster")
    hunt.save(update_fields=fields)

    for team in hunt.teams.all():
        _ensure_progress(hunt, team)

    transaction.on_commit(
        lambda: _broadcast_cache(hunt.id, "cache.status", {"status": "live"})
    )
    messages.success(request, _("The hunt is live — good luck to all teams!"))
    return redirect("crush_lu:cache_coach_dashboard", event_id=event_id)


@crush_login_required
@require_POST
@transaction.atomic
def cache_coach_finish(request, event_id):
    """Finish the hunt: live → finished. Standings freeze as they are."""
    hunt = _coach_hunt(event_id, request)
    if hunt is None:
        messages.error(request, _("You are not a coach for this event."))
        return redirect("crush_lu:dashboard")

    if hunt.rotation_mode:
        hunt = CacheHunt.objects.select_for_update().get(pk=hunt.pk)
    if not hunt.can_transition_to("finished"):
        messages.error(
            request,
            _("Cannot finish a hunt in status '%(status)s'.")
            % {"status": hunt.get_status_display()},
        )
        return redirect("crush_lu:cache_coach_dashboard", event_id=event_id)

    hunt.status = "finished"
    hunt.finished_at = timezone.now()
    hunt.rotation_roster = None
    hunt.save(update_fields=["status", "finished_at", "updated_at", "rotation_roster"])

    def notify_finished():
        _broadcast_cache(hunt.id, "cache.status", {"status": "finished"})
        _broadcast_standings(hunt)

    transaction.on_commit(notify_finished)
    messages.success(request, _("The hunt is finished."))
    return redirect("crush_lu:cache_coach_dashboard", event_id=event_id)


@crush_login_required
@require_POST
def cache_coach_mark_arrived(request, event_id):
    """The coach stands with the team and opens its stop when GPS will not."""
    hunt = _coach_hunt(event_id, request)
    if hunt is None:
        messages.error(request, _("You are not a coach for this event."))
        return redirect("crush_lu:dashboard")
    try:
        team_id = int(request.POST.get("team_id", ""))
        station_id = int(request.POST.get("station_id", ""))
    except ValueError:
        raise Http404
    team = cache_arrivals.mark_arrived(hunt, team_id, station_id)
    if team is None:
        messages.info(request, _("This team has already arrived or moved on."))
    else:
        # Phones without a GPS signal have no other prompt to refresh.
        _broadcast_cache(
            hunt.id,
            "cache.progress",
            {"team_id": team.pk, "team_name": team.name, "arrived": True},
        )
        messages.success(
            request, _("%(team)s is marked as arrived.") % {"team": team.name}
        )
    return redirect("crush_lu:cache_coach_dashboard", event_id=event_id)


@crush_login_required
@require_POST
def cache_coach_go_on(request, event_id):
    """The coach starts a round or sends the group on, as every player can."""
    hunt = _coach_hunt(event_id, request)
    if hunt is None:
        messages.error(request, _("You are not a coach for this event."))
        return redirect("crush_lu:dashboard")
    if not hunt.rotation_mode:
        raise Http404
    if not move_walk_on(hunt, **_tapped(request.POST)):
        messages.info(request, _("The group has already moved on."))
    return redirect("crush_lu:cache_coach_dashboard", event_id=event_id)


@crush_login_required
@require_POST
def cache_coach_auto_teams(request, event_id):
    """Split checked-in attendees without a team into teams of ≤ max size."""
    hunt = _coach_hunt(event_id, request)
    if hunt is None:
        messages.error(request, _("You are not a coach for this event."))
        return redirect("crush_lu:dashboard")

    if hunt.rotation_mode:
        if cache_rotations.assign_teams(hunt):
            messages.success(request, _("Eight players assigned."))
        else:
            messages.error(request, _("Check the two teams before starting."))
        return redirect("crush_lu:cache_coach_dashboard", event_id=event_id)

    if hunt.status == "finished":
        messages.error(request, _("The hunt has already finished."))
        return redirect("crush_lu:cache_coach_dashboard", event_id=event_id)

    registrations = list(
        EventRegistration.objects.filter(event=hunt.event, status="attended")
        .exclude(cache_memberships__hunt=hunt)
        .order_by("?")
    )
    if not registrations:
        # Nobody checked in yet — fall back to confirmed so teams can be
        # pre-formed before the doors open.
        registrations = list(
            EventRegistration.objects.filter(
                event=hunt.event, status__in=SEAT_HOLDING_STATUSES
            )
            .exclude(cache_memberships__hunt=hunt)
            .order_by("?")
        )
    if not registrations:
        messages.warning(request, _("No unassigned attendees to place in teams."))
        return redirect("crush_lu:cache_coach_dashboard", event_id=event_id)

    size = max(1, hunt.team_size_max)
    groups = _groups_without_blocks(registrations, size)
    num_teams = len(groups)
    existing = hunt.teams.count()

    created = 0
    for i, group in enumerate(groups):
        color = CacheTeam.COLOR_CHOICES[(existing + i) % len(CacheTeam.COLOR_CHOICES)][
            0
        ]
        team = CacheTeam.objects.create(
            hunt=hunt,
            name=_("Team %(number)d") % {"number": existing + i + 1},
            color=color,
        )
        for registration in group:
            CacheTeamMember.objects.create(
                hunt=hunt, team=team, registration=registration
            )
            created += 1
        if hunt.is_live:
            _ensure_progress(hunt, team)

    messages.success(
        request,
        _("Placed %(count)d attendees into %(teams)d teams.")
        % {"count": created, "teams": num_teams},
    )
    return redirect("crush_lu:cache_coach_dashboard", event_id=event_id)


@crush_login_required
@never_cache
def cache_coach_state_api(request, event_id):
    """Polling fallback for the coach dashboard (leaderboard + positions)."""
    hunt = _coach_hunt(event_id, request)
    if hunt is None:
        return JsonResponse({"ok": False, "error": "not_event_coach"}, status=403)
    positions = [
        {
            "team_id": p.team_id,
            "team_name": p.team.name,
            "team_color": p.team.color,
            "lat": float(p.last_lat) if p.last_lat is not None else None,
            "lng": float(p.last_lng) if p.last_lng is not None else None,
            "at": p.last_position_at.isoformat() if p.last_position_at else None,
        }
        for p in CacheTeamProgress.objects.filter(team__hunt=hunt).select_related(
            "team"
        )
    ]
    state = {
        "ok": True,
        "status": hunt.status,
        "leaderboard": hunt.get_serialized_leaderboard(),
        "positions": positions,
        "on_the_way": cache_arrivals.on_the_way(hunt),
    }
    if hunt.rotation_mode and hunt.is_live:
        state["rotation"] = cache_rotations.coach_snapshot(hunt)
    if (
        hunt.status == "draft"
        and hunt.event.is_published
        and cache_attendance.applies(hunt)
    ):
        state["checked_in_count"] = EventRegistration.objects.filter(
            event=hunt.event, status="attended"
        ).count()
    if hunt.status == "draft" and cache_private_rehearsal.is_host(hunt, request.user):
        state["rehearsal_count"] = cache_private_rehearsal.registrations(hunt).count()
    return JsonResponse(state)


@crush_login_required
def cache_coach_qr_sheet(request, event_id):
    """Printable A4 PDF of the hunt's QR-station codes — the coach-facing
    twin of the admin action (coaches aren't admin users, but they are
    the ones sticking codes to lampposts on event day)."""
    from .qr_utils import HAS_REPORTLAB, generate_cache_station_sheet

    hunt = _coach_hunt(event_id, request)
    if hunt is None:
        messages.error(request, _("You are not a coach for this event."))
        return redirect("crush_lu:dashboard")

    stations = [s for s in hunt.ordered_stations() if s.requires_qr]
    if not stations:
        messages.warning(
            request,
            _("No station of this hunt unlocks via QR — nothing to print."),
        )
        return redirect("crush_lu:cache_coach_dashboard", event_id=event_id)

    if not HAS_REPORTLAB:
        messages.warning(
            request,
            _(
                "PDF generation is unavailable on this server — download the "
                "QR images from the station admin instead."
            ),
        )
        return redirect("crush_lu:cache_coach_dashboard", event_id=event_id)

    pdf_bytes = generate_cache_station_sheet(
        stations,
        title=f"Crush Cache — {hunt.title}",
        # Print URLs for the host the coach is on — a sheet generated on a
        # test slot or localhost must not send players to production.
        domain=request.get_host(),
    )
    response = HttpResponse(pdf_bytes, content_type="application/pdf")
    response["Content-Disposition"] = (
        f'attachment; filename="crush-cache-{hunt.pk}-qr-sheet.pdf"'
    )
    return response


# =============================================================================
# Staging-only Field-Test / Rehearsal Hub (404 off staging & DEBUG=False)
# =============================================================================


def _private_rehearsal_view(view):
    """Keep rehearsal routes absent off staging, including before sign-in."""
    from .services.cache_rehearsal import cache_rehearsal_enabled

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not cache_rehearsal_enabled() or not _cache_enabled(request):
            raise Http404
        return view(request, *args, **kwargs)

    return wrapper


@_private_rehearsal_view
@coach_required
@require_POST
def cache_rehearsal_christmas(request):
    hunt = cache_private_rehearsal.prepare(request.coach)
    return redirect("crush_lu:cache_coach_dashboard", event_id=hunt.event_id)


@_private_rehearsal_view
@crush_login_required
@never_cache
@require_http_methods(["GET", "POST"])
@ratelimit(key="user", rate="10/m", method="POST", block=True)
def cache_rehearsal_join(request, event_id):
    hunt = _get_hunt_or_404(event_id, request=request)
    if not cache_private_rehearsal.is_private_rehearsal(hunt):
        raise Http404
    if request.method == "POST" and cache_private_rehearsal.join(
        hunt, request.user, request.POST.get("code", "")
    ):
        return redirect("crush_lu:cache_lobby", event_id=hunt.event_id)
    return TemplateResponse(
        request,
        "crush_lu/cache/rehearsal_join.html",
        {
            "event": hunt.event,
            "registered": _get_registration(hunt, request.user) is not None,
            "join_error": request.method == "POST",
        },
    )


@_private_rehearsal_view
@coach_required
@require_POST
def cache_rehearsal_arrive(request, event_id):
    hunt = _get_hunt_or_404(event_id, request=request)
    cache_private_rehearsal.simulate_arrival(
        hunt, request.user, request.POST.get("station_id")
    )
    return redirect("crush_lu:cache_coach_dashboard", event_id=event_id)


def _cache_rehearsal_view(view_func):
    """404 off staging before login redirect; then allow active coaches or active practice members."""
    from .services.cache_rehearsal import (
        cache_rehearsal_enabled,
        resolve_rehearsal_actor,
    )

    @crush_login_required
    def _login_gated(request, *args, **kwargs):
        actor = resolve_rehearsal_actor(request)
        if actor is None:
            messages.error(
                request, _("Crush Cache field-test is only open to active coaches.")
            )
            return redirect("crush_lu:dashboard")
        request.rehearsal_coach_user = actor[1]
        request.rehearsal_is_practice = actor[0].pk != actor[1].pk
        return view_func(request, *args, **kwargs)

    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if cache_access.production_scope() or not cache_rehearsal_enabled():
            raise Http404
        return _login_gated(request, *args, **kwargs)

    return wrapper


def _rehearsal_unlock_label(stations):
    modes = {s.unlock_mode for s in stations}
    if not modes:
        return _("Open")
    if modes == {"gps"}:
        return "GPS"
    if modes == {"gps_qr"}:
        return "GPS + QR"
    if modes == {"qr"}:
        return "QR"
    if "gps_qr" in modes or ({"gps", "qr"} <= modes):
        return "GPS + QR"
    if "gps" in modes:
        return "GPS"
    if "qr" in modes:
        return "QR"
    return _("Open")


def _rehearsal_hunt_card(hunt, user, subtitle=None):
    stations = list(hunt.ordered_stations())
    membership = (
        CacheTeamMember.objects.filter(hunt=hunt, registration__user=user)
        .select_related("team", "team__progress", "team__progress__current_station")
        .first()
    )
    progress = None
    is_stale_day = False
    if membership:
        try:
            progress = membership.team.progress
        except CacheTeamProgress.DoesNotExist:
            progress = None
        if progress and progress.started_at is not None:
            is_stale_day = timezone.localdate(progress.started_at) < timezone.localdate(
                timezone.now()
            )
    return {
        "hunt": hunt,
        "event": hunt.event,
        "subtitle": subtitle or hunt.event.location,
        "station_count": len(stations),
        "has_qr": any(s.requires_qr for s in stations),
        "unlock_label": _rehearsal_unlock_label(stations),
        "membership": membership,
        "team": membership.team if membership else None,
        "progress": progress,
        "is_stale_day": is_stale_day,
    }


@_cache_rehearsal_view
@require_GET
def cache_rehearsal_hub(request):
    """Staging-only hub listing all preset & existing Crush Caches ready to test today."""
    from .services.cache_rehearsal import (
        ensure_all_preset_rehearsal_hunts,
        list_existing_staging_hunts,
    )

    seeded = ensure_all_preset_rehearsal_hunts(request.rehearsal_coach_user)
    preset_cards = [
        _rehearsal_hunt_card(
            hunt,
            request.user,
            subtitle=f"{preset['location']} — {preset['address']}",
        )
        for _key, preset, hunt in seeded
    ]
    preset_event_ids = {hunt.event_id for _key, _preset, hunt in seeded}
    existing_cards = [
        _rehearsal_hunt_card(hunt, request.user)
        for hunt in list_existing_staging_hunts(preset_event_ids)
    ]

    return TemplateResponse(
        request,
        "crush_lu/cache/rehearsal.html",
        {
            "preset_cards": preset_cards,
            "existing_cards": existing_cards,
            "cache_flag_enabled": getattr(settings, "CRUSH_CACHE_ENABLED", False),
            "ios_suppressed": ios_cache_suppressed(request),
            "rehearsal_is_practice": request.rehearsal_is_practice,
            "rehearsal_is_coach": not request.rehearsal_is_practice,
        },
    )


@_cache_rehearsal_view
@require_POST
def cache_rehearsal_play(request, event_id):
    """Ensure live state + daily reset + personal team, then jump straight into play."""
    from .services.cache_rehearsal import enter_solo_play

    hunt = _get_hunt_or_404(event_id, request=request)
    if hunt.rotation_mode:
        raise Http404
    _team, did_reset = enter_solo_play(hunt, request.user)
    if did_reset:
        messages.info(request, _("New day — your run was reset to Station 1."))
    return redirect("crush_lu:cache_play", event_id=event_id)


@_cache_rehearsal_view
@require_POST
def cache_rehearsal_lobby(request, event_id):
    """Prepare the user to join or create a multi-coach team in the Lobby."""
    from .services.cache_rehearsal import enter_lobby_mode

    hunt = _get_hunt_or_404(event_id, request=request)
    if hunt.rotation_mode:
        raise Http404
    enter_lobby_mode(hunt, request.user, leave_solo=True)
    return redirect(f"{reverse('crush_lu:cache_lobby', args=[event_id])}?view=lobby")


@_cache_rehearsal_view
@require_POST
def cache_rehearsal_reset(request, event_id):
    """Reset only the requesting user's team progress back to Station 1."""
    from .services.cache_rehearsal import keep_hunt_daily_active, reset_team_run

    hunt = _get_hunt_or_404(event_id, request=request)
    if hunt.rotation_mode:
        raise Http404
    keep_hunt_daily_active(hunt)
    membership = (
        CacheTeamMember.objects.filter(hunt=hunt, registration__user=request.user)
        .select_related("team")
        .first()
    )
    if membership is not None:
        reset_team_run(hunt, membership.team)
        messages.success(request, _("Your run has been reset to Station 1."))
    else:
        messages.info(
            request, _("You have not joined this hunt yet — press Play to start.")
        )
    if request.POST.get("next") == "play" and membership is not None:
        return redirect("crush_lu:cache_play", event_id=event_id)
    return redirect("crush_lu:cache_rehearsal")
