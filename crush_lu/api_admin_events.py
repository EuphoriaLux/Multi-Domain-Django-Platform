"""
Admin API endpoints for the event email lifecycle.

Invoked by the ``EventReminders``, ``EventRecaps`` and ``EventFeedback`` Azure
Function timer triggers in ``azure-functions/hybrid-maintenance/``. Mirrors the
thin wrapper pattern in ``api_admin_metrics``:

- Requires a Bearer token matching ``settings.ADMIN_API_KEY`` (shared helper in
  ``crush_lu.api_admin_auth``).
- Lives outside ``i18n_patterns`` so the Function can hit stable
  ``/api/admin/event-*/`` paths with no language prefix.
- Delegates to the management commands so all logic stays in one place and
  remains runnable from a dev shell.

Until this module existed the three ``send_event_*`` commands had **no**
scheduler at all — not a Function timer, not a GitHub cron, not an endpoint —
so an event's reminder, recap and feedback emails only ever went out if someone
typed the command by hand. The 2026-07-29 event shipped with no reminder and a
recap that was sent manually 20 hours after it ended.
"""

from __future__ import annotations

import logging
from io import StringIO

from django.core.management import CommandError, call_command
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from crush_lu.api_admin_auth import (
    authenticate_admin_request as _authenticate_admin_request,
)
from crush_lu.api_admin_auth import unauthorized as _unauthorized

logger = logging.getLogger(__name__)

# Enough for a sweep's per-item report; the tail is kept because the summary
# that says what failed is printed last.
_OUTPUT_LOG_CHARS = 4000


def _log_output(label: str, buffer: StringIO) -> None:
    """Log what a failed command printed before it failed.

    The commands report which item failed, and why, on stdout — and that was
    discarded with the buffer, so a failing sweep left nothing in App Insights
    but a bare "Command error" (the echo.lu sweep did so 400+ times without
    once naming an event). A line of its own rather than part of the exception
    message, so that message stays one stable string to group on.
    """
    output = buffer.getvalue().strip()
    if output:
        # Rendered here, not passed as a %s argument. Until 2026-10 the
        # production PIIMaskingFilter masked any *argument* containing "@" as
        # though the whole of it were one email address, which collapsed the
        # entire report the moment an event title or error body held an "@".
        # It now masks only real addresses, in the message and arguments alike.
        logger.error(
            f"[{label}] command output before the error:\n"
            f"{output[-_OUTPUT_LOG_CHARS:]}"
        )


def _run(request, label: str, command: str, **command_kwargs) -> JsonResponse:
    """Authenticate, run ``command``, and answer 202 — the shared body.

    The three endpoints below differ only in which command they call, so the
    boilerplate (auth, output capture, error mapping, log line) lives here.
    Exceptions are never echoed to the caller — they can carry internal paths —
    but the full stack is captured via ``logger.exception``.
    """
    if not _authenticate_admin_request(request):
        return _unauthorized(request)

    started = timezone.now()
    buffer = StringIO()
    try:
        call_command(command, stdout=buffer, stderr=buffer, **command_kwargs)
    except CommandError:
        _log_output(label, buffer)
        logger.exception("[%s] Command error", label)
        return JsonResponse({"error": "command_error"}, status=500)
    except Exception:  # noqa: BLE001
        _log_output(label, buffer)
        logger.exception("[%s] Unhandled error", label)
        return JsonResponse({"error": "internal_error"}, status=500)

    logger.info("[%s] completed: %s", label, buffer.getvalue().strip())
    return JsonResponse(
        {"status": "ok", "timestamp": started.isoformat()},
        status=202,
    )


@csrf_exempt
@require_http_methods(["POST"])
def event_reminders_sweep(request):
    """POST /api/admin/event-reminders/

    Send the day-before reminder to confirmed registrants. Idempotent per
    registration (the command tracks what it has already sent), so a retried
    Function invocation never double-mails. Invoked daily by the
    ``EventReminders`` Azure Function timer.
    """
    return _run(request, "event_reminders", "send_event_reminders")


@csrf_exempt
@require_http_methods(["POST"])
def event_recaps_sweep(request):
    """POST /api/admin/event-recaps/

    Send the 24h post-event recap to attendees. Idempotent via
    ``EventRegistration.recap_sent_at``.

    Invoked **hourly**, deliberately. The command only targets events whose
    ``end_time`` falls between ``now - lookback_hours`` (36h) and
    ``now - min_hours_after_end`` (24h) — a 12-hour window. A daily timer can
    drift far enough into that window to miss an event entirely depending on
    what time it ended; an hourly one fires within an hour of the event
    becoming eligible and the idempotency flag absorbs the extra runs.

    Second pass: the one reminder for a Connect Week request close to expiry
    (``send_connect_request_reminders``). It rides this timer because it is
    the hourly, all-day one, and a new Function timer would redeploy the
    Function App on merge. The pass is isolated: its failure is logged and
    never changes the recaps answer.

    Third pass, same reasoning: ``close_finished_waitlists`` moves waitlist
    spots (and open curated applications) on events that ended in the last
    14 days to ``waitlist_closed`` / ``not_selected``. Silent, no emails.
    """
    if not _authenticate_admin_request(request):
        return _unauthorized(request)
    response = _run(request, "event_recaps", "send_event_recaps")
    _run_second_pass("connect_request_reminders", "send_connect_request_reminders")
    _run_second_pass("close_finished_waitlists", "close_finished_waitlists")
    return response


def _run_second_pass(label: str, command: str) -> None:
    """Run ``command`` after an endpoint's own; log the outcome, never raise."""
    buffer = StringIO()
    try:
        call_command(command, stdout=buffer, stderr=buffer)
    except Exception:  # noqa: BLE001 - must not fail the endpoint's first pass
        _log_output(label, buffer)
        logger.exception("[%s] Unhandled error", label)
        return
    logger.info("[%s] completed: %s", label, buffer.getvalue().strip())


@csrf_exempt
@require_http_methods(["POST"])
def event_feedback_sweep(request):
    """POST /api/admin/event-feedback/

    Send the post-event feedback survey to attendees. Idempotent via
    ``EventRegistration.feedback_request_sent_at``. Invoked daily by the
    ``EventFeedback`` Azure Function timer — its 48h lookback is wide enough
    that a daily cadence cannot miss an event.
    """
    return _run(request, "event_feedback", "send_event_feedback_requests")


@csrf_exempt
@require_http_methods(["POST"])
def echo_lu_sync_sweep(request):
    """POST /api/admin/echo-sync/

    Reconcile published events with echo.lu, Luxembourg's national events
    portal. Invoked hourly by the ``EchoLuSync`` Azure Function timer.

    A sweep is needed even though a post_save receiver already mirrors most
    edits live, because three transitions reach echo.lu no other way:

    - an event simply *ending* — nothing saves the row when it does, so the
      finished listing would sit on the portal until someone touched it;
    - a failed write — the receiver's task swallows API errors (an echo.lu
      outage must not fail an event edit), and this is what retries them;
    - anything changed by a path that bypasses signals, chiefly the admin's
      bulk actions, which use ``queryset.update()``.

    Idempotent: the service fingerprints each payload and skips events whose
    listing already matches, so the hourly cadence costs one hash per event
    and no API calls in the steady state.
    """
    return _run(request, "echo_lu_sync", "sync_events_to_echo")


@csrf_exempt
@require_http_methods(["POST"])
def gbp_sync_sweep(request):
    """POST /api/admin/gbp-sync/

    Mirror upcoming public events as Google Business Profile event posts, and
    delete the post of an event that was cancelled, unpublished or made
    private. Invoked hourly by the ``GbpSync`` Azure Function timer.

    Answers 202 with "GBP sync disabled: …" in the log until the integration
    is switched on (flag, production-only location, OAuth token), so the timer
    can ship first. Idempotent: an unchanged event costs no API call.
    """
    return _run(request, "gbp_sync", "sync_events_to_gbp")


@csrf_exempt
@require_http_methods(["POST"])
def eventbrite_sync_sweep(request):
    """POST /api/admin/eventbrite-sync/

    Open or close every linked Eventbrite listing so its tickets are on sale
    exactly while the crush.lu event takes public sign-ups. Invoked hourly by
    the ``EventbriteSync`` Azure Function timer; the live receiver handles
    bookings and cancellations, this catches deadlines passing, bulk updates
    and failed pushes.

    Answers with "Eventbrite sync disabled: …" in the log until the
    integration is switched on (flag, production-only allow, token), so the
    timer can ship first. Idempotent: an unchanged listing costs no API call.
    """
    return _run(request, "eventbrite_sync", "sync_eventbrite_listings")


@csrf_exempt
@require_http_methods(["POST"])
def premium_lapse_sweep(request):
    """POST /api/admin/premium-lapse-sweep/

    End Premium memberships whose paid period, plus the renewal grace, is over
    (``sweep_premium_lapses``). Not an event job, but the same thin wrapper.
    Invoked hourly by the ``PremiumLapseSweep`` Azure Function timer, which
    ships dormant until its URL is set after the swap that ships this route.
    Idempotent: an ended membership is no longer selected.
    """
    return _run(request, "premium_lapse_sweep", "sweep_premium_lapses")


@csrf_exempt
@require_http_methods(["POST"])
def abandoned_checkout_sweep(request):
    """POST /api/admin/abandoned-checkout-sweep/

    Send one "finish your payment" email for an abandoned online checkout,
    then release the unpaid seat (``release_abandoned_event_checkouts``).
    Invoked every 10 minutes by the ``AbandonedCheckoutSweep`` Azure Function
    timer, which ships dormant until its URL is set after the swap that ships
    this route. Idempotent: a reminded seat is stamped, a released one is no
    longer pending.
    """
    return _run(
        request, "abandoned_checkout_sweep", "release_abandoned_event_checkouts"
    )
