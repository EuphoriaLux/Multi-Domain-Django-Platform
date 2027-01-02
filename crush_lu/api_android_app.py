import json
import logging
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.utils.cache import add_never_cache_headers
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from . import android_staging, app_sign_in
from .decorators import ratelimit
from .facebook_sign_in import stayed_in_browser
from .mobile_auth import (
    clear_mobile_handoff,
    handoff_url,
    is_code_challenge,
    stash_mobile_handoff,
)
from .native_auth import ANDROID_DEVICE_SESSION_KEY, complete_native_auth
from .models import IOSNativeAuthCode, AndroidAppDevice

logger = logging.getLogger(__name__)

PREFERENCE_MAP = {
    "newMessages": "notify_new_messages",
    "eventReminders": "notify_event_reminders",
    "newConnections": "notify_new_connections",
    "profileUpdates": "notify_profile_updates",
}


def _json_body(request):
    if not request.body:
        return {}
    try:
        return json.loads(request.body.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None


class AndroidAppRedirect(HttpResponseRedirect):
    # The staging/local app flavors register their own callback schemes
    # (build.gradle.kts authScheme). Listing a scheme here only lets Django
    # EMIT the redirect — the actual gate stays ANDROID_AUTH_REDIRECT_URIS,
    # which production does not extend beyond crushlu://auth.
    allowed_schemes = [
        "http",
        "https",
        "ftp",
        "crushlu",
        "crushlustaging",
        "crushlulocal",
    ]


def _allowed_redirect_uri(uri):
    return uri in set(getattr(settings, "ANDROID_AUTH_REDIRECT_URIS", []))


def _append_query(uri, params):
    parsed = urlparse(uri)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    query.update(params)
    return urlunparse(parsed._replace(query=urlencode(query)))


@require_http_methods(["GET"])
def android_app_config(request):
    """Public native Android app bootstrap config."""
    return JsonResponse(
        {
            "success": True,
            "app": {
                "name": getattr(settings, "ANDROID_APP_NAME", "Crush.lu"),
                "packageName": getattr(settings, "ANDROID_APP_PACKAGE", "lu.crush.app"),
                "version": getattr(settings, "ANDROID_APP_VERSION", "1.0.0"),
                "build": getattr(settings, "ANDROID_APP_BUILD", "1"),
                "minSupportedVersion": getattr(
                    settings, "ANDROID_APP_MIN_SUPPORTED_VERSION", "1.0.0"
                ),
                "playStoreUrl": getattr(settings, "ANDROID_PLAY_STORE_URL", ""),
            },
            "features": {
                "nativeCommerceEnabled": getattr(
                    settings, "ANDROID_NATIVE_COMMERCE_ENABLED", False
                ),
                "appLinksEnabled": True,
            },
            "urls": {
                "start": "/en/dashboard/?source=android_app",
                "login": "/en/login/?source=android_app",
                "privacy": "/en/privacy-policy/?source=android_app",
                "terms": "/en/terms-of-service/?source=android_app",
                "accountDeletion": "/en/id/data/gdpr/?source=android_app",
                "notificationSettings": "/en/id/account/?sub=notifications&source=android_app",
                "support": "/en/support/?source=android_app",
                "childSafetyStandards": "/en/child-safety-standards/?source=android_app",
            },
        }
    )


def _back_to_app(request, url):
    if not stayed_in_browser(request):
        return AndroidAppRedirect(url)
    # Chrome may refuse to open the app without a tap: facebook_sign_in.
    response = render(request, "crush_lu/native_auth_return.html", {"app_url": url})
    add_never_cache_headers(response)
    return response


@require_http_methods(["GET"])
def android_auth_handoff(request):
    """Issue a one-time code that the Android shell can redeem in WebView."""
    redirect_uri = request.GET.get("redirect_uri", "")
    if not _allowed_redirect_uri(redirect_uri):
        return JsonResponse(
            {"success": False, "error": "Unsupported redirect_uri"},
            status=400,
        )
    # Only the member app sends a challenge (crush_lu/api_member_app.py).
    code_challenge = request.GET.get("code_challenge", "")
    if "code_challenge" in request.GET and not is_code_challenge(code_challenge):
        return JsonResponse(
            {"success": False, "error": "Invalid code_challenge"}, status=400
        )

    provider_page = app_sign_in.start(
        request, handoff_url("android", redirect_uri, code_challenge)
    )
    if provider_page or not request.user.is_authenticated:
        # Stash a session flag so any login completed inside the auth sheet
        # routes back here even if the ?next= chain gets lost on the way.
        stash_mobile_handoff(request, "android", redirect_uri, code_challenge)
        if provider_page:
            return provider_page
        if android_staging.enabled():
            # Only the unified Crush login page offers staging coach SSO.
            return redirect_to_login(
                request.get_full_path(), login_url="crush_lu:login"
            )
        return redirect_to_login(request.get_full_path())

    clear_mobile_handoff(request)
    if android_staging.enabled() and not android_staging.is_tester(request.user):
        return android_staging.denied(request)
    code = IOSNativeAuthCode.issue(
        request.user, redirect_uri, request=request, code_challenge=code_challenge
    )
    if android_staging.enabled():
        android_staging.remember_coach_sign_in(request, code)
    if code_challenge:
        # Redeemed at /api/app/v1/auth/exchange/ with the verifier; the
        # complete URL below would refuse it.
        return _back_to_app(request, _append_query(redirect_uri, {"code": code}))
    # The redirect_uri rides along so the failure page can restart the handoff
    # on the flavor that started it: the local and staging builds call back on
    # crushlulocal:// and crushlustaging://, and a code that no longer has a row
    # (an unknown code) leaves nothing else to read it from.
    complete_url = _append_query(
        request.build_absolute_uri(f"/api/mobile/android/auth/complete/{code}/"),
        {"redirect_uri": redirect_uri},
    )
    return _back_to_app(
        request,
        _append_query(
            redirect_uri,
            {
                "code": code,
                "complete_url": complete_url,
            },
        ),
    )


@require_http_methods(["GET"])
def android_auth_complete(request, code):
    """Consume a one-time auth code and create the Android WebView session."""
    return complete_native_auth(request, "android", code)


@login_required
@require_http_methods(["GET"])
def list_android_devices(request):
    devices = AndroidAppDevice.objects.filter(user=request.user).order_by(
        "-last_seen_at"
    )
    return JsonResponse(
        {
            "success": True,
            "devices": [
                {
                    "id": device.id,
                    "deviceId": device.device_id,
                    "appVersion": device.app_version,
                    "appBuild": device.app_build,
                    "deviceName": device.device_name,
                    "systemVersion": device.system_version,
                    "enabled": device.enabled,
                    "preferences": {
                        "newMessages": device.notify_new_messages,
                        "eventReminders": device.notify_event_reminders,
                        "newConnections": device.notify_new_connections,
                        "profileUpdates": device.notify_profile_updates,
                    },
                    "lastSeenAt": device.last_seen_at.isoformat(),
                }
                for device in devices
            ],
        }
    )


@login_required
@ratelimit(key="user", rate="30/m", method="POST")
@csrf_exempt
@require_http_methods(["POST"])
def register_android_device(request):
    data = _json_body(request)
    if not isinstance(data, dict):
        return JsonResponse({"success": False, "error": "Invalid JSON"}, status=400)

    if android_staging.enabled() and (
        data.get("packageName") != settings.ANDROID_APP_PACKAGE
        or not android_staging.is_tester(request.user)
    ):
        return android_staging.denied(request)

    registration_token = str(data.get("registrationToken", "")).strip()
    if (
        not registration_token
        or len(registration_token) > 255
        or any(c.isspace() for c in registration_token)
    ):
        return JsonResponse(
            {"success": False, "error": "Invalid registrationToken"},
            status=400,
        )

    device, created = AndroidAppDevice.objects.update_or_create(
        registration_token=registration_token,
        defaults={
            "user": request.user,
            "device_id": str(data.get("deviceId", ""))[:128],
            "package_name": str(
                data.get(
                    "packageName",
                    getattr(settings, "ANDROID_APP_PACKAGE", "lu.crush.app"),
                )
            )[:128],
            "app_version": str(data.get("appVersion", ""))[:32],
            "app_build": str(data.get("appBuild", ""))[:32],
            "device_name": str(data.get("deviceName", ""))[:100],
            "system_version": str(data.get("systemVersion", ""))[:50],
            "user_agent": request.META.get("HTTP_USER_AGENT", "")[:1000],
            "enabled": True,
            "failure_count": 0,
        },
    )
    request.session[ANDROID_DEVICE_SESSION_KEY] = device.pk

    return JsonResponse(
        {
            "success": True,
            "message": (
                "Android device registration created"
                if created
                else "Android device registration updated"
            ),
            "deviceId": device.id,
        }
    )


@login_required
@ratelimit(key="user", rate="30/m", method="POST")
@csrf_exempt
@require_http_methods(["POST", "DELETE"])
def unregister_android_device(request):
    data = _json_body(request) if request.body else {}
    if data is None:
        return JsonResponse({"success": False, "error": "Invalid JSON"}, status=400)

    devices = AndroidAppDevice.objects.filter(user=request.user)
    if data.get("registrationToken"):
        devices = devices.filter(
            registration_token=str(data["registrationToken"]).strip()
        )
    elif data.get("deviceId"):
        devices = devices.filter(device_id=str(data["deviceId"])[:128])
    else:
        return JsonResponse(
            {"success": False, "error": "registrationToken or deviceId required"},
            status=400,
        )

    count = devices.update(enabled=False)
    return JsonResponse({"success": True, "disabled": count})


@login_required
@ratelimit(key="user", rate="30/m", method="POST")
@csrf_exempt
@require_http_methods(["POST"])
def update_android_device_preferences(request):
    data = _json_body(request)
    if data is None:
        return JsonResponse({"success": False, "error": "Invalid JSON"}, status=400)

    preferences = data.get("preferences", data)
    updates = {
        model_field: bool(preferences[key])
        for key, model_field in PREFERENCE_MAP.items()
        if key in preferences
    }
    if not updates:
        return JsonResponse(
            {"success": False, "error": "No preferences provided"}, status=400
        )

    devices = AndroidAppDevice.objects.filter(user=request.user)
    if data.get("registrationToken"):
        devices = devices.filter(
            registration_token=str(data["registrationToken"]).strip()
        )
    elif data.get("deviceId"):
        devices = devices.filter(device_id=str(data["deviceId"])[:128])

    count = devices.update(**updates)
    return JsonResponse({"success": True, "updated": count})


@login_required
@ratelimit(key="user", rate="30/m", method="POST")
@require_http_methods(["POST"])
def set_android_push_preference(request, pk):
    """Save one settings switch. The native API's deviceId can be blank or shared."""
    data = _json_body(request)
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("key"), str)
        or data["key"] not in PREFERENCE_MAP
        or not isinstance(data.get("value"), bool)
    ):
        return JsonResponse({"success": False}, status=400)

    updated = AndroidAppDevice.objects.filter(
        pk=pk, user=request.user, enabled=True
    ).update(**{PREFERENCE_MAP[data["key"]]: data["value"]})
    return JsonResponse({"success": bool(updated)}, status=200 if updated else 404)
