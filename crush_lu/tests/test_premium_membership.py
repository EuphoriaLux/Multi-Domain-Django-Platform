"""
Tests for the premium membership flow (member chooses their coach).

Covers:
- The coach directory only lists coaches open to new premium members.
- Selecting a coach creates a pending PremiumMembership.
- Confirming a membership assigns the coach (the single writer of assigned_coach)
  and is capacity-safe.
- An already-premium member is redirected away from the directory.
"""

from django.contrib.auth import get_user_model
from django.contrib.sites.models import Site
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

User = get_user_model()

CRUSH_LU_URL_SETTINGS = {"ROOT_URLCONF": "azureproject.urls_crush"}


class SiteTestMixin:
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Site.objects.get_or_create(
            id=1, defaults={"domain": "testserver", "name": "Test Server"}
        )


# Premium-mechanics tests run with the beta funnel OFF; the funnel tests below
# opt into PREMIUM_REDIRECTS_TO_BETA=True per-method (method override stacks on
# top of the class-level one).
@override_settings(**CRUSH_LU_URL_SETTINGS, PREMIUM_REDIRECTS_TO_BETA=False)
class PremiumMembershipTests(SiteTestMixin, TestCase):
    def setUp(self):
        from crush_lu.models import CrushCoach, CrushProfile, PremiumMembership
        from crush_lu.models.profiles import UserDataConsent

        self.client = Client()
        self.CrushCoach = CrushCoach
        self.CrushProfile = CrushProfile
        self.PremiumMembership = PremiumMembership

        self.member = User.objects.create_user(
            username="m@example.com", email="m@example.com", password="pass12345"
        )
        UserDataConsent.objects.filter(user=self.member).update(
            crushlu_consent_given=True
        )
        self.profile = CrushProfile.objects.create(
            user=self.member, gender="F", location="Luxembourg"
        )

    def _make_coach(self, name, **kwargs):
        opts = dict(is_active=True, accepting_premium=True, max_premium_members=2)
        opts.update(kwargs)
        user = User.objects.create_user(
            username=f"{name}@example.com",
            email=f"{name}@example.com",
            password="pass12345",
            first_name=name.capitalize(),
        )
        return self.CrushCoach.objects.create(user=user, **opts)

    def test_directory_lists_only_available_coaches(self):
        available = self._make_coach("ava")
        self._make_coach("inactive", is_active=False)
        self._make_coach("notpremium", accepting_premium=False)
        self._make_coach("away", is_away=True)
        full = self._make_coach("full", max_premium_members=1)
        # Fill the "full" coach to capacity with an ACTIVE membership.
        other = User.objects.create_user(
            username="taken@example.com", email="taken@example.com", password="x"
        )
        p = self.CrushProfile.objects.create(user=other, gender="M")
        p.assigned_coach = full
        p.assigned_coach_at = timezone.now()
        p.save()
        self.PremiumMembership.objects.create(
            user=other, coach=full, status="active", payment_confirmed=True
        )
        # A bare coach assignment (backfill / attendance auto-assign) must NOT
        # consume premium capacity — only active memberships do.
        freeloader = User.objects.create_user(
            username="freeload@example.com",
            email="freeload@example.com",
            password="x",
        )
        fp = self.CrushProfile.objects.create(user=freeloader, gender="M")
        fp.assigned_coach = available
        fp.assigned_coach_at = timezone.now()
        fp.save()

        self.client.force_login(self.member)
        resp = self.client.get(reverse("crush_lu:premium_choose_coach"))
        self.assertEqual(resp.status_code, 200)
        ids = {c.id for c in resp.context["coaches"]}
        self.assertEqual(ids, {available.id})

    def test_select_creates_pending_membership(self):
        from crush_lu.models import PremiumMembership

        coach = self._make_coach("pat")
        self.client.force_login(self.member)
        resp = self.client.post(
            reverse("crush_lu:premium_select_coach", kwargs={"coach_id": coach.id})
        )
        self.assertEqual(resp.status_code, 302)
        membership = PremiumMembership.objects.get(user=self.member)
        self.assertEqual(membership.status, "pending")
        self.assertEqual(membership.coach_id, coach.id)
        self.assertFalse(membership.payment_confirmed)
        # Not premium yet — assignment only happens on confirm.
        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.assigned_coach_id)

    def test_select_rejects_full_coach(self):
        from crush_lu.models import PremiumMembership

        coach = self._make_coach("full", max_premium_members=1)
        other = User.objects.create_user(
            username="t2@example.com", email="t2@example.com", password="x"
        )
        p = self.CrushProfile.objects.create(user=other, gender="M")
        p.assigned_coach = coach
        p.assigned_coach_at = timezone.now()
        p.save()
        self.PremiumMembership.objects.create(
            user=other, coach=coach, status="active", payment_confirmed=True
        )

        self.client.force_login(self.member)
        resp = self.client.post(
            reverse("crush_lu:premium_select_coach", kwargs={"coach_id": coach.id})
        )
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(PremiumMembership.objects.filter(user=self.member).exists())

    def test_confirm_assigns_coach(self):
        from crush_lu.models import PremiumMembership

        coach = self._make_coach("max")
        membership = PremiumMembership.objects.create(
            user=self.member, coach=coach, status="pending"
        )
        membership.confirm()

        membership.refresh_from_db()
        self.assertEqual(membership.status, "active")
        self.assertTrue(membership.payment_confirmed)
        self.assertIsNotNone(membership.payment_date)

        self.profile.refresh_from_db()
        self.assertEqual(self.profile.assigned_coach_id, coach.id)
        self.assertIsNotNone(self.profile.assigned_coach_at)

    def test_confirm_respects_capacity(self):
        from crush_lu.models import PremiumMembership

        coach = self._make_coach("solo", max_premium_members=1)
        # Fill the only seat with an ACTIVE membership (bare assigned_coach no
        # longer counts against capacity).
        other = User.objects.create_user(
            username="t3@example.com", email="t3@example.com", password="x"
        )
        p = self.CrushProfile.objects.create(user=other, gender="M")
        p.assigned_coach = coach
        p.assigned_coach_at = timezone.now()
        p.save()
        self.PremiumMembership.objects.create(
            user=other, coach=coach, status="active", payment_confirmed=True
        )

        membership = PremiumMembership.objects.create(
            user=self.member, coach=coach, status="pending"
        )
        with self.assertRaises(ValueError):
            membership.confirm()
        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.assigned_coach_id)

    def test_already_premium_redirected(self):
        coach = self._make_coach("rex")
        self.profile.assigned_coach = coach
        self.profile.assigned_coach_at = timezone.now()
        self.profile.save()
        self.PremiumMembership.objects.create(
            user=self.member, coach=coach, status="active", payment_confirmed=True
        )

        self.client.force_login(self.member)
        resp = self.client.get(reverse("crush_lu:premium_choose_coach"))
        self.assertEqual(resp.status_code, 302)

    def test_coach_without_membership_can_still_buy_premium(self):
        """A coach assigned without payment (0150 backfill, attendance
        auto-assign) must NOT lock the member out of the directory."""
        coach = self._make_coach("gift")
        self.profile.assigned_coach = coach
        self.profile.assigned_coach_at = timezone.now()
        self.profile.save()

        self.client.force_login(self.member)
        resp = self.client.get(reverse("crush_lu:premium_choose_coach"))
        self.assertEqual(resp.status_code, 200)

    # ---- Premium presentation page (/premium/) ----

    @override_settings(PREMIUM_REDIRECTS_TO_BETA=True)
    def test_overview_is_public_and_prints_no_price(self):
        resp = Client().get(reverse("crush_lu:premium_overview"))
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode()
        self.assertIn("A coach by your side, until it works.", body)
        self.assertIn("Coach-curated workshops", body)
        self.assertIn("Crush Connect is part of Premium", body)
        # Anonymous visitors are sent to signup, never to a POST they can't make.
        self.assertIn(reverse("crush_lu:signup"), body)
        self.assertNotIn(reverse("crush_lu:premium_notify_me"), body)
        # The amount lives on /membership/ only.
        self.assertNotIn("/ month", body)

    @override_settings(PREMIUM_REDIRECTS_TO_BETA=True)
    def test_overview_offers_interest_list_while_invite_only(self):
        from crush_lu.models import CrushConnectWaitlist

        self.client.force_login(self.member)
        url = reverse("crush_lu:premium_overview")
        body = self.client.get(url).content.decode()
        self.assertIn("Tell me when Premium opens", body)
        self.assertNotIn(reverse("crush_lu:premium_choose_coach"), body)

        resp = self.client.post(reverse("crush_lu:premium_notify_me"))
        self.assertRedirects(resp, url)
        self.assertTrue(CrushConnectWaitlist.objects.filter(user=self.member).exists())
        # Asking twice keeps one entry and the page now confirms it.
        self.client.post(reverse("crush_lu:premium_notify_me"))
        self.assertEqual(
            CrushConnectWaitlist.objects.filter(user=self.member).count(), 1
        )
        body = self.client.get(url).content.decode()
        self.assertIn('data-testid="premium-on-list"', body)
        self.assertNotIn("Tell me when Premium opens", body)

    def test_notify_me_needs_login_and_post(self):
        url = reverse("crush_lu:premium_notify_me")
        self.assertEqual(Client().post(url).status_code, 302)
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(url).status_code, 405)

    @override_settings(PREMIUM_REDIRECTS_TO_BETA=True)
    def test_overview_sends_a_selected_tester_to_the_coach_directory(self):
        from crush_lu.models import CrushConnectWaitlist

        CrushConnectWaitlist.objects.create(user=self.member, selected_as_tester=True)
        self.client.force_login(self.member)
        body = self.client.get(reverse("crush_lu:premium_overview")).content.decode()
        self.assertIn(reverse("crush_lu:premium_choose_coach"), body)
        self.assertNotIn("Tell me when Premium opens", body)

    def test_overview_offers_the_coach_directory_when_premium_is_on_sale(self):
        self.client.force_login(self.member)
        body = self.client.get(reverse("crush_lu:premium_overview")).content.decode()
        self.assertIn(reverse("crush_lu:premium_choose_coach"), body)

    def test_overview_is_translated(self):
        for language, heading in (
            ("de", "Ein Coach an deiner Seite, bis es klappt."),
            ("fr", "Un coach à vos côtés, jusqu'à ce que ça marche."),
        ):
            body = Client().get(f"/{language}/premium/").content.decode()
            self.assertIn(heading, body)

    @override_settings(PREMIUM_REDIRECTS_TO_BETA=True)
    def test_premium_seeker_redirected_to_beta(self):
        """With the beta funnel on, a premium-seeker (no pending request) is
        sent to the Crush Connect waitlist instead of the coach directory."""
        self._make_coach("ava")
        self.client.force_login(self.member)
        resp = self.client.get(reverse("crush_lu:premium_choose_coach"))
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("crush_lu:premium_overview"), resp.url)

    @override_settings(PREMIUM_REDIRECTS_TO_BETA=True)
    def test_pending_member_not_redirected_to_beta(self):
        """A member with an in-flight request still reaches the directory so
        they can change or cancel it."""
        from crush_lu.models import PremiumMembership

        coach = self._make_coach("pip")
        PremiumMembership.objects.create(
            user=self.member, coach=coach, status="pending"
        )
        self.client.force_login(self.member)
        resp = self.client.get(reverse("crush_lu:premium_choose_coach"))
        self.assertEqual(resp.status_code, 200)
        self.assertIsNotNone(resp.context["pending_membership"])

    @override_settings(PREMIUM_REDIRECTS_TO_BETA=True)
    def test_select_post_blocked_for_non_pending_during_beta(self):
        """A fresh select POST (stale form / direct hit) is funneled to the
        beta instead of creating a pending membership."""
        from crush_lu.models import PremiumMembership

        coach = self._make_coach("zoe")
        self.client.force_login(self.member)
        resp = self.client.post(
            reverse("crush_lu:premium_select_coach", kwargs={"coach_id": coach.id})
        )
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("crush_lu:premium_overview"), resp.url)
        self.assertFalse(PremiumMembership.objects.filter(user=self.member).exists())

    @override_settings(PREMIUM_REDIRECTS_TO_BETA=True)
    def test_pending_member_can_change_coach_during_beta(self):
        """A member with a pending request may still switch coaches via POST."""
        from crush_lu.models import PremiumMembership

        first = self._make_coach("amy")
        second = self._make_coach("bea")
        PremiumMembership.objects.create(
            user=self.member, coach=first, status="pending"
        )
        self.client.force_login(self.member)
        resp = self.client.post(
            reverse("crush_lu:premium_select_coach", kwargs={"coach_id": second.id})
        )
        self.assertEqual(resp.status_code, 302)
        membership = PremiumMembership.objects.get(user=self.member, status="pending")
        self.assertEqual(membership.coach_id, second.id)

    @override_settings(PREMIUM_REDIRECTS_TO_BETA=True)
    def test_profileless_user_reaches_beta_funnel(self):
        """A logged-in user with no profile still reaches the beta via the
        'Join the Beta' CTA — the redirect runs before the profile gate."""
        from crush_lu.models.profiles import UserDataConsent

        user = User.objects.create_user(
            username="noprof@example.com",
            email="noprof@example.com",
            password="pass12345",
        )
        UserDataConsent.objects.filter(user=user).update(crushlu_consent_given=True)
        self.client.force_login(user)
        resp = self.client.get(reverse("crush_lu:premium_choose_coach"))
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("crush_lu:premium_overview"), resp.url)

    @override_settings(PREMIUM_REDIRECTS_TO_BETA=True)
    def test_selected_tester_reaches_directory_during_beta(self):
        """A hand-picked tester is the one exception to the funnel: they reach
        the coach directory and can start a purchase while it stays shut for
        everyone else."""
        from crush_lu.models.crush_connect import CrushConnectWaitlist

        CrushConnectWaitlist.objects.create(user=self.member, selected_as_tester=True)
        self._make_coach("nia")
        self.client.force_login(self.member)
        resp = self.client.get(reverse("crush_lu:premium_choose_coach"))
        self.assertEqual(resp.status_code, 200)

    @override_settings(PREMIUM_REDIRECTS_TO_BETA=True)
    def test_selected_tester_can_create_pending_membership_during_beta(self):
        """The POST must be exempt too, not just the directory GET: the pending
        membership it mints is the token create_sumup_premium_checkout requires,
        so a tester who could browse but not select still could not pay."""
        from crush_lu.models import PremiumMembership
        from crush_lu.models.crush_connect import CrushConnectWaitlist

        CrushConnectWaitlist.objects.create(user=self.member, selected_as_tester=True)
        coach = self._make_coach("otto")
        self.client.force_login(self.member)
        resp = self.client.post(
            reverse("crush_lu:premium_select_coach", kwargs={"coach_id": coach.id})
        )
        self.assertEqual(resp.status_code, 302)
        membership = PremiumMembership.objects.get(user=self.member, status="pending")
        self.assertEqual(membership.coach_id, coach.id)

    @override_settings(PREMIUM_REDIRECTS_TO_BETA=True)
    def test_waitlisted_but_unselected_member_stays_blocked(self):
        """Being ON the waitlist grants nothing — only ``selected_as_tester``
        does. This is the guarantee that keeps the beta closed: joining the
        waitlist is self-serve, so if the row alone opened purchase, anyone
        could let themselves in."""
        from crush_lu.models import PremiumMembership
        from crush_lu.models.crush_connect import CrushConnectWaitlist

        CrushConnectWaitlist.objects.create(user=self.member)
        coach = self._make_coach("pia")
        self.client.force_login(self.member)

        resp = self.client.get(reverse("crush_lu:premium_choose_coach"))
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("crush_lu:premium_overview"), resp.url)

        resp = self.client.post(
            reverse("crush_lu:premium_select_coach", kwargs={"coach_id": coach.id})
        )
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("crush_lu:premium_overview"), resp.url)
        self.assertFalse(PremiumMembership.objects.filter(user=self.member).exists())

    def test_cancel_pending_membership(self):
        from crush_lu.models import PremiumMembership

        coach = self._make_coach("cara")
        membership = PremiumMembership.objects.create(
            user=self.member, coach=coach, status="pending"
        )

        self.client.force_login(self.member)
        resp = self.client.post(reverse("crush_lu:premium_cancel_membership"))
        self.assertEqual(resp.status_code, 302)

        membership.refresh_from_db()
        self.assertEqual(membership.status, "cancelled")
        # A cancelled request frees re-selection: a new select creates a fresh
        # pending row (the cancelled one no longer matches status="pending").
        resp = self.client.post(
            reverse("crush_lu:premium_select_coach", kwargs={"coach_id": coach.id})
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(
            PremiumMembership.objects.filter(
                user=self.member, status="pending"
            ).count(),
            1,
        )

    def test_cancel_method_noop_on_active(self):
        from crush_lu.models import PremiumMembership

        coach = self._make_coach("nick")
        membership = PremiumMembership.objects.create(
            user=self.member, coach=coach, status="pending"
        )
        membership.confirm()  # → active, assigns coach
        self.assertFalse(membership.cancel())
        membership.refresh_from_db()
        self.assertEqual(membership.status, "active")
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.assigned_coach_id, coach.id)

    def test_cancel_active_ends_membership_and_returns_the_coach(self):
        """The counterpart to confirm(): the entitlement and the coach both go."""
        from crush_lu.models import PremiumMembership

        coach = self._make_coach("nadia")
        membership = PremiumMembership.objects.create(
            user=self.member, coach=coach, status="pending"
        )
        membership.confirm()

        self.assertTrue(membership.cancel_active(reason="test refund"))

        membership.refresh_from_db()
        self.assertEqual(membership.status, "cancelled")
        self.assertFalse(membership.payment_confirmed)
        self.assertIsNone(membership.payment_date)
        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.assigned_coach_id)
        self.assertIsNone(self.profile.assigned_coach_at)
        self.assertFalse(self.profile.has_active_premium)

    def test_cancel_active_leaves_a_coach_it_did_not_assign(self):
        """A coach earned by attending is the service relationship, not the
        entitlement -- ending a payment must not confiscate it."""
        from crush_lu.models import PremiumMembership

        earned = self._make_coach("earned")
        paid = self._make_coach("paid")
        self.CrushProfile.objects.filter(pk=self.profile.pk).update(
            assigned_coach=earned
        )
        membership = PremiumMembership.objects.create(
            user=self.member, coach=paid, status="active", payment_confirmed=True
        )

        self.assertTrue(membership.cancel_active())

        membership.refresh_from_db()
        self.assertEqual(membership.status, "cancelled")
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.assigned_coach_id, earned.id)
        # The coach survives; the entitlement does not.
        self.assertFalse(self.profile.has_active_premium)

    def test_cancel_active_refuses_a_pending_membership(self):
        """Pending has no coach to unwind -- that case belongs to cancel()."""
        from crush_lu.models import PremiumMembership

        coach = self._make_coach("pendy")
        membership = PremiumMembership.objects.create(
            user=self.member, coach=coach, status="pending"
        )

        self.assertFalse(membership.cancel_active())

        membership.refresh_from_db()
        self.assertEqual(membership.status, "pending")

    def test_cancel_requires_post(self):
        self.client.force_login(self.member)
        resp = self.client.get(reverse("crush_lu:premium_cancel_membership"))
        self.assertEqual(resp.status_code, 405)

    def test_confirm_rejects_cancelled_membership(self):
        """A cancelled request must not be reactivated by confirm() — otherwise
        the admin 'confirm payment' action could resurrect it and assign a
        coach despite the user cancelling."""
        from crush_lu.models import PremiumMembership

        coach = self._make_coach("cleo")
        membership = PremiumMembership.objects.create(
            user=self.member, coach=coach, status="cancelled"
        )
        with self.assertRaises(ValueError):
            membership.confirm()

        membership.refresh_from_db()
        self.assertEqual(membership.status, "cancelled")
        self.assertFalse(membership.payment_confirmed)
        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.assigned_coach_id)

    def test_dashboard_shows_premium_pending_path(self):
        """End-to-end: a pending premium member sees the premium-pending hero
        (view → _verification_path_context → journey partial)."""
        from crush_lu.models import PremiumMembership

        self.profile.verification_status = "pending"
        self.profile.save(update_fields=["verification_status"])
        coach = self._make_coach("dana")
        PremiumMembership.objects.create(
            user=self.member, coach=coach, status="pending"
        )

        self.client.force_login(self.member)
        resp = self.client.get(reverse("crush_lu:dashboard"))
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode()
        self.assertIn("payment pending", body.lower())
        self.assertIn("Dana", body)

    def test_dashboard_shows_event_pending_path(self):
        """End-to-end: a pending user with an upcoming confirmed registration
        sees the at-event hero."""
        from datetime import timedelta

        from crush_lu.models import EventRegistration, MeetupEvent

        self.profile.verification_status = "pending"
        self.profile.save(update_fields=["verification_status"])
        event = MeetupEvent.objects.create(
            title="Test Event",
            description="x",
            event_type="speed_dating",
            date_time=timezone.now() + timedelta(days=7),
            location="Luxembourg",
            address="1 Test St",
            max_participants=20,
            registration_deadline=timezone.now() + timedelta(days=5),
            is_published=True,
        )
        EventRegistration.objects.create(
            event=event, user=self.member, status="confirmed"
        )

        self.client.force_login(self.member)
        resp = self.client.get(reverse("crush_lu:dashboard"))
        self.assertEqual(resp.status_code, 200)
        self.assertIn("verified at your next event", resp.content.decode())
