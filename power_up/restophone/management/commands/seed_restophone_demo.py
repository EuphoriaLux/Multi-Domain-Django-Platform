"""Seed a Crush.lu-branded 6-table Restophone pilot venue for local testing."""

from __future__ import annotations

from django.core.management.base import BaseCommand
from django.urls import reverse

from power_up.restophone.models import RestophoneTable, RestophoneVenue


class Command(BaseCommand):
    help = "Create or update the Crush.lu Restophone Pilot venue and 6 tables."

    def add_arguments(self, parser):
        parser.add_argument("--tables", type=int, default=6)
        parser.add_argument("--base-url", default="http://power-up.localhost:8000")

    def handle(self, *args, **options):
        num_tables = max(2, min(40, options["tables"]))
        base_url = options["base_url"].rstrip("/")

        venue, created = RestophoneVenue.objects.get_or_create(
            slug="crush-pilot",
            defaults={
                "name": "Crush.lu Restophone Pilot",
                "branding": RestophoneVenue.Branding.CRUSH,
                "display_title": "Crush.lu",
                "subtitle": "Pick a table to start a conversation",
            },
        )
        action = "Created" if created else "Using existing"
        self.stdout.write(self.style.SUCCESS(f"{action} venue: {venue.name} ({venue.slug})"))

        for n in range(1, num_tables + 1):
            label = f"Table {n}"
            table, _ = RestophoneTable.objects.get_or_create(
                venue=venue,
                label=label,
                defaults={"number": n, "is_active": True},
            )
            path = reverse(
                "restophone:table_kiosk",
                urlconf="azureproject.urls_power_up",
                kwargs={"device_token": table.device_token},
            )
            self.stdout.write(f"  {label}: {base_url}{path}")

        host_path = reverse(
            "restophone:host_console",
            urlconf="azureproject.urls_power_up",
            kwargs={"venue_slug": venue.slug},
        )
        self.stdout.write(f"  Host Console: {base_url}{host_path}")
