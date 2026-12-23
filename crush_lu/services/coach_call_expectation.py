"""Whether a member may be told "a coach will call you".

Coaches phone every new member to welcome them and verify their profile
(Tom, 2026-12-15). Since 2026-12-23 the signup steps, the "get verified"
page, the dashboard and the emails say so. Tom chose the promise: a coach
will call, and no page or email names a date or a deadline, so a slow week
breaks no promise.

The promise must still be one the team can keep, so it is made only to a
member the coaches' call queue really holds and has not reached yet
(``coach_call_expected``). Everyone else keeps the older wording: get
verified with LuxID or at an event.

The rules for "a coach can phone this member" and "a coach already did" live
here and are shared with the queue in ``views_coach``, so the queue and what
the member reads cannot drift apart.
"""

from __future__ import annotations

from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

#: Contact attempts that count as "a coach called this member".
CALL_RESULTS = ("success", "failed")

#: How long after signing up a member is still told to expect the call. The
#: queue also holds hundreds of members from before coaches called everyone;
#: telling them all "a coach will call you" would be a promise nobody planned.
EXPECT_CALL_WINDOW = timedelta(days=30)


def callable_members(profiles):
    """Members a coach can phone: waiting for the call or stuck in the
    profile steps, with a verified phone number."""
    return profiles.filter(
        verification_status__in=("pending", "incomplete"),
        phone_verified=True,
        phone_number__isnull=False,
    ).exclude(phone_number="")


def logged_calls(profile_pk):
    """Calls logged on the profile itself or on one of its submissions.

    ``profile_pk`` may be an ``OuterRef``. Connect real-person checks are
    their own flow and stay out.
    """
    from crush_lu.models import CallAttempt

    return CallAttempt.objects.filter(
        Q(profile_id=profile_pk) | Q(submission__profile_id=profile_pk),
        real_person_check__isnull=True,
        result__in=CALL_RESULTS,
    )


def coach_call_expected(profile, now=None):
    """True while this member can honestly be told that a coach will call.

    They signed up recently, a coach can phone them, and none has tried yet.
    A member with LuxID linked is verified as soon as the profile is
    submitted, so no call is announced to them.
    """
    from crush_lu.services.profile_verification import (
        coach_visible_unverified_profiles,
    )

    if profile is None or profile.verification_status not in (
        "pending",
        "incomplete",
    ):
        return False
    now = now or timezone.now()
    in_queue = callable_members(coach_visible_unverified_profiles()).filter(
        pk=profile.pk, user__date_joined__gte=now - EXPECT_CALL_WINDOW
    )
    return (
        in_queue.exists()
        and not logged_calls(profile.pk).exists()
        and not profile.has_luxid_connected
    )
