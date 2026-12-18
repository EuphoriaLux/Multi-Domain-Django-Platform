from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from crush_lu.models import EventAlertSubscription, EventRegistration, MeetupEvent
from crush_lu.models.event_polls import EventPoll
from crush_lu.services.event_alerts import dispatch_alerts


def make_event(title="Quiz", days=7, **kwargs):
    now = timezone.now()
    return MeetupEvent.objects.create(
        title=title,
        description="Meet people",
        event_type="quiz_night",
        date_time=now + timedelta(days=days),
        location="Luxembourg",
        address="1 Test Street",
        max_participants=1,
        registration_deadline=now + timedelta(days=days - 1),
        is_published=True,
        profile_requirement="none",
        **kwargs,
    )


def poll():
    now = timezone.now()
    return EventPoll.objects.create(
        title="Vote for a night",
        start_date=now - timedelta(hours=1),
        end_date=now + timedelta(days=5),
        is_published=True,
    )


def fill(event):
    EventRegistration.objects.create(
        status="confirmed", event=event, user=User.objects.create_user("test")
    )


@override_settings(DJANGO_ENV="production")
class DiscoveryTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client(HTTP_HOST="crush.lu")

    def state(self, name):
        response = self.client.get("/en/")
        self.assertContains(response, f'data-home-state="{name}"')
        return response.context["feature_event"]

    def test_priority(self):
        make_event("Hidden", is_private_invitation=True)
        make_event("Cancelled", is_cancelled=True)
        make_event("[DEBUG] Secret")
        for i in range(3):
            make_event(str(i), days=1)
        self.state("empty")
        poll()
        self.state("poll")
        event = make_event()
        fill(event)
        self.assertEqual(self.state("full"), event)
        later = make_event("Next", days=10)
        self.assertEqual(self.state("open"), later)

    @patch("crush_lu.services.event_alerts.send_domain_email", return_value=1)
    def test_alert_lifecycle(self, send):
        make_event()
        path = "/fr/event-alerts/"
        data = {"email": "Example@example.org"}
        self.assertEqual(self.client.post(path, data).status_code, 400)
        data["consent"] = "yes"
        for i in range(2):
            self.assertEqual(self.client.post(path, data).status_code, 200)
        send.assert_called_once()
        sub = EventAlertSubscription.objects.get()
        confirm = f"{path}confirm/{sub.token}/"
        self.assertIn("https://crush.lu" + confirm, send.call_args.args[1])
        self.assertEqual(self.client.get(confirm).status_code, 200)
        sub.refresh_from_db()
        self.assertIsNone(sub.confirmed_at)
        self.assertEqual(self.client.post(confirm).status_code, 200)
        make_event("Hidden", is_private_invitation=True)
        make_event("Expired", days=1)
        fill(make_event("Full"))
        self.assertEqual(dispatch_alerts(), 0)
        make_event("Brand new")
        with override_settings(DJANGO_ENV="staging"):
            self.assertEqual(dispatch_alerts(), 0)
        self.assertEqual(dispatch_alerts(), 1)
        self.assertIn("https://crush.lu/fr/", send.call_args.args[1])
        self.assertEqual(dispatch_alerts(), 0)
        stop = f"{path}stop/{sub.token}/"
        self.assertEqual(self.client.get(stop).status_code, 200)
        self.assertTrue(EventAlertSubscription.objects.exists())
        self.assertEqual(self.client.post(stop).status_code, 200)
        self.assertFalse(EventAlertSubscription.objects.exists())

    def test_expired(self):
        sub = EventAlertSubscription.objects.create(
            email="expired@example.org", environment="production", language="en"
        )
        EventAlertSubscription.objects.update(
            requested_at=timezone.now() - timedelta(days=3)
        )
        self.assertEqual(
            self.client.post(f"/en/event-alerts/confirm/{sub.token}/").status_code, 410
        )
