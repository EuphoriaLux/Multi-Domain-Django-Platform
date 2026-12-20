"""Shared atomic claims for profile verification paths."""

import logging
from collections.abc import Iterable
from datetime import datetime

from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.db import transaction
from django.db.models import Case, F, Q, Value, When

from crush_lu.models import CrushProfile, EventRegistration, ProfilePhotoReviewState
from crush_lu.models.profiles import UserDataConsent

logger = logging.getLogger(__name__)

#: What a coach is told when they try to verify a member whose date of birth
#: says under 18 (``is_underage``).
UNDERAGE_REFUSAL = _(
    "This member's date of birth says they are under 18. Crush.lu is for "
    "adults only: do not verify them, and tell an administrator."
)


def _photo_review_reset(target_status):
    if target_status != "rejected":
        return {}
    # Identity rejection cannot revoke moderation of an unchanged unsafe image.
    # Evaluate against the row being updated, including a concurrent decision.
    return {
        field: Case(
            When(
                photo_review_status__in=["needs_revision", "flagged_fake"],
                then=F(field),
            ),
            default=Value(default),
            output_field=(
                CrushProfile._meta.get_field(field).target_field
                if field == "photo_reviewed_by"
                else CrushProfile._meta.get_field(field)
            ),
        )
        for field, default in {
            "photo_review_status": "pending",
            "photo_review_key": "",
            "photo_reviewed_at": None,
            "photo_reviewed_by": None,
            "photo_review_notes": "",
        }.items()
    }


def _clear_reset_primary_photo_approval(profile):
    """Keep the per-image decision in step with a legacy primary reset."""
    photo_key = getattr(profile.photo_1, "name", "") or ""
    if not photo_key:
        return
    ProfilePhotoReviewState.objects.filter(
        profile_id=profile.pk,
        photo_field="photo_1",
        photo_key=photo_key,
        status="approved",
        profile__photo_review_status="pending",
    ).delete()


def coach_visible_unverified_profiles():
    """Every unverified member the coach team can work on: the base of the
    coach "Unverified profiles" page, before its search, filters and
    annotations.

    Shared with the coach dashboard's "Awaiting Verification" card, which
    opens that page's pending chip, and with the crush-admin's recent pending
    lists, whose rows a coach opens there. One definition keeps each count and
    list from drifting apart from the page it leads to.
    """
    # Banned members are excluded from every other coach-facing surface
    # (campaign segments, Connect invites). Resurfacing them here would hand
    # the team review work on people who are not coming back.
    banned_user_ids = UserDataConsent.objects.filter(crushlu_banned=True).values_list(
        "user_id", flat=True
    )
    return (
        CrushProfile.objects.filter(
            is_active=True,
            user__is_active=True,
            # `create_crush_profile_on_login` gives every crush.lu login an
            # incomplete profile before the consent screen is answered. Without
            # this, somebody who abandoned that screen — who never agreed to
            # the Crush.lu profile layer at all — would be listed by name and
            # email on a team-wide coach page.
            user__data_consent__crushlu_consent_given=True,
        )
        .exclude(verification_status="verified")
        .exclude(user_id__in=banned_user_ids)
    )


def account_block_reason(user) -> str:
    """Why staff shut this account out of Crush.lu, or "" when they did not.

    ``"inactive"``: the login is switched off (a ban, a merged duplicate, a
    deleted account). ``"banned"``: ``UserDataConsent.crushlu_banned``.

    A ban in crush-admin only writes those two flags. The profile, its
    verification state and its event seats stay exactly as they were, so every
    path that can verify a member or let them in has to ask here. The coach
    panel always did; the door did not, so a banned member holding an old
    ticket was checked in, verified, welcomed by email and credited to a
    referrer.
    """
    if user is None or not user.is_active:
        return "inactive"
    if UserDataConsent.objects.filter(user_id=user.pk, crushlu_banned=True).exists():
        return "banned"
    return ""


ADULT_AGE = 18


def _age(birth_date, today=None):
    today = today or timezone.now().date()
    return (
        today.year
        - birth_date.year
        - ((today.month, today.day) < (birth_date.month, birth_date.day))
    )


def says_under_18(birth_date, today=None) -> bool:
    """``birth_date`` is a date and makes its owner a minor today."""
    return hasattr(birth_date, "year") and _age(birth_date, today) < ADULT_AGE


def luxid_birth_date(user):
    """The birth date LuxID released for this member, or None.

    Read from the LuxID account, not from the profile: until a profile is
    approved, the member can retype its date of birth in the wizard, and the
    wizard only knows what was typed.
    """
    from allauth.socialaccount.models import SocialAccount

    native, oidc_token = CrushProfile.luxid_account_querysets(user.pk)
    accounts = SocialAccount.objects.filter(
        Q(pk__in=native.values("pk")) | Q(pk__in=oidc_token.values("account_id"))
    )
    dates = []
    for extra_data in accounts.values_list("extra_data", flat=True):
        if not isinstance(extra_data, dict):
            continue
        claims = {
            **(extra_data.get("id_token") or {}),
            **(extra_data.get("userinfo") or {}),
        } or extra_data
        try:
            dates.append(datetime.strptime(claims["birthdate"], "%Y-%m-%d").date())
        except (KeyError, TypeError, ValueError):
            continue
    # The latest date is the youngest age: the one that must not slip by.
    return max(dates) if dates else None


def is_underage(profile) -> bool:
    """A date of birth on file says this member is under 18.

    Typed dates are refused under 18 when they are entered (wizard step 1,
    the profile form). A date that comes from LuxID is written to the profile
    as it is, on every login, and used to be verified with it: the strongest
    identity source was the only one that skipped the age rule. Every path
    that can verify a member asks here, and looks at the profile's date and
    at LuxID's own.
    """
    return says_under_18(profile.date_of_birth) or says_under_18(
        luxid_birth_date(profile.user)
    )


def coach_verification_refusal(coach, profile) -> str:
    """Why ``coach`` may not verify ``profile``, as a code, or "" when they may.

    ``"self"``: the coach is the member. ``"inactive"`` / ``"banned"``: see
    ``account_block_reason``. ``"premium_other"``: the member is Premium and
    chose another coach. ``"underage"``: see ``is_underage``. The coach panel
    and the door Verify button each check these; the review page did not, so
    a coach holding an old review could approve their own profile, a banned
    account, or a member who has since chosen another coach.
    """
    if profile.user_id == coach.user_id:
        return "self"
    blocked = account_block_reason(profile.user)
    if blocked:
        return blocked
    if profile.premium_locked_to_other_coach(coach):
        return "premium_other"
    if is_underage(profile):
        return "underage"
    return ""


def _clear_door_photo_attestations(
    profile: CrushProfile, *, revoke_coach_grant: bool = False
) -> None:
    """Drop the door provenance mirroring a photo attestation just revoked.

    ``CrushProfile.photo_verification_key`` is the member's current attestation;
    ``EventRegistration.checkin_attested_photo_key`` is the door's record of
    which scan made it. Revoking the first without the second leaves a
    registration claiming a coach vouched for a photo that has since been
    rejected — and `coach_undo_checkin` reads exactly that field as surviving
    coach-authenticated evidence, so a stale row would preserve a verification
    the rejection was meant to take away.

    Written as a queryset update: this runs from post-save-adjacent coach flows
    and must not re-enter `EventRegistration`'s signals.
    """
    # The scanning coach is the same kind of evidence ("a coach stood in front
    # of this member") and is revoked with it: a member rejected at the door
    # must not keep counting as seen in person through an earlier scan.
    registrations = EventRegistration.objects.filter(user_id=profile.user_id)
    registrations.filter(
        ~Q(checkin_attested_photo_key="") | Q(checkin_scanned_by_coach__isnull=False)
    ).update(
        checkin_attested_photo_key="",
        checkin_attested_photo_at=None,
        checkin_scanned_by_coach=None,
    )
    if not revoke_coach_grant:
        return

    # A rejection also takes back the coach a check-in granted.
    # `has_attended_event` reads `checkin_granted_coach` as proof of a coach
    # at the door, and infers the same from an assigned coach who ran an
    # attended event. Left in place, both made a rejected member count as
    # "seen in person" again the moment LuxID or an administrator approved
    # the profile later. The grant goes back the way `coach_undo_checkin`
    # takes it back: only while the profile still holds exactly the coach and
    # timestamp that check-in wrote, so a coach the member chose (Premium) or
    # staff assigned is never touched. Only for a rejection: a revision
    # request or an undone scan says nothing against the member's identity,
    # and they keep their coach.
    granted = registrations.filter(checkin_granted_coach__isnull=False)
    for coach_id, granted_at in granted.exclude(
        checkin_granted_coach_at__isnull=True
    ).values_list("checkin_granted_coach_id", "checkin_granted_coach_at"):
        if CrushProfile.objects.filter(
            pk=profile.pk,
            assigned_coach_id=coach_id,
            assigned_coach_at=granted_at,
        ).update(assigned_coach=None, assigned_coach_at=None):
            profile.assigned_coach = None
            profile.assigned_coach_at = None
    granted.update(checkin_granted_coach=None, checkin_granted_coach_at=None)


def lock_approved_main_photo(profile: CrushProfile, photo_key: str) -> bool:
    """Pin a coach's identity check to an approved file inside the claim transaction."""
    profile.refresh_from_db(from_queryset=CrushProfile.objects.select_for_update())
    return profile.photo_1.name == photo_key and profile.is_photo_review_approved


def claim_profile_verification(
    profile: CrushProfile,
    *,
    method: str,
    approved_at: datetime,
    claim_from: Iterable[str] = ("pending",),
) -> bool:
    """Atomically claim the first transition to a verified profile.

    Verification can arrive concurrently from LuxID, an event scan, or a
    coach review. The conditional UPDATE makes exactly one path the owner of
    the transition and its side effects; later paths leave both the stored
    method and approval timestamp untouched.
    """
    # No path verifies a member whose date of birth says under 18. The pages
    # where a coach or the member acts explain it first (``is_underage``);
    # this is the net under the ones that verify quietly (the ticket scan,
    # the bulk admin action, a special invitation).
    if is_underage(profile):
        logger.warning(
            "[VERIFY] Refused %s verification of profile pk=%s: a date of "
            "birth on file says under 18",
            method,
            profile.pk,
        )
        return False

    # A ban or a rejection by the team survives the member deleting their
    # account (review M15, decision D7). Signing in, confirming an email
    # address or a phone number, connecting LuxID and creating a profile all
    # put it back as soon as the member is recognised; this is the net under
    # them, for an identifier that was proven some other way. The two paths
    # allowed to overrule a rejection (the door and crush-admin, decision D6)
    # say so by claiming from "rejected": for them the rejection is not put
    # back first, and their verification lifts it for good.
    from crush_lu.services import return_blocks

    claim_from = tuple(claim_from)
    overrules_rejection = "rejected" in claim_from
    on_record = return_blocks.enforce(
        profile.user, rejection=not overrules_rejection, profile=profile
    )
    if on_record.banned:
        logger.warning(
            "[VERIFY] Refused %s verification of profile pk=%s: the team "
            "banned this member before they deleted an earlier account",
            method,
            profile.pk,
        )
        return False

    claimed = CrushProfile.objects.filter(
        pk=profile.pk,
        verification_status__in=claim_from,
    ).update(
        is_approved=True,
        approved_at=approved_at,
        verification_status="verified",
        verification_method=method,
    )
    if not claimed:
        return False

    # Keep callers' already-loaded instance consistent with the row just
    # claimed without issuing a second, unconditional model save.
    profile.is_approved = True
    profile.approved_at = approved_at
    profile.verification_status = "verified"
    profile.verification_method = method
    if overrules_rejection and on_record.rejected:
        return_blocks.lift(profile.user, return_blocks.REJECTED)
    from crush_lu.services import funnel_events

    funnel_events.record_profile_verified(profile.user_id, method)
    return True


def release_booked_screening_slots(
    submission,
    *,
    now: datetime,
    actor: str,
    reason: str,
    cancelled_reason: str,
) -> list:
    """Cancel future booked screening calls for a submission being closed.

    `coach_dashboard` and `coach_action_queue` list every future `booked` slot
    for a coach without looking at its submission's status, so a slot left
    booked keeps showing the coach a screening call for somebody who is
    already verified — and holds an appointment nobody will attend. Mirrors
    `views_booking.cancel_booking`, down to stamping `cancelled_reason` and the
    audit entry.

    Call it holding the submission row lock, after the profile claim: the lock
    order is CrushProfile → ProfileSubmission → ScreeningSlot, the one
    `ScreeningSlot.claim_for_submission` relies on. Does not save the
    submission: the caller batches `system_actions` into its own
    `update_fields`.
    """
    slots = list(submission.booked_slots.filter(status="booked", start_at__gte=now))
    for slot in slots:
        slot.status = "cancelled"
        slot.cancelled_reason = cancelled_reason
        slot.save(update_fields=["status", "cancelled_reason", "updated_at"])
        submission.log_system_action(
            "booking_cancelled", actor=actor, slot_id=slot.id, reason=reason
        )
    return slots


@transaction.atomic
def transition_unverified_profile(
    profile: CrushProfile,
    *,
    target_status: str,
    transition_from: Iterable[str] = ("incomplete", "pending", "rejected"),
) -> bool:
    """Move an unverified profile without clobbering a concurrent verifier.

    Coach review forms can remain open while LuxID or an event scan verifies
    the same member. Rejection and revision decisions may update the profile
    only while it is still in an unverified state; once another path has
    committed ``verified``, the stale form records its review decision without
    silently de-verifying the member.
    """
    # `update()` skips `auto_now`. Stamp it, so a member the check-in undo
    # sends back to pending tops the "Recently updated" lists.
    now = timezone.now()
    review_reset = _photo_review_reset(target_status)
    transitioned = CrushProfile.objects.filter(
        pk=profile.pk,
        verification_status__in=tuple(transition_from),
    ).update(
        is_approved=False,
        approved_at=None,
        verification_method="",
        verification_status=target_status,
        photo_verification_key="",
        photo_verified_at=None,
        updated_at=now,
        **review_reset,
    )
    if not transitioned:
        return False

    from crush_lu.services.connect_verification import invalidate_video_admissions

    invalidate_video_admissions(profile.pk)
    if review_reset:
        _clear_reset_primary_photo_approval(profile)

    # Only once the CAS above won: a no-op transition means another path holds
    # the verification, and wiping the door's provenance would take evidence
    # away from a member somebody else just verified.
    _clear_door_photo_attestations(
        profile, revoke_coach_grant=target_status == "rejected"
    )

    profile.is_approved = False
    profile.approved_at = None
    profile.verification_method = ""
    profile.verification_status = target_status
    profile.photo_verification_key = ""
    profile.photo_verified_at = None
    profile.updated_at = now
    if review_reset:
        profile.refresh_from_db(fields=list(review_reset))
    return True


@transaction.atomic
def reject_door_verification(
    profile: CrushProfile,
    *,
    target_status: str = "rejected",
    revert_from: Iterable[str] = ("verified", "pending", "incomplete"),
) -> bool:
    """Explicitly reject or revoke verification for a profile (e.g. door photo mismatch).

    Atomically transitions the profile back to an unverified state (`is_approved=False`,
    `approved_at=None`, `verification_method=""`, `verification_status=target_status`).
    """
    review_reset = _photo_review_reset(target_status)
    updated = CrushProfile.objects.filter(
        pk=profile.pk,
        verification_status__in=tuple(revert_from),
    ).update(
        is_approved=False,
        approved_at=None,
        verification_method="",
        verification_status=target_status,
        photo_verification_key="",
        photo_verified_at=None,
        **review_reset,
    )
    if not updated:
        return False

    from crush_lu.services.connect_verification import invalidate_video_admissions

    invalidate_video_admissions(profile.pk)
    if review_reset:
        _clear_reset_primary_photo_approval(profile)

    # See `transition_unverified_profile`: only after the CAS won.
    _clear_door_photo_attestations(
        profile, revoke_coach_grant=target_status == "rejected"
    )

    profile.is_approved = False
    profile.approved_at = None
    profile.verification_method = ""
    profile.verification_status = target_status
    profile.photo_verification_key = ""
    profile.photo_verified_at = None
    if review_reset:
        profile.refresh_from_db(fields=list(review_reset))
    return True
