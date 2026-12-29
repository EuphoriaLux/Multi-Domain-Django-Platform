"""Separate tester groups and sign-in callbacks for our two staging apps."""

import hashlib
import re
from dataclasses import dataclass

from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponseForbidden, JsonResponse
from django.urls import reverse
from django.utils.deprecation import MiddlewareMixin
from django.utils.html import format_html
from django.utils.translation import gettext as _

from .ios_app_utils import is_android_native_request, is_ios_native_request
from .mobile_auth import handoff_url, peek_mobile_handoff_url

# The one optional argument a staging handoff may carry: the member app's PKCE
# challenge, always last (mobile_auth.handoff_url).
_CHALLENGE_SUFFIX_RE = re.compile(r"&code_challenge=([A-Za-z0-9_-]{43})$")


def split_challenge(candidate):
    """``(handoff without challenge, challenge or "")``."""
    if not isinstance(candidate, str):
        return candidate, ""
    match = _CHALLENGE_SUFFIX_RE.search(candidate)
    if match is None:
        return candidate, ""
    return candidate[: match.start()], match.group(1)


def enabled():
    return getattr(settings, "DJANGO_ENV", None) == "staging"


@dataclass(frozen=True)
class StagingApp:
    platform: str
    label: str
    callback: str

    @property
    def tester_group(self):
        return f"Crush {self.label} staging testers"

    def is_tester(self, user):
        return user.is_active and user.groups.filter(name=self.tester_group).exists()

    @property
    def handoff(self):
        return handoff_url(self.platform, self.callback)

    def matches_handoff(self, candidate):
        # URLComponents may leave "://" unescaped. Accept exactly the raw
        # and percent-encoded forms, never an arbitrary next or extra argument
        # beyond a well-formed PKCE challenge.
        base, _challenge = split_challenge(candidate)
        return base in (
            self.handoff,
            f"/api/mobile/{self.platform}/auth/handoff/?redirect_uri={self.callback}",
        ) and self.callback in getattr(
            settings, f"{self.platform.upper()}_AUTH_REDIRECT_URIS", ()
        )

    def _coach_key(self, user_id, code):
        digest = hashlib.sha256(code.encode()).hexdigest()
        return f"{self.platform}-staging:coach:{user_id}:{digest}"

    def remember_coach_sign_in(self, request, code):
        """Bridge the original sign-in between browser and app cookie jars."""
        from .services import playground_sso as sso

        signed_in_at = request.session.get(sso.SIGNED_IN_AT_SESSION_KEY)
        if sso.timestamp_fresh(signed_in_at) and sso.freshness_applies(request.user):
            cache.set(
                self._coach_key(request.user.pk, code),
                signed_in_at,
                timeout=getattr(settings, "IOS_AUTH_CODE_TTL_SECONDS", 300),
            )

    def take_coach_sign_in(self, user_id, code):
        # Only the winner of the atomic redemption reads this key.
        key = self._coach_key(user_id, code)
        signed_in_at = cache.get(key)
        cache.delete(key)
        return signed_in_at

    def denied(self, request):
        message = (
            f"This {self.label} staging app is available to approved testers only."
        )
        if "text/html" in request.headers.get("Accept", ""):
            # Keep sign-out reachable after removal from the group without
            # logging out a shared browser automatically.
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
            return HttpResponseForbidden(
                message, content_type="text/plain; charset=utf-8"
            )
        return JsonResponse({"success": False, "error": message}, status=403)


ANDROID = StagingApp("android", "Android", "crushlustaging://auth")
IOS = StagingApp("ios", "iOS", "crushluiosstaging://auth")
IOS_BUNDLE_ID = "lu.crush.app.staging"
APPS = {app.platform: app for app in (ANDROID, IOS)}


def handoff_app(candidate):
    if enabled():
        for app in APPS.values():
            if app.matches_handoff(candidate):
                return app
    return None


def is_pending_handoff(request, candidate):
    """Keep only the exact staging return path started in this browser."""
    app = handoff_app(candidate)
    if app is None:
        return False
    _base, challenge = split_challenge(candidate)
    return handoff_url(
        app.platform, app.callback, challenge
    ) == peek_mobile_handoff_url(request)


class NativeStagingAccessMiddleware(MiddlewareMixin):
    """Recheck membership on WebView requests, including pre-existing sessions."""

    def process_view(self, request, view_func, view_args, view_kwargs):
        if (
            not enabled()
            or getattr(request, "urlconf", None) != "azureproject.urls_crush"
            or not request.user.is_authenticated
        ):
            return None
        name = request.resolver_match.url_name
        if name in {"logout", "account_logout"}:
            return None
        # Shared ?source links are ordinary browser requests. Each app also
        # identifies itself by UA, header and the authenticated session flag.
        for app, identify in (
            (ANDROID, is_android_native_request),
            (IOS, is_ios_native_request),
        ):
            if not identify(request, include_source=False):
                continue
            if name in {
                f"api_{app.platform}_device_unregister",
                # These check the incoming account during a switch.
                f"api_{app.platform}_auth_handoff",
                f"api_{app.platform}_auth_complete",
                f"api_{app.platform}_device_register",
            }:
                continue
            if not app.is_tester(request.user):
                return app.denied(request)
        return None
