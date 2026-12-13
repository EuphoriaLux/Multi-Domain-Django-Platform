"""Claiming a member from the call queue before the verification call.

Tom, 2026-12-03: a coach takes a member first, then arranges the call with
the usual contact tools (SMS, WhatsApp, the booking email, the call log).
Premium members chose their own coach, so only that coach may take them.

A claim is the review claim the Verification Channel already uses: a
pending ``ProfileSubmission`` owned by the coach. That keeps one notion of
"a coach is on this member", and every screening tool keyed on a submission
(self-booking offer, Crush WhatsApp template, call log) works unchanged.

A claim protects the member from a second caller for ``CLAIM_QUIET_DAYS``
after the coach took them or last contacted them. After that a quiet claim
no longer blocks anyone: another coach may take the member over.

Tom, 2026-12-13: a claim also ends ``CLAIM_MAX_DAYS`` after the coach took
the member, however often a contact was logged. Before that, one SMS or one
unanswered call a week kept a member with the same coach for ever. Only a
call time that is proposed or booked holds the member longer.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import timedelta

from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

logger = logging.getLogger(__name__)

CLAIM_QUIET_DAYS = 7
CLAIM_MAX_DAYS = 21


@dataclass
class ClaimState:
    """What the call queue and the call page show for one member."""

    kind: str  # "mine" | "taken" | "premium_other" | "free"
    submission: object = None
    coach: object = None

    @property
    def mine(self):
        return self.kind == "mine"

    @property
    def claimable(self):
        return self.kind == "free"


class ClaimError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _live_owner(submission, now):
    """The coach still holding ``submission``, or None once the claim ended.

    A claim ends when the coach has been quiet for ``CLAIM_QUIET_DAYS``, and
    in any case ``CLAIM_MAX_DAYS`` after the coach took the member. A call
    time that is proposed or booked holds the member past both limits.
    """
    from crush_lu.models import CallAttempt

    coach = submission.coach
    if coach is None or not coach.is_active or not coach.user.is_active:
        return None
    taken = submission.assigned_at or submission.submitted_at
    last = taken
    invite = getattr(submission, "call_invite", None)
    if invite and invite.coach_id == coach.pk and submission.is_self_booking_open():
        # A proposed time or confirmed booking can be more than a week away,
        # and further away than the cap.
        if invite.status == "offered" and invite.starts[-1] > now:
            return coach
        if invite.status == "booked" and invite.slot and invite.slot.status == "booked":
            if invite.slot.end_at > now:
                return coach
            last = max(last, invite.slot.end_at)
        last = max(last, invite.updated_at)
    if taken and taken < now - timedelta(days=CLAIM_MAX_DAYS):
        return None
    contact = CallAttempt.objects.filter(submission=submission, coach=coach).aggregate(
        m=Max("attempt_date")
    )["m"]
    if contact and (last is None or contact > last):
        last = contact
    if last and last >= now - timedelta(days=CLAIM_QUIET_DAYS):
        return coach
    return None


def live_claim_coach(submission, now=None):
    """The coach who holds this pending submission right now, or None.

    For what the member is told: their status page and the verification
    reminders speak of a coach only while one really is on them.
    """
    if submission is None or submission.status != "pending" or submission.is_paused:
        return None
    return _live_owner(submission, now or timezone.now())


def _open_submission(profile):
    from crush_lu.models import ProfileSubmission

    return (
        ProfileSubmission.objects.filter(
            profile=profile, status__in=ProfileSubmission.ACTIVE_REVIEW_STATUSES
        )
        .select_related("coach__user", "call_invite__slot")
        .order_by("-submitted_at")
        .first()
    )


def _premium_coach(profile, now=None):
    """The coach a Premium member is locked to, or None.

    None when the member is not Premium, and also when the coach they chose
    has been deactivated: see ``CrushProfile.premium_coach_lock``.
    """
    return profile.premium_coach_lock


def claim_state(coach, profile, now=None):
    now = now or timezone.now()
    premium_coach = _premium_coach(profile, now)
    if premium_coach is not None and premium_coach.pk != coach.pk:
        return ClaimState("premium_other", coach=premium_coach)
    submission = _open_submission(profile)
    if submission is not None:
        owner = _live_owner(submission, now)
        if owner is not None:
            if owner.pk == coach.pk:
                return ClaimState("mine", submission=submission, coach=owner)
            if premium_coach is None:
                return ClaimState("taken", submission=submission, coach=owner)
            # The member picked this coach after another one took them. The
            # member's choice wins: their coach does not wait out the other
            # coach's quiet week.
    return ClaimState("free", submission=submission)


def claim_states(coach, profiles, now=None):
    """``claim_state`` for one page of queue rows, keyed by profile id."""
    return {p.pk: claim_state(coach, p, now) for p in profiles}


def claim_member(coach, profile):
    """Take ``profile`` for ``coach``. Returns the coach's open submission.

    Raises ``ClaimError`` when another coach is on the member, the member is
    Premium with another coach, or the coach is at capacity.
    """
    from crush_lu.models import CrushProfile, ProfileSubmission

    now = timezone.now()
    with transaction.atomic():
        locked = (
            CrushProfile.objects.select_for_update(of=("self",))
            .select_related("user", "assigned_coach__user")
            .get(pk=profile.pk)
        )
        if locked.user_id == coach.user_id:
            raise ClaimError("self", _("You cannot take your own profile."))
        state = claim_state(coach, locked, now)
        if state.kind == "mine":
            return state.submission
        if state.kind == "premium_other":
            raise ClaimError(
                "premium_other",
                _("This Premium member chose %(name)s as their coach.")
                % {"name": state.coach.user.first_name},
            )
        if state.kind == "taken":
            raise ClaimError(
                "taken",
                _("%(name)s is already on this member.")
                % {"name": state.coach.user.first_name},
            )
        if not coach.can_accept_reviews():
            raise ClaimError(
                "capacity",
                _("You are at capacity. Finish a member before taking another."),
            )
        submission = state.submission
        if submission is not None:
            # Use save so a transfer from an inactive coach releases their
            # pending invitation and any future appointment.
            submission.coach = coach
            submission.assigned_at = now
            submission.save(update_fields=["coach", "assigned_at"])
        else:
            submission = ProfileSubmission.objects.create(
                profile=locked, status="pending", coach=coach, assigned_at=now
            )
    logger.info(
        "Coach %s took profile %s from the call queue (submission %s)",
        coach.pk,
        profile.pk,
        submission.pk,
    )
    return submission


def take_review(coach, submission):
    """The "Claim review" buttons, under the same rules as the call queue.

    They used to write ``submission.coach`` directly: any coach could take a
    member another coach was working on, a Premium member who chose someone
    else, or their own profile.
    """
    from crush_lu.models import ProfileSubmission

    current = _open_submission(submission.profile)
    if (
        submission.status not in ProfileSubmission.ACTIVE_REVIEW_STATUSES
        or current is None
        or current.pk != submission.pk
    ):
        raise ClaimError("closed", _("This review is closed."))
    return claim_member(coach, submission.profile)


def hand_over_review(actor, submission, target, *, override=False):
    """Give an open review to ``target``, the "Reassign" control.

    Allowed for the coach who holds the member, or for anyone once nobody
    holds them (no coach, a quiet week, an inactive coach). ``override`` is
    for administrators. The target is held to the claim rules too: never the
    member themself, and a Premium member only goes to the coach they chose.
    """
    from crush_lu.models import CrushProfile, ProfileSubmission

    now = timezone.now()
    with transaction.atomic():
        # Profile first, then the submission: the lock order every
        # verification path uses.
        locked = (
            CrushProfile.objects.select_for_update(of=("self",))
            .select_related("user", "assigned_coach__user")
            .get(pk=submission.profile_id)
        )
        current = (
            ProfileSubmission.objects.select_for_update(of=("self",))
            .select_related("coach__user", "call_invite__slot")
            .get(pk=submission.pk)
        )
        if current.status not in ProfileSubmission.ACTIVE_REVIEW_STATUSES:
            raise ClaimError("closed", _("This review is closed."))
        if locked.user_id == target.user_id:
            raise ClaimError("self", _("A coach cannot review their own profile."))
        premium_coach = _premium_coach(locked, now)
        if premium_coach is not None and premium_coach.pk != target.pk:
            raise ClaimError(
                "premium_other",
                _("This Premium member chose %(name)s as their coach.")
                % {"name": premium_coach.user.first_name},
            )
        owner = _live_owner(current, now)
        if owner is not None and owner.pk != actor.pk and not override:
            raise ClaimError(
                "taken",
                _("%(name)s is already on this member.")
                % {"name": owner.user.first_name},
            )
        current.coach = target
        current.assigned_at = now
        # save(), not update(): the transfer releases the previous coach's
        # call invitation through the submission's post_save handler.
        current.save(update_fields=["coach", "assigned_at"])
    logger.info(
        "Coach %s handed submission %s to coach %s",
        actor.pk,
        current.pk,
        target.pk,
    )
    return current


def grant_verifying_coach(profile, coach, now=None):
    """The coach who verified a member becomes their coach, if they have none.

    Same rule as the door (``signals`` grants the scanning coach on first
    attendance). A member who already has a coach keeps them: switching is
    the member's choice (Premium), or a free request to support.
    """
    from crush_lu.models import CrushProfile

    now = now or timezone.now()
    updated = CrushProfile.objects.filter(
        pk=profile.pk, assigned_coach__isnull=True
    ).update(assigned_coach=coach, assigned_coach_at=now)
    if updated:
        profile.assigned_coach = coach
        profile.assigned_coach_at = now
    return bool(updated)
