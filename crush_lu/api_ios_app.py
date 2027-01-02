import hashlib
import json
import logging
import secrets
import time
from importlib import import_module
from urllib.parse import urlencode, urlparse, urlunparse, parse_qsl

from django.conf import settings
from django.contrib.auth import SESSION_KEY as AUTH_USER_SESSION_KEY
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.core.cache import cache
from django.db import transaction
from django.http import HttpResponseRedirect, JsonResponse
from django.urls import reverse
from django.utils.cache import add_never_cache_headers
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from . import app_sign_in, ios_push, native_staging
from .decorators import ratelimit
from .mobile_auth import (
    MAX_AGE_SECONDS,
    challenge_for_verifier,
    clear_mobile_handoff,
    handoff_url,
    is_code_challenge,
    stash_mobile_handoff,
)
from .native_auth import IOS_DEVICE_SESSION_KEY, complete_native_auth
from .models import IOSAppDevice, IOSNativeAuthCode

logger = logging.getLogger(__name__)


class IOSAppRedirect(HttpResponseRedirect):
    allowed_schemes = ["http", "https", "ftp", "crushlu", "crushluiosstaging"]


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


def _allowed_redirect_uri(uri):
    if uri not in settings.IOS_AUTH_REDIRECT_URIS:
        return False
    if native_staging.enabled():
        return uri == native_staging.IOS.callback
    return uri != native_staging.IOS.callback


def _append_query(uri, params):
    parsed = urlparse(uri)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    query.update(params)
    return urlunparse(parsed._replace(query=urlencode(query)))


def _devices_for_user(user):
    devices = IOSAppDevice.objects.filter(user=user)
    if native_staging.enabled():
        return devices.filter(
            bundle_id=native_staging.IOS_BUNDLE_ID, environment="production"
        )
    return devices.exclude(bundle_id=native_staging.IOS_BUNDLE_ID)


def _apns_configured():
    return ios_push._get_apns_config() is not None


@require_http_methods(["GET"])
def ios_app_config(request):
    """Public native app bootstrap config."""
    app = {
        "name": getattr(settings, "IOS_APP_NAME", "Crush.lu"),
        "bundleId": getattr(settings, "IOS_APP_BUNDLE_ID", "lu.crush.app"),
        "teamId": getattr(settings, "IOS_APP_TEAM_ID", "C5XDPB2G33"),
        "version": getattr(settings, "IOS_APP_VERSION", "1.0.0"),
        "build": getattr(settings, "IOS_APP_BUILD", "1"),
        "minSupportedVersion": getattr(
            settings, "IOS_APP_MIN_SUPPORTED_VERSION", "1.0.0"
        ),
        "appStoreUrl": getattr(settings, "IOS_APP_STORE_URL", ""),
    }
    return JsonResponse(
        {
            "success": True,
            "app": app,
            "features": {
                "nativePushEnabled": _apns_configured(),
                "nativeCommerceEnabled": getattr(
                    settings, "IOS_NATIVE_COMMERCE_ENABLED", False
                ),
                "universalLinksEnabled": not native_staging.enabled(),
            },
            "urls": {
                "start": "/en/dashboard/?source=ios_app",
                "login": "/en/login/?source=ios_app",
                "privacy": "/en/privacy-policy/?source=ios_app",
                "terms": "/en/terms-of-service/?source=ios_app",
                "accountDeletion": "/en/id/data/gdpr/?source=ios_app",
                "notificationSettings": "/en/id/account/?sub=notifications&source=ios_app",
                "support": "/en/support/?source=ios_app",
            },
        }
    )


@require_http_methods(["GET"])
def ios_auth_handoff(request):
    """Issue a one-time code that the native shell can redeem in WKWebView."""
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
        request, handoff_url("ios", redirect_uri, code_challenge)
    )
    if provider_page or not request.user.is_authenticated:
        # Stash a session flag so any login completed inside the auth sheet
        # routes back here even if the ?next= chain gets lost on the way
        # (signup page, language switch, in-sheet browsing).
        stash_mobile_handoff(request, "ios", redirect_uri, code_challenge)
        if provider_page:
            return provider_page
        if native_staging.enabled():
            return redirect_to_login(
                handoff_url("ios", native_staging.IOS.callback, code_challenge),
                login_url="crush_lu:login",
            )
        return redirect_to_login(request.get_full_path())

    clear_mobile_handoff(request)
    if native_staging.enabled() and not native_staging.IOS.is_tester(request.user):
        return native_staging.IOS.denied(request)
    code = IOSNativeAuthCode.issue(
        request.user, redirect_uri, request=request, code_challenge=code_challenge
    )
    if native_staging.enabled():
        native_staging.IOS.remember_coach_sign_in(request, code)
    if code_challenge:
        # Redeemed at /api/app/v1/auth/exchange/ with the verifier; the
        # complete URL below would refuse it.
        return IOSAppRedirect(_append_query(redirect_uri, {"code": code}))
    # Keep the correct callback for a retry even if the code has expired.
    complete_url = _append_query(
        request.build_absolute_uri(f"/api/mobile/ios/auth/complete/{code}/"),
        {"redirect_uri": redirect_uri},
    )
    return IOSAppRedirect(
        _append_query(
            redirect_uri,
            {
                "code": code,
                "complete_url": complete_url,
            },
        )
    )


@require_http_methods(["GET"])
def ios_auth_complete(request, code):
    """Consume a one-time auth code and create the WKWebView session."""
    return complete_native_auth(request, "ios", code)


_PHONE_RETURN = "ios_luxid_phone_return"
_PHONE_LANGUAGES = ("en", "de", "fr")


def _phone_callback():
    return native_staging.IOS.callback if native_staging.enabled() else "crushlu://auth"


def _phone_key(code):
    return "ios-luxid:" + hashlib.sha256(code.encode()).hexdigest()


@never_cache
@require_http_methods(["POST"])
@csrf_protect
@ratelimit(key="user", rate="10/15m", method="POST")
def ios_luxid_phone(request):
    """Open LuxID as the member in the WebView, independent of Safari login."""
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Login required"}, status=401)
    if request.session.get("crush_ios_app") is not True:
        return JsonResponse({"error": "iOS app required"}, status=403)
    if native_staging.enabled() and not native_staging.IOS.is_tester(request.user):
        return native_staging.IOS.denied(request)
    data = _json_body(request) if request.content_type == "application/json" else None
    callback = _phone_callback()
    if (
        not isinstance(data, dict)
        or set(data) != {"language"}
        or data["language"] not in _PHONE_LANGUAGES
        or not _allowed_redirect_uri(callback)
    ):
        return JsonResponse({"error": "Invalid phone request"}, status=400)

    # Bind this code to this browser entry point. The ordinary sign-in
    # completion endpoint cannot redeem it, or vice versa.
    verifier = secrets.token_urlsafe(32)
    # Do not register this as a normal sign-in issuer. Signing out of
    # the private sheet must not also sign out the originating WebView.
    code = IOSNativeAuthCode.issue(
        request.user,
        callback,
        code_challenge=challenge_for_verifier(verifier),
    )
    if native_staging.enabled():
        native_staging.IOS.remember_coach_sign_in(request, code)
    cache.set(
        _phone_key(code),
        {
            "user": request.user.pk,
            "session": request.session.session_key,
            "language": data["language"],
            "callback": callback,
            "verifier": verifier,
        },
        timeout=settings.IOS_AUTH_CODE_TTL_SECONDS,
    )
    return JsonResponse({"code": code})


@never_cache
@require_http_methods(["GET"])
def ios_luxid_phone_open(request, language, code):
    """Redeem once in the private sheet that will receive the LuxID callback."""
    key = _phone_key(code)
    ticket = cache.get(key)
    if (
        not ticket
        or language != ticket["language"]
        or ticket["callback"] != _phone_callback()
        or not _allowed_redirect_uri(ticket["callback"])
        or (request.user.is_authenticated and request.user.pk != ticket["user"])
        or not cache.delete(key)
    ):
        return JsonResponse({"error": "Invalid or expired phone request"}, status=400)

    # A member who signed out or switched accounts before the sheet
    # opened should not acquire a fresh browser session.
    issuer = import_module(settings.SESSION_ENGINE).SessionStore(ticket["session"])
    if issuer.get(AUTH_USER_SESSION_KEY) != str(ticket["user"]):
        return JsonResponse({"error": "Invalid or expired phone request"}, status=400)

    def connect(request):
        phone = f"/{language}/onboarding/phone/"
        request.session[_PHONE_RETURN] = {
            "user": request.user.pk,
            "path": phone,
            "expires": time.time() + MAX_AGE_SECONDS,
        }
        return HttpResponseRedirect(
            _append_query(reverse("luxid_login"), {"process": "connect", "next": phone})
        )

    response = complete_native_auth(
        request, "ios", code, code_verifier=ticket["verifier"], respond=connect
    )
    response["Referrer-Policy"] = "no-referrer"
    return response


def ios_luxid_phone_return(request, destination, *, from_callback=False):
    """Only the initiating browser can signal the app to reload its own page."""
    marker = request.session.pop(_PHONE_RETURN, None)
    if (
        marker
        and marker["user"] == request.user.pk
        and marker["expires"] > time.time()
        and marker["path"] == destination
        and _allowed_redirect_uri(_phone_callback())
    ):
        scheme = urlparse(_phone_callback()).scheme
        incomplete = (
            from_callback
            and not request.user.socialaccount_set.filter(provider="luxid").exists()
        )
        signal = "luxid-incomplete" if incomplete else "luxid-return"
        response = IOSAppRedirect(f"{scheme}://{signal}")
        add_never_cache_headers(response)
        return response
    return None


@login_required
@require_http_methods(["GET"])
def list_ios_devices(request):
    if native_staging.enabled() and not native_staging.IOS.is_tester(request.user):
        return native_staging.IOS.denied(request)
    devices = _devices_for_user(request.user).order_by("-last_seen_at")
    return JsonResponse(
        {
            "success": True,
            "devices": [
                {
                    "id": device.id,
                    "deviceId": device.device_id,
                    "environment": device.environment,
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
@require_http_methods(["POST"])
@transaction.atomic
def register_ios_device(request):
    data = _json_body(request)
    if not isinstance(data, dict):
        return JsonResponse({"success": False, "error": "Invalid JSON"}, status=400)

    staging = native_staging.enabled()
    if staging and (
        not native_staging.IOS.is_tester(request.user)
        or data.get("bundleId") != native_staging.IOS_BUNDLE_ID
        or data.get("environment") != "production"
    ):
        return native_staging.IOS.denied(request)
    bundle_id = data.get("bundleId", settings.IOS_APP_BUNDLE_ID)
    if not staging and (
        bundle_id != settings.IOS_APP_BUNDLE_ID
        or bundle_id == native_staging.IOS_BUNDLE_ID
    ):
        return JsonResponse({"success": False, "error": "Invalid bundleId"}, status=400)

    device_token = data.get("deviceToken", "")
    if (
        not isinstance(device_token, str)
        or not device_token
        or len(device_token) > 255
        or any(c.isspace() for c in device_token)
    ):
        return JsonResponse(
            {"success": False, "error": "Invalid deviceToken"},
            status=400,
        )

    environment = data.get("environment") or (
        "sandbox" if getattr(settings, "IOS_APNS_USE_SANDBOX", False) else "production"
    )
    if not isinstance(environment, str) or environment not in dict(
        IOSAppDevice.ENVIRONMENT_CHOICES
    ):
        return JsonResponse(
            {"success": False, "error": "Invalid environment"}, status=400
        )

    # A token recorded for another topic or environment cannot be promoted
    # into TestFlight by changing the registration payload.
    if (
        IOSAppDevice.objects.select_for_update()
        .filter(device_token=device_token)
        .exclude(bundle_id=bundle_id, environment=environment)
        .exists()
    ):
        return JsonResponse(
            {"success": False, "error": "Invalid deviceToken"}, status=400
        )

    device, created = IOSAppDevice.objects.update_or_create(
        device_token=device_token,
        defaults={
            "user": request.user,
            "device_id": str(data.get("deviceId", ""))[:128],
            "environment": environment,
            "bundle_id": bundle_id,
            "app_version": str(data.get("appVersion", ""))[:32],
            "app_build": str(data.get("appBuild", ""))[:32],
            "device_name": str(data.get("deviceName", ""))[:100],
            "system_version": str(data.get("systemVersion", ""))[:50],
            "user_agent": request.META.get("HTTP_USER_AGENT", "")[:1000],
            "enabled": True,
            "failure_count": 0,
        },
    )
    old_pk = request.session.get(IOS_DEVICE_SESSION_KEY)
    if old_pk != device.pk:
        if old_pk:
            _devices_for_user(request.user).filter(pk=old_pk).update(enabled=False)
        request.session[IOS_DEVICE_SESSION_KEY] = device.pk

    return JsonResponse(
        {
            "success": True,
            "message": (
                "iOS device registration created"
                if created
                else "iOS device registration updated"
            ),
            "deviceId": device.id,
        }
    )


@login_required
@ratelimit(key="user", rate="30/m", method="POST")
@require_http_methods(["POST", "DELETE"])
def unregister_ios_device(request):
    data = _json_body(request) if request.body else {}
    if not isinstance(data, dict):
        return JsonResponse({"success": False, "error": "Invalid JSON"}, status=400)

    # Revocation must still work when the user has left the tester group.
    devices = _devices_for_user(request.user)
    if data.get("deviceToken"):
        devices = devices.filter(device_token=str(data["deviceToken"]).strip())
    elif data.get("deviceId"):
        devices = devices.filter(device_id=str(data["deviceId"])[:128])
    else:
        return JsonResponse(
            {"success": False, "error": "deviceToken or deviceId required"},
            status=400,
        )

    count = devices.update(enabled=False)
    return JsonResponse({"success": True, "disabled": count})


@login_required
@ratelimit(key="user", rate="30/m", method="POST")
@require_http_methods(["POST"])
def update_ios_device_preferences(request):
    if native_staging.enabled() and not native_staging.IOS.is_tester(request.user):
        return native_staging.IOS.denied(request)
    data = _json_body(request)
    if not isinstance(data, dict):
        return JsonResponse({"success": False, "error": "Invalid JSON"}, status=400)

    preferences = data.get("preferences", data)
    if not isinstance(preferences, dict):
        return JsonResponse({"success": False, "error": "Invalid JSON"}, status=400)
    updates = {
        model_field: bool(preferences[key])
        for key, model_field in PREFERENCE_MAP.items()
        if key in preferences
    }
    if not updates:
        return JsonResponse(
            {"success": False, "error": "No preferences provided"}, status=400
        )

    devices = _devices_for_user(request.user)
    if data.get("deviceToken"):
        devices = devices.filter(device_token=str(data["deviceToken"]).strip())
    elif data.get("deviceId"):
        devices = devices.filter(device_id=str(data["deviceId"])[:128])

    count = devices.update(**updates)
    return JsonResponse({"success": True, "updated": count})
