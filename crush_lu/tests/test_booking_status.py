"""The booking-status card, "Check again" and "Send it again" (event page).

Mollie and mail are mocked. Paths are literal (AGENTS.md: reverse() resolves
against the wrong urlconf in tests).
"""

from datetime import timedelta
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone

from crush_lu.models import EmailPreference, Notification
from crush_lu.models.booking_cases import BookingCase
from crush_lu.models.payments import PaymentTransaction
from crush_lu.services import booking_status
from crush_lu.services.booking_cases import open_case
from crush_lu.tests.test_crush_credit import FEE, CreditFixture
from crush_lu.tests.test_mollie_event_payments import (
    MOLLIE_ON,
    PAYMENT_ID,
    REQUEST,
    RETURN,
    WEBHOOK,
    _payment,
)

CARD = 'id="booking-status"'


@override_settings(
    ROOT_URLCONF="azureproject.urls_crush", ONLINE_PAYMENTS_ENABLED=False, **MOLLIE_ON
)
class BookingStatusTests(CreditFixture):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.buyer = self._user("buyer@crush.lu")
        self.target = self._event(hours_away=96, max_participants=10)
        self.seat = self._registration(self.target, self.buyer, status="pending")
        self.page = f"/en/events/{self.target.pk}/"
        self.client.force_login(self.buyer)
        mail.outbox = []

    def _row(self, status=PaymentTransaction.Status.PENDING):
        return PaymentTransaction.objects.create(
            transaction_reference="CRUSH-EVT-S-1",
            provider=PaymentTransaction.Provider.MOLLIE,
            mollie_payment_id=PAYMENT_ID,
            amount=FEE,
            currency="EUR",
            status=status,
            purpose=PaymentTransaction.Purpose.EVENT_REGISTRATION,
            user=self.buyer,
            event_registration=self.seat,
        )

    def _get(self, path=None):
        response = self.client.get(path or self.page)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def _post(self, action, mollie_status=None):
        with self.captureOnCommitCallbacks(execute=True):
            with mock.patch(
                REQUEST, return_value=_payment(mollie_status or "open", checkout=False)
            ) as http:
                response = self.client.post(f"{self.page}{action}/", follow=True)
        self.assertEqual(response.status_code, 200)
        return response.content.decode(), http

    # -- the card -----------------------------------------------------------

    def test_plain_bookings_show_no_card(self):
        self.assertNotIn(CARD, self._get())
        self.client.force_login(self.user)
        self.assertNotIn(CARD, self._get(f"/en/events/{self.event.pk}/"))
        self.client.logout()
        self.assertNotIn(CARD, self._get())

    def test_open_checkout_offers_a_check_and_a_hold_time(self):
        self._row()
        page = self._get()
        self.assertIn("No payment confirmation yet", page)
        self.assertIn("payment-check/", page)
        self.assertIn("we hold your place until about", page)
        # Not promised once the time has passed.
        PaymentTransaction.objects.update(
            created_at=timezone.now() - timedelta(minutes=45)
        )
        self.seat.__class__.objects.filter(pk=self.seat.pk).update(
            registered_at=timezone.now() - timedelta(hours=1)
        )
        self.assertNotIn("we hold your place until about", self._get())

    def test_a_checkout_from_an_earlier_signup_is_ignored(self):
        self._row()
        PaymentTransaction.objects.update(
            created_at=timezone.now() - timedelta(hours=1)
        )
        self.assertIsNone(booking_status.status_for(self.seat))

    def test_case_under_review_wins_and_ends_when_resolved(self):
        row = self._row()
        case, _ = open_case(BookingCase.Kind.STALE_PRICE, payment=row)
        page = self._get()
        self.assertIn("We are checking your payment", page)
        self.assertNotIn('data-payment-method="card"', page)
        listing = self._get("/en/my-events/")
        self.assertIn("Payment being checked", listing)
        self.assertNotIn('data-payment-method="card"', listing)
        BookingCase.objects.filter(pk=case.pk).update(status="resolved")
        page = self._get()
        self.assertNotIn("We are checking your payment", page)
        self.assertIn('data-payment-method="card"', page)

    def test_duplicate_charge_says_the_place_is_safe(self):
        row = self._row(PaymentTransaction.Status.PAID)
        self.seat.status = "confirmed"
        self.seat.payment_confirmed = True
        self.seat.save()
        open_case(BookingCase.Kind.DUPLICATE_CAPTURE, payment=row)
        self.assertIn("You were charged twice", self._get())

    def test_staff_detail_never_reaches_the_member(self):
        open_case(
            BookingCase.Kind.AMOUNT_MISMATCH, payment=self._row(), detail="STAFF-ONLY"
        )
        self.assertNotIn("STAFF-ONLY", self._get())

    def test_released_seat_is_explained_but_not_a_members_own_cancellation(self):
        now = timezone.now()
        rows = type(self.seat).objects.filter(pk=self.seat.pk)
        rows.update(status="cancelled", cancelled_at=now, checkout_released_at=now)
        self.assertIn("Your place was released", self._get())
        rows.update(cancelled_at=now + timedelta(minutes=1))
        self.assertNotIn(CARD, self._get())

    def test_promoted_member_sees_why_they_have_a_place(self):
        type(self.seat).objects.filter(pk=self.seat.pk).update(
            waitlist_promoted_at=timezone.now()
        )
        self.assertIn("you moved up from the waitlist", self._get())

    def test_french_and_german(self):
        self._row()
        self.assertIn(
            "Pas encore de confirmation de paiement",
            self._get(f"/fr/events/{self.target.pk}/"),
        )
        self.assertIn(
            "Noch keine Zahlungsbestätigung",
            self._get(f"/de/events/{self.target.pk}/"),
        )

    # -- check again ----------------------------------------------------------

    def test_check_again_settles_a_payment_whose_webhook_was_lost(self):
        self._row()
        page, http = self._post("payment-check", "paid")
        http.assert_called()
        self.seat.refresh_from_db()
        self.assertTrue(self.seat.payment_confirmed)
        self.assertIn("Payment completed successfully!", page)

    def test_check_again_is_limited_and_only_reads(self):
        self._row()
        _page, http = self._post("payment-check", "open")
        self.assertEqual({call.args[0] for call in http.call_args_list}, {"GET"})
        page, http = self._post("payment-check", "paid")
        http.assert_not_called()
        self.assertIn("We just checked", page)

    def test_check_again_reports_a_payment_that_ended(self):
        self._row()
        page, _http = self._post("payment-check", "expired")
        self.assertIn("The payment was not completed", page)

    def test_another_member_cannot_check_or_resend(self):
        self.client.force_login(self._user("other@crush.lu"))
        for action in ("payment-check", "resend-confirmation"):
            self.assertEqual(self.client.post(f"{self.page}{action}/").status_code, 404)

    def test_actions_need_post(self):
        for action in ("payment-check", "resend-confirmation"):
            self.assertEqual(self.client.get(f"{self.page}{action}/").status_code, 405)

    # -- resend -----------------------------------------------------------------

    def _confirm(self):
        self.seat.status = "confirmed"
        self.seat.payment_confirmed = True
        self.seat.save()

    def test_resend_is_capped_per_day(self):
        self._confirm()
        self.assertIn("Send it again", self._get())
        for _ in range(3):
            self.assertIn("Confirmation sent", self._post("resend-confirmation")[0])
        self.assertIn("several times today", self._post("resend-confirmation")[0])
        self.assertEqual(len(mail.outbox), 3)

    def test_resend_refuses_without_a_seat_or_consent(self):
        self.assertIn("no confirmation to send", self._post("resend-confirmation")[0])
        self._confirm()
        EmailPreference.get_or_create_for_user(self.buyer)
        EmailPreference.objects.filter(user=self.buyer).update(unsubscribed_all=True)
        self.assertIn(
            "unsubscribed from all our emails", self._post("resend-confirmation")[0]
        )
        self.assertEqual(mail.outbox, [])

    def test_resend_survives_a_mail_outage(self):
        self._confirm()
        with mock.patch(
            "crush_lu.email_helpers.send_domain_email", side_effect=RuntimeError("down")
        ):
            page, _http = self._post("resend-confirmation")
        self.assertIn("We could not send the email right now", page)

    # -- return page and bell -----------------------------------------------------

    def _return(self, status):
        self._row()
        with mock.patch(REQUEST, return_value=_payment(status, checkout=False)):
            return self.client.get(
                RETURN, {"ref": "CRUSH-EVT-S-1"}, follow=True
            ).content.decode()

    def test_return_page_does_not_call_an_unseated_payment_a_success(self):
        type(self.seat).objects.filter(pk=self.seat.pk).update(status="waitlist")
        page = self._return("paid")
        self.assertIn("it needs a check by our team", page)
        self.assertNotIn("Payment completed successfully", page)

    def test_return_page_for_pending_and_cancelled(self):
        self.assertIn("There is no payment confirmation yet", self._return("pending"))
        PaymentTransaction.objects.all().delete()
        self.assertIn("The payment was not completed", self._return("canceled"))

    def test_paid_seat_gets_one_bell(self):
        self._row()
        with mock.patch(REQUEST, return_value=_payment("paid", checkout=False)):
            self.client.post(WEBHOOK, {"id": PAYMENT_ID})
            self.client.post(WEBHOOK, {"id": PAYMENT_ID})
        bell = Notification.objects.get(user=self.buyer)
        self.assertIn(self.target.title, bell.title)
