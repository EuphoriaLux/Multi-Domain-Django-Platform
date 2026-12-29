"""Member-facing verification badges. These never grant access to a feature."""

from dataclasses import dataclass

from django.contrib.auth import get_user_model
from django.db.models import Exists, F, OuterRef, Prefetch, Q

from crush_lu.models import CrushProfile, EventRegistration
from crush_lu.request_memo import remember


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
        evidence = remember(
            ("badge_evidence", profile.user_id),
            lambda: annotate_badges(get_user_model().objects.only("pk")).get(
                pk=profile.user_id
            ),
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


# ---------------------------------------------------------------------------
# Private verification overview (the member's own Crush ID, coaches)
# ---------------------------------------------------------------------------
#
# The four checks below describe evidence. None of them grants anything:
# Connect Week, the catalogue and event tickets keep their own gates
# (connect_phase.cycle_access_open, services.crush_connect, the event views).

CHECK_KEYS = ("luxid", "voice", "video", "met")


def _qualifying_attendance(user_id):
    """Coach-confirmed attendance rows that award the gold badge, newest first.

    The same predicate as ``annotate_badges``: attended, event not cancelled,
    scanned by a coach other than the member, or an attested door photo
    (older scans). A booking, self-scan or coach assignment alone never counts.
    """
    return (
        EventRegistration.objects.filter(
            user_id=user_id, status="attended", event__is_cancelled=False
        )
        .filter(
            Q(checkin_scanned_by_coach__isnull=False)
            | ~Q(checkin_attested_photo_key="")
        )
        .exclude(checkin_scanned_by_coach__user_id=F("user_id"))
        .select_related("event", "checkin_scanned_by_coach__user")
        .order_by("-checked_in_at", "-pk")
    )


def met_in_person_evidence(profile):
    """The latest qualifying check-in, or ``None``. Private: owner and coaches.

    Never pass the result to a template another member can see: it names an
    event and a coach.
    """
    if profile is None or not profile.user_id:
        return None
    if public_verification(profile).kind != "met":
        return None
    return _qualifying_attendance(profile.user_id).first()


def _historical_call_submission(profile):
    """An approved review whose screening call a coach marked complete."""
    from crush_lu.models import ProfileSubmission

    return (
        ProfileSubmission.objects.filter(
            profile=profile, status="approved", review_call_completed=True
        )
        .select_related("coach__user")
        .order_by("-review_call_date", "-pk")
        .first()
    )


def _verified(profile):
    return bool(
        profile
        and profile.is_approved
        and profile.is_active
        and profile.verification_status == "verified"
        and profile.user.is_active
    )


_UNSET = object()


def verification_checks(profile, verification=None, call_submission=_UNSET):
    """The four independent checks, ``{key: bool}`` in display order.

    ``voice`` is any completed coach verification call. Its medium is often
    unknown (screening calls never recorded it), so the label stays
    "Coach verification call"; ``verification_details`` adds "by phone" only
    when a real-person check recorded it. ``video`` covers both the optional
    video badge and the Connect Week video verification; the details tell
    them apart. Phone confirmation by SMS is not a check here.

    ``call_submission`` lets a caller that already loaded the member's latest
    submission skip the lookup (pass ``None`` when it shows no completed call).
    """
    from crush_lu.services.connect_verification import has_valid_video_admission
    from crush_lu.services.real_person_check import granted_badge_medium

    if profile is None:
        return None
    if verification is None:
        verification = public_verification(profile)
    # A new photo can downgrade the public video badge to voice. Use the
    # recorded medium of the current grant, never that fallback as a phone call.
    medium = ""
    if granted_badge_medium(profile):
        medium = profile.connect_real_person_badge.medium
    verified = _verified(profile)
    voice = medium == "voice" or (
        verified
        and (
            profile.verification_method == "coach_call"
            or (
                _historical_call_submission(profile)
                if call_submission is _UNSET
                else call_submission
            )
            is not None
        )
    )
    return {
        "luxid": verification.luxid,
        "voice": voice,
        "video": medium == "video"
        or (verification.luxid and has_valid_video_admission(profile.user)),
        "met": verification.kind == "met",
    }


def _coach_name(coach):
    if coach is None:
        return ""
    user = coach.user
    return f"{user.first_name} {user.last_name}".strip() or user.username


def verification_details(profile, verification=None):
    """Rows for the coach overview and the member's own Crush ID.

    Each row: ``key``, ``complete``, ``label``, ``detail`` (how, in plain
    words), ``date`` and ``coach`` (display name) when recorded. Dates and
    coach names are private: render them only for the member or a coach.
    """
    from django.core.exceptions import ObjectDoesNotExist
    from django.utils.translation import gettext as _

    from crush_lu.services.connect_verification import valid_video_admissions
    from crush_lu.services.real_person_check import granted_badge_medium

    if profile is None:
        return []
    if verification is None:
        verification = public_verification(profile)
    checks = verification_checks(profile, verification)

    badge = None
    if granted_badge_medium(profile):
        try:
            badge = profile.connect_real_person_badge
        except ObjectDoesNotExist:
            badge = None

    rows = []

    # LuxID ----------------------------------------------------------------
    luxid_date = None
    if checks["luxid"]:
        native, oidc = CrushProfile.luxid_account_querysets(profile.user_id)
        account = native.order_by("date_joined").first()
        if account is None:
            token = oidc.select_related("account").first()
            account = token.account if token else None
        luxid_date = account.date_joined if account else None
    rows.append(
        {
            "key": "luxid",
            "complete": checks["luxid"],
            "label": _("LuxID identity verified"),
            "detail": _("Digital identity check, not an in-person meeting"),
            "date": luxid_date,
            "coach": "",
        }
    )

    # Coach verification call ------------------------------------------------
    call_date, call_coach, call_detail = None, "", ""
    if checks["voice"]:
        if badge is not None and badge.medium == "voice":
            call_date = badge.granted_at
            call_coach = _coach_name(badge.source_check.coach)
            call_detail = _("By phone")
        else:
            submission = _historical_call_submission(profile)
            if submission is not None:
                call_date = submission.review_call_date
                call_coach = _coach_name(submission.coach)
            elif profile.verification_method == "coach_call":
                call_date = profile.approved_at
            call_detail = _("Call medium not recorded")
    rows.append(
        {
            "key": "voice",
            "complete": checks["voice"],
            "label": _("Coach verification call"),
            "detail": call_detail,
            "date": call_date,
            "coach": call_coach,
        }
    )

    # Video ----------------------------------------------------------------
    video_date, video_coach, video_detail = None, "", ""
    admission = None
    if checks["video"]:
        admission = (
            valid_video_admissions()
            .filter(profile__user_id=profile.user_id)
            .select_related("coach__user")
            .order_by("-admission_granted_at")
            .first()
        )
        if admission is not None:
            video_date = admission.admission_granted_at
            video_coach = _coach_name(admission.coach)
            video_detail = _("Opens Connect Week")
        elif badge is not None and badge.medium == "video":
            video_date = badge.granted_at
            video_coach = _coach_name(badge.source_check.coach)
            video_detail = _("Optional video badge, does not open Connect Week")
    rows.append(
        {
            "key": "video",
            "complete": checks["video"],
            "label": _("Video verification"),
            "detail": video_detail,
            "date": video_date,
            "coach": video_coach,
            "connect_week": admission is not None,
        }
    )

    # Met in person ----------------------------------------------------------
    met_date, met_coach, met_event = None, "", None
    if checks["met"]:
        reg = _qualifying_attendance(profile.user_id).first()
        if reg is not None:
            met_date = reg.checked_in_at or reg.event.date_time
            met_coach = _coach_name(reg.checkin_scanned_by_coach)
            met_event = reg.event
    rows.append(
        {
            "key": "met",
            "complete": checks["met"],
            "label": _("Met in person at a Crush event"),
            "detail": (
                _("Coach-confirmed check-in")
                if checks["met"]
                else _("Needs a coach-confirmed check-in at an event")
            ),
            "date": met_date,
            "coach": met_coach,
            "event": met_event,
        }
    )
    return rows
