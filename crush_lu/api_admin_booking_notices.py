"""POST /api/admin/booking-notices/dispatch/ — one bounded outbox run.

Invoked every 2 minutes by the ``BookingNoticeDispatch`` Azure Function timer
in ``azure-functions/hybrid-maintenance/`` (dormant until its URL is set after
the swap that ships this route). Bearer ``ADMIN_API_KEY``, outside
``i18n_patterns``, like the other ``api_admin_*`` endpoints.

Delivers due ``BookingNotice`` rows (``crush_lu.services.notice_outbox``) in a
40 s budget, inside the timer's 110 s call and the 120 s gunicorn timeout. With ``BOOKING_NOTICE_DRAIN_CURATED`` on it also retries pending
curated-group notices. ``FREE_SEAT_SWEEP_ENABLED`` runs the free-seat sweep first
(``crush_lu.services.free_seat_sweep``). While the outbox is ``off`` there are no rows, so a run
is one cheap query. Same logic: ``manage.py dispatch_booking_notices``.
"""

from __future__ import annotations

import logging
import time

from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from crush_lu.api_admin_auth import (
    authenticate_admin_request as _authenticate_admin_request,
)
from crush_lu.api_admin_auth import unauthorized as _unauthorized

logger = logging.getLogger(__name__)


def run_dispatch():
    from crush_lu.services import free_seat_sweep, notice_outbox

    started = time.monotonic()
    counts = {}
    try:
        # First, so a member promoted here is told in this same run.
        counts.update(free_seat_sweep.run())
    except Exception:  # noqa: BLE001 - never at the expense of the notices
        logger.exception("[booking_notice_dispatch] free-seat sweep failed")
        counts["free_seat_error"] = 1
    counts.update(notice_outbox.dispatch(limit=50, budget_seconds=40))
    if time.monotonic() - started > 20:
        # The curated pass has no budget of its own: leave it to a quiet run.
        return counts
    try:
        counts.update(notice_outbox.drain_curated())
    except Exception:  # noqa: BLE001 - the curated pass must not hide ours
        logger.exception("[booking_notice_dispatch] curated drain failed")
        counts["curated_error"] = 1
    return counts


@csrf_exempt
@require_http_methods(["POST"])
def booking_notice_dispatch(request):
    if not _authenticate_admin_request(request):
        return _unauthorized(request)
    try:
        counts = run_dispatch()
    except Exception:  # noqa: BLE001
        logger.exception("[booking_notice_dispatch] Unhandled error")
        return JsonResponse({"error": "internal_error"}, status=500)
    logger.info("[booking_notice_dispatch] completed: %s", counts)
    return JsonResponse({"status": "ok", "counts": counts}, status=202)
