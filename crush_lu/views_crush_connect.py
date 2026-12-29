"""Crush Connect onboarding, catalogue, hub, and coach-pick views."""

import logging
from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth import get_user_model
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils.http import urlencode
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.views.decorators.http import require_POST

from crush_lu.connect_phase import (
    candidate_access_open,
    cycle_access_open,
)
from crush_lu.decorators import coach_required, crush_login_required
from crush_lu.email_helpers import send_crush_connect_catalogue_welcome
from crush_lu.ios_app_utils import premium_active_here, premium_hidden
from crush_lu.models import CrushConnectMembership, CrushProfile, EventRegistration
from crush_lu.services import funnel_events
from crush_lu.services.premium_billing import entitled_q
from crush_lu.services.premium_coach_contact import premium_coach_whatsapp
from crush_lu.onboarding_connect import (
    TOTAL_STEPS,
    annotate_steps,
    clamp_step,
    form_for_step,
    progress_pct,
    step_for,
    step_for_key,
)

logger = logging.getLogger(__name__)

User = get_user_model()

ONBOARDING_EVENT_SESSION_KEY = "crush_connect_onboarding_event_id"


@staff_member_required
def dev_connect_card_preview(request, user_id: int):
    """
    Render one Connect candidate card in isolation for visual review.

    Staff-only. Not gated by the CRUSH_CONNECT_LAUNCHED flag — staff need to
    preview the card UI long before public launch.
    """
    target = get_object_or_404(
        User.objects.select_related("crushprofile", "crush_connect_membership"),
        pk=user_id,
    )
    context = {
        "target": target,
        "target_profile": getattr(target, "crushprofile", None),
        "target_membership": getattr(target, "crush_connect_membership", None),
    }
    return render(request, "crush_lu/crush_connect/dev_card_preview.html", context)


def _user_has_connect_premium(user) -> bool:
    """True for an approved profile with an active Premium membership."""
    profile = getattr(user, "crushprofile", None)
    if (
        profile is None
        or not profile.is_approved
        or not profile.is_active
        or not user.is_active
    ):
        return False
    return profile.has_active_premium


def _user_is_connect_candidate_eligible(user) -> bool:
    """Verified profile + Connect identity gate: may opt in to candidate catalogue.

    A coach call, LuxID or verified in-person event attendance is the ticket
    into the catalogue. Members without LuxID (e.g. cross-border attendees)
    qualify once a coach verified them on a call or at the door of an event
    (Issue #539; coach call added 2026-12-13).
    """
    profile = getattr(user, "crushprofile", None)
    if (
        profile is None
        or not profile.is_approved
        or not profile.is_active
        or not user.is_active
    ):
        return False
    return profile.is_connect_identity_verified


def _user_passes_pre_onboarding_gate(user) -> bool:
    """Identity-verified first: a verified profile that passes the Connect identity gate may opt in.

    Identity verification is the entry requirement for collecting ANY extended Crush Connect
    data — Premium and non-Premium members must have verified identity
    (a coach call, LuxID connected or at least 1 in-person event attended) before starting
    the onboarding wizard. Already-onboarded members are grandfathered by the callers (they
    completed opt-in under the rules that applied then).
    """
    profile = getattr(user, "crushprofile", None)
    if (
        profile is None
        or not profile.is_approved
        or not profile.is_active
        or not user.is_active
    ):
        return False
    return profile.is_connect_identity_verified


def _photo_flagged_fake(user) -> bool:
    """A coach flagged this member's photo as fake.

    Treated as a coach exclusion even if an admin later lifts
    ``excluded_by_coach``: the catalogue keeps hiding the member, so a gate
    that let them onboard (or asked for a new photo) would only mislead them.
    """
    profile = getattr(user, "crushprofile", None)
    return profile is not None and profile.photo_review_status == "flagged_fake"


def _hub_access_blocker(user):
    """Gate for the Crush Connect hub.

    The hub is the shared landing for onboarded members and the preparation
    surface for eligible members who
    have not opted in yet. It never bounces a candidate onward to the catalogue
    page; feature routes retain their own onboarding gates.
    """
    if user.is_staff:
        return None

    if not candidate_access_open():
        return redirect("crush_lu:crush_connect_teaser")

    membership = getattr(user, "crush_connect_membership", None)
    if membership is not None and membership.excluded_by_coach:
        return redirect("crush_lu:crush_connect_teaser")
    if _photo_flagged_fake(user):
        return redirect("crush_lu:crush_connect_teaser")

    if membership is None or membership.onboarded_at is None:
        if not _user_passes_pre_onboarding_gate(user):
            return redirect("crush_lu:crush_connect_teaser")
        # The personal hub is also the preparation surface. Members who have
        # already passed the existing beta/identity gate may see their real
        # checklist here before opting in; every actual Connect feature keeps
        # its own onboarding gate, so this does not widen access to cards.
        return None

    return None


def _connect_trust_status(profile):
    """Return the member-facing verification label, and nothing sensitive.

    LuxID claims and event/check-in provenance deliberately stay server-side.
    The hub receives only the approved labels and the LuxID-only product
    explanation. A LuxID-only member a coach has also spoken to (a Connect
    real-person check, and only while the badge flag is on) gets
    ``luxid_video`` / ``luxid_voice`` instead of ``luxid``. The check is
    badge-only and does not unlock Connect Week, so both explanations keep
    saying that taking part in an event does.
    """
    if profile is None:
        return None

    has_luxid = profile.has_luxid_connected
    from crush_lu.services.connect_verification import (
        has_valid_video_admission,
        human_verification_policy_applies,
    )

    # Physical evidence first: the gold badge outranks every remote check, and
    # a member with both keeps the stronger label. "Met in person" needs the
    # same coach-confirmed check-in as the public gold badge, never only the
    # Connect Week event gate (which also admits legacy approvals).
    met = profile.public_verification.kind == "met"
    if met and has_luxid:
        return {
            "kind": "double",
            "label": _("Verified with LuxID and met in person"),
            "explanation": _(
                "LuxID confirmed your identity online, and a Crush Coach met you at a Crush.lu event."
            ),
        }
    if met:
        return {
            "kind": "event",
            "label": _("Met in person at a Crush event"),
            "explanation": _("A Crush Coach met you at a Crush.lu event."),
        }
    if has_valid_video_admission(profile.user):
        return {
            "kind": "video_admission",
            "label": _("LuxID and coach video verification complete"),
            "explanation": _(
                "Your human verification for Connect Week is complete. Your photo, Connect setup and participation requirements still apply."
            ),
        }
    if profile.has_attended_event:
        # Connect Week access from an earlier, coach-attested approval with no
        # recorded check-in. Access is unchanged; only the claim is narrower.
        return {
            "kind": "event_access",
            "label": _("Connect Week unlocked"),
            "explanation": _(
                "Your earlier verification gives you access to Connect Week. Check in with a coach at your next Crush.lu event to earn the gold “Met in person” badge."
            ),
        }
    video_route = human_verification_policy_applies(profile.user)
    if has_luxid:
        from crush_lu.services.real_person_check import (
            granted_badge_medium,
            real_person_badge_visible,
        )

        # Same gate as the badge other members see: flags first, so this costs
        # nothing while the feature is off.
        coach_call = (
            granted_badge_medium(profile) if real_person_badge_visible() else ""
        )
        if coach_call == "video":
            return {
                "kind": "luxid_video",
                "label": _("Verified with LuxID and a coach video call"),
                "explanation": _(
                    "LuxID confirms your identity, and a Crush coach confirmed on a video call that you are a real person. Taking part in a Crush event unlocks the active Connect journey and up to two new profiles a day, once the other steps are complete."
                ),
            }
        if coach_call == "voice":
            return {
                "kind": "luxid_voice",
                "label": _("Verified with LuxID and a coach call"),
                "explanation": _(
                    "LuxID confirms your identity, and a Crush coach spoke with you and confirmed that you are a real person. Taking part in a Crush event unlocks the active Connect journey and up to two new profiles a day, once the other steps are complete."
                ),
            }
        return {
            "kind": "luxid",
            "label": _("Verified with LuxID"),
            "explanation": (
                _(
                    "LuxID confirms your identity. A coach check-in at a Crush event or a coach video verification unlocks the active Connect journey and up to two new profiles a day, once the other steps are complete."
                )
                if video_route
                else _(
                    "LuxID confirms your identity. Taking part in a Crush event unlocks the active Connect journey and up to two new profiles a day, once the other steps are complete."
                )
            ),
        }
    if profile.is_coach_call_verified:
        # In Connect and the Mix on the strength of a call alone (2026-12-13).
        # Say what the call covers, and what still opens Connect Week.
        return {
            "kind": "coach_call",
            "label": _("Verified by a coach call"),
            "explanation": _(
                "A Crush coach spoke with you and approved your profile, so you can join Crush Connect and the Mix. Taking part in a Crush event unlocks the active Connect journey and up to two new profiles a day, once the other steps are complete."
            ),
        }
    return None


def _real_person_check_note(user, profile):
    """The hub note that tells a member a coach may reach out, or ``None``.

    Shown only to members of the real-person check cohort who have no badge
    yet, and only while the badge flag is on (which includes the tooling
    flag): the note promises a badge on their card, so it must not appear
    while nobody can see one. Flags are checked first, so a switched-off
    feature costs the hub no query. A member the queue keeps from every coach
    (said no within the cooldown, or has an unresolved fake-profile report)
    does not get it either (``member_awaits_outreach``).

    Spec: ai-memory-hub/specs/2026-10-24-crush-connect-real-person-check.md
    (copy approved as D10)
    """
    from crush_lu.services.real_person_check import (
        member_awaits_outreach,
        real_person_badge_visible,
    )

    if profile is None or not real_person_badge_visible():
        return None
    # A badge already earned (a door badge cannot be here: the cohort excludes
    # coach-attested photos), so the invitation no longer applies.
    if profile.real_person_badge:
        return None
    if not member_awaits_outreach(user):
        return None
    return _(
        "To confirm every Connect member is a real person, a Crush coach may text you and suggest a short video or voice call. It's optional: it adds a badge to your card and changes nothing else."
    )


def _real_person_call_card(user):
    """The hub card that sends a member to their coach's video call, or ``None``.

    Shown only while the member holds a live real-person check whose call they
    may join (``member_call_check``: tooling flag on, video calls available,
    claim not lapsed, every coach-side guard clear). It does not wait for the
    badge flag: the call is a conversation with a coach, not a promise about
    other members seeing something. A switched-off feature costs the hub no
    query.

    Spec: ai-memory-hub/specs/2026-10-24-crush-connect-real-person-check.md (D12)
    """
    from crush_lu.services.real_person_check import member_call_check

    check = member_call_check(user)
    if check is None:
        return None
    return {
        "url": reverse("crush_lu:crush_connect_real_person_call", args=[check.pk]),
        "coach_name": check.coach.user.first_name,
    }


def _active_assigned_coach(profile):
    """The member's assigned coach, only while that coach is active."""
    coach = getattr(profile, "assigned_coach", None)
    return coach if coach is not None and coach.is_active else None


def _connect_readiness(user):
    """Build the personal, real-state checklist for the active Connect route.

    This is guidance, not a second entitlement system: the existing phase,
    opt-in, Premium and feature-specific gates remain authoritative. Recent
    activity is intentionally absent because it is not a requester-side gate
    for receiving Connect Week cards; ``last_login`` only filters people who
    may be presented as candidates, and the cycle requester gate does not read
    it.
    """
    profile = getattr(user, "crushprofile", None)
    membership = getattr(user, "crush_connect_membership", None)

    profile_approved = bool(profile and profile.is_approved)
    identity_verified = bool(profile and profile.is_connect_identity_verified)
    event_verified = bool(profile and profile.has_attended_event)
    from crush_lu.services.connect_verification import (
        human_verification_method,
        human_verification_policy_applies,
    )

    new_policy = human_verification_policy_applies(user)
    human_verified = (
        bool(human_verification_method(user)) if new_policy else event_verified
    )
    photo_needs_revision = bool(
        profile and profile.photo_review_status == "needs_revision"
    )
    # A fake flag also leaves the step open, but never prompts a photo swap.
    photo_moderated = photo_needs_revision or bool(
        profile and profile.photo_review_status == "flagged_fake"
    )
    from crush_lu.services.photo_publication import primary_photo_in_review

    # Others see the member only once a coach approved a photo (same rule
    # both ways), so a photo still in review leaves this step open.
    photo_in_review = primary_photo_in_review(profile)
    has_photo = bool(
        profile and profile.photo_1 and not photo_moderated and not photo_in_review
    )
    has_photo_consent = bool(membership and membership.photo_share_consent)
    is_onboarded = bool(membership and membership.is_onboarded)
    has_questions = bool(membership and membership.has_gate_questions)

    onboarding_url = reverse("crush_lu:crush_connect_onboarding")
    questions_url = (
        reverse("crush_lu:crush_connect_profile_edit") + "?section=questions"
        if is_onboarded
        else onboarding_url
    )
    # An approved member has nothing left on the verify page, which sends them
    # back to Crush ID: the step's own button then looped (review 2026-12-13,
    # M10). The Connect page is where an approved member links LuxID or picks
    # an event, so send them there.
    identity_url = (
        reverse("crush_lu:crush_connect_teaser") + "#connect-eligibility-heading"
        if profile_approved
        else reverse("crush_lu:edit_profile")
    )

    steps = [
        {
            "key": "identity",
            "complete": profile_approved and identity_verified,
            "title": _("Verified profile and identity"),
            "description": _(
                "Your Crush profile must be approved and your identity confirmed before Connect can show you suggestions."
            ),
            "cta_label": _("Complete verification"),
            "cta_url": identity_url,
        },
        {
            "key": "active_verification",
            "complete": human_verified,
            "title": (
                _("Coach verification") if new_policy else _("Crush event verification")
            ),
            "description": (
                _(
                    "Meet a coach at an event, or link LuxID and complete a coach video verification to open Connect Week."
                )
                if new_policy
                else _(
                    "A confirmed participation at a Crush event unlocks the active journey with up to two new profiles per day."
                )
            ),
            "cta_label": (
                _("Choose my verification route")
                if new_policy
                else _("Browse upcoming events")
            ),
            "cta_url": reverse(
                "crush_lu:connect_verification" if new_policy else "crush_lu:event_list"
            ),
        },
        {
            "key": "photo",
            "complete": has_photo,
            "title": (
                _("Profile photo review")
                if photo_needs_revision or photo_in_review
                else _("Profile photo")
            ),
            "description": (
                _(
                    "A coach requested an updated photo. Please upload a clear photo of yourself."
                )
                if photo_needs_revision
                else (
                    _(
                        "A coach is checking your photo. Connect opens for you as soon as it is approved."
                    )
                    if photo_in_review
                    else _(
                        "A profile photo is required for your daily Connect suggestions."
                    )
                )
            ),
            "cta_label": (
                _("Update photo")
                if photo_needs_revision
                else _("View my photos") if photo_in_review else _("Add a photo")
            ),
            "cta_url": reverse("crush_lu:edit_profile") + "?section=photos",
        },
        {
            "key": "photo_consent",
            "complete": has_photo_consent,
            "title": _("Photo sharing consent"),
            "description": _(
                "Confirm that your clear photo may be shown only to the few verified members matched with you."
            ),
            "cta_label": _("Review photo consent"),
            "cta_url": questions_url,
        },
        {
            "key": "onboarding",
            "complete": is_onboarded,
            "title": _("Connect onboarding"),
            "description": _(
                "Complete the Connect onboarding to set your preferences and explicitly opt in."
            ),
            "cta_label": _("Continue onboarding"),
            "cta_url": onboarding_url,
        },
        {
            "key": "questions",
            "complete": has_questions,
            "title": _("Your three Connect questions"),
            "description": _(
                "Choose and answer three questions so matched members can discover you in the same respectful way."
            ),
            "cta_label": _("Choose my questions"),
            "cta_url": questions_url,
        },
    ]
    completed_count = sum(step["complete"] for step in steps)
    return {
        "steps": sorted(steps, key=lambda step: step["complete"]),
        "completed_count": completed_count,
        "total_count": len(steps),
        "is_complete": completed_count == len(steps),
        "trust_status": _connect_trust_status(profile),
    }


def _connect_done_url(user) -> str:
    """Where a finished member lands: Connect Week when open, else the Mix."""
    return (
        "crush_lu:connect_week_home"
        if cycle_access_open(user)
        else "crush_lu:crush_connect_catalogue_status"
    )


def _onboarding_gate(request):
    """
    Guard shared by the wizard routes. Returns ``(response, membership, done_url)``:
      - ``response`` is a redirect that should bounce the user, or ``None`` to
        proceed.
      - ``membership`` is the get_or_create'd ``CrushConnectMembership`` (``None``
        when bounced before it's created).
      - ``done_url`` is the named URL a finished member belongs on.

    Order mirrors the legacy inline gate: staff bypass the launch flag (not the
    eligibility-for-redirect), flag off → teaser, ineligible → teaser, excluded
    → teaser, already onboarded → done_url.
    """
    user = request.user
    done_url = _connect_done_url(user)

    if not user.is_staff and not candidate_access_open():
        return redirect("crush_lu:crush_connect_teaser"), None, done_url

    # Grandfather already-onboarded members (and bounce excluded ones) BEFORE the
    # LuxID gate, so the gate only ever guards NEW opt-ins / data collection.
    # Read the membership without creating one for an ineligible user.
    existing = getattr(user, "crush_connect_membership", None)
    if _photo_flagged_fake(user):
        # Same bounce as a coach exclusion, never the photo prompt below:
        # inviting a new upload would only invite laundering the flag.
        return redirect("crush_lu:crush_connect_teaser"), existing, done_url
    if existing is not None:
        if existing.excluded_by_coach:
            return redirect("crush_lu:crush_connect_teaser"), existing, done_url
        if existing.is_onboarded:
            return redirect(done_url), existing, done_url

    # LuxID-first opt-in gate: no extended data is collected without LuxID.
    if not user.is_staff and not _user_passes_pre_onboarding_gate(user):
        return redirect("crush_lu:crush_connect_teaser"), existing, done_url

    # Check for photo_1 (which is optional for events but required for Connect)
    profile = getattr(user, "crushprofile", None)
    if (
        not user.is_staff
        and profile
        and (not profile.photo_1 or profile.photo_review_status == "needs_revision")
    ):
        from django.contrib import messages

        if profile.photo_review_status == "needs_revision":
            messages.warning(
                request,
                _(
                    "A coach requested an updated profile photo. Please upload a clear photo showing your face to continue."
                ),
            )
        else:
            messages.warning(
                request, _("Please upload a profile photo to join Crush Connect.")
            )
        # Land on the photo section directly, and carry a same-app ``next``
        # back to onboarding instead of stranding the member on the generic
        # profile overview (UX Wave 3, 6-01). The ``next`` URL must carry the
        # originating ``event_id`` too: ``crush_connect_onboarding`` pops
        # ``ONBOARDING_EVENT_SESSION_KEY`` unconditionally on every visit and
        # only re-derives it from the query string, so a bare ``next`` here
        # would silently drop which Event Lobby the member came from.
        next_url = reverse("crush_lu:crush_connect_onboarding")
        origin_event_id = request.session.get(ONBOARDING_EVENT_SESSION_KEY)
        if origin_event_id is not None:
            next_url = f"{next_url}?{urlencode({'event_id': origin_event_id})}"
        query = urlencode({"section": "photos", "next": next_url})
        return (
            redirect(f"{reverse('crush_lu:edit_profile')}?{query}"),
            existing,
            done_url,
        )

    membership, _created = CrushConnectMembership.objects.get_or_create(user=user)
    return None, membership, done_url


@crush_login_required
def crush_connect_onboarding(request):
    """
    Smart-resume entry for the Crush Connect wizard. Routes the user to their
    current step. URL name unchanged so every existing redirect target still
    points here.
    """
    # An Event Lobby CTA carries the event it came from. Record that origin in the
    # session BEFORE any gate redirects (e.g. edit_profile for a missing photo),
    # so resuming onboarding after photo upload preserves the originating event.
    request.session.pop(ONBOARDING_EVENT_SESSION_KEY, None)
    raw_event_id = request.GET.get("event_id")
    if raw_event_id and getattr(request.user, "is_authenticated", False):
        try:
            event_id = int(raw_event_id)
        except (TypeError, ValueError):
            event_id = None
        if event_id is not None:
            registration = (
                EventRegistration.objects.filter(
                    event_id=event_id,
                    user=request.user,
                    status="attended",
                    event__is_published=True,
                    event__is_cancelled=False,
                )
                .select_related("event")
                .first()
            )
            if registration is not None:
                from crush_lu.services.event_lobby import lobby_admission_open

                if lobby_admission_open(registration.event):
                    request.session[ONBOARDING_EVENT_SESSION_KEY] = event_id

    response, membership, _done = _onboarding_gate(request)
    if response is not None:
        return response

    return redirect(
        "crush_lu:crush_connect_onboarding_step",
        step=clamp_step(membership.onboarding_step),
    )


def _emit_onboarding_complete(request):
    """The appropriate Connect Week/Mix welcome; also sends the welcome mail."""
    if not cycle_access_open(request.user):
        send_crush_connect_catalogue_welcome(request.user, request)
    return _(
        "You are now visible in Crush Connect. Open Today to see your next step, or check Requests for invitations."
    )


def _recompute_member_match_scores(user):
    """Refresh the member's trait-based MatchScores after their Connect traits
    change. Best-effort — scoring is a soft compatibility signal (missing pairs
    are neutral), so a failure must never block onboarding or an edit save."""
    try:
        from crush_lu.matching import update_match_scores_for_user

        update_match_scores_for_user(user)
    except Exception:  # pragma: no cover - never block the user flow
        import logging

        logging.getLogger(__name__).exception(
            "Crush Connect match-score recompute failed for user %s", user.pk
        )


def _step3_selection_context(form):
    """Selected language codes + interest ids for the step-3 / edit-section
    chip ``checked`` state, read from the bound form so an invalid re-render
    keeps the user's just-submitted choices."""
    langs = form["languages"].value() or []
    raw_ids = form["interests"].value() or []
    selected_ids = set()
    for v in raw_ids:
        try:
            selected_ids.add(int(getattr(v, "pk", v)))
        except (TypeError, ValueError):
            continue
    return {
        "selected_languages": set(langs),
        "selected_interest_ids": selected_ids,
    }


def _selected_trait_ids(form, field_name):
    """Selected Trait ids for a checkbox field, read from the bound form so an
    invalid re-render (and the legacy prefill) keep their checked state."""
    raw = form[field_name].value() or []
    out = set()
    for v in raw:
        try:
            out.add(int(getattr(v, "pk", v)))
        except (TypeError, ValueError):
            continue
    return out


def _connect_trait_context(cfg_key, form):
    """Chip ``checked`` state for the trait steps, keyed per step."""
    if cfg_key == "lifestyle":
        return {
            "selected_quality_ids": _selected_trait_ids(form, "qualities"),
            "selected_defect_ids": _selected_trait_ids(form, "defects"),
        }
    if cfg_key == "ideal_match":
        return {"selected_sought_ids": _selected_trait_ids(form, "sought_qualities")}
    return {}


def onboarding_form(membership, profile, step, data=None):
    """The form of a wizard step, with what was sent or else with what is known
    about the member so far."""
    form_class = form_for_step(step)
    if data is not None:
        return form_class(data, instance=membership)
    cfg = step_for(step)
    initial = {}
    # FIRST-time-only prefill (membership field still empty), so a deliberate
    # clear on a back-edit isn't re-populated. The trait prefill is the lazy
    # migration of the legacy "Ideal Crush" data off CrushProfile: the member
    # confirms (and consents to) it through the wizard before it persists.
    if cfg.key == "languages" and not membership.languages and profile:
        initial["languages"] = list(profile.event_languages or [])
    elif cfg.key == "lifestyle" and profile:
        if not membership.qualities.exists() and profile.qualities.exists():
            initial["qualities"] = list(profile.qualities.all())
        if not membership.defects.exists() and profile.defects.exists():
            initial["defects"] = list(profile.defects.all())
    elif cfg.key == "ideal_match" and profile:
        if not membership.sought_qualities.exists():
            if profile.sought_qualities.exists():
                initial["sought_qualities"] = list(profile.sought_qualities.all())
            if profile.first_step_preference:
                initial["first_step_preference"] = profile.first_step_preference
            initial["astro_enabled"] = profile.astro_enabled
            # Age/gender prefs migrate from the legacy Ideal Crush too, so a
            # first-time opt-in with existing profile preferences doesn't
            # overwrite them with the wizard's open defaults.
            if profile.preferred_genders:
                initial["preferred_genders"] = list(profile.preferred_genders)
            initial["preferred_age_min"] = profile.preferred_age_min
            initial["preferred_age_max"] = profile.preferred_age_max
    return form_class(instance=membership, initial=initial)


def save_onboarding_step(request, membership, step, form):
    """Store a valid step. Returns where the member goes on, and what to say to
    one who has just finished (else None)."""
    done_url = _connect_done_url(request.user)
    # Stamp the start time exactly once, on first successful POST.
    if membership.onboarding_started_at is None:
        membership.onboarding_started_at = timezone.now()
    obj = form.save()  # commit=True → fields AND M2M (interests) persist
    new_pointer = max(clamp_step(membership.onboarding_step), step + 1)

    if step == TOTAL_STEPS:
        obj.onboarded_at = timezone.now()
        obj.onboarding_step = TOTAL_STEPS
        obj.save(
            update_fields=[
                "onboarded_at",
                "onboarding_step",
                "onboarding_started_at",
            ]
        )
        funnel_events.record(
            request.user.id,
            "connect_activated",
            dedupe_key=f"connect_activated:{request.user.id}",
        )
        text = _emit_onboarding_complete(request)
        # Member is now in the pool — refresh compatibility highlights.
        _recompute_member_match_scores(request.user)
        # Crush Connect Event Lobby: a checked-in guest who completes
        # onboarding while a lobby or recap is open joins immediately
        # (spec §5.3/§10.2). Best-effort — never let the lobby break
        # onboarding completion.
        originating_event_id = request.session.pop(ONBOARDING_EVENT_SESSION_KEY, None)
        joined_participations = []
        try:
            from crush_lu.services.event_lobby import (
                handle_onboarding_completed,
            )

            joined_participations = handle_onboarding_completed(request.user)
        except Exception:
            logger.exception(
                "Event lobby onboarding-join failed for user %s",
                request.user.pk,
            )
        for participation in joined_participations:
            try:
                from crush_lu.views_event_lobby import (
                    broadcast_participant_joined,
                )

                broadcast_participant_joined(participation.event_id, onboarded=True)
            except Exception:
                logger.exception(
                    "Event lobby onboarding broadcast failed for user %s "
                    "and event %s",
                    request.user.pk,
                    participation.event_id,
                )
        if joined_participations:
            selected_participation = joined_participations[0]
            if originating_event_id is not None:
                selected_participation = next(
                    (
                        participation
                        for participation in joined_participations
                        if participation.event_id == originating_event_id
                    ),
                    None,
                )
                # The origin may have closed while a member completed
                # the wizard. Do not surprise them by landing in an
                # unrelated overlapping recap.
                if selected_participation is None:
                    return redirect(done_url), text
            return (
                redirect(
                    "crush_lu:event_lobby",
                    event_id=selected_participation.event_id,
                ),
                text,
            )
        return redirect(done_url), text

    obj.onboarding_step = new_pointer
    obj.save(update_fields=["onboarding_step", "onboarding_started_at"])
    return redirect("crush_lu:crush_connect_onboarding_step", step=step + 1), None


@crush_login_required
def crush_connect_onboarding_step(request, step: int):
    """One server-side wizard step. Saves immediately, resumable, no skipping
    ahead (but completed steps stay editable)."""
    response, membership, _done = _onboarding_gate(request)
    if response is not None:
        return response

    step = clamp_step(step)
    pointer = clamp_step(membership.onboarding_step)
    # Block skipping ahead: revisit any completed step (step <= pointer) but
    # never jump past the furthest-reached step.
    if step > pointer:
        return redirect("crush_lu:crush_connect_onboarding_step", step=pointer)

    profile = getattr(request.user, "crushprofile", None)
    cfg = step_for(step)
    data = request.POST if request.method == "POST" else None
    form = onboarding_form(membership, profile, step, data)
    if data is not None and form.is_valid():
        response, text = save_onboarding_step(request, membership, step, form)
        if text:
            messages.success(request, text)
        return response

    context = {
        "form": form,
        "membership": membership,
        "profile": profile,
        "step": step,
        "step_cfg": cfg,
        "step_template": cfg.template,
        "total_steps": TOTAL_STEPS,
        "progress_pct": progress_pct(step),
        "connect_steps": annotate_steps(step),
        "prev_step": step - 1 if step > 1 else None,
        "is_final_step": step == TOTAL_STEPS,
    }
    if cfg.key == "languages":
        context.update(_step3_selection_context(form))
    context.update(_connect_trait_context(cfg.key, form))
    return render(request, "crush_lu/crush_connect/onboarding.html", context)


def _profile_summary_rows(membership):
    """The discovery group shows card content directly, other groups use summaries."""
    m = membership
    intention = m.get_relationship_goal_display() if m.relationship_goal else ""

    lifestyle = " · ".join(
        getattr(m, f"get_{field}_display")()
        for field in ("lifestyle_energy", "lifestyle_social", "lifestyle_pace")
        if getattr(m, field)
    )

    life = " · ".join(str(part) for part in m.life_situation_display)
    family = " · ".join(str(part) for part in m.family_future_display)

    gender_labels = dict(CrushProfile.GENDER_CHOICES)
    genders = m.preferred_genders or []
    who = (
        ", ".join(str(gender_labels.get(code, code)) for code in genders)
        if genders
        else _("Open to all")
    )
    ideal_match = _("%(who)s · ages %(lo)s–%(hi)s") % {
        "who": who,
        "lo": m.preferred_age_min,
        "hi": m.preferred_age_max,
    }

    # Coach summaries omit withheld answers. Keep a completed section distinct
    # from one the member has never filled in.
    if not life and m.work_field == "prefer_not_say":
        life = _("Prefer not to say")
    if not family and m.has_children == "prefer_not_say":
        family = _("Prefer not to say")

    def row(key, summary):
        return {"cfg": step_for_key(key), "summary": summary}

    return {
        "coach_rows": [row("intention", intention), row("lifestyle", lifestyle)],
        "private_rows": [
            row("life", life),
            row("family", family),
            row("ideal_match", ideal_match),
        ],
    }


def section_form(membership, cfg, data=None):
    """The form of one section of the Connect profile."""
    # The questions form drops its consent gate in edit mode.
    form_kwargs = {"for_edit": True} if cfg.key == "questions" else {}
    return form_for_step(cfg.n)(data, instance=membership, **form_kwargs)


def save_section(user, cfg, form):
    form.save()  # commit=True → interests/trait M2Ms included
    # Trait/preference edits change compatibility — refresh the scores.
    if cfg.key in ("lifestyle", "ideal_match"):
        _recompute_member_match_scores(user)
    return _("Your changes have been saved.")


def _profile_edit_blocker(user):
    """Where a member without a Connect profile goes instead, or None."""
    if not user.is_staff and not candidate_access_open():
        return redirect("crush_lu:crush_connect_teaser")
    membership = getattr(user, "crush_connect_membership", None)
    if membership is None or not membership.is_onboarded:
        # Not finished yet → into the wizard, not the editor.
        return redirect("crush_lu:crush_connect_onboarding")
    return None


@crush_login_required
def crush_connect_profile_edit(request):
    """
    Post-onboarding editor for Connect/catalogue answers. Mobile-first
    drill-down (mirrors the main profile editor): a tappable section index,
    each opening one focused section via ``?section=<key>``. Never touches
    ``onboarded_at`` / ``onboarding_step``.
    """
    user = request.user
    blocker = _profile_edit_blocker(user)
    if blocker is not None:
        return blocker

    membership = user.crush_connect_membership
    profile = getattr(user, "crushprofile", None)
    section_key = request.POST.get("section") or request.GET.get("section")
    active = step_for_key(section_key)

    # POST a known section → validate + save, then drop back to the index so
    # the member sees the updated summary. Invalid → re-render that section.
    if request.method == "POST" and active is not None:
        form = section_form(membership, active, request.POST)
        if form.is_valid():
            messages.success(request, save_section(user, active, form))
            return redirect("crush_lu:crush_connect_profile_edit")
    else:
        form = None

    # Detail mode: a known section is targeted (GET or invalid POST).
    if active is not None:
        if form is None:
            form = section_form(membership, active)
        context = {
            "mode": "detail",
            "membership": membership,
            "profile": profile,
            "cfg": active,
            "form": form,
            "editor_template": f"crush_lu/crush_connect/_edit_{active.key}.html",
        }
        if active.key == "life":
            context["height_choices"] = range(120, 231)
        if active.key == "ideal_match":
            context["age_choices"] = range(18, 100)
        if active.key == "languages":
            context.update(_step3_selection_context(form))
        context.update(_connect_trait_context(active.key, form))
        return render(request, "crush_lu/crush_connect/profile_edit.html", context)

    context = {
        "mode": "index",
        "membership": membership,
        "profile": profile,
        "prompts": membership.active_gate_questions,
        "language_section": step_for_key("languages"),
        "question_section": step_for_key("questions"),
        **_profile_summary_rows(membership),
    }
    return render(request, "crush_lu/crush_connect/profile_edit.html", context)


def _mix_blocker(request):
    """Where a member who has no Mix status goes instead, or None."""
    user = request.user

    if not user.is_staff and not candidate_access_open():
        return redirect("crush_lu:crush_connect_teaser")

    if not user.is_staff and not _user_is_connect_candidate_eligible(user):
        return redirect("crush_lu:crush_connect_teaser")

    membership = getattr(user, "crush_connect_membership", None)
    excluded = membership is not None and membership.excluded_by_coach
    if excluded or _photo_flagged_fake(user):
        return redirect("crush_lu:crush_connect_teaser")
    if membership is not None and membership.is_paused:
        return redirect("crush_lu:crush_connect_hub")
    if membership is None or not membership.is_onboarded:
        return redirect("crush_lu:crush_connect_onboarding")
    return None


def mix_state(request):
    """What the status page of the Mix shows."""
    user = request.user
    membership = getattr(user, "crush_connect_membership", None)
    from crush_lu.models import CrushConnectWaitlist

    # Before the public launch, selected waitlist testers receive beta access.
    # The teaser (the other home of the
    # join button) redirects every approved + LuxID member straight back here
    # once the candidate track opens, so this page has to carry the waitlist —
    # otherwise a beta candidate can never join the tester waitlist.
    # Tester selection stays silent — the member only ever sees their position.
    connect_launched = bool(getattr(settings, "CRUSH_CONNECT_LAUNCHED", False))
    waitlist_context = {
        "on_waitlist": False,
        "waitlist_position": None,
        "total_waitlist": 0,
    }
    if not connect_launched:
        entry = CrushConnectWaitlist.objects.filter(user=user).first()
        waitlist_context.update(
            {
                "on_waitlist": entry is not None,
                "waitlist_position": entry.waitlist_position if entry else None,
                "total_waitlist": CrushConnectWaitlist.objects.count(),
            }
        )

    from crush_lu.services.crush_connect import is_catalogue_eligible

    profile = getattr(user, "crushprofile", None)
    # Same sources as the hub, so the two pages never disagree about
    # visibility. Event verification and questions are readiness steps for
    # the active journey, not visibility gates, so they never "block" here.
    is_visible = is_catalogue_eligible(user)
    readiness = _connect_readiness(user)
    blocking_step = next(
        (
            step
            for step in readiness["steps"]
            if not step["complete"]
            and step["key"] in {"identity", "photo", "photo_consent", "onboarding"}
        ),
        None,
    )
    return {
        "membership": membership,
        "profile": profile,
        "gate_stat_rows": _gate_stat_rows(user, membership),
        "connect_launched": connect_launched,
        "is_visible": is_visible,
        "blocking_step": None if is_visible else blocking_step,
        "has_premium": premium_active_here(request, profile),
        "premium_coach": _active_assigned_coach(profile),
        **waitlist_context,
    }


@crush_login_required
def crush_connect_catalogue_status(request):
    """
    Status page for onboarded members: confirms they are in the catalogue,
    previews their profile, and shows anonymous Read-the-Photo totals.
    """
    blocker = _mix_blocker(request)
    if blocker is not None:
        return blocker
    return render(
        request, "crush_lu/crush_connect/catalogue_status.html", mix_state(request)
    )


def _gate_stat_rows(user, membership):
    """Assemble the member's own gate questions with anonymous guess tallies.

    Returns ``[{question, yes, total}]`` for the "8 of 12 think you work in
    Finance" stat — aggregate only, with neither the member's correct answer
    nor any responder identity exposed to the template.
    """
    from crush_lu.services.crush_connect import gate_answer_stats

    if membership is None:
        return []
    stats = gate_answer_stats(user)
    rows = []
    for gq in membership.active_gate_questions:
        s = stats.get(gq.question_id, {})
        rows.append(
            {
                "question": gq.question,
                "yes": s.get("yes", 0),
                "total": s.get("total", 0),
            }
        )
    return rows


def connect_hub_state(request):
    """What the Connect home shows a member who may open it. Shared with the
    member app (``api_member_app_connect``)."""
    from crush_lu.services.connect_chat import user_has_non_closed_chat
    from crush_lu.services.crush_connect import (
        get_active_coach_pick,
        is_catalogue_eligible,
        is_premium_connect_eligible,
    )

    user = request.user
    profile = getattr(user, "crushprofile", None)
    membership = getattr(user, "crush_connect_membership", None)
    coach = getattr(user, "crushcoach", None)

    # Connect Week still requires onboarding like every Connect surface.
    cycle_access = bool(
        (user.is_staff or cycle_access_open(user))
        and membership is not None
        and membership.is_participating
    )
    # The week access blocker fully bypasses onboarding for staff, so keep an
    # explicit preview link for an unonboarded staff account.
    cycle_staff_preview = bool(user.is_staff and not cycle_access)
    coach_pick = (
        None
        if premium_hidden(request)
        else get_active_coach_pick(user, include_accepted=True)
    )

    # Event Lobby hub card (spec §2 Navigation): shown only while the member
    # is an eligible participant of a currently-live event lobby. People I've
    # Met is a permanent hub section (§7.8).
    from crush_lu.services.event_lobby import (
        get_active_live_lobby,
        get_people_ive_met,
        lobby_feature_enabled,
    )

    event_lobby_enabled = lobby_feature_enabled()
    people_ive_met_count = len(get_people_ive_met(user)) if event_lobby_enabled else 0

    # The call card and the "a coach may text you" note never show together:
    # once a coach holds a live check and the call is open, the card says it.
    real_person_call = _real_person_call_card(user)

    from crush_lu.views_crush_id import connect_unlock_card

    readiness = _connect_readiness(user)
    # The full checklist is guidance, not a second entitlement system (see
    # ``_connect_readiness``'s docstring) — most of its steps are informational
    # and don't block Connect Week itself. The photo is the one step that
    # actually is enforced as a hard gate elsewhere (``connect_week_home``,
    # ``crush_connect_coach_pick``, the onboarding gate all bounce on it), so
    # it's the only step worth swapping "Open Today" for an explained state
    # over — otherwise this would flag members who are already using Connect
    # Week fine (UX Wave 3, 6-01).
    # Staff bypass the photo gate everywhere it's actually enforced (see the
    # comment above), so never flag it here either — otherwise a staff
    # preview account without a photo loses the working "Open Today" action
    # to a false "Add a photo" requirement.
    blocking_step = (
        next(
            (
                step
                for step in readiness["steps"]
                if step["key"] == "photo" and not step["complete"]
            ),
            None,
        )
        if not user.is_staff
        else None
    )

    return {
        "membership": membership,
        "is_visible": is_catalogue_eligible(user),
        "cycle_access": cycle_access,
        "cycle_staff_preview": cycle_staff_preview,
        "is_coach": bool(coach and coach.is_active),
        "coach_pick": coach_pick,
        "active_lobby": get_active_live_lobby(user) if event_lobby_enabled else None,
        "event_lobby_enabled": event_lobby_enabled,
        "people_ive_met_count": people_ive_met_count,
        "has_premium": premium_active_here(request, profile),
        # Naming the coach is most of the point: it is the thing being sold, and
        # the hub never told the member who theirs is. Only link the name when
        # Coach's Pick will actually admit them — otherwise it redirects
        # straight back here, a dead loop (UX Wave 3 review).
        "premium_coach": _active_assigned_coach(profile),
        "premium_coach_pick_ready": is_premium_connect_eligible(user),
        "coach_whatsapp": (
            None if premium_hidden(request) else premium_coach_whatsapp(user)
        ),
        "connect_readiness": readiness,
        "connect_unlock": connect_unlock_card(user, profile),
        "blocking_step": blocking_step,
        "has_non_closed_chat": user_has_non_closed_chat(user),
        "real_person_call": real_person_call,
        "real_person_check_note": (
            None if real_person_call else _real_person_check_note(user, profile)
        ),
    }


@crush_login_required
def crush_connect_hub(request):
    """Crush Connect home — the member's hub that aggregates every Connect
    surface (Connect Week, catalogue, Coach's Pick, and profile) with quick
    links and status badges, and explains preparation before opt-in.
    The dedicated nav menu and the mobile bottom-nav 'Connect' tab point here.
    """
    blocker = _hub_access_blocker(request.user)
    if blocker is not None:
        return blocker
    return render(
        request, "crush_lu/crush_connect/hub.html", connect_hub_state(request)
    )


def _pause_blocker(user):
    """Where a member who has nothing to pause goes instead, or None."""
    membership = getattr(user, "crush_connect_membership", None)
    if membership is None or membership.onboarded_at is None:
        return redirect("crush_lu:crush_connect_hub")
    if membership.excluded_by_coach:
        return redirect("crush_lu:crush_connect_teaser")
    return None


def pause_connect(membership):
    membership.pause()
    return _("Crush Connect is paused. Your profile is hidden from new connections.")


def reactivate_connect(membership):
    membership.reactivate()
    return _("Crush Connect is active again.")


@crush_login_required
def crush_connect_pause(request):
    """Confirm and apply a reversible, member-controlled Connect pause.

    A pause removes the member from new discovery and request flows but keeps
    their main Crush.lu account, Connect onboarding data, and existing temporary
    chats. Staff moderation remains the separate ``excluded_by_coach`` state.
    """
    blocker = _pause_blocker(request.user)
    if blocker is not None:
        return blocker
    membership = request.user.crush_connect_membership

    if request.method == "POST":
        messages.success(request, pause_connect(membership))
        return redirect("crush_lu:crush_connect_hub")

    if membership.is_paused:
        return redirect("crush_lu:crush_connect_hub")

    from crush_lu.services.connect_chat import user_has_non_closed_chat

    return render(
        request,
        "crush_lu/crush_connect/pause_confirm.html",
        {"has_non_closed_chat": user_has_non_closed_chat(request.user)},
    )


@crush_login_required
@require_POST
def crush_connect_reactivate(request):
    """Resume a voluntarily paused Connect membership without re-onboarding."""
    blocker = _pause_blocker(request.user)
    if blocker is not None:
        return blocker
    messages.success(request, reactivate_connect(request.user.crush_connect_membership))
    return redirect("crush_lu:crush_connect_hub")


@crush_login_required
def crush_connect_home(request):
    """Backward-compatible redirect from the retired ``/today/`` route."""
    return redirect("crush_lu:crush_connect_hub")


@crush_login_required
def crush_connect_legacy_spark_redirect(request, **_kwargs):
    """Keep retired Connect Spark notification and email links non-breaking."""
    return redirect("crush_lu:crush_connect_hub")


def _coach_pick_blocker(request):
    """Where a member who cannot see a Coach's Pick goes instead, or None."""
    if premium_hidden(request):
        return redirect("crush_lu:crush_connect_hub")
    blocker = _hub_access_blocker(request.user)
    if blocker is not None:
        return blocker
    if not _user_has_connect_premium(request.user):
        return redirect("crush_lu:crush_connect_catalogue_status")

    from crush_lu.services.crush_connect import is_premium_connect_eligible

    if not is_premium_connect_eligible(request.user):
        profile = getattr(request.user, "crushprofile", None)
        if profile is not None and not profile.photo_1:
            messages.warning(
                request,
                _(
                    "Your profile photo is missing. It blocks access to your daily "
                    "Connect suggestions; add it now in Photos."
                ),
            )
            query = urlencode(
                {
                    "section": "photos",
                    "next": reverse("crush_lu:crush_connect_coach_pick"),
                }
            )
            return redirect(f"{reverse('crush_lu:edit_profile')}?{query}")
        return redirect("crush_lu:crush_connect_hub")
    return None


@crush_login_required
def crush_connect_coach_pick(request):
    """Show the active human-curated Premium pick, if one is available."""
    from crush_lu.services.crush_connect import get_active_coach_pick

    blocker = _coach_pick_blocker(request)
    if blocker is not None:
        return blocker
    return render(
        request,
        "crush_lu/crush_connect/coach_pick.html",
        {
            "coach_pick": get_active_coach_pick(request.user, include_accepted=True),
            "coach_whatsapp": premium_coach_whatsapp(request.user),
        },
    )


# ---------------------------------------------------------------------------
# Coach Picks (M7) — coach curation interface + member response
# ---------------------------------------------------------------------------


@coach_required
def coach_connect_members(request):
    """The coach's Crush Connect curation hub: their assigned Premium
    members with Connect status and current pick, ready to curate."""
    from crush_lu.models import ConnectCoachPick

    coach = request.coach
    members = (
        # Active premium members only — coach assignment alone (backfill,
        # attendance auto-assign) doesn't put a member in the curation hub.
        User.objects.filter(
            entitled_q("premium_memberships__"),
            crushprofile__assigned_coach=coach,
        )
        .select_related("crushprofile", "crush_connect_membership")
        .order_by("first_name", "pk")
        .distinct()
    )
    # Iterate oldest-first so the NEWEST row wins the per-member map —
    # default model ordering is newest-first, which would let an older
    # accepted pick mask a fresher proposal.
    picks = {
        p.member_id: p
        for p in ConnectCoachPick.objects.filter(
            coach=coach, status__in=["proposed", "accepted"]
        )
        .select_related("candidate")
        .order_by("created_at")
    }
    from crush_lu.services.crush_connect import get_active_coach_pick

    rows = []
    for m in members:
        membership = getattr(m, "crush_connect_membership", None)
        pick = picks.get(m.pk)
        if pick is not None and pick.status == "proposed":
            # A proposed pick whose candidate left the pool is hidden from
            # the member — show the coach "no open pick" so they re-pick
            # instead of waiting forever on an answer that can't come.
            pick = get_active_coach_pick(m)
        rows.append(
            {
                "member": m,
                "onboarded": bool(membership and membership.is_onboarded),
                "pick": pick,
            }
        )
    return TemplateResponse(
        request,
        "crush_lu/crush_connect/coach_members.html",
        {"rows": rows},
    )


@coach_required
def coach_connect_member(request, user_id: int):
    """Browse one member's eligible pool (full profiles) and propose a pick."""
    from crush_lu.models import ConnectCoachPick
    from crush_lu.services.crush_connect import (
        get_eligible_pool,
        propose_coach_pick,
    )

    coach = request.coach
    member = get_object_or_404(
        User.objects.select_related(
            "crushprofile", "crush_connect_membership"
        ).distinct(),
        entitled_q("premium_memberships__"),
        pk=user_id,
        crushprofile__assigned_coach=coach,
    )

    if request.method == "POST":
        candidate = get_object_or_404(User, pk=request.POST.get("candidate_id"))
        note = (request.POST.get("note") or "").strip()[:300]
        try:
            propose_coach_pick(coach, member, candidate, note=note)
        except ValueError as exc:
            reasons = {
                "already_picked": _("You already proposed this candidate to them."),
                "candidate_not_eligible": _(
                    "This candidate isn't in their eligible pool."
                ),
                "member_not_ready": _("This member isn't Connect-onboarded yet."),
            }
            messages.error(
                request, reasons.get(str(exc), _("This pick isn't possible right now."))
            )
        else:
            messages.success(
                request,
                _("Pick proposed — %(name)s will see it on their next visit.")
                % {"name": member.first_name or member.username},
            )
        return redirect("crush_lu:coach_connect_member", user_id=member.pk)

    pool = list(
        get_eligible_pool(member).select_related(
            "crushprofile", "crush_connect_membership"
        )
        # Event Identity chips render per candidate card — prefetch the taxonomy
        # M2M to keep the pool render N+1-free (spec §7). Each card's photo
        # also looks up its coach-set focus (photo_framing).
        .prefetch_related(
            "crushprofile__interests_new", "crushprofile__photo_framings"
        )[:60]
    )
    already_picked_ids = set(
        ConnectCoachPick.objects.filter(member=member).values_list(
            "candidate_id", flat=True
        )
    )
    picks = list(
        ConnectCoachPick.objects.filter(member=member)
        .select_related("candidate")
        .order_by("-created_at")[:10]
    )
    return TemplateResponse(
        request,
        "crush_lu/crush_connect/coach_member_detail.html",
        {
            "member": member,
            "pool": pool,
            "already_picked_ids": already_picked_ids,
            "picks": picks,
        },
    )


def answer_coach_pick(pick, accept):
    """Store the member's answer. Returns the message level and what to say."""
    from crush_lu.services.crush_connect import respond_to_coach_pick

    pick = respond_to_coach_pick(pick, accept=accept)
    if accept and pick.status != "accepted":
        # Stale pick (eligibility lost / coach reassigned) — the accept was
        # a no-op, so don't promise a date that isn't being arranged.
        return messages.INFO, _(
            "This pick is no longer available — your coach will propose someone new."
        )
    if accept:
        return messages.SUCCESS, _(
            "Wonderful — your Crush Coach will contact them and arrange your date."
        )
    return messages.INFO, _("No problem — your coach will pick someone else for you.")


@crush_login_required
def crush_connect_pick_respond(request, pick_id: int):
    """Member accepts/declines their coach's pick (POST only)."""
    from crush_lu.models import ConnectCoachPick

    if request.method != "POST" or premium_hidden(request):
        return redirect("crush_lu:crush_connect_coach_pick")

    pick = get_object_or_404(
        ConnectCoachPick.objects.select_related("coach__user", "member"),
        pk=pick_id,
        member=request.user,
    )
    level, text = answer_coach_pick(pick, request.POST.get("action") == "accept")
    messages.add_message(request, level, text)
    return redirect("crush_lu:crush_connect_coach_pick")


# ─── Experience explainers ──────────────────────────────────────────────────
# Member-facing landing pages, one per Crush Connect experience. Educational,
# so they are deliberately softer-gated than the live surfaces: any logged-in
# member may read them (no onboarding required) once the flag is on.
# Canonical taxonomy and copy rules: ai-memory-hub/specs/2026-08-24-crush-connect-repo-product-doc.md.

CONNECT_EXPERIENCES = {
    "coach-pick": {
        "name": _("Your Coach's Pick"),
        "tagline": _("One match a week, picked by a human."),
    },
    "read-the-photo": {
        "name": _("Read the Photo"),
        "tagline": _("No bios. Three questions. One photo."),
    },
    "in-the-mix": {
        "name": _("In the Mix"),
        "tagline": _("Verified, discoverable, free — forever."),
    },
}


def experience_state(request, slug):
    """What an explainer page shows; None when it is not open to the member."""
    if slug not in CONNECT_EXPERIENCES:
        raise Http404
    # Your Coach's Pick is a Premium feature, so the iOS app doesn't have it.
    experiences = {
        s: exp
        for s, exp in CONNECT_EXPERIENCES.items()
        if s != "coach-pick" or not premium_hidden(request)
    }
    if slug not in experiences or not (
        request.user.is_staff or candidate_access_open()
    ):
        return None

    membership = getattr(request.user, "crush_connect_membership", None)
    return {
        "experience": CONNECT_EXPERIENCES[slug],
        "has_premium": not premium_hidden(request)
        and _user_has_connect_premium(request.user),
        "is_onboarded": membership is not None and membership.onboarded_at is not None,
        "other_experiences": [
            {"slug": s, **exp} for s, exp in experiences.items() if s != slug
        ],
    }


@crush_login_required
def crush_connect_experience(request, slug):
    """One experience explainer page (name, description, how it works, CTA)."""
    context = experience_state(request, slug)
    if context is None:
        return redirect("crush_lu:crush_connect_teaser")
    return render(request, f"crush_lu/crush_connect/experiences/{slug}.html", context)
