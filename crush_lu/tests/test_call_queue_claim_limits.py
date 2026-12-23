"""A coach's hold on a member from the call queue: how long, and what the member sees.

Verification review of 2026-12-13, decision D9 and finding M11.

A coach who takes a pending member from the call queue owns a pending
``ProfileSubmission`` until the call. That row used to

- hold the member for ever, as long as the coach logged one contact a week
  (Tom, 2026-12-13: at most 21 days, longer only while a call time is
  proposed or booked),
- flip the member's status page to the old coach-review tracker: a queue
  position, an estimated wait, the coach's own phone number and email,
- and stop the member's verification reminder emails for good,

the last two also long after the coach had moved on.
"""

from datetime import timedelta

from django.core import mail
from django.test import override_settings
from django.utils import timezone

from crush_lu.models import (
    CallAttempt,
    CrushSiteConfig,
    ProfileSubmission,
    ScreeningSlot,
    VerificationCallInvite,
)
from crush_lu.services import verification_nudges as nudges
from crush_lu.services.verification_claim import (
    CLAIM_MAX_DAYS,
    ClaimError,
    claim_member,
    claim_state,
    live_claim_coach,
)
from crush_lu.tests.test_coach_unverified_profiles import (
    CRUSH_LU_URL_SETTINGS,
    CoachUnverifiedBase,
)

VERIFY_PATH = "/en/id/verify/"
SELF_SERVE_LINE = "Your profile is ready. Next: get verified at an event"
COACH_PRIVATE_NUMBER = "+352 691 555 123"
COACH_PRIVATE_DIGITS = "352691555123"
MAIN_CRUSH_NUMBER = "352621163882"


class _ClaimedMember(CoachUnverifiedBase):
    """A pending member taken from the call queue by ``self.coach``."""

    def setUp(self):
        super().setUp()
        self.member = self._profile(
            "member@example.com",
            name="Mia",
            phone_verified=True,
            phone_number="+352621111111",
            submitted_for_verification_at=timezone.now() - timedelta(hours=30),
        )
        self.submission = claim_member(self.coach, self.member)

    def _taken(self, days_ago):
        """Pretend the coach took the member ``days_ago`` days ago."""
        when = timezone.now() - timedelta(days=days_ago)
        ProfileSubmission.objects.filter(pk=self.submission.pk).update(
            assigned_at=when, submitted_at=when
        )
        self.submission.refresh_from_db()

    def _contact(self, days_ago, result="sms_sent"):
        attempt = CallAttempt.objects.create(
            submission=self.submission, coach=self.coach, result=result
        )
        CallAttempt.objects.filter(pk=attempt.pk).update(
            attempt_date=timezone.now() - timedelta(days=days_ago)
        )

    def _invite(self, status, start, slot=None):
        return VerificationCallInvite.objects.create(
            submission=self.submission,
            coach=self.coach,
            status=status,
            first=start,
            slot=slot,
        )

    def _fresh(self):
        return ProfileSubmission.objects.select_related(
            "coach__user", "call_invite__slot"
        ).get(pk=self.submission.pk)


class ClaimCapTests(_ClaimedMember):
    """D9: a coach keeps a member at most 21 days after taking them."""

    def test_a_weekly_contact_keeps_the_member_inside_the_cap(self):
        self._taken(CLAIM_MAX_DAYS - 1)
        self._contact(days_ago=2)
        self.assertEqual(live_claim_coach(self._fresh()), self.coach)
        self.assertEqual(claim_state(self.other_coach, self.member).kind, "taken")

    def test_a_logged_contact_no_longer_holds_the_member_past_the_cap(self):
        """One SMS a week used to keep a member with the same coach for ever."""
        self._taken(CLAIM_MAX_DAYS + 1)
        self._contact(days_ago=1)
        self.assertIsNone(live_claim_coach(self._fresh()))
        self.assertEqual(claim_state(self.other_coach, self.member).kind, "free")

        taken_over = claim_member(self.other_coach, self.member)
        self.assertEqual(taken_over.pk, self.submission.pk)
        self.assertEqual(taken_over.coach, self.other_coach)
        with self.assertRaises(ClaimError) as raised:
            claim_member(self.coach, self.member)
        self.assertEqual(raised.exception.code, "taken")

    def test_a_proposed_call_time_holds_the_member_past_the_cap(self):
        self._taken(CLAIM_MAX_DAYS + 5)
        self._invite("offered", timezone.now() + timedelta(days=3))
        self.assertEqual(live_claim_coach(self._fresh()), self.coach)
        self.assertEqual(claim_state(self.other_coach, self.member).kind, "taken")

    def test_proposed_times_that_have_passed_do_not_hold_the_member(self):
        self._taken(CLAIM_MAX_DAYS + 5)
        invite = self._invite("offered", timezone.now() - timedelta(hours=2))
        VerificationCallInvite.objects.filter(pk=invite.pk).update(
            updated_at=timezone.now() - timedelta(days=1)
        )
        self.assertIsNone(live_claim_coach(self._fresh()))

    def test_a_booked_call_holds_the_member_until_it_is_over(self):
        self._taken(CLAIM_MAX_DAYS + 5)
        start = timezone.now() + timedelta(days=2)
        slot = ScreeningSlot.objects.create(
            coach=self.coach,
            submission=self.submission,
            start_at=start,
            end_at=start + timedelta(minutes=15),
            status="booked",
        )
        self._invite("booked", start, slot=slot)
        self.assertEqual(live_claim_coach(self._fresh()), self.coach)

        past = timezone.now() - timedelta(hours=3)
        ScreeningSlot.objects.filter(pk=slot.pk).update(
            start_at=past, end_at=past + timedelta(minutes=15)
        )
        self.assertIsNone(live_claim_coach(self._fresh()))

    def test_the_same_coach_can_take_the_member_again(self):
        """The cap frees the member for everyone, the first coach included."""
        self._taken(CLAIM_MAX_DAYS + 1)
        self.assertEqual(claim_state(self.coach, self.member).kind, "free")
        again = claim_member(self.coach, self.member)
        self.assertEqual(again.pk, self.submission.pk)
        self.assertEqual(live_claim_coach(self._fresh()), self.coach)


@override_settings(**CRUSH_LU_URL_SETTINGS)
class MemberStatusPageTests(_ClaimedMember):
    """M11: what the member's status page says while a coach holds them."""

    def setUp(self):
        super().setUp()
        config = CrushSiteConfig.get_config()
        config.whatsapp_number = MAIN_CRUSH_NUMBER
        config.whatsapp_enabled = True
        config.save()
        # The coach's own phone: never a Crush number unless it moved into
        # the Crush WhatsApp account (whatsapp_phone_number_id).
        self.coach.phone_number = COACH_PRIVATE_NUMBER
        self.coach.save(update_fields=["phone_number"])
        # Signed up too long ago to be told that a coach will call.
        self._joined(days_ago=60)
        self.client.force_login(self.member.user)

    def _joined(self, days_ago):
        self.member.user.date_joined = timezone.now() - timedelta(days=days_ago)
        self.member.user.save(update_fields=["date_joined"])

    def _page(self):
        response = self.client.get(VERIFY_PATH)
        self.assertEqual(response.status_code, 200)
        return response, response.content.decode()

    def test_a_live_claim_names_the_coach_and_shows_no_review_queue(self):
        response, html = self._page()
        self.assertEqual(response.context["call_claim_coach"], self.coach)
        self.assertFalse(response.context["claim_lapsed"])
        self.assertIn("Cam will call you to verify your profile", html)
        for legacy in (
            "Profile Under Review",
            "Wait for coach review",
            "in your coach",
            "Next in queue",
            "estimated wait",
            "Estimated review time",
        ):
            self.assertNotIn(legacy, html)
        # The ways to get verified stay on offer under the coach's line.
        self.assertIn('data-verification-option="event"', html)

    def test_a_live_claim_never_offers_the_coach_s_own_number_or_email(self):
        response, html = self._page()
        self.assertNotIn(COACH_PRIVATE_DIGITS, html)
        self.assertNotIn("mailto:coach@example.com", html)
        link = response.context["call_claim_whatsapp"]
        self.assertTrue(link.via_team)
        self.assertIn(f"https://wa.me/{MAIN_CRUSH_NUMBER}?text=", link.url)
        self.assertIn("data-call-claim-whatsapp", html)

    def test_a_coach_with_a_crush_number_is_reached_on_that_number(self):
        self.coach.whatsapp_phone_number_id = "1234567890"
        self.coach.save(update_fields=["whatsapp_phone_number_id"])
        response, html = self._page()
        link = response.context["call_claim_whatsapp"]
        self.assertFalse(link.via_team)
        self.assertIn(f"https://wa.me/{COACH_PRIVATE_DIGITS}?text=", link.url)

    def test_without_any_crush_number_the_card_offers_no_contact(self):
        config = CrushSiteConfig.get_config()
        config.whatsapp_enabled = False
        config.save()
        response, html = self._page()
        self.assertIsNone(response.context["call_claim_whatsapp"])
        self.assertNotIn("data-call-claim-whatsapp", html)
        self.assertNotIn(COACH_PRIVATE_DIGITS, html)
        self.assertIn("Cam will call you to verify your profile", html)

    def test_a_claim_that_went_quiet_reads_as_if_nobody_took_the_member(self):
        self._taken(10)
        response, html = self._page()
        self.assertIsNone(response.context["call_claim_coach"])
        self.assertTrue(response.context["claim_lapsed"])
        self.assertIn(SELF_SERVE_LINE, html)
        self.assertNotIn("will call you to verify your profile", html)
        self.assertNotIn("Your Crush Coach", html)
        self.assertNotIn(COACH_PRIVATE_DIGITS, html)
        self.assertNotIn("mailto:coach@example.com", html)
        self.assertIn("Edit Profile Details", html)

    def test_a_new_member_still_expects_a_call_after_a_quiet_claim(self):
        """Back in the call queue, so a call is coming, but from any coach."""
        self._joined(days_ago=12)
        self._taken(10)
        response, html = self._page()
        self.assertTrue(response.context["claim_lapsed"])
        self.assertIn("Your profile is ready. A coach will call you.", html)
        self.assertNotIn("Cam will call you", html)
        self.assertNotIn(COACH_PRIVATE_DIGITS, html)

    def test_a_claim_past_the_cap_reads_the_same_despite_a_recent_contact(self):
        self._taken(CLAIM_MAX_DAYS + 1)
        self._contact(days_ago=1)
        response, html = self._page()
        self.assertTrue(response.context["claim_lapsed"])
        self.assertIn(SELF_SERVE_LINE, html)

    def test_a_deactivated_coach_is_no_longer_shown_to_the_member(self):
        self.coach.is_active = False
        self.coach.save(update_fields=["is_active"])
        response, html = self._page()
        self.assertTrue(response.context["claim_lapsed"])
        self.assertIn(SELF_SERVE_LINE, html)
        self.assertNotIn("Cam will call you", html)

    def test_a_call_the_member_asked_for_keeps_its_waiting_page(self):
        """No coach yet: the member's own request, not a coach's hold."""
        ProfileSubmission.objects.filter(pk=self.submission.pk).update(
            coach=None, assigned_at=None
        )
        response, html = self._page()
        self.assertIsNone(response.context["call_claim_coach"])
        self.assertFalse(response.context["claim_lapsed"])
        self.assertNotIn(SELF_SERVE_LINE, html)
        self.assertIn("Coach Assignment in Progress", html)

    def test_after_the_call_the_page_says_the_review_is_under_way(self):
        ProfileSubmission.objects.filter(pk=self.submission.pk).update(
            review_call_completed=True
        )
        response, html = self._page()
        self.assertIsNone(response.context["call_claim_coach"])
        self.assertFalse(response.context["claim_lapsed"])
        self.assertNotIn("will call you to verify your profile", html)


class ReminderTests(_ClaimedMember):
    """M11: reminder emails pause only while a coach really is on the member."""

    def _due(self):
        return list(nudges.get_users_needing_verification_reminder("v24h"))

    def test_no_reminder_while_the_coach_holds_the_member(self):
        self.assertFalse(nudges.send_verification_reminder(self.member.user, "v24h"))
        self.assertEqual(len(mail.outbox), 0)

    def test_reminders_resume_once_the_claim_went_quiet(self):
        """A claim used to silence the reminders for good."""
        self._taken(10)
        self.assertIn(self.member.user, self._due())
        self.assertTrue(nudges.send_verification_reminder(self.member.user, "v24h"))
        self.assertEqual(len(mail.outbox), 1)

    def test_reminders_resume_when_the_coach_is_deactivated(self):
        self.coach.is_active = False
        self.coach.save(update_fields=["is_active"])
        self.assertTrue(nudges.send_verification_reminder(self.member.user, "v24h"))

    def test_a_call_the_member_asked_for_still_pauses_the_reminders(self):
        ProfileSubmission.objects.filter(pk=self.submission.pk).update(
            coach=None, assigned_at=None
        )
        self.assertNotIn(self.member.user, self._due())

    def test_a_call_that_took_place_still_pauses_the_reminders(self):
        ProfileSubmission.objects.filter(pk=self.submission.pk).update(
            review_call_completed=True
        )
        self.assertNotIn(self.member.user, self._due())
