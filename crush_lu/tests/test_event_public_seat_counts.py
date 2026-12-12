"""Public seat counts stay hidden while an event is below its fill threshold.

Coaches asked (2026-12-10) to stop showing how many people signed up: a low
count on the event page stops others from registering. Public surfaces now say
"Only X spots left" only once the event is at least
``CRUSH_EVENT_SEATS_PUBLIC_FROM_PERCENT`` full (default 50). Gender pools are
covered in ``test_event_gender_availability.py``.
"""

import json
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from crush_lu.models import EventRegistration, MeetupEvent, UserDataConsent

User = get_user_model()


@override_settings(CRUSH_EVENT_SEATS_PUBLIC_FROM_PERCENT=50)
class PublicSeatCountTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client(HTTP_HOST="crush.lu")
        self.event = MeetupEvent.objects.create(
            title="Single Parents Night",
            description="Public seat count test",
            event_type="mixer",
            date_time=timezone.now() + timedelta(days=10),
            registration_deadline=timezone.now() + timedelta(days=8),
            location="Luxembourg",
            address="1 Rue de Test",
            max_participants=10,
            is_published=True,
            profile_requirement="none",
        )

    def _fill(self, n):
        for i in range(n):
            user = User.objects.create_user(
                username=f"seat{i}@test.com", email=f"seat{i}@test.com"
            )
            EventRegistration.objects.create(
                event=self.event, user=user, status="confirmed"
            )

    def _detail(self):
        response = self.client.get(f"/en/events/{self.event.id}/")
        self.assertEqual(response.status_code, 200)
        return response

    # -- model -------------------------------------------------------------

    def test_threshold_boundary(self):
        self._fill(4)
        self.assertFalse(self.event.public_seat_counts_visible())
        self.assertIsNone(self.event.public_spots_remaining)
        EventRegistration.objects.create(
            event=self.event,
            user=User.objects.create_user(username="fifth", email="fifth@test.com"),
            status="confirmed",
        )
        self.assertTrue(self.event.public_seat_counts_visible())
        self.assertEqual(self.event.public_spots_remaining, 5)

    @override_settings(CRUSH_EVENT_SEATS_PUBLIC_FROM_PERCENT=0)
    def test_zero_threshold_always_shows(self):
        self.assertEqual(self.event.public_spots_remaining, 10)

    # -- event detail page -------------------------------------------------

    def test_detail_hides_counts_below_threshold(self):
        self._fill(2)
        response = self._detail()
        self.assertIsNone(response.context["public_spots_left"])
        self.assertNotContains(response, "spots left")
        self.assertNotContains(response, "Spots remaining")
        self.assertContains(response, "Max participants: 10")
        data = json.loads(response.context["event_jsonld"])
        self.assertNotIn("remainingAttendeeCapacity", data)
        self.assertEqual(data["maximumAttendeeCapacity"], 10)

    def test_detail_shows_spots_left_once_half_full(self):
        self._fill(7)
        response = self._detail()
        self.assertEqual(response.context["public_spots_left"], 3)
        self.assertContains(response, "Only 3 spots left")
        self.assertContains(response, "Spots remaining: 3")
        data = json.loads(response.context["event_jsonld"])
        self.assertEqual(data["remainingAttendeeCapacity"], 3)

    def test_deadline_within_three_days_shows_instead_of_count(self):
        self.event.registration_deadline = timezone.now() + timedelta(days=2)
        self.event.save()
        response = self._detail()
        self.assertContains(response, "data-registration-closes-soon")
        self.assertContains(response, "Registration closes")
        self.assertNotContains(response, "spots left")

    def test_distant_deadline_shows_no_closing_line(self):
        response = self._detail()
        self.assertNotContains(response, "data-registration-closes-soon")

    def test_member_view_follows_the_same_rule(self):
        viewer = User.objects.create_user(username="viewer", email="v@test.com")
        UserDataConsent.objects.update_or_create(
            user=viewer, defaults={"crushlu_consent_given": True}
        )
        self.client.force_login(viewer)
        self._fill(1)
        self.assertNotContains(self._detail(), "spots left")

    # -- event list card ---------------------------------------------------

    def test_card_hides_low_count(self):
        self._fill(1)
        response = self.client.get("/en/events/")
        self.assertContains(response, "Single Parents Night")
        self.assertNotContains(response, "Only 9 spots left")

    def test_card_shows_scarcity_once_half_full(self):
        self._fill(6)
        response = self.client.get("/en/events/")
        self.assertContains(response, "Only 4 spots left")

    # -- announcement email ------------------------------------------------

    def test_announcement_email_omits_low_count(self):
        from crush_lu.newsletter_service import render_event_announcement

        recipient = User.objects.create_user(
            username="reader", email="reader@test.com", first_name="Reader"
        )
        _, html = render_event_announcement(self.event, recipient, "en")
        self.assertNotIn("spots remaining", html)
        self.assertNotIn("spot remaining", html)
