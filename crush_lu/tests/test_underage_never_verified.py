"""No path verifies a member whose date of birth says under 18.

Verification review of 2026-12-13, finding M3. Typed dates of birth are
refused under 18 when they are entered. A date that comes from LuxID is
written to the profile as it is, on every login, and the profile was then
verified with it: the strongest identity source was the only one that
skipped the age rule.

The rule lives in ``services.profile_verification.is_underage`` and looks at
the profile's date and at the one LuxID holds, because a member whose profile
is not approved yet can retype the profile's date in the wizard.
"""

from datetime import timedelta
from unittest.mock import patch

from allauth.socialaccount.models import SocialAccount
from allauth.socialaccount.signals import social_account_added
from django.contrib.messages import get_messages
from django.core.signing import Signer
from django.test import TestCase, override_settings
from django.utils import timezone

from crush_lu import signals as crush_signals
from crush_lu.models import CrushProfile, EventRegistration
from crush_lu.services.profile_verification import (
    claim_profile_verification,
    coach_verification_refusal,
    is_underage,
    luxid_birth_date,
)
from crush_lu.tests.test_coach_unverified_profiles import (
    CRUSH_LU_URL_SETTINGS,
    CoachUnverifiedBase,
)
from crush_lu.tests.test_luxid_auto_approve import _make_request, _make_sociallogin

UNDERAGE_TEXT = "under 18"


def _born(years, days=0):
    """A birth date ``years`` years (and ``days`` days) before today."""
    today = timezone.now().date()
    try:
        born = today.replace(year=today.year - years)
    except ValueError:  # 29 February
        born = today.replace(year=today.year - years, day=28)
    return born - timedelta(days=days)


def _link_luxid(user, birthdate, *, nested=True):
    claims = {"sub": f"luxid-{user.pk}", "birthdate": birthdate}
    return SocialAccount.objects.create(
        user=user,
        provider="luxid",
        uid=f"luxid-{user.pk}",
        extra_data={"userinfo": claims} if nested else claims,
    )


class UnderageRuleTests(CoachUnverifiedBase):
    def test_a_member_who_turns_18_today_is_an_adult(self):
        profile = self._profile("adult@example.com", date_of_birth=_born(18))
        self.assertFalse(is_underage(profile))

    def test_the_day_before_the_18th_birthday_is_underage(self):
        profile = self._profile("minor@example.com", date_of_birth=_born(18, days=-1))
        self.assertTrue(is_underage(profile))

    def test_no_date_of_birth_is_not_treated_as_underage(self):
        profile = self._profile("nodate@example.com")
        self.assertIsNone(profile.date_of_birth)
        self.assertFalse(is_underage(profile))

    def test_luxid_s_own_date_counts_when_the_profile_date_was_retyped(self):
        """Before approval the member can retype the profile's date."""
        profile = self._profile("retyped@example.com", date_of_birth=_born(25))
        _link_luxid(profile.user, _born(16).isoformat())
        self.assertEqual(luxid_birth_date(profile.user), _born(16))
        self.assertTrue(is_underage(profile))

    def test_luxid_claims_are_read_in_both_shapes(self):
        profile = self._profile("flat@example.com", date_of_birth=_born(25))
        _link_luxid(profile.user, _born(16).isoformat(), nested=False)
        self.assertEqual(luxid_birth_date(profile.user), _born(16))

    def test_an_unreadable_luxid_date_is_ignored(self):
        profile = self._profile("broken@example.com", date_of_birth=_born(25))
        _link_luxid(profile.user, "not-a-date")
        self.assertIsNone(luxid_birth_date(profile.user))
        self.assertFalse(is_underage(profile))

    def test_another_openid_account_is_not_read_as_luxid(self):
        """Only the LuxID link counts, not any OpenID Connect account."""
        profile = self._profile("other-oidc@example.com", date_of_birth=_born(25))
        SocialAccount.objects.create(
            user=profile.user,
            provider="openid_connect",
            uid="other-1",
            extra_data={"userinfo": {"birthdate": _born(16).isoformat()}},
        )
        self.assertIsNone(luxid_birth_date(profile.user))
        self.assertFalse(is_underage(profile))

    def test_the_shared_claim_refuses_every_method(self):
        """The net under the paths that verify without a page of their own."""
        profile = self._profile("claim@example.com", date_of_birth=_born(17))
        for method in ("luxid", "coach_event", "coach_call", "admin"):
            self.assertFalse(
                claim_profile_verification(
                    profile,
                    method=method,
                    approved_at=timezone.now(),
                    claim_from=("incomplete", "pending", "rejected"),
                )
            )
        profile.refresh_from_db()
        self.assertEqual(profile.verification_status, "pending")
        self.assertFalse(profile.is_approved)

    def test_an_adult_is_still_verified(self):
        profile = self._profile("fine@example.com", date_of_birth=_born(30))
        self.assertTrue(
            claim_profile_verification(
                profile, method="coach_call", approved_at=timezone.now()
            )
        )

    def test_the_coach_refusal_names_the_reason(self):
        profile = self._profile("refusal@example.com", date_of_birth=_born(17))
        self.assertEqual(coach_verification_refusal(self.coach, profile), "underage")


@override_settings(**CRUSH_LU_URL_SETTINGS)
class LuxIDVerificationTests(TestCase):
    """The scenario of the finding: LuxID reports a birth date under 18."""

    def setUp(self):
        crush_signals._thread_local.is_crush_luxid_login = True
        self.addCleanup(
            setattr, crush_signals._thread_local, "is_crush_luxid_login", False
        )
        from django.contrib.auth import get_user_model

        self.user = get_user_model().objects.create_user(
            username="luxid-minor@example.com",
            email="luxid-minor@example.com",
            password="pass12345",
        )
        self.profile = CrushProfile.objects.create(
            user=self.user,
            # What the LuxID login wrote over the typed date.
            date_of_birth=_born(16),
            gender="M",
            location="Luxembourg City",
            verification_status="pending",
            is_active=True,
        )
        self.request = _make_request(host="crush.lu")

    def _connect(self):
        with (
            patch("crush_lu.referrals.check_and_apply_profile_approved_reward"),
            patch("crush_lu.notification_service.notify_profile_approved") as notify,
        ):
            social_account_added.send(
                sender=SocialAccount,
                request=self.request,
                sociallogin=_make_sociallogin(self.user, provider="luxid"),
            )
        return notify

    def test_connecting_luxid_does_not_verify_a_minor(self):
        notify = self._connect()
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.verification_status, "pending")
        self.assertFalse(self.profile.is_approved)
        self.assertEqual(self.profile.verification_method, "")
        notify.assert_not_called()
        self.assertNotIn("luxid_just_auto_approved", self.request.session)
        texts = [str(m) for m in get_messages(self.request)]
        self.assertTrue(any(UNDERAGE_TEXT in text for text in texts), texts)

    def test_retyping_the_date_does_not_get_a_minor_through(self):
        """The lazy fix-up on the dashboard verifies LuxID members later."""
        _link_luxid(self.user, _born(16).isoformat())
        CrushProfile.objects.filter(pk=self.profile.pk).update(date_of_birth=_born(25))
        self.profile.refresh_from_db()
        self._connect()
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.verification_status, "pending")

    def test_an_adult_is_verified_as_before(self):
        CrushProfile.objects.filter(pk=self.profile.pk).update(date_of_birth=_born(30))
        self.profile.refresh_from_db()
        self._connect()
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.verification_status, "verified")
        self.assertEqual(self.profile.verification_method, "luxid")

    def test_storing_a_luxid_date_under_18_is_logged(self):
        with self.assertLogs("crush_lu.signals", level="WARNING") as logs:
            crush_signals._warn_if_luxid_minor(self.profile, _born(16))
        self.assertIn("under 18", logs.output[0])
        self.assertIn(f"pk={self.profile.pk}", logs.output[0])
        # No personal data in the log line: ids only.
        self.assertNotIn("luxid-minor@example.com", logs.output[0])


@override_settings(**CRUSH_LU_URL_SETTINGS)
@patch("crush_lu.views_checkin._broadcast_checkin", lambda *a, **k: None)
class CoachPagesTests(CoachUnverifiedBase):
    """A coach cannot verify the member either, on a page or at the door."""

    def setUp(self):
        super().setUp()
        self.member = self._profile(
            "minor@example.com", name="Mino", date_of_birth=_born(17)
        )
        self.client.force_login(self.coach_user)

    def test_the_coach_panel_refuses(self):
        response = self.client.post(
            f"/en/coach/member/{self.member.user_id}/verify/",
            {
                "confirm": "yes",
                "photo_key": self.member.photo_1.name,
                "how": "call",
            },
            follow=True,
        )
        self.member.refresh_from_db()
        self.assertEqual(self.member.verification_status, "pending")
        self.assertContains(response, UNDERAGE_TEXT)

    def _seat_at_tonight_s_event(self):
        from crush_lu.models import MeetupEvent

        MeetupEvent.objects.filter(pk=self.event.pk).update(
            date_time=timezone.now() + timedelta(hours=1)
        )
        return EventRegistration.objects.create(
            event=self.event, user=self.member.user, status="confirmed"
        )

    def test_the_door_verify_button_refuses(self):
        registration = self._seat_at_tonight_s_event()
        response = self.client.post(
            f"/api/events/{self.event.pk}/verify/{registration.pk}/"
        )
        self.assertEqual(response.status_code, 403, response.content)
        self.assertIn(UNDERAGE_TEXT, response.json()["error"])
        self.member.refresh_from_db()
        self.assertEqual(self.member.verification_status, "pending")

    def test_the_door_scan_records_attendance_and_verifies_nobody(self):
        registration = self._seat_at_tonight_s_event()
        token = Signer().sign(f"{registration.pk}:{self.event.pk}")
        with self.assertLogs("crush_lu.views_checkin", level="WARNING") as logs:
            response = self.client.post(
                f"/api/events/checkin/{registration.pk}/{token}/"
            )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(response.json()["auto_verified"])
        self.assertTrue(any("under 18" in line for line in logs.output))
        registration.refresh_from_db()
        self.member.refresh_from_db()
        self.assertEqual(registration.status, "attended")
        self.assertEqual(self.member.verification_status, "pending")
        self.assertFalse(self.member.is_approved)
        # Nothing is attested either: the photo badge stays off.
        self.assertFalse(self.member.is_photo_verified)
        self.assertEqual(self.member.photo_verification_key, "")

    def test_the_review_page_refuses(self):
        """An old-style review held by the coach cannot approve them either."""
        from crush_lu.models import ProfileSubmission

        submission = ProfileSubmission.objects.create(
            profile=self.member,
            coach=self.coach,
            status="pending",
            review_call_completed=True,
        )
        response = self.client.post(
            f"/en/coach/review/{submission.pk}/",
            {"status": "approved", "coach_notes": "ok", "feedback_to_user": ""},
            follow=True,
        )
        self.assertContains(response, UNDERAGE_TEXT)
        self.member.refresh_from_db()
        submission.refresh_from_db()
        self.assertEqual(self.member.verification_status, "pending")
        self.assertEqual(submission.status, "pending")
