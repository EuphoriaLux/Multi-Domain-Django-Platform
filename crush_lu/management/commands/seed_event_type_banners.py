"""
Seed one default banner per event type from the banners events already use.

Organisers upload the same banner for every edition of a format, but each
upload got its own file name, so the command compares file contents (SHA-256)
to show which events share an image. For each event type without a default it
picks the banner of the most recent event that has one, and references that
stored file (nothing is copied or uploaded).

Dry run by default: it only reads. ``--apply`` creates the missing
``EventTypeBanner`` rows and gives the default to upcoming events of that type
that have no banner yet. Types that already have a default are left alone.

Usage:
    python manage.py seed_event_type_banners           # report only
    python manage.py seed_event_type_banners --apply   # create defaults + fill
"""

import hashlib
from collections import OrderedDict

from django.core.management.base import BaseCommand
from django.db import transaction

from crush_lu.models import EventTypeBanner, MeetupEvent


def _file_digest(field_file):
    try:
        with field_file.storage.open(field_file.name, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()[:12]
    except Exception as exc:  # missing blob, storage hiccup
        return f"unreadable ({type(exc).__name__})"


class Command(BaseCommand):
    help = "Seed a default banner per event type from existing event banners."

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Create the missing defaults and fill upcoming bannerless events.",
        )

    def handle(self, *args, apply=False, **options):
        existing = set(EventTypeBanner.objects.values_list("event_type", flat=True))
        labels = dict(MeetupEvent.EVENT_TYPE_CHOICES)
        events = MeetupEvent.objects.exclude(image="").exclude(image__isnull=True)
        picks = OrderedDict()

        for event_type, label in MeetupEvent.EVENT_TYPE_CHOICES:
            typed = list(
                events.filter(event_type=event_type).order_by("-date_time", "-pk")
            )
            if not typed:
                continue
            self.stdout.write(f"\n{label} ({event_type}): {len(typed)} with banner")
            groups = OrderedDict()
            for event in typed:
                groups.setdefault(_file_digest(event.image), []).append(event)
            for digest, members in groups.items():
                ids = ", ".join(f"#{e.pk}" for e in members)
                self.stdout.write(f"  image {digest}: {len(members)} event(s) {ids}")
            newest = typed[0]
            if event_type in existing:
                self.stdout.write("  -> default already set, left alone")
                continue
            picks[event_type] = newest.image.name
            self.stdout.write(
                f"  -> default = banner of #{newest.pk} "
                f"({newest.date_time:%Y-%m-%d}): {newest.image.name}"
            )

        missing = [
            labels[t]
            for t, _ in MeetupEvent.EVENT_TYPE_CHOICES
            if t not in existing and t not in picks
        ]
        if missing:
            self.stdout.write(
                "\nNo banner to seed from (set one in crush-admin): "
                + ", ".join(missing)
            )

        if not apply:
            self.stdout.write(
                self.style.WARNING("\nDry run: nothing written. Re-run with --apply.")
            )
            return

        created = filled = 0
        with transaction.atomic():
            for event_type, name in picks.items():
                banner = EventTypeBanner(event_type=event_type)
                banner.image.name = name
                banner.save()
                created += 1
                filled += banner.fill_missing_events()
        self.stdout.write(
            self.style.SUCCESS(
                f"\nCreated {created} default banner(s); "
                f"filled {filled} upcoming event(s) that had none."
            )
        )
