"""Eventbrite seat sync (services/eventbrite.py).

No HTTP library is mocked: the client takes a session object, and these tests
hand it a fake that records each call and replays canned responses. No test
reaches the real Eventbrite API.
"""

import json
from datetime import timedelta
from io import StringIO
from unittest import mock

from django.contrib.auth.models import User
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from crush_lu.models import EventbriteListingSync, EventRegistration, MeetupEvent
from crush_lu.services import eventbrite

ENABLED = dict(
    EVENTBRITE_SYNC_ENABLED=True,
    EVENTBRITE_SYNC_ALLOWED=True,
    EVENTBRITE_API_TOKEN="test-token",
    EVENTBRITE_API_BASE_URL="https://eb.test/v3",
)
EB_EVENT = "2006913983750"
OPEN = EventbriteListingSync.SaleState.OPEN
CLOSED = EventbriteListingSync.SaleState.CLOSED


class FakeResponse:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = body if body is not None else {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


class FakeSession:
    """Answers GETs and POSTs from queues; records every call."""

    def __init__(self, get=None, post=None):
        self.headers = {}
        self.queues = {"GET": list(get or []), "POST": list(post or [])}
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        queue = self.queues.get(method, [])
        return queue.pop(0) if queue else FakeResponse(200, {})

    def posts(self):
        return [c for c in self.calls if c[0] == "POST"]


def ticket_classes(*ids):
    return FakeResponse(
        200,
        {
            "ticket_classes": [{"id": i} for i in ids],
            "pagination": {"has_more_items": False},
        },
    )


def make_event(**overrides):
    start = timezone.now() + timedelta(days=7)
    defaults = {
        "title": "Quiz Night",
        "description": "Quiz.",
        "event_type": "speed_dating",
        "location": "Café Saga",
        "date_time": start,
        "duration_minutes": 120,
        "registration_deadline": start - timedelta(days=1),
        "is_published": True,
        "max_participants": 2,
    }
    defaults.update(overrides)
    return MeetupEvent.objects.create(**defaults)


_user_seq = iter(range(10_000))


def register(event, status="confirmed"):
    n = next(_user_seq)
    user = User.objects.create_user(f"eb{n}", f"eb{n}@example.com", "x")
    return EventRegistration.objects.create(event=event, user=user, status=status)


def link_for(event, **overrides):
    """A link row created without firing the live push."""
    with override_settings(EVENTBRITE_SYNC_ENABLED=False):
        return EventbriteListingSync.objects.create(
            event=event, eventbrite_event_id=EB_EVENT, **overrides
        )


class DesiredStateTests(TestCase):
    def test_open_while_seats_remain(self):
        event = make_event()
        register(event)
        self.assertEqual(eventbrite.desired_sale_state(event), OPEN)

    def test_closed_when_full_counting_pending_seats(self):
        event = make_event()
        register(event, "confirmed")
        register(event, "pending")
        self.assertEqual(eventbrite.desired_sale_state(event), CLOSED)

    def test_waitlist_and_cancelled_rows_do_not_take_a_seat(self):
        event = make_event()
        register(event, "waitlist")
        register(event, "cancelled")
        self.assertEqual(eventbrite.desired_sale_state(event), OPEN)

    def test_reserved_premium_seats_count_as_taken(self):
        event = make_event(max_participants=3, reserved_premium_seats=1)
        register(event)
        register(event)
        self.assertEqual(eventbrite.desired_sale_state(event), CLOSED)

    def test_closed_after_deadline_cancelled_unpublished_or_private(self):
        now = timezone.now()
        for event in (
            make_event(registration_deadline=now - timedelta(minutes=1)),
            make_event(is_cancelled=True),
            make_event(is_published=False),
            make_event(is_private_invitation=True),
        ):
            self.assertEqual(eventbrite.desired_sale_state(event), CLOSED)


@override_settings(**ENABLED)
class SyncListingTests(TestCase):
    def test_closes_every_ticket_class_when_full(self):
        event = make_event(max_participants=1)
        register(event)
        link = link_for(event)
        session = FakeSession(get=[ticket_classes("11", "12")])

        action, state = eventbrite.sync_listing(
            link, client=eventbrite.EventbriteClient(session=session)
        )

        self.assertEqual((action, state), ("closed", CLOSED))
        posts = session.posts()
        self.assertEqual(
            [p[1] for p in posts],
            [
                f"https://eb.test/v3/events/{EB_EVENT}/ticket_classes/11/",
                f"https://eb.test/v3/events/{EB_EVENT}/ticket_classes/12/",
            ],
        )
        self.assertEqual(posts[0][2]["json"], {"ticket_class": {"hidden": True}})
        self.assertEqual(session.headers["Authorization"], "Bearer test-token")
        link.refresh_from_db()
        self.assertEqual(link.sale_state, CLOSED)
        self.assertIsNotNone(link.last_synced_at)

    def test_reopens_named_ticket_classes_only(self):
        event = make_event()
        link = link_for(event, ticket_class_ids="77", sale_state=CLOSED)
        session = FakeSession()

        action, _ = eventbrite.sync_listing(
            link, client=eventbrite.EventbriteClient(session=session)
        )

        self.assertEqual(action, "opened")
        self.assertEqual(len(session.calls), 1)  # no ticket class listing
        self.assertEqual(
            session.calls[0][2]["json"], {"ticket_class": {"hidden": False}}
        )

    def test_unchanged_state_makes_no_call(self):
        event = make_event()
        link = link_for(event, sale_state=OPEN)
        session = FakeSession()
        action, _ = eventbrite.sync_listing(
            link, client=eventbrite.EventbriteClient(session=session)
        )
        self.assertEqual(action, "unchanged")
        self.assertEqual(session.calls, [])

    def test_failure_is_recorded_and_state_kept(self):
        event = make_event()
        link = link_for(event, ticket_class_ids="77", sale_state=CLOSED)
        session = FakeSession(post=[FakeResponse(400, {"error": "BAD_REQUEST"})])

        with self.assertRaises(eventbrite.EventbriteError):
            eventbrite.sync_listing(
                link, client=eventbrite.EventbriteClient(session=session)
            )

        link.refresh_from_db()
        self.assertEqual(link.sale_state, CLOSED)
        self.assertIn("BAD_REQUEST", link.last_error)

    def test_auth_failure_is_fatal(self):
        event = make_event()
        link = link_for(event, ticket_class_ids="77")
        session = FakeSession(post=[FakeResponse(401, {"error": "INVALID_AUTH"})])
        with self.assertRaises(eventbrite.EventbriteError) as ctx:
            eventbrite.sync_listing(
                link, client=eventbrite.EventbriteClient(session=session)
            )
        self.assertTrue(ctx.exception.fatal)


class GateTests(TestCase):
    def test_off_by_default(self):
        self.assertEqual(
            eventbrite.disabled_reason(), "EVENTBRITE_SYNC_ENABLED is not true"
        )

    @override_settings(**{**ENABLED, "EVENTBRITE_SYNC_ALLOWED": False})
    def test_staging_is_refused_even_with_flag_and_token(self):
        self.assertIn("EVENTBRITE_SYNC_ALLOWED", eventbrite.disabled_reason())

    @override_settings(**{**ENABLED, "EVENTBRITE_API_TOKEN": ""})
    def test_needs_a_token(self):
        self.assertIn("EVENTBRITE_API_TOKEN", eventbrite.disabled_reason())

    def test_disabled_sync_event_never_builds_a_client(self):
        event = make_event()
        link_for(event)
        with mock.patch.object(eventbrite, "EventbriteClient") as client:
            self.assertIsNone(eventbrite.sync_event(event.pk))
        client.assert_not_called()


@override_settings(**ENABLED)
class LiveSignalTests(TestCase):
    """Bookings and cancellations push through on commit, and only on a flip."""

    def setUp(self):
        self.event = make_event(max_participants=1)
        self.link = link_for(self.event, ticket_class_ids="77", sale_state=OPEN)
        self.session = FakeSession()
        patcher = mock.patch.object(
            eventbrite,
            "EventbriteClient",
            side_effect=lambda **kw: _RealClient(session=self.session, **kw),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_last_seat_taken_closes_then_cancellation_reopens(self):
        with self.captureOnCommitCallbacks(execute=True):
            reg = register(self.event)
        self.link.refresh_from_db()
        self.assertEqual(self.link.sale_state, CLOSED)
        self.assertEqual(
            self.session.calls[-1][2]["json"], {"ticket_class": {"hidden": True}}
        )
        # The live push uses the short timeout, not the sweep's.
        self.assertEqual(self.session.calls[-1][2]["timeout"], 3)

        with self.captureOnCommitCallbacks(execute=True):
            reg.status = "cancelled"
            reg.save()
        self.link.refresh_from_db()
        self.assertEqual(self.link.sale_state, OPEN)

    def test_cancel_on_a_full_event_with_a_waitlist_keeps_it_closed(self):
        """The freed seat goes to the waitlist, so Eventbrite must not reopen."""
        with self.captureOnCommitCallbacks(execute=True):
            reg = register(self.event)
            waiting = register(self.event, "waitlist")
        self.assertEqual(self.link.__class__.objects.get().sale_state, CLOSED)
        calls_before = len(self.session.calls)

        with self.captureOnCommitCallbacks(execute=True):
            reg.status = "cancelled"
            reg.save()

        waiting.refresh_from_db()
        self.assertIn(waiting.status, ("confirmed", "pending"))
        self.link.refresh_from_db()
        self.assertEqual(self.link.sale_state, CLOSED)
        self.assertEqual(len(self.session.calls), calls_before)

    def test_irrelevant_saves_queue_nothing(self):
        with self.captureOnCommitCallbacks(execute=True):
            reg = register(self.event, "waitlist")
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            reg.save()  # same status
        self.assertEqual(callbacks, [])
        self.assertEqual(self.session.calls, [])

    def test_deleting_a_seat_reopens(self):
        with self.captureOnCommitCallbacks(execute=True):
            reg = register(self.event)
        with self.captureOnCommitCallbacks(execute=True):
            reg.delete()
        self.link.refresh_from_db()
        self.assertEqual(self.link.sale_state, OPEN)

    def test_api_outage_never_fails_the_booking(self):
        self.session.queues["POST"] = [FakeResponse(503, {"error": "DOWN"})]
        with self.captureOnCommitCallbacks(execute=True):
            register(self.event)  # must not raise
        self.link.refresh_from_db()
        self.assertEqual(self.link.sale_state, OPEN)
        self.assertIn("DOWN", self.link.last_error)

    def test_linking_a_listing_pushes_at_once(self):
        other = make_event()
        with self.captureOnCommitCallbacks(execute=True):
            link = EventbriteListingSync.objects.create(
                event=other, eventbrite_event_id="999", ticket_class_ids="5"
            )
        link.refresh_from_db()
        self.assertEqual(link.sale_state, OPEN)


_RealClient = eventbrite.EventbriteClient


@override_settings(**ENABLED)
class SweepCommandTests(TestCase):
    def _run(self, session, *args):
        out = StringIO()
        with mock.patch.object(
            eventbrite,
            "EventbriteClient",
            side_effect=lambda **kw: _RealClient(session=session, **kw),
        ):
            call_command("sync_eventbrite_listings", *args, stdout=out)
        return out.getvalue()

    def test_closes_listing_after_deadline_passes(self):
        event = make_event(registration_deadline=timezone.now() - timedelta(hours=1))
        link = link_for(event, ticket_class_ids="77", sale_state=OPEN)
        session = FakeSession()

        out = self._run(session)

        self.assertIn("closed=1", out)
        link.refresh_from_db()
        self.assertEqual(link.sale_state, CLOSED)

    def test_steady_state_costs_no_call(self):
        link_for(make_event(), sale_state=OPEN)
        session = FakeSession()
        out = self._run(session)
        self.assertIn("unchanged=1", out)
        self.assertEqual(session.calls, [])

    def test_one_failing_listing_neither_stops_the_others_nor_fails_the_run(self):
        link_for(make_event(), ticket_class_ids="1", sale_state=CLOSED)
        link_for(make_event(), ticket_class_ids="2", sale_state=CLOSED)
        session = FakeSession(post=[FakeResponse(400, {"error": "NOPE"})])
        out = self._run(session)
        self.assertIn("failed=1", out)
        states = sorted(
            (link.sale_state, bool(link.last_error))
            for link in EventbriteListingSync.objects.all()
        )
        self.assertEqual(states, [(CLOSED, True), (OPEN, False)])

    def test_auth_failure_fails_the_run(self):
        link_for(make_event(), ticket_class_ids="1", sale_state=CLOSED)
        session = FakeSession(post=[FakeResponse(401, {"error": "INVALID_AUTH"})])
        with self.assertRaises(CommandError):
            self._run(session)

    @override_settings(EVENTBRITE_SYNC_ENABLED=False)
    def test_disabled_says_why(self):
        out = self._run(FakeSession())
        self.assertIn("Eventbrite sync disabled: EVENTBRITE_SYNC_ENABLED", out)
