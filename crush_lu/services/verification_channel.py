"""Typed presentation adapter for the existing coach Verification Channel."""

from dataclasses import dataclass
from datetime import timedelta

from django.core.paginator import Paginator
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from crush_lu.models import CallAttempt, ConnectRealPersonCheck, ProfileSubmission
from crush_lu.real_person_check_rules import MAX_OPEN_CLAIMS_PER_COACH
from crush_lu.services.call_invites import current_invite, guided_invite_needs_review
from crush_lu.services.real_person_check import (
    open_checks_for_coach,
    real_person_check_enabled,
    real_person_check_queue,
)
from crush_lu.services.verification_funnel import video_channel_requests

QUEUE_PAGE_SIZE = 20


def latest_contacts(profile_ids, *, include_checks=False):
    """Same contact history as the workspace, fetched once per queue.

    ``include_checks`` also counts contact made during a Connect real-person
    check. Show only who, when and the result of those: their notes belong to
    the checking coach.
    """
    attempts = CallAttempt.objects.filter(
        Q(profile_id__in=profile_ids) | Q(submission__profile_id__in=profile_ids)
    )
    if not include_checks:
        attempts = attempts.filter(real_person_check__isnull=True)
    contacts = {}
    for attempt in attempts.select_related("coach__user", "submission").order_by(
        "-attempt_date", "-pk"
    ):
        key = attempt.profile_id or attempt.submission.profile_id
        contacts.setdefault(key, attempt)
    return contacts


def completed_call(last_contact, submission, invite):
    """A recent reached call, unless a newer invitation needs attention."""
    if submission and submission.review_call_completed:
        return True
    return bool(
        last_contact
        and last_contact.result == "success"
        and last_contact.attempt_date >= timezone.now() - timedelta(days=14)
        and (not invite or last_contact.attempt_date >= invite.updated_at)
    )


def verification_step(
    profile, invite=None, has_completed_call=False, *, last_contact=None
):
    """The next workspace section, shared by the queues and the member page.

    This is guidance, never authorization. A member with no photos can still
    get help by phone. A refused extra stays hidden without holding up a call.
    """
    if guided_invite_needs_review(profile, invite):
        return "photos"
    if has_completed_call:
        return "outcome-box"
    if invite and invite.state == "past":
        # A missed appointment already logged needs new times, not another log.
        if not last_contact or last_contact.attempt_date < invite.slot.start_at:
            return "outcome-box"
    return "schedule"


@dataclass(frozen=True)
class WorkspaceAction:
    step: str
    label: str


def workspace_action(profile, submission, invite, last_contact):
    if profile.verification_status not in ("pending", "incomplete"):
        return WorkspaceAction("", _("Open workspace"))
    reached = completed_call(last_contact, submission, invite)
    step = verification_step(profile, invite, reached, last_contact=last_contact)
    if step == "photos":
        return WorkspaceAction(step, _("Review photos"))
    if step == "outcome-box":
        return WorkspaceAction(
            step, _("Verification outcome") if reached else _("Log call outcome")
        )
    if not (
        profile.phone_verified
        and profile.phone_number
        and submission.is_self_booking_open()
    ):
        return WorkspaceAction("", _("Open workspace"))
    if invite and invite.state == "offered":
        return WorkspaceAction(step, _("View invitation"))
    if invite and invite.state == "booked":
        return WorkspaceAction(step, _("View call details"))
    return WorkspaceAction(step, _("Suggest call times"))


@dataclass
class ChannelItem:
    id: int
    profile: object
    submitted_at: object
    kind: str
    at_capacity: bool
    claim_url: str = ""


@dataclass
class AssignedChannelItem:
    profile: object
    kind: str
    continue_url: str
    assigned_at: object
    lease_expires_at: object = None
    invite: object = None
    action: WorkspaceAction | None = None


def assignment_count(coach):
    count = ProfileSubmission.objects.filter(coach=coach, status="pending").count()
    if real_person_check_enabled():
        count += open_checks_for_coach(coach).count()
    return count


def assigned_channel_items(coach):
    """Every live assignment, independently of the waiting-list filters."""
    submissions = (
        ProfileSubmission.objects.filter(coach=coach, status="pending")
        .select_related("profile__user", "call_invite__slot")
        .prefetch_related("profile__photo_review_states")
    )
    contacts = latest_contacts([s.profile_id for s in submissions])
    items = []
    for submission in submissions:
        invite = current_invite(submission)
        items.append(
            AssignedChannelItem(
                profile=submission.profile,
                kind="submission",
                continue_url=reverse(
                    "crush_lu:coach_review_profile", args=[submission.pk]
                ),
                assigned_at=submission.submitted_at,
                invite=invite,
                action=workspace_action(
                    submission.profile,
                    submission,
                    invite,
                    contacts.get(submission.profile_id),
                ),
            )
        )
    if real_person_check_enabled():
        items.extend(
            AssignedChannelItem(
                profile=check.profile,
                kind="video" if check.purpose == "connect_week" else "badge",
                continue_url=reverse(
                    "crush_lu:coach_real_person_check", args=[check.pk]
                ),
                assigned_at=check.requested_at or check.claimed_at,
                lease_expires_at=check.lease_expires_at,
            )
            for check in open_checks_for_coach(coach)
        )

    def priority(item):
        if item.invite and item.invite.state == "booked":
            return (0, item.invite.slot.start_at)
        if item.invite and item.invite.state in ("requested", "expired", "past"):
            return (1, item.assigned_at)
        return (2, item.assigned_at)

    return sorted(items, key=priority)


def badge_channel_context(coach, page_number):
    """Proactive optional outreach, never counted as a waiting request."""
    mine = list(open_checks_for_coach(coach))
    queue = (
        real_person_check_queue(coach)
        .exclude(pk__in=[check.profile.user_id for check in mine])
        .prefetch_related("crushprofile__photo_framings")
    )
    paginator = Paginator(queue, QUEUE_PAGE_SIZE)
    return {
        "page": paginator.get_page(page_number),
        "total_waiting": paginator.count,
        "open_count": len(mine),
        "max_open": MAX_OPEN_CLAIMS_PER_COACH,
        "badge_at_capacity": len(mine) >= MAX_OPEN_CLAIMS_PER_COACH,
    }


def channel_video_context(coach, *, lang="", region="", age_min=None, age_max=None):
    now = timezone.now()
    open_count = ConnectRealPersonCheck.objects.filter(
        coach=coach, status="open", lease_expires_at__gt=now
    ).count()
    items = []
    for check in video_channel_requests(coach):
        profile = check.profile
        if lang and lang not in (profile.event_languages or []):
            continue
        if region and region.casefold() not in (profile.location or "").casefold():
            continue
        if age_min and (profile.age is None or profile.age < age_min):
            continue
        if age_max and (profile.age is None or profile.age > age_max):
            continue
        items.append(
            ChannelItem(
                id=check.pk,
                profile=profile,
                submitted_at=check.requested_at or check.claimed_at,
                kind="video",
                at_capacity=open_count >= MAX_OPEN_CLAIMS_PER_COACH,
                claim_url=reverse("crush_lu:coach_video_claim", args=[check.pk]),
            )
        )
    return items
