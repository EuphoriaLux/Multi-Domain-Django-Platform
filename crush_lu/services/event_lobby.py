"""
Event Lobby service layer — eligibility, phase math, roster shaping, and the
irrevocable meet-signal loop.

Spec: ai-memory-hub/specs/2026-07-17-crush-connect-event-lobby-design.md
(§5 eligibility, §6 time/state model, §7.2–7.8 live lobby / recap / People
I've Met, §9–10 domain model and service boundaries, §13 privacy invariants).

Every rule lives here — not in templates, consumers, or the check-in endpoint
(§10). All functions re-derive phase and eligibility from server time and
current rows; broadcasts are hints, never the source of truth.

Identity shaping contract (§13): functions that feed client-visible payloads
return opaque participation handles and — only for an authorized mutual pair —
the first name. They never return durable user ids, usernames, or profile
fields for pre-mutual participants.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from crush_lu.request_memo import remember

from .blocking import apply_block, blocked_user_ids, is_blocked_pair
from .user_reports import file_user_report

logger = logging.getLogger(__name__)

# §2/§6: the recap opens at the exact scheduled end and closes exactly 48h later.
RECAP_WINDOW_HOURS = 48

PHASE_LIVE = "live"
PHASE_RECAP = "recap"
PHASE_CLOSED = "closed"

# participant_gate denial reasons (service codes, never user-facing copy)
GATE_OK = "ok"
GATE_NO_MEMBERSHIP = "no_membership"
GATE_NOT_ONBOARDED = "not_onboarded"
GATE_EXCLUDED = "excluded"
GATE_PAUSED = "paused"
GATE_NOT_VERIFIED = "profile_not_verified"
GATE_NO_LUXID = "no_luxid"
GATE_NO_PHOTO_CONSENT = "no_photo_consent"
GATE_NO_PHOTO = "no_photo"
GATE_PHOTO_REVISION = "photo_revision"
GATE_PHOTO_IN_REVIEW = "photo_in_review"


class LobbyAccessError(Exception):
    """Private service-layer denial with a stable, non-identifying code."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def lobby_feature_enabled() -> bool:
    """§17 Phase A: one global rollout flag (never a per-event switch), on top
    of the Crush Connect launch-phase policy (§5.1 item 10)."""
    from crush_lu.connect_phase import candidate_access_open

    return bool(
        getattr(settings, "CRUSH_EVENT_LOBBY_ENABLED", False)
        and candidate_access_open()
    )


def event_lobby_phase(event, now=None) -> str:
    """Derive the lobby phase from server time (§6 — derived, never stored).

    ``live``   : until the exact scheduled end (``date_time + duration``).
                 Live access before the official start is fine — check-in
                 already proves the member is at the venue.
    ``recap``  : from the exact end until exactly 48 hours later.
    ``closed`` : afterwards, and always for cancelled/unpublished events (§16).
    """
    now = now or timezone.now()
    if event.is_cancelled or not event.is_published:
        return PHASE_CLOSED
    end = event.end_time
    if now < end:
        return PHASE_LIVE
    if now < end + timedelta(hours=RECAP_WINDOW_HOURS):
        return PHASE_RECAP
    return PHASE_CLOSED


def _admission_lookback() -> timedelta:
    """How far back a DB pre-filter must reach to catch every still-open lobby.

    ``end_time`` is a Python property, so candidate queries filter on
    ``date_time`` and derive the exact end afterwards. The window therefore has
    to cover the longest event the model permits *plus* the recap that follows
    it — `MeetupEvent.MAX_DURATION_MINUTES` is 7 days, so a legal event can
    still be in recap 9 days after it started. The previous flat 7-day cutoff
    silently dropped anyone finishing onboarding late in a long event's recap.
    """
    from crush_lu.models.events import MAX_EVENT_DURATION_MINUTES

    return timedelta(minutes=MAX_EVENT_DURATION_MINUTES) + timedelta(
        hours=RECAP_WINDOW_HOURS
    )


def lobby_admission_open(event, now=None) -> bool:
    """§5.3 (#741): may an attended member still be admitted to this lobby?

    Admission stays open for as long as the lobby exists at all — the whole
    live phase *and* the 48h recap. It is derived from the phase rather than
    compared against ``end_time`` directly so that the admission rule and the
    phase can never disagree.

    Why it is not the exact scheduled end: ``end_time`` is a pure property of
    ``date_time + duration_minutes``, so a single mis-set duration silently
    voided both the lobby and the recap for everyone who checked in or
    finished onboarding after it, with no backfill. Late joiners land in the
    recap — never in a live lobby that has already closed — so no live-phase
    invariant moves.
    """
    return event_lobby_phase(event, now) != PHASE_CLOSED


def participant_gate(user) -> tuple[bool, str]:
    """§5.1 conditions 4–9: is this user an active, lobby-capable Crush
    Connect member *right now*? (Conditions 1–3 — auth, attendance, event
    state — are per-request/per-event and checked by the callers.)

    Premium, an assigned coach, and dating preferences are deliberately NOT
    part of this gate (§5.1).
    """
    membership = getattr(user, "crush_connect_membership", None)
    if membership is None:
        return False, GATE_NO_MEMBERSHIP
    if membership.onboarded_at is None:
        return False, GATE_NOT_ONBOARDED
    if membership.excluded_by_coach:
        return False, GATE_EXCLUDED
    if membership.is_paused:
        return False, GATE_PAUSED

    profile = getattr(user, "crushprofile", None)
    if (
        profile is None
        or not profile.is_active
        or profile.verification_status != "verified"
    ):
        return False, GATE_NOT_VERIFIED
    if profile.photo_review_status == "flagged_fake":
        # Same as a coach exclusion even once staff lift the exclusion: the
        # flag is sticky, so never invite a photo swap that cannot clear it.
        return False, GATE_EXCLUDED
    if profile.photo_review_status == "needs_revision":
        # Actionable: lobby_locked.html links straight to the photo editor.
        return False, GATE_PHOTO_REVISION
    if not profile.has_luxid_connected:
        return False, GATE_NO_LUXID

    # PROTOTYPE-STUB: §5.1 requires a *versioned* Connect consent that
    # explicitly covers clear-photo sharing with checked-in members in an
    # Event Lobby. The prototype reuses the existing catalogue
    # ``photo_share_consent``; a real implementation adds a consent version
    # field + one-time re-acknowledgement flow before first lobby entry.
    if not membership.photo_share_consent:
        return False, GATE_NO_PHOTO_CONSENT
    if not profile.photo_1:
        return False, GATE_NO_PHOTO
    from crush_lu.services.photo_publication import primary_photo_in_review

    if primary_photo_in_review(profile):
        # Others cannot see this member until a coach approves the photo, so
        # the lobby does not show others to them either (same rule both ways).
        return False, GATE_PHOTO_IN_REVIEW
    return True, GATE_OK


def may_learn_lobby_exists(user) -> bool:
    """§5.3: who is allowed to see the "Finish Crush Connect" CTA at all.

    Non-Connect guests "cannot infer whether a lobby exists"; only a
    checked-in guest who already passes the Connect *pre-onboarding* gate
    (approved profile + LuxID — the same condition
    ``views_crush_connect._user_passes_pre_onboarding_gate`` uses) is the
    "LuxID-capable guest who is not onboarded" the spec says may see the
    onboarding CTA. For everyone else the response must stay
    indistinguishable from "this event has no lobby".
    """
    profile = getattr(user, "crushprofile", None)
    if profile is None:
        return False
    return bool(profile.is_approved and profile.has_luxid_connected)


def evaluate_participation(registration, source="checkin", now=None):
    """Idempotently create lobby participation for an attended registration
    (§5.3, §10 integration points 1–2).

    Returns ``(participation, created)``; ``(None, False)`` when the guest is
    not (or no longer) eligible. Never raises for business reasons — callers
    in the check-in path must never fail a valid check-in because of the
    lobby (§19).
    """
    from crush_lu.models import EventLobbyParticipation

    now = now or timezone.now()
    event = registration.event

    if not lobby_feature_enabled():
        return None, False
    if registration.status != "attended":
        return None, False
    # §5.3 (#741): admission runs to the end of the recap window, not to the
    # exact scheduled end. Cancelled and unpublished events are PHASE_CLOSED,
    # so this single check covers them too.
    if not lobby_admission_open(event, now):
        return None, False
    ok, _reason = participant_gate(registration.user)
    if not ok:
        return None, False

    with transaction.atomic():
        participation, created = EventLobbyParticipation.objects.get_or_create(
            event_registration=registration,
            defaults={
                "event": event,
                "user": registration.user,
                "joined_at": now,
                "eligibility_source": source,
            },
        )
    return participation, created


def handle_checkin(registration):
    """Integration point for ``views_checkin.event_checkin_api`` (§10.1)."""
    return evaluate_participation(registration, source="checkin")


def handle_onboarding_completed(user, now=None):
    """Integration point for Connect onboarding completion (§10.2): join every
    currently-attended event whose lobby is still open idempotently. Returns
    the list of newly created participations."""
    from crush_lu.models import EventRegistration

    now = now or timezone.now()
    created_participations = []
    # Generous DB cutoff, exact end computed in Python (end_time is a property;
    # mirrors the context_processors idiom for SQLite compatibility). The window
    # must span the longest legal event plus its recap — see _admission_lookback.
    candidates = EventRegistration.objects.filter(
        user=user,
        status="attended",
        event__is_published=True,
        event__is_cancelled=False,
        event__date_time__gte=now - _admission_lookback(),
    ).select_related("event")
    for registration in candidates:
        if not lobby_admission_open(registration.event, now):
            continue
        participation, created = evaluate_participation(
            registration, source="onboarding_completed", now=now
        )
        if created:
            created_participations.append(participation)
    return created_participations


def eligible_participations(event):
    """Participations whose member passes the §5.1 gate *at read time* (§5.2:
    loss of eligibility takes effect when rendering, not only at creation)."""
    from crush_lu.models import CrushProfile, EventLobbyParticipation

    luxid_native_subq, luxid_oidc_subq = CrushProfile.luxid_account_querysets(
        OuterRef("user_id")
    )
    from crush_lu.services.crush_connect import filter_primary_photo_review_approved

    return filter_primary_photo_review_approved(
        (
            EventLobbyParticipation.objects.filter(
                event=event,
                event_registration__status="attended",
                user__crush_connect_membership__onboarded_at__isnull=False,
                user__crush_connect_membership__excluded_by_coach=False,
                user__crush_connect_membership__paused_at__isnull=True,
                user__crush_connect_membership__photo_share_consent=True,
                user__crushprofile__is_active=True,
                user__crushprofile__verification_status="verified",
            )
            .exclude(user__crushprofile__photo_1="")
            .exclude(user__crushprofile__photo_1__isnull=True)
            .exclude(
                user__crushprofile__photo_review_status__in=(
                    "needs_revision",
                    "flagged_fake",
                )
            )
            .annotate(
                _has_luxid_native=Exists(luxid_native_subq),
                _has_luxid_oidc=Exists(luxid_oidc_subq),
            )
            .filter(Q(_has_luxid_native=True) | Q(_has_luxid_oidc=True))
            .select_related("user", "user__crushprofile")
        ),
        profile_prefix="user__crushprofile",
    )


def viewer_participation(user, event):
    """The viewer's own participation, or None. Re-checks the member gate so a
    stale session loses roster access the moment eligibility is lost (§5.2)."""
    from crush_lu.models import EventLobbyParticipation

    if not user.is_authenticated or not lobby_feature_enabled():
        return None
    ok, _reason = participant_gate(user)
    if not ok:
        return None
    return EventLobbyParticipation.objects.filter(
        event=event,
        user=user,
        event_registration__status="attended",
    ).first()


def resolve_participation(user, event, now=None):
    """The viewer's participation, admitting them first if they are still
    admissible (§5.3, #741).

    Since admission runs through the whole recap, "has a row" and "may have a
    row" are no longer the same question — and every surface that decides what
    a member may do MUST reach the same answer. Where they disagree, one pair
    can enter two flows at once: the attendees page would offer My Crush
    (creating a coach-routed lead) because no row exists yet, and the recap the
    hub advertises would then create the row and let the same pair confirm a
    meeting, breaking the one-pair-one-flow invariant (§9.1).

    So this is the single read-time entry point for "is this viewer a
    participant". It is idempotent and safe to call from a GET — the lobby view
    has always self-healed on entry the same way; this just makes the other
    surfaces agree with it instead of trailing behind it.

    ``source`` stays ``checkin``: the member became eligible at check-in, the
    row is merely written later. That matches the existing self-heal and needs
    no new choice on the model.
    """
    participation = viewer_participation(user, event)
    if participation is not None:
        return participation
    if not getattr(user, "is_authenticated", False):
        return None
    if not lobby_admission_open(event, now):
        return None

    from crush_lu.models import EventRegistration

    registration = (
        EventRegistration.objects.filter(event=event, user=user, status="attended")
        .select_related("event")
        .first()
    )
    if registration is None:
        return None
    participation, _created = evaluate_participation(registration, now=now)
    return participation


# "My Crush!" one-pair-one-flow decisions (spec
# 2026-07-21-crush-my-crush-post-event-flow §9.1, O7)
CRUSH_FLOW_REDIRECT = "redirect"  # pair is recap-visible -> recap, not a crush
CRUSH_FLOW_CRUSH = "crush"  # My Crush! applies (fallback)
CRUSH_FLOW_UNAVAILABLE = "unavailable"  # neither flow (removal pair)


def is_recap_admissible(user, event, now=None) -> bool:
    """True if user is already a participant or is an attended guest who can
    become a participant during the open recap window."""
    if resolve_participation(user, event, now) is not None:
        return True
    from crush_lu.models import EventRegistration

    reg = EventRegistration.objects.filter(
        user=user, event=event, status="attended"
    ).first()
    if reg is None:
        return False
    ok, reason = participant_gate(user)
    if ok:
        return True
    if reason in (GATE_NOT_ONBOARDED, GATE_NO_MEMBERSHIP) and may_learn_lobby_exists(
        user
    ):
        return True
    return False


def resolve_participations_bulk(users, event, now=None) -> set[int]:
    """Bulk-resolve and admit attended users to event lobby during recap/live phase.
    Returns set of user IDs who are valid participants."""
    if not users or not lobby_feature_enabled():
        return set()
    now = now or timezone.now()
    if not lobby_admission_open(event, now):
        return set()

    from crush_lu.models import EventRegistration, EventLobbyParticipation

    users_list = list(users)
    user_ids = {u.pk if hasattr(u, "pk") else u for u in users_list}

    existing_ids = set(
        EventLobbyParticipation.objects.filter(
            event=event, user_id__in=user_ids
        ).values_list("user_id", flat=True)
    )

    missing_ids = user_ids - existing_ids
    if not missing_ids:
        return existing_ids

    attended_regs = list(
        EventRegistration.objects.filter(
            event=event, user_id__in=missing_ids, status="attended"
        ).select_related("user", "user__crushprofile", "user__crush_connect_membership")
    )

    new_participations = []
    admitted_ids = set(existing_ids)
    for reg in attended_regs:
        ok, _reason = participant_gate(reg.user)
        if ok:
            admitted_ids.add(reg.user_id)
            new_participations.append(
                EventLobbyParticipation(
                    event=event,
                    event_registration=reg,
                    user=reg.user,
                    joined_at=now,
                    eligibility_source="recap_bulk",
                )
            )

    if new_participations:
        with transaction.atomic():
            EventLobbyParticipation.objects.bulk_create(
                new_participations, ignore_conflicts=True
            )

    return admitted_ids


def crush_flow_decision(requester, target, event, now=None) -> str:
    """
    One pair, one flow (§9.1): should a "My Crush!" declaration from
    ``requester`` on ``target`` for ``event`` be redirected to the Event
    Lobby recap instead?

    The pair-level check comes first and is unconditional: a counterpart
    hidden by a pending/approved encounter removal gets NEITHER flow, no
    matter the phase or the feature flag. Falling back to My Crush would
    route a coach at someone who had the encounter removed, and these pairs
    stay mutually invisible in later lobbies as well — so the pair is
    rejected without disclosing why (block semantics). Only *phase/feature*
    failures fall back to My Crush.

    The redirect criterion is then the read-time recap roster, not
    participation row existence:

    - the lobby feature flag must be on and the recap window still open
      (a pair can stay eligible after the fixed 48h recap closes while the
      event's longer connection window is still running — My Crush is the
      fallback then, and after a flag-off);
    - the requester must currently pass the viewer gate (eligibility + own
      participation or pending recap onboarding capability);
    - the target must also be admitted when eligible or onboardable. Resolving
      both prevents a row-less user from entering My Crush first and the recap later.

    Blocked pairs are rejected by the callers before this runs.
    """
    if target.pk in hidden_encounter_user_ids(requester):
        return CRUSH_FLOW_UNAVAILABLE
    if not lobby_feature_enabled():
        return CRUSH_FLOW_CRUSH
    if event_lobby_phase(event, now) != PHASE_RECAP:
        return CRUSH_FLOW_CRUSH
    # #741: admit/check eligibility first, then decide.
    if not is_recap_admissible(requester, event, now):
        return CRUSH_FLOW_CRUSH
    if not is_recap_admissible(target, event, now):
        return CRUSH_FLOW_CRUSH
    return CRUSH_FLOW_REDIRECT


def _mutual_user_ids(user, event) -> set[int]:
    """User ids with an authorized mutual reveal with ``user`` for this event."""
    from crush_lu.models import EventMeetSignal

    return set(
        EventMeetSignal.objects.filter(
            event=event, sender=user, mutual_revealed_at__isnull=False
        ).values_list("recipient_id", flat=True)
    )


def _photo_url(event, handle) -> str:
    """Roster-authorized, handle-addressed photo route (§7.2 / §13 — never the
    durable user-id route used elsewhere)."""
    return reverse(
        "crush_lu:event_lobby_photo",
        kwargs={"event_id": event.pk, "handle": handle},
    )


def _photo_focus(viewer, user_ids) -> dict[int, str]:
    """``object-position`` of the coach-set focus for each member's primary
    photo, as the lobby photo routes serve it to ``viewer``. One batch per
    list: the lobby re-reads its roster while the event runs.

    Remembered on the viewer object for the rest of the request, so the
    state poll's roster and mutuals (mostly the same people) share one batch.
    """
    from crush_lu.services.photo_framing import primary_photo_positions

    known = viewer.__dict__.setdefault("_lobby_photo_focus", {})
    missing = {user_id for user_id in user_ids if user_id not in known}
    if missing:
        found = primary_photo_positions(viewer, missing)
        known.update({user_id: found.get(user_id, "") for user_id in missing})
    return {user_id: known[user_id] for user_id in user_ids if known[user_id]}


def get_roster(viewer, event) -> list[dict]:
    """The live photo grid (§7.2): everyone eligible except self and blocked
    pairs, newest joiner first, photo-only until the pair is mutual.

    Each entry carries ONLY: the opaque handle, the authorized photo URL, the
    mutual flag — plus the first name for authorized mutual pairs. No name,
    user id, or profile field for anyone else (§13).
    """
    from crush_lu.models import EventMeetSignal

    unavailable = blocked_user_ids(viewer) | hidden_encounter_user_ids(viewer)
    mutual_ids = _mutual_user_ids(viewer, event)
    # §7.3 step 2 / §2: pairs already in People I've Met stay visible but are
    # non-actionable ("You've already met") and can never consume a signal.
    encounter_ids = _encounter_user_ids(viewer)
    # The viewer's own outgoing signals — own data, shown back to them so a
    # signalled tile renders as "sent" (never exposed to anyone else).
    signalled_ids = set(
        EventMeetSignal.objects.filter(event=event, sender=viewer).values_list(
            "recipient_id", flat=True
        )
    )
    roster = []
    qs = [
        participation
        for participation in eligible_participations(event)
        .exclude(user=viewer)
        .order_by("-joined_at")
        if participation.user_id not in unavailable
    ]
    focus = _photo_focus(viewer, [participation.user_id for participation in qs])
    for participation in qs:
        entry = {
            "handle": participation.handle,
            "photo_url": _photo_url(event, participation.handle),
            "photo_focus": focus.get(participation.user_id, ""),
            "is_mutual": participation.user_id in mutual_ids,
            "already_met": participation.user_id in encounter_ids,
            "signalled": participation.user_id in signalled_ids,
        }
        # First name authorized for live mutuals and existing permanent
        # encounters (both already revealed); never for a plain participant.
        if entry["is_mutual"] or entry["already_met"]:
            entry["first_name"] = participation.user.first_name
        roster.append(entry)
    return roster


def get_mutuals(viewer, event) -> list[dict]:
    """The retrievable "Say hello" area (§7.4): every authorized mutual reveal
    for this event, newest first, excluding blocked pairs."""
    from crush_lu.models import EventMeetSignal

    unavailable = blocked_user_ids(viewer) | hidden_encounter_user_ids(viewer)
    participations_by_user = {
        p.user_id: p for p in eligible_participations(event).exclude(user=viewer)
    }
    mutuals = []
    signal_qs = (
        EventMeetSignal.objects.filter(
            event=event, sender=viewer, mutual_revealed_at__isnull=False
        )
        .select_related("recipient")
        .order_by("-mutual_revealed_at")
    )
    signals = list(signal_qs)
    focus = _photo_focus(viewer, [signal.recipient_id for signal in signals])
    for signal in signals:
        if signal.recipient_id in unavailable:
            continue
        participation = participations_by_user.get(signal.recipient_id)
        if participation is None:
            # Counterpart lost eligibility — hide the reveal at read time (§5.2).
            continue
        mutuals.append(
            {
                "handle": participation.handle,
                "first_name": signal.recipient.first_name,
                "photo_url": _photo_url(event, participation.handle),
                "photo_focus": focus.get(signal.recipient_id, ""),
                "revealed_at": signal.mutual_revealed_at.isoformat(),
            }
        )
    return mutuals


def signals_remaining(user, event) -> int:
    from crush_lu.models import EventMeetSignal

    used = EventMeetSignal.objects.filter(event=event, sender=user).count()
    return max(0, EventMeetSignal.MAX_SIGNALS_PER_EVENT - used)


def incoming_signal_count(user, event) -> int:
    """The exact anonymous counter (§7.4): one-sided incoming signals from
    senders who are still eligible and not block-related (§18: anonymous
    counters exclude blocked/ineligible senders). Mutual signals are no longer
    anonymous — they surface as reveals instead."""
    from crush_lu.models import EventMeetSignal

    unavailable = blocked_user_ids(user) | hidden_encounter_user_ids(user)
    eligible_sender_ids = eligible_participations(event).values("user_id")
    qs = EventMeetSignal.objects.filter(
        event=event,
        recipient=user,
        mutual_revealed_at__isnull=True,
        sender_id__in=eligible_sender_ids,
    )
    if unavailable:
        qs = qs.exclude(sender_id__in=unavailable)
    return qs.count()


def lobby_state(user, event, now=None) -> dict:
    """Own-state payload for the header + pollers (§11: phase, countdown, own
    quotas/counters — no roster identity)."""
    now = now or timezone.now()
    phase = event_lobby_phase(event, now)
    end = event.end_time
    return {
        "phase": phase,
        "event_end_at": end.isoformat(),
        "recap_closes_at": (end + timedelta(hours=RECAP_WINDOW_HOURS)).isoformat(),
        "seconds_to_end": max(0, int((end - now).total_seconds())),
        "signals_remaining": signals_remaining(user, event),
        "signals_total": _max_signals(),
        "incoming_count": incoming_signal_count(user, event),
    }


def _safety_target(viewer, event, handle, now):
    """Resolve an opaque handle for a report or block, in live and recap.

    Returns ``(result, participation, revealed)``. ``result`` is ``None`` when
    the handle resolves. Unknown, self, ineligible and blocked all collapse
    into one answer, as in ``send_meet_signal``: blocks stay unprobeable.
    ``revealed`` means the viewer already knows this person's name.
    """
    if not lobby_feature_enabled():
        return "feature_disabled", None, False
    if event_lobby_phase(event, now) not in (PHASE_LIVE, PHASE_RECAP):
        return "phase_closed", None, False
    if viewer_participation(viewer, event) is None:
        return "not_participant", None, False

    target = (
        eligible_participations(event)
        .filter(handle=handle)
        .exclude(user=viewer)
        .select_related("user")
        .first()
    )
    if (
        target is None
        or is_blocked_pair(viewer, target.user)
        or target.user_id in hidden_encounter_user_ids(viewer)
    ):
        return "unknown_participant", None, False
    revealed = target.user_id in (
        _mutual_user_ids(viewer, event) | _encounter_user_ids(viewer)
    )
    return None, target, revealed


def report_participant(
    reporter, event, handle, reason, details="", also_block=False, now=None
) -> dict:
    """File a report on a participant addressed by opaque handle.

    Anyone in the room can be reported, named or not, because a photo is
    visible before any reveal. ``also_block`` only applies to a revealed
    person: see ``block_participant``.
    """
    now = now or timezone.now()
    result, target, revealed = _safety_target(reporter, event, handle, now)
    if result:
        return {"result": result}

    file_user_report(
        reporter,
        target.user,
        reason=reason,
        details=details,
        source="event_lobby",
        source_id=event.pk,
    )
    blocked = bool(also_block and revealed)
    if blocked:
        apply_block(reporter, target.user)
    return {"result": "reported", "blocked": blocked}


def block_participant(blocker, event, handle, now=None) -> dict:
    """Block a participant whose name the blocker already knows.

    An anonymous tile cannot be blocked: the Blocked members page lists people
    by first name, so a block would unmask them (§13). It answers exactly like
    an unknown handle, so the refusal says nothing about who is behind it.
    """
    now = now or timezone.now()
    result, target, revealed = _safety_target(blocker, event, handle, now)
    if result:
        return {"result": result}
    if not revealed:
        return {"result": "unknown_participant"}

    apply_block(blocker, target.user)
    return {"result": "blocked"}


def _max_signals() -> int:
    from crush_lu.models import EventMeetSignal

    return EventMeetSignal.MAX_SIGNALS_PER_EVENT


def send_meet_signal(sender, event, target_handle, now=None) -> dict:
    """One irreversible, anonymous live meet signal (§7.3, §9.2, §13).

    Returns a dict whose ``result`` is one of:

    - ``sent``              — neutral one-sided signal created
    - ``mutual``            — reverse signal existed; pair revealed atomically
    - ``duplicate``         — sender already signalled this member (idempotent,
                              consumes nothing; re-reports ``mutual`` when the
                              pair is already revealed)
    - ``already_met``       — pair already has a permanent encounter (§7.3
                              step 2); non-actionable, consumes nothing
    - ``quota_exhausted``   — three distinct recipients already used
    - ``phase_closed``      — live phase over / event not live (§7.6)
    - ``feature_disabled``  — rollout flag or launch phase off
    - ``not_participant``   — sender has no participation or lost eligibility
    - ``unknown_participant`` — handle not in this event's eligible roster
                              (also covers blocked pairs, §8.2 — a block must
                              not be probeable)

    ``mutual`` results include the pair's reveal payload for the SENDER only;
    the recipient's private notification is derived server-side by the caller
    from ``recipient_user_id`` (which must never reach any client payload for
    a non-mutual result, §13).
    """
    from crush_lu.models import EventLobbyParticipation, EventMeetSignal

    now = now or timezone.now()

    if not lobby_feature_enabled():
        return {"result": "feature_disabled"}
    if event_lobby_phase(event, now) != PHASE_LIVE:
        return {"result": "phase_closed"}

    if viewer_participation(sender, event) is None:
        return {"result": "not_participant"}

    # Resolve the opaque handle within THIS event only — handles cannot be
    # replayed across events (§13). Unknown, self, ineligible, and blocked all
    # collapse into one indistinguishable answer.
    target = (
        eligible_participations(event)
        .filter(handle=target_handle)
        .exclude(user=sender)
        .first()
    )
    if (
        target is None
        or is_blocked_pair(sender, target.user)
        or target.user_id in hidden_encounter_user_ids(sender)
    ):
        return {"result": "unknown_participant"}
    recipient = target.user

    with transaction.atomic():
        # Lock BOTH participation rows in pk order (§13: row locks — the same
        # pair of locks serialises A→B and B→A, so two simultaneous signals
        # produce exactly one transactional mutual reveal, §16), and the
        # sender's lock alone serialises the three-signal quota across tabs.
        locked = list(
            EventLobbyParticipation.objects.select_for_update()
            .select_related("event_registration")
            .filter(
                event=event,
                user_id__in=[sender.pk, recipient.pk],
                event_registration__status="attended",
            )
            .order_by("user_id")
        )
        locked_user_ids = {p.user_id for p in locked}
        if sender.pk not in locked_user_ids:
            return {"result": "not_participant"}
        if recipient.pk not in locked_user_ids:
            return {"result": "unknown_participant"}

        # §6: re-derive the phase from server time inside the same transaction
        # as the write. Signals stay strictly live-only — admission may now run
        # into the recap (#741), but sending must not. Derived through
        # event_lobby_phase rather than a second raw end_time comparison so
        # this check can never desync from the pre-check above.
        if event_lobby_phase(event, timezone.now()) != PHASE_LIVE:
            return {"result": "phase_closed"}

        # §7.3 step 2 / §2: an existing permanent encounter is non-actionable —
        # tapping shows "You've already met" and consumes no signal.
        if recipient.pk in _encounter_user_ids(sender):
            return {
                "result": "already_met",
                "handle": target.handle,
                "first_name": recipient.first_name,
                "signals_remaining": signals_remaining(sender, event),
            }

        existing = EventMeetSignal.objects.filter(
            event=event, sender=sender, recipient=recipient
        ).first()
        if existing is not None:
            # §7.3: duplicate taps are idempotent and never consume attempts.
            if existing.is_mutual:
                return {
                    "result": "mutual",
                    "already": True,
                    "handle": target.handle,
                    "first_name": recipient.first_name,
                    "photo_url": _photo_url(event, target.handle),
                    "signals_remaining": signals_remaining(sender, event),
                }
            return {
                "result": "duplicate",
                "signals_remaining": signals_remaining(sender, event),
            }

        used = EventMeetSignal.objects.filter(event=event, sender=sender).count()
        if used >= EventMeetSignal.MAX_SIGNALS_PER_EVENT:
            return {"result": "quota_exhausted", "signals_remaining": 0}

        signal = EventMeetSignal.objects.create(
            event=event, sender=sender, recipient=recipient
        )

        reverse_signal = EventMeetSignal.objects.filter(
            event=event, sender=recipient, recipient=sender
        ).first()
        remaining = EventMeetSignal.MAX_SIGNALS_PER_EVENT - used - 1
        if reverse_signal is not None:
            revealed_at = timezone.now()
            EventMeetSignal.objects.filter(
                pk__in=[signal.pk, reverse_signal.pk]
            ).update(mutual_revealed_at=revealed_at)
            logger.info(
                "Lobby mutual reveal for event %s (pair of signals %s/%s)",
                event.pk,
                signal.pk,
                reverse_signal.pk,
            )
            return {
                "result": "mutual",
                "already": False,
                "handle": target.handle,
                "first_name": recipient.first_name,
                "photo_url": _photo_url(event, target.handle),
                "signals_remaining": remaining,
                "recipient_user_id": recipient.pk,
            }

    logger.info("Lobby signal sent for event %s (signal %s)", event.pk, signal.pk)
    return {
        "result": "sent",
        "signals_remaining": remaining,
        "recipient_user_id": recipient.pk,
    }


def get_active_live_lobby(user, now=None):
    """The user's participation in a live or recap lobby, for the hub card.

    The attended registration is authoritative.  Re-evaluating it here makes
    the hub entry point self-healing when the check-in hook failed or the
    feature was enabled after the attendee had already checked in (§10.4).
    """
    from crush_lu.models import EventRegistration

    now = now or timezone.now()
    if not lobby_feature_enabled():
        return None
    ok, _reason = participant_gate(user)
    if not ok:
        return None
    candidates = (
        EventRegistration.objects.filter(
            user=user,
            status="attended",
            event__is_published=True,
            event__is_cancelled=False,
            # Generous DB cutoff; exact end derived below (end_time is a
            # property). Spans the longest legal event plus its recap so the
            # hub card cannot miss a lobby the lobby view would still admit.
            event__date_time__gte=now - _admission_lookback(),
        )
        .select_related("event")
        .order_by("-event__date_time")
    )
    for registration in candidates:
        phase = event_lobby_phase(registration.event, now)
        if phase not in (PHASE_LIVE, PHASE_RECAP):
            continue
        # #741: recap membership is no longer frozen at the scheduled end, so
        # live and recap admit on identical terms and the branch that used to
        # read only the existing row is gone. Keeping it would have advertised
        # ENTER_RECAP on the event surfaces while the hub silently showed the
        # late joiner nothing. evaluate_participation is idempotent and returns
        # None once the lobby closes, which the phase guard above already
        # covers.
        participation, _created = evaluate_participation(
            registration,
            source="checkin",
            now=now,
        )
        if participation is not None:
            participation.lobby_phase = phase
            return participation
    return None


# lobby_cta() return values — what a surface outside the lobby may show.
CTA_ENTER_LIVE = "enter_live"
CTA_ENTER_RECAP = "enter_recap"
CTA_FINISH_CONNECT = "finish_connect"
CTA_PROMO_ONLY = "promo_only"


def lobby_cta(user, event, registration=None, now=None):
    """Which Event Lobby call-to-action (if any) a surface outside the lobby
    may show this viewer for this event. Single gating source for every entry
    point (event detail, ticket, my events, dashboard, attendees page) so
    per-user disclosure can never drift between templates.

    Returns:

    - ``None`` — feature disabled: never advertise anything, anywhere.
    - ``"promo_only"`` — the viewer gets only the static, state-free feature
      promo (identical on every event). Per §5.3 as amended 2026-07-18 the
      feature's *existence* is public marketing; participation, roster, and
      per-event state are not, so this value carries no event-specific signal.
    - ``"finish_connect"`` — checked-in guest who may learn the lobby exists
      (§5.3: approved + LuxID) while the lobby is live: show the onboarding
      CTA ("finish before the event ends and join instantly").
    - ``"enter_live"`` — eligible member with an attended registration while
      the lobby is live.
    - ``"enter_recap"`` — eligible attendee while the 48-hour recap is open;
      participation is created idempotently on entry when it does not exist.

    ``registration`` may be passed when the caller already fetched the
    viewer's registration (any status; only ``attended`` counts).
    """
    if not lobby_feature_enabled():
        return None
    if not getattr(user, "is_authenticated", False):
        return CTA_PROMO_ONLY

    phase = event_lobby_phase(event, now)
    if phase == PHASE_CLOSED:
        return CTA_PROMO_ONLY

    if registration is None:
        from crush_lu.models import EventRegistration

        registration = EventRegistration.objects.filter(
            event=event, user=user, status="attended"
        ).first()
    if registration is None or registration.status != "attended":
        # Not checked in: nothing personal may show, whatever their membership.
        return CTA_PROMO_ONLY

    ok, reason = participant_gate(user)
    if ok:
        if phase == PHASE_LIVE:
            # The lobby view itself creates/self-heals participation on entry.
            return CTA_ENTER_LIVE
        # #741: recap membership is no longer frozen at the scheduled end. An
        # eligible attendee who never joined live is admitted on entry (the
        # view's self-heal calls handle_checkin, and admission is open for the
        # whole recap), so offer the CTA whether or not a row exists yet.
        return CTA_ENTER_RECAP

    # Gate failed. Only the §5.3 "LuxID-capable guest" who genuinely hasn't
    # onboarded may see the onboarding CTA, and only while finishing it would
    # still grant access. #741: that now includes the recap — late onboarding
    # joins the recap, so the prompt has to survive the scheduled end or the
    # very people the grace exists for are never invited to use it.
    # PHASE_CLOSED already returned above, so no phase test is needed here.
    # Every other denial (coach exclusion, lost verification, revoked photo
    # consent, …) renders as if the member had no personal state at all —
    # mirrors lobby_locked.html's gate_reason handling and the dashboard's
    # excluded-member rule.
    if reason in (GATE_NO_MEMBERSHIP, GATE_NOT_ONBOARDED) and may_learn_lobby_exists(
        user
    ):
        return CTA_FINISH_CONNECT
    return CTA_PROMO_ONLY


# ---------------------------------------------------------------------------
# Recap phase — meeting confirmations & permanent encounters (§7.7, §9.3–9.4)
# ---------------------------------------------------------------------------


def _is_active_connect_member(user) -> bool:
    """Apply the current lobby-capable Connect policy to durable surfaces.

    People I've Met and encounter profiles must close when any current gate
    is lost, including verification, LuxID, or photo-sharing consent.
    """
    allowed, _reason = participant_gate(user)
    return allowed


def _can_appear_in_collection(user) -> bool:
    """A counterpart is renderable in People I've Met only while they remain an
    active Connect member with a usable current photo (§7.8: entries disappear
    while either side is inactive/excluded)."""
    return _is_active_connect_member(user)


def _encounter_photo_url(user_id: int) -> str:
    """Pair-authorized photo URL for the People I've Met surface."""
    return reverse("crush_lu:event_lobby_person_photo", kwargs={"user_id": user_id})


def _encounter_user_ids(viewer) -> set[int]:
    """User ids ``viewer`` already has an active permanent encounter with."""
    from crush_lu.models import ConfirmedEncounter

    ids = set()
    pairs = ConfirmedEncounter.objects.filter(
        Q(user_low=viewer) | Q(user_high=viewer), status="active"
    ).values_list("user_low_id", "user_high_id")
    for low_id, high_id in pairs:
        ids.add(high_id if low_id == viewer.pk else low_id)
    return ids


def hidden_encounter_user_ids(viewer) -> set[int]:
    """Counterparts hidden by a pending or approved removal request.

    These pairs stay mutually invisible in later lobbies as well as People
    I've Met. Treating their handles like unknown participants prevents stale
    URLs or handles from revealing whether a safety removal exists.
    """
    from crush_lu.models import ConfirmedEncounter

    def read():
        pairs = ConfirmedEncounter.objects.filter(
            Q(user_low=viewer) | Q(user_high=viewer),
            status__in=("removal_pending", "removed"),
        ).values_list("user_low_id", "user_high_id")
        return frozenset(
            high_id if low_id == viewer.pk else low_id for low_id, high_id in pairs
        )

    return set(remember(("hidden_encounter_user_ids", viewer.pk), read))


def incoming_confirmation_count(user, event) -> int:
    """The recap's exact anonymous counter (§7.7): incoming "we met"
    confirmations from still-eligible, non-blocked senders the viewer has NOT
    reciprocally confirmed (a reciprocal confirmation is revealed as an
    encounter, so it leaves the anonymous count — mirrors the live counter)."""
    from crush_lu.models import EventMeetingConfirmation

    unavailable = blocked_user_ids(user) | hidden_encounter_user_ids(user)
    eligible_sender_ids = eligible_participations(event).values("user_id")
    reciprocated = EventMeetingConfirmation.objects.filter(
        event=event, confirmer=user
    ).values("other_user_id")
    qs = EventMeetingConfirmation.objects.filter(
        event=event, other_user=user, confirmer_id__in=eligible_sender_ids
    ).exclude(confirmer_id__in=reciprocated)
    if unavailable:
        qs = qs.exclude(confirmer_id__in=unavailable)
    return qs.count()


def get_recap_roster(viewer, event) -> list[dict]:
    """The 48-hour recap grid (§7.7): every eligible lobby participant except
    self and blocked pairs. Live mutuals sort first and keep photo + first
    name ("You wanted to meet at the event"); everyone else is photo-only.
    Pairs already in a permanent encounter are non-actionable "You've already
    met" tiles."""
    from crush_lu.models import EventMeetingConfirmation

    unavailable = blocked_user_ids(viewer) | hidden_encounter_user_ids(viewer)
    live_mutual_ids = _mutual_user_ids(viewer, event)
    encounter_ids = _encounter_user_ids(viewer)
    confirmed_ids = set(
        EventMeetingConfirmation.objects.filter(
            event=event, confirmer=viewer
        ).values_list("other_user_id", flat=True)
    )
    entries = []
    qs = [
        participation
        for participation in eligible_participations(event)
        .exclude(user=viewer)
        .order_by("-joined_at")
        if participation.user_id not in unavailable
    ]
    focus = _photo_focus(viewer, [participation.user_id for participation in qs])
    for participation in qs:
        is_live_mutual = participation.user_id in live_mutual_ids
        already_met = participation.user_id in encounter_ids
        entry = {
            "handle": participation.handle,
            "photo_url": _photo_url(event, participation.handle),
            "photo_focus": focus.get(participation.user_id, ""),
            "is_live_mutual": is_live_mutual,
            "already_met": already_met,
            "confirmed": participation.user_id in confirmed_ids,
        }
        # First name is authorized for live mutuals (already revealed live) and
        # for permanent encounters (already revealed) — never for a plain
        # unconfirmed participant (§13).
        if is_live_mutual or already_met:
            entry["first_name"] = participation.user.first_name
        entries.append(entry)
    # Stable sort: live mutuals first, order otherwise preserved (newest join).
    entries.sort(key=lambda e: not e["is_live_mutual"])
    return entries


def recap_state(user, event, now=None) -> dict:
    """Own recap-state payload for the header + pollers (§11): phase, countdown
    to recap close, exact incoming confirmation counter — no roster identity."""
    now = now or timezone.now()
    end = event.end_time
    recap_closes = end + timedelta(hours=RECAP_WINDOW_HOURS)
    return {
        "phase": event_lobby_phase(event, now),
        "event_end_at": end.isoformat(),
        "recap_closes_at": recap_closes.isoformat(),
        "seconds_to_recap_close": max(0, int((recap_closes - now).total_seconds())),
        "incoming_confirmations": incoming_confirmation_count(user, event),
    }


def _create_or_get_encounter(user_a, user_b, event):
    """Idempotently return the pair's ConfirmedEncounter (§9.4).

    A removed/removal_pending encounter is returned UNCHANGED — approved
    removal is permanent and never resurrected by a later confirmation
    (§7.8). ``created_at`` and ordering are set once and never touched by
    later shared events.
    """
    from crush_lu.models import ConfirmedEncounter

    low, high = ConfirmedEncounter.canonical_pair(user_a, user_b)
    encounter, created = ConfirmedEncounter.objects.get_or_create(
        user_low=low,
        user_high=high,
        defaults={"created_from_event": event, "status": "active"},
    )
    return encounter, created


def confirm_meeting(confirmer, event, target_handle, now=None) -> dict:
    """One irreversible, anonymous "Yes, we met" confirmation (§7.7, §9.3).

    Returns a dict whose ``result`` is one of:

    - ``confirmed``         — one-sided confirmation created, still anonymous
    - ``encounter``         — reverse confirmation existed; permanent encounter
                              created/returned and the first name revealed
    - ``encounter_hidden``  — reverse confirmation existed, but a prior removal
                              keeps the encounter hidden and sends no reveal
    - ``already_met``       — pair already has an active permanent encounter
                              (non-actionable, consumes nothing)
    - ``duplicate``         — confirmer already confirmed this person
    - ``phase_closed``      — not in the 48-hour recap window
    - ``feature_disabled``  — rollout flag / launch phase off
    - ``not_participant``   — confirmer has no participation or lost eligibility
    - ``unknown_participant`` — handle not in this event's eligible roster
                              (also covers blocked pairs — not probeable, §8.2)

    ``encounter`` results include ``recipient_user_id`` for server-side private
    notification routing; it must never reach any client payload (§13).
    """
    from crush_lu.models import (
        ConfirmedEncounter,
        EventLobbyParticipation,
        EventMeetingConfirmation,
    )

    now = now or timezone.now()

    if not lobby_feature_enabled():
        return {"result": "feature_disabled"}
    if event_lobby_phase(event, now) != PHASE_RECAP:
        return {"result": "phase_closed"}
    if viewer_participation(confirmer, event) is None:
        return {"result": "not_participant"}

    target = (
        eligible_participations(event)
        .filter(handle=target_handle)
        .exclude(user=confirmer)
        .first()
    )
    if (
        target is None
        or is_blocked_pair(confirmer, target.user)
        or target.user_id in hidden_encounter_user_ids(confirmer)
    ):
        return {"result": "unknown_participant"}
    other = target.user

    with transaction.atomic():
        # Lock the same canonical pair of participation rows before either
        # directional confirmation is inserted. Concurrent A→B and B→A
        # requests therefore serialize, and the second transaction always
        # observes the first confirmation before checking for reciprocity.
        low, high = ConfirmedEncounter.canonical_pair(confirmer, other)
        locked = list(
            EventLobbyParticipation.objects.select_for_update()
            .select_related("event_registration")
            .filter(
                event=event,
                user_id__in=[low.pk, high.pk],
                event_registration__status="attended",
            )
            .order_by("user_id")
        )
        locked_user_ids = {participation.user_id for participation in locked}
        if confirmer.pk not in locked_user_ids:
            return {"result": "not_participant"}
        if other.pk not in locked_user_ids:
            return {"result": "unknown_participant"}

        # §6: re-derive the phase inside the write transaction.
        if event_lobby_phase(event, timezone.now()) != PHASE_RECAP:
            return {"result": "phase_closed"}

        existing = (
            ConfirmedEncounter.objects.select_for_update()
            .filter(user_low=low, user_high=high)
            .first()
        )
        if existing is not None and existing.status == "active":
            # §7.7: previously confirmed permanent encounters are non-actionable.
            return {
                "result": "already_met",
                "handle": target.handle,
                "first_name": other.first_name,
            }

        confirmation, created = EventMeetingConfirmation.objects.get_or_create(
            event=event, confirmer=confirmer, other_user=other
        )
        if not created:
            return {"result": "duplicate"}

        reverse_exists = EventMeetingConfirmation.objects.filter(
            event=event, confirmer=other, other_user=confirmer
        ).exists()
        if reverse_exists:
            encounter, _enc_created = _create_or_get_encounter(confirmer, other, event)
            if encounter.status != "active":
                logger.info(
                    "Lobby reciprocal confirmation kept hidden for event %s "
                    "(encounter %s, status %s)",
                    event.pk,
                    encounter.pk,
                    encounter.status,
                )
                return {"result": "encounter_hidden"}
            logger.info(
                "Lobby permanent encounter for event %s (pair %s+%s)",
                event.pk,
                low.pk,
                high.pk,
            )
            # §12: the FIRST confirmer gets a persisted in-app notification —
            # they are not necessarily on the page (and the recap has no live
            # socket, §7.6), so a realtime hint alone would never reach them.
            notify_encounter_created(other, confirmer)
            from crush_lu.services import funnel_events

            funnel_events.record_mutual_meeting(
                (confirmer.pk, other.pk),
                pair_key=f"lobby:{event.pk}:{low.pk}:{high.pk}",
                source="event_lobby",
                event_id=event.pk,
            )
            return {
                "result": "encounter",
                "handle": target.handle,
                "first_name": other.first_name,
                "recipient_user_id": other.pk,
            }

    logger.info(
        "Lobby meeting confirmation for event %s (confirmation %s)",
        event.pk,
        confirmation.pk,
    )
    return {"result": "confirmed", "recipient_user_id": other.pk}


def notify_encounter_created(recipient, counterpart) -> None:
    """Persist the "{first_name} was added to People I've Met." bell row (§12).

    In-app ONLY: written straight to ``Notification`` (the
    ``notify_report_filed`` precedent) so MVP emits no push, email, APNS, or
    SMS (§19). Best-effort — a notification failure must never roll back the
    encounter.
    """
    from django.urls import NoReverseMatch
    from django.utils import translation

    from crush_lu.models import Notification

    try:
        from crush_lu.email_helpers import get_user_preferred_language

        lang = get_user_preferred_language(user=recipient, default="en")
    except Exception:
        lang = "en"

    try:
        link_url = reverse("crush_lu:event_lobby_people")
    except NoReverseMatch:
        link_url = ""

    name = counterpart.first_name or ""
    try:
        with translation.override(lang):
            title = str(_("People I've Met"))
            body = str(_("%(name)s was added to People I've Met.") % {"name": name})
        Notification.objects.create(
            user=recipient,
            notification_type="event_lobby_encounter",
            title=title[:200],
            body=body,
            link_url=link_url,
            metadata={},
        )
    except Exception:
        logger.exception(
            "Failed writing encounter notification for user %s", recipient.pk
        )


# ---------------------------------------------------------------------------
# People I've Met — permanent collection (§7.8)
# ---------------------------------------------------------------------------


def get_people_ive_met(user) -> list[dict]:
    """The flat, chronological permanent collection (§7.8), newest first.

    One entry per pair; current photo + first name only; no event, date,
    counter, or history. Entries disappear while either side is
    inactive/excluded or the pair is blocked; the viewer must be an active
    Connect member (deactivation hides the whole collection)."""
    from crush_lu.models import ConfirmedEncounter

    if not user.is_authenticated or not _is_active_connect_member(user):
        return []

    blocked = blocked_user_ids(user)
    entries = []
    encounters = (
        ConfirmedEncounter.objects.filter(
            Q(user_low=user) | Q(user_high=user), status="active"
        )
        .select_related(
            "user_low",
            "user_high",
            "user_low__crushprofile",
            "user_high__crushprofile",
            "user_low__crush_connect_membership",
            "user_high__crush_connect_membership",
        )
        .order_by("-created_at")
    )
    shown = []
    for encounter in encounters:
        other = encounter.counterpart_of(user)
        if other.pk in blocked or not _can_appear_in_collection(other):
            continue
        shown.append((encounter, other))
    focus = _photo_focus(user, [other.pk for _encounter, other in shown])
    for encounter, other in shown:
        entries.append(
            {
                "user_id": other.pk,
                "first_name": other.first_name,
                "photo_url": _encounter_photo_url(other.pk),
                "photo_focus": focus.get(other.pk, ""),
                "profile_url": reverse(
                    "crush_lu:event_lobby_person", kwargs={"user_id": other.pk}
                ),
                "created_at": encounter.created_at.isoformat(),
            }
        )
    return entries


def encounter_counterpart(viewer, user_id):
    """Return the other user IFF ``viewer`` has an active permanent encounter
    with them and they can still appear (§13: full-profile access is
    authorized by the encounter, not an unguessable id). Else None."""
    from django.contrib.auth.models import User

    from crush_lu.models import ConfirmedEncounter

    if not _is_active_connect_member(viewer):
        return None
    other = (
        User.objects.select_related("crushprofile", "crush_connect_membership")
        .filter(pk=user_id)
        .first()
    )
    if other is None or other.pk == viewer.pk:
        return None
    if is_blocked_pair(viewer, other) or not _can_appear_in_collection(other):
        return None
    low, high = ConfirmedEncounter.canonical_pair(viewer, other)
    has_active = ConfirmedEncounter.objects.filter(
        user_low=low, user_high=high, status="active"
    ).exists()
    return other if has_active else None


# ═══════════════════════════════════════════════════════════════════════════
# REMOVAL REVIEW WORKFLOW — ported from PR #633 (Codex)
# ═══════════════════════════════════════════════════════════════════════════


def submit_encounter_removal_request(user, encounter_handle, reason, details=""):
    """Submit a private removal request for a confirmed encounter.

    Immediately hides the encounter for both parties (two-sided hiding)
    and queues it for coach/Support review.
    """
    from crush_lu.models import ConfirmedEncounter, ConfirmedEncounterRemovalRequest

    if not _is_active_connect_member(user):
        raise LobbyAccessError("not_available")

    # Validate reason
    valid_reasons = dict(ConfirmedEncounterRemovalRequest.REASON_CHOICES)
    if reason not in valid_reasons:
        raise LobbyAccessError("invalid_reason")

    # People-I've-Met addresses the counterpart with this member-visible
    # handle. Resolve the exact canonical pair; never fall back to "the user's
    # only encounter", which can hide the wrong person or raise when several
    # encounters exist.
    try:
        counterpart_id = int(encounter_handle)
    except (TypeError, ValueError):
        raise LobbyAccessError("not_available") from None
    if counterpart_id <= 0 or counterpart_id == user.pk:
        raise LobbyAccessError("not_available")

    details = (details or "").strip()[:500]

    with transaction.atomic():
        try:
            encounter = (
                ConfirmedEncounter.objects.select_for_update()
                .filter(
                    Q(user_low=user, user_high_id=counterpart_id)
                    | Q(user_high=user, user_low_id=counterpart_id),
                    status="active",
                )
                .get()
            )
        except ConfirmedEncounter.DoesNotExist:
            raise LobbyAccessError("not_available") from None

        # Create the removal request
        removal_request = ConfirmedEncounterRemovalRequest.objects.create(
            encounter=encounter,
            requested_by=user,
            reason=reason,
            details=details,
        )

        # Immediately hide the encounter for both parties
        encounter.status = "removal_pending"
        encounter.hidden_at = timezone.now()
        encounter.save(update_fields=["status", "hidden_at"])

    logger.info(
        "Encounter removal requested: encounter=%s user=%s reason=%s",
        encounter.pk,
        user.pk,
        reason,
    )

    return removal_request


def reviewable_removal_requests(user):
    """Return removal requests that the given user can review.

    Staff see all. Coaches remain denied until requests can be scoped to an
    assigned member or event; exposing the global queue would disclose private
    safety details and allow cross-scope moderation.
    """
    from crush_lu.models import ConfirmedEncounterRemovalRequest

    if not user.is_authenticated:
        return ConfirmedEncounterRemovalRequest.objects.none()

    # Coach accounts receive ``is_staff`` for their dedicated admin surfaces,
    # so plain staff status is not enough to authorize this private global
    # queue. Superusers retain emergency access; ordinary coach accounts stay
    # denied until member/event scoping exists.
    coach = getattr(user, "crushcoach", None)
    if coach and not user.is_superuser:
        return ConfirmedEncounterRemovalRequest.objects.none()

    # Support/admin staff can see all.
    if user.is_staff:
        return ConfirmedEncounterRemovalRequest.objects.all()

    return ConfirmedEncounterRemovalRequest.objects.none()


def review_encounter_removal_request(actor, request_id, decision, notes):
    """Record a moderation outcome for a removal request.

    Decisions:
    - approve: encounter permanently removed
    - keep_hidden: encounter stays hidden (removal_pending)
    - restore: encounter visibility restored to active
    """
    from crush_lu.models import ConfirmedEncounterRemovalRequest

    valid_decisions = {"approve", "keep_hidden", "restore"}
    notes = (notes or "").strip()

    if decision not in valid_decisions or not notes or len(notes) > 1000:
        raise LobbyAccessError("invalid_request")

    with transaction.atomic():
        try:
            removal_request = (
                reviewable_removal_requests(actor)
                .select_for_update()
                .select_related("encounter")
                .get(pk=request_id, status="pending")
            )
        except ConfirmedEncounterRemovalRequest.DoesNotExist:
            raise LobbyAccessError("not_available") from None

        encounter = removal_request.encounter
        now = timezone.now()

        # The queue is staff-only until coach scope can be enforced.
        removal_request.reviewed_by_staff = actor

        removal_request.reviewed_at = now
        removal_request.resolution_notes = notes

        if decision == "approve":
            removal_request.status = "approved"
            encounter.status = "removed"
            encounter.removed_at = now
        elif decision == "keep_hidden":
            removal_request.status = "kept_hidden"
            # Encounter stays in removal_pending state
        elif decision == "restore":
            removal_request.status = "restored"
            encounter.status = "active"
            encounter.hidden_at = None

        removal_request.save()
        encounter.save()

    logger.info(
        "Encounter removal reviewed: request=%s decision=%s actor=%s",
        request_id,
        decision,
        actor.pk,
    )

    return removal_request


def get_people_met_profile(user, handle):
    """Get full profile for a People I've Met entry by handle.

    Used by the removal request flow to show who is being reported.
    """
    if not _is_active_connect_member(user):
        raise LobbyAccessError("not_available")

    # Find encounter by user (handle is the other user's opaque id)
    # For now, we look up by user_id since handles are per-event
    try:
        other_user_id = int(handle)
    except (ValueError, TypeError):
        raise LobbyAccessError("not_available") from None

    other = encounter_counterpart(user, other_user_id)
    if other is None:
        raise LobbyAccessError("not_available")

    return {
        "user_id": other.pk,
        "first_name": other.first_name,
        "photo_url": _encounter_photo_url(other.pk),
        "photo_focus": _photo_focus(user, [other.pk]).get(other.pk, ""),
        "handle": handle,
    }
