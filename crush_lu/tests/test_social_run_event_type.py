"""Crush Social Run uses regular signup and the existing per-type banners."""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase
from django.utils import timezone

from crush_lu.models import EventTypeBanner, MeetupEvent
from hub.models import OFFER_EVENT_TYPE_CHOICES


class SocialRunEventTypeTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client(HTTP_HOST="crush.lu")

    def make_event(self, **overrides):
        now = timezone.now()
        return MeetupEvent.objects.create(
            **{
                "title": "Sunday running group",
                "description": "A relaxed run together.",
                "event_type": "social_run",
                "date_time": now + timedelta(days=10),
                "registration_deadline": now + timedelta(days=9),
                "location": "Luxembourg",
                "address": "1 Rue de Test",
                "max_participants": 12,
                "profile_requirement": "none",
                "is_published": True,
                **overrides,
            }
        )

    def test_selectable_in_event_and_default_banner_admin(self):
        admin = get_user_model().objects.create_superuser(
            "run-admin", "run-admin@example.com", "test-password"
        )
        self.client.force_login(admin)
        for model in ("meetupevent", "eventtypebanner"):
            with self.subTest(model=model):
                response = self.client.get(f"/crush-admin/crush_lu/{model}/add/")
                self.assertContains(response, '<option value="social_run">')
                self.assertContains(response, "Crush Social Run")

    def test_partner_offer_uses_the_same_choice(self):
        self.assertIn(("social_run", "Crush Social Run"), OFFER_EVENT_TYPE_CHOICES)
        self.assertEqual(OFFER_EVENT_TYPE_CHOICES, MeetupEvent.EVENT_TYPE_CHOICES)

    def test_localized_listing_and_detail_use_running_fallback(self):
        self.make_event(title="A mixer for comparison", event_type="mixer")
        event = self.make_event()
        for lang, label in [
            ("en", "Crush Social Run"),
            ("fr", "Footing convivial Crush"),
            ("de", "Crush-Lauftreff"),
        ]:
            with self.subTest(lang=lang):
                listing = self.client.get(f"/{lang}/events/")
                self.assertContains(listing, 'data-filter-type="social_run"')
                self.assertContains(listing, label)
                self.assertContains(listing, "Bouncy forward motion")
                detail = self.client.get(f"/{lang}/events/{event.pk}/")
                self.assertContains(detail, label)
                self.assertContains(detail, "Bouncy forward motion")
        detail = self.client.get(f"/en/events/{event.pk}/")
        self.assertContains(detail, f'href="/en/signup/?event={event.pk}"')

    def test_social_run_picks_its_own_default_and_honors_event_upload(self):
        EventTypeBanner.objects.create(
            event_type="activity", image="crush_lu/events/banners/activity.png"
        )
        self.assertFalse(self.make_event().image)
        image = "crush_lu/events/banners/social-run.png"
        EventTypeBanner.objects.create(event_type="social_run", image=image)
        self.assertEqual(self.make_event().image.name, image)
        override = "crush_lu/events/banners/different-run.png"
        self.assertEqual(self.make_event(image=override).image.name, override)

    def test_unpublished_run_is_not_listed(self):
        event = self.make_event(is_published=False)
        self.assertNotContains(self.client.get("/en/events/"), event.title)
        self.assertEqual(self.client.get(f"/en/events/{event.pk}/").status_code, 404)
