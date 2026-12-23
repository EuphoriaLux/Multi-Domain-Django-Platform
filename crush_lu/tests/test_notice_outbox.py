"""Durable booking notices: enqueue modes, claim/lease, backoff, dispatch.

``crush_lu/services/booking_notices.py`` and ``services/notice_outbox.py``.
No real mail: handlers are replaced per test.
"""

import threading
from datetime import timedelta
from unittest import mock

import pytest
from django.db import connection, connections, transaction
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from crush_lu.models.booking_notices import BookingNotice
from crush_lu.models.events import CuratedGroupNotification
from crush_lu.services import booking_notices, notice_outbox
from crush_lu.services.notice_outbox import Outcome
from crush_lu.tests.test_crush_credit import CreditFixture, _admin_request

ON = override_settings(BOOKING_NOTICE_OUTBOX_ENABLED="on")
KIND = BookingNotice.Kind.PAYMENT_CONFIRMED
URL = "/api/admin/booking-notices/dispatch/"


def _use(func):
    return mock.patch.dict(notice_outbox._HANDLERS, {KIND: func})


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class NoticeOutboxTests(CreditFixture):
    def _enqueue(self, **kwargs):
        return booking_notices.enqueue(KIND, self.registration, **kwargs)

    # -- enqueue --------------------------------------------------------------

    def test_off_by_default_writes_nothing(self):
        self.assertEqual(self._enqueue(), (None, False))
        self.assertFalse(BookingNotice.objects.exists())

    @override_settings(BOOKING_NOTICE_OUTBOX_ENABLED="something-else")
    def test_unknown_mode_is_off(self):
        self.assertEqual(booking_notices.outbox_mode(), "off")

    @override_settings(BOOKING_NOTICE_OUTBOX_ENABLED="shadow")
    def test_shadow_rows_are_never_delivered(self):
        notice, created = self._enqueue()
        self.assertTrue(created)
        self.assertEqual(notice.status, BookingNotice.Status.SHADOW)
        send = mock.Mock()
        with _use(send):
            self.assertEqual(notice_outbox.dispatch(), {})
            self.assertEqual(notice_outbox.deliver_one(notice.pk), "skipped")
        send.assert_not_called()

    @ON
    def test_same_cycle_is_one_row_and_a_new_registration_is_a_new_one(self):
        first, _ = self._enqueue()
        again, created = self._enqueue()
        self.assertFalse(created)
        self.assertEqual(first.pk, again.pk)
        self.registration.registered_at += timedelta(days=1)
        _, created = self._enqueue()
        self.assertTrue(created)

    @ON
    def test_row_rolls_back_with_the_booking_change(self):
        with self.assertRaises(RuntimeError):
            with transaction.atomic():
                self._enqueue()
                raise RuntimeError("booking failed")
        self.assertFalse(BookingNotice.objects.exists())

    # -- delivery -------------------------------------------------------------

    @ON
    def test_sent_once(self):
        notice, _ = self._enqueue()
        send = mock.Mock(return_value=Outcome("sent", channels=("email", "bell")))
        with _use(send):
            self.assertEqual(notice_outbox.dispatch(), {"sent": 1})
            self.assertEqual(notice_outbox.dispatch(), {})
        send.assert_called_once()
        notice.refresh_from_db()
        self.assertEqual(notice.status, BookingNotice.Status.SENT)
        self.assertEqual(notice.channels_reached, "bell,email")
        self.assertIsNotNone(notice.sent_at)

    @ON
    def test_outage_backs_off_then_fails_for_staff(self):
        notice, _ = self._enqueue()
        now = timezone.now()
        with _use(mock.Mock(side_effect=OSError("smtp member@crush.lu"))):
            for delay in notice_outbox.BACKOFF:
                self.assertEqual(notice_outbox.deliver_one(notice.pk, now), "retry")
                notice.refresh_from_db()
                self.assertEqual(notice.next_attempt_at, now + delay)
                # Not due a moment early.
                early = notice.next_attempt_at - timedelta(seconds=1)
                self.assertEqual(notice_outbox.deliver_one(notice.pk, early), "skipped")
                now = notice.next_attempt_at
            self.assertEqual(notice_outbox.deliver_one(notice.pk, now), "failed")
        notice.refresh_from_db()
        self.assertEqual(notice.status, BookingNotice.Status.FAILED)
        self.assertEqual(notice.attempt_count, notice_outbox.MAX_ATTEMPTS)
        # The exception type only: its text can hold an address.
        self.assertEqual(notice.last_error, "OSError")

    @ON
    def test_suppressed_and_stale_are_final(self):
        notice, _ = self._enqueue()
        for result in ("suppressed", "stale"):
            BookingNotice.objects.update(status="pending", next_attempt_at=None)
            with _use(mock.Mock(return_value=Outcome(result))):
                self.assertEqual(notice_outbox.dispatch(), {result: 1})
                self.assertEqual(notice_outbox.dispatch(), {})

    @ON
    def test_worker_death_is_recovered_after_the_lease(self):
        notice, _ = self._enqueue()
        now = timezone.now()
        _, dead_token = notice_outbox.claim(notice.pk, now)
        send = mock.Mock(return_value=Outcome("sent"))
        with _use(send):
            soon = now + timedelta(minutes=5)
            self.assertEqual(notice_outbox.dispatch(now=soon), {})
            late = now + notice_outbox.LEASE + timedelta(seconds=1)
            self.assertEqual(notice_outbox.dispatch(now=late), {"sent": 1})
        # The first worker coming back cannot overwrite the result.
        self.assertEqual(
            notice_outbox.settle(notice.pk, dead_token, Outcome("retry")), "skipped"
        )

    @ON
    def test_repeated_worker_deaths_end_as_failed(self):
        notice, _ = self._enqueue()
        now = timezone.now()
        for _ in range(notice_outbox.MAX_ATTEMPTS):
            self.assertIsNotNone(notice_outbox.claim(notice.pk, now))
            now += notice_outbox.LEASE + timedelta(seconds=1)
        send = mock.Mock(return_value=Outcome("sent"))
        with _use(send):
            self.assertEqual(notice_outbox.deliver_one(notice.pk, now), "skipped")
        send.assert_not_called()
        notice.refresh_from_db()
        self.assertEqual(notice.status, BookingNotice.Status.FAILED)

    @ON
    def test_budget_leaves_the_rest_due(self):
        self._enqueue()
        with _use(mock.Mock(return_value=Outcome("sent"))) as _:
            self.assertEqual(notice_outbox.dispatch(budget_seconds=-1), {"deferred": 1})
            self.assertEqual(notice_outbox.dispatch(), {"sent": 1})

    # -- staff retry, endpoint, curated --------------------------------------

    @ON
    def test_admin_retry_revives_failed_but_not_sent(self):
        from django.contrib.admin.sites import AdminSite

        from crush_lu.admin.payments import BookingNoticeAdmin

        notice, _ = self._enqueue()
        page = BookingNoticeAdmin(BookingNotice, AdminSite())
        for status, expected in (("failed", "pending"), ("sent", "sent")):
            BookingNotice.objects.update(status=status, attempt_count=6)
            page.retry_now(_admin_request(self.user), BookingNotice.objects.all())
            notice.refresh_from_db()
            self.assertEqual(notice.status, expected)

    @ON
    @override_settings(ADMIN_API_KEY="test-key")
    def test_endpoint_needs_the_key_and_dispatches(self):
        self._enqueue()
        self.assertEqual(self.client.post(URL).status_code, 401)
        with _use(mock.Mock(return_value=Outcome("sent"))):
            response = self.client.post(URL, HTTP_AUTHORIZATION="Bearer test-key")
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["counts"], {"sent": 1})

    def _curated(self, key, attempts=0):
        return CuratedGroupNotification.objects.create(
            event=self.event,
            registration=self.registration,
            event_id_snapshot=self.event.pk,
            registration_id_snapshot=self.registration.pk,
            kind=CuratedGroupNotification.Kind.REMEDY,
            dedupe_key=key,
            attempt_count=attempts,
        )

    def test_curated_drain_is_opt_in_and_capped(self):
        fresh = self._curated("a")
        self._curated("b", attempts=notice_outbox.CURATED_MAX_ATTEMPTS)
        path = (
            "crush_lu.services.curated_group_notifications."
            "deliver_curated_group_notifications"
        )
        with mock.patch(path) as deliver:
            self.assertEqual(notice_outbox.drain_curated(), {})
            deliver.assert_not_called()
            with override_settings(BOOKING_NOTICE_DRAIN_CURATED=True):
                notice_outbox.drain_curated()
        self.assertEqual(deliver.call_args.kwargs["notice_ids"], [fresh.pk])


@pytest.mark.postgres
@pytest.mark.skipif(
    connection.vendor != "postgresql", reason="needs real row locks (PostgreSQL)"
)
class NoticeOutboxRaceTests(TransactionTestCase):
    def test_two_dispatchers_send_one_notice_once(self):
        notice = BookingNotice.objects.create(kind=KIND, dedupe_key="race")
        barrier = threading.Barrier(2)
        sends, results = [], []

        def send(row):
            sends.append(row.pk)
            return Outcome("sent")

        def run():
            try:
                barrier.wait(timeout=10)
                results.append(notice_outbox.deliver_one(notice.pk))
            finally:
                connections.close_all()

        with _use(send):
            threads = [threading.Thread(target=run) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=20)
        self.assertEqual(sends, [notice.pk])
        self.assertEqual(sorted(results), ["sent", "skipped"])
