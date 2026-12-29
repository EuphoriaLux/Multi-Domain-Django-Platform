"""
OpenTelemetry configuration for Azure Monitor with exception filtering.

This module configures the azure-monitor-opentelemetry SDK to:
1. Send telemetry to Azure Application Insights
2. Filter out benign exceptions (cache race conditions) before export
3. Preserve logging filter functionality

IMPORTANT: This replaces Azure App Service auto-instrumentation.
Set ApplicationInsightsAgent_EXTENSION_VERSION=disabled in Azure.
"""

import logging
import os
import re
import threading

from azureproject.logging_utils import PIIMaskingFilter

logger = logging.getLogger(__name__)

# Exceptions to suppress from telemetry (fully qualified class names)
SUPPRESSED_EXCEPTIONS = {
    "psycopg.errors.UniqueViolation",
    "django.db.utils.IntegrityError",
}

# Specific error messages to suppress (substring match)
SUPPRESSED_MESSAGES = {
    "django_cache_pkey",  # Cache race condition
    "duplicate key value violates unique constraint",
}


def should_suppress_exception(exception_type: str, exception_message: str = "") -> bool:
    """
    Check if an exception should be suppressed from telemetry.

    Args:
        exception_type: The fully qualified exception class name
        exception_message: The exception message

    Returns:
        True if the exception should be suppressed
    """
    # Check if exception type is in suppressed list
    if exception_type in SUPPRESSED_EXCEPTIONS:
        # For IntegrityError, only suppress if it's a cache-related error
        if "IntegrityError" in exception_type:
            return any(msg in exception_message for msg in SUPPRESSED_MESSAGES)
        return True

    # Check if message contains suppressed patterns
    if any(msg in exception_message for msg in SUPPRESSED_MESSAGES):
        return True

    return False


def _span_has_only_suppressed_exceptions(span) -> bool:
    """
    Check if a span contains ONLY suppressed exceptions.

    Returns True only if:
    - The span has exception events, AND
    - ALL exception events should be suppressed

    This ensures we don't drop spans with real errors mixed with cache errors.
    """
    if not hasattr(span, "events") or not span.events:
        return False

    exception_events = [e for e in span.events if e.name == "exception"]
    if not exception_events:
        return False

    # Check if ALL exceptions should be suppressed
    for event in exception_events:
        attrs = event.attributes or {}
        exc_type = str(attrs.get("exception.type", ""))
        exc_msg = str(attrs.get("exception.message", ""))

        if not should_suppress_exception(exc_type, exc_msg):
            return False  # Found a real exception - don't suppress this span

    # All exceptions in this span should be suppressed
    logger.debug(f"Suppressing span with {len(exception_events)} cache exceptions")
    return True


class SensitiveQueryRedactionProcessor:
    """
    Span processor that redacts credentials carried in URL query strings.

    The ``requests`` auto-instrumentation records the full URL of every
    outbound call as a dependency span. The Facebook Graph photo calls pass the
    member's live access token in that query string, so without this the token
    would be exported to Application Insights with the span. URL attributes are
    rewritten in ``on_start``, while the span is still writable; the failure
    details (``exception`` events and the error status description, which embed
    the same URL) are rewritten in ``_on_ending``. Both run before any exporter
    sees the span, so the order relative to the exporting processor does not
    matter. Limitation: an instrumentation that sets a URL attribute only
    *after* the span has started is not covered.
    """

    URL_ATTRIBUTES = ("http.url", "url.full", "http.target", "url.query")
    SECRET_QUERY_PARAM = re.compile(
        r"((?:access_token|client_secret|fb_exchange_token|refresh_token)=)[^&\s#]+",
        re.IGNORECASE,
    )

    def on_start(self, span, parent_context=None):
        """Rewrite secret query parameters in URL-bearing attributes."""
        attributes = getattr(span, "attributes", None) or {}
        for key in self.URL_ATTRIBUTES:
            value = attributes.get(key)
            if isinstance(value, str) and self.SECRET_QUERY_PARAM.search(value):
                span.set_attribute(
                    key, self.SECRET_QUERY_PARAM.sub(r"\1REDACTED", value)
                )

    def _redact(self, value):
        if isinstance(value, str):
            return self.SECRET_QUERY_PARAM.sub(r"\1REDACTED", value)
        return value

    def _on_ending(self, span):
        """Redact failure details just before the span is handed to exporters.

        A failed call records an ``exception`` event (message and stacktrace
        embed the request URL, query string included) and an error status
        description after ``on_start``, so those are scrubbed here. Telemetry
        must never break a request, hence the blanket guard.
        """
        try:
            from opentelemetry.trace import Status

            # The span's event list is a BoundedList (no item assignment), but
            # each Event owns its attribute mapping, so swap that in place.
            for event in list(getattr(span, "_events", None) or []):
                attributes = event.attributes or {}
                redacted = {k: self._redact(v) for k, v in attributes.items()}
                if redacted != dict(attributes):
                    event._attributes = redacted

            status = getattr(span, "_status", None)
            description = getattr(status, "description", None)
            if (
                isinstance(description, str)
                and self._redact(description) != description
            ):
                span._status = Status(status.status_code, self._redact(description))
        except Exception:
            logger.debug("Span credential redaction failed", exc_info=True)

    def on_end(self, span):
        """Nothing to do once the span has ended."""

    def shutdown(self):
        """Nothing to release."""

    def force_flush(self, timeout_millis=30000):
        """Nothing is buffered."""
        return True


class DependencyFilteringProcessor:
    """
    Span processor that filters out low-value dependency calls to reduce costs.

    This processor drops telemetry for:
    - Static file requests (CSS, JS, images)
    - Health check endpoints
    - Azure internal calls
    """

    # URLs to exclude from dependency tracking
    EXCLUDED_PATHS = {
        "/static/",
        "/media/",
        "/healthz/",
        "/readyz/",
        "/favicon.ico",
        ".css",
        ".js",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".svg",
        ".woff",
        ".woff2",
        ".ttf",
    }

    def __init__(self):
        from opentelemetry.trace import SpanContext, TraceFlags

        self._SpanContext = SpanContext
        self._TraceFlags = TraceFlags

    def on_start(self, span, parent_context=None):
        """Called when a span is started."""
        pass

    def _on_ending(self, span):
        """Called when a span is ending (before on_end). Required by newer opentelemetry-sdk."""
        pass

    def on_end(self, span):
        """Filter out low-value dependency spans."""
        # Check if this is an HTTP span
        if hasattr(span, "attributes") and span.attributes:
            url = str(span.attributes.get("http.url", ""))
            target = str(span.attributes.get("http.target", ""))

            # Check if URL or target matches excluded patterns
            for excluded in self.EXCLUDED_PATHS:
                if excluded in url or excluded in target:
                    # Mark as not sampled to prevent export
                    span._context = self._SpanContext(
                        span.context.trace_id,
                        span.context.span_id,
                        span.context.is_remote,
                        self._TraceFlags(self._TraceFlags.DEFAULT),
                        span.context.trace_state,
                    )
                    return

    def shutdown(self):
        """Called when the SDK is shut down."""
        pass

    def force_flush(self, timeout_millis=30000):
        """Force flush any pending spans."""
        return True


class ExceptionFilteringProcessor:
    """
    Span processor that filters out spans containing only suppressed exceptions.

    This processor marks spans for non-export by setting TraceFlags.DEFAULT
    when the span contains only benign exceptions (like cache race conditions).
    """

    def __init__(self):
        from opentelemetry.trace import SpanContext, TraceFlags

        self._SpanContext = SpanContext
        self._TraceFlags = TraceFlags

    def on_start(self, span, parent_context=None):
        """Called when a span is started. We don't filter here."""
        pass

    def _on_ending(self, span):
        """Called when a span is ending (before on_end). Required by newer opentelemetry-sdk."""
        pass

    def on_end(self, span):
        """
        Called when a span is ended.

        If the span contains only suppressed exceptions, we modify its context
        to prevent export by setting TraceFlags.DEFAULT (not sampled).
        """
        if _span_has_only_suppressed_exceptions(span):
            # Mark span as not sampled to prevent export
            span._context = self._SpanContext(
                span.context.trace_id,
                span.context.span_id,
                span.context.is_remote,
                self._TraceFlags(self._TraceFlags.DEFAULT),
                span.context.trace_state,
            )
            logger.debug(
                f"Filtered span {span.name} containing only suppressed exceptions"
            )

    def shutdown(self):
        """Called when the SDK is shut down."""
        pass

    def force_flush(self, timeout_millis=30000):
        """Force flush any pending spans."""
        return True


def configure_azure_monitor_telemetry(environment="production"):
    """
    Configure Azure Monitor OpenTelemetry SDK with exception filtering and sampling.

    This function:
    1. Checks for Application Insights connection string
    2. Configures azure-monitor-opentelemetry with custom span processor
    3. Sets up Django instrumentation automatically
    4. Configures sampling to reduce data ingestion costs
    5. Sets cloud_RoleName via service.name resource attribute
    6. Falls back gracefully if connection string is missing (local dev)

    Call this once at application startup (in production.py).

    Args:
        environment: Deployment environment name ("production" or "staging").
                     Sets cloud_RoleName to "crush.lu-{environment}" in App Insights.

    Environment Variables:
        APPLICATIONINSIGHTS_CONNECTION_STRING: Required for telemetry
        ENABLE_LIVE_METRICS: Set to 'false' to disable Live Metrics (default: true)
        TELEMETRY_SAMPLING_RATE: Sampling rate 0.0-1.0 (default: 0.1 = 10%)
    """
    connection_string = os.environ.get("APPLICATIONINSIGHTS_CONNECTION_STRING")

    if not connection_string:
        logger.info(
            "APPLICATIONINSIGHTS_CONNECTION_STRING not set. "
            "Telemetry will not be sent to Azure Monitor."
        )
        return False

    # Allow disabling Live Metrics to avoid timeout issues during deployment
    enable_live_metrics = (
        os.environ.get("ENABLE_LIVE_METRICS", "false").lower() == "true"
    )

    # Sampling rate: 0.1 = 10% (keep 10% of traces, drop 90%)
    # This can reduce costs by 90% while maintaining statistical visibility
    sampling_rate = float(os.environ.get("TELEMETRY_SAMPLING_RATE", "0.05"))

    try:
        from azure.monitor.opentelemetry import configure_azure_monitor
        from opentelemetry.sdk.resources import Resource

        # Create filtering processors
        exception_filter = ExceptionFilteringProcessor()
        dependency_filter = DependencyFilteringProcessor()
        # Redacts access tokens in outbound URLs (Facebook Graph) before export
        query_redaction = SensitiveQueryRedactionProcessor()

        # Set cloud_RoleName via service.name resource attribute.
        # This overrides the Azure App Service resource detector default
        # and enables filtering by environment in App Insights dashboards/alerts.
        service_name = f"crush.lu-{environment}"
        resource = Resource.create({"service.name": service_name})

        # Configure Azure Monitor with our custom processors and sampling
        # The SDK automatically instruments Django, requests, urllib
        configure_azure_monitor(
            connection_string=connection_string,
            resource=resource,
            # Add our custom span processors for filtering
            span_processors=[query_redaction, dependency_filter, exception_filter],
            # Use Azure Monitor's ApplicationInsightsSampler (NOT TraceIdRatioBased).
            # TraceIdRatioBased passed as `sampler=` is silently ignored.
            # sampling_ratio properly sets ItemCount on sampled records for
            # statistical accuracy and works with Live Metrics.
            sampling_ratio=sampling_rate,
            # Configure logging integration - use root logger namespace
            logger_name="",  # Empty string = root logger
            # Enable Live Metrics for real-time dashboard monitoring (1-second latency)
            # Can be disabled by setting ENABLE_LIVE_METRICS=false
            enable_live_metrics=enable_live_metrics,
            # Disable performance counters (CPU, memory, GC metrics sent every few seconds).
            # These are redundant with free Azure Monitor platform metrics and were
            # consuming ~1.13 GB/month (~$3/mo) that bypasses sampling.
            enable_performance_counters=False,
        )
        instrument_database()
        # configure_azure_monitor() just put its own LoggingHandler on root.
        # Mask it before anything else logs through it.
        mask_pii_on_otel_handlers()

        logger.info(
            f"Azure Monitor OpenTelemetry configured for '{environment}' "
            f"(cloud_RoleName: {service_name}) with exception filtering, "
            f"{sampling_rate*100:.0f}% sampling, performance counters disabled "
            f"(Live Metrics: {'enabled' if enable_live_metrics else 'disabled'}). "
            "Auto-instrumentation should be DISABLED in Azure App Service."
        )
        return True

    except ImportError as e:
        logger.warning(
            f"azure-monitor-opentelemetry package not installed: {e}. "
            "Telemetry will not be sent to Azure Monitor."
        )
        return False
    except Exception as e:
        # Don't let telemetry configuration errors break the app
        logger.error(f"Failed to configure Azure Monitor telemetry: {e}")
        return False


def instrument_database():
    """Record database queries as dependencies.

    configure_azure_monitor() only instruments psycopg2 and skips every other
    database driver, so psycopg 3 is added here.
    """
    try:
        from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor

        PsycopgInstrumentor().instrument()
    except Exception as e:
        # Losing query telemetry must not cost the rest of it.
        logger.warning(f"Database queries will not reach App Insights: {e}")


# Serialises the scan-then-attach below. Two callers finding no handler before
# either adds one would leave root with two, and every record in that worker
# would export twice for the rest of its life — inflating the very AppTraces
# counts this module exists to make trustworthy.
_attach_otel_handler_lock = threading.Lock()


def _otel_logging_handler_classes():
    """Both LoggingHandler classes that export Python logs to App Insights.

    ``configure_azure_monitor()`` attaches the one from
    ``opentelemetry-instrumentation-logging``; this module attaches the SDK one.
    They are unrelated classes, so an isinstance check needs both.
    """
    classes = []
    try:
        from opentelemetry.sdk._logs import LoggingHandler as SdkLoggingHandler

        classes.append(SdkLoggingHandler)
    except ImportError:
        pass
    try:
        from opentelemetry.instrumentation.logging.handler import (
            LoggingHandler as InstrumentationLoggingHandler,
        )

        classes.append(InstrumentationLoggingHandler)
    except ImportError:
        pass
    return tuple(classes)


def _ensure_pii_masking(handler):
    """Add one PIIMaskingFilter to ``handler`` unless it already has one.

    ``Handler.addFilter`` only dedupes by identity, so a fresh filter on every
    per-worker re-attach would pile up.
    """
    if not any(isinstance(f, PIIMaskingFilter) for f in handler.filters):
        handler.addFilter(PIIMaskingFilter())


def mask_pii_on_otel_handlers():
    """Put PIIMaskingFilter on every OTel LoggingHandler on the root logger.

    These handlers ship INFO+ records to Application Insights. The
    ``pii_masking`` filter in ``LOGGING`` sits on the ERROR-only console
    handler and never sees those records, which is how member addresses
    reached ``AppTraces`` (observed 2026-10-10). Idempotent.
    """
    classes = _otel_logging_handler_classes()
    if not classes:
        return
    for handler in logging.getLogger().handlers:
        if isinstance(handler, classes):
            _ensure_pii_masking(handler)


def attach_otel_logging_handler_to_root(level=logging.INFO):
    """
    Explicitly attach the OpenTelemetry LoggingHandler to the Python root logger.

    WHY THIS EXISTS:
    `azure.monitor.opentelemetry.configure_azure_monitor(logger_name="")` attaches
    a LoggingHandler to the root logger at configure time. However, Django's
    `logging.config.dictConfig(LOGGING)` runs AFTER settings import and can clear
    or replace handlers on configured loggers depending on
    `disable_existing_loggers` and handler wiring. The net effect observed in
    production: `traces` and `exceptions` tables stayed empty for 7+ days while
    `requests` kept flowing.

    Calling this function AFTER Django has applied its LOGGING dictConfig
    guarantees a live OTel handler on the root logger, so every Python log
    record becomes an App Insights `traces` row, independent of any
    trace-context sampling decision on spans.

    Safe to call multiple times — it will only attach one OTel handler. Every
    call also makes sure each OTel handler on root carries PIIMaskingFilter,
    including one it did not attach itself.

    Returns True on success, False otherwise.
    """
    try:
        from opentelemetry._logs import get_logger_provider
        from opentelemetry.sdk._logs import LoggingHandler
    except ImportError as e:
        logger.warning(
            f"Cannot attach OTel LoggingHandler to root: {e}. "
            "Python log records will not reach Application Insights."
        )
        return False

    logger_provider = get_logger_provider()
    if logger_provider is None:
        logger.warning(
            "No OpenTelemetry LoggerProvider configured; "
            "call configure_azure_monitor_telemetry() first."
        )
        return False

    root_logger = logging.getLogger()

    # The scan and the attach have to be one step. `ready()` and
    # RuntimeLoggingCanaryMiddleware both call this, and the middleware runs on
    # a thread pool under the ASGI worker, so "check, then add" is racy.
    with _attach_otel_handler_lock:
        # Runs before the early return below: the per-worker re-attach takes
        # that return on every call after the first.
        mask_pii_on_otel_handlers()

        # Idempotency: don't attach a second OTel handler if one is already present
        for existing in root_logger.handlers:
            if isinstance(existing, LoggingHandler):
                logger.debug("OTel LoggingHandler already attached to root logger")
                return True

        handler = LoggingHandler(level=level, logger_provider=logger_provider)
        # Before addHandler, so it never exports a record unmasked.
        _ensure_pii_masking(handler)
        root_logger.addHandler(handler)
        # Ensure root level is low enough to propagate records to the OTel handler
        if root_logger.level > level or root_logger.level == logging.NOTSET:
            root_logger.setLevel(level)

    logger.info(
        "OTel LoggingHandler attached to root logger at level %s — "
        "Python log records will now be exported to Application Insights.",
        logging.getLevelName(level),
    )
    return True


# Legacy function for backward compatibility
def configure_exception_filtering(environment="production"):
    """
    Legacy function - now calls configure_azure_monitor_telemetry().

    Kept for backward compatibility with existing imports.
    """
    return configure_azure_monitor_telemetry(environment=environment)


class SuppressedExceptionFilter(logging.Filter):
    """
    Logging filter that suppresses benign exceptions from logs.

    This filter works alongside the OpenTelemetry processor to also
    suppress these exceptions from Django's logging system.

    Usage:
        Add to logging config:
        'filters': {
            'suppress_cache_errors': {
                '()': 'azureproject.telemetry_config.SuppressedExceptionFilter',
            }
        }
    """

    def filter(self, record):
        """
        Filter log records to suppress benign exceptions.

        Returns False to suppress the record, True to allow it.
        """
        # Check if this is an exception log
        if record.exc_info:
            exc_type = record.exc_info[0]
            if exc_type:
                exc_type_name = f"{exc_type.__module__}.{exc_type.__name__}"
                exc_message = str(record.exc_info[1]) if record.exc_info[1] else ""

                if should_suppress_exception(exc_type_name, exc_message):
                    return False  # Suppress this log

        # Check message content
        msg = (
            str(record.getMessage())
            if hasattr(record, "getMessage")
            else str(record.msg)
        )
        if any(suppressed in msg for suppressed in SUPPRESSED_MESSAGES):
            return False  # Suppress this log

        return True  # Allow this log
