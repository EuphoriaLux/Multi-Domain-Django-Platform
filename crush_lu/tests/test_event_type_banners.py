"""Default banner per event type (Tom, 2026-12-10).

Organisers upload the same banner for every edition of a format. A new event
without its own banner now takes its type's default on save, and every surface
reading ``event.image`` shows it.
"""

from datetime import timedelta
from io import BytesIO, StringIO

from PIL import Image

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client, TestCase
from django.utils import timezone

from crush_lu.models import EventTypeBanner, MeetupEvent

DEFAULT_NAME = "crush_lu/events/banners/default-quiz.png"


def make_event(event_type="quiz_night", days=10, **extra):
    return MeetupEvent.objects.create(
        title=f"{event_type} test",
        description="Banner test",
        event_type=event_type,
        date_time=timezone.now() + timedelta(days=days),
        registration_deadline=timezone.now() + timedelta(days=days - 1),
        location="Luxembourg",
        address="1 Rue de Test",
        max_participants=10,
        profile_requirement="none",
        **{"is_published": True, **extra},
    )


def make_default(event_type="quiz_night", name=DEFAULT_NAME):
    banner = EventTypeBanner(event_type=event_type)
    banner.image.name = name
    banner.save()
    return banner


class DefaultBannerOnSaveTests(TestCase):
    def test_new_event_takes_type_default(self):
        make_default()
        event = make_event()
        event.refresh_from_db()
        self.assertEqual(event.image.name, DEFAULT_NAME)

    def test_own_banner_wins(self):
        make_default()
        event = make_event(image="crush_lu/events/banners/own.png")
        event.refresh_from_db()
        self.assertEqual(event.image.name, "crush_lu/events/banners/own.png")

    def test_other_type_and_no_default_stay_empty(self):
        make_default("quiz_night")
        event = make_event("speed_dating")
        event.refresh_from_db()
        self.assertFalse(event.image)

    def test_partial_save_without_image_field_does_not_fill(self):
        event = make_event()
        make_default()
        event.title = "Renamed"
        event.save(update_fields=["title"])
        event.refresh_from_db()
        self.assertFalse(event.image)

    def test_clearing_banner_falls_back_to_default(self):
        make_default()
        event = make_event(image="crush_lu/events/banners/own.png")
        event.image = None
        event.save()
        event.refresh_from_db()
        self.assertEqual(event.image.name, DEFAULT_NAME)


class FillMissingEventsTests(TestCase):
    def test_fills_upcoming_bannerless_only(self):
        upcoming = make_event()
        past = make_event(days=-30)
        own = make_event(image="crush_lu/events/banners/own.png")
        other = make_event("speed_dating")
        banner = make_default()
        # Defaults created after the events: nothing filled yet.
        self.assertEqual(banner.events_missing_banner().count(), 1)
        self.assertEqual(banner.fill_missing_events(), 1)
        for event in (upcoming, past, own, other):
            event.refresh_from_db()
        self.assertEqual(upcoming.image.name, DEFAULT_NAME)
        self.assertFalse(past.image)
        self.assertEqual(own.image.name, "crush_lu/events/banners/own.png")
        self.assertFalse(other.image)


class EventPageUsesDefaultTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_detail_page_and_og_image(self):
        make_default()
        event = make_event()
        response = Client(HTTP_HOST="crush.lu").get(f"/en/events/{event.id}/")
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("default-quiz.png", content)
        self.assertIn('property="og:image"', content)


class AdminSaveFillsDraftsTests(TestCase):
    def test_saving_default_in_admin_fills_upcoming_drafts(self):
        admin = get_user_model().objects.create_superuser("boss", "boss@test.com", "pw")
        draft = make_event(is_published=False)
        self.client = Client(HTTP_HOST="crush.lu")
        self.client.force_login(admin)
        url = "/crush-admin/crush_lu/eventtypebanner/add/"
        buf = BytesIO()
        Image.new("RGB", (4, 2), "purple").save(buf, format="PNG")
        png = buf.getvalue()
        response = self.client.post(
            url,
            {
                "event_type": "quiz_night",
                "image": SimpleUploadedFile("q.png", png, content_type="image/png"),
            },
        )
        self.assertEqual(response.status_code, 302, response.content[:2000])
        draft.refresh_from_db()
        banner = EventTypeBanner.objects.get(event_type="quiz_night")
        self.assertEqual(draft.image.name, banner.image.name)
        self.assertEqual(
            self.client.get("/crush-admin/crush_lu/eventtypebanner/").status_code,
            200,
        )


class SeedCommandTests(TestCase):
    def setUp(self):
        storage = MeetupEvent._meta.get_field("image").storage
        self.names = [
            storage.save("crush_lu/events/banners/seed-old.png", ContentFile(b"A")),
            storage.save("crush_lu/events/banners/seed-new.png", ContentFile(b"A")),
        ]
        make_event(days=-60, image=self.names[0])
        make_event(days=-20, image=self.names[1])
        self.draft = make_event(days=30)

    def tearDown(self):
        storage = MeetupEvent._meta.get_field("image").storage
        for name in self.names:
            storage.delete(name)

    def test_dry_run_writes_nothing(self):
        out = StringIO()
        call_command("seed_event_type_banners", stdout=out)
        self.assertFalse(EventTypeBanner.objects.exists())
        self.assertIn("2 event(s)", out.getvalue())  # same content, one group
        self.assertIn("Dry run", out.getvalue())

    def test_apply_seeds_newest_and_fills_draft(self):
        call_command("seed_event_type_banners", "--apply", stdout=StringIO())
        banner = EventTypeBanner.objects.get(event_type="quiz_night")
        self.assertEqual(banner.image.name, self.names[1])
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.image.name, self.names[1])

    def test_existing_default_left_alone(self):
        make_default()
        call_command("seed_event_type_banners", "--apply", stdout=StringIO())
        self.assertEqual(
            EventTypeBanner.objects.get(event_type="quiz_night").image.name,
            DEFAULT_NAME,
        )
