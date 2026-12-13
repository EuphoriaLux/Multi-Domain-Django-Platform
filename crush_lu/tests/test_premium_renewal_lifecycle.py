"""
Premium as a monthly subscription (services/premium_billing.py).

Covers the provider-neutral lifecycle Tom set on 2026-10-17:

- the first period: one month after the onboarding fee (month 1 free), two
  months for an event-verified member (month 1 paid, month 2 free);
- renewal extends from the previous period end, even when it arrives late;
- a missing renewal keeps Premium for the 3-day grace, then lapses;
- a member who cancels keeps Premium to the period end, with no grace, and can
  undo it until then;
- comped memberships with no period end never expire;
- the lapse sweep ends what is due and releases the coach, through the admin
  endpoint the PremiumLapseSweep timer calls.
"""

from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.sites.models import Site
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from crush_lu.models import CrushCoach, CrushProfile, PremiumMembership
from crush_lu.models.profiles import UserDataConsent
from crush_lu.services import premium_billing

User = get_user_model()

API_KEY = "test-premium-lapse-key"
CRUSH_URLS = {"ROOT_URLCONF": "azureproject.urls_crush", "ADMIN_API_KEY": API_KEY}


def _at(year, month, day):
    return datetime(year, month, day, 12, 0, tzinfo=dt_timezone.utc)


class AddMonthsTests(TestCase):
    def test_clamps_to_the_end_of_a_shorter_month(self):
        self.assertEqual(
            premium_billing.add_months(_at(2027, 1, 31), 1), _at(2027, 2, 28)
        )
        self.assertEqual(
            premium_billing.add_months(_at(2028, 1, 31), 1), _at(2028, 2, 29)
        )

    def test_rolls_over_the_year(self):
        self.assertEqual(
            premium_billing.add_months(_at(2026, 12, 15), 2), _at(2027, 2, 15)
        )


@override_settings(**CRUSH_URLS, PREMIUM_REDIRECTS_TO_BETA=False)
class PremiumRenewalLifecycleTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Site.objects.get_or_create(
            id=1, defaults={"domain": "testserver", "name": "Test Server"}
        )

    def setUp(self):
        self.member = User.objects.create_user(
            username="renew@example.com", email="renew@example.com", password="x"
        )
        UserDataConsent.objects.update_or_create(
            user=self.member,
            defaults={"powerup_consent_given": True, "crushlu_consent_given": True},
        )
        self.profile = CrushProfile.objects.create(
            user=self.member,
            gender="F",
            location="Luxembourg",
            verification_status="verified",
            completion_status="step4",
        )
        coach_user = User.objects.create_user(
            username="coach@example.com", email="coach@example.com", password="x"
        )
        self.coach = CrushCoach.objects.create(
            user=coach_user,
            is_active=True,
            accepting_premium=True,
            max_premium_members=5,
        )

    def _confirmed(self, onboarding_fee=None, at=None):
        membership = PremiumMembership.objects.create(
            user=self.member,
            coach=self.coach,
            status="pending",
            onboarding_fee=onboarding_fee,
        )
        with patch("django.utils.timezone.now", return_value=at or timezone.now()):
            membership.confirm()
        membership.refresh_from_db()
        return membership

    def _entitled(self, now):
        with patch("django.utils.timezone.now", return_value=now):
            self.profile.refresh_from_db()
            return self.profile.has_active_premium

    # -- first period ---------------------------------------------------------

    def test_onboarding_path_first_period_is_one_month(self):
        m = self._confirmed(onboarding_fee=Decimal("10.00"), at=_at(2027, 1, 10))
        self.assertEqual(m.current_period_end, _at(2027, 2, 10))
        self.assertFalse(m.cancel_at_period_end)

    def test_event_verified_first_period_is_two_months(self):
        m = self._confirmed(onboarding_fee=Decimal("0"), at=_at(2027, 1, 10))
        self.assertEqual(m.current_period_end, _at(2027, 3, 10))

    def test_staff_confirm_without_checkout_derives_the_fee(self):
        """A cash/staff confirm has no recorded fee: the member's current
        verification decides it, and it is recorded."""
        m = self._confirmed(onboarding_fee=None, at=_at(2027, 1, 10))
        self.assertEqual(m.onboarding_fee, Decimal("10.00"))
        self.assertEqual(m.current_period_end, _at(2027, 2, 10))

        self.profile.verification_method = "coach_event"
        self.profile.save(update_fields=["verification_method"])
        m.cancel_active(reason="test")
        m2 = self._confirmed(onboarding_fee=None, at=_at(2027, 1, 10))
        self.assertEqual(m2.onboarding_fee, Decimal("0"))
        self.assertEqual(m2.current_period_end, _at(2027, 3, 10))

    # -- entitlement ----------------------------------------------------------

    def test_entitled_through_the_grace_then_not(self):
        self._confirmed(onboarding_fee=Decimal("10.00"), at=_at(2027, 1, 10))
        self.assertTrue(self._entitled(_at(2027, 2, 9)))
        self.assertTrue(self._entitled(_at(2027, 2, 12)))  # in the 3-day grace
        self.assertFalse(self._entitled(_at(2027, 2, 13) + timedelta(minutes=1)))

    def test_cancelled_member_has_no_grace(self):
        m = self._confirmed(onboarding_fee=Decimal("10.00"), at=_at(2027, 1, 10))
        self.assertTrue(premium_billing.schedule_cancellation(m))
        self.assertTrue(self._entitled(_at(2027, 2, 10) - timedelta(minutes=1)))
        self.assertFalse(self._entitled(_at(2027, 2, 10) + timedelta(minutes=1)))

    def test_comped_membership_without_period_never_expires(self):
        PremiumMembership.objects.create(
            user=self.member, coach=self.coach, status="active"
        )
        self.assertTrue(self._entitled(_at(2040, 1, 1)))
        with patch("django.utils.timezone.now", return_value=_at(2040, 1, 1)):
            self.assertEqual(premium_billing.sweep_lapsed(), 0)
        self.assertTrue(
            PremiumMembership.objects.filter(user=self.member, status="active").exists()
        )

    # -- renewal --------------------------------------------------------------

    def test_late_renewal_extends_from_the_previous_period_end(self):
        m = self._confirmed(onboarding_fee=Decimal("10.00"), at=_at(2027, 1, 10))
        with patch("django.utils.timezone.now", return_value=_at(2027, 2, 12)):
            self.assertEqual(premium_billing.record_renewal(m), _at(2027, 3, 10))
        m.refresh_from_db()
        self.assertEqual(m.current_period_end, _at(2027, 3, 10))

    def test_renewal_refused_after_grace_or_cancellation(self):
        m = self._confirmed(onboarding_fee=Decimal("10.00"), at=_at(2027, 1, 10))
        with patch("django.utils.timezone.now", return_value=_at(2027, 2, 14)):
            with self.assertRaises(ValueError):
                premium_billing.record_renewal(m)
        m2 = self._confirmed_second()
        premium_billing.schedule_cancellation(m2)
        with self.assertRaises(ValueError):
            premium_billing.record_renewal(m2)

    def _confirmed_second(self):
        PremiumMembership.objects.filter(user=self.member).update(status="cancelled")
        return self._confirmed(onboarding_fee=Decimal("10.00"))

    def test_renewals_due_lists_renewing_rows_in_window(self):
        m = self._confirmed(onboarding_fee=Decimal("10.00"), at=_at(2027, 1, 10))
        due = lambda now: list(  # noqa: E731
            premium_billing.renewals_due(now=now).values_list("pk", flat=True)
        )
        self.assertEqual(due(_at(2027, 2, 9)), [])
        self.assertEqual(due(_at(2027, 2, 11)), [m.pk])
        self.assertEqual(due(_at(2027, 2, 14)), [])  # grace over: lapses instead
        premium_billing.schedule_cancellation(m)
        self.assertEqual(due(_at(2027, 2, 11)), [])

    # -- lapse sweep ----------------------------------------------------------

    def test_sweep_ends_lapsed_membership_and_the_member_keeps_the_coach(self):
        """Owner decision 2026-12-13: the coach chosen for Premium stays the
        member's coach after Premium ends, without the Premium services."""
        m = self._confirmed(onboarding_fee=Decimal("10.00"), at=_at(2027, 1, 10))
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.assigned_coach, self.coach)

        with patch("django.utils.timezone.now", return_value=_at(2027, 2, 12)):
            self.assertEqual(premium_billing.sweep_lapsed(), 0)  # still in grace
        with patch("django.utils.timezone.now", return_value=_at(2027, 2, 14)):
            self.assertEqual(premium_billing.sweep_lapsed(), 1)

        m.refresh_from_db()
        self.profile.refresh_from_db()
        self.assertEqual(m.status, "cancelled")
        self.assertEqual(self.profile.assigned_coach, self.coach)
        # The entitlement is gone, and with it every lock and Premium service.
        self.assertFalse(self.profile.has_active_premium)
        self.assertIsNone(self.profile.premium_coach_lock)
        self.assertEqual(self.coach.get_premium_members_count(), 0)

    def test_a_returned_payment_still_gives_the_coach_back(self):
        """A refund undoes the purchase: the coach it assigned goes with it."""
        m = self._confirmed(onboarding_fee=Decimal("10.00"), at=_at(2027, 1, 10))

        self.assertTrue(m.cancel_active(reason="refund"))

        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.assigned_coach)
        self.assertIsNone(self.profile.assigned_coach_at)

    def test_sweep_keeps_coach_reassigned_by_a_newer_membership(self):
        """Lapsed past grace, not yet swept, bought again with the same coach:
        ending the stale row must not release the coach the new one assigned."""
        old = self._confirmed(onboarding_fee=Decimal("10.00"), at=_at(2027, 1, 10))
        new = PremiumMembership.objects.create(
            user=self.member, coach=self.coach, status="pending"
        )
        with patch("django.utils.timezone.now", return_value=_at(2027, 2, 20)):
            new.confirm()
            self.assertEqual(premium_billing.sweep_lapsed(), 1)

        old.refresh_from_db()
        new.refresh_from_db()
        self.profile.refresh_from_db()
        self.assertEqual(old.status, "cancelled")
        self.assertEqual(new.status, "active")
        self.assertEqual(self.profile.assigned_coach, self.coach)

    def test_admin_endpoint_runs_the_sweep(self):
        self._confirmed(onboarding_fee=Decimal("10.00"), at=_at(2027, 1, 10))
        client = Client(HTTP_HOST="crush.lu")
        url = "/api/admin/premium-lapse-sweep/"
        self.assertIn(
            client.post(url, HTTP_AUTHORIZATION="Bearer wrong").status_code, (401, 403)
        )
        with patch("django.utils.timezone.now", return_value=_at(2027, 2, 14)):
            resp = client.post(url, HTTP_AUTHORIZATION=f"Bearer {API_KEY}")
        self.assertEqual(resp.status_code, 202)
        self.assertFalse(
            PremiumMembership.objects.filter(user=self.member, status="active").exists()
        )

    # -- member cancel / resume ----------------------------------------------

    def test_member_cancels_and_resumes_from_the_membership_page(self):
        m = self._confirmed(onboarding_fee=Decimal("10.00"))
        client = Client(HTTP_HOST="crush.lu")
        client.force_login(self.member)

        page = client.get("/en/membership/").content.decode()
        self.assertIn("Renews on", page)

        client.post("/en/premium/renewal/cancel/")
        m.refresh_from_db()
        self.assertTrue(m.cancel_at_period_end)
        page = client.get("/en/membership/").content.decode()
        self.assertIn("will not renew", page)

        client.post("/en/premium/renewal/resume/")
        m.refresh_from_db()
        self.assertFalse(m.cancel_at_period_end)

    # -- Codex review on #1277 ------------------------------------------------------

    def test_cancelling_in_the_grace_is_refused(self):
        m = self._confirmed(onboarding_fee=Decimal("10.00"), at=_at(2027, 1, 10))
        with patch("django.utils.timezone.now", return_value=_at(2027, 2, 11)):
            self.assertFalse(premium_billing.schedule_cancellation(m))
            m.refresh_from_db()
            self.assertFalse(m.cancel_at_period_end)
            self.assertTrue(m.renewal_overdue)
        self.assertTrue(self._entitled(_at(2027, 2, 11)))

    def test_lapse_keeps_the_payment_record(self):
        m = self._confirmed(onboarding_fee=Decimal("10.00"), at=_at(2027, 1, 10))
        with patch("django.utils.timezone.now", return_value=_at(2027, 2, 14)):
            premium_billing.sweep_lapsed()
        m.refresh_from_db()
        self.assertEqual(m.status, "cancelled")
        self.assertTrue(m.payment_confirmed)
        self.assertEqual(m.payment_date, _at(2027, 1, 10))
        self.assertEqual(m.ended_at, _at(2027, 2, 14))

    def test_expired_unswept_membership_frees_its_coach_seat(self):
        self.coach.max_premium_members = 1
        self.coach.save(update_fields=["max_premium_members"])
        self._confirmed(onboarding_fee=Decimal("10.00"), at=_at(2027, 1, 10))
        with patch("django.utils.timezone.now", return_value=_at(2027, 2, 12)):
            self.assertEqual(self.coach.get_premium_members_count(), 1)  # grace
        with patch("django.utils.timezone.now", return_value=_at(2027, 2, 14)):
            self.assertEqual(self.coach.get_premium_members_count(), 0)

    # -- admin ----------------------------------------------------------------

    def _admin(self):
        from django.contrib.admin.sites import AdminSite
        from django.contrib.messages.storage.fallback import FallbackStorage
        from django.test import RequestFactory

        from crush_lu.admin.profiles import PremiumMembershipAdmin

        request = RequestFactory().post("/")
        request.user = User.objects.create_user(
            username="staff@example.com",
            email="staff@example.com",
            password="x",
            is_staff=True,
        )
        request.session = {}
        request._messages = FallbackStorage(request)
        return PremiumMembershipAdmin(PremiumMembership, AdminSite()), request

    def test_admin_cannot_edit_an_existing_membership_status(self):
        """A plain status edit would skip cancel_active(): no ended_at for the
        weekly KPI, and the coach kept (Codex #1277)."""
        m = self._confirmed(onboarding_fee=Decimal("10.00"))
        model_admin, request = self._admin()
        self.assertIn("status", model_admin.get_readonly_fields(request, m))
        self.assertNotIn("status", model_admin.get_form(request, m).base_fields)
        # Adding a membership by hand still sets its status.
        self.assertIn("status", model_admin.get_form(request).base_fields)

    def test_admin_end_action_goes_through_cancel_active(self):
        m = self._confirmed(onboarding_fee=Decimal("10.00"), at=_at(2027, 1, 10))
        model_admin, request = self._admin()
        with patch("django.utils.timezone.now", return_value=_at(2027, 1, 20)):
            model_admin.end_membership(
                request, PremiumMembership.objects.filter(pk=m.pk)
            )
        m.refresh_from_db()
        self.profile.refresh_from_db()
        self.assertEqual(m.status, "cancelled")
        self.assertEqual(m.ended_at, _at(2027, 1, 20))
        self.assertEqual(m.payment_date, _at(2027, 1, 10))
        # The member keeps the coach they chose (owner decision 2026-12-13).
        self.assertEqual(self.profile.assigned_coach, self.coach)
        self.assertFalse(self.profile.has_active_premium)

        def entitled(at):
            return PremiumMembership.objects.filter(
                premium_billing.entitled_as_of_q(at), pk=m.pk
            ).exists()

        # The weekly KPI still counts it before it was ended, not after.
        self.assertTrue(entitled(_at(2027, 1, 15)))
        self.assertFalse(entitled(_at(2027, 1, 21)))

    def test_admin_end_action_leaves_a_pending_checkout_to_the_member(self):
        from crush_lu.models import PaymentTransaction

        plain = PremiumMembership.objects.create(
            user=self.member, coach=self.coach, status="pending"
        )
        other = User.objects.create_user(
            username="checkout@example.com", email="checkout@example.com", password="x"
        )
        with_checkout = PremiumMembership.objects.create(
            user=other, coach=self.coach, status="pending"
        )
        PaymentTransaction.objects.create(
            provider=PaymentTransaction.Provider.SUMUP,
            amount=Decimal("10.00"),
            currency="EUR",
            status=PaymentTransaction.Status.PENDING,
            purpose=PaymentTransaction.Purpose.PREMIUM_MEMBERSHIP,
            user=other,
            premium_membership=with_checkout,
        )
        model_admin, request = self._admin()
        model_admin.end_membership(
            request,
            PremiumMembership.objects.filter(pk__in=[plain.pk, with_checkout.pk]),
        )
        plain.refresh_from_db()
        with_checkout.refresh_from_db()
        self.assertEqual(plain.status, "cancelled")
        self.assertEqual(with_checkout.status, "pending")
        self.assertIn("has a checkout", " ".join(str(m) for m in request._messages))

    # -- rollback safety ------------------------------------------------------

    def test_code_from_before_these_columns_can_still_insert(self):
        """Migrations reach the production database at swap warm-up, while the
        old code still serves, and stay after a rollback re-swap. That code
        inserts without the new columns, so each needs a database default or
        must be nullable."""
        from django.db import connection

        new = {
            "current_period_end",
            "cancel_at_period_end",
            "ended_at",
            "mollie_customer_id",
            "mollie_mandate_id",
        }
        old = {
            "user_id": self.member.pk,
            "coach_id": self.coach.pk,
            "status": "pending",
            "payment_confirmed": False,
            "payment_date": None,
            "confirmed_by_id": None,
            "onboarding_fee": None,
            "created_at": connection.ops.adapt_datetimefield_value(timezone.now()),
        }
        columns = {
            f.column
            for f in PremiumMembership._meta.concrete_fields
            if not f.primary_key
        }
        self.assertEqual(columns - new, set(old))
        table = connection.ops.quote_name(PremiumMembership._meta.db_table)
        names = ", ".join(connection.ops.quote_name(c) for c in old)
        placeholders = ", ".join(["%s"] * len(old))
        with connection.cursor() as cursor:
            cursor.execute(
                f"INSERT INTO {table} ({names}) VALUES ({placeholders})",
                list(old.values()),
            )
        row = PremiumMembership.objects.get(user=self.member)
        self.assertFalse(row.cancel_at_period_end)
        self.assertIsNone(row.current_period_end)
        self.assertIsNone(row.ended_at)
