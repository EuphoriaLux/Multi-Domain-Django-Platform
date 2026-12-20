"""Tester access for the staging Android app, independent of Connect beta access."""

import hashlib

from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponseForbidden, JsonResponse
from django.urls import reverse
from django.utils.deprecation import MiddlewareMixin
from django.utils.html import format_html
from django.utils.translation import gettext as _

from .ios_app_utils import is_android_native_request
from .mobile_auth import handoff_url, peek_mobile_handoff_url

TESTER_GROUP = "Crush Android staging testers"
CALLBACK = "crushlustaging://auth"
HANDOFF_URL = handoff_url("android", CALLBACK)


def enabled():
    return getattr(settings, "DJANGO_ENV", None) == "staging"


def is_tester(user):
    return user.is_active and user.groups.filter(name=TESTER_GROUP).exists()


def is_pending_handoff(request, candidate):
    """Keep only the exact staging return path started in this browser."""
    return (
        enabled()
        and CALLBACK in settings.ANDROID_AUTH_REDIRECT_URIS
        and candidate == HANDOFF_URL
        and candidate == peek_mobile_handoff_url(request)
    )


def _coach_key(user_id, code):
    digest = hashlib.sha256(code.encode()).hexdigest()
    return f"android-staging:coach:{user_id}:{digest}"


def remember_coach_sign_in(request, code):
    """Bridge the original sign-in between the browser and the app's cookie jar."""
    from .services import playground_sso as sso

    signed_in_at = request.session.get(sso.SIGNED_IN_AT_SESSION_KEY)
    if sso.timestamp_fresh(signed_in_at) and sso.freshness_applies(request.user):
        cache.set(
            _coach_key(request.user.pk, code),
            signed_in_at,
            timeout=getattr(settings, "IOS_AUTH_CODE_TTL_SECONDS", 300),
        )


def take_coach_sign_in(user_id, code):
    # Only the winner of the database's atomic redemption reads this key.
    # Replays cannot restore a session or extend the coach recheck window.
    key = _coach_key(user_id, code)
    signed_in_at = cache.get(key)
    cache.delete(key)
    return signed_in_at


def denied(request):
    message = "This Android staging app is available to approved testers only."
    if "text/html" in request.headers.get("Accept", ""):
        # A WebView has no address bar. Keep sign-out reachable after removal
        # from the group, without logging out a shared browser automatically.
        if request.user.is_authenticated:
            return HttpResponseForbidden(
                format_html(
                    '<meta name="viewport" content="width=device-width">'
                    '<p>{}</p><a href="{}">{}</a>',
                    message,
                    reverse("account_logout"),
                    _("Sign Out"),
                )
            )
        return HttpResponseForbidden(message, content_type="text/plain; charset=utf-8")
    return JsonResponse({"success": False, "error": message}, status=403)


class AndroidStagingAccessMiddleware(MiddlewareMixin):
    """Recheck membership on WebView requests, including pre-existing sessions."""

    def process_view(self, request, view_func, view_args, view_kwargs):
        if (
            not enabled()
            or getattr(request, "urlconf", None) != "azureproject.urls_crush"
        ):
            return None
        # A browser can follow a shared ?source=android_app link. The app
        # supplies its own UA on every navigation, even after header loss.
        if not is_android_native_request(request, include_source=False):
            return None
        if request.resolver_match.url_name in {
            "logout",
            "account_logout",
            "api_android_device_unregister",
            # These check the incoming account, which may be different from
            # the signed-in user during a switch. Registration checks package too.
            "api_android_auth_handoff",
            "api_android_auth_complete",
            "api_android_device_register",
        }:
            return None
        if request.user.is_authenticated and not is_tester(request.user):
            return denied(request)
        return None
