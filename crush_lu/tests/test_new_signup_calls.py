"""New signups call target: coaches call each new member within 72 hours.

Covers the ``new_signups`` signal and ``deadline`` sort on the unverified
page, the row badge, and the "New signups" card on the Verification hub.
"""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from crush_lu.tests.test_coach_unverified_profiles import (
    CRUSH_LU_URL_SETTINGS,
    CoachUnverifiedBase,
)

User = get_user_model()


@override_settings(**CRUSH_LU_URL_SETTINGS)
class NewSignupCallTests(CoachUnverifiedBase):
    _phone = 0

    def _signup(self, name, hours_ago, *, phone=True, status="pending"):
        NewSignupCallTests._phone += 1
        extra = (
            {"phone_verified": True, "phone_number": f"+3526210{self._phone:05d}"}
            if phone
            else {}
        )
        profile = self._profile(
            f"{name.lower()}@example.com", name=name, status=status, **extra
        )
        User.objects.filter(pk=profile.user_id).update(
            date_joined=timezone.now() - timedelta(hours=hours_ago)
        )
        return profile

    def _list(self, **params):
        self.client.force_login(self.coach_user)
        return self.client.get(reverse("crush_lu:coach_unverified_profiles"), params)

    def test_signal_keeps_recent_reachable_uncalled_signups(self):
        from crush_lu.models import CallAttempt

        self._signup("Fresh", 5)
        self._signup("Late", 100)  # past 72 h, still inside the 7-day view
        self._signup("Old", 24 * 10)  # outside the 7-day view
        self._signup("NoPhone", 5, phone=False)
        self._signup("Unfinished", 5, status="incomplete")
        self._signup("Refused", 5, status="rejected")
        called = self._signup("Called", 5)
        CallAttempt.objects.create(
            profile=called, result="failed", failure_reason="no_answer"
        )

        resp = self._list(signal="new_signups")

        self.assertEqual(self._names(resp), {"Fresh", "Late", "Unfinished"})

    def test_sms_alone_does_not_take_a_signup_out_of_the_view(self):
        from crush_lu.models import CallAttempt

        texted = self._signup("Texted", 5)
        CallAttempt.objects.create(profile=texted, result="sms_sent", coach=self.coach)

        self.assertIn("Texted", self._names(self._list(signal="new_signups")))

    def test_deadline_sort_puts_least_time_left_first_then_overdue(self):
        self._signup("JustJoined", 1)
        self._signup("AlmostDue", 70)
        self._signup("Midway", 36)
        self._signup("LongOverdue", 150)
        self._signup("JustOverdue", 80)

        resp = self._list(signal="new_signups", sort="deadline")
        order = [p.display_name for p in resp.context["profiles"]]

        self.assertEqual(
            order, ["AlmostDue", "Midway", "JustJoined", "JustOverdue", "LongOverdue"]
        )

    def test_rows_show_time_left_or_overdue(self):
        self._signup("Fresh", 5)
        self._signup("Late", 100)

        resp = self._list(signal="new_signups", sort="deadline")

        self.assertContains(resp, 'data-new-signup-badge="in_time"', count=1)
        self.assertContains(resp, 'data-new-signup-badge="overdue"', count=1)

    def test_french_page_renders(self):
        self._signup("Fresh", 5)
        self.client.force_login(self.coach_user)
        resp = self.client.get(
            "/fr/coach/unverified/?signal=new_signups&sort=deadline",
            HTTP_HOST="testserver",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Fresh")
        self.assertContains(resp, "pour appeler")
        hub = self.client.get("/fr/coach/verify/", HTTP_HOST="testserver")
        self.assertContains(hub, "Nouveaux inscrits : appeler sous 72 h")

    def test_hub_card_counts_in_time_and_overdue(self):
        self._signup("Fresh", 5)
        self._signup("Late", 100)
        self._signup("Old", 24 * 10)

        self.client.force_login(self.coach_user)
        resp = self.client.get(reverse("crush_lu:coach_verify_hub"))

        self.assertContains(resp, 'data-verify-card="new-signups"')
        self.assertContains(resp, "signal=new_signups&amp;sort=deadline")
        self.assertEqual(resp.context["new_signup_count"], 2)
        self.assertEqual(resp.context["new_signup_in_time"], 1)
        self.assertEqual(resp.context["new_signup_overdue"], 1)
        self.assertIsNotNone(resp.context["next_new_signup_deadline"])
        # The general call queue still counts everyone not called.
        self.assertEqual(resp.context["call_count"], 3)
