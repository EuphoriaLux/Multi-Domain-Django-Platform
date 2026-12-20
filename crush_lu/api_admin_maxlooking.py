"""Scheduled private gallery cleanup via the existing admin timer channel."""

from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from maxlooking.management.commands.retry_maxlooking_deletions import retry_due

from .api_admin_auth import authenticate_admin_request, unauthorized


@csrf_exempt
@require_POST
def retry_deletions(request):
    if not authenticate_admin_request(request):
        return unauthorized(request)
    if not settings.MAXLOOKING_DELETION_RETRIES_ENABLED:
        return JsonResponse(
            {"skipped": True, "reason": "MAXLOOKING_DELETION_RETRIES_ENABLED is off"}
        )
    # Leave headroom for the last storage call under the timer's 110s timeout.
    result = retry_due(seconds=75)
    return JsonResponse(result, status=503 if result["rescheduled"] else 200)
