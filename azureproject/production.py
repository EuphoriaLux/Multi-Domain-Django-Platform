import os
import sys

# ─── Environment detection ─────────────────────────────────────────────────────
# Set DJANGO_ENV as a slot-sticky App Service setting:
#   Staging slot  → DJANGO_ENV=staging
#   Production    → DJANGO_ENV=production  (or omit; defaults to "production")
DJANGO_ENV = os.environ.get("DJANGO_ENV", "production")

# ============================================================================
# Azure Internal IP Support (MUST be before ALLOWED_HOSTS)
# ============================================================================
# Azure's OpenTelemetry middleware runs BEFORE Django middleware and calls
# request.build_absolute_uri() which triggers ALLOWED_HOSTS validation.
# A parsed link-local IPv4 exception lets instrumentation inspect Azure probes.
# HealthCheckMiddleware restricts internal effective hosts to probe paths;
# no DNS-prefix exception is safe here because every later get_host() uses it.
from django.core.exceptions import ImproperlyConfigured
from django.http import request as django_request

from .settings import *  # noqa
from maxlooking.config import photo_storage
from .settings import BASE_DIR, _env_bool, channel_layer_hosts, redis_cache_options
from .host_validation import is_azure_internal_host  # noqa: E402

# Firebase App Distribution delivers the signed staging APK directly. Bind
# App Links to its signing certificate, independently of Play App Signing.
if DJANGO_ENV == "staging":
    ANDROID_APP_NAME = "Crush (Staging)"
    ANDROID_APP_PACKAGE = "lu.crush.app.staging"
    ANDROID_APP_SHA256_CERT_FINGERPRINTS = [
        "86:BA:49:D8:E7:65:BE:E4:BC:6F:78:CC:85:10:73:3B:"
        "13:9D:F3:75:D5:26:DA:D4:B8:F4:D1:15:73:04:DE:9E"
    ]
    ANDROID_AUTH_REDIRECT_URIS = ["crushlustaging://auth"]
    ANDROID_PLAY_STORE_URL = ""

    IOS_APP_NAME = "Crush (Staging)"
    IOS_APP_BUNDLE_ID = "lu.crush.app.staging"
    IOS_AUTH_REDIRECT_URIS = ["crushluiosstaging://auth"]
    IOS_APP_STORE_URL = ""

# settings.py substitutes a committed placeholder key under pytest or DEBUG.
# Production must never boot on one, whatever settings.py guessed about the
# process: re-check the real environment variable here.
if not os.environ.get("SECRET_KEY") or SECRET_KEY in {
    "test-secret-key-for-pytest",
    "dev-insecure-key-change-in-production",
}:
    raise ImproperlyConfigured(
        "The SECRET_KEY environment variable must be set in production."
    )

_original_validate_host = django_request.validate_host


def _custom_validate_host(host, allowed_hosts):
    """Preserve early Azure probe instrumentation without trusting DNS prefixes."""
    return is_azure_internal_host(host) or _original_validate_host(host, allowed_hosts)


# Apply the monkey-patch
django_request.validate_host = _custom_validate_host
PRODUCTION_HOST_VALIDATION = True

# ============================================================================
# ALLOWED_HOSTS Configuration
# ============================================================================
# IMPORTANT: Only hostnames go here, NOT client IPs.
# Azure internal IPs (169.254.*) are handled by the monkey-patch above.

CUSTOM_DOMAINS = [
    d.strip() for d in os.environ.get("CUSTOM_DOMAINS", "").split(",") if d.strip()
]

ALLOWED_HOSTS = []
if "WEBSITE_HOSTNAME" in os.environ:
    ALLOWED_HOSTS.append(os.environ["WEBSITE_HOSTNAME"])
# Slot hosts must be configured explicitly; other Azure tenants are untrusted.
# Add custom domains (crush.lu, power-up.lu, arborist.lu, etc.)
ALLOWED_HOSTS += CUSTOM_DOMAINS
# Add any additional hosts from environment
ALLOWED_HOSTS += [
    h.strip() for h in os.environ.get("ALLOWED_HOSTS_ENV", "").split(",") if h.strip()
]
# Add localhost for development
ALLOWED_HOSTS += ["localhost", "127.0.0.1"]
# Include declared domains and staging aliases (e.g. test-portal.powerup.lu).
# These exact names are the routing registry, never a wildcard test.* exception.
from azureproject.domains import DOMAINS, MEDIA_DOMAINS, REDIRECT_DOMAINS

ALLOWED_HOSTS += list(DOMAINS)
for _config in DOMAINS.values():
    for _alias in _config.get("aliases", []):
        if _alias not in ALLOWED_HOSTS:
            ALLOWED_HOSTS.append(_alias)
# Redirect-only domains serve no content, but must still clear the host
# boundary in host_validation.py -- that runs before the redirect middleware,
# so an unlisted name gets a 400 instead of its 301.
for _redirect_host in (*REDIRECT_DOMAINS, *MEDIA_DOMAINS):
    if _redirect_host not in ALLOWED_HOSTS:
        ALLOWED_HOSTS.append(_redirect_host)


# Configure CSRF_TRUSTED_ORIGINS
CSRF_TRUSTED_ORIGINS = []
if "WEBSITE_HOSTNAME" in os.environ:
    CSRF_TRUSTED_ORIGINS.append("https://" + os.environ["WEBSITE_HOSTNAME"])
CSRF_TRUSTED_ORIGINS += [
    f"https://{domain.strip()}" for domain in CUSTOM_DOMAINS if domain.strip()
]
# Trust all *.azurewebsites.net origins (staging slots, swaps, etc.)
CSRF_TRUSTED_ORIGINS.append("https://*.azurewebsites.net")

# Azure forwards the original host. HealthCheckMiddleware validates BOTH host
# headers before any application response, including redirects and probes.
USE_X_FORWARDED_HOST = True
# Trust X-Forwarded-Proto header for SSL detection
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

DEBUG = False

# Override authentication protocol for production (always HTTPS)
ACCOUNT_DEFAULT_HTTP_PROTOCOL = "https"

# ============================================================================
# MIDDLEWARE Configuration (extends settings.py base middleware)
# ============================================================================
# Instead of duplicating the entire list, we extend the base middleware from
# settings.py with production-specific additions for Azure hosting.

MIDDLEWARE = list(MIDDLEWARE)  # Copy the list from settings.py (imported via *)

# Insert the Azure middlewares directly after CorsMiddleware, i.e. still inside
# its wrapping and ahead of SecurityMiddleware.
#
# Anchored by name, never by number. These used to be insert(2/3/4), which only
# happened to land here because CorsMiddleware sat at index 1 in the base list —
# so adding anything before it in settings.py silently pushed all three ahead of
# Cors, and RedirectWWWToRootDomainMiddleware's 301s (and StagingNoIndex's
# X-Robots-Tag) started going out without the CORS and security headers those
# two middlewares add. Nothing catches that: the test suite runs against
# settings.py, not this module. Adding RuntimeLoggingCanaryMiddleware did
# exactly that; test_production_middleware_order.py now pins the relationship.
_cors_idx = MIDDLEWARE.index("corsheaders.middleware.CorsMiddleware")
MIDDLEWARE[_cors_idx + 1 : _cors_idx + 1] = [
    "azureproject.redirect_www_middleware.AzureInternalIPMiddleware",  # Handle Azure internal IPs
    "azureproject.redirect_www_middleware.RedirectWWWToRootDomainMiddleware",  # WWW redirect
    "azureproject.redirect_www_middleware.StagingNoIndexMiddleware",  # Noindex for test.* staging subdomains
]

# Add ForceAdminToEnglish after DomainURLRoutingMiddleware
domain_routing_idx = MIDDLEWARE.index(
    "azureproject.middleware.DomainURLRoutingMiddleware"
)
MIDDLEWARE.insert(
    domain_routing_idx + 1, "azureproject.middleware.ForceAdminToEnglishMiddleware"
)

# Add OAuth protection after AuthenticationMiddleware (Android PWA fix)
auth_idx = MIDDLEWARE.index("django.contrib.auth.middleware.AuthenticationMiddleware")
MIDDLEWARE.insert(
    auth_idx + 1, "azureproject.middleware.OAuthCallbackProtectionMiddleware"
)

# Set default URL configuration; this will be overridden by our middleware as needed.
# crush.lu, matching PRODUCTION_DEFAULT (the middleware fallback)
ROOT_URLCONF = "azureproject.urls_crush"

STATIC_URL = "/static/"
STATIC_ROOT = os.path.join(BASE_DIR, "staticfiles")

# STATICFILES_DIRS removed - all static files now in app-level directories
# (e.g., crush_lu/static/crush_lu/, core/static/core/ for shared vendor files)
# Django's AppDirectoriesFinder handles these automatically


# SITE_ID = 1

# Django 4.2+ STORAGES configuration
STORAGES = {
    # Default storage removed - all models now use platform-specific storage backends
    # Platform containers: crush-lu-media, crush-lu-private, vinsdelux-media, etc.
    # Legacy 'media' container deleted as part of platform-specific migration
    "default": {
        "BACKEND": "azureproject.storage_shared.SharedMediaStorage",
        # Fallback to shared-media container for any edge cases
        # In practice, all model fields should have explicit storage= parameters
    },
    # Platform-specific storage backends (production)
    "crush_media": {
        "BACKEND": "crush_lu.storage.CrushMediaStorage",
    },
    "crush_private": {
        "BACKEND": "crush_lu.storage.CrushProfilePhotoStorage",
    },
    "powerup_media": {
        "BACKEND": "power_up.storage.PowerUpMediaStorage",
    },
    "shared_media": {
        "BACKEND": "azureproject.storage_shared.SharedMediaStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}

# MEDIA_URL is now derived from platform-specific storage backends
STORAGES["maxlooking_private"] = photo_storage(DJANGO_ENV)
STORAGES["arborist_private"] = {
    "BACKEND": "arborist.storage.AzurePrivateStorage",
    "OPTIONS": {
        "account_name": os.getenv("AZURE_ACCOUNT_NAME"),
        "account_key": os.getenv("AZURE_ACCOUNT_KEY"),
        "azure_container": os.getenv(
            "AZURE_ARBORIST_PRIVATE_CONTAINER", "arborist-private"
        ),
        "custom_domain": None,
        "cache_control": "private, no-store",
    },
}

# Each platform uses its own container (crush-lu-media, vinsdelux-media, etc.)
# Legacy AZURE_CONTAINER_NAME removed - use storage backend's .url() method instead
AZURE_ACCOUNT_NAME = os.getenv("AZURE_ACCOUNT_NAME")
# MEDIA_URL uses CDN if configured, falls back to direct storage
_CDN_MEDIA = os.getenv("AZURE_CDN_DOMAIN")
if _CDN_MEDIA:
    MEDIA_URL = f"https://{_CDN_MEDIA}/shared-media/"
else:
    MEDIA_URL = f"https://{AZURE_ACCOUNT_NAME}.blob.core.windows.net/shared-media/"

# ============================================================================
# CONTENT IMAGE URLS (Azure Blob Storage - Platform-Specific Containers)
# ============================================================================
# These provide stable URLs for content images in platform-specific containers.
# IMPORTANT: After deleting legacy 'media' container, these files need to be
# re-uploaded to their respective platform containers with the same paths.
#
# Structure: https://{account}.blob.core.windows.net/{container}/{path}
# - crush-lu-media/branding/social-preview.jpg
# - vinsdelux-media/journey/step_01.png
# - powerup-media/defaults/profile.png

# CDN support: if AZURE_CDN_DOMAIN is set, serve media through CDN/Front Door.
# Private containers (crush-lu-private) are also served via CDN/Front Door.
# SAS tokens are tied to the storage account name (not the access hostname),
# so Front Door passes query strings (including SAS tokens) to the blob storage origin.
_CDN_DOMAIN = os.getenv("AZURE_CDN_DOMAIN")  # e.g., "cdn.crush.lu"
if _CDN_DOMAIN:
    _MEDIA_ORIGIN = f"https://{_CDN_DOMAIN}"
else:
    _MEDIA_ORIGIN = f"https://{AZURE_ACCOUNT_NAME}.blob.core.windows.net"

# Crush.lu images (in crush-lu-media container)
CRUSH_MEDIA_BASE_URL = f"{_MEDIA_ORIGIN}/crush-lu-media"
SOCIAL_PREVIEW_IMAGE_URL = os.getenv(
    "SOCIAL_PREVIEW_IMAGE_URL",
    f"{CRUSH_MEDIA_BASE_URL}/branding/social-preview.jpg",
)
CRUSH_SOCIAL_PREVIEW_URL = os.getenv(
    "CRUSH_SOCIAL_PREVIEW_URL",
    f"{CRUSH_MEDIA_BASE_URL}/branding/social-preview.jpg",
)

# PowerUP/Entreprinder images (in powerup-media container)
POWERUP_MEDIA_BASE_URL = f"{_MEDIA_ORIGIN}/powerup-media"
POWERUP_DEFAULT_PROFILE_URL = os.getenv(
    "POWERUP_DEFAULT_PROFILE_URL",
    f"{POWERUP_MEDIA_BASE_URL}/defaults/profile.png",
)

# ============================================================================
# PUSH NOTIFICATIONS (Web Push / PWA)
# ============================================================================
# VAPID keys for Web Push API notifications
# Generate using: python generate_vapid_keys.py
# Add to Azure App Service Environment Variables:
# - VAPID_PUBLIC_KEY (can be exposed to frontend)
# - VAPID_PRIVATE_KEY (keep secret!)
# - VAPID_ADMIN_EMAIL (your contact email)
VAPID_PUBLIC_KEY = os.getenv("VAPID_PUBLIC_KEY", "")
VAPID_PRIVATE_KEY = os.getenv("VAPID_PRIVATE_KEY", "")
VAPID_ADMIN_EMAIL = os.getenv("VAPID_ADMIN_EMAIL", "noreply@crush.lu")

# Configure Postgres database from Azure Connection String
# Uses the Connection Strings section in Azure App Service configuration
from django.core.exceptions import ImproperlyConfigured

from azureproject.db_pool import database_options

try:
    # Get Connection String (POSTGRESQLCONNSTR_ prefix from Azure Connection Strings section)
    # Azure automatically prefixes connection strings with type (POSTGRESQLCONNSTR_, SQLCONNSTR_, etc.)
    conn_str_key = next(
        (k for k in os.environ.keys() if k.startswith("POSTGRESQLCONNSTR_")), None
    )

    if not conn_str_key:
        raise KeyError("No PostgreSQL connection string found")

    conn_str = os.environ[conn_str_key]
    conn_str_params = {
        pair.split("=")[0]: pair.split("=")[1] for pair in conn_str.split(" ")
    }
except (KeyError, StopIteration):
    raise ImproperlyConfigured(
        "PostgreSQL connection string is required in production. "
        "Add a connection string in Azure Portal → App Service → Configuration → Connection Strings. "
        "Name: pythonappConnection, Type: PostgreSQL, "
        "Value: 'dbname=xxx host=xxx user=xxx password=xxx'"
    )

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": conn_str_params["dbname"],
        "HOST": conn_str_params["host"],
        "USER": conn_str_params["user"],
        "PASSWORD": conn_str_params["password"],
        # Hand the connection back after each request. Django refuses any other
        # value together with a pool, and ASGI workers would leak connections.
        "CONN_MAX_AGE": 0,
        "CONN_HEALTH_CHECKS": True,  # Test a pooled connection before using it
        "OPTIONS": database_options(),
    }
}

# Read-only login for the Crush Data MCP (crush_lu/services/analytics_readonly.py).
# Spec: ai-memory-hub/specs/2026-09-25-crush-data-mcp.md
# Credentials come from two plain app settings, NOT a second PostgreSQL
# connection string: the block above takes the FIRST POSTGRESQLCONNSTR_* it
# finds, so another one could silently become the app's main connection.
# crush_analytics_ro is created by `manage.py setup_analytics_role`; its role
# settings already force read-only and a 10 s statement timeout, repeated here.
# Only that login is accepted: pointing ANALYTICS_DB_USER at the app's own (or
# any other) login would drop the column boundary, so the API then stays dark.
# The service also audits the login's effective privileges before every use.
_analytics_db_user = os.getenv("ANALYTICS_DB_USER", "")
_analytics_db_password = os.getenv("ANALYTICS_DB_PASSWORD", "")
if _analytics_db_user and _analytics_db_user != "crush_analytics_ro":
    print(
        "WARNING: ANALYTICS_DB_USER must be crush_analytics_ro; analytics API disabled.",
        file=sys.stderr,
    )
if _analytics_db_user == "crush_analytics_ro" and _analytics_db_password:
    DATABASES["analytics"] = {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": conn_str_params["dbname"],
        "HOST": conn_str_params["host"],
        "USER": _analytics_db_user,
        "PASSWORD": _analytics_db_password,
        "CONN_MAX_AGE": 0,  # No pool: rare calls, and the login allows 6 sessions
        "CONN_HEALTH_CHECKS": True,
        "OPTIONS": {
            "sslmode": "require",
            "connect_timeout": 5,
            "application_name": "crush_data_mcp",
            # Connection options beat any role or database default, so a stray
            # stored search_path cannot hide the unqualified ORM tables.
            "options": (
                "-c default_transaction_read_only=on -c statement_timeout=10000 "
                "-c search_path=public"
            ),
        },
        "TEST": {"MIRROR": "default"},
    }

# ============================================================================
# CACHE CONFIGURATION
# ============================================================================
# Using Redis cache backend (django-redis) for sub-millisecond cache operations.
# Azure App Service runs multiple instances behind a load balancer — Redis is
# shared across all instances, ensuring rate limiting, site detection, and
# session reads are consistent and fast.
#
# AZURE_REDIS_CONNECTIONSTRING is already configured in Azure App Service for
# both production (DB 0) and staging (DB 1) slots. KEY_PREFIX provides namespace
# isolation from Django Channels keys on the same Redis DB.
#
# IGNORE_EXCEPTIONS=True ensures graceful degradation: if Redis is unreachable,
# cache operations return None/fail silently instead of raising 500 errors.
# Rate limiting and site detection already handle cache misses gracefully.
# That only holds if a failed call fails fast: redis_cache_options() (settings.py)
# adds 2 s socket timeouts and a pool that skips Redis for 30 s after a failed
# connection, instead of a 5 s wait on every call (the 2026-12-14 outage).
#
# NOTE: The legacy django_cache DB table is no longer used and can be dropped
# in a future migration. `python manage.py createcachetable` is no longer needed.
CACHES = {
    "default": {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": os.environ.get(
            "AZURE_REDIS_CONNECTIONSTRING", "redis://localhost:6379/0"
        ),
        "TIMEOUT": 600,  # 10 minutes
        "KEY_PREFIX": "cache",
        "OPTIONS": redis_cache_options(
            CONNECTION_POOL_KWARGS={"max_connections": 50},
        ),
    }
}

# Channel Layers - Redis for production WebSocket support (Django Channels)
#
# THIS is the channel layer Azure actually runs: asgi.py/wsgi.py load this
# module whenever WEBSITE_HOSTNAME is set, and it replaces settings.py's
# CHANNEL_LAYERS wholesale — note it keys on AZURE_REDIS_CONNECTIONSTRING while
# settings.py keys on REDIS_URL, which is unset here. Patching only settings.py
# is a silent no-op in production. `channel_layer_hosts` carries the read-timeout
# rationale; both modules go through it so the two cannot drift.
CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {
            "hosts": channel_layer_hosts(
                os.environ.get(
                    "AZURE_REDIS_CONNECTIONSTRING", "redis://localhost:6379/0"
                )
            ),
        },
    },
}

# cached_db: reads from Redis (fast), writes to both Redis + DB (durable).
# If Redis is down, falls back to DB reads automatically.
SESSION_ENGINE = "django.contrib.sessions.backends.cached_db"

# Override session settings from base settings.py for PWA
SESSION_COOKIE_AGE = 1209600  # 14 days (2 weeks) - longer session for PWA
# OPTIMIZATION: Changed from True to False (90% reduction in database writes)
# Sessions now only save when actually modified, not on every request.
# SessionRenewalMiddleware (settings.py) slides a logged-in session's expiry
# once per SESSION_RENEWAL_INTERVAL, so an active member's window keeps restarting.
SESSION_SAVE_EVERY_REQUEST = False  # Only save when session data changes
SESSION_EXPIRE_AT_BROWSER_CLOSE = (
    False  # Keep session alive after browser close (critical for PWA)
)
SESSION_REMEMBER_ME = True

# Override login redirect (matches settings.py)
LOGIN_REDIRECT_URL = "/profile/"
ACCOUNT_SIGNUP_REDIRECT_URL = "/profile/"

# Security settings for production
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"

# HSTS Settings
SECURE_HSTS_SECONDS = 31536000  # 1 year
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True

# Referrer Policy
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"

# Cookie security (only over HTTPS)
SESSION_COOKIE_SECURE = True  # HTTPS only in production
CSRF_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = True  # Prevent JavaScript access to session cookie
SESSION_COOKIE_SAMESITE = "Lax"  # CSRF protection while allowing OAuth redirects
CSRF_COOKIE_SAMESITE = "Lax"  # Must match SESSION_COOKIE_SAMESITE for OAuth
# CSRF_COOKIE_HTTPONLY=True prevents JavaScript from reading the CSRF cookie
# This is safe because HTMX reads the token from a hidden input field instead
# See base.html for the HTMX CSRF token setup
CSRF_COOKIE_HTTPONLY = True

# Multi-domain cookie configuration
# ============================================================================
# IMPORTANT: For multi-domain apps serving crush.lu, power-up.lu, arborist.lu,
# we must NOT set a fixed SESSION_COOKIE_DOMAIN or CSRF_COOKIE_DOMAIN.
#
# Setting a fixed domain (e.g., '.crush.lu') would make cookies ONLY work for
# that domain, breaking auth on other domains like power-up.lu.
#
# By leaving these unset, Django uses the default behavior:
# - Cookie domain matches the request host
# - Each domain gets its own session cookies
# - OAuth and login work correctly on each domain
#
# Note: This means sessions are NOT shared across domains, which is correct
# for this app since each domain has separate user pools anyway.

# SSL redirect - Azure App Service handles this at load balancer level
# Setting to False avoids redirect loops since Azure terminates SSL
SECURE_SSL_REDIRECT = False

# Logging configuration - reduce verbosity in production
# ============================================================================
# Azure Application Insights Integration
# ============================================================================
# Using azure-monitor-opentelemetry SDK for exception filtering capability.
# Auto-instrumentation MUST be disabled for SDK to work correctly.
#
# SDK provides:
# - Automatic request/dependency tracking (Django, requests, urllib)
# - Database queries (psycopg 3, instrumented in telemetry_config.py)
# - Exception logging with filtering (cache race conditions suppressed)
# - Logs sent to Application Insights 'traces' table
#
# Azure App Service config required:
#   ApplicationInsightsAgent_EXTENSION_VERSION=disabled
#   APPLICATIONINSIGHTS_CONNECTION_STRING=<your-connection-string>
#
# Query logs in App Insights: traces | where timestamp > ago(1h)

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "production": {
            "format": "{levelname} [{name}] [{environment}] {message}",
            "style": "{",
            "defaults": {"environment": DJANGO_ENV},
        },
    },
    "filters": {
        "require_debug_false": {
            "()": "django.utils.log.RequireDebugFalse",
        },
        # Covers the console handler only. The OTel handler that exports
        # INFO+ to App Insights is not built from this dict; it gets its own
        # PIIMaskingFilter in azureproject/telemetry_config.py.
        "pii_masking": {
            "()": "azureproject.logging_utils.PIIMaskingFilter",
        },
        "suppress_cache_errors": {
            "()": "azureproject.telemetry_config.SuppressedExceptionFilter",
        },
    },
    "handlers": {
        # Console handler - ERROR only to avoid Gunicorn worker duplicates
        # App Insights captures everything via OpenTelemetry autoinstrumentation
        "console": {
            "level": "ERROR",
            "class": "logging.StreamHandler",
            "formatter": "production",
            "filters": ["pii_masking"],
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "INFO",  # Allow INFO+ to propagate to App Insights
    },
    # NOTE ON `handlers: []` BELOW.
    #
    # Every logger here that propagates must leave `handlers` empty: root
    # already owns "console", and logging calls the handlers found at EVERY
    # level it walks, not just the first. A logger that names "console" AND
    # propagates therefore prints twice, and `django.request` — which walks
    # django.request -> django -> root, all three naming "console" — printed
    # every record three times. One 500 on the MeetupEvent change form filled
    # the staging log with three identical IntegrityError tracebacks
    # (2026-08-11), which reads as three failures.
    #
    # Do NOT "fix" that by setting `propagate: False`. App Insights is fed by
    # an OTel LoggingHandler attached to the ROOT logger
    # (azureproject/apps.py -> attach_otel_logging_handler_to_root), so
    # anything that stops propagating stops being exported. Dropping the
    # duplicate handler keeps console at one line and leaves the export path
    # untouched; the "console" handler's own ERROR level still applies, so
    # nothing new reaches the console either.
    "loggers": {
        # httpx INFO request lines include /3/device/<private APNs token>.
        "httpx": {"handlers": [], "level": "WARNING", "propagate": True},
        # The connection pool logs several INFO lines per request.
        "psycopg.pool": {"handlers": [], "level": "WARNING", "propagate": True},
        # =================================================================
        # Django Core Loggers - Minimal console output
        # =================================================================
        "django": {
            "handlers": [],
            "level": "WARNING",
            # Propagate to root so App Insights captures Django warnings/errors
            "propagate": True,
        },
        "django.request": {
            "handlers": [],
            "level": "WARNING",
            # Propagate to root so 4xx/5xx and CSRF failures reach App Insights
            "propagate": True,
        },
        "django.db.backends": {
            "handlers": ["console"],
            "level": "ERROR",
            "propagate": False,
            "filters": [
                "suppress_cache_errors"
            ],  # Suppress cache race condition errors
        },
        # =================================================================
        # Azure SDK Loggers - Silence noisy logging
        # =================================================================
        "azure": {
            "handlers": ["console"],
            "level": "ERROR",
            "propagate": False,
        },
        "azure.core.pipeline.policies.http_logging_policy": {
            "handlers": [],
            "level": "ERROR",
            "propagate": False,
        },
        "azure.monitor.opentelemetry.exporter._quickpulse": {
            "handlers": [],
            "level": "CRITICAL",
            "propagate": False,
        },
        "Microsoft": {
            "handlers": [],
            "level": "ERROR",
            "propagate": False,
        },
        "MiddlewareConsoleLogs": {
            "handlers": [],
            "level": "ERROR",
            "propagate": False,
        },
        # =================================================================
        # Application Loggers - Propagate to App Insights
        # Console shows ERROR only, App Insights captures INFO+
        # =================================================================
        # OAuth state management (database-backed)
        # DEBUG: state storage/retrieval details
        # INFO: cross-browser fallback used
        # WARNING: state not found
        # ERROR: database failures
        "crush_lu.oauth_statekit": {
            "handlers": [],
            "level": "INFO",
            "propagate": True,  # Propagate to App Insights
        },
        # ASGI transport errors (e.g. CurrentThreadExecutor broken)
        # These occur before Django's request pipeline starts
        "azureproject.asgi": {
            "handlers": [],
            "level": "ERROR",
            "propagate": True,  # Propagate to root → App Insights
        },
        # Middleware logging (CSRF failures, routing)
        "azureproject.middleware": {
            "handlers": [],
            "level": "WARNING",
            "propagate": True,
        },
        # Crush.lu application logging
        "crush_lu": {
            "handlers": [],
            "level": "INFO",
            "propagate": True,
        },
        # CSP violation reports
        # Query in App Insights: traces | where message contains "CSP"
        "csp_reports": {
            "handlers": [],
            "level": "WARNING",
            "propagate": True,
        },
    },
}

# Suppress Azure's verbose logging at runtime
import logging

if "WEBSITE_HOSTNAME" in os.environ:
    logging.getLogger("azure").setLevel(logging.ERROR)
    logging.getLogger("azure.core.pipeline.policies.http_logging_policy").setLevel(
        logging.ERROR
    )

# =============================================================================
# AZURE MONITOR OPENTELEMETRY SDK
# =============================================================================
# Using SDK-based instrumentation instead of auto-instrumentation for:
# 1. Full control over span processing (exception filtering)
# 2. Better integration with Django logging
# 3. Suppresses cache race condition exceptions from telemetry
#
# IMPORTANT: Disable auto-instrumentation in Azure App Service:
#   ApplicationInsightsAgent_EXTENSION_VERSION=disabled
#
# The SDK automatically instruments: Django, requests, urllib. The psycopg 3
# instrumentation is added by configure_azure_monitor_telemetry().
from azureproject.telemetry_config import configure_azure_monitor_telemetry

telemetry_ok = configure_azure_monitor_telemetry(environment=DJANGO_ENV)
if not telemetry_ok:
    import sys

    print(
        "WARNING: Azure Monitor telemetry not configured. "
        "Check APPLICATIONINSIGHTS_CONNECTION_STRING is set.",
        file=sys.stderr,
    )

# =============================================================================
# CONTENT SECURITY POLICY (CSP) - Production Notes
# =============================================================================
# CSP is configured via SECURE_CSP_REPORT_ONLY in settings.py (Django 6.0 native).
# Currently in report-only mode. Monitor /csp-report/ endpoint and csp_reports logger,
# then switch to CONTENT_SECURITY_POLICY (enforcing) when ready.

# =============================================================================
# SECURITY HEADERS (SEC-04)
# =============================================================================
# Production is served exclusively over HTTPS via Azure Front Door, which
# terminates TLS and forwards X-Forwarded-Proto so Django's SSL redirect logic
# works correctly. HealthCheckMiddleware is first in MIDDLEWARE and short-
# circuits /healthz/ before SecurityMiddleware runs, so Azure health probes
# remain unaffected.
SECURE_SSL_REDIRECT = True
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
# HSTS ramp: start at 1 hour so any cert / mixed-content / subdomain issue
# clears from browser caches quickly. Step up only after a week of clean
# observation across all 7 apex domains:
#   1h -> 1d -> 1w -> 30d -> 1y (+ includeSubDomains -> + preload + submit
#   to hstspreload.org). includeSubDomains is off until every subdomain
#   (staging.*, test.*, api.*, admin.*, mail.*, cdn.*) is confirmed HTTPS.
SECURE_HSTS_SECONDS = 3600  # 1 hour
SECURE_HSTS_INCLUDE_SUBDOMAINS = False
SECURE_HSTS_PRELOAD = False
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"
X_FRAME_OPTIONS = "DENY"

# `manage.py check --deploy` warns on anything weaker than the preload-ready
# end state. The ramp above is intentional, so silence just those two checks
# and remove each entry as the corresponding setting reaches target:
#   W005 -> remove when SECURE_HSTS_INCLUDE_SUBDOMAINS flips to True
#   W021 -> remove when SECURE_HSTS_PRELOAD flips to True
# Keeping this list tight means any NEW security warning (e.g. someone
# dropping SESSION_COOKIE_SECURE) will still fail CI.
SILENCED_SYSTEM_CHECKS = [
    "security.W005",  # SECURE_HSTS_INCLUDE_SUBDOMAINS not True during ramp
    "security.W021",  # SECURE_HSTS_PRELOAD not True during ramp
]

# =============================================================================
# DJANGO 6.0 BACKGROUND TASKS
# =============================================================================
# Inherits ImmediateBackend from settings.py (tasks run synchronously).
# This is intentional — no separate db_worker process is running on Azure.
# Switch to DatabaseBackend when async execution is needed (requires adding
# `python manage.py db_worker &` to startup.sh or a separate Azure WebJob).

# =============================================================================
# GOOGLE SEARCH INDEXING API
# =============================================================================
# Enabled in production (crush.lu), disabled in staging unless explicitly overridden.
GOOGLE_INDEXING_ENABLED = _env_bool(
    "GOOGLE_INDEXING_ENABLED", DJANGO_ENV == "production"
)
# The real safety belt, and deliberately keyed off DJANGO_ENV rather than the
# flag above: DJANGO_ENV is slot-sticky, so this survives a swap even if the
# enable flag does not. Turning GOOGLE_INDEXING_ENABLED on for the staging slot
# now buys nothing on its own — with no domain the service refuses to submit
# anything, instead of notifying Google about crush.lu URLs using staging's
# own, unrelated event IDs.
GOOGLE_INDEXING_DOMAIN = os.environ.get(
    "GOOGLE_INDEXING_DOMAIN",
    "crush.lu" if DJANGO_ENV == "production" else "",
)

# =============================================================================
# GOOGLE BUSINESS PROFILE — public review ask
# =============================================================================
# The Crush.lu listing's own `newReviewUri`, read from the Business Profile API
# on 2026-09-13. Public by design — it is the link members are asked to follow —
# so it lives here rather than in an App Service setting.
#
# Keyed off DJANGO_ENV for the same reason as GOOGLE_INDEXING_DOMAIN above, and
# it is not optional here: **an App Service setting defined on one slot only is
# exchanged on swap, not kept** (infra/resources.bicep says so explicitly, and
# CRUSH_GOOGLE_REVIEW_URL is not in slotConfigNames). Had this been "set it on
# production only", the first swap after release would have handed the live URL
# to staging — whose attendee rows describe events those people never went to —
# and left production silently back on the empty default. DJANGO_ENV *is*
# slot-sticky, so deriving from it needs no new pinning and cannot drift.
#
# Staging is unconditional: an env override is honoured only in production, so
# setting the variable on the staging slot buys nothing. On production the
# override still works as a kill switch — set CRUSH_GOOGLE_REVIEW_URL="" to stop
# asking. That switch is itself unpinned, so a later swap restores the default
# below; it fails back to "asking", never to a broken link.
CRUSH_GOOGLE_REVIEW_URL = (
    os.environ.get(
        "CRUSH_GOOGLE_REVIEW_URL",
        "https://search.google.com/local/writereview?placeid=ChIJ6a9_t1dy_yQRe8D8qZVlbuY",
    )
    if DJANGO_ENV == "production"
    else ""
)

# The listing event posts are written to (services/google_business_profile.py).
# Not secret, so derived from the slot-sticky DJANGO_ENV like the review URL
# above rather than an App Service setting a swap could carry to staging. With
# it empty every GBP write is refused, whatever the flag and token say.
GOOGLE_BUSINESS_PROFILE_LOCATION = (
    "accounts/114698048827928524283/locations/10954543438099561082"
    if DJANGO_ENV == "production"
    else ""
)

# Eventbrite seat sync (services/eventbrite.py). The safety belt, keyed off the
# slot-sticky DJANGO_ENV like GOOGLE_BUSINESS_PROFILE_LOCATION above: staging
# runs an isolated database, so its links could name a live listing next to a
# different event, and its EVENTBRITE_API_TOKEN (if a swap ever carried one
# there) would still write to the real account. Not overridable by env.
EVENTBRITE_SYNC_ALLOWED = DJANGO_ENV == "production"
