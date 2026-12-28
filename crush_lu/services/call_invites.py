"""One coach, one member and up to three concrete verification call times."""

import uuid
from datetime import datetime, timedelta, timezone as dt_timezone

from django import forms
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from crush_lu.models import (
    CrushCoach,
    ProfileSubmission,
    ScreeningSlot,
    VerificationCallInvite,
)
from crush_lu.services.photo_publication import PHOTO_FIELDS
from crush_lu.services.profile_verification import coach_visible_unverified_profiles
from crush_lu.services.slot_generator import _is_coach_away, bookable_slots
from crush_lu.services.verification_appointments import lock_calendar
from crush_lu.services.verification_claim import claim_state

DURATION = timedelta(minutes=15)
HORIZON = timedelta(days=30)


def _unavailable():
    return ValidationError(_("This invitation has changed. Check the latest details."))


def callable_profiles():
    return (
        coach_visible_unverified_profiles()
        .filter(phone_verified=True, verification_status__in=("incomplete", "pending"))
        .exclude(phone_number="")
    )


def current_invite(submission):
    if not submission or not submission.is_self_booking_open():
        return None
    invite = getattr(submission, "call_invite", None)
    if invite and invite.coach_id == submission.coach_id:
        return invite
    return None


def has_active_call_invite(submission):
    invite = current_invite(submission)
    return bool(invite and invite.state in ("offered", "booked"))


def guided_invite_needs_review(profile, invite):
    """Keep rescheduling open and allow help for signups with no photos."""
    if invite and invite.state in ("offered", "booked", "requested"):
        return False
    if profile.photo_1 and not profile.is_photo_review_approved:
        return True
    return any(
        getattr(profile, field)
        and profile.get_photo_field_review_status(field) == "pending"
        for field in PHOTO_FIELDS[1:]
    )


def close_obsolete_invite(submission):
    """Release only this invitation's future slot on review closure or transfer."""
    invites = VerificationCallInvite.objects.filter(
        submission=submission, status__in=("offered", "booked", "requested")
    )
    if submission.is_self_booking_open():
        invites = invites.exclude(coach_id=submission.coach_id)
    invite = invites.first()
    if not invite:
        return
    now = timezone.now()
    if invite.slot_id:
        ScreeningSlot.objects.filter(
            pk=invite.slot_id, submission=submission, status="booked", start_at__gt=now
        ).update(status="cancelled", cancelled_reason="review_changed", updated_at=now)
    invites.filter(revision=invite.revision).update(
        status="cancelled", revision=uuid.uuid4(), updated_at=now
    )


def member_invite(user, *, submission=None):
    if submission is not None and not current_invite(submission):
        return None
    profile = callable_profiles().filter(user=user).first()
    if not profile:
        return None
    if submission and submission.profile_id != profile.pk:
        return None
    submission = submission or ProfileSubmission.latest_for_profile(
        profile, select_related=("coach__user", "call_invite__slot")
    )
    invite = current_invite(submission)
    if invite and claim_state(submission.coach, profile).mine:
        return invite
    return None


def _available(coach, start):
    if start <= timezone.now() or _is_coach_away(coach, start):
        return False
    end = start + DURATION
    # An unowned slot of the exact duration can be reused on confirmation.
    return not (
        ScreeningSlot.objects.filter(coach=coach, start_at__lt=end, end_at__gt=start)
        .exclude(status__in=("cancelled", "no_show"))
        .exclude(
            status="available",
            start_at=start,
            end_at=end,
            submission=None,
            real_person_check=None,
        )
        .exists()
    )


def available_choices(invite):
    if invite.state != "offered":
        return []
    return [(i, t) for i, t in enumerate(invite.starts) if _available(invite.coach, t)]


def suggested_call_times(coach):
    """Offer shortcuts only for the coach's own availability, in local time.

    An existing real slot must match the duration exactly. A virtual window
    can accommodate a shorter call. Recheck availability on submit and booking.
    """
    times = []
    with timezone.override("Europe/Luxembourg"):
        for slot in bookable_slots(coach):
            start = slot["start_at"]
            if slot["id"] and slot["end_at"] - start != DURATION:
                continue
            local = timezone.localtime(start)
            if local.replace(fold=0).utcoffset() != local.replace(fold=1).utcoffset():
                continue
            if start not in times:
                times.append(start)
            if len(times) == 6:
                break
    return times


def _parse_times(data, coach):
    starts = []
    for key in ("start_1", "start_2", "start_3"):
        raw = data.get(key)
        if not raw and key != "start_1":
            continue
        try:
            # datetime-local must be a wall clock time in Luxembourg. Django
            # rejects ambiguous/nonexistent local times at DST transitions.
            naive = datetime.strptime(raw, "%Y-%m-%dT%H:%M")
            with timezone.override("Europe/Luxembourg"):
                start = forms.DateTimeField().clean(naive).astimezone(dt_timezone.utc)
        except (TypeError, ValueError, ValidationError):
            raise ValidationError(_("Enter a valid date and time in Luxembourg."))
        if start > timezone.now() + HORIZON or not _available(coach, start):
            raise ValidationError(_("Choose an available time in the next 30 days."))
        starts.append(start)
    starts.sort()
    if any(b - a < DURATION for a, b in zip(starts, starts[1:])):
        raise ValidationError(_("Leave at least 15 minutes between calls."))
    return starts


def _offer(invite, data):
    starts = _parse_times(data, invite.coach)
    if invite.submission.booked_slots.filter(
        status="booked", end_at__gt=timezone.now()
    ).exists():
        raise ValidationError(_("A call is already booked."))
    invite.first, invite.second, invite.third = (starts + [None, None])[:3]
    invite.slot = None
    invite.status = "offered"


def _book(invite, choice):
    starts = invite.starts
    if choice not in {str(i) for i in range(len(starts))}:
        raise _unavailable()
    start = starts[int(choice)]
    if not _available(invite.coach, start):
        raise ValidationError(
            _("This time is no longer available. Please choose another.")
        )
    slots = invite.submission.booked_slots.filter(status="booked")
    slots.filter(end_at__lte=timezone.now()).update(status="no_show")
    if slots.exists():
        raise ValidationError(_("A call is already booked."))
    times = dict(coach=invite.coach, start_at=start, end_at=start + DURATION)
    slot = (
        ScreeningSlot.objects.select_for_update()
        .filter(**times, status="available", submission=None, real_person_check=None)
        .first()
    )
    if slot is None:
        slot = ScreeningSlot(**times)
    slot.submission = invite.submission
    slot.status = "booked"
    slot.save()
    invite.slot = slot
    invite.status = "booked"


def _cancel_slot(invite, actor):
    if invite.status != "booked":
        return
    cancelled = ScreeningSlot.objects.filter(
        pk=invite.slot_id,
        coach=invite.coach,
        submission=invite.submission,
        status="booked",
        start_at__gt=timezone.now(),
    ).update(status="cancelled", cancelled_reason=actor, updated_at=timezone.now())
    if not cancelled:
        raise _unavailable()
    invite.slot = None


def lock_review(coach_id, profile_id, *, lock_coach=False):
    """All channels lock calendar, coach (when requested), profile and submission in order."""
    lock_calendar(coach_id)
    coach = None
    if lock_coach:
        coach = (
            CrushCoach.objects.select_for_update(of=("self",))
            .select_related("user")
            .filter(pk=coach_id, is_active=True, user__is_active=True)
            .first()
        )
        if not coach:
            raise _unavailable()
    profile = (
        callable_profiles()
        .select_for_update(of=("self",))
        .select_related("user")
        .filter(pk=profile_id)
        .first()
    )
    if not profile:
        raise _unavailable()
    submission = ProfileSubmission.latest_for_profile(
        profile, select_related=("coach__user",), for_update=True
    )
    if (
        not submission
        or submission.coach_id != coach_id
        or not submission.coach.is_active
        or not submission.coach.user.is_active
        or profile.user_id == submission.coach.user_id
        or not submission.is_self_booking_open()
        or not claim_state(submission.coach, profile).mine
    ):
        raise _unavailable()
    if coach is not None:
        submission.coach = coach
    submission.profile = profile
    return submission


@transaction.atomic
def update_invite(request, coach, profile_id, *, by_coach, data=None):
    """``data`` is what was sent, when that is not the form in ``request``."""
    data = request.POST if data is None else data
    submission = lock_review(coach.pk, profile_id)
    if not by_coach and submission.profile.user_id != request.user.pk:
        raise _unavailable()
    invite = getattr(submission, "call_invite", None)
    revision = str(invite.revision) if invite and invite.coach_id == coach.pk else ""
    if data.get("revision", "") != revision:
        raise _unavailable()
    action = data.get("action")
    if by_coach and action == "offer":
        # A member may have replaced a photo since the coach opened the form.
        # Recheck the latest files under the same profile lock as the offer.
        if guided_invite_needs_review(submission.profile, current_invite(submission)):
            raise ValidationError(
                _(
                    "Review all photos and approve the main photo before suggesting call times."
                ),
                code="photo_review_required",
            )
        if invite is None:
            invite = VerificationCallInvite(submission=submission)
        invite.coach = submission.coach
        _offer(invite, data)
        invite.whatsapp_message = None
        _save_transition(invite, request.user.pk, request)
        if data.get("send_whatsapp") == "1":
            from crush_lu.services.call_whatsapp import schedule_invitation

            schedule_invitation(invite, data.get("whatsapp_language"))
        return invite
    elif not revision:
        raise _unavailable()
    elif by_coach and action == "cancel" and invite.state in ("offered", "booked"):
        _cancel_slot(invite, "coach_cancelled")
        invite.status = "cancelled"
    elif not by_coach:
        return apply_member_choice(invite, action, data.get("choice"), request=request)
    else:
        raise _unavailable()
    return _save_transition(invite, request.user.pk, request)


def apply_member_choice(invite, action, choice=None, *, request=None):
    """Caller must hold lock_review and authenticate the member and revision."""
    if action == "book" and invite.state == "offered":
        _book(invite, choice)
    elif action == "request" and invite.state in ("offered", "booked", "expired"):
        _cancel_slot(invite, "member_requested_new_times")
        invite.status = "requested"
    else:
        raise _unavailable()
    return _save_transition(invite, invite.submission.profile.user_id, request)


def _save_transition(invite, actor_id, request):
    from crush_lu.services.call_invite_notifications import notify_call_invite

    submission = invite.submission
    invite.revision = uuid.uuid4()
    invite.whatsapp_prompt = None
    invite.save()
    # Supersede any generic link. It could otherwise switch coach or cancel
    # the new appointment outside this signed-in flow.
    fields = ["system_actions"]
    if submission.booking_token:
        for field in (
            "booking_token",
            "booking_token_expires_at",
            "fallback_offered_at",
            "fallback_offer_claimed_at",
            "fallback_offer_sent_at",
        ):
            setattr(submission, field, None)
            fields.append(field)
    submission.log_system_action(
        "call_invite_" + invite.status,
        actor=f"user:{actor_id}",
        slot_id=invite.slot_id,
    )
    submission.save(update_fields=fields)
    transaction.on_commit(
        lambda: notify_call_invite(request, invite, invite.status), robust=True
    )
    return invite
