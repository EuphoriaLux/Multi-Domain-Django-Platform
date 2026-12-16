"""
Open or close every linked Eventbrite listing to match its crush.lu event.

A listing's ticket classes are on sale exactly while the crush.lu event takes
public sign-ups (see ``crush_lu/services/eventbrite.py``). Idempotent: a
listing whose state already matches costs no API call, so it runs hourly from
the ``EventbriteSync`` Azure Function timer. The sweep is what closes a
listing when the registration deadline passes (nothing saves a row then) and
retries any live push that failed.

Usage:
    python manage.py sync_eventbrite_listings
    python manage.py sync_eventbrite_listings --dry-run
    python manage.py sync_eventbrite_listings --event-id 33 --force

Requires EVENTBRITE_SYNC_ENABLED=true, EVENTBRITE_API_TOKEN and
EVENTBRITE_SYNC_ALLOWED (production only). Without them it says why and exits
cleanly, so the timer can ship first.

Exits non-zero when the sweep itself is broken (token refused, permission or
rate limit) so the timer invocation shows as Failed. A failure that belongs to
one listing (say a mistyped id) is recorded on its row, named in a WARNING and
does not fail the run, like ``sync_events_to_gbp``: otherwise one bad link
would fail the timer every hour. With --event-id every failure is fatal.
"""

import logging
import time
from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from crush_lu.models import EventbriteListingSync
from crush_lu.services import eventbrite

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Open or close linked Eventbrite listings to match crush.lu capacity."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--event-id", type=int)
        parser.add_argument(
            "--force",
            action="store_true",
            help="Push the state even when it already matches",
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        if not dry_run:
            reason = eventbrite.disabled_reason()
            if reason:
                self.stdout.write(f"Eventbrite sync disabled: {reason}. Nothing sent.")
                return

        links = EventbriteListingSync.objects.select_related("event").filter(
            is_active=True
        )
        if options["event_id"]:
            links = links.filter(event_id=options["event_id"])
        else:
            # Finished events need no further changes: Eventbrite ends sales at
            # the event's own end, and the last state pushed was "closed" once
            # the deadline passed.
            links = links.filter(
                event__date_time__gte=timezone.now() - timedelta(days=1)
            )

        client = None if dry_run else eventbrite.EventbriteClient()
        budget = getattr(settings, "EVENTBRITE_SWEEP_BUDGET_SECONDS", 90)
        started = time.monotonic()
        counts = {}
        failures = []
        for link in links:
            if time.monotonic() - started > budget:
                self.stdout.write("Time budget spent; the next run continues.")
                break
            try:
                action, state = eventbrite.sync_listing(
                    link, client=client, force=options["force"], dry_run=dry_run
                )
            except eventbrite.EventbriteError as exc:
                if exc.fatal or options["event_id"]:
                    raise CommandError(
                        f"Eventbrite listing {link.eventbrite_event_id} "
                        f"(event {link.event_id}): {exc}"
                    ) from exc
                failures.append(link)
                self.stdout.write(
                    f"FAILED event {link.event_id} listing "
                    f"{link.eventbrite_event_id}: {exc}"
                )
                continue
            counts[action] = counts.get(action, 0) + 1
            if action != "unchanged":
                self.stdout.write(
                    f"{action}: event {link.event_id} listing "
                    f"{link.eventbrite_event_id} -> {state}"
                )

        summary = ", ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "none"
        self.stdout.write(f"Eventbrite sweep done: {summary}, failed={len(failures)}")
        if failures:
            logger.warning(
                "[Eventbrite] %d listing(s) failed to sync: %s",
                len(failures),
                "; ".join(
                    f"event {link.event_id} listing {link.eventbrite_event_id}: "
                    f"{link.last_error}"
                    for link in failures
                ),
            )
