# crush_lu/tasks.py
"""
Django 6.0 Background Tasks for Crush.lu.

Wraps email-sending and notification functions as background tasks using
Django's native @task decorator. Tasks are enqueued from views/signals and
executed by the configured backend (ImmediateBackend for dev, DatabaseBackend
for production).

IMPORTANT: Task functions must accept only serializable arguments (no request
objects). Use user_id + host instead of request for domain detection.

Usage in views:
    from crush_lu.tasks import send_welcome_email_task
    send_welcome_email_task.enqueue(user_id=user.id, host=request.get_host())

See: https://docs.djangoproject.com/en/6.0/topics/tasks/
"""

import logging

from django.tasks import task

logger = logging.getLogger(__name__)


def _build_fake_request(host, is_secure=True):
    """
    Build a minimal request-like object for email URL generation.

    Background tasks don't have access to the HTTP request, so we create
    a lightweight stand-in with just the attributes email helpers need:
    - get_host() -> domain string
    - is_secure() -> bool for https://
    """

    class FakeRequest:
        def __init__(self, host, secure):
            self._host = host
            self._secure = secure
            self.META = {"HTTP_HOST": host, "SERVER_PORT": "443" if secure else "80"}

        def get_host(self):
            return self._host

        def is_secure(self):
            return self._secure

        def get_port(self):
            return "443" if self._secure else "80"

    return FakeRequest(host, is_secure)


@task(priority=10)
def send_welcome_email_task(user_id, host, is_secure=True):
    """Send welcome email as a background task."""
    from django.contrib.auth import get_user_model
    from .email_helpers import send_welcome_email

    User = get_user_model()
    try:
        user = User.objects.get(pk=user_id)
        request = _build_fake_request(host, is_secure)
        send_welcome_email(user, request)
        logger.info(f"[TASK] Welcome email sent to user {user_id}")
    except User.DoesNotExist:
        logger.warning(f"[TASK] User {user_id} not found for welcome email")
    except Exception as e:
        logger.error(f"[TASK] Failed to send welcome email to user {user_id}: {e}")


@task(priority=10)
def send_profile_submission_email_task(user_id, host, is_secure=True):
    """Send profile submission confirmation as a background task."""
    from django.contrib.auth import get_user_model
    from .email_helpers import send_profile_submission_confirmation

    User = get_user_model()
    try:
        user = User.objects.get(pk=user_id)
        request = _build_fake_request(host, is_secure)
        send_profile_submission_confirmation(user, request)
        logger.info(f"[TASK] Profile submission email sent to user {user_id}")
    except User.DoesNotExist:
        logger.warning(f"[TASK] User {user_id} not found for submission email")
    except Exception as e:
        logger.error(f"[TASK] Failed to send submission email to user {user_id}: {e}")


@task(priority=5)
def send_event_registration_email_task(registration_id, host, is_secure=True):
    """Send event registration confirmation as a background task."""
    from .models import EventRegistration
    from .email_helpers import send_event_registration_confirmation

    try:
        registration = EventRegistration.objects.select_related("user", "event").get(
            pk=registration_id
        )
        request = _build_fake_request(host, is_secure)
        send_event_registration_confirmation(registration, request)
        logger.info(
            f"[TASK] Registration email sent for registration {registration_id}"
        )
    except EventRegistration.DoesNotExist:
        logger.warning(f"[TASK] Registration {registration_id} not found for email")
    except Exception as e:
        logger.error(f"[TASK] Failed to send registration email {registration_id}: {e}")


@task(priority=8)
def send_connection_notification_task(
    recipient_id, connection_id, requester_id, host, is_secure=True
):
    """Send new connection request notification as a background task."""
    from django.contrib.auth import get_user_model
    from .models import EventConnection
    from .email_helpers import send_new_connection_request_notification

    User = get_user_model()
    try:
        recipient = User.objects.get(pk=recipient_id)
        connection = EventConnection.objects.get(pk=connection_id)
        requester = User.objects.get(pk=requester_id)
        request = _build_fake_request(host, is_secure)
        send_new_connection_request_notification(
            recipient, connection, requester, request
        )
        logger.info(f"[TASK] Connection notification sent to user {recipient_id}")
    except (User.DoesNotExist, EventConnection.DoesNotExist) as e:
        logger.warning(f"[TASK] Object not found for connection notification: {e}")
    except Exception as e:
        logger.error(
            f"[TASK] Failed to send connection notification to {recipient_id}: {e}"
        )


@task(priority=3)
def send_profile_reminder_task(user_id, reminder_type, host, is_secure=True):
    """Send profile completion reminder as a background task."""
    from django.contrib.auth import get_user_model
    from .email_helpers import send_profile_incomplete_reminder

    User = get_user_model()
    try:
        user = User.objects.get(pk=user_id)
        request = _build_fake_request(host, is_secure)
        send_profile_incomplete_reminder(user, reminder_type, request)
        logger.info(f"[TASK] Profile reminder ({reminder_type}) sent to user {user_id}")
    except User.DoesNotExist:
        logger.warning(f"[TASK] User {user_id} not found for profile reminder")
    except Exception as e:
        logger.error(f"[TASK] Failed to send profile reminder to user {user_id}: {e}")


@task(priority=5)
def send_coach_push_notification_task(coach_user_id, title, body, url=None):
    """Send push notification to a coach as a background task."""
    from .coach_notifications import _send_push_to_coach

    try:
        _send_push_to_coach(coach_user_id, title, body, url)
        logger.info(f"[TASK] Push notification sent to coach {coach_user_id}")
    except Exception as e:
        logger.error(f"[TASK] Failed to send push to coach {coach_user_id}: {e}")


# --------------------------------------------------------------------------
# Pre-screening questionnaire tasks (Phase 5)
# --------------------------------------------------------------------------


@task(priority=5)
def send_pre_screening_invite_task(submission_id, host, is_secure=True, reminder=False):
    """Send the pre-screening invite or reminder email for one submission."""
    from .models import ProfileSubmission
    from .pre_screening_notifications import send_pre_screening_invite_email

    try:
        submission = ProfileSubmission.objects.select_related("profile__user").get(
            pk=submission_id
        )
    except ProfileSubmission.DoesNotExist:
        logger.warning(
            f"[TASK] ProfileSubmission {submission_id} not found for pre-screening invite"
        )
        return
    request = _build_fake_request(host, is_secure)
    try:
        send_pre_screening_invite_email(submission, reminder=reminder, request=request)
    except Exception as e:
        logger.error(
            f"[TASK] Failed to send pre-screening {'reminder' if reminder else 'invite'} "
            f"for submission {submission_id}: {e}"
        )


@task(priority=7)
def send_pre_screening_user_push_task(submission_id):
    """Push nudge to the user to fill in pre-screening."""
    from .models import ProfileSubmission
    from .pre_screening_notifications import send_pre_screening_user_push

    try:
        submission = ProfileSubmission.objects.select_related("profile__user").get(
            pk=submission_id
        )
    except ProfileSubmission.DoesNotExist:
        return
    try:
        send_pre_screening_user_push(submission)
    except Exception as e:
        logger.error(
            f"[TASK] Failed to send pre-screening user push for {submission_id}: {e}"
        )


SLA_EMAIL_SENT = "sent"
SLA_EMAIL_SKIPPED = "skipped"
SLA_EMAIL_FAILED = "failed"
# The submission moved on (approved, rejected, call done, paused) after the offer
# was claimed: the link would 404, so nothing is sent and the caller clears it.
SLA_EMAIL_STALE = "stale"
# The transport failed AFTER the request may have reached Graph (read timeout,
# connection reset). The mail may well be delivered, so the booking token it
# carries must not be cleared; a later lease retry re-sends the SAME token.
SLA_EMAIL_AMBIGUOUS = "ambiguous"


def _is_outcome_ambiguous(exc):
    """True when ``exc`` may have happened after Graph accepted the message.

    Read timeouts, dropped/reset connections and truncated responses leave the
    outcome unknown. HTTP error statuses, validation errors, token failures and
    connect timeouts (nothing was sent) are definite failures. Token fetches
    that fail on the network also land here; the cost is only a lease-delayed
    retry with the same token.
    """
    import requests

    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(
            exc,
            (requests.exceptions.ReadTimeout, requests.exceptions.ChunkedEncodingError),
        ):
            return True
        if isinstance(exc, requests.exceptions.ConnectionError) and not isinstance(
            exc, requests.exceptions.ConnectTimeout
        ):
            return True
        if isinstance(
            exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)
        ):
            return True
        exc = exc.__cause__ or exc.__context__
    return False


def _is_email_suppressed(email):
    from django.db.utils import OperationalError, ProgrammingError

    from .models import EmailSuppression

    normalized = (email or "").strip().lower()
    if not normalized:
        return True
    try:
        return EmailSuppression.objects.filter(
            email=normalized, is_active=True
        ).exists()
    except (OperationalError, ProgrammingError):
        # Same fail-open stance as send_domain_email's own filter.
        return False


def deliver_sla_fallback_email(submission_id, host, is_secure=True):
    """Build and send the self-booking email; report what actually happened.

    Returns one of:

    * ``SLA_EMAIL_SENT`` -- the mail backend accepted at least one message;
    * ``SLA_EMAIL_SKIPPED`` -- nothing to send by design (submission gone,
      member unsubscribed, address on the hard-bounce suppression list, no
      booking token). Retrying cannot change this;
    * ``SLA_EMAIL_STALE`` -- the submission is no longer bookable (same
      predicate as the booking page); nothing is sent and the caller clears the
      offer without retrying;
    * ``SLA_EMAIL_AMBIGUOUS`` -- the transport failed after Graph may have
      accepted the message; the token is kept and the lease retry reuses it
      (a duplicate email with the same working link is accepted);
    * ``SLA_EMAIL_FAILED`` -- the send raised or was suppressed (returned 0).
      The caller should undo the offer so the next sweep retries.

    Never raises: callers that sit under row locks or in a request must not be
    broken by a mail outage.
    """
    from django.template.loader import render_to_string
    from django.urls import reverse
    from django.utils import translation
    from django.utils.translation import gettext as _

    from azureproject.email_utils import html_to_plain_text

    from .models import ProfileSubmission
    from .email_helpers import (
        can_send_email,
        get_email_context_with_unsubscribe,
        get_user_preferred_language,
        send_domain_email,
    )

    try:
        submission = ProfileSubmission.objects.select_related(
            "coach__user", "profile__user"
        ).get(pk=submission_id)
    except ProfileSubmission.DoesNotExist:
        logger.warning(
            f"[TASK] Submission {submission_id} not found for SLA fallback email"
        )
        return SLA_EMAIL_SKIPPED

    if not submission.is_self_booking_open():
        logger.info(
            f"[TASK] Not sending SLA fallback email for submission "
            f"{submission_id}: no longer bookable"
        )
        return SLA_EMAIL_STALE

    user = submission.profile.user
    if not can_send_email(user, "profile_updates"):
        logger.info(
            f"[TASK] Skipping SLA fallback email for submission {submission_id} "
            "(unsubscribed)"
        )
        return SLA_EMAIL_SKIPPED

    if not submission.booking_token:
        logger.warning(
            f"[TASK] Submission {submission_id} has no booking_token; skipping email"
        )
        return SLA_EMAIL_SKIPPED

    # send_domain_email silently drops actively suppressed (hard-bounced)
    # addresses and returns 0, which is indistinguishable from an outage. A
    # suppressed address never becomes deliverable on its own, so treat it as
    # terminal like an unsubscribe rather than retrying it every sweep.
    if _is_email_suppressed(user.email):
        logger.info(
            f"[TASK] Skipping SLA fallback email for submission {submission_id} "
            "(address suppressed)"
        )
        return SLA_EMAIL_SKIPPED

    try:
        fake_request = _build_fake_request(host, is_secure)
        lang = get_user_preferred_language(
            user=user, request=fake_request, default="en"
        )

        with translation.override(lang):
            booking_path = reverse(
                "crush_lu:book_screening",
                kwargs={"booking_token": submission.booking_token},
            )
        scheme = "https" if is_secure else "http"
        booking_url = f"{scheme}://{host}{booking_path}"

        context = get_email_context_with_unsubscribe(
            user,
            fake_request,
            booking_url=booking_url,
            coach=submission.coach,
            submission=submission,
        )

        with translation.override(lang):
            subject = _("Book your Crush.lu screening call")
            html_message = render_to_string(
                "crush_lu/emails/screening_fallback_offered.html", context
            )
            plain_message = html_to_plain_text(
                render_to_string(
                    "crush_lu/emails/screening_fallback_offered.txt", context
                )
            )

        sent = send_domain_email(
            subject=subject,
            message=plain_message,
            html_message=html_message,
            recipient_list=[user.email],
            request=fake_request,
            fail_silently=False,
        )
    except Exception as e:  # noqa: BLE001
        if _is_outcome_ambiguous(e):
            logger.warning(
                f"[TASK] SLA fallback email for submission {submission_id} has an "
                f"unknown outcome ({type(e).__name__}); keeping its booking token"
            )
            return SLA_EMAIL_AMBIGUOUS
        logger.error(
            f"[TASK] Failed SLA fallback email for submission {submission_id}: "
            f"{type(e).__name__}"
        )
        return SLA_EMAIL_FAILED

    if not sent:
        logger.warning(
            f"[TASK] SLA fallback email for submission {submission_id} was "
            "suppressed or not accepted by the mail backend"
        )
        return SLA_EMAIL_FAILED
    logger.info(f"[TASK] SLA fallback email sent for submission {submission_id}")
    return SLA_EMAIL_SENT


@task(priority=5)
def send_sla_fallback_email_task(submission_id, host, is_secure=True):
    """Email the user their self-booking link after SLA breach (Phase 3).

    Thin wrapper over :func:`deliver_sla_fallback_email` for callers that only
    want fire-and-forget. The SLA sweep, ``sla_tick`` and the coach-initiated
    offer call the helper directly, because they must know whether the mail
    went out and undo the offer when it did not.
    """
    deliver_sla_fallback_email(submission_id, host, is_secure)


@task(priority=0)
def sync_event_to_echo_task(event_id):
    """Push one event's state to echo.lu in the background.

    Runs at the lowest priority on purpose: a national events listing being a
    few minutes stale is harmless, while an echo.lu outage must never delay a
    ticket email or a push notification queued behind it.

    "Background" is aspirational in production, which is why the client below
    is a deliberately impatient one. DJANGO_TASKS_BACKEND is unset there, so
    TASKS falls back to ImmediateBackend and `.enqueue()` runs this inline in
    the request that saved the event. At the default 20s timeout with three
    retries that is over a minute of held admin save against an unreachable
    echo.lu; at ECHO_LU_SIGNAL_TIMEOUT_SECONDS with retries off it is seconds,
    and anything dropped is picked up by the hourly sweep — which is the same
    bargain PASSKIT_BULK_PUSH_BUDGET_SECONDS strikes for Wallet pushes.

    Swallows API errors after logging them. The caller is a post_save signal on
    the admin's save path — raising here would surface an echo.lu outage as a
    failed event edit, and the failure is already recorded on the
    EchoExperienceSync row and retried by the hourly `sync_events_to_echo`
    sweep.
    """
    from django.conf import settings

    from .models import MeetupEvent
    from .services import echo_lu

    if not echo_lu.is_sync_enabled():
        return

    try:
        event = MeetupEvent.objects.select_related("echo_sync").get(pk=event_id)
    except MeetupEvent.DoesNotExist:
        # Deleted between enqueue and execution. The listing goes with it: the
        # sync row cascades, so there is nothing left to reconcile from here —
        # see ai-memory-hub/runbooks/crush-echo-lu-sync.md on deleting events.
        logger.info(f"[TASK] Event {event_id} gone before echo.lu sync; skipping")
        return

    client = echo_lu.EchoLuClient(
        timeout=getattr(settings, "ECHO_LU_SIGNAL_TIMEOUT_SECONDS", 5),
        max_retries=0,
    )
    try:
        outcome = echo_lu.sync_event(event, client=client)
        logger.info(f"[TASK] echo.lu sync for event {event_id}: {outcome}")
    except echo_lu.EchoLuError as e:
        logger.error(f"[TASK] echo.lu sync failed for event {event_id}: {e}")


@task(priority=0)
def sync_eventbrite_listing_task(event_id):
    """Open or close the Eventbrite listing linked to one event.

    Lowest priority for the same reason as ``sync_event_to_echo_task``: a
    mirror listing a few minutes stale is harmless. In production tasks run
    inline (ImmediateBackend), so ``eventbrite.sync_event`` uses the short
    ``EVENTBRITE_SIGNAL_TIMEOUT_SECONDS``, makes no API call unless the sale
    state flips, and never raises; the hourly ``sync_eventbrite_listings``
    sweep retries anything it could not finish.
    """
    from .services import eventbrite

    outcome = eventbrite.sync_event(event_id)
    if outcome and outcome[0] != "unchanged":
        logger.info(f"[TASK] Eventbrite sync for event {event_id}: {outcome}")
