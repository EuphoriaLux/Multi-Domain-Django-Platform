"""HTTP views for Restophone table kiosks and host/coach console."""

from __future__ import annotations

from django.conf import settings
from django.contrib.auth.decorators import user_passes_test
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.decorators.http import require_GET

from azureproject.csp_middleware import allow_microphone
from crush_lu.services.turn_credentials import generate_ice_servers
from power_up.permissions import is_power_up_staff

from .consumers import serialize_venue_snapshot
from .models import RestophoneTable, RestophoneVenue


@require_GET
def table_kiosk(request, device_token: str):
    """Render the table kiosk screen for one table tablet, in the venue's theme."""
    table = get_object_or_404(
        RestophoneTable.objects.select_related("venue"),
        device_token=device_token,
        is_active=True,
    )
    venue = table.venue
    config = {
        "tableId": str(table.id),
        "tableLabel": table.label,
        "tableNumber": table.number,
        "deviceToken": table.device_token,
        "wsPath": f"/ws/restophone/table/{table.device_token}/",
        "iceServersUrl": reverse(
            "restophone:table_ice_servers",
            kwargs={"device_token": table.device_token},
        ),
        "icebreakers": venue.icebreaker_list(),
        "strings": venue.kiosk_strings(),
        "initialSnapshot": serialize_venue_snapshot(
            venue.id, include_host_details=False
        ),
    }
    response = render(
        request,
        "restophone/table_kiosk.html",
        {
            "table": table,
            "venue": venue,
            "t": config["strings"],
            "config": config,
        },
    )
    return allow_microphone(response)


@require_GET
def table_ice_servers(request, device_token: str):
    """Return WebRTC ICE servers for an active Restophone table tablet."""
    get_object_or_404(RestophoneTable, device_token=device_token, is_active=True)
    ice_servers = generate_ice_servers()
    if ice_servers:
        return JsonResponse({"iceServers": ice_servers, "iceTransportPolicy": "all"})
    if settings.DEBUG:
        return JsonResponse(
            {
                "iceServers": [{"urls": "stun:stun.l.google.com:19302"}],
                "iceTransportPolicy": "all",
            }
        )
    return JsonResponse({"iceServers": [], "iceTransportPolicy": "all"})


@user_passes_test(is_power_up_staff)
@require_GET
def host_home(request):
    """List Restophone venues for Power-Up / Crush staff."""
    venues = RestophoneVenue.objects.prefetch_related("tables").all()
    return render(request, "restophone/host_home.html", {"venues": venues})


@user_passes_test(is_power_up_staff)
@require_GET
def host_console(request, venue_slug: str):
    """Live host/coach moderation and hardware telemetry console."""
    venue = get_object_or_404(RestophoneVenue, slug=venue_slug)
    config = {
        "venueSlug": venue.slug,
        "wsPath": f"/ws/restophone/host/{venue.slug}/",
        "initialSnapshot": serialize_venue_snapshot(
            venue.id, include_host_details=True
        ),
    }
    return render(
        request,
        "restophone/host_console.html",
        {
            "venue": venue,
            "config": config,
        },
    )
