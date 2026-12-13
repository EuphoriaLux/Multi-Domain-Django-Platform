"""The door only does what a coach at the door can vouch for.

Verification review of 2026-12-13:

* H2: the Verify and "photo mismatch" buttons worked for any seat on any
  event, at any time. Method ``coach_event`` alone counts as "seen in
  person", so a stale check-in page was enough to grant or remove it.
* M1: a banned member holding an old ticket was checked in, verified,
  welcomed by email and credited to a referrer.
* M2: a coach who is also a member could verify themself at the door.
* D5 (owner decision): a Premium member is verified by the coach they
  chose, unless that coach has been deactivated.
* L6: the Verify button did not make the verifying coach the member's
  coach; only a scan did.
"""

from datetime import timedelta
from unittest.mock import patch

from django.core.signing import Signer
from django.test import override_settings
from django.utils import timezone

from crush_lu.models import (
    CrushCoach,
    EventRegistration,
    MeetupEvent,
    PremiumMembership,
)
from crush_lu.tests.test_coach_unverified_profiles import (
    CRUSH_LU_URL_SETTINGS,
    CoachUnverifiedBase,
)


@override_settings(**CRUSH_LU_URL_SETTINGS)
@patch("crush_lu.views_checkin._broadcast_checkin", lambda *a, **k: None)
@patch("crush_lu.views_checkin._run_post_verification_side_effects", lambda *a, **k: 0)
class _DoorBase(CoachUnverifiedBase):
    def setUp(self):
        super().setUp()
        self.member = self._profile("walkin@example.com", name="Wally")
        self.client.force_login(self.coach_user)

    def _event_starts_in(self, **delta):
        MeetupEvent.objects.filter(pk=self.event.pk).update(
            date_time=timezone.now() + timedelta(**delta)
        )

    def _seat(self, profile=None, status="confirmed"):
        return EventRegistration.objects.create(
            event=self.event, user=(profile or self.member).user, status=status
        )

    def _verify(self, registration):
        return self.client.post(
            f"/api/events/{self.event.pk}/verify/{registration.pk}/"
        )

    def _mismatch(self, registration):
        return self.client.post(
            f"/api/events/{self.event.pk}/reject-verification/{registration.pk}/"
        )

    def _scan(self, registration):
        token = Signer().sign(f"{registration.pk}:{self.event.pk}")
        return self.client.post(f"/api/events/checkin/{registration.pk}/{token}/")


class DoorWindowTests(_DoorBase):
    """H2: "verified at the door" means this event, around the time it runs."""

    def test_verify_works_around_the_event(self):
        self._event_starts_in(hours=1)
        response = self._verify(self._seat())
        self.assertEqual(response.status_code, 200, response.content)
        self.member.refresh_from_db()
        self.assertEqual(self.member.verification_status, "verified")
        self.assertEqual(self.member.verification_method, "coach_event")

    def test_verify_is_refused_days_before_the_event(self):
        self._event_starts_in(days=2)
        response = self._verify(self._seat())
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn("Door verification is only open", response.json()["error"])
        self.assertIn("coach panel", response.json()["error"])
        self.member.refresh_from_db()
        self.assertEqual(self.member.verification_status, "pending")

    def test_verify_is_refused_long_after_the_event(self):
        self._event_starts_in(days=-3)
        response = self._verify(self._seat(status="attended"))
        self.assertEqual(response.status_code, 400, response.content)
        self.member.refresh_from_db()
        self.assertEqual(self.member.verification_status, "pending")

    def test_verify_is_refused_for_a_cancelled_event(self):
        self._event_starts_in(hours=1)
        MeetupEvent.objects.filter(pk=self.event.pk).update(is_cancelled=True)
        response = self._verify(self._seat())
        self.assertEqual(response.status_code, 409, response.content)
        self.member.refresh_from_db()
        self.assertEqual(self.member.verification_status, "pending")

    def test_photo_mismatch_is_refused_outside_the_window(self):
        """A verified member could be rejected from any old check-in page."""
        self.CrushProfile.objects.filter(pk=self.member.pk).update(
            verification_status="verified",
            is_approved=True,
            verification_method="luxid",
            approved_at=timezone.now(),
        )
        self._event_starts_in(days=-3)
        response = self._mismatch(self._seat(status="attended"))
        self.assertEqual(response.status_code, 400, response.content)
        self.member.refresh_from_db()
        self.assertEqual(self.member.verification_status, "verified")
        self.assertTrue(self.member.is_approved)

    def test_photo_mismatch_still_works_at_the_door(self):
        self._event_starts_in(hours=1)
        response = self._mismatch(self._seat())
        self.assertEqual(response.status_code, 200, response.content)
        self.member.refresh_from_db()
        self.assertEqual(self.member.verification_status, "rejected")


class BlockedAccountTests(_DoorBase):
    """M1: a ban keeps the seat and the signed ticket, so the door refuses."""

    def setUp(self):
        super().setUp()
        self._event_starts_in(hours=1)
        self.registration = self._seat()

    def _assert_refused(self, response):
        self.assertEqual(response.status_code, 403, response.content)
        self.assertEqual(response.json()["code"], "account_blocked")
        self.assertIn("blocked", response.json()["error"])
        self.registration.refresh_from_db()
        self.member.refresh_from_db()
        self.assertEqual(self.registration.status, "confirmed")
        self.assertEqual(self.member.verification_status, "pending")

    def test_a_banned_member_is_not_checked_in(self):
        self.UserDataConsent.objects.filter(user=self.member.user).update(
            crushlu_banned=True
        )
        self._assert_refused(self._scan(self.registration))

    def test_a_banned_member_is_not_verified_with_the_button(self):
        self.UserDataConsent.objects.filter(user=self.member.user).update(
            crushlu_banned=True
        )
        self._assert_refused(self._verify(self.registration))

    def test_a_switched_off_account_is_refused_too(self):
        user = self.member.user
        user.is_active = False
        user.save(update_fields=["is_active"])
        self._assert_refused(self._scan(self.registration))

    def test_a_member_in_good_standing_is_checked_in_as_before(self):
        response = self._scan(self.registration)
        self.assertEqual(response.status_code, 200, response.content)
        self.registration.refresh_from_db()
        self.assertEqual(self.registration.status, "attended")


class OwnTicketTests(_DoorBase):
    """M2: a coach who is also a member never vouches for themself."""

    def setUp(self):
        super().setUp()
        self._event_starts_in(hours=1)
        self.own_profile = self.CrushProfile.objects.create(
            user=self.coach_user,
            gender="M",
            location="Luxembourg",
            verification_status="pending",
            photo_1="users/1/photos/coach.jpg",
        )
        self.own_seat = self._seat(self.own_profile)

    def test_the_verify_button_refuses_the_coach_s_own_row(self):
        response = self._verify(self.own_seat)
        self.assertEqual(response.status_code, 403, response.content)
        self.assertIn("your own profile", response.json()["error"])
        self.own_profile.refresh_from_db()
        self.assertEqual(self.own_profile.verification_status, "pending")

    def test_scanning_the_own_ticket_records_attendance_only(self):
        response = self._scan(self.own_seat)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(response.json()["auto_verified"])
        self.own_seat.refresh_from_db()
        self.own_profile.refresh_from_db()
        self.assertEqual(self.own_seat.status, "attended")
        self.assertEqual(self.own_profile.verification_status, "pending")
        # No evidence that a coach saw them, and nobody is their own coach.
        self.assertIsNone(self.own_seat.checkin_scanned_by_coach_id)
        self.assertIsNone(self.own_profile.assigned_coach_id)
        self.assertFalse(self.own_profile.is_photo_verified)
        self.assertFalse(self.own_profile.has_attended_event)

    def test_another_coach_can_still_verify_them(self):
        self.client.force_login(self.other_coach_user)
        response = self._verify(self.own_seat)
        self.assertEqual(response.status_code, 200, response.content)
        self.own_profile.refresh_from_db()
        self.assertEqual(self.own_profile.verification_status, "verified")


class PremiumMemberAtTheDoorTests(_DoorBase):
    """D5: only the chosen coach, unless that coach has been deactivated."""

    def setUp(self):
        super().setUp()
        self._event_starts_in(hours=1)
        self.CrushProfile.objects.filter(pk=self.member.pk).update(
            assigned_coach=self.other_coach, assigned_coach_at=timezone.now()
        )
        PremiumMembership.objects.create(
            user=self.member.user, coach=self.other_coach, status="active"
        )
        self.registration = self._seat()

    def test_another_coach_is_refused_while_the_chosen_coach_is_active(self):
        response = self._verify(self.registration)
        self.assertEqual(response.status_code, 403, response.content)
        self.assertIn("their own coach", response.json()["error"])
        self.member.refresh_from_db()
        self.assertEqual(self.member.verification_status, "pending")

    def test_a_coach_who_is_only_away_keeps_the_member(self):
        CrushCoach.objects.filter(pk=self.other_coach.pk).update(is_away=True)
        self.assertEqual(self._verify(self.registration).status_code, 403)
        self.assertEqual(self._mismatch(self.registration).status_code, 403)

    def test_any_coach_may_verify_once_the_chosen_coach_is_deactivated(self):
        CrushCoach.objects.filter(pk=self.other_coach.pk).update(is_active=False)
        response = self._verify(self.registration)
        self.assertEqual(response.status_code, 200, response.content)
        self.member.refresh_from_db()
        self.assertEqual(self.member.verification_status, "verified")
        # Still recorded as a Premium verification, and the member keeps
        # the coach they chose until staff give them a new one.
        self.assertEqual(self.member.verification_method, "premium_coach")
        self.assertEqual(self.member.assigned_coach_id, self.other_coach.pk)

    def test_the_chosen_coach_verifies_them_as_before(self):
        self.client.force_login(self.other_coach_user)
        response = self._verify(self.registration)
        self.assertEqual(response.status_code, 200, response.content)
        self.member.refresh_from_db()
        self.assertEqual(self.member.verification_method, "premium_coach")


class VerifyingCoachBecomesTheCoachTests(_DoorBase):
    """L6: as on a call and on the coach panel."""

    def setUp(self):
        super().setUp()
        self._event_starts_in(hours=1)

    def test_the_verify_button_gives_the_member_their_coach(self):
        response = self._verify(self._seat())
        self.assertEqual(response.status_code, 200, response.content)
        self.member.refresh_from_db()
        self.assertEqual(self.member.assigned_coach_id, self.coach.pk)
        self.assertIsNotNone(self.member.assigned_coach_at)

    def test_a_member_who_has_a_coach_keeps_them(self):
        self.CrushProfile.objects.filter(pk=self.member.pk).update(
            assigned_coach=self.other_coach, assigned_coach_at=timezone.now()
        )
        response = self._verify(self._seat())
        self.assertEqual(response.status_code, 200, response.content)
        self.member.refresh_from_db()
        self.assertEqual(self.member.assigned_coach_id, self.other_coach.pk)
