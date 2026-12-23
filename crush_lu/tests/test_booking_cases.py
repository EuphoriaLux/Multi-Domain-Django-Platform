"""Staff cases for event payments no automatic rule settles.

Covers ``crush_lu/services/booking_cases.py`` (opened from the payment paths in
views_payments / views_mollie) and the Mollie reconcile pass in
``crush_lu/services/payment_reconcile.py``. Every Mollie call is mocked.
"""

from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.test import override_settings
from django.utils import timezone

from crush_lu.models.booking_cases import BookingCase
from crush_lu.models.payments import PaymentTransaction
from crush_lu.services import payment_reconcile
from crush_lu.services.booking_cases import open_case, resolve_case
from crush_lu.tests.test_crush_credit import FEE, CreditFixture, _admin_request
from crush_lu.tests.test_mollie_event_payments import (
    MOLLIE_ON,
    PAYMENT_ID,
    REQUEST,
    WEBHOOK,
    _payment,
)


@override_settings(
    ROOT_URLCONF="azureproject.urls_crush", ONLINE_PAYMENTS_ENABLED=False
)
class BookingCaseTests(CreditFixture):
    def setUp(self):
        super().setUp()
        self.buyer = self._user("buyer@crush.lu")
        self.target = self._event(hours_away=96, max_participants=10)
        self.seat = self._registration(self.target, self.buyer, status="pending")

    def _pending_row(self, payment_id=PAYMENT_ID, ref="CRUSH-EVT-MOLLIE-1"):
        return PaymentTransaction.objects.create(
            transaction_reference=ref,
            provider=PaymentTransaction.Provider.MOLLIE,
            mollie_payment_id=payment_id,
            amount=FEE,
            currency="EUR",
            status=PaymentTransaction.Status.PENDING,
            purpose=PaymentTransaction.Purpose.EVENT_REGISTRATION,
            user=self.buyer,
            event_registration=self.seat,
        )

    def _webhook(self, payment_id=PAYMENT_ID, value=None, times=1):
        with self.captureOnCommitCallbacks(execute=True):
            with mock.patch(
                REQUEST,
                return_value=_payment(
                    "paid", value=value, payment_id=payment_id, checkout=False
                ),
            ):
                for _ in range(times):
                    self.client.post(WEBHOOK, {"id": payment_id})

    # -- cases opened by the payment paths ----------------------------------

    @override_settings(**MOLLIE_ON)
    def test_normal_capture_opens_no_case(self):
        self._pending_row()
        self._webhook(times=2)
        self.seat.refresh_from_db()
        self.assertTrue(self.seat.payment_confirmed)
        self.assertFalse(BookingCase.objects.exists())

    @override_settings(**MOLLIE_ON)
    def test_capture_on_waitlisted_seat_opens_one_case(self):
        row = self._pending_row()
        self.seat.status = "waitlist"
        self.seat.save(update_fields=["status"])

        self._webhook(times=2)

        row.refresh_from_db()
        self.assertEqual(row.status, PaymentTransaction.Status.PAID)
        case = BookingCase.objects.get()
        self.assertEqual(case.kind, BookingCase.Kind.CAPTURE_WITHOUT_SEAT)
        self.assertEqual(case.status, BookingCase.Status.OPEN)
        self.assertEqual(case.payment, row)
        self.assertEqual(case.registration, self.seat)
        self.assertEqual(case.user, self.buyer)
        self.assertEqual(case.event_id_snapshot, self.target.pk)
        self.assertEqual(case.provider_payment_id, PAYMENT_ID)
        self.assertEqual(case.amount, FEE)
        self.assertIn("waitlist", case.detail)
        self.seat.refresh_from_db()
        self.assertEqual(self.seat.status, "waitlist")

    @override_settings(**MOLLIE_ON)
    def test_capture_at_stale_price_opens_a_case(self):
        self._pending_row()
        self.target.registration_fee = FEE + Decimal("5.00")
        self.target.save(update_fields=["registration_fee"])

        self._webhook()

        case = BookingCase.objects.get()
        self.assertEqual(case.kind, BookingCase.Kind.STALE_PRICE)
        self.seat.refresh_from_db()
        self.assertFalse(self.seat.payment_confirmed)

    @override_settings(**MOLLIE_ON)
    def test_second_charge_opens_a_duplicate_case(self):
        self._pending_row()
        self._webhook()
        second = self._pending_row(payment_id="tr_SecondPaid1", ref="CRUSH-EVT-2")

        self._webhook(payment_id="tr_SecondPaid1", times=2)

        case = BookingCase.objects.get()
        self.assertEqual(case.kind, BookingCase.Kind.DUPLICATE_CAPTURE)
        self.assertEqual(case.payment, second)

    @override_settings(**MOLLIE_ON)
    def test_card_charge_after_cash_opens_a_capture_after_manual_case(self):
        from crush_lu.services.manual_payments import record_cash_payment

        row = self._pending_row()
        with mock.patch(REQUEST, return_value=_payment("canceled")):
            record_cash_payment(self.seat.pk, actor=self.buyer)

        self._webhook()

        case = BookingCase.objects.get()
        self.assertEqual(case.kind, BookingCase.Kind.CAPTURE_AFTER_MANUAL)
        self.assertEqual(case.payment, row)

    @override_settings(**MOLLIE_ON)
    def test_amount_mismatch_opens_a_case_once(self):
        self._pending_row()
        self._webhook(value="1.00", times=2)

        case = BookingCase.objects.get()
        self.assertEqual(case.kind, BookingCase.Kind.AMOUNT_MISMATCH)
        self.assertIn("1.00", case.detail)

    def test_open_case_is_idempotent_and_resolve_once(self):
        row = self._pending_row()
        first, created = open_case(BookingCase.Kind.PAYMENT_UNCERTAIN, payment=row)
        again, created_again = open_case(
            BookingCase.Kind.PAYMENT_UNCERTAIN, payment=row
        )
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(first.pk, again.pk)
        staff = self._user("staff@crush.lu")
        self.assertTrue(resolve_case(first, actor=staff, note="Refunded"))
        self.assertFalse(resolve_case(first, actor=staff, note="again"))
        first.refresh_from_db()
        self.assertEqual(first.status, BookingCase.Status.RESOLVED)
        self.assertEqual(first.resolved_by, staff)
        self.assertEqual(first.resolution_note, "Refunded")

    def test_admin_mark_resolved_closes_open_cases_only(self):
        from django.contrib.admin.sites import AdminSite

        from crush_lu.admin.payments import BookingCaseAdmin

        row = self._pending_row()
        case, _ = open_case(BookingCase.Kind.DUPLICATE_CAPTURE, payment=row)
        staff = self._user("admin@crush.lu")
        admin = BookingCaseAdmin(BookingCase, AdminSite())
        self.assertEqual(admin.next_step(case), "Refund the second charge in Mollie")
        request = _admin_request(staff)
        admin.mark_resolved(request, BookingCase.objects.all())
        case.refresh_from_db()
        self.assertEqual(case.status, BookingCase.Status.RESOLVED)
        self.assertEqual(admin.next_step(case), "-")
        self.assertFalse(admin.has_add_permission(request))
        self.assertFalse(admin.has_delete_permission(request, case))

    # -- reconcile pass -----------------------------------------------------

    def _age(self, row, hours):
        PaymentTransaction.objects.filter(pk=row.pk).update(
            created_at=timezone.now() - timedelta(hours=hours)
        )

    @override_settings(**MOLLIE_ON)
    def test_reconcile_settles_an_old_pending_capture_on_a_waitlisted_seat(self):
        row = self._pending_row()
        self._age(row, 3)
        self.seat.status = "waitlist"
        self.seat.save(update_fields=["status"])

        with self.captureOnCommitCallbacks(execute=True):
            with mock.patch(
                REQUEST, return_value=_payment("paid", checkout=False)
            ) as http:
                counts = payment_reconcile.run()

        http.assert_called()
        row.refresh_from_db()
        self.assertEqual(row.status, PaymentTransaction.Status.PAID)
        self.assertEqual(counts.get("reconcile_paid"), 1)
        self.assertEqual(
            BookingCase.objects.get().kind, BookingCase.Kind.CAPTURE_WITHOUT_SEAT
        )

    @override_settings(**MOLLIE_ON)
    def test_reconcile_leaves_young_rows_to_the_webhook(self):
        row = self._pending_row()
        self._age(row, 1)
        with mock.patch(REQUEST) as http:
            counts = payment_reconcile.run()
        http.assert_not_called()
        self.assertEqual(counts, {})

    @override_settings(**MOLLIE_ON)
    def test_reconcile_opens_uncertain_case_after_a_day(self):
        row = self._pending_row()
        self._age(row, 25)
        for _ in range(2):
            with mock.patch(REQUEST, return_value=_payment("pending", checkout=False)):
                counts = payment_reconcile.run()
        case = BookingCase.objects.get()
        self.assertEqual(case.kind, BookingCase.Kind.PAYMENT_UNCERTAIN)
        self.assertEqual(case.payment, row)
        self.assertNotIn("uncertain_opened", counts)

    @override_settings(**MOLLIE_ON)
    def test_reconcile_survives_a_provider_error(self):
        from crush_lu.services.mollie import MollieError

        row = self._pending_row()
        self._age(row, 3)
        with mock.patch(
            "crush_lu.views_mollie.sync_mollie_payment",
            side_effect=MollieError("boom"),
        ):
            counts = payment_reconcile.run()
        self.assertEqual(counts.get("reconcile_error"), 1)
        row.refresh_from_db()
        self.assertEqual(row.status, PaymentTransaction.Status.PENDING)

    @override_settings(MOLLIE_API_KEY="")
    def test_reconcile_skips_without_mollie(self):
        self.assertEqual(payment_reconcile.run(), {"reconcile_skipped_unconfigured": 1})
