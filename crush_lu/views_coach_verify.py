"""Unified Coach Verification Workspace (Option A).

Spec: ai-memory-hub/specs/2026-12-15-unified-coach-verification-workspace.md

Replaces the split between legacy ``ProfileSubmission`` review
(``/coach/review/<id>/``), the verification call page
(``/coach/call/<profile_id>/``), and Member Overview's inline verify form with
one workspace at ``/coach/verify/<profile_id>/`` that works for ANY unverified
``CrushProfile`` (whether or not a ``ProfileSubmission`` exists).
"""

import logging
from dataclasses import dataclass
from urllib.parse import urlencode

from django.conf import settings as django_settings
from django.contrib import messages
from django.db import transaction
from django.db.models import Q, prefetch_related_objects
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_POST

from .decorators import coach_required
from .models import (
    CallAttempt,
    CoachPresentation,
    CrushCoach,
    CrushProfile,
    EventRegistration,
    ProfileSubmission,
    UserDataConsent,
)
from .notification_service import notify_profile_rejected, notify_profile_revision
from .photo_review_reasons import PHOTO_REVISION_REASONS
from .services import coach_presentation as presentation_svc
from .services.call_invites import (
    HORIZON,
    current_invite,
    guided_invite_needs_review,
    suggested_call_times,
)
from .services.call_whatsapp import invite_options, welcome_receipt
from .services.profile_verification import (
    UNDERAGE_REFUSAL,
    claim_profile_verification,
    is_underage,
    lock_approved_main_photo,
    release_booked_screening_slots,
    transition_unverified_profile,
)
from .services.public_verification import verification_details
from .services.verification_channel import completed_call, verification_step
from .services.verification_claim import (
    ClaimError,
    claim_member,
    claim_state,
    grant_verifying_coach,
)
from .views_call_invites import workspace_invite_context
from .views_checkin import _run_post_verification_side_effects
from .views_coach import (
    REJECTION_LIFT_REFUSAL,
    _close_overtaken_review,
    _record_panel_verification,
    _screening_outreach_context,
)
from .views_coach_presentation import (
    GENDER_CHOICES,
    _filters,
    _open_presentation,
)

logger = logging.getLogger(__name__)


@dataclass
class WorkspaceClaimView:
    """Template-friendly wrapper around ``ClaimState``.

    Exposes ``mine``, ``taken``, ``premium_other``, ``unclaimed``, and
    ``claimable`` booleans alongside ``kind``, ``submission``, and ``coach``.
    """

    kind: str  # "mine" | "taken" | "premium_other" | "free"
    submission: object = None
    coach: object = None

    @property
    def mine(self):
        return self.kind == "mine"

    @property
    def taken(self):
        return self.kind == "taken"

    @property
    def premium_other(self):
        return self.kind == "premium_other"

    @property
    def unclaimed(self):
        return self.kind == "free"

    @property
    def claimable(self):
        return self.kind == "free"


def _workspace_claim(coach, profile):
    raw = claim_state(coach, profile)
    return WorkspaceClaimView(
        kind=raw.kind,
        submission=raw.submission,
        coach=raw.coach,
    )


def _revision_templates():
    """Quick-insert revision templates for the Request Changes outcome tab."""
    return [
        {
            "key": "photo",
            "label": _("Add a clear photo"),
            "body": _(
                "Please upload a clear, recent photo where your face is clearly "
                "visible so we can verify your profile."
            ),
        },
        {
            "key": "bio",
            "label": _("Complete bio"),
            "body": _(
                "Please add a short bio telling other members a bit about "
                "yourself and what you enjoy."
            ),
        },
        {
            "key": "phone",
            "label": _("Verify phone number"),
            "body": _(
                "Please verify your phone number in your profile settings so a "
                "coach can reach you for a quick welcome call."
            ),
        },
        {
            "key": "location",
            "label": _("Confirm location"),
            "body": _(
                "Please update your location in your profile so we know you "
                "are in Luxembourg or the Greater Region."
            ),
        },
    ]


def _reject_reasons():
    """Reason categories for the Reject outcome tab."""
    return [
        ("fake_or_spam", _("Fake or spam account")),
        ("underage", _("Underage (under 18)")),
        ("outside_region", _("Outside Luxembourg / Greater Region")),
        ("policy_breach", _("Community guidelines or policy breach")),
        ("other", _("Other")),
    ]


def _breadcrumb_target(request, profile):
    """Resolve consistent breadcrumb (back_label, back_url) from ?from=."""
    source = (request.GET.get("from") or "").strip().lower()
    if source == "channel":
        return _("Member requests"), reverse("crush_lu:coach_verification_channel")
    if source == "call":
        base = reverse("crush_lu:coach_unverified_profiles")
        return (
            _("Call queue"),
            f"{base}?{urlencode({'signal': 'not_called', 'sort': 'call'})}",
        )
    if source == "unverified":
        return _("Unverified members"), reverse("crush_lu:coach_unverified_profiles")
    if source == "member":
        return _("Member overview"), reverse(
            "crush_lu:coach_member_overview", kwargs={"user_id": profile.user_id}
        )
    return _("Verification"), reverse("crush_lu:coach_verify_hub")


def _verify_block_reason(coach, profile, member, claim):
    """Return a human-readable refusal string if Verify cannot proceed, else None."""
    if profile.verification_status == "verified":
        return _("This member is already verified.")
    if member.pk == coach.user_id:
        return _("You cannot verify your own profile.")
    if not member.is_active or not profile.is_active:
        return _("This member's account is not active.")
    consent = UserDataConsent.objects.filter(user=member).first()
    if consent is None or not consent.crushlu_consent_given:
        return _("This member has not consented to Crush.lu.")
    if consent.crushlu_banned:
        return _("This member is banned from Crush.lu.")
    if profile.premium_locked_to_other_coach(coach):
        return _("This premium member is verified by their own coach.")
    if claim.taken and not coach.user.is_superuser:
        return _("%(name)s is already on this member.") % {
            "name": claim.coach.user.first_name
        }
    if profile.verification_status == "rejected":
        return REJECTION_LIFT_REFUSAL
    if is_underage(profile):
        return UNDERAGE_REFUSAL
    photo_key = getattr(profile.photo_1, "name", "") or ""
    if not photo_key:
        return _("This member has no photo yet, so it cannot be checked here.")
    if not profile.is_photo_review_approved:
        return _("Approve the current main photo before verifying this member.")
    return None


@coach_required
@require_GET
def coach_verify_workspace(request, profile_id):
    """Unified Coach Verification Workspace for any unverified CrushProfile."""
    coach = request.coach
    profile = get_object_or_404(
        CrushProfile.objects.select_related("user", "assigned_coach__user"),
        pk=profile_id,
    )
    prefetch_related_objects(
        [profile],
        "qualities",
        "defects",
        "sought_qualities",
        "interests_new",
        "published_photos",
        "photo_framings",
        "photo_review_states",
    )
    from .views_coach_photos import build_member_photo_slots

    workspace_photos = build_member_photo_slots(profile)
    member = profile.user

    claim = _workspace_claim(coach, profile)
    submission = claim.submission
    if submission is None:
        submission = (
            ProfileSubmission.objects.filter(
                profile=profile, status__in=ProfileSubmission.ACTIVE_REVIEW_STATUSES
            )
            .select_related("coach__user", "call_invite__slot")
            .order_by("-submitted_at")
            .first()
        )
    latest_submission = ProfileSubmission.latest_for_profile(profile)

    verification_rows = verification_details(profile)

    last_calls = list(
        CallAttempt.objects.filter(
            Q(profile=profile) | Q(submission__profile=profile),
            real_person_check__isnull=True,
        )
        .select_related("coach__user")
        .order_by("-attempt_date", "-pk")[:5]
    )

    # Outreach & call-invite scheduling
    outreach = _screening_outreach_context(coach, profile) if claim.mine else {}
    can_invite = False
    invite = None
    if (
        claim.mine
        and claim.submission is not None
        and claim.submission.is_self_booking_open()
        and profile.verification_status != "rejected"
        and profile.phone_number
        and profile.phone_verified
    ):
        now = timezone.now()
        invite = current_invite(claim.submission)
        can_invite = True
        outreach.update(
            call_invite=invite,
            wa_invite=invite_options(coach, profile),
            welcome_receipt=welcome_receipt(invite),
            earliest=now,
            latest=now + HORIZON,
        )
        outreach.update(workspace_invite_context(request, profile.pk, invite))

    # Live presentation ("Who they could meet")
    filters = _filters(request, profile)
    presentation = _open_presentation(member)
    shortlist = []
    if presentation is None or "change" in request.GET:
        pool = presentation_svc.presentation_pool(member, request.user, **filters)
        shortlist = presentation_svc.rank_pool(member, pool)
    cards = presentation_svc.candidate_cards(presentation) if presentation else []

    # Pre-screening context (compatible with crush_lu/_pre_screening_display.html)
    pre_screening_enabled = bool(
        getattr(django_settings, "PRE_SCREENING_ENABLED", False)
    )
    can_send_prescreening_sms = bool(
        submission is not None and profile.phone_number and profile.phone_verified
    )
    pre_screening = {
        "enabled": pre_screening_enabled,
        "can_send_sms": can_send_prescreening_sms,
        "submitted_at": (
            submission.pre_screening_submitted_at if submission is not None else None
        ),
        "readiness_score": (
            submission.pre_screening_readiness_score if submission is not None else None
        ),
        "flags": (
            (submission.pre_screening_flags or []) if submission is not None else []
        ),
    }

    social_account = member.socialaccount_set.first()
    photo_key = getattr(profile.photo_1, "name", "") or ""
    has_photo = bool(photo_key)
    verify_block_reason = _verify_block_reason(coach, profile, member, claim)

    last_contact = last_calls[0] if last_calls else None
    reached = completed_call(last_contact, submission, invite)
    verify_via_call = request.GET.get("via") == "call" or reached
    step = verification_step(profile, invite, reached, last_contact=last_contact)
    if not claim.mine:
        step = "photos"
    pending_count = sum(slot["is_pending"] for slot in workspace_photos)
    needs_review = guided_invite_needs_review(profile, invite)
    if can_invite and not needs_review and (not invite or invite.state != "booked"):
        outreach["suggested_times"] = suggested_call_times(coach)

    event_registrations = (
        EventRegistration.objects.filter(user=member)
        .select_related("event")
        .order_by("-event__date_time")[:5]
    )
    all_coaches = CrushCoach.objects.filter(is_active=True).select_related("user")

    back_label, back_url = _breadcrumb_target(request, profile)

    context = {
        "coach": coach,
        "profile": profile,
        "member": member,
        "submission": submission,
        "latest_submission": latest_submission,
        "verification_rows": verification_rows,
        "verification_overview": verification_rows,
        "last_calls": last_calls,
        "guided_verification": True,
        "verification_step": step,
        "photo_reasons": PHOTO_REVISION_REASONS,
        "can_review_photos": claim.mine
        and profile.photo_review_status != "flagged_fake"
        and profile.verification_status in ("incomplete", "pending")
        and member.pk != coach.user_id,
        "needs_photo_review": needs_review,
        "can_invite": can_invite,
        "invite": invite,
        "call_invite": invite,
        "claim": claim,
        "presentation": presentation,
        "cards": cards,
        "shortlist": shortlist,
        "filters": filters,
        "gender_choices": GENDER_CHOICES,
        "max_candidates": CoachPresentation.MAX_CANDIDATES,
        "social_account": social_account,
        "pre_screening": pre_screening,
        "pre_screening_enabled": pre_screening_enabled,
        "can_send_prescreening_sms": can_send_prescreening_sms,
        "has_photo": has_photo,
        "photo_key": photo_key,
        "workspace_photos": workspace_photos,
        "main_slot": workspace_photos[0] if workspace_photos else None,
        "pending_photo_count": pending_count,
        "reviewed_photo_count": len(workspace_photos) - pending_count,
        "can_verify": verify_block_reason is None,
        "verify_block_reason": verify_block_reason,
        "verify_via_call": verify_via_call,
        "qualities": profile.qualities.all(),
        "defects": profile.defects.all(),
        "sought_qualities": profile.sought_qualities.all(),
        "event_registrations": event_registrations,
        "all_coaches": all_coaches,
        "revision_templates": _revision_templates(),
        "reject_reasons": _reject_reasons(),
        "booking_offer_enabled": bool(
            claim.mine
            and claim.submission is not None
            and getattr(django_settings, "HYBRID_COACH_SYSTEM_ENABLED", False)
        ),
        "back_label": back_label,
        "back_url": back_url,
        **outreach,
    }
    return render(request, "crush_lu/coach_verify_workspace.html", context)


@coach_required
@require_POST
def coach_verify_workspace_claim(request, profile_id):
    """Take any unverified member directly from the unified workspace."""
    profile = get_object_or_404(
        CrushProfile.objects.select_related("user"), pk=profile_id
    )
    try:
        claim_member(request.coach, profile)
    except ClaimError as exc:
        messages.error(request, exc.message)
    else:
        messages.success(
            request,
            _("%(name)s is now in your hands.") % {"name": profile.display_name},
        )
    return redirect("crush_lu:coach_verify_workspace", profile_id=profile.pk)


def _handle_verify_action(request, coach, profile, member, claim, now):
    """Execute the Verify outcome preserving every invariant of coach_verify_member."""
    workspace_redirect = redirect(
        "crush_lu:coach_verify_workspace", profile_id=profile.pk
    )

    if request.POST.get("confirm") != "yes":
        messages.error(
            request,
            _("Confirm you have checked this member's identity before verifying."),
        )
        return workspace_redirect

    if member.pk == coach.user_id:
        logger.warning(
            "[WORKSPACE-VERIFY] Refused self-verification: coach %s targeted their own profile",
            coach.pk,
        )
        messages.error(request, _("You cannot verify your own profile."))
        return workspace_redirect

    if not member.is_active or not profile.is_active:
        messages.error(request, _("This member's account is not active."))
        return workspace_redirect

    consent = UserDataConsent.objects.filter(user=member).first()
    if consent is None or not consent.crushlu_consent_given:
        messages.error(request, _("This member has not consented to Crush.lu."))
        return workspace_redirect
    if consent.crushlu_banned:
        messages.error(request, _("This member is banned from Crush.lu."))
        return workspace_redirect

    current_photo_key = getattr(profile.photo_1, "name", "") or ""
    if not current_photo_key:
        messages.error(
            request,
            _("This member has no photo yet, so it cannot be checked here."),
        )
        return workspace_redirect

    if (request.POST.get("photo_key") or "") != current_photo_key:
        messages.error(
            request,
            _("This member's photo changed. Reload and check the new one."),
        )
        return workspace_redirect

    if profile.premium_locked_to_other_coach(coach):
        messages.error(
            request, _("This premium member is verified by their own coach.")
        )
        return workspace_redirect

    if claim.taken and not request.user.is_superuser:
        messages.error(
            request,
            _("%(name)s is already on this member.")
            % {"name": claim.coach.user.first_name},
        )
        return workspace_redirect

    if profile.verification_status == "rejected":
        messages.error(request, REJECTION_LIFT_REFUSAL)
        return workspace_redirect

    if is_underage(profile):
        messages.error(request, UNDERAGE_REFUSAL)
        return workspace_redirect

    reason = (
        request.POST.get("reason") or request.POST.get("coach_notes") or ""
    ).strip()[:500]
    how = request.POST.get("how")
    if how not in ("call", "other"):
        messages.error(request, _("How did you verify them?"))
        return redirect(
            reverse(
                "crush_lu:coach_verify_workspace",
                args=[profile.pk],
                fragment="outcome-box",
            )
        )
    method = "coach_call" if how == "call" else "admin"

    # LOCK ORDER: CrushProfile -> ProfileSubmission -> ScreeningSlot
    with transaction.atomic():
        # A concurrent upload or moderation decision can invalidate the file
        # after the form was opened. Pin the check to the row we will verify.
        if not lock_approved_main_photo(profile, current_photo_key):
            messages.error(
                request,
                _("Approve the current main photo before verifying this member."),
            )
            return workspace_redirect
        claimed = claim_profile_verification(
            profile,
            method=method,
            approved_at=now,
            claim_from=("incomplete", "pending"),
        )
        if not claimed:
            profile.refresh_from_db()
            if profile.verification_status == "verified":
                messages.info(request, _("This member is already verified."))
            else:
                messages.error(
                    request, _("Could not verify this profile. Please try again.")
                )
            return workspace_redirect

        _record_panel_verification(profile, coach, now, reason)
        grant_verifying_coach(profile, coach, now)

    logger.info(
        "Coach %s verified user %s from the unified verification workspace (method=%s)",
        coach.pk,
        member.pk,
        method,
    )

    # Identity verification must never publish an upload, even for an old
    # form posting approve_photos. Only exact-file review decisions can do so.
    try:
        from .signals import sync_profile_to_outlook

        sync_profile_to_outlook(
            sender=CrushProfile,
            instance=profile,
            created=False,
            update_fields=None,
        )
    except Exception:
        logger.exception(
            "Failed to sync workspace-verified profile %s to Outlook", profile.pk
        )

    _run_post_verification_side_effects(member, profile, request, f"panel:{member.pk}")

    messages.success(
        request,
        _("%(name)s is now verified.") % {"name": profile.display_name or member.email},
    )
    return redirect("crush_lu:coach_verify_hub")


def _handle_log_call_action(request, coach, profile, claim):
    """Log a call attempt (reached / no_answer) from the workspace."""
    workspace_redirect = redirect(
        "crush_lu:coach_verify_workspace", profile_id=profile.pk
    )

    if claim.taken or claim.premium_other:
        messages.error(
            request,
            _("%(name)s is on this member.") % {"name": claim.coach.user.first_name},
        )
        return workspace_redirect

    outcome = (
        request.POST.get("call_outcome") or request.POST.get("outcome") or ""
    ).strip()
    notes = (request.POST.get("call_notes") or request.POST.get("notes") or "").strip()[
        :500
    ]
    target = (
        {"submission": claim.submission}
        if claim.mine and claim.submission is not None
        else {"profile": profile}
    )

    if outcome == "reached":
        CallAttempt.objects.create(
            result="success",
            coach=coach,
            logged_by=request.user,
            notes=notes,
            **target,
        )
        messages.success(
            request,
            _("Call with %(name)s logged.") % {"name": profile.display_name},
        )
    elif outcome == "no_answer":
        CallAttempt.objects.create(
            result="failed",
            failure_reason="no_answer",
            coach=coach,
            logged_by=request.user,
            notes=notes,
            **target,
        )
        messages.info(
            request,
            _("No answer from %(name)s logged.") % {"name": profile.display_name},
        )
    elif outcome in ("sms_sent", "whatsapp_sent"):
        CallAttempt.objects.create(
            result=outcome,
            coach=coach,
            logged_by=request.user,
            notes=notes,
            **target,
        )
        messages.success(
            request,
            _("SMS logged.") if outcome == "sms_sent" else _("WhatsApp logged."),
        )
    else:
        return HttpResponse(status=400)

    return workspace_redirect


def _handle_revision_action(request, coach, profile, member, claim, now):
    """Request changes from the member and send the revision notification."""
    workspace_redirect = redirect(
        "crush_lu:coach_verify_workspace", profile_id=profile.pk
    )

    if member.pk == coach.user_id:
        messages.error(request, _("You cannot review your own profile."))
        return workspace_redirect

    if (claim.taken or claim.premium_other) and not request.user.is_superuser:
        messages.error(
            request,
            _("%(name)s is already on this member.")
            % {"name": claim.coach.user.first_name},
        )
        return workspace_redirect

    feedback_to_user = (request.POST.get("feedback_to_user") or "").strip()[:2000]
    if not feedback_to_user:
        messages.error(
            request,
            _("Please provide feedback explaining what the member needs to update."),
        )
        return workspace_redirect

    coach_notes = (request.POST.get("coach_notes") or "").strip()[:2000]

    # LOCK ORDER: CrushProfile -> ProfileSubmission
    with transaction.atomic():
        transitioned = transition_unverified_profile(
            profile, target_status="incomplete"
        )
        submission = ProfileSubmission.latest_for_profile(profile, for_update=True)
        if transitioned:
            if (
                submission is not None
                and submission.status in ProfileSubmission.ACTIVE_REVIEW_STATUSES
            ):
                submission.status = "revision"
                submission.coach = coach
                submission.reviewed_at = now
                submission.feedback_to_user = feedback_to_user
                submission.revision_round = (submission.revision_round or 0) + 1
                if coach_notes:
                    submission.coach_notes = (
                        (
                            submission.coach_notes + "\n"
                            if submission.coach_notes
                            else ""
                        )
                        + coach_notes
                    ).strip()
                submission.save(
                    update_fields=[
                        "status",
                        "coach",
                        "reviewed_at",
                        "feedback_to_user",
                        "revision_round",
                        "coach_notes",
                    ]
                )
            else:
                ProfileSubmission.objects.create(
                    profile=profile,
                    coach=coach,
                    status="revision",
                    reviewed_at=now,
                    feedback_to_user=feedback_to_user,
                    coach_notes=coach_notes,
                    revision_round=1,
                )
        else:
            if (
                submission is not None
                and submission.status in ProfileSubmission.ACTIVE_REVIEW_STATUSES
            ):
                _close_overtaken_review(submission, "revision", now)
                submission.save(update_fields=["status", "coach_notes"])
            messages.info(
                request,
                _(
                    "This member was already verified by another path. "
                    "No changes were made."
                ),
            )
            return workspace_redirect

    try:
        notify_profile_revision(
            user=member,
            profile=profile,
            feedback=feedback_to_user,
            request=request,
        )
    except Exception:
        logger.exception(
            "Failed to send workspace revision notification for profile %s", profile.pk
        )

    messages.success(request, _("Revision requested and member notified."))
    return workspace_redirect


def _handle_reject_action(request, coach, profile, member, claim, now):
    """Reject a profile, release booked screening slots, and notify the member."""
    workspace_redirect = redirect(
        "crush_lu:coach_verify_workspace", profile_id=profile.pk
    )

    if member.pk == coach.user_id:
        messages.error(request, _("You cannot reject your own profile."))
        return workspace_redirect

    if (claim.taken or claim.premium_other) and not request.user.is_superuser:
        messages.error(
            request,
            _("%(name)s is already on this member.")
            % {"name": claim.coach.user.first_name},
        )
        return workspace_redirect

    reject_reason = (request.POST.get("reject_reason") or "").strip()[:100]
    feedback_to_user = (request.POST.get("feedback_to_user") or "").strip()[:2000]
    coach_notes = (request.POST.get("coach_notes") or "").strip()[:2000]

    if not reject_reason and not feedback_to_user:
        messages.error(
            request,
            _("Please provide a rejection reason or feedback before rejecting."),
        )
        return workspace_redirect

    note_parts = []
    if reject_reason:
        note_parts.append(f"[Reason: {reject_reason}]")
    if coach_notes:
        note_parts.append(coach_notes)
    combined_notes = " ".join(note_parts).strip()

    # LOCK ORDER: CrushProfile -> ProfileSubmission -> ScreeningSlot
    with transaction.atomic():
        transitioned = transition_unverified_profile(profile, target_status="rejected")
        submission = ProfileSubmission.latest_for_profile(profile, for_update=True)
        if transitioned:
            if (
                submission is not None
                and submission.status in ProfileSubmission.ACTIVE_REVIEW_STATUSES
            ):
                submission.status = "rejected"
                submission.coach = coach
                submission.reviewed_at = now
                submission.feedback_to_user = feedback_to_user
                if combined_notes:
                    submission.coach_notes = (
                        (
                            submission.coach_notes + "\n"
                            if submission.coach_notes
                            else ""
                        )
                        + combined_notes
                    ).strip()
                release_booked_screening_slots(
                    submission,
                    now=now,
                    actor=f"coach:{coach.pk}",
                    reason="rejected_from_coach_panel",
                    cancelled_reason="rejected_by_coach",
                )
                submission.save(
                    update_fields=[
                        "status",
                        "coach",
                        "reviewed_at",
                        "feedback_to_user",
                        "coach_notes",
                        "system_actions",
                    ]
                )
            else:
                ProfileSubmission.objects.create(
                    profile=profile,
                    coach=coach,
                    status="rejected",
                    reviewed_at=now,
                    feedback_to_user=feedback_to_user,
                    coach_notes=combined_notes,
                )
        else:
            if (
                submission is not None
                and submission.status in ProfileSubmission.ACTIVE_REVIEW_STATUSES
            ):
                _close_overtaken_review(submission, "rejected", now)
                submission.save(update_fields=["status", "coach_notes"])
            messages.info(
                request,
                _(
                    "This member was already verified by another path. "
                    "The rejection was not applied."
                ),
            )
            return workspace_redirect

    try:
        notify_profile_rejected(
            user=member,
            profile=profile,
            feedback=feedback_to_user,
            request=request,
        )
    except Exception:
        logger.exception(
            "Failed to send workspace rejection notification for profile %s", profile.pk
        )

    messages.info(request, _("Profile rejected."))
    return redirect("crush_lu:coach_verify_hub")


@coach_required
@require_POST
def coach_verify_workspace_outcome(request, profile_id):
    """Unified Outcome POST endpoint: verify, log_call, revision, reject (or claim)."""
    coach = request.coach
    now = timezone.now()
    profile = get_object_or_404(
        CrushProfile.objects.select_related("user", "assigned_coach__user"),
        pk=profile_id,
    )
    member = profile.user
    action = (request.POST.get("action") or "").strip().lower()

    if action == "claim":
        return coach_verify_workspace_claim(request, profile_id)

    claim = _workspace_claim(coach, profile)

    if action == "verify":
        return _handle_verify_action(request, coach, profile, member, claim, now)
    if action == "log_call":
        return _handle_log_call_action(request, coach, profile, claim)
    if action == "revision":
        return _handle_revision_action(request, coach, profile, member, claim, now)
    if action == "reject":
        return _handle_reject_action(request, coach, profile, member, claim, now)

    return HttpResponse(status=400)
