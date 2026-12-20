"""Tester access for the staging Android app, independent of Connect beta access."""

from django.conf import settings
from django.http import HttpResponseForbidden, JsonResponse
from django.urls import reverse
from django.utils.deprecation import MiddlewareMixin
from django.utils.html import format_html
from django.utils.translation import gettext as _

from .ios_app_utils import is_android_native_request

TESTER_GROUP = "Crush Android staging testers"


def enabled():
    return getattr(settings, "DJANGO_ENV", None) == "staging"


def is_tester(user):
    return user.is_active and user.groups.filter(name=TESTER_GROUP).exists()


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
