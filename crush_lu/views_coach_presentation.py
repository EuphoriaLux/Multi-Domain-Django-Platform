"""Verification call page and the live coach presentation (Tom, 2026-11-30).

The coach opens a member from the call queue, follows the conversation
guide, prepares up to three of the ten best Connect fits and presents them
live in the member's app. Who may appear lives in
``services.coach_presentation``.
"""

import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_POST

from crush_lu.decorators import coach_required
from crush_lu.models import CallAttempt, CoachPresentation, CrushProfile
from crush_lu.services import coach_presentation as svc
from crush_lu.services.call_invites import callable_profiles

logger = logging.getLogger(__name__)

GENDER_CHOICES = [c for c in CrushProfile.GENDER_CHOICES if c[0] != "P"]


def _call_profile(profile_id):
    """Members the team may call: waiting for the call or stuck in the
    profile steps, with a verified phone.

    The same definition as the call queue and the call invitations. This
    page used to open for rejected members too, whom a call cannot verify
    (only the door or an administrator lifts a rejection).
    """
    return get_object_or_404(callable_profiles().select_related("user"), pk=profile_id)


def _int(value, default, low=18, high=99):
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return default


def _filters(request, profile):
    """What the member is looking for: asked on the call, pre-filled from the
    profile. GET for the shortlist, POST when preparing."""
    data = request.POST if request.method == "POST" else request.GET
    if "age_min" in data:
        genders = [g for g in data.getlist("genders") if g in dict(GENDER_CHOICES)]
    else:
        genders = [g for g in (profile.preferred_genders or []) if g != "P"]
    age_min = _int(data.get("age_min"), profile.preferred_age_min or 18)
    age_max = _int(data.get("age_max"), profile.preferred_age_max or 99)
    if age_min > age_max:
        age_min, age_max = age_max, age_min
    return {"genders": genders, "age_min": age_min, "age_max": age_max}


def _open_presentation(member):
    presentation = (
        CoachPresentation.objects.filter(member=member, status__in=["prepared", "live"])
        .select_related("coach__user")
        .first()
    )
    if presentation and presentation.status == "live" and not presentation.is_live:
        presentation.status = "ended"
        presentation.ended_at = timezone.now()
        presentation.save(update_fields=["status", "ended_at"])
        return None
    return presentation


@coach_required
@require_GET
def coach_call(request, profile_id):
    profile = _call_profile(profile_id)
    member = profile.user
    filters = _filters(request, profile)
    presentation = _open_presentation(member)

    shortlist = []
    if presentation is None or "change" in request.GET:
        pool = svc.presentation_pool(member, request.user, **filters)
        shortlist = svc.rank_pool(member, pool)

    from django.conf import settings as _settings
    from django.db.models import Q

    from crush_lu.services.verification_claim import claim_state

    claim = claim_state(request.coach, profile)
    last_calls = (
        CallAttempt.objects.filter(
            Q(profile=profile) | Q(submission__profile=profile),
            real_person_check__isnull=True,
        )
        .select_related("coach__user")
        .order_by("-attempt_date")[:5]
    )
    outreach = {}
    if claim.mine:
        from crush_lu.services.call_invites import (
            HORIZON,
            current_invite,
            guided_invite_needs_review,
        )
        from crush_lu.services.call_whatsapp import invite_options, welcome_receipt
        from crush_lu.views_coach import _screening_outreach_context

        outreach = _screening_outreach_context(request.coach, profile)
        if (
            claim.submission.is_self_booking_open()
            and profile.verification_status != "rejected"
        ):
            now = timezone.now()
            invite = current_invite(claim.submission)
            needs_review = guided_invite_needs_review(profile, invite)
            outreach.update(
                needs_photo_review=needs_review,
                can_invite=not needs_review,
                call_invite=invite,
                wa_invite=invite_options(request.coach, profile),
                welcome_receipt=welcome_receipt(invite),
                earliest=now,
                latest=now + HORIZON,
            )
    return TemplateResponse(
        request,
        "crush_lu/coach_call.html",
        {
            "profile": profile,
            "member": member,
            "filters": filters,
            "gender_choices": GENDER_CHOICES,
            "shortlist": shortlist,
            "presentation": presentation,
            "cards": svc.candidate_cards(presentation) if presentation else [],
            "max_candidates": CoachPresentation.MAX_CANDIDATES,
            "last_calls": last_calls,
            "claim": claim,
            "submission": claim.submission if claim.mine else None,
            "booking_offer_enabled": claim.mine
            and not outreach.get("needs_photo_review")
            and getattr(_settings, "HYBRID_COACH_SYSTEM_ENABLED", False),
            **outreach,
        },
    )


@coach_required
@require_POST
def coach_call_claim(request, profile_id):
    """Take a member from the call queue before arranging the call."""
    from crush_lu.services.verification_claim import ClaimError, claim_member

    profile = _call_profile(profile_id)
    try:
        claim_member(request.coach, profile)
    except ClaimError as exc:
        messages.error(request, exc.message)
    else:
        messages.success(
            request,
            _("%(name)s is yours. Reach out and arrange the call.")
            % {"name": profile.display_name},
        )
    return redirect("crush_lu:coach_call", profile_id=profile.pk)


def _return_to_call(request, profile_id, fragment):
    """Keep shared actions on the coach screen that submitted them."""
    if request.POST.get("guided_verification") == "1":
        return redirect(
            reverse(
                "crush_lu:coach_verify_workspace", args=[profile_id], fragment=fragment
            )
        )
    return redirect("crush_lu:coach_call", profile_id=profile_id)


@coach_required
@require_POST
def coach_call_whatsapp(request, profile_id):
    """Send the follow-up template from the coach's Crush WhatsApp number."""
    from hub.models import WhatsAppMessage
    from crush_lu.services import coach_whatsapp
    from crush_lu.services.verification_claim import claim_state

    profile = _call_profile(profile_id)
    claim = claim_state(request.coach, profile)
    if not claim.mine:
        messages.error(request, _("Take this member first."))
        return _return_to_call(request, profile.pk, "schedule")
    try:
        message = coach_whatsapp.send_followup(request.coach, profile, request.user)
    except coach_whatsapp.CoachWhatsAppError as exc:
        messages.error(request, str(exc))
    else:
        if message.status == WhatsAppMessage.Status.FAILED:
            messages.error(request, _("WhatsApp could not deliver the message."))
        else:
            CallAttempt.objects.create(
                submission=claim.submission,
                result="whatsapp_sent",
                coach=request.coach,
                logged_by=request.user,
                notes=_("WhatsApp template sent from the coach's Crush number"),
            )
            messages.success(
                request,
                _(
                    "Sent from your Crush number. Their reply will show in your "
                    "WhatsApp inbox."
                ),
            )
    return _return_to_call(request, profile.pk, "schedule")


@coach_required
@require_POST
def coach_call_prepare(request, profile_id):
    from crush_lu.services.verification_claim import claim_state

    profile = _call_profile(profile_id)
    member = profile.user
    # Preparing replaces whatever is open for this member, so it is refused
    # while the member is another coach's: taken from the call queue, chosen
    # as a Premium coach, or in the middle of a live presentation. Any coach
    # could end a colleague's presentation before.
    claim = claim_state(request.coach, profile)
    refusal = None
    if claim.kind == "taken":
        refusal = _("%(name)s is already on this member.")
    elif claim.kind == "premium_other":
        refusal = _("This Premium member chose %(name)s as their coach.")
    if refusal:
        messages.error(request, refusal % {"name": claim.coach.user.first_name})
        return _return_to_call(request, profile.pk, "presentation")
    other_live = _open_presentation(member)
    if (
        other_live is not None
        and other_live.is_live
        and other_live.coach_id != request.coach.pk
    ):
        messages.error(
            request,
            _("%(name)s is presenting to this member right now.")
            % {"name": other_live.coach.user.first_name},
        )
        return _return_to_call(request, profile.pk, "presentation")
    filters = _filters(request, profile)
    allowed = {u.pk for u in svc.presentation_pool(member, request.user, **filters)}
    picked = [
        int(pk)
        for pk in request.POST.getlist("candidates")
        if pk.isdigit() and int(pk) in allowed
    ]
    if not picked:
        messages.error(request, _("Pick at least one person to present."))
        return _return_to_call(request, profile.pk, "presentation")
    svc.prepare(request.coach, member, picked)
    logger.info(
        "Coach presentation prepared: coach=%s member=%s count=%s",
        request.coach.pk,
        member.pk,
        len(picked[: CoachPresentation.MAX_CANDIDATES]),
    )
    return _return_to_call(request, profile.pk, "presentation")


@coach_required
@require_POST
def coach_presentation_action(request, presentation_id):
    presentation = get_object_or_404(
        CoachPresentation.objects.select_related("member__crushprofile"),
        pk=presentation_id,
        coach=request.coach,
    )
    action = request.POST.get("action")
    if action == "live" and presentation.status == "prepared":
        svc.go_live(presentation)
    elif action == "live" and presentation.is_live:
        # Already live: a second tap changes nothing. It used to start the
        # 60 minutes again, with a new code and the member put back outside.
        pass
    elif action in ("next", "prev") and presentation.is_live:
        step = 1 if action == "next" else -1
        last = len(presentation.candidate_ids) - 1
        presentation.current_index = max(
            0, min(last, presentation.current_index + step)
        )
        presentation.save(update_fields=["current_index"])
    elif action == "end":
        presentation.status = "ended"
        presentation.ended_at = timezone.now()
        presentation.save(update_fields=["status", "ended_at"])
    else:
        return HttpResponse(status=400)
    return _return_to_call(request, presentation.member.crushprofile.pk, "presentation")


@coach_required
@require_GET
def coach_presentation_status(request, presentation_id):
    """Polled by the coach's live panel: has the member joined yet?"""
    presentation = get_object_or_404(
        CoachPresentation, pk=presentation_id, coach=request.coach
    )
    return render(
        request,
        "crush_lu/partials/_coach_presentation_joined.html",
        {"presentation": presentation},
    )


# --- Member side ---------------------------------------------------------


def join_live(presentation, code):
    """Join with the code the coach reads out. Returns why not, or None."""
    if not presentation or not code or code != presentation.code:
        return _("That code doesn't match. Ask your coach to read it again.")
    if presentation.joined_at is None:
        presentation.joined_at = timezone.now()
        presentation.save(update_fields=["joined_at"])
    return None


@login_required
def member_live(request):
    """The member's live view: join with the code, then follow the coach."""
    presentation = svc.live_presentation_for(request.user)
    error = None
    if request.method == "POST":
        error = join_live(presentation, (request.POST.get("code") or "").strip())
        if error is None:
            return redirect("crush_lu:member_live")
    joined = bool(presentation and presentation.joined_at)
    return render(
        request,
        "crush_lu/crush_id/live_presentation.html",
        {
            "presentation": presentation,
            "joined": joined,
            "error": error,
            **(_card_context(presentation) if joined else {}),
        },
    )


def _card_context(presentation):
    candidate = svc.presentable_candidate(
        presentation.member, presentation.current_candidate_id
    )
    return {
        "candidate": candidate,
        "position": presentation.current_index + 1,
        "total": len(presentation.candidate_ids),
        "coach_name": presentation.coach.user.first_name,
    }


@login_required
@require_GET
def member_live_card(request):
    """Polled every few seconds by the member's live view."""
    presentation = svc.live_presentation_for(request.user)
    if not presentation or not presentation.joined_at:
        return render(request, "crush_lu/crush_id/_live_presentation_ended.html")
    return render(
        request,
        "crush_lu/crush_id/_live_presentation_card.html",
        _card_context(presentation),
    )
