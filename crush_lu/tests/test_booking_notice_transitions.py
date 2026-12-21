"""Booking emails survive a mail outage or a dead worker (outbox ``on``).

Also the consent rules of 2026-12-21 (D1, D2), which hold in every outbox
mode, and the free-seat sweep (D3). A "dead worker" is a commit whose
``on_commit`` callbacks never run. Mollie and mail are mocked.
"""

from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone

from crush_lu.models import EmailPreference, UserDataConsent
from crush_lu.models.booking_notices import BookingNotice
from crush_lu.models.events import EventRegistration, MeetupEvent
from crush_lu.models.payments import PaymentTransaction
from crush_lu.services import booking_notices, free_seat_sweep, notice_outbox
from crush_lu.tests.test_crush_credit import FEE, CreditFixture
from crush_lu.tests.test_mollie_event_payments import (
    MOLLIE_ON,
    PAYMENT_ID,
    REQUEST,
    WEBHOOK,
    _payment,
)
from crush_lu.tests.test_waitlist_promotion_notice import _PromotionFixture

ON = {"BOOKING_NOTICE_OUTBOX_ENABLED": "on"}
SEND = "crush_lu.email_helpers.send_domain_email"
Kind = BookingNotice.Kind
Status = BookingNotice.Status


def _later(minutes=2):
    return timezone.now() + timedelta(minutes=minutes)


class _Booking(CreditFixture):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.buyer = self._user("buyer@crush.lu")
        self.target = self._event(hours_away=96, max_participants=10)
        self.seat = self._registration(self.target, self.buyer, status="pending")
        mail.outbox = []

    def _mail_to(self, user):
        return [m for m in mail.outbox if user.email in m.to]

    def _pay(self, execute=True):
        PaymentTransaction.objects.get_or_create(
            transaction_reference="CRUSH-EVT-T-1",
            defaults=dict(
                provider=PaymentTransaction.Provider.MOLLIE,
                mollie_payment_id=PAYMENT_ID,
                amount=FEE,
                currency="EUR",
                status=PaymentTransaction.Status.PENDING,
                purpose=PaymentTransaction.Purpose.EVENT_REGISTRATION,
                user=self.buyer,
                event_registration=self.seat,
            ),
        )
        with self.captureOnCommitCallbacks(execute=execute):
            with mock.patch(REQUEST, return_value=_payment("paid", checkout=False)):
                response = self.client.post(WEBHOOK, {"id": PAYMENT_ID})
        self.assertEqual(response.status_code, 200)

    def _register(self, event, user):
        self.client.force_login(user)
        response = self.client.post(
            f"/en/events/{event.pk}/register/",
            {"accept_terms": "on", "age_confirmation": "on"},
        )
        self.assertEqual(response.status_code, 302)
        return EventRegistration.objects.get(event=event, user=user)


@override_settings(
    ROOT_URLCONF="azureproject.urls_crush",
    ONLINE_PAYMENTS_ENABLED=False,
    **MOLLIE_ON,
    **ON,
)
class PaymentNoticeTests(_Booking):
    def test_confirmation_sent_once_right_after_payment(self):
        self._pay()
        self._pay()
        self.assertEqual(len(self._mail_to(self.buyer)), 1)
        notice = BookingNotice.objects.get()
        self.assertEqual((notice.kind, notice.status), ("payment_confirmed", "sent"))
        self.assertEqual(notice_outbox.dispatch(now=_later()), {})

    def test_worker_death_after_payment_is_recovered_by_the_timer(self):
        self._pay(execute=False)
        self.assertEqual(self._mail_to(self.buyer), [])
        self.assertEqual(notice_outbox.dispatch(), {"sent": 1})
        self.assertEqual(len(self._mail_to(self.buyer)), 1)

    def test_mail_outage_is_retried(self):
        with mock.patch(SEND, side_effect=RuntimeError("graph down")):
            self._pay()
        self.seat.refresh_from_db()
        self.assertTrue(self.seat.payment_confirmed)
        notice = BookingNotice.objects.get()
        self.assertEqual((notice.status, notice.attempt_count), ("pending", 1))
        self.assertEqual(notice_outbox.dispatch(now=_later()), {"sent": 1})
        self.assertEqual(len(self._mail_to(self.buyer)), 1)

    def test_unwritable_notice_never_costs_the_payment(self):
        with mock.patch.object(
            booking_notices, "enqueue", side_effect=RuntimeError("no table")
        ):
            self._pay()
        self.seat.refresh_from_db()
        self.assertTrue(self.seat.payment_confirmed)
        # Sent inline, as before the outbox.
        self.assertEqual(len(self._mail_to(self.buyer)), 1)

    def test_seat_lost_before_delivery_is_not_confirmed(self):
        self._pay(execute=False)
        EventRegistration.objects.filter(pk=self.seat.pk).update(status="cancelled")
        self.assertEqual(notice_outbox.dispatch(), {"stale": 1})
        self.assertEqual(self._mail_to(self.buyer), [])

    @override_settings(BOOKING_NOTICE_OUTBOX_ENABLED="shadow")
    def test_shadow_records_and_still_sends_inline_once(self):
        self._pay()
        self.assertEqual(BookingNotice.objects.get().status, Status.SHADOW)
        self.assertEqual(notice_outbox.dispatch(now=_later()), {})
        self.assertEqual(len(self._mail_to(self.buyer)), 1)

    def test_cash_uses_the_outbox(self):
        from crush_lu.services.manual_payments import record_cash_payment

        with self.captureOnCommitCallbacks(execute=False):
            record_cash_payment(self.seat.pk, actor=self.user)
        self.assertEqual(BookingNotice.objects.get().kind, Kind.PAYMENT_CONFIRMED)


@override_settings(ROOT_URLCONF="azureproject.urls_crush", **ON)
class RegistrationNoticeTests(_Booking):
    def _free_event(self, places=5):
        return self._event(
            hours_away=96,
            fee=Decimal("0.00"),
            max_participants=places,
            event_type="mixer",
        )

    def test_registration_survives_a_mail_outage(self):
        with mock.patch(SEND, side_effect=RuntimeError("smtp")):
            registration = self._register(self._free_event(), self.buyer)
        self.assertEqual(registration.status, "confirmed")
        self.assertEqual(notice_outbox.dispatch(now=_later()), {"sent": 1})
        self.assertEqual(len(self._mail_to(self.buyer)), 1)

    def test_waitlist_and_paid_signups_get_their_own_notice(self):
        full = self._free_event(places=1)
        self._registration(full, self.user, status="confirmed")
        self._register(full, self.buyer)
        self.assertEqual(
            BookingNotice.objects.get().kind, BookingNotice.Kind.WAITLIST_JOINED
        )
        other = self._user("payer@crush.lu")
        self._register(self.target, other)
        self.assertEqual(
            BookingNotice.objects.get(user=other).kind, Kind.PAYMENT_PENDING
        )
        self.assertEqual(
            set(BookingNotice.objects.values_list("status", flat=True)), {"sent"}
        )

    def test_language_of_a_member_with_no_stored_language(self):
        from crush_lu.models.profiles import CrushProfile

        CrushProfile.objects.filter(user=self.buyer).update(preferred_language="")
        registration = self._registration(
            self._free_event(), self.buyer, status="confirmed"
        )
        booking_notices.enqueue(
            Kind.REGISTRATION_RECEIVED, registration, payload={"language": "de"}
        )
        with mock.patch(SEND, return_value=1) as send:
            notice_outbox.dispatch()
        self.assertIn("/de/", send.call_args.kwargs["html_message"])

    def test_member_cancellation_is_retried_with_its_credit(self):
        self.client.force_login(self.user)
        with mock.patch(SEND, side_effect=RuntimeError("smtp")):
            with self.captureOnCommitCallbacks(execute=True):
                self.client.post(f"/en/events/{self.event.pk}/cancel/")
        notice = BookingNotice.objects.get()
        self.assertEqual(notice.kind, Kind.CANCELLATION_CONFIRMED)
        self.assertEqual(len(notice.payload["credit_ids"]), 1)
        with mock.patch(SEND, return_value=1) as send:
            self.assertEqual(notice_outbox.dispatch(now=_later()), {"sent": 1})
        self.assertIn(f"{int(FEE)}", send.call_args.kwargs["message"])

    def test_rebooked_member_is_not_told_they_are_cancelled(self):
        self.seat.status = "cancelled"
        self.seat._waitlist_promotion_handled = True
        self.seat.save()
        booking_notices.record_cancellation(self.seat, [])
        self.seat.status = "pending"
        self.seat.registered_at = timezone.now()
        self.seat.save()
        self.assertEqual(notice_outbox.dispatch(), {"stale": 1})

    def test_admin_cancellation_is_queued_once(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.registration.status = "cancelled"
            self.registration.save()
        self.assertEqual(BookingNotice.objects.get().kind, Kind.CANCELLATION_CONFIRMED)
        self.assertEqual(len(self._mail_to(self.user)), 1)


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class ConsentTests(_Booking):
    """The rules do not depend on the outbox."""

    def _prefs(self, **values):
        EmailPreference.get_or_create_for_user(self.buyer)
        EmailPreference.objects.filter(user=self.buyer).update(**values)

    def _all(self):
        from crush_lu import email_helpers as helpers

        self.seat.refresh_from_db()
        return [
            helpers.send_event_registration_confirmation(self.seat),
            helpers.send_event_waitlist_notification(self.seat),
            helpers.send_event_payment_pending_notification(self.seat),
            helpers.send_event_cancellation_confirmation(self.buyer, self.target, None),
        ]

    def test_event_reminders_toggle_silences_none_of_them(self):
        self._prefs(email_event_reminders=False)
        self.assertEqual(self._all(), [1, 1, 1, 1])

    def test_master_unsubscribe_silences_all(self):
        self._prefs(unsubscribed_all=True)
        self.assertEqual(self._all(), [0, 0, 0, 0])

    def test_ban_silences_all(self):
        UserDataConsent.objects.filter(user=self.buyer).update(crushlu_banned=True)
        self.assertEqual(self._all(), [0, 0, 0, 0])

    @override_settings(**ON)
    def test_refusal_is_suppressed_not_retried(self):
        self._prefs(unsubscribed_all=True)
        booking_notices.enqueue(Kind.PAYMENT_PENDING, self.seat)
        self.assertEqual(notice_outbox.dispatch(), {"suppressed": 1})
        self.assertEqual(notice_outbox.dispatch(now=_later()), {})


@override_settings(**ON)
class PromotionNoticeOutboxTests(_PromotionFixture):
    def test_email_outage_is_retried_and_clears_the_coach_flag(self):
        callbacks = self._cancel_holder()
        with mock.patch(SEND, side_effect=RuntimeError("graph down")):
            self._commit(callbacks)
        self.waiting.refresh_from_db()
        self.assertEqual(self.waiting.promotion_notice, "bell")
        self.assertEqual(self._waiter_mail(), [])
        notice_outbox.dispatch(now=_later())
        self.waiting.refresh_from_db()
        self.assertEqual(self.waiting.promotion_notice, "email")
        self.assertEqual(len(self._waiter_mail()), 1)

    def test_push_is_not_repeated_while_the_email_is_retried(self):
        from crush_lu.notification_service import NotificationResult

        self._commit(self._cancel_holder())
        BookingNotice.objects.filter(kind=Kind.WAITLIST_PROMOTED).update(
            status="pending", attempt_count=0, channels_reached=""
        )
        mail.outbox = []
        pushed = NotificationResult(push_success_count=1)
        with mock.patch(
            "crush_lu.notification_service.notify_waitlist_promotion",
            return_value=pushed,
        ) as notify:
            notice_outbox.dispatch()
            notice_outbox.dispatch(now=_later())
        notify.assert_called_once()
        self.assertEqual(len(self._waiter_mail()), 1)
        notice = BookingNotice.objects.get(kind=Kind.WAITLIST_PROMOTED)
        self.assertEqual(notice.channels_reached, "bell,email,push")

    def _lose_promotion(self, minutes=20):
        self._cancel_holder()  # the worker dies: callbacks never run
        EventRegistration.objects.filter(pk=self.holder.pk).update(
            cancelled_at=timezone.now() - timedelta(minutes=minutes)
        )
        cache.clear()

    def test_free_seat_sweep_repairs_a_lost_promotion(self):
        self._lose_promotion()
        self.assertEqual(free_seat_sweep.run(), {})  # off by default
        with override_settings(FREE_SEAT_SWEEP_ENABLED=True):
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(free_seat_sweep.run(), {"free_seats_promoted": 1})
            cache.clear()
            self.assertEqual(free_seat_sweep.run(), {})
        self.waiting.refresh_from_db()
        self.assertEqual(self.waiting.status, "confirmed")
        self.assertEqual(len(self._waiter_mail()), 1)

    @override_settings(FREE_SEAT_SWEEP_ENABLED=True)
    def test_free_seat_sweep_leaves_what_is_not_its_business(self):
        self._lose_promotion(minutes=5)
        self.assertEqual(free_seat_sweep.run(), {})
        EventRegistration.objects.filter(pk=self.holder.pk).update(
            cancelled_at=timezone.now() - timedelta(minutes=20)
        )
        for change in (
            {"is_cancelled": True},
            {"is_published": False},
            {"registration_mode": "curated", "event_type": "speed_dating"},
        ):
            with self.subTest(change):
                before = MeetupEvent.objects.filter(pk=self.event.pk).values(*change)[0]
                MeetupEvent.objects.filter(pk=self.event.pk).update(**change)
                cache.clear()
                self.assertEqual(free_seat_sweep.run(), {})
                MeetupEvent.objects.filter(pk=self.event.pk).update(**before)
        self.waiting.refresh_from_db()
        self.assertEqual(self.waiting.status, "waitlist")
        with override_settings(BOOKING_NOTICE_OUTBOX_ENABLED="off"):
            cache.clear()
            self.assertEqual(free_seat_sweep.run(), {})
