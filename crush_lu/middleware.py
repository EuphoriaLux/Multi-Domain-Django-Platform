"""
Crush.lu Middleware
Handles user activity tracking and PWA detection.
"""

import logging

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from django.db.models import F

logger = logging.getLogger(__name__)

# Paths to skip for activity tracking (static files, API endpoints that shouldn't count as visits)
SKIP_PATHS = (
    "/static/",
    "/media/",
    "/healthz/",
    "/readyz/",
    "/favicon.ico",
    "/robots.txt",
    "/sitemap.xml",
    "/manifest.json",
    "/service-worker.js",
    # Same file for everyone. Reading the session would add "Vary: Cookie" and
    # browsers would stop keeping it.
    "/jsi18n/",
    "/api/",  # API calls shouldn't count as page visits
)
MEMBER_APP_API_PREFIX = "/api/app/"

# Minimum seconds between activity updates (to avoid DB write on every request)
ACTIVITY_UPDATE_INTERVAL = 300  # 5 minutes


def _cache_get_safe(key):
    """Cache read that treats any backend error as a miss.

    django_redis already swallows exceptions via IGNORE_EXCEPTIONS on
    production, but this keeps the middleware resilient against any
    backend that doesn't — a cache outage must never silently stop
    activity tracking; worst case we fall through to the DB path.
    """
    try:
        return cache.get(key)
    except Exception as e:  # noqa: BLE001 — defensive breadth
        logger.debug("activity cache read failed (%s); falling back to DB path", e)
        return None


def _cache_set_safe(key, value, ttl):
    try:
        cache.set(key, value, ttl)
    except Exception as e:  # noqa: BLE001
        logger.debug("activity cache write failed (%s); ignoring", e)


class BrowserAddressMiddleware:
    """``/browser/en/…`` is another address of the page ``/en/…``.

    The Flutter app opens some pages in the phone's browser: a call, a download, a
    page to print. Android hands every address that the app claims back to the app,
    also after a redirect, and the member would never see the page. No app claims
    an address that begins with ``/browser/``.
    """

    PREFIX = "/browser"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if settings.MEMBER_APP_API_ENABLED and self.is_one(request.path_info):
            path = request.path_info.removeprefix(self.PREFIX)
            request.path = request.path_info = path
        return self.get_response(request)

    @classmethod
    def is_one(cls, path):
        return path.startswith(f"{cls.PREFIX}/")


class FunnelDeliveryMiddleware:
    """Settle the funnel events a page claimed (services/funnel_events.py).

    ``{% funnel_events %}`` only claims events while the template renders.
    They are deleted here once the response exists with a status below 500;
    a failed page releases them for the member's next page. Django turns a
    view or template exception into a 500 response before it reaches this
    layer, so the ``except`` branch only covers an exception that escapes
    that conversion.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from crush_lu.services import funnel_events

        try:
            response = self.get_response(request)
        except Exception:
            funnel_events.acknowledge(request, delivered=False)
            raise
        funnel_events.acknowledge(request, delivered=response.status_code < 500)
        return response


class UserActivityMiddleware:
    """
    Middleware to track user activity for Crush.lu.

    Features:
    - Updates last_seen timestamp (throttled to every 5 minutes)
    - Increments total_visits counter
    - Detects PWA usage via Sec-Fetch-Mode header or display-mode media query
    - Updates last_pwa_visit for PWA users

    Performance considerations:
    - Only processes authenticated users
    - Skips static files, API endpoints, and health checks
    - Throttles DB updates to every 5 minutes per user
    - Uses F() expression for atomic counter increment
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Process response first
        response = self.get_response(request)

        # Skip certain paths BEFORE checking auth - avoids unnecessary DB connections
        path = request.path
        # The member app's own screens are visits, although they are /api/ calls.
        if any(path.startswith(skip) for skip in SKIP_PATHS) and not path.startswith(
            MEMBER_APP_API_PREFIX
        ):
            return response

        # Only track authenticated users on Crush.lu domain
        if not request.user.is_authenticated:
            return response

        # Check if this is a Crush.lu request (domain routing)
        # Skip if not on crush.lu domain
        host = request.get_host().lower()
        if not ("crush" in host or "localhost" in host or "127.0.0.1" in host):
            return response

        # Update user activity
        self._update_activity(request)

        return response

    def _update_activity(self, request):
        """
        Update user activity record.
        Throttled to avoid excessive DB writes.
        """
        from .models import UserActivity

        try:
            user = request.user
            now = timezone.now()

            # Per-day activity rollup — recorded independently of the last_seen
            # throttle below, so the first request of each new calendar day is
            # always captured (even mid-session across midnight). Drives a stable
            # WAU in the weekly KPI snapshot regardless of when the job runs.
            self._record_daily_activity(request, user, now)

            # Cache-gated throttle: if we updated this user within the interval,
            # skip the DB roundtrip entirely. Previously get_or_create() ran on
            # every request even when no write was needed.
            cache_key = f"user_activity:last_seen:{user.pk}"
            if _cache_get_safe(cache_key):
                return

            activity, created = UserActivity.objects.get_or_create(
                user=user,
                defaults={
                    "last_seen": now,
                    "total_visits": 1,
                },
            )

            if created:
                _cache_set_safe(cache_key, 1, ACTIVITY_UPDATE_INTERVAL)
                logger.debug(f"Created UserActivity for {user.username}")
                return

            # Double-check against the DB timestamp in case cache was cold but
            # another worker updated recently.
            time_since_last = (now - activity.last_seen).total_seconds()
            if time_since_last < ACTIVITY_UPDATE_INTERVAL:
                _cache_set_safe(
                    cache_key,
                    1,
                    ACTIVITY_UPDATE_INTERVAL - int(time_since_last),
                )
                return

            # Detect PWA usage
            is_pwa = self._detect_pwa(request)

            activity.last_seen = now

            # Increment visit counter atomically
            # We need to use update() for F() expression
            UserActivity.objects.filter(pk=activity.pk).update(
                last_seen=now, total_visits=F("total_visits") + 1
            )

            # Handle PWA-specific updates separately (can't mix with F())
            if is_pwa:
                UserActivity.objects.filter(pk=activity.pk).update(
                    is_pwa_user=True, last_pwa_visit=now
                )
                logger.debug(f"PWA visit recorded for {user.username}")

            _cache_set_safe(cache_key, 1, ACTIVITY_UPDATE_INTERVAL)

        except Exception as e:
            # Don't let activity tracking break the request
            logger.warning(f"Error updating user activity: {e}")

    def _record_daily_activity(self, request, user, now):
        """Record one ``DailyUserActivity`` row per user per local day (issue #523).

        Cache-gated on its own per-day key so the DB is touched at most once per
        user per day — *except* to upgrade ``was_pwa`` the first time a PWA
        request lands after an earlier browser hit that same day. The cached
        value tracks whether the day's row is already PWA-flagged (``"pwa"``)
        or only browser-seen (``"seen"``) so a later PWA visit isn't skipped.

        Uses ``localdate()`` (Europe/Luxembourg) so the row's date matches the
        ``__date`` window the weekly KPI snapshot filters on. PWA detection here
        uses the DB-free request signals only (not the sticky "ever installed"
        flag) so ``was_pwa`` means "actually used the PWA that day".
        """
        from .models import DailyUserActivity

        try:
            today = timezone.localdate(now)
            daily_key = f"user_activity:daily:{user.pk}:{today.isoformat()}"
            cached = _cache_get_safe(daily_key)
            pwa_now = self._is_pwa_request(request)

            # Already fully recorded (incl. PWA), or recorded and this isn't a
            # PWA request that would add anything — nothing to do.
            if cached == "pwa" or (cached == "seen" and not pwa_now):
                return

            row, _created = DailyUserActivity.objects.get_or_create(
                user=user,
                activity_date=today,
                defaults={"was_pwa": pwa_now},
            )
            if pwa_now and not row.was_pwa:
                DailyUserActivity.objects.filter(pk=row.pk).update(was_pwa=True)

            # Hold the key until local midnight so we don't re-query all day; the
            # key is date-scoped, so the next day always misses and writes afresh.
            local_now = timezone.localtime(now)
            end_of_day = local_now.replace(hour=23, minute=59, second=59, microsecond=0)
            ttl = max(60, int((end_of_day - local_now).total_seconds()))
            _cache_set_safe(
                daily_key, "pwa" if (pwa_now or row.was_pwa) else "seen", ttl
            )

        except Exception as e:  # noqa: BLE001 — never break the request
            logger.warning(f"Error recording daily activity: {e}")

    def _is_pwa_request(self, request):
        """DB-free signals that THIS request came from the installed PWA.

        Recognizes the manifest launch marker (``start_url`` is ``/?source=pwa``
        — see ``views_pwa.py``), the ``X-PWA-Mode`` header a service worker can
        add to same-origin fetches, the legacy ``?pwa=1`` param, and a session
        flag if one is set. None touch the database, so this is cheap to call on
        every request. The ``/api/push/mark-pwa-user/`` call that sets the sticky
        ``is_pwa_user`` flag is under ``SKIP_PATHS``, so it can't be the signal
        here — the launch marker is what a same-day PWA open carries.
        """
        if request.headers.get("X-PWA-Mode") == "standalone":
            return True
        if request.GET.get("source") == "pwa" or request.GET.get("pwa") == "1":
            return True
        if request.session.get("is_pwa_user"):
            return True
        return False

    def _detect_pwa(self, request):
        """
        Detect if the request is from an installed PWA.

        Combines the DB-free per-request signals (``_is_pwa_request``) with the
        sticky "user has ever used the installed PWA" flag on UserActivity.

        Returns:
            bool: True if request appears to be from PWA
        """
        if self._is_pwa_request(request):
            return True

        # Sticky fallback: user already known as a PWA user.
        try:
            if hasattr(request.user, "activity") and request.user.activity.is_pwa_user:
                return True
        except Exception:
            pass

        return False


class PracticeModeGuardMiddleware:
    """Coach playground: switch off risky account actions for practice members.

    A practice member (test.crush.lu only) must not change its email or
    password, delete or merge itself, verify a phone number (that would send
    a real SMS and store a dialable number) or link LuxID or any other
    social account (``?process=connect`` on a provider's login URL). Does
    nothing off staging or for anyone else.
    Spec: ai-memory-hub/specs/2026-11-13-crush-coach-playground.md
    """

    BLOCKED_URL_NAMES = frozenset(
        {
            "account_email",
            "account_change_password",
            "account_set_password",
            "socialaccount_connections",
            "luxid_login",
            "luxid_callback",
            "disconnect_social_account",
            "set_password",
            "delete_account",
            "delete_crushlu_profile",
            "merge_accounts_confirm",
            "onboarding_phone",
            "api_phone_mark_verified",
            "api_phone_whatsapp_send",
            "api_phone_whatsapp_verify",
            "api_ios_luxid_phone",
            "api_ios_luxid_phone_open",
        }
    )
    #: Pages a practice member may look at but not submit (their POST erases
    #: the account through the GDPR erasure services).
    BLOCKED_POST_URL_NAMES = frozenset({"gdpr_data_management"})

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    @staticmethod
    def _social_connect(request, url_name):
        """A provider login URL used to link a social account (any provider)."""
        if not url_name or not url_name.endswith(("_login", "_login_by_token")):
            return False
        process = request.GET.get("process")
        if process is None and request.method == "POST":
            process = request.POST.get("process")
        return process == "connect"

    def process_view(self, request, view_func, view_args, view_kwargs):
        return self.refusal(request, getattr(request, "resolver_match", None))

    @classmethod
    def refusal(cls, request, match):
        """The answer when the page at ``match`` is switched off, else None. The
        member app asks for the page that a screen stands for."""
        from crush_lu.services.staging_playground import playground_enabled

        if match is None or not playground_enabled():
            return None
        blocked = (
            match.url_name in cls.BLOCKED_URL_NAMES
            or (
                request.method == "POST"
                and match.url_name in cls.BLOCKED_POST_URL_NAMES
            )
            or cls._social_connect(request, match.url_name)
        )
        if not blocked:
            return None
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated:
            return None
        from crush_lu.services.playground_practice import practice_link_for

        if practice_link_for(user) is None:
            return None
        from django.contrib import messages
        from django.http import JsonResponse
        from django.shortcuts import redirect
        from django.utils import translation
        from django.utils.translation import gettext as _

        if match.url_name.startswith("api_"):
            return JsonResponse({"error": "practice_member"}, status=403)
        # Language-neutral pages (/accounts/...) run in English: answer in the
        # member's language instead, as the page they came from did.
        language = translation.get_language_from_path(
            request.path_info
        ) or cls._member_language(user)
        with translation.override(language or translation.get_language()):
            messages.info(
                request,
                _("This is a practice member, so that action is switched off."),
            )
            return redirect("crush_lu:dashboard")

    @staticmethod
    def _member_language(user):
        from django.conf import settings

        from crush_lu.models import CrushProfile

        language = (
            CrushProfile.objects.filter(user_id=user.pk)
            .values_list("preferred_language", flat=True)
            .first()
        )
        supported = {code for code, _name in settings.LANGUAGES}
        return language if language in supported else None


class PlaygroundSSOFreshnessMiddleware:
    """Coach playground: re-check crush.lu at least every 7 days (staging only).

    A staging coach account linked to crush.lu (``PlaygroundAccount`` kind
    ``coach``) keeps coach and staff rights only while its session holds a
    crush.lu sign-in from the last 7 days. Older or missing: the session is
    signed out and sent through crush.lu again, which also switches the
    staging coach off when crush.lu no longer says "active coach". Sessions
    renew themselves, so this has to be checked on every request, not only
    on the playground pages. Does nothing unless the staging side of the
    sign-in is configured.
    Spec: ai-memory-hub/specs/2026-11-13-crush-coach-playground.md
    """

    EXEMPT_PREFIXES = (
        "/coach-playground/sso/",
        "/api/auth/coach-playground/",
        "/static/",
        "/healthz/",
        "/readyz/",
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self._stale_coach_redirect(request) or self.get_response(request)

    def _stale_coach_redirect(self, request):
        from crush_lu.services import playground_sso as sso

        if not sso.consumer_enabled():
            return None
        # Every host, not only test.crush.lu: a session cookie can be
        # replayed on any host of this app.
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated:
            return None
        if request.path.startswith(self.EXEMPT_PREFIXES):
            return None
        from crush_lu.models import PlaygroundAccount

        if not PlaygroundAccount.objects.filter(
            user_id=user.pk, kind=PlaygroundAccount.KIND_COACH
        ).exists():
            return None
        if sso.signed_in_recently(request.session):
            return None

        from django.contrib.auth import logout
        from django.shortcuts import redirect
        from django.urls import NoReverseMatch, reverse

        from . import native_staging
        from .ios_app_utils import is_android_native_request, is_ios_native_request

        # The app intercepts /login/ and opens its sign-in browser. Starting
        # SSO inside the WebView would leave its pending state in the wrong jar.
        native_app = native_staging.enabled() and (
            is_android_native_request(request, include_source=False)
            or is_ios_native_request(request, include_source=False)
        )
        logger.info("Coach playground: staging coach %s must sign in again", user.pk)
        logout(request)
        try:
            # The sign-in route exists only in the crush.lu URLconf.
            start = reverse(
                "coach_playground_sso_start", urlconf=getattr(request, "urlconf", None)
            )
        except NoReverseMatch:
            return redirect("/")
        if native_app:
            return redirect(reverse("crush_lu:login", urlconf=request.urlconf))
        if request.method == "GET":
            app = native_staging.handoff_app(request.get_full_path())
            if app:
                # The browser reached us with an expired coach session, before
                # the handoff view had a chance to remember the return path.
                from .mobile_auth import stash_mobile_handoff

                _base, challenge = native_staging.split_challenge(
                    request.get_full_path()
                )
                stash_mobile_handoff(request, app.platform, app.callback, challenge)
            return redirect(sso.sign_in_again_url(request, start))
        return redirect(start)
