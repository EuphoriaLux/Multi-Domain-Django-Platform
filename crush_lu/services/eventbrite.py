"""
Eventbrite seat sync for Crush.lu.

Some crush.lu events are also listed on Eventbrite for reach. The listing
carries a free "info only" ticket that sends people to crush.lu, where the seat
is actually booked and paid. Without a link between the two, the Eventbrite
listing keeps offering that ticket after the crush.lu event is full, and people
keep arriving on a sold-out event page.

This module closes that gap with one rule: **the linked Eventbrite ticket
classes are on sale exactly while the crush.lu event accepts public sign-ups.**
"Accepts" is defined once, in :func:`desired_sale_state`, from the model's own
helpers: published, not cancelled, before the registration deadline and the
start, not invitation-only, and not full for a non-Premium member (reserved
Premium seats count as taken, and ``pending`` seats hold a place just as they
do on crush.lu).

The switch is the ticket class ``hidden`` flag (a documented, reversible
private field, set with ``POST /v3/events/{id}/ticket_classes/{tc_id}/``).
Hiding rather than shrinking ``capacity`` keeps the ticket's own settings
intact, so reopening is the same call with ``hidden=false``.

Two paths call :func:`sync_listing`:

- live, after a registration or event change commits (``signals.py`` →
  ``tasks.sync_eventbrite_listing_task``) with a short timeout. Production runs
  tasks inline, so this happens inside the member's request; it never raises
  and costs no API call unless the state actually flips;
- hourly, ``manage.py sync_eventbrite_listings`` from the ``EventbriteSync``
  Azure Function timer. It is the source of truth: it catches the deadline
  passing (nothing saves a row then), bulk ``queryset.update()`` paths that
  skip signals, and retries any live push that failed.

Every write is refused unless all three hold: ``EVENTBRITE_SYNC_ENABLED`` is
true, ``EVENTBRITE_API_TOKEN`` is set, and ``EVENTBRITE_SYNC_ALLOWED`` is true
(production.py derives it from the slot-sticky ``DJANGO_ENV``, so a staging
slot never writes to a live listing).

Spec: ai-memory-hub/specs/2026-12-16-crush-eventbrite-seat-sync.md
References:
- https://www.eventbrite.com/platform/docs/ticket-classes
- https://www.eventbrite.com/platform/api#/reference/ticket-class/update
"""

from __future__ import annotations

import logging

from django.conf import settings

logger = logging.getLogger(__name__)

DEFAULT_API_BASE = "https://www.eventbriteapi.com/v3"


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class EventbriteError(Exception):
    """An Eventbrite call failed."""

    #: True when the failure breaks every listing the same way (token refused,
    #: permission, rate limit) rather than one listing.
    fatal = False

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def _api_error(response):
    try:
        body = response.json()
    except ValueError:
        body = {}
    detail = ""
    if isinstance(body, dict):
        detail = body.get("error_description") or body.get("error") or ""
    detail = detail or (response.text or "")[:500]
    error = EventbriteError(
        f"HTTP {response.status_code}: {detail}", response.status_code
    )
    error.fatal = response.status_code in (401, 403, 429)
    return error


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def _token() -> str:
    return (getattr(settings, "EVENTBRITE_API_TOKEN", "") or "").strip()


def disabled_reason() -> str:
    """Why listings may not be written from here, or "" when they may."""
    if not getattr(settings, "EVENTBRITE_SYNC_ENABLED", False):
        return "EVENTBRITE_SYNC_ENABLED is not true"
    if not getattr(settings, "EVENTBRITE_SYNC_ALLOWED", False):
        logger.warning(
            "EVENTBRITE_SYNC_ENABLED is set but this deployment is not allowed "
            "to write to Eventbrite (EVENTBRITE_SYNC_ALLOWED is false). Only "
            "production may change live listings."
        )
        return "EVENTBRITE_SYNC_ALLOWED is false on this deployment"
    if not _token():
        return "EVENTBRITE_API_TOKEN is not set"
    return ""


def is_sync_enabled() -> bool:
    return not disabled_reason()


def _api_base() -> str:
    return (
        getattr(settings, "EVENTBRITE_API_BASE_URL", "") or DEFAULT_API_BASE
    ).rstrip("/")


# ---------------------------------------------------------------------------
# HTTP client
# ---------------------------------------------------------------------------


class EventbriteClient:
    """The two calls the sync needs, with a bounded timeout and no retries."""

    def __init__(self, token=None, timeout=None, session=None):
        import requests

        self.timeout = (
            timeout
            if timeout is not None
            else getattr(settings, "EVENTBRITE_TIMEOUT_SECONDS", 10)
        )
        self.session = session or requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"Bearer {token or _token()}",
                "Accept": "application/json",
            }
        )

    def _request(self, method, path, **kwargs):
        import requests

        kwargs.setdefault("timeout", self.timeout)
        try:
            response = self.session.request(method, f"{_api_base()}{path}", **kwargs)
        except requests.RequestException as exc:
            raise EventbriteError(f"Request failed: {exc}") from exc
        if response.status_code >= 400:
            raise _api_error(response)
        try:
            return response.json()
        except ValueError as exc:
            raise EventbriteError("Eventbrite answered with non-JSON") from exc

    def list_ticket_classes(self, event_id):
        """Every ticket class on the listing, following pagination."""
        classes = []
        params = {}
        for _ in range(20):  # a listing with >1000 ticket classes is a bug
            body = self._request(
                "GET", f"/events/{event_id}/ticket_classes/", params=params
            )
            classes.extend(body.get("ticket_classes") or [])
            pagination = body.get("pagination") or {}
            if not pagination.get("has_more_items"):
                break
            params = {"continuation": pagination.get("continuation")}
        return classes

    def set_ticket_class_hidden(self, event_id, ticket_class_id, hidden):
        return self._request(
            "POST",
            f"/events/{event_id}/ticket_classes/{ticket_class_id}/",
            json={"ticket_class": {"hidden": bool(hidden)}},
        )


# ---------------------------------------------------------------------------
# Sync
# ---------------------------------------------------------------------------


def desired_sale_state(event) -> str:
    """``"open"`` while the crush.lu event takes public sign-ups, else ``"closed"``."""
    from crush_lu.models import EventbriteListingSync

    state = EventbriteListingSync.SaleState
    if getattr(event, "is_private_invitation", False):
        return state.CLOSED
    if not event.is_registration_accepting:
        return state.CLOSED
    if event.is_full_for(is_premium=False):
        return state.CLOSED
    return state.OPEN


def sync_listing(link, *, client=None, force=False, dry_run=False):
    """Bring one Eventbrite listing in line with its crush.lu event.

    Returns ``(action, sale_state)`` where action is ``"unchanged"``,
    ``"would_open"``/``"would_close"`` (dry run) or ``"opened"``/``"closed"``.
    Raises :class:`EventbriteError` after recording it on ``link``.
    """
    from crush_lu.models import EventbriteListingSync

    state = EventbriteListingSync.SaleState
    desired = desired_sale_state(link.event)
    verb = "open" if desired == state.OPEN else "close"

    if not force and link.sale_state == desired and not link.last_error:
        return "unchanged", desired
    if dry_run:
        return f"would_{verb}", desired

    client = client or EventbriteClient()
    hidden = desired == state.CLOSED
    try:
        wanted = link.ticket_class_id_list()
        if wanted:
            ids = wanted
        else:
            ids = [
                str(tc["id"])
                for tc in client.list_ticket_classes(link.eventbrite_event_id)
                if tc.get("id")
            ]
            if not ids:
                raise EventbriteError(
                    f"Eventbrite event {link.eventbrite_event_id} has no ticket "
                    f"classes to {verb}"
                )
        for ticket_class_id in ids:
            client.set_ticket_class_hidden(
                link.eventbrite_event_id, ticket_class_id, hidden
            )
    except EventbriteError as exc:
        link.mark_failure(exc)
        raise

    link.mark_success(desired)
    logger.info(
        "Eventbrite listing %s for event %s is now %s (%d ticket classes)",
        link.eventbrite_event_id,
        link.event_id,
        desired,
        len(ids),
    )
    return ("opened" if desired == state.OPEN else "closed"), desired


def sync_event(event_id, *, timeout=None):
    """Live path: sync the listing linked to ``event_id``, if any. Never raises.

    Called after a registration or an event edit commits. Cheap when nothing
    changed: one indexed lookup and the capacity count, no API call.
    """
    from crush_lu.models import EventbriteListingSync

    if not is_sync_enabled():
        return None
    link = (
        EventbriteListingSync.objects.select_related("event")
        .filter(event_id=event_id, is_active=True)
        .first()
    )
    if link is None:
        return None
    try:
        client = None
        if link.sale_state != desired_sale_state(link.event) or link.last_error:
            client = EventbriteClient(
                timeout=(
                    timeout
                    if timeout is not None
                    else getattr(settings, "EVENTBRITE_SIGNAL_TIMEOUT_SECONDS", 3)
                )
            )
        return sync_listing(link, client=client)
    except EventbriteError as exc:
        # Recorded on the row by sync_listing; the hourly sweep retries it.
        logger.warning(
            "Eventbrite live sync failed for event %s (listing %s): %s",
            event_id,
            link.eventbrite_event_id,
            exc,
        )
    except Exception:  # noqa: BLE001 - a booking must never fail on this
        logger.exception("Eventbrite live sync crashed for event %s", event_id)
    return None
