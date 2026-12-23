"""LuxID members no coach has met or spoken to yet.

A member who links LuxID is verified on the spot, so they drop out of every
coach list that starts from unverified members (the 72 h new-signup calls, the
call queue, the unverified page). The optional badge queue
(``services.real_person_check``) shows only those with a finished Crush Connect
card. Everyone else was in no coach list at all.

A member is in this list while they are verified, have LuxID linked, never
attended an event and were never reached by a coach on a call. A coach reaching
them, or their first event check-in, takes them out. A call that nobody
answered, an SMS or a WhatsApp message does not.

Contacting them changes nothing for the member: no status, no badge, no access.
"""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db.models import Exists, F, OuterRef, Q

from crush_lu.models import (
    CallAttempt,
    CrushProfile,
    EventRegistration,
    ProfileSubmission,
)
from crush_lu.real_person_check_rules import (
    COACH_ATTESTED_VERIFICATION_METHODS,
    COACH_CALL_VERIFICATION_METHOD,
)
from crush_lu.services.real_person_check import coach_may_contact

#: Verified within this long counts as a new member on the list.
NEW_MEMBER_WINDOW = timedelta(days=30)

SHOW_ALL = "all"
SHOW_NEW = "new"
SHOW_NOT_CALLED = "not_called"
SHOW_NO_ANSWER = "no_answer"


def luxid_unmet_profiles(coach, now=None):
    """Profiles ``coach`` can welcome, the most recently verified first.

    Annotated with ``tried``: a coach called and nobody answered.
    """
    native_luxid, oidc_luxid = CrushProfile.luxid_account_querysets(OuterRef("user_id"))
    # A call logged on the profile, on one of its submissions, or by a passed
    # real-person check: whichever way a coach reached them, they are done.
    calls = CallAttempt.objects.filter(
        Q(profile_id=OuterRef("pk")) | Q(submission__profile_id=OuterRef("pk"))
    )
    contactable = coach_may_contact(get_user_model().objects.all(), coach, now)
    return (
        CrushProfile.objects.filter(
            is_active=True,
            user__is_active=True,
            verification_status="verified",
            user_id__in=contactable.values("pk"),
        )
        .filter(Exists(native_luxid) | Exists(oidc_luxid))
        .exclude(
            verification_method__in=(
                *COACH_ATTESTED_VERIFICATION_METHODS,
                COACH_CALL_VERIFICATION_METHOD,
            )
        )
        .exclude(photo_review_status="flagged_fake")
        .filter(
            ~Exists(
                EventRegistration.objects.filter(
                    user_id=OuterRef("user_id"), status="attended"
                )
            ),
            ~Exists(calls.filter(result="success")),
            # Screening calls from before call logging, kept on the review.
            ~Exists(
                ProfileSubmission.objects.filter(
                    profile_id=OuterRef("pk"), review_call_completed=True
                )
            ),
        )
        .annotate(tried=Exists(calls.filter(result="failed")))
        .order_by(F("approved_at").desc(nulls_last=True), "-pk")
    )


def narrow(profiles, show, now):
    """One view of the list. ``show`` is one of the ``SHOW_*`` values."""
    if show == SHOW_NEW:
        return profiles.filter(approved_at__gte=now - NEW_MEMBER_WINDOW)
    if show == SHOW_NOT_CALLED:
        return profiles.filter(tried=False)
    if show == SHOW_NO_ANSWER:
        return profiles.filter(tried=True)
    return profiles
