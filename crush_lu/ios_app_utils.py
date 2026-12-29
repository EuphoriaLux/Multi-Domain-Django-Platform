from urllib.parse import parse_qs

from django.conf import settings

from .mobile_auth import SESSION_KEY as MOBILE_HANDOFF_SESSION_KEY
from .mobile_auth import peek_mobile_handoff_url

# In every request of the Flutter app (``mobile/app``), and in no other app's.
MEMBER_APP_TOKEN = "CrushMember/"


def is_ios_native_request(request, *, include_source=True):
    """Return True when a request is coming from the native iOS shell."""
    if include_source and request.GET.get("source") == "ios_app":
        return True
    if request.META.get("HTTP_X_CRUSH_CLIENT", "").lower() == "ios-app":
        return True
    if "CrushLUApp/" in request.META.get("HTTP_USER_AGENT", ""):
        return True
    if hasattr(request, "session"):
        return request.session.get("crush_ios_app") is True
    return False


def is_app_login_sheet(request):
    """Return True while the browser tab an app signs in through may be asking.

    Any app: the Android shell, the iOS shell and the Flutter app all start at
    ``/api/mobile/<platform>/auth/handoff/``. The limits of the session flag
    described in is_ios_login_sheet apply here too.
    """
    return peek_mobile_handoff_url(request) is not None


def is_ios_login_sheet(request):
    """Return True while the iOS app's login sheet may be the one asking.

    The sheet (ASWebAuthenticationSession) is a plain browser request until
    login completes, marked only by the handoff's session flag. It shares
    Safari's cookies, so after an abandoned sheet Safari carries the flag too,
    for up to 10 minutes. That is why this stays out of is_ios_native_request.
    """
    if peek_mobile_handoff_url(request) is None:
        return False
    return request.session[MOBILE_HANDOFF_SESSION_KEY].get("platform") == "ios"


def is_ios_tracking_suppressed(request):
    """Return True when no tracking tags or consent UI may be served to iOS.

    App Review (guideline 5.1.2) treats GA4, the Meta Pixel and App Insights as
    tracking that needs App Tracking Transparency; the app does not track.
    Covers the native shell and its login sheet.
    """
    return is_ios_native_request(request) or is_ios_login_sheet(request)


def is_android_native_request(request, *, include_source=True):
    """Return True when a request is coming from the native Android shell."""
    if include_source and request.GET.get("source") == "android_app":
        return True
    if request.META.get("HTTP_X_CRUSH_CLIENT", "").lower() == "android-app":
        return True
    if "CrushLUAndroid/" in request.META.get("HTTP_USER_AGENT", ""):
        return True
    if hasattr(request, "session"):
        return request.session.get("crush_android_app") is True
    return False


def is_native_app_request(request):
    return is_ios_native_request(request) or is_android_native_request(request)


def is_member_app_request(request):
    """A page shown inside the Flutter app, which draws its own bars and tabs.

    Its WebView also sends the ``CrushLUApp/`` or ``CrushLUAndroid/`` token, so
    everything that holds for the native shells holds for it too.
    """
    return MEMBER_APP_TOKEN in request.META.get("HTTP_USER_AGENT", "")


def is_ios_device(request):
    """Return True if the user is on an iOS device (native app or browser)."""
    if is_ios_native_request(request):
        return True
    ua = request.META.get("HTTP_USER_AGENT", "").lower()
    return any(device in ua for device in ("iphone", "ipad", "ipod"))


def is_android_device(request):
    """Return True if the user is on an Android device (native app or browser)."""
    if is_android_native_request(request):
        return True
    ua = request.META.get("HTTP_USER_AGENT", "").lower()
    return "android" in ua


def ios_commerce_suppressed(request):
    return is_ios_native_request(request) and not getattr(
        settings, "IOS_NATIVE_COMMERCE_ENABLED", False
    )


def premium_hidden(request):
    """True where Premium must not exist at all: the iOS app while it sells nothing.

    App Review rejected 1.0 (8) on 2026-12-23 (guideline 3.1.1): an app may only
    give access to a paid package bought elsewhere when the same package can be
    bought inside the app (3.1.3(b)). Hiding the buy button is not enough, so
    until the app sells Premium through Apple it neither mentions Premium nor
    unlocks anything Premium pays for. Android keeps its own, looser rule
    (``android_commerce_suppressed``): Google allows apps that only use what was
    bought elsewhere.

    The login sheet counts as the app: its footer links to pages that name
    Premium, so a reviewer could reach the plans from there.
    """
    return not getattr(settings, "IOS_NATIVE_COMMERCE_ENABLED", False) and (
        is_ios_native_request(request) or is_ios_login_sheet(request)
    )


def premium_active_here(request, profile):
    """Is ``profile`` Premium *in this client*? Use it wherever a page decides.

    ``CrushProfile.has_active_premium`` stays the entitlement itself; this adds
    ``premium_hidden``. Real-world perks (a reserved seat at an event) are not
    digital goods and keep reading the entitlement directly.
    """
    return bool(profile and not premium_hidden(request) and profile.has_active_premium)


def android_commerce_suppressed(request):
    return is_android_native_request(request) and not getattr(
        settings, "ANDROID_NATIVE_COMMERCE_ENABLED", False
    )


def native_commerce_suppressed(request):
    return ios_commerce_suppressed(request) or android_commerce_suppressed(request)


def ios_cache_suppressed(request):
    return is_ios_native_request(request) and not getattr(
        settings, "IOS_NATIVE_CACHE_ENABLED", False
    )


def is_ios_native_scope(scope):
    """Return True when an ASGI WebSocket scope comes from the native iOS shell."""
    if not scope:
        return False
    session = scope.get("session")
    if hasattr(session, "get") and session.get("crush_ios_app") is True:
        return True
    query_string = scope.get("query_string", b"")
    if isinstance(query_string, (bytes, bytearray)):
        query_string = query_string.decode("latin-1", errors="ignore")
    if query_string and "ios_app" in parse_qs(query_string).get("source", []):
        return True
    for raw_name, raw_value in scope.get("headers") or ():
        name = raw_name.decode("latin-1", errors="ignore").lower()
        value = raw_value.decode("latin-1", errors="ignore")
        if name == "x-crush-client" and value.lower() == "ios-app":
            return True
        if name == "user-agent" and "CrushLUApp/" in value:
            return True
    return False


def ios_cache_suppressed_scope(scope):
    return is_ios_native_scope(scope) and not getattr(
        settings, "IOS_NATIVE_CACHE_ENABLED", False
    )
