"""The coach "Verify" page and the "Coach call" verification method."""

from datetime import timedelta
from unittest.mock import patch

from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from crush_lu.tests.test_coach_unverified_profiles import (
    CRUSH_LU_URL_SETTINGS,
    CoachUnverifiedBase,
)


@override_settings(**CRUSH_LU_URL_SETTINGS)
class CoachVerifyHubTests(CoachUnverifiedBase):
    def _hub(self):
        self.client.force_login(self.coach_user)
        return self.client.get(reverse("crush_lu:coach_verify_hub"))

    def test_counts_each_channel(self):
        from crush_lu.models import CallAttempt, EventRegistration, ProfileSubmission

        waiting = self._profile(
            "waiting@example.com", phone_verified=True, phone_number="+352621000001"
        )
        called = self._profile(
            "called@example.com", phone_verified=True, phone_number="+352621000002"
        )
        CallAttempt.objects.create(
            profile=called, result="failed", failure_reason="no_answer"
        )
        self._profile("nophone@example.com")
        booked = self._profile("booked@example.com")
        EventRegistration.objects.create(
            event=self.event, user=booked.user, status="confirmed"
        )
        ProfileSubmission.objects.create(profile=waiting, status="pending")

        resp = self._hub()

        self.assertEqual(resp.status_code, 200)
        ctx = resp.context
        # Only the phone-verified member nobody has called yet.
        self.assertEqual(ctx["call_count"], 1)
        self.assertEqual(ctx["request_count"], 1)
        self.assertEqual(ctx["next_event"], self.event)
        self.assertEqual(ctx["door_count"], 1)
        self.assertEqual(ctx["unverified_count"], 4)

    @override_settings(CONNECT_REAL_PERSON_CHECK_ENABLED=False)
    def test_badge_card_hidden_while_its_switch_is_off(self):
        resp = self._hub()
        self.assertNotContains(resp, 'data-verify-card="badges"')
        self.assertContains(resp, 'data-verify-card="calls"')

    @override_settings(
        CONNECT_REAL_PERSON_CHECK_ENABLED=True,
        CONNECT_REAL_PERSON_BADGE_VISIBLE=False,
    )
    def test_badge_card_says_when_members_cannot_see_the_badge(self):
        resp = self._hub()
        self.assertContains(resp, 'data-verify-card="badges"')
        self.assertContains(resp, "data-badge-hidden")

    def test_no_event_falls_back_to_the_event_list(self):
        self.event.is_cancelled = True
        self.event.save(update_fields=["is_cancelled"])
        resp = self._hub()
        self.assertIsNone(resp.context["next_event"])
        self.assertContains(resp, reverse("crush_lu:coach_event_list"))

    def test_menu_has_one_verify_entry(self):
        resp = self._hub()
        content = resp.content.decode()
        self.assertIn(reverse("crush_lu:coach_verify_hub"), content)
        self.assertNotIn("Unverified Profiles</", content)

    def test_hub_links_the_verification_history(self):
        resp = self._hub()
        self.assertContains(resp, "data-verify-history-link")
        self.assertContains(resp, reverse("crush_lu:coach_verification_history"))

    def test_non_coach_is_turned_away(self):
        member = self._user("member@example.com")
        self.client.force_login(member)
        resp = self.client.get(reverse("crush_lu:coach_verify_hub"))
        self.assertNotEqual(resp.status_code, 200)


@override_settings(**CRUSH_LU_URL_SETTINGS)
class CoachCallMethodTests(CoachUnverifiedBase):
    def _post(self, profile, **extra):
        data = {"confirm": "yes", "photo_key": profile.photo_1.name}
        data.update(extra)
        self.client.force_login(self.coach_user)
        with patch("crush_lu.views_coach._run_post_verification_side_effects"):
            return self.client.post(
                reverse(
                    "crush_lu:coach_verify_member", kwargs={"user_id": profile.user_id}
                ),
                data,
            )

    def test_on_a_call_is_saved_as_coach_call_and_not_in_person(self):
        profile = self._profile("call@example.com")
        self._post(profile, how="call")
        profile.refresh_from_db()
        self.assertEqual(profile.verification_status, "verified")
        self.assertEqual(profile.verification_method, "coach_call")
        self.assertFalse(profile.has_attended_event)

    def test_another_way_stays_admin(self):
        profile = self._profile("other@example.com")
        self._post(profile, how="other")
        profile.refresh_from_db()
        self.assertEqual(profile.verification_method, "admin")

    def test_form_preselects_call_after_a_recent_reached_call(self):
        from crush_lu.models import CallAttempt

        profile = self._profile("reached@example.com")
        overview = reverse(
            "crush_lu:coach_member_overview", kwargs={"user_id": profile.user_id}
        )
        self.client.force_login(self.coach_user)
        self.assertFalse(self.client.get(overview).context["verify_via_call"])
        self.assertTrue(
            self.client.get(overview + "?via=call").context["verify_via_call"]
        )
        CallAttempt.objects.create(profile=profile, result="success")
        self.assertTrue(self.client.get(overview).context["verify_via_call"])
        CallAttempt.objects.filter(profile=profile).update(
            attempt_date=timezone.now() - timedelta(days=30)
        )
        self.assertFalse(self.client.get(overview).context["verify_via_call"])
