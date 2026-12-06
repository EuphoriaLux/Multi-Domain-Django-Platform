"""Public format guide and date selection for Single Parents Night."""

from datetime import timedelta

from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from crush_lu.models import MeetupEvent


class SingleParentsNightGuideTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client(HTTP_HOST="crush.lu")
        self.now = timezone.now()
        self.path = "/en/single-parents-night/"

    def make_event(self, title, days, **overrides):
        fields = {
            "event_type": "single_parents",
            "is_published": True,
            "date_time": self.now + timedelta(days=days),
            "registration_deadline": self.now + timedelta(days=days, hours=-1),
            "location": "Private venue name",
            "address": "123 Private Venue Road",
            "max_participants": 20,
        }
        fields.update(overrides)
        return MeetupEvent.objects.create(title=title, **fields)

    def test_is_a_permanent_guide_even_without_an_open_date(self):
        response = self.client.get(self.path)
        self.assertContains(response, "No new date is open for booking yet.")
        self.assertContains(response, 'href="/en/events/" class="btn-crush-primary"')
        self.assertContains(response, "No scores, no competition")

    def test_links_the_earliest_public_open_edition_without_venue_details(self):
        self.make_event("Past", -1)
        self.make_event("Unpublished", 1, is_published=False)
        self.make_event("Cancelled", 2, is_cancelled=True)
        self.make_event("Invitation only", 3, is_private_invitation=True)
        self.make_event("Other format", 4, event_type="mixer")
        self.make_event(
            "Closed", 5, registration_deadline=self.now - timedelta(hours=1)
        )
        earliest = self.make_event("Next Single Parents Night", 6)
        self.make_event("Later date", 7)
        response = self.client.get(self.path)
        self.assertEqual(response.context["next_event"], earliest)
        self.assertContains(response, f'href="/en/events/{earliest.pk}/"')
        self.assertNotContains(response, "Private venue name")
        self.assertNotContains(response, "123 Private Venue Road")
        self.assertNotContains(response, "Invitation only")

    def test_is_discoverable_from_events_how_it_works_and_sitemap(self):
        for path in ("/en/events/", "/en/how-it-works/", "/sitemap.xml"):
            with self.subTest(path=path):
                self.assertContains(self.client.get(path), self.path)

    def test_french_and_german_guide_render_localized_copy(self):
        for lang, heading in (
            ("fr", "Une soirée rien que pour vous."),
            ("de", "Ein Abend nur für dich."),
        ):
            with self.subTest(lang=lang):
                self.assertContains(
                    self.client.get(f"/{lang}/single-parents-night/"), heading
                )
