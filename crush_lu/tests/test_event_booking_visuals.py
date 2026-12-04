"""Public event discovery and booking presentation."""

from datetime import timedelta
from decimal import Decimal

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from crush_lu.models import MeetupEvent
from crush_lu.models.events import EventMenuOption
from crush_lu.tests.test_ux_wave4_design_sweep import buttons, with_class


class EventBookingVisualTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client(HTTP_HOST="crush.lu")
        now = timezone.now()
        self.event = MeetupEvent.objects.create(
            title="Moselle Tasting Mixer",
            description="Meet a local winemaker.",
            date_time=now + timedelta(days=7),
            registration_deadline=now + timedelta(days=6),
            event_type="wine_tasting",
            location="Private venue name",
            address="123 Private Venue Road",
            max_participants=14,
            registration_fee=Decimal("10"),
            is_published=True,
            profile_requirement="none",
            languages=["en", "fr"],
        )
        self.url = f"/en/events/{self.event.pk}/"

    def test_upcoming_cards_precede_secondary_calls_to_action(self):
        html = self.client.get("/en/events/").content.decode()
        # Search after the upcoming panel so title mentions in JSON-LD do not
        # stand in for the actual event card.
        panel = html.split('id="events-panel-upcoming"', 1)[1]
        card_title = panel.index(self.event.title)
        self.assertLess(panel.index("data-event-card-date"), card_title)
        self.assertLess(
            card_title, panel.index("Create a free account to register for events.")
        )
        self.assertNotIn("+ Tasting formulas", panel)
        EventMenuOption.objects.create(event=self.event, name="Discovery", price=12)
        self.assertContains(self.client.get("/en/events/"), "+ Tasting formulas")

    def test_guest_registration_keeps_event_context_without_exposing_address(self):
        response = self.client.get(self.url)
        panel = buttons(response.content.decode(), "event-cta-panel")
        primary = with_class(panel, "btn-crush-primary")
        self.assertEqual(len(primary), 1)
        self.assertEqual(primary[0]["href"], f"/en/signup/?event={self.event.pk}")
        self.assertNotContains(response, self.event.address)

    def test_closed_event_does_not_offer_guest_registration(self):
        self.event.registration_deadline = timezone.now() - timedelta(hours=1)
        self.event.save(update_fields=["registration_deadline"])
        response = self.client.get(self.url)
        self.assertContains(response, "Registration is closed for this event.")
        self.assertFalse(
            with_class(
                buttons(response.content.decode(), "event-cta-panel"),
                "btn-crush-primary",
            )
        )

    def test_tasting_costs_show_only_options_that_can_be_booked(self):
        EventMenuOption.objects.create(
            event=self.event, name="Discovery", price=12, is_minimum=True
        )
        EventMenuOption.objects.create(
            event=self.event, name="Alcohol-free", price=6, exempt_from_minimum=True
        )
        EventMenuOption.objects.create(event=self.event, name="Below minimum", price=5)
        EventMenuOption.objects.create(
            event=self.event, name="Inactive", price=30, is_active=False
        )
        html = self.client.get(self.url).content.decode()
        details = html.split('id="event-description-text"', 1)[0].split("<main", 1)[1]
        self.assertLess(
            details.index("Event languages:"), details.index("data-event-price-summary")
        )
        summary = details.split("data-event-price-summary", 1)[1].split("</div>", 1)[0]
        self.assertIn("€10", summary)
        self.assertIn("paid on site", summary)
        self.assertIn("Discovery · €12", summary)
        self.assertIn("Alcohol-free · €6", summary)
        self.assertNotIn("Below minimum", summary)
        self.assertNotIn("Inactive", summary)
        self.assertNotIn(self.event.address, summary)
