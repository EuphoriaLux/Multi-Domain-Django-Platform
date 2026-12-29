"""Help submitted ("pending") members finish verification.

A pending member has built and submitted a profile but is not verified yet.
They get verified with LuxID, on a call with a coach, or in person at an entry
event (an event with ``profile_requirement="completed"``). Prod data from 2026-11-19: of the
profiles created since June, 338 were still pending, none had linked LuxID
and one had ever attended an event. This module holds the pieces that turn
that dead end into a next step:

- ``upcoming_entry_events`` for the "get verified" page and the emails,
- the eligibility queries for the day 1 / 3 / 7 reminder emails
  (``v24h`` / ``v72h`` / ``v7d``) and the one-off catch-up for members who
  submitted before the reminders existed (``vlegacy``),
- ``send_verification_reminder``, which sends one of them and records it as a
  ``ProfileReminder`` row (unique per user and type, so nothing is sent twice),
- the two emails that answer an event instead of a timer:
  ``send_profile_ready`` (``ready``, right after the member submits) and
  ``send_missed_call`` (``missedcall``, when a coach logs that nobody picked
  up). Both are recorded the same way, so a member gets each one once.

``ready`` says everything the day 1 reminder would, so whoever got it starts
the reminders on day 3.

The reminders are driven by ``manage.py send_verification_reminders``.
"""

import logging

from django.conf import settings
from django.core.cache import cache
from django.db.models import Exists, F, OuterRef
from django.template.loader import render_to_string
from django.utils import timezone, translation
from django.utils.translation import gettext as _

logger = logging.getLogger(__name__)

SEQUENCE_TYPES = ("v24h", "v72h", "v7d")
LEGACY_TYPE = "vlegacy"
ALL_TYPES = SEQUENCE_TYPES + (LEGACY_TYPE,)
READY_TYPE = "ready"
MISSED_CALL_TYPE = "missedcall"

#: No reminder this soon after "we tried to call you".
MISSED_CALL_PAUSE = timezone.timedelta(hours=48)

# Same shape as PROFILE_REMINDER_TIMING: hours after submitted_for_verification_at.
# Windows are wider than a day so a missed daily run is retried, not dropped.
DEFAULT_TIMING = {
    "v24h": {"min_hours": 24, "max_hours": 120},
    "v72h": {"min_hours": 72, "max_hours": 192},
    "v7d": {"min_hours": 168, "max_hours": 336},
}

TEMPLATES = {
    "v24h": "crush_lu/emails/verification_reminder.html",
    "v72h": "crush_lu/emails/verification_reminder.html",
    "v7d": "crush_lu/emails/verification_reminder.html",
    "vlegacy": "crush_lu/emails/verification_reminder.html",
    READY_TYPE: "crush_lu/emails/profile_submission_confirmation.html",
    MISSED_CALL_TYPE: "crush_lu/emails/coach_call_missed.html",
}


def reminder_timing():
    return getattr(settings, "VERIFICATION_REMINDER_TIMING", DEFAULT_TIMING)


def upcoming_entry_events(limit=2, now=None):
    """Next public events a pending member can register for and get verified at."""
    from crush_lu.models import MeetupEvent

    now = now or timezone.now()
    return list(
        MeetupEvent.objects.filter(
            is_published=True,
            is_cancelled=False,
            is_private_invitation=False,
            profile_requirement="completed",
            date_time__gt=now,
            registration_deadline__gt=now,
        ).order_by("date_time", "id")[:limit]
    )


def _call_claims():
    """Open submissions that are only a coach's hold on a member.

    A coach who takes a member from the call queue owns a pending
    ``ProfileSubmission`` until the call is made. Whether that coach is still
    on the member (``verification_claim.live_claim_coach``) depends on their
    contact log and on call invitations, so it is decided at send time.
    """
    from crush_lu.models import ProfileSubmission

    return ProfileSubmission.objects.filter(
        status="pending",
        coach__isnull=False,
        is_paused=False,
        review_call_completed=False,
    )


def _coach_is_on(profile):
    """True while a coach holds this member for a verification call.

    Looks at the same row the member's status page shows
    (``ProfileSubmission.latest_for_profile``), so the page and the emails
    tell one story. A lookup error must not send.
    """
    from crush_lu.models import ProfileSubmission
    from crush_lu.services.verification_claim import live_claim_coach

    try:
        submission = ProfileSubmission.latest_for_profile(
            profile, select_related=("coach__user", "call_invite__slot")
        )
        return live_claim_coach(submission) is not None
    except Exception:  # noqa: BLE001
        logger.exception("Claim lookup failed for profile pk=%s", profile.pk)
        return True


def _base_pending_users():
    """Pending members we may contact about verification.

    Mirrors get_users_needing_reminder's contact rules (active user and
    profile, consent given, not banned) and leaves out members who already
    linked LuxID (their profile verifies on its own) or whose verification is
    with a coach (an open ProfileSubmission: a call they asked for, a review
    in revision or recontact, a call that took place).

    A submission that is only a coach's hold from the call queue does not
    count here. The member never asked for it, and it used to silence these
    emails for good, also long after the coach had moved on. Those members
    are left out at send time, and only while the coach really is on them
    (``_coach_is_on``).
    """
    from allauth.socialaccount.models import SocialAccount

    from crush_lu.models import ProfileSubmission
    from django.contrib.auth.models import User

    open_submission = (
        ProfileSubmission.objects.filter(profile__user=OuterRef("pk"))
        .exclude(status__in=("expired", "rejected"))
        .exclude(pk__in=_call_claims().values("pk"))
    )
    # The dedicated provider is cheap to exclude here; a LuxID linked through
    # the generic openid_connect app is caught at send time (_has_luxid).
    luxid_account = SocialAccount.objects.filter(user=OuterRef("pk"), provider="luxid")
    return (
        User.objects.filter(
            is_active=True,
            crushprofile__is_active=True,
            crushprofile__verification_status="pending",
            data_consent__crushlu_consent_given=True,
        )
        .exclude(data_consent__crushlu_banned=True)
        .exclude(Exists(open_submission))
        .exclude(Exists(luxid_account))
    )


def _has_luxid(user):
    try:
        return bool(user.crushprofile.has_luxid_connected)
    except Exception:  # noqa: BLE001 - a lookup error must not send
        logger.exception("LuxID lookup failed for user pk=%s", user.pk)
        return True


def get_users_needing_verification_reminder(reminder_type, now=None):
    """Users due the given sequence reminder (v24h / v72h / v7d)."""
    from django.contrib.auth.models import User

    from crush_lu.models import ProfileReminder

    timing = reminder_timing()
    if reminder_type not in SEQUENCE_TYPES or reminder_type not in timing:
        logger.error("Unknown verification reminder type: %s", reminder_type)
        return User.objects.none()

    now = now or timezone.now()
    window = timing[reminder_type]
    users = (
        _base_pending_users()
        .filter(
            crushprofile__submitted_for_verification_at__gte=now
            - timezone.timedelta(hours=window["max_hours"]),
            crushprofile__submitted_for_verification_at__lte=now
            - timezone.timedelta(hours=window["min_hours"]),
        )
        .exclude(profile_reminders__reminder_type=reminder_type)
        .exclude(profile_reminders__reminder_type=LEGACY_TYPE)
        .exclude(
            pk__in=ProfileReminder.objects.filter(
                reminder_type=MISSED_CALL_TYPE, sent_at__gt=now - MISSED_CALL_PAUSE
            ).values("user_id")
        )
    )
    if reminder_type == "v24h":
        # They read the same thing when they submitted.
        users = users.exclude(profile_reminders__reminder_type=READY_TYPE)

    # Later stages need the previous one, sent at least the planned gap ago,
    # so a member caught up late still gets them spaced out, not on three
    # consecutive days.
    prior = {"v72h": ("v24h", READY_TYPE), "v7d": ("v72h",)}.get(reminder_type)
    if prior:
        gap = window["min_hours"] - timing[prior[0]]["min_hours"]
        users = users.filter(
            profile_reminders__reminder_type__in=prior,
            profile_reminders__sent_at__lte=now - timezone.timedelta(hours=gap),
        )

    return (
        users.annotate(_submitted=F("crushprofile__submitted_for_verification_at"))
        .distinct()
        .order_by("_submitted", "pk")
    )


def get_legacy_pending_users():
    """Pending members who submitted before the reminders existed.

    They have no submitted_for_verification_at, so the day 1/3/7 sequence
    never picks them up. They get one catch-up email (``vlegacy``), sent only
    by an explicit ``send_verification_reminders --legacy`` run.
    """
    return (
        _base_pending_users()
        .filter(crushprofile__submitted_for_verification_at__isnull=True)
        .exclude(profile_reminders__reminder_type__in=ALL_TYPES)
        .distinct()
        .order_by("crushprofile__created_at", "pk")
    )


def _subject(reminder_type, context):
    call_expected = context["coach_call_expected"]
    return {
        READY_TYPE: (
            _("Your profile is ready. A coach will call you.")
            if call_expected
            else _("Your profile is ready. One step left.")
        ),
        MISSED_CALL_TYPE: _("We tried to call you"),
        "v24h": _("One last step: get verified on Crush.lu"),
        "v72h": _("Your Crush.lu profile is ready — it just needs verifying"),
        "v7d": _("Still not verified? Here's the quickest way"),
        "vlegacy": _("Your Crush.lu profile is waiting to be verified"),
    }[reminder_type]


def _phone_hint(number):
    """``+352 ••• 003``: enough to recognise the own number in an email."""
    number = (number or "").strip()
    return f"{number[:4]} ••• {number[-3:]}" if len(number) > 7 else ""


def entry_events_context(lang):
    """The next entry events as the emails list them, with links in ``lang``."""
    from crush_lu.utils.i18n import build_absolute_url

    with translation.override(lang):
        return [
            {
                "title": event.title,
                "date_time": event.date_time,
                "location": getattr(event, "location", ""),
                "url": build_absolute_url(
                    "crush_lu:event_detail", lang=lang, kwargs={"event_id": event.id}
                ),
            }
            for event in upcoming_entry_events()
        ]


def build_context(user, profile, lang):
    from crush_lu.email_helpers import get_social_links, normalize_greeting_name
    from crush_lu.models import EmailPreference
    from crush_lu.services.coach_call_expectation import coach_call_expected
    from crush_lu.services.verification_call_request import can_request_coach_call
    from crush_lu.utils.i18n import build_absolute_url

    email_prefs = EmailPreference.get_or_create_for_user(user)
    call_expected = coach_call_expected(profile)
    return {
        "user": user,
        "greeting_name": normalize_greeting_name(user.first_name),
        "verify_url": build_absolute_url("crush_lu:profile_submitted", lang=lang),
        # Smart resume: opens the step the member is on.
        "continue_url": build_absolute_url("crush_lu:onboarding_entry", lang=lang),
        "profile_submitted": profile.verification_status == "pending",
        "phone_hint": _phone_hint(profile.phone_number),
        "entry_events": entry_events_context(lang),
        # A coach will call this member anyway: the email says so first.
        "coach_call_expected": call_expected,
        # The "talk to a Coach" path, only while coach-call requests are on,
        # and pointless next to "a coach will call you".
        "coach_call_available": not call_expected and can_request_coach_call(profile),
        "entry_events_url": build_absolute_url("crush_lu:event_list", lang=lang)
        + "?entry=1",
        "unsubscribe_url": build_absolute_url(
            "crush_lu:email_unsubscribe",
            lang=lang,
            kwargs={"token": email_prefs.unsubscribe_token},
        ),
        "home_url": build_absolute_url("crush_lu:home", lang=lang),
        "about_url": build_absolute_url("crush_lu:about", lang=lang),
        "events_url": build_absolute_url("crush_lu:event_list", lang=lang),
        "settings_url": build_absolute_url("crush_lu:edit_profile", lang=lang)
        + "?section=account&sub=notifications",
        "social_links": get_social_links(),
    }


def send_verification_reminder(user, reminder_type):
    """Send one verification reminder email and record it. Returns True if sent."""
    from crush_lu.models import CrushProfile

    if reminder_type not in ALL_TYPES:
        logger.error("Unknown verification reminder type: %s", reminder_type)
        return False
    try:
        profile = user.crushprofile
    except CrushProfile.DoesNotExist:
        return False
    # Re-check at send time: the member may have verified since the query ran.
    if profile.verification_status != "pending" or _has_luxid(user):
        return False
    # A coach took this member from the call queue and is still on them.
    if _coach_is_on(profile):
        return False
    return _deliver(user, profile, reminder_type)


def send_profile_ready(user):
    """Tell a member who just submitted what happens next. True if sent.

    Not for a member with LuxID (the next page verifies them and they get the
    "you're verified" email) nor one whose profile goes back to a coach's
    review. Never raises: submitting must not fail on an email.
    """
    try:
        user = _base_pending_users().filter(pk=user.pk).first()
        if user is None or _has_luxid(user):
            return False
        return _deliver(user, user.crushprofile, READY_TYPE)
    except Exception:  # noqa: BLE001
        logger.exception("Profile-ready email failed")
        return False


def send_missed_call(profile):
    """Tell a member that a coach called and got no answer. True if sent.

    Coaches call from numbers the member does not know, so without this email
    a missed call looks like any other unknown number. Sent once; the caller
    has logged the attempt. Never raises: logging a call must not fail on it.
    """
    from crush_lu.services.coach_call_expectation import callable_members
    from crush_lu.services.profile_verification import (
        coach_visible_unverified_profiles,
    )

    try:
        profile = (
            callable_members(coach_visible_unverified_profiles())
            .select_related("user")
            .filter(pk=profile.pk)
            .first()
        )
        if profile is None or _has_luxid(profile.user):
            return False
        return _deliver(profile.user, profile, MISSED_CALL_TYPE)
    except Exception:  # noqa: BLE001
        logger.exception("Missed-call email failed")
        return False


def _deliver(user, profile, reminder_type):
    """Send one email of this module at most once and record it."""
    from azureproject.email_utils import html_to_plain_text, send_domain_email
    from crush_lu.email_helpers import can_send_email
    from crush_lu.models import ProfileReminder

    if not can_send_email(user, "profile_updates"):
        return False
    if ProfileReminder.objects.filter(user=user, reminder_type=reminder_type).exists():
        return False

    claim_key = f"verification_reminder_claim:{user.pk}:{reminder_type}"
    claim = cache.add(claim_key, "1", 300)
    if claim is False:
        return False
    claim_held = claim is True

    lang = getattr(profile, "preferred_language", "en") or "en"
    try:
        context = build_context(user, profile, lang)
        context["reminder_type"] = reminder_type
        with translation.override(lang):
            subject = _subject(reminder_type, context)
            html_message = render_to_string(TEMPLATES[reminder_type], context)
            plain_message = html_to_plain_text(html_message)
        sent = send_domain_email(
            subject=subject,
            message=plain_message,
            html_message=html_message,
            recipient_list=[user.email],
            request=None,
            domain="crush.lu",
            fail_silently=False,
        )
    except Exception:  # noqa: BLE001 - one failure must not stop the sweep
        logger.exception(
            "Failed to send %s verification email to user pk=%s",
            reminder_type,
            user.pk,
        )
        sent = 0

    if sent:
        ProfileReminder.objects.get_or_create(user=user, reminder_type=reminder_type)
        logger.info(
            "Sent %s verification email to user pk=%s (lang=%s)",
            reminder_type,
            user.pk,
            lang,
        )
    if claim_held:
        cache.delete(claim_key)
    return bool(sent)
