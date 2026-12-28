# azureproject/middleware.py
"""
Custom middleware for multi-domain Django application.

This module contains middleware for:
- Health check bypass (Azure App Service)
- Safe site detection (auto-creates missing Site objects)
- Domain-based URL routing
- Admin language forcing
- Sliding session renewal
- Custom CSRF failure handling
"""

import logging
import threading

from django.conf import settings
from django.contrib.auth import SESSION_KEY
from django.core.cache import cache
from django.db import IntegrityError, router
from django.utils import timezone, translation
from django.http import HttpResponse, HttpResponseForbidden, JsonResponse
from django.contrib.sites.models import Site

from .domains import (
    DOMAINS,
    DEV_HOSTS,
    DEV_DEFAULT,
    PRODUCTION_DEFAULT,
    get_domain_config,
)

logger = logging.getLogger(__name__)


class CookieConsentFlagSyncMiddleware:
    """Mirror choices made through django-cookie-consent's own forms.

    The banner writes readable per-group flags before its fetch requests.
    Those requests carry X-Cookie-Consent-Fetch and must not get a late
    Set-Cookie that can undo a newer choice made in the same tab.
    """

    PATH_ACTIONS = {"/cookies/accept/": "accept", "/cookies/decline/": "decline"}
    GROUPS = {"analytics", "marketing"}

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        action = self.PATH_ACTIONS.get(request.path)
        if (
            request.method != "POST"
            or action is None
            or request.headers.get("X-Cookie-Consent-Fetch")
            or "cookie_consent" not in response.cookies
        ):
            return response

        from cookie_consent.forms import ProcessCookiesForm

        form = ProcessCookiesForm(data=request.POST)
        if not form.is_valid():
            return response
        groups = self.GROUPS.intersection(
            group.varname for group in form.get_cookie_groups()
        )
        if not groups:
            return response

        from cookie_consent.cache import get_cookie_group

        for name in groups:
            if action == "decline":
                value = "decline"
            else:
                group = get_cookie_group(name)
                if group is None:
                    continue
                value = f"accept:{group.get_version() or ''}"
            response.set_cookie(
                f"cookie_consent_{name}",
                value,
                max_age=365 * 24 * 60 * 60,
                secure=settings.SESSION_COOKIE_SECURE,
                samesite="Lax",
            )
        return response


def _safe_cache_set(key, value, timeout=300):
    """
    Safely set a cache value, handling race conditions with DatabaseCache.

    When using Django's DatabaseCache backend, concurrent requests trying to
    cache the same key can cause IntegrityError (duplicate key). This helper
    catches that exception since it's benign - another request already cached
    the value.

    We use a broad exception catch with error message inspection because:
    1. Django's IntegrityError doesn't always wrap psycopg2's UniqueViolation
    2. The raw psycopg2 exception can propagate in edge cases (connection pooling,
       transaction states, etc.)
    3. Different database backends may raise different exception types
    """
    try:
        cache.set(key, value, timeout)
    except Exception as e:
        # Check if this is a duplicate key error (race condition)
        error_name = type(e).__name__.lower()
        error_str = str(e).lower()

        is_duplicate_key = (
            "integrity" in error_name
            or "unique" in error_name
            or "duplicate" in error_str
            or "already exists" in error_str
        )

        if is_duplicate_key:
            # Race condition: another request already cached this key
            # This is fine - the value is cached, just not by us
            logger.debug(f"Cache race condition for key {key}: {type(e).__name__}")
        else:
            # Re-raise unexpected exceptions
            raise


# Site lookups are cached as a dict of scalars, never as the model instance.
# A pickled model instance records the Django version that wrote it, and
# reading it back under any other version emits
# "RuntimeWarning: Pickled model instance's Django version X does not match
# the current version Y" on every request until the key expires — seen on the
# staging slot right after the 6.0.8 -> 6.1 deploy, and due again on prod at
# every future swap that carries a Django bump. Primitives are version-neutral.
#
# The key carries a format version so that the code which cached whole
# instances under the un-suffixed keys never reads this shape, and this code
# never reads its pickles — both directions matter, because a deploy or a slot
# reswap briefly runs old and new code against the same Redis DB.
SITE_CACHE_FORMAT = 2
SITE_CACHE_TIMEOUT = 300  # 5 minutes, so Site edits are picked up


def _site_cache_key(name):
    return f"{name}:v{SITE_CACHE_FORMAT}"


def _cache_site(cache_key, site):
    _safe_cache_set(
        cache_key,
        {"id": site.pk, "domain": site.domain, "name": site.name},
        SITE_CACHE_TIMEOUT,
    )


def _site_from_cache(cache_key):
    """Rebuild a Site from its cached scalars; anything else is a miss."""
    cached = cache.get(cache_key)
    if not isinstance(cached, dict):
        return None
    try:
        site = Site(id=cached["id"], domain=cached["domain"], name=cached["name"])
    except KeyError:
        return None
    # Mirror Model.from_db() so the instance behaves like a fetched row
    # (no INSERT on save, refresh_from_db knows its alias).
    site._state.adding = False
    site._state.db = router.db_for_read(Site)
    return site


# Site.name allows 50 characters while Site.domain allows 100, so a name
# derived from a long host has to be trimmed. PostgreSQL rejects the oversized
# value; SQLite silently accepts it, so tests alone would not catch this.
SITE_NAME_MAX_LENGTH = Site._meta.get_field("name").max_length


def _expected_site_name(config, fallback_host):
    """The display name a Site should carry, from config or its own domain."""
    name = (config or {}).get("name") or fallback_host.title()
    return name[:SITE_NAME_MAX_LENGTH]


def _ensure_site_name(site, expected_name):
    """Persist a display name onto a Site whose stored name is blank.

    allauth builds its subjects from ``current_site.name``, so a blank one
    ships "Welcome to  — please confirm your email" and "Confirm your email
    address on". Returns True when ``site.name`` changed, so callers that hold
    a cached copy know to refresh it.
    """
    if (site.name or "").strip():
        return False

    # The instance may have been rebuilt from the cache, which can be up to
    # SITE_CACHE_TIMEOUT stale. Re-read before writing, so a name an operator
    # or another worker set in the meantime is adopted rather than clobbered
    # by the derived fallback. Only reached when the name in hand is blank, so
    # a healthy Site still costs no query.
    stored = Site.objects.filter(pk=site.pk).only("name").first() if site.pk else None
    if stored is None:
        # The row is gone; nothing to repair, and save() would fail.
        return False
    if (stored.name or "").strip():
        site.name = stored.name
        return True

    site.name = expected_name
    # _site_from_cache() mirrors Model.from_db(), so a cache-built instance
    # UPDATEs here rather than INSERTing a duplicate.
    site.save(update_fields=["name"])
    logger.info(
        f"SafeCurrentSiteMiddleware: Repaired empty Site.name "
        f"for {site.domain} -> {expected_name!r}"
    )
    return True


class LoginPostDebugMiddleware:
    """
    Debug middleware to log ALL POST requests to /login/ BEFORE CSRF processing.

    This helps diagnose if 403 errors come from CSRF middleware or elsewhere.
    MUST be placed BEFORE CsrfViewMiddleware in MIDDLEWARE list.

    SECURITY: Only active in DEBUG mode to prevent information disclosure in production.
    """

    def __init__(self, get_response):
        self.get_response = get_response
        # Cache DEBUG setting at init time
        from django.conf import settings

        self.debug_enabled = settings.DEBUG

    def __call__(self, request):
        # Skip all logging in production (DEBUG=False)
        if not self.debug_enabled:
            return self.get_response(request)

        # Log ALL POSTs to /login/ before any processing
        if request.method == "POST" and request.path == "/login/":
            logger.warning(
                f"[PRE-CSRF-DEBUG] POST /login/ ENTERING - "
                f"has_csrf_cookie={'csrftoken' in request.COOKIES}, "
                f"origin={request.META.get('HTTP_ORIGIN', 'None')}, "
                f"host={request.get_host()}"
            )

        response = self.get_response(request)

        # Log response AFTER processing
        if request.method == "POST" and request.path == "/login/":
            logger.warning(
                f"[PRE-CSRF-DEBUG] POST /login/ RESPONSE - "
                f"status={response.status_code}, "
                f"content_length={len(response.content) if hasattr(response, 'content') else 'N/A'}"
            )

        return response


def csrf_failure_view(request, reason=""):
    """
    Custom CSRF failure view with detailed logging.

    This helps diagnose CSRF issues by logging:
    - Request path and method
    - Origin and Referer headers
    - CSRF cookie presence
    - Session cookie presence
    - User agent
    - Content type, content length, and whether an X-CSRFToken header was
      sent (presence only). Together they tell "a form body Django could not
      read" apart from "a script POST that carried no token at all" (iOS
      Safari "CSRF token missing" reports, 2026-09).

    Never log the body, the token value, or any other user-supplied field.
    """
    content_type = request.META.get("CONTENT_TYPE") or "None"
    content_length = request.META.get("CONTENT_LENGTH") or "None"
    logger.error(
        f"[CSRF FAILURE] path={request.path}, method={request.method}, "
        f"reason={reason}, "
        f"origin={request.META.get('HTTP_ORIGIN', 'None')}, "
        f"referer={request.META.get('HTTP_REFERER', 'None')}, "
        f"has_csrf_cookie={'csrftoken' in request.COOKIES}, "
        f"has_session={'sessionid' in request.COOKIES}, "
        f"has_csrf_header={settings.CSRF_HEADER_NAME in request.META}, "
        f"content_type={content_type[:100]}, "
        f"content_length={content_length[:20]}, "
        f"host={request.get_host()}, "
        f"user_agent={request.META.get('HTTP_USER_AGENT', 'None')[:160]}"
    )

    return HttpResponseForbidden(
        f"CSRF verification failed. Reason: {reason}. "
        f"Please refresh the page and try again.",
        content_type="text/plain",
    )


class HealthCheckMiddleware:
    """
    Bypass all middleware and Sites framework for health check endpoints.

    This prevents Azure health checks from failing due to missing Site objects.
    MUST be placed FIRST in MIDDLEWARE list.

    /healthz/ is a static liveness probe (Azure Health Check pings it per
    instance — keep it instant and dependency-free). /readyz/ runs the deep
    readiness checks (DB, migrations, Redis, storage) and is the slot-swap
    warm-up gate via WEBSITE_SWAP_WARMUP_PING_PATH.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if getattr(settings, "PRODUCTION_HOST_VALIDATION", False):
            from .host_validation import validate_production_request_host

            validate_production_request_host(request)

        # Immediately return OK for health checks, bypassing all other middleware
        if request.path in ["/healthz/", "/healthz"]:
            return HttpResponse("OK", status=200, content_type="text/plain")
        if request.path in ["/readyz/", "/readyz"]:
            from azureproject.readiness import build_info, run_readiness_checks

            all_passed, results = run_readiness_checks()
            payload = {"status": "ok" if all_passed else "fail", "checks": results}
            build = build_info()
            if build:
                payload["build"] = build
            return JsonResponse(payload, status=200 if all_passed else 503)
        return self.get_response(request)


_runtime_logging_canary_done = False
# Sync middleware under an ASGI worker runs in a thread pool, so two requests
# arriving together on a cold worker really can both read the flag as False.
# A bare check-then-set makes "once per worker" true only most of the time.
_runtime_logging_canary_lock = threading.Lock()


class RuntimeLoggingCanaryMiddleware:
    """Prove, from the request path, whether log records reach App Insights.

    The boot canary in ``azureproject.apps`` cannot answer that question. It is
    emitted inside ``AppConfig.ready()`` on the line after the OTel handler is
    attached, so all it ever showed was that the handler worked in that
    instant — which is the one instant it does work. Measured 2026-08-07
    against the live workspace: over 96 hours BOTH slots had exported nothing
    but those two boot lines. Zero runtime log records against 6,822
    production requests, and one exception in fourteen days, while span
    telemetry poured in (49,483 dependencies). The canary written to catch
    exactly this ("`traces` and `exceptions` empty for 7+ days while `requests`
    kept flowing", per its own docstring) had been reporting green throughout.

    A probe that runs in a different process phase from the traffic it vouches
    for certifies nothing. This one runs where the traffic runs.

    Fires once per worker — gunicorn recycles each worker every ~5000 requests
    (``--max-requests`` in startup.sh), so it re-asserts periodically rather
    than once for the life of the instance, at a cost of one record per
    worker life.

    It does two things:

    1. Re-attaches the OTel handler when it has gone missing. Idempotent, and
       a real repair for the failure mode where something strips root's
       handlers after ``ready()``: every later record in this worker then
       exports, instead of being dropped for the worker's whole life.
    2. Emits ONE record naming the handlers actually on root.

    ERROR level on purpose. The console handler is ERROR-only, so this reaches
    stderr and the Azure Log Stream even when the OTel export path is dead —
    and reading the two together is what localises the fault:

    * in the log stream but NOT in ``AppTraces`` → records are emitted and
      dropped on export
    * in neither → they never reached a handler at all
    * in both → runtime logging works

    No ``exc_info``: an exception record would land in ``AppExceptions``, and
    the whole point is to test the path ``AppTraces`` rows travel.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        global _runtime_logging_canary_done
        # Double-checked: the unlocked read keeps every request after the first
        # off the lock entirely, and the second read inside it is what makes
        # "once per worker" actually true rather than usually true.
        if not _runtime_logging_canary_done:
            with _runtime_logging_canary_lock:
                if not _runtime_logging_canary_done:
                    # Set before emitting, not after. If the emit raises, this
                    # must not retry on every subsequent request — a diagnostic
                    # that fails loudly once is useful, one that fails loudly
                    # forever is an outage of its own.
                    _runtime_logging_canary_done = True
                    self._emit()
        return self.get_response(request)

    @staticmethod
    def _emit():
        try:
            from azureproject.telemetry_config import (
                attach_otel_logging_handler_to_root,
            )

            root = logging.getLogger()
            before = [type(h).__name__ for h in root.handlers]
            attached = attach_otel_logging_handler_to_root()
            after = [type(h).__name__ for h in root.handlers]
            logger.error(
                "Runtime logging canary: root handlers before=%s after=%s "
                "level=%s attach_ok=%s — if this line is in the log stream but "
                "not in App Insights AppTraces, log export is broken.",
                before,
                after,
                logging.getLevelName(root.level),
                attached,
            )
        except Exception as exc:  # a diagnostic must never take a request down
            logger.error("Runtime logging canary failed: %s", exc)


class AuthRateLimitMiddleware:
    """
    Rate limiting middleware for sensitive authentication endpoints.

    Applies rate limiting to:
    - Password reset requests (allauth's /accounts/password/reset/)

    This middleware runs early to block abuse before hitting the view.
    Uses DRF throttle classes for consistent rate limiting behavior.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Only apply to POST requests on specific paths
        if request.method == "POST":
            if "/accounts/password/reset/" in request.path:
                return self._check_password_reset_limit(request)

        return self.get_response(request)

    def _check_password_reset_limit(self, request):
        """Check rate limit for password reset requests."""
        try:
            from django.contrib.auth.models import AnonymousUser
            from django.shortcuts import render
            from django.urls import set_urlconf
            from django.utils.translation import gettext as _

            from crush_lu.throttling import PasswordResetRateThrottle
            from crush_lu.rate_limit_utils import humanize_wait_seconds

            throttle = PasswordResetRateThrottle()
            if not throttle.allow_request(request, None):
                wait = throttle.wait()
                logger.warning(
                    f"[RATE-LIMIT] Password reset rate limit exceeded for IP: "
                    f"{throttle.get_ident(request)}"
                )
                wait_message = humanize_wait_seconds(wait)

                # UX Wave 3 · WP3 review (P1): password reset is mounted via
                # base_patterns on every domain (see urls_shared.py and each
                # urls_<domain>.py), not just crush.lu, but
                # crush_lu/rate_limited.html extends crush_lu/base.html and
                # its {% url 'crush_lu:...' %} tags only resolve under the
                # crush urlconf. Rendering it under another host's urlconf
                # (power-up.lu, arborist.lu,
                # portal.powerup.lu, ...) raised NoReverseMatch and turned
                # this 429 into a 500. Only the crush host gets the branded
                # page; every other host gets a domain-neutral fallback that
                # references no app-specific URL names.
                urlconf = getattr(request, "urlconf", None)
                if urlconf == DOMAINS["crush.lu"]["urlconf"]:
                    # UX Wave 3 · WP3 (finding 2-04): branded, translated
                    # page instead of a bare English text/plain response -
                    # there's no form here to re-render inline, unlike
                    # login/signup.
                    #
                    # This middleware runs before AuthenticationMiddleware
                    # (it must stay ahead of CsrfViewMiddleware), so
                    # request.user doesn't exist yet and the
                    # crush_user_context processor would crash on it. A
                    # password-reset request is always anonymous in
                    # practice; stand in the same object
                    # AuthenticationMiddleware would eventually set.
                    if not hasattr(request, "user"):
                        request.user = AnonymousUser()
                    # Short-circuiting here means the handler's own
                    # resolve_request() (which normally does this) never
                    # runs, so {% url %} in the template would resolve
                    # against ROOT_URLCONF instead of the per-domain
                    # urlconf DomainURLRoutingMiddleware already set on the
                    # request.
                    set_urlconf(urlconf)
                    response = render(
                        request,
                        "crush_lu/rate_limited.html",
                        {"wait_message": wait_message},
                        status=429,
                    )
                else:
                    message = _("Too many attempts. Please try again in %(wait)s.") % {
                        "wait": wait_message
                    }
                    response = HttpResponse(
                        message, content_type="text/plain; charset=utf-8", status=429
                    )
                response["Retry-After"] = str(int(wait))
                return response
        except ImportError:
            # crush_lu not available, skip rate limiting
            pass

        return self.get_response(request)


class SafeCurrentSiteMiddleware:
    """
    Safe replacement for django.contrib.sites.middleware.CurrentSiteMiddleware.

    Instead of raising Site.DoesNotExist, this middleware:
    1. Tries to find a matching Site by domain
    2. Auto-creates a Site entry if none exists
    3. Falls back to SITE_ID=1 if auto-creation fails

    This prevents 500 errors from Azure health checks and unknown hosts.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from azureproject.domains import DEV_DOMAIN_MAPPINGS

        # Map dev domains for Sites framework (e.g., crush.localhost -> crush.lu)
        host = request.get_host().split(":")[0].lower()
        if host in DEV_DOMAIN_MAPPINGS:
            mapped_host = DEV_DOMAIN_MAPPINGS[host]
            # Store original host for reference
            request._original_http_host = request.META.get("HTTP_HOST", "")
            port = request.get_port()
            request.META["HTTP_HOST"] = (
                f"{mapped_host}:{port}" if port != "80" else mapped_host
            )

        # Set request.site safely
        request.site = self._get_site(request)

        # Populate Django's SITE_CACHE so allauth's get_current_site()
        # finds the site without re-querying the DB (which can raise DoesNotExist)
        from django.contrib.sites.models import SITE_CACHE

        if request.site:
            SITE_CACHE[host] = request.site

        return self.get_response(request)

    def _get_site(self, request):
        """Get or create Site for the current request host.

        Uses caching to avoid repeated database queries for the same domain.
        Cache expires after 5 minutes to pick up any Site changes.
        Note: Dev domain mappings are handled in __call__ before this is called.
        """
        host = request.get_host().split(":")[0].lower()

        # Skip internal Azure IPs - use default site
        if host.startswith("169.254."):
            return self._get_default_site()

        # Normalize www domains to canonical (non-www) domain
        # This avoids creating duplicate Site objects for www variants
        canonical_host = host[4:] if host.startswith("www.") else host

        # Look up the expected display name from the config. Every branch
        # below repairs a blank Site.name with it, so allauth never renders
        # subjects like "Welcome to  — please confirm your email", however
        # the row was created and whether or not it came from the cache.
        config = get_domain_config(
            host
        )  # Use original host for config lookup (aliases)
        expected_name = _expected_site_name(config, canonical_host)

        # Check cache first (using canonical host)
        cache_key = _site_cache_key(f"site_by_domain:{canonical_host}")
        site = _site_from_cache(cache_key)
        if site is not None:
            if _ensure_site_name(site, expected_name):
                # Refresh the entry, or the blank name is served (and
                # re-written) on every request for the rest of the TTL.
                _cache_site(cache_key, site)
            return site

        try:
            # Try exact domain match first (canonical)
            site = Site.objects.get(domain__iexact=canonical_host)
            _ensure_site_name(site, expected_name)
            _cache_site(cache_key, site)
            return site
        except Site.DoesNotExist:
            pass

        # Check if this is a known domain from our config
        if config:
            # Auto-create Site for canonical domain only
            site, created = Site.objects.get_or_create(
                domain=canonical_host, defaults={"name": expected_name}
            )
            if created:
                logger.info(
                    f"SafeCurrentSiteMiddleware: Auto-created Site for {canonical_host}"
                )
            else:
                # get_or_create ignores defaults for a row that already
                # exists, so a blank name on it still needs repairing.
                _ensure_site_name(site, expected_name)
            _cache_site(cache_key, site)
            return site

        # For Azure hostnames, dev hosts, and unknown hosts - use default
        return self._get_default_site()

    @staticmethod
    def _default_site_name(site):
        """Display name for a default Site, derived from its own domain.

        This path serves Azure health checks, *.azurewebsites.net and any
        unknown host, so there is no request domain to key the config on --
        the row's own domain is the only thing available.
        """
        return _expected_site_name(get_domain_config(site.domain), site.domain)

    def _get_default_site(self):
        """Get a default Site, falling back gracefully if pk=1 doesn't exist.

        Uses caching to avoid repeated database queries.
        Cache expires after 5 minutes to pick up any Site changes.

        Fallback order:
        1. Try Site pk=1 (Django's default SITE_ID)
        2. Try any existing Site (first by pk)
        3. Create a new Site with a unique domain as last resort
        """
        cache_key = _site_cache_key("site_default")
        site = _site_from_cache(cache_key)
        if site is not None:
            if _ensure_site_name(site, self._default_site_name(site)):
                _cache_site(cache_key, site)
            return site

        # Try pk=1 first (Django's default SITE_ID)
        try:
            site = Site.objects.get(pk=1)
            _ensure_site_name(site, self._default_site_name(site))
            _cache_site(cache_key, site)
            return site
        except Site.DoesNotExist:
            pass

        # Fallback: get any existing site
        site = Site.objects.order_by("pk").first()
        if site:
            logger.info(
                f"SafeCurrentSiteMiddleware: Using existing Site pk={site.pk} as default"
            )
            _ensure_site_name(site, self._default_site_name(site))
            _cache_site(cache_key, site)
            return site

        # Last resort: create a site with a guaranteed-unique domain
        # Using a timestamp-based domain to avoid conflicts
        import time

        fallback_domain = f"default-{int(time.time())}.local"
        try:
            site = Site.objects.create(domain=fallback_domain, name="Default Site")
            logger.warning(
                f"SafeCurrentSiteMiddleware: Created fallback Site with domain {fallback_domain}"
            )
            _cache_site(cache_key, site)
            return site
        except IntegrityError:
            # Even this failed - return whatever exists
            site = Site.objects.first()
            if site:
                _cache_site(cache_key, site)
                return site
            raise RuntimeError("Cannot create or find any Site object")


class ForceAdminToEnglishMiddleware:
    """
    Force all admin interfaces to use English language.

    This ensures a consistent admin experience regardless of user's
    language preference settings. Covers standard Django admin and
    all custom platform admin panels.
    """

    ADMIN_PATHS = (
        "/admin/",
        "/crush-admin/",
        "/power-admin/",
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if any(request.path.startswith(p) for p in self.ADMIN_PATHS):
            translation.activate("en")
            request.LANGUAGE_CODE = "en"
        return self.get_response(request)


class AdminLanguagePrefixRedirectMiddleware:
    """
    Redirect language-prefixed admin URLs to language-neutral versions.

    E.g., /fr/admin/ -> /admin/, /de/crush-admin/ -> /crush-admin/

    This handles bookmarked URLs and incorrect navigation attempts.
    Admin panels are defined outside i18n_patterns() and must be accessed
    without language prefixes.
    """

    ADMIN_PATHS = (
        "admin/",
        "crush-admin/",
        "power-admin/",
    )
    LANG_CODES = ("en", "de", "fr")

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from django.http import HttpResponsePermanentRedirect

        path = request.path
        # Check for pattern like /fr/admin/ or /de/crush-admin/
        for lang in self.LANG_CODES:
            for admin_path in self.ADMIN_PATHS:
                prefix = f"/{lang}/{admin_path}"
                if path.startswith(prefix):
                    # Redirect to language-neutral path
                    # Strip the language prefix: /fr/admin/... -> /admin/...
                    new_path = "/" + path[len(f"/{lang}/") :]
                    logger.debug(
                        f"AdminLanguagePrefixRedirectMiddleware: Redirecting {path} -> {new_path}"
                    )
                    return HttpResponsePermanentRedirect(new_path)
        return self.get_response(request)


class OAuthCallbackProtectionMiddleware:
    """
    Prevent duplicate OAuth callback requests that cause "Third-Party Login Failure".

    On Android PWAs, the browser sometimes replays OAuth callback URLs which causes
    errors because OAuth authorization codes can only be used once. This middleware:

    1. Checks the OAuth state parameter against database (not session!)
    2. If state is already used (duplicate request), redirects gracefully
    3. Uses database storage which works across browser contexts (PWA -> system browser)
    4. Ensures OAuth statekit patch is applied for database-backed state storage
    5. For duplicate requests, passes state param to oauth_landing for DB-based auth recovery

    Must be placed AFTER SessionMiddleware but BEFORE any Allauth processing.

    IMPORTANT: This uses DATABASE storage instead of session storage because
    Android PWA opens OAuth in system browser (different session context).
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Ensure OAuth patch is applied on any OAuth-related request
        if "/accounts/" in request.path:
            try:
                from crush_lu.oauth_statekit import ensure_patched

                ensure_patched()
            except ImportError:
                pass  # crush_lu not installed

        # Only check OAuth callback URLs
        if "/accounts/" in request.path and "/login/callback" in request.path:
            state = request.GET.get("state", "")

            # Diagnostic logging (DEBUG level - enable via Django logging config if needed)
            if state:
                logger.debug(
                    f"[OAUTH] Callback: state={state[:8]}... "
                    f"sec-fetch-mode={request.META.get('HTTP_SEC_FETCH_MODE', 'unknown')}"
                )

            if state:
                # Check if this state has already been used in DATABASE (not session!)
                # This works across browser contexts (PWA -> system browser)
                #
                # IMPORTANT: We use select_for_update() to create a database lock.
                # This ensures that if two requests arrive simultaneously:
                # - Request 1 acquires lock, checks used=False, proceeds
                # - Request 2 waits for lock, then sees used=True (set by Request 1's view)
                try:
                    from crush_lu.models import OAuthState
                    from django.db import transaction
                    from django.utils import timezone

                    with transaction.atomic():
                        # Lock the row to prevent race conditions
                        existing_state = (
                            OAuthState.objects.select_for_update(
                                nowait=False  # Wait for lock if another request has it
                            )
                            .filter(state_id=state)
                            .first()
                        )

                        if existing_state and existing_state.used:
                            # Duplicate request - state already consumed by first callback
                            # Redirect to landing with state param for DB-based auth recovery
                            from django.http import HttpResponseRedirect

                            logger.info(
                                f"[OAUTH] Duplicate callback for state {state[:8]}... "
                                f"(user_id={existing_state.auth_user_id or 'pending'}), "
                                f"redirecting to landing"
                            )

                            return HttpResponseRedirect(
                                f"/oauth/landing/?state={state}"
                            )

                        elif existing_state:
                            # First callback - update timestamp and proceed
                            existing_state.last_callback_at = timezone.now()
                            existing_state.save(update_fields=["last_callback_at"])
                            logger.debug(
                                f"[OAUTH] First callback for state {state[:8]}..., proceeding"
                            )
                        else:
                            # State not in DB - may be session-based OAuth or expired
                            logger.debug(
                                f"[OAUTH] State {state[:8]}... not in database"
                            )

                except ImportError:
                    logger.debug(
                        "[OAUTH-PROTECTION] crush_lu.models not available, skipping DB check"
                    )
                except Exception as e:
                    logger.error(
                        f"[OAUTH-PROTECTION] Error checking state in database: {e}"
                    )

        response = self.get_response(request)
        return response


class SessionRenewalMiddleware:
    """
    Slide a logged-in session's expiry forward while its owner keeps using it.

    SESSION_SAVE_EVERY_REQUEST is off to save writes, so a session used to be
    saved only when its data changed. Its expiry and the cookie's Max-Age were
    therefore fixed at login: a member who came back every day was still
    logged out exactly SESSION_COOKIE_AGE (14 days) later. App Insights showed
    the re-login cliff at 336 h — ai-memory-hub/memories/crush-session-expiry.md

    This stamps the session at most once per SESSION_RENEWAL_INTERVAL. The
    stamp marks it modified, so SessionMiddleware saves it with a fresh expiry
    and re-sends the cookie: one extra write per member per day. Each save
    recomputes the expiry from now because every session here has a relative
    one (allauth's set_expiry(SESSION_COOKIE_AGE), or none at all). A
    browser-close session stays one: its cookie never gets a Max-Age.

    It acts on the response, after the view. A logout has by then flushed the
    session and swapped in AnonymousUser, so it is never renewed. A request
    with no stored session is skipped as well: stamping it would create a new
    session row and cookie, e.g. on every JWT-authenticated hub API call.

    Must be placed AFTER SessionMiddleware and AuthenticationMiddleware.
    """

    # /jsi18n/: reading the session would add "Vary: Cookie" to a file browsers
    # are meant to keep.
    SKIP_PATHS = ("/static/", "/media/", "/healthz/", "/readyz/", "/jsi18n/")
    STAMP_KEY = "_session_renewed_at"

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)

        session = getattr(request, "session", None)
        if (
            session is None
            or request.path.startswith(self.SKIP_PATHS)
            or not session.session_key
            or not request.user.is_authenticated
            # A session emptied without a flush must stay empty.
            or SESSION_KEY not in session
        ):
            return response

        now = int(timezone.now().timestamp())
        try:
            renewed_at = int(session.get(self.STAMP_KEY, 0))
        except (TypeError, ValueError):
            renewed_at = 0
        # A session that is saved anyway gets its fresh expiry for free.
        if session.modified or now - renewed_at >= settings.SESSION_RENEWAL_INTERVAL:
            session[self.STAMP_KEY] = now
            self._touch_last_login(request.user)
        return response

    @staticmethod
    def _touch_last_login(user):
        """Keep ``last_login`` meaning "last seen" now that sessions slide.

        Django writes ``last_login`` only at sign-in. With sliding sessions a
        member can stay signed in for months, so ``last_login`` froze while
        they used the site daily. The Crush Connect catalogue gate
        (``is_catalogue_eligible``) and Connect Week candidate queries drop
        anyone whose ``last_login`` is older than 30 days: an active member
        silently left the catalogue and saw "Action needed" with no step to
        take. At most one write per member per renewal interval.
        """
        now = timezone.now()
        last = getattr(user, "last_login", None)
        if last is not None and (now - last).total_seconds() < (
            settings.SESSION_RENEWAL_INTERVAL
        ):
            return
        from django.contrib.auth import get_user_model

        get_user_model()._default_manager.filter(pk=user.pk).update(last_login=now)
        user.last_login = now


class DomainURLRoutingMiddleware:
    """
    Middleware that sets request.urlconf based on the HTTP host.

    Domain routing is configured in azureproject/domains.py.
    To test a different site locally, change DEV_DEFAULT in domains.py.

    Routing logic:
    1. Check if host matches a configured domain or its aliases
    2. For development hosts (localhost), use DEV_DEFAULT domain
    3. For Azure hostnames (*.azurewebsites.net), use PRODUCTION_DEFAULT
    4. Fallback to PRODUCTION_DEFAULT for unknown hosts
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from azureproject.domains import DEV_DOMAIN_MAPPINGS

        host = request.get_host().split(":")[0].lower()

        # Try to get domain config (checks both primary domains and aliases)
        config = get_domain_config(host)

        if config:
            if config["app"] == "maxlooking":
                # Binding the new hostname must not launch the beta during a swap.
                environment = getattr(settings, "DJANGO_ENV", None)
                # Local settings omit DJANGO_ENV. A blank or misspelled slot
                # value must never bypass both release gates.
                if environment not in (None, "production", "staging"):
                    return HttpResponse(status=404)
                if environment == "production" and (
                    not settings.MAXLOOKING_PRODUCTION_ENABLED
                    or host not in {"maxlooking.lu", "www.maxlooking.lu"}
                ):
                    return HttpResponse(status=404)
                if environment == "staging" and host != "test.maxlooking.lu":
                    return HttpResponse(status=404)
            if config["app"] == "powerup_identity":
                # Fail closed before SafeCurrentSiteMiddleware can create a Site.
                from powerup_identity.routing import portal_for_request

                if not portal_for_request(request):
                    return HttpResponse(status=404)
            request.urlconf = config["urlconf"]
            logger.debug(
                f"DomainURLRoutingMiddleware: Routing to {config['urlconf']} for host: {host}"
            )

        elif host in DEV_DOMAIN_MAPPINGS:
            # Dev domain mapping (e.g., crush.localhost -> crush.lu)
            mapped_domain = DEV_DOMAIN_MAPPINGS[host]
            mapped_config = DOMAINS[mapped_domain]
            request.urlconf = mapped_config["urlconf"]
            logger.debug(
                f"DomainURLRoutingMiddleware: Dev mapping {host} -> {mapped_config['urlconf']} (mapped to {mapped_domain})"
            )

        elif host in DEV_HOSTS:
            # Development: use configurable default
            dev_config = DOMAINS[DEV_DEFAULT]
            request.urlconf = dev_config["urlconf"]
            logger.debug(
                f"DomainURLRoutingMiddleware: Dev host {host} -> {dev_config['urlconf']} (DEV_DEFAULT={DEV_DEFAULT})"
            )

        elif host.endswith(".azurewebsites.net") or host.startswith("169.254."):
            # Azure App Service hostname or Azure internal IP (health probes, load balancer)
            prod_config = DOMAINS[PRODUCTION_DEFAULT]
            request.urlconf = prod_config["urlconf"]
            logger.debug(
                f"DomainURLRoutingMiddleware: Azure host {host} -> {prod_config['urlconf']}"
            )

        else:
            # Fallback to production default
            prod_config = DOMAINS[PRODUCTION_DEFAULT]
            request.urlconf = prod_config["urlconf"]
            logger.warning(
                f"DomainURLRoutingMiddleware: Unknown host {host} -> {prod_config['urlconf']} (fallback)"
            )

        return self.get_response(request)
