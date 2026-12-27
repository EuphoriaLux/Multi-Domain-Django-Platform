"""
Crush Connect Event Lobby views — the protected live photo grid.

Spec: ai-memory-hub/specs/2026-07-17-crush-connect-event-lobby-design.md
(§7 UX, §11 HTTP/realtime contract, §13 privacy invariants).

All business rules live in ``services.event_lobby``; these views only
authenticate, authorize, shape JSON, and broadcast refetch hints. Identity
contract: every client-visible payload addresses participants by their opaque
event-scoped handle; first names appear only for the viewer's own authorized
mutual reveals. WebSocket broadcasts carry no identity at all — they are
refetch hints, never the source of truth (§11.1).
"""

import json
import logging
import mimetypes
from urllib.parse import quote

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.contrib import messages
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_POST

from .decorators import crush_login_required, ratelimit
from .models import (
    ConfirmedEncounterRemovalRequest,
    EventLobbyParticipation,
    EventRegistration,
    MeetupEvent,
    UserReport,
)
from .services.event_lobby import (
    GATE_NO_MEMBERSHIP,
    GATE_NOT_ONBOARDED,
    GATE_PHOTO_IN_REVIEW,
    GATE_PHOTO_REVISION,
    LobbyAccessError,
    PHASE_LIVE,
    PHASE_RECAP,
    block_participant,
    confirm_meeting,
    eligible_participations,
    encounter_counterpart,
    event_lobby_phase,
    get_mutuals,
    get_people_ive_met,
    get_recap_roster,
    get_roster,
    handle_checkin,
    hidden_encounter_user_ids,
    incoming_confirmation_count,
    incoming_signal_count,
    lobby_feature_enabled,
    lobby_state,
    may_learn_lobby_exists,
    participant_gate,
    recap_state,
    report_participant,
    send_meet_signal,
    submit_encounter_removal_request,
    viewer_participation,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Broadcast helpers — sanitized refetch hints only (§11.1)
# ---------------------------------------------------------------------------


def _group_send(group, msg_type, data):
    channel_layer = get_channel_layer()
    if not channel_layer:
        return
    try:
        async_to_sync(channel_layer.group_send)(group, {"type": msg_type, "data": data})
    except Exception:
        logger.exception("Failed to broadcast %s to %s", msg_type, group)


def broadcast_participant_joined(event_id, onboarded=False):
    """Event-wide neutral join hint (§7.5): no identity, clients refetch. The
    ``onboarded`` flag only selects which neutral copy the client shows."""
    _group_send(
        f"event_lobby_{event_id}",
        "lobby.joined",
        {"onboarded": bool(onboarded)},
    )


def _notify_lobby_user(event_id, user_id, msg_type, data):
    """Private per-user hint (counter changes, mutual reveal) — §11.1."""
    _group_send(f"event_lobby_{event_id}_user_{user_id}", msg_type, data)


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------


def _get_lobby_event(event_id):
    """Fetch the event without leaking lobby existence for bad ids (§5.3)."""
    if not lobby_feature_enabled():
        raise Http404("Event lobby not available")
    return get_object_or_404(
        MeetupEvent, pk=event_id, is_published=True, is_cancelled=False
    )


def _user_is_active_coach(user):
    """Same coach check ``views_quiz.quiz_live_view`` uses for its coach
    viewer mode: any active CrushCoach (the coach panel itself is gated by
    ``coach_required`` without a per-event assignment check)."""
    from .models import CrushCoach

    return CrushCoach.objects.filter(user=user, is_active=True).exists()


def _render_coach_preview(request, event, phase, now):
    """Read-only view of the live lobby for the coach running the event."""
    # Live only — coaches do not get member recap participation.
    if phase != PHASE_LIVE:
        return render(
            request,
            "crush_lu/event_lobby/lobby_closed.html",
            {"event": event, "phase": phase},
        )
    context = {
        "event": event,
        "participation": None,
        "state": lobby_state(request.user, event, now),
        "roster": get_roster(request.user, event),
        "mutuals": get_mutuals(request.user, event),
        # No socket: EventLobbyConsumer._can_join requires a participation, so
        # the connection would only be opened to be closed (5 bounded retries
        # of noise). The 15s poll carries the preview.
        "ws_path": "",
        # Renders the page read-only: no signal ledger, inert tiles, and a
        # coach-specific ended state instead of the member recap CTA (#715 —
        # the 15s poll flips the panel to "ended" under a coach who left the
        # tab open, and the member CTA would reload straight into
        # lobby_closed). Without it the coach sees a full "3 signals left" UI
        # whose every action 403s, and the 403 makes event-lobby.js
        # revokeAccess() the page.
        "coach_preview": True,
    }
    response = render(request, "crush_lu/event_lobby/lobby.html", context)
    response["Cache-Control"] = "private, no-store"
    return response


# What ``enter_lobby`` lets a member into.
LOBBY_LIVE = "live"
LOBBY_RECAP = "recap"
LOBBY_CLOSED = "closed"
LOBBY_LOCKED = "locked"
LOBBY_PREVIEW = "preview"


def enter_lobby(user, event, now):
    """Admit ``user`` to the lobby as far as they may go. The page below and
    the member app (``api_member_app_lobby``) both start here.

    Returns ``(kind, detail)``: the participation for a live lobby or a recap,
    the gate reason for a locked one, else None.

    Attendance is the hard wall: guests without an ``attended`` registration
    get a plain 404 and can never infer the lobby exists (§5.3). Checked-in
    members who fail the Connect gate see only the onboarding CTA — never the
    roster or any participant count.

    One exemption: an active coach gets a read-only preview of the live lobby
    so they can see what members see while running the event. The preview
    never creates a participation, and the signal API still requires one, so
    a coach cannot interact with the lobby — only view it."""
    phase = event_lobby_phase(event, now)
    is_coach = _user_is_active_coach(user)

    registration = EventRegistration.objects.filter(
        event=event, user=user, status="attended"
    ).first()
    if registration is None:
        if not is_coach:
            raise Http404("Event lobby not available")
        return LOBBY_PREVIEW, None

    ok, gate_reason = participant_gate(user)
    if not ok:
        # A coach who checked themselves in at the door is still a coach:
        # attendance must not cost them the preview and hand them the member
        # lock page (or a 404) instead.
        #
        # Precedence, settled in #718 (raised on #715) — NOT an oversight:
        # coach status beats attendance only *here*, where the member path
        # has nothing left to offer but a lock page. A coach who ALSO clears
        # the Connect gate never reaches this branch: they fall through to
        # the participant path below and get the full member lobby, signals
        # included. At an event they both work and attend they are a member
        # like any other, and that is the intended behaviour. If that ever
        # has to change, the fix is to test ``is_coach`` *before* the
        # registration lookup above — not to widen this branch.
        if is_coach:
            return LOBBY_PREVIEW, None
        # §5.3: only a LuxID-capable, approved guest may even learn a lobby
        # exists. A plain non-Connect attendee gets the same 404 as someone
        # who never checked in — the CTA must not advertise the feature.
        if not may_learn_lobby_exists(user):
            raise Http404("Event lobby not available")
        return LOBBY_LOCKED, gate_reason

    # Idempotent self-heal (§10: evaluate/create participation is idempotent):
    # covers members whose check-in predates the feature rollout, and — since
    # #741 — anyone admitted during the recap. Creation is open for the whole
    # live phase *and* the recap, so this is the single point that admits a
    # late joiner; it still returns None once the lobby is closed.
    participation, created = handle_checkin(registration)
    if created:
        broadcast_participant_joined(event.pk)
    if participation is None:
        participation = EventLobbyParticipation.objects.filter(
            event=event, user=user
        ).first()

    # Recap phase (§7.7): the live lobby is closed, but an attended member who
    # clears the gate has recap access — whether they joined while live or were
    # admitted just now by the self-heal above (#741).
    if phase == PHASE_RECAP and participation is not None:
        return LOBBY_RECAP, participation
    if phase != PHASE_LIVE or participation is None:
        # Closed, or a member who is no longer admissible (§5.3).
        return LOBBY_CLOSED, None
    return LOBBY_LIVE, participation


def locked_card(event, gate_reason, phase):
    """What a checked-in member who can't enter yet has to do first."""
    if gate_reason in (GATE_PHOTO_REVISION, GATE_PHOTO_IN_REVIEW):
        lobby_url = reverse("crush_lu:event_lobby", args=[event.pk])
        path = (
            reverse("crush_lu:edit_profile")
            + f"?section=photos&next={quote(lobby_url, safe='')}"
        )
        if gate_reason == GATE_PHOTO_REVISION:
            text = _(
                "A coach requested an updated photo. Please upload a clear photo of yourself."
            )
            button = _("Update photo")
        else:
            text = _(
                "A coach is checking your new photo. Others in the lobby see you, and you see them, as soon as it is approved."
            )
            button = _("View my photos")
        return {
            "title": _("Profile photo review"),
            "text": text,
            "button": button,
            "path": path,
        }

    if phase == PHASE_RECAP:
        text = _(
            "Finish Crush Connect now to join this event's open recap and confirm who you met."
        )
    else:
        text = _(
            "The Event Lobby is where checked-in Crush Connect members can quietly signal who they'd like to meet tonight. Complete your Crush Connect profile before the event ends and you'll join instantly."
        )
    if gate_reason in (GATE_NOT_ONBOARDED, GATE_NO_MEMBERSHIP):
        button = _("Finish Crush Connect")
        path = reverse("crush_lu:crush_connect_onboarding") + f"?event_id={event.pk}"
    else:
        button = _("About Crush Connect")
        path = reverse("crush_lu:crush_connect_teaser")
    return {
        "title": _("Finish Crush Connect to join the Event Lobby"),
        "text": text,
        "button": button,
        "path": path,
    }


@crush_login_required
def event_lobby(request, event_id):
    """The lobby page (§7.2), or what ``enter_lobby`` allows instead."""
    event = _get_lobby_event(event_id)
    now = timezone.now()
    phase = event_lobby_phase(event, now)
    kind, detail = enter_lobby(request.user, event, now)
    if kind == LOBBY_PREVIEW:
        return _render_coach_preview(request, event, phase, now)
    if kind == LOBBY_LOCKED:
        return render(
            request,
            "crush_lu/event_lobby/lobby_locked.html",
            {"event": event, "card": locked_card(event, detail, phase)},
        )
    if kind == LOBBY_CLOSED:
        return render(
            request,
            "crush_lu/event_lobby/lobby_closed.html",
            {"event": event, "phase": phase},
        )

    context = {
        "event": event,
        "participation": detail,
        "ws_path": f"/ws/event-lobby/{event.pk}/",
    }
    if kind == LOBBY_RECAP:
        template = "crush_lu/event_lobby/recap.html"
        context.update(
            {
                "state": recap_state(request.user, event, now),
                "roster": get_recap_roster(request.user, event),
            }
        )
    else:
        template = "crush_lu/event_lobby/lobby.html"
        context.update(
            {
                "state": lobby_state(request.user, event, now),
                "roster": get_roster(request.user, event),
                "mutuals": get_mutuals(request.user, event),
                "report_reasons": UserReport.REASON_CHOICES,
            }
        )
    response = render(request, template, context)
    # §13: the roster must never be cacheable.
    response["Cache-Control"] = "private, no-store"
    return response


@crush_login_required
def people_ive_met(request):
    """The permanent "People I've Met" collection (§7.8). One flat
    chronological list; current photo + first name only. Non-participants of
    the feature (or deactivated members) simply see an empty collection."""
    if not lobby_feature_enabled():
        raise Http404("Not found")
    entries = get_people_ive_met(request.user)
    response = render(
        request,
        "crush_lu/event_lobby/people_ive_met.html",
        {"people": entries},
    )
    response["Cache-Control"] = "private, no-store"
    return response


@crush_login_required
def event_lobby_person(request, user_id):
    """The full current Crush Connect profile reached from a People I've Met
    entry (§7.8). Authorized by an active permanent encounter — never an
    unguessable id (§13). Opens no chat, contact request, or Spark."""
    if not lobby_feature_enabled():
        raise Http404("Not found")
    other = encounter_counterpart(request.user, user_id)
    if other is None:
        raise Http404("Not found")
    membership = getattr(other, "crush_connect_membership", None)
    from .services.photo_framing import primary_photo_positions

    response = render(
        request,
        "crush_lu/event_lobby/person_profile.html",
        {
            "person": other,
            "profile": other.crushprofile,
            "photo_focus": primary_photo_positions(request.user, [other.pk]).get(
                other.pk, ""
            ),
            "membership": membership,
            "removal_reasons": ConfirmedEncounterRemovalRequest.REASON_CHOICES,
        },
    )
    response["Cache-Control"] = "private, no-store"
    return response


@crush_login_required
@ratelimit(key="user", rate="200/m", method="GET")
@require_GET
def event_lobby_person_photo(request, user_id):
    """Serve a People I've Met photo through current pair authorization.

    Unlike the generic profile-photo route, this endpoint rechecks the active
    encounter, blocks/removals, and both members' current Connect eligibility
    on every request. The image is proxied instead of redirected to a durable
    storage URL and is never cacheable after a safety state change.
    """
    if not lobby_feature_enabled():
        raise Http404("Photo not found")
    other = encounter_counterpart(request.user, user_id)
    if other is None:
        raise Http404("Photo not found")

    from .services.photo_publication import photo_for_viewer

    # Coaches see the live upload; members only the published (approved)
    # file, which also hides a moderated or held photo.
    photo = photo_for_viewer(
        request.user,
        other.crushprofile,
        "photo_1",
        privileged=_user_is_active_coach(request.user) or request.user.is_superuser,
    )
    if not photo:
        raise Http404("Photo not found")
    try:
        photo.open("rb")
        content = photo.read()
    except Exception:
        logger.exception("Error serving encounter-authorized profile photo")
        raise Http404("Photo not found") from None
    finally:
        photo.close()

    content_type = mimetypes.guess_type(photo.name)[0] or "application/octet-stream"
    response = HttpResponse(content, content_type=content_type)
    response["Content-Disposition"] = "inline"
    response["Cache-Control"] = "private, no-store"
    return response


@crush_login_required
@ratelimit(key="user", rate="10/h", method="POST")
@require_POST
def event_lobby_remove_person(request, user_id):
    """Immediately hide an encounter and open its private Support review."""
    if not lobby_feature_enabled():
        raise Http404("Not found")

    try:
        submit_encounter_removal_request(
            request.user,
            str(user_id),
            request.POST.get("reason", ""),
            request.POST.get("details", ""),
        )
    except LobbyAccessError as exc:
        if exc.code == "invalid_reason":
            messages.error(request, _("Please select a valid reason."))
            return redirect("crush_lu:event_lobby_person", user_id=user_id)
        raise Http404("Not found") from None

    messages.success(
        request,
        _("This person is now hidden. Support will review your private request."),
    )
    return redirect("crush_lu:event_lobby_people")


# ---------------------------------------------------------------------------
# JSON APIs (called from event-lobby.js via {% url %} data attributes)
# ---------------------------------------------------------------------------


@crush_login_required
@ratelimit(key="user", rate="120/m", method="GET")
@require_GET
def lobby_state_api(request, event_id):
    """Authoritative state + roster + mutuals for the polling fallback and
    post-broadcast refetches (§11). Never contains pre-mutual identity."""
    event = _get_lobby_event(event_id)
    participation = viewer_participation(request.user, event)
    now = timezone.now()
    phase = event_lobby_phase(event, now)
    if participation is None:
        # Coach preview (read-only): an active coach may poll live state so
        # the preview page stays in sync; recap rosters stay member-only and
        # signal sending still requires a participation row.
        if not _user_is_active_coach(request.user):
            return JsonResponse({"ok": False, "error": "forbidden"}, status=403)
        if phase == PHASE_LIVE:
            payload = {
                "ok": True,
                "state": lobby_state(request.user, event, now),
                "roster": get_roster(request.user, event),
                "mutuals": [],
            }
        else:
            payload = {
                "ok": True,
                "state": {"phase": phase},
                "roster": [],
                "mutuals": [],
            }
        response = JsonResponse(payload)
        response["Cache-Control"] = "private, no-store"
        return response

    if phase == PHASE_LIVE:
        payload = {
            "ok": True,
            "state": lobby_state(request.user, event, now),
            "roster": get_roster(request.user, event),
            "mutuals": get_mutuals(request.user, event),
        }
    elif phase == PHASE_RECAP:
        # §7.6: at the exact end the live roster is replaced by the recap grid.
        payload = {
            "ok": True,
            "state": recap_state(request.user, event, now),
            "roster": get_recap_roster(request.user, event),
            "mutuals": [],
        }
    else:
        # §13/§18: once the recap closes (or the event is cancelled) the
        # feature stops answering — expired quotas and anonymous counters
        # must not stay visible to ex-participants.
        payload = {
            "ok": True,
            "state": {"phase": phase},
            "roster": [],
            "mutuals": [],
        }
    response = JsonResponse(payload)
    response["Cache-Control"] = "private, no-store"
    return response


@crush_login_required
@ratelimit(key="user", rate="60/m", method="POST")
@require_POST
def lobby_confirm_api(request, event_id):
    """Confirm a real-world meeting during the recap (§7.7). CSRF-protected
    POST; the server re-derives phase inside the service transaction."""
    event = _get_lobby_event(event_id)

    try:
        data = json.loads(request.body)
        handle = str(data["handle"])
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "bad_payload"}, status=400)

    result = confirm_met(request.user, event, handle)
    outcome = result.get("result")

    if outcome in ("feature_disabled", "not_participant"):
        return JsonResponse({"ok": False, "error": outcome}, status=403)
    if outcome == "unknown_participant":
        return JsonResponse({"ok": False, "error": outcome}, status=404)

    result["ok"] = True
    response = JsonResponse(result)
    response["Cache-Control"] = "private, no-store"
    return response


def confirm_met(user, event, handle):
    """``confirm_meeting`` plus the private hint to the other person."""
    result = confirm_meeting(user, event, handle)
    # Server-side routing data only — it must never reach the client (§13).
    recipient_user_id = result.pop("recipient_user_id", None)
    if recipient_user_id is not None and result["result"] == "confirmed":
        _push_confirmation_counter(event, recipient_user_id)
    elif recipient_user_id is not None and result["result"] == "encounter":
        # Private hint; the counterpart's client refetches authoritative state.
        _notify_lobby_user(event.pk, recipient_user_id, "lobby.encounter", {})
    return result


def _push_confirmation_counter(event, recipient_user_id):
    """Push the recipient's fresh exact anonymous confirmation count (§7.7)."""
    from django.contrib.auth.models import User

    try:
        recipient = User.objects.get(pk=recipient_user_id)
    except User.DoesNotExist:
        return
    _notify_lobby_user(
        event.pk,
        recipient_user_id,
        "lobby.counter",
        {"incoming_confirmations": incoming_confirmation_count(recipient, event)},
    )


@crush_login_required
@ratelimit(key="user", rate="30/m", method="POST")
@require_POST
def lobby_signal_api(request, event_id):
    """Send one irrevocable meet signal (§7.3). CSRF-protected POST; the
    server re-derives phase/quota inside the service transaction (§6)."""
    event = _get_lobby_event(event_id)

    try:
        data = json.loads(request.body)
        handle = str(data["handle"])
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "bad_payload"}, status=400)

    result = send_signal(request.user, event, handle)
    outcome = result.get("result")

    if outcome in ("feature_disabled", "not_participant"):
        return JsonResponse({"ok": False, "error": outcome}, status=403)
    if outcome == "unknown_participant":
        return JsonResponse({"ok": False, "error": outcome}, status=404)

    result["ok"] = True
    response = JsonResponse(result)
    response["Cache-Control"] = "private, no-store"
    return response


def send_signal(user, event, handle):
    """``send_meet_signal`` plus the private hint to the other person."""
    result = send_meet_signal(user, event, handle)
    # Server-side routing data only — it must never reach the client (§13).
    recipient_user_id = result.pop("recipient_user_id", None)
    if recipient_user_id is not None and result["result"] == "sent":
        _push_counter_update(event, recipient_user_id)
    elif recipient_user_id is not None and result["result"] == "mutual":
        # Private hint; the recipient's client refetches and renders the
        # reveal from the authoritative state API (§11.1 — no identity in
        # broadcast payloads).
        _notify_lobby_user(event.pk, recipient_user_id, "lobby.mutual", {})
    return result


_SAFETY_DENIED = ("feature_disabled", "not_participant", "phase_closed")


def _safety_response(result):
    """Shape a report/block outcome. Never carries who the handle belongs to."""
    outcome = result.pop("result")
    if outcome in _SAFETY_DENIED:
        return JsonResponse({"ok": False, "error": outcome}, status=403)
    if outcome == "unknown_participant":
        return JsonResponse({"ok": False, "error": outcome}, status=404)
    response = JsonResponse({"ok": True, "result": outcome, **result})
    response["Cache-Control"] = "private, no-store"
    return response


@crush_login_required
@ratelimit(key="user", rate="20/h", method="POST")
@require_POST
def lobby_report_api(request, event_id):
    """Report a participant by opaque handle (same limit as ``report_user``)."""
    event = _get_lobby_event(event_id)

    try:
        data = json.loads(request.body)
        handle = str(data["handle"])
        reason = str(data.get("reason") or "other")
        details = str(data.get("details") or "")
        also_block = data.get("also_block") is True
    except (json.JSONDecodeError, KeyError, TypeError, ValueError, AttributeError):
        return JsonResponse({"ok": False, "error": "bad_payload"}, status=400)

    return _safety_response(
        report_participant(
            request.user, event, handle, reason, details, also_block=also_block
        )
    )


@crush_login_required
@ratelimit(key="user", rate="30/h", method="POST")
@require_POST
def lobby_block_api(request, event_id):
    """Block a revealed participant by handle (same limit as ``block_user``)."""
    event = _get_lobby_event(event_id)

    try:
        handle = str(json.loads(request.body)["handle"])
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "bad_payload"}, status=400)

    return _safety_response(block_participant(request.user, event, handle))


def _push_counter_update(event, recipient_user_id):
    """Push the recipient's fresh exact anonymous count privately (§7.4)."""
    from django.contrib.auth.models import User

    try:
        recipient = User.objects.get(pk=recipient_user_id)
    except User.DoesNotExist:
        return
    _notify_lobby_user(
        event.pk,
        recipient_user_id,
        "lobby.counter",
        {"incoming_count": incoming_signal_count(recipient, event)},
    )


# ---------------------------------------------------------------------------
# Roster-authorized photo serving (§7.2 / §13)
# ---------------------------------------------------------------------------


@crush_login_required
@ratelimit(key="user", rate="200/m", method="GET")
@require_GET
def lobby_photo(request, event_id, handle):
    """Serve a participant's current primary photo, authorizing the REQUESTING
    VIEWER against the event roster (§7.2) — never an unguessable URL alone.
    Addressed by opaque handle so no durable user id appears in the URL (§13,
    unlike the general ``serve_profile_photo`` route)."""
    event = _get_lobby_event(event_id)

    if viewer_participation(request.user, event) is None:
        # Coach preview (see ``event_lobby``): without this the coach gets a
        # grid of broken images, which is the one thing the preview exists to
        # show. Narrower than the page it serves — live phase only, where the
        # preview is the only coach surface that renders these URLs.
        if not (
            _user_is_active_coach(request.user)
            and event_lobby_phase(event) == PHASE_LIVE
        ):
            raise Http404("Photo not found")
    # Photos stay retrievable through live AND recap (the recap grid is
    # photo-only, §7.7); everything closes with the recap window.
    if event_lobby_phase(event) not in (PHASE_LIVE, "recap"):
        raise Http404("Photo not found")

    target = eligible_participations(event).filter(handle=handle).first()
    if target is None:
        raise Http404("Photo not found")
    from .services.blocking import is_blocked_pair

    if target.user_id != request.user.pk and (
        is_blocked_pair(request.user, target.user)
        or target.user_id in hidden_encounter_user_ids(request.user)
    ):
        # Indistinguishable from an unknown handle — blocks aren't probeable.
        raise Http404("Photo not found")

    # Lobby authorization stays authoritative; add only the moderation rule,
    # since the generic route has different pair-authorization requirements.
    from .services.photo_publication import photo_for_viewer

    photo = photo_for_viewer(
        request.user,
        target.user.crushprofile,
        "photo_1",
        privileged=_user_is_active_coach(request.user) or request.user.is_superuser,
    )
    if not photo:
        raise Http404("Photo not found")

    # Proxy the image through this authorized view instead of redirecting to
    # a reusable storage URL: an Azure SAS link would keep working for its
    # whole lifetime after a block/exclusion/removal or an attendance
    # correction, defeating immediate revocation (§13). Mirrors
    # ``event_lobby_person_photo``; works for both local and blob storage.
    try:
        photo.open("rb")
        content = photo.read()
    except Exception:
        logger.exception("Error serving lobby photo for event %s", event.pk)
        raise Http404("Photo not found") from None
    finally:
        photo.close()

    content_type = mimetypes.guess_type(photo.name)[0] or "application/octet-stream"
    response = HttpResponse(content, content_type=content_type)
    response["Content-Disposition"] = "inline"
    # §13: private browser micro-cache only — every new request re-authorizes,
    # and no shareable URL ever leaves the server.
    response["Cache-Control"] = "private, no-store"
    return response
