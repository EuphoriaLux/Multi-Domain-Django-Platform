"""Member-facing verification badges. These never grant access to a feature."""

from dataclasses import dataclass

from django.contrib.auth import get_user_model
from django.db.models import Exists, F, OuterRef, Prefetch, Q

from crush_lu.models import CrushProfile, EventRegistration


@dataclass(frozen=True)
class PublicVerification:
    kind: str = ""
    luxid: bool = False


def annotate_badges(queryset, user_id_field="pk"):
    """Read both facts in one query, also on lists of cards or requests."""
    user_id = OuterRef(user_id_field)
    native, oidc = CrushProfile.luxid_account_querysets(user_id)
    # A coach can verify a confirmed seat before the person actually checks in.
    # Require attendance too. Old scans may carry only the coach's photo check.
    # An assignment, self-scan or the original verification method is insufficient.
    attended = (
        EventRegistration.objects.filter(
            user_id=user_id, status="attended", event__is_cancelled=False
        )
        .filter(
            Q(checkin_scanned_by_coach__isnull=False)
            | ~Q(checkin_attested_photo_key="")
        )
        .exclude(checkin_scanned_by_coach__user_id=F("user_id"))
    )
    return queryset.annotate(
        _badge_met=Exists(attended),
        _badge_luxid=Exists(native) | Exists(oidc),
    )


def badge_prefetch(profile_path):
    """Batch evidence without replacing the user already loaded on a profile."""
    return Prefetch(
        f"{profile_path}__user",
        queryset=annotate_badges(get_user_model().objects.only("pk")),
        to_attr="_badge_evidence",
    )


def bind_badges(row, profile):
    """Use annotations from a card query that already selected the profile."""
    profile._badge_evidence = row


def public_verification(profile):
    from crush_lu.services.real_person_check import real_person_badge_visible

    if (
        not profile.user_id
        or not profile.is_active
        or not profile.is_approved
        or profile.verification_status != "verified"
        or profile.photo_review_status == "flagged_fake"
        or not profile.user.is_active
    ):
        return PublicVerification()

    evidence = getattr(profile, "_badge_evidence", None)
    if evidence is None:
        evidence = annotate_badges(get_user_model().objects.only("pk")).get(
            pk=profile.user_id
        )

    if evidence._badge_met:
        return PublicVerification("met", evidence._badge_luxid)
    # The existing badge covers an attested photo, then a valid Connect video
    # or voice check. Keep its visibility flags and photo-change downgrade.
    kind = profile.real_person_badge
    if (
        not kind
        and profile.verification_method == "coach_call"
        and real_person_badge_visible()
    ):
        kind = "voice"
    if not kind and evidence._badge_luxid:
        kind = "identity"
    return PublicVerification(kind, evidence._badge_luxid)
