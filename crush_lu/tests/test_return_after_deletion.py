"""Leaving never bans; a ban or a rejection by the team survives a deletion.

Verification review of 2026-12-13, finding M15 (and L18), owner decision D7:

* A member who deletes their own profile may come back by themselves and
  starts again with a new, unverified profile.
* A member the team banned, or whose profile the team rejected, gets that
  decision back after deleting: a keyed fingerprint of what they had proven
  (login account, verified email address, verified phone number, LuxID) is
  kept, and whoever proves one of those again is recognised.
* The team stays in charge: unbanning, or verifying at the door or in
  crush-admin, lifts it for good.

Run with: pytest crush_lu/tests/test_return_after_deletion.py -v
"""

import json
from datetime import date, timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import MagicMock, patch

import polib
from allauth.account.models import EmailAddress
from allauth.account.signals import email_confirmed
from allauth.socialaccount.models import SocialAccount
from allauth.socialaccount.signals import social_account_added
from django.contrib.auth import get_user_model
from django.contrib.auth.signals import user_logged_in
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.backends.db import SessionStore
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone

from crush_lu import legal, onboarding
from crush_lu import signals as crush_signals
from crush_lu.models import CrushProfile, PhoneOTP, ReturnBlock
from crush_lu.models.profiles import UserDataConsent
from crush_lu.services import return_blocks
from crush_lu.services.profile_verification import (
    claim_profile_verification,
    transition_unverified_profile,
)
from crush_lu.views_account import delete_crushlu_profile_only, delete_full_account

User = get_user_model()

HOST = "crush.lu"
REPO_ROOT = Path(__file__).resolve().parents[2]
BANNED_PAGE = "/en/account/banned/"
REJOIN = "/en/account/banned/rejoin/"
#: What the "come back" form posts once the required box is ticked.
AGREED = {"crushlu_consent": "on"}
DATA_PAGE = "/en/id/data/gdpr/"
DELETE_PROFILE = "/en/id/data/delete-profile/"
PHONE = "+352621555001"
LUXID_UID = "luxid-subject-0001"

no_storage = patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))


def _make_user(email, *, verified_email=True, consent=True):
    user = User.objects.create_user(username=email, email=email, password="pw-123456")
    UserDataConsent.objects.update_or_create(
        user=user, defaults={"crushlu_consent_given": consent}
    )
    EmailAddress.objects.update_or_create(
        user=user, email=email, defaults={"verified": verified_email, "primary": True}
    )
    return user


def _make_profile(user, status="incomplete", **overrides):
    values = dict(
        user=user,
        date_of_birth=date(1995, 1, 1),
        gender="M",
        location="Luxembourg",
        is_approved=status == "verified",
        verification_status=status,
    )
    values.update(overrides)
    return CrushProfile.objects.create(**values)


def _crush_request():
    request = RequestFactory().get("/", HTTP_HOST=HOST)
    request.session = SessionStore()
    request._messages = FallbackStorage(request)
    return request


def _sign_in(user):
    """What a real sign-in on crush.lu sends."""
    user_logged_in.send(sender=User, request=_crush_request(), user=user)


def _consent(user):
    return UserDataConsent.objects.get(user=user)


def _status(user):
    return CrushProfile.objects.get(user=user).verification_status


def _staff_ban(user):
    """The crush-admin ban: flag, reason and the login switched off."""
    assert return_blocks.ban(user) is True
    user.refresh_from_db()


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class LeavingNeverBansTests(TestCase):
    """A member who deleted only their profile comes back with one button."""

    def setUp(self):
        cache.clear()
        self.user = _make_user("left@example.com")
        _make_profile(self.user, "verified")
        self.client.force_login(self.user)

    @no_storage
    def test_profile_deletion_lands_on_a_page_that_says_left_not_suspended(self, _s):
        response = self.client.post(
            DELETE_PROFILE, {"confirm_email": self.user.email}, HTTP_HOST=HOST
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("/account/banned/", response["Location"])

        consent = _consent(self.user)
        self.assertTrue(consent.crushlu_banned)
        self.assertEqual(consent.crushlu_ban_reason, "user_deletion")
        self.assertFalse(CrushProfile.objects.filter(user=self.user).exists())
        # Nobody banned or rejected them: nothing is kept to recognise them.
        self.assertFalse(ReturnBlock.objects.exists())

        page = self.client.get(BANNED_PAGE, HTTP_HOST=HOST)
        self.assertEqual(page.status_code, 200)
        html = page.content.decode()
        self.assertIn('data-account-state="left"', html)
        self.assertIn("You left Crush.lu", html)
        self.assertIn(f'action="{REJOIN}"', html)
        self.assertNotIn("Account Suspended", html)
        self.assertNotIn("appeal", html)
        self.assertNotIn("data-rejection-on-record", html)

    @no_storage
    def test_one_step_brings_them_back_with_a_new_unverified_profile(self, _s):
        delete_crushlu_profile_only(self.user)
        self.assertFalse(_consent(self.user).crushlu_consent_given)

        # The page asks for the consent that ended with the deletion.
        html = self.client.get(BANNED_PAGE, HTTP_HOST=HOST).content.decode()
        self.assertIn('name="crushlu_consent"', html)
        self.assertIn('name="marketing_consent"', html)

        response = self.client.post(REJOIN, AGREED, HTTP_HOST=HOST)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/onboarding/", response["Location"])

        consent = _consent(self.user)
        self.assertFalse(consent.crushlu_banned)
        self.assertFalse(consent.crushlu_ban_reason)
        self.assertIsNone(consent.crushlu_ban_date)
        # Given again in the same step, with its own date and terms version.
        self.assertTrue(consent.crushlu_consent_given)
        self.assertIsNotNone(consent.crushlu_consent_date)
        self.assertEqual(consent.crushlu_terms_version, legal.CURRENT_TERMS_VERSION)
        self.assertFalse(consent.marketing_consent)

        profile = CrushProfile.objects.get(user=self.user)
        self.assertEqual(profile.verification_status, "incomplete")
        self.assertFalse(profile.is_approved)
        self.assertEqual(profile.verification_method, "")
        self.assertIsNone(profile.approved_at)

        # No consent page in between: the first step of a new profile.
        response = self.client.get("/en/onboarding/", HTTP_HOST=HOST)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/welcome/", response["Location"])

    @no_storage
    def test_nobody_comes_back_without_agreeing_again(self, _s):
        delete_crushlu_profile_only(self.user)

        response = self.client.post(REJOIN, HTTP_HOST=HOST)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/account/banned/", response["Location"])

        consent = _consent(self.user)
        self.assertTrue(consent.crushlu_banned)
        self.assertEqual(consent.crushlu_ban_reason, "user_deletion")
        self.assertFalse(consent.crushlu_consent_given)
        self.assertFalse(CrushProfile.objects.filter(user=self.user).exists())

    @no_storage
    def test_the_marketing_choice_is_theirs_again(self, _s):
        from crush_lu.models import EmailPreference

        delete_crushlu_profile_only(self.user)
        self.client.post(REJOIN, {**AGREED, "marketing_consent": "on"}, HTTP_HOST=HOST)

        consent = _consent(self.user)
        self.assertTrue(consent.marketing_consent)
        self.assertIsNotNone(consent.marketing_consent_date)
        preference = EmailPreference.objects.get(user=self.user)
        self.assertTrue(preference.email_marketing)
        self.assertTrue(preference.email_newsletter)

    @no_storage
    def test_coming_back_is_a_post(self, _s):
        delete_crushlu_profile_only(self.user)
        self.assertEqual(self.client.get(REJOIN, HTTP_HOST=HOST).status_code, 405)
        self.assertTrue(_consent(self.user).crushlu_banned)

    def test_the_button_does_not_lift_a_ban_by_the_team(self):
        UserDataConsent.objects.filter(user=self.user).update(
            crushlu_banned=True,
            crushlu_ban_reason="admin_action",
            crushlu_ban_date=timezone.now(),
        )
        response = self.client.post(REJOIN, AGREED, HTTP_HOST=HOST)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/account/banned/", response["Location"])
        consent = _consent(self.user)
        self.assertTrue(consent.crushlu_banned)
        self.assertEqual(consent.crushlu_ban_reason, "admin_action")

    def test_the_button_does_not_skip_an_unfinished_deletion(self):
        UserDataConsent.objects.filter(user=self.user).update(
            crushlu_banned=True, crushlu_ban_reason="deletion_in_progress"
        )
        response = self.client.post(REJOIN, AGREED, HTTP_HOST=HOST)
        self.assertIn("/account/banned/", response["Location"])
        self.assertEqual(_consent(self.user).crushlu_ban_reason, "deletion_in_progress")

    def test_the_button_is_harmless_for_a_member_who_never_left(self):
        response = self.client.post(REJOIN, AGREED, HTTP_HOST=HOST)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/dashboard/", response["Location"])
        self.assertEqual(_status(self.user), "verified")

    @no_storage
    def test_a_member_who_left_can_still_delete_the_login_account(self, _s):
        delete_crushlu_profile_only(self.user)

        page = self.client.get(DATA_PAGE, HTTP_HOST=HOST)
        self.assertEqual(page.status_code, 200)
        html = page.content.decode()
        self.assertIn('name="deletion_type" value="full_account"', html)
        self.assertNotIn('name="deletion_type" value="crushlu_only"', html)

        # Nothing else opens: coming back is the button.
        for path in ("/en/dashboard/", "/en/events/", "/en/id/profile/"):
            response = self.client.get(path, HTTP_HOST=HOST)
            self.assertEqual(response.status_code, 302, path)
            self.assertIn("/account/banned/", response["Location"], path)

        response = self.client.post(
            DATA_PAGE,
            {"deletion_type": "full_account", "confirm_email": self.user.email},
            HTTP_HOST=HOST,
        )
        self.assertEqual(response.status_code, 302)
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_active)
        self.assertEqual(self.user.username, f"deleted_user_{self.user.pk}")

    @no_storage
    def test_signing_in_creates_no_profile_for_a_member_who_left(self, _s):
        delete_crushlu_profile_only(self.user)
        _sign_in(self.user)
        self.assertFalse(CrushProfile.objects.filter(user=self.user).exists())

    def test_signing_in_still_creates_the_profile_of_a_new_member(self):
        fresh = _make_user("fresh@example.com")
        _sign_in(fresh)
        self.assertEqual(_status(fresh), "incomplete")

    def test_an_unfinished_deletion_is_told_to_finish_it(self):
        UserDataConsent.objects.filter(user=self.user).update(
            crushlu_banned=True, crushlu_ban_reason="deletion_in_progress"
        )
        html = self.client.get(BANNED_PAGE, HTTP_HOST=HOST).content.decode()
        self.assertIn('data-account-state="deleting"', html)
        self.assertIn(DELETE_PROFILE, html)
        self.assertNotIn(f'action="{REJOIN}"', html)
        self.assertNotIn("Account Suspended", html)

    def test_a_ban_by_the_team_still_reads_suspended(self):
        UserDataConsent.objects.filter(user=self.user).update(
            crushlu_banned=True,
            crushlu_ban_reason="admin_action",
            crushlu_ban_date=timezone.now(),
        )
        html = self.client.get(BANNED_PAGE, HTTP_HOST=HOST).content.decode()
        self.assertIn('data-account-state="suspended"', html)
        self.assertIn("Account Suspended", html)
        self.assertIn("suspended by an administrator", html)
        self.assertNotIn(f'action="{REJOIN}"', html)
        self.assertNotIn("data-manage-data", html)
        # And the data page stays closed, as before.
        response = self.client.get(DATA_PAGE, HTTP_HOST=HOST)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/account/banned/", response["Location"])

    def test_the_deletion_pages_no_longer_threaten_a_ban(self):
        for path in (DELETE_PROFILE, DATA_PAGE):
            html = self.client.get(path, HTTP_HOST=HOST).content.decode()
            self.assertNotIn("cannot rejoin", html, path)
            self.assertNotIn("ever creating a new", html, path)
            self.assertIn("come back later", html, path)
            # Nobody banned or rejected this member: nothing will be kept.
            self.assertNotIn("data-keeps-fingerprint", html, path)


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class RejectionSurvivesDeletionTests(TestCase):
    """Rejected at the door, deleted the account, signed up again."""

    def setUp(self):
        cache.clear()
        crush_signals._thread_local.is_crush_luxid_login = False
        self.old = _make_user("rejected@example.com")
        _make_profile(self.old, "rejected", phone_number=PHONE, phone_verified=True)
        SocialAccount.objects.create(user=self.old, provider="luxid", uid=LUXID_UID)

    def tearDown(self):
        crush_signals._thread_local.is_crush_luxid_login = False

    def _delete_whole_account(self):
        with no_storage:
            delete_full_account(self.old)
        self.old.refresh_from_db()

    def test_the_deletion_pages_say_what_will_be_kept(self):
        self.client.force_login(self.old)
        for path in (DELETE_PROFILE, DATA_PAGE):
            html = self.client.get(path, HTTP_HOST=HOST).content.decode()
            self.assertIn("data-keeps-fingerprint", html, path)
            self.assertIn("coded fingerprint", html, path)
            self.assertIn("#pp-retention", html, path)

    def test_only_fingerprints_are_kept(self):
        self._delete_whole_account()

        rows = list(ReturnBlock.objects.all())
        self.assertEqual(
            sorted(row.identifier for row in rows),
            ["account", "email", "luxid", "phone"],
        )
        self.assertEqual({row.block for row in rows}, {"rejected"})
        self.assertEqual(len({row.group for row in rows}), 1)
        for row in rows:
            self.assertRegex(row.digest, r"^[0-9a-f]{64}$")
            for secret in ("rejected@example.com", "621555001", LUXID_UID):
                self.assertNotIn(secret, row.digest)
                self.assertNotIn(secret, str(row))
        # The account itself is gone as before.
        self.assertFalse(self.old.is_active)
        self.assertFalse(EmailAddress.objects.filter(user=self.old).exists())
        self.assertFalse(CrushProfile.objects.filter(user=self.old).exists())

    def test_the_same_verified_email_is_rejected_again(self):
        self._delete_whole_account()

        again = _make_user("rejected@example.com")
        _sign_in(again)

        self.assertEqual(_status(again), "rejected")
        # A rejection, not a ban: the account itself is not shut out.
        self.assertFalse(_consent(again).crushlu_banned)
        self.assertEqual(
            onboarding.get_current_step(CrushProfile.objects.get(user=again)),
            onboarding.STEP_REJECTED,
        )

    def test_an_email_address_somebody_only_typed_is_not_looked_up(self):
        """Or anybody could learn who was rejected by typing their address."""
        self._delete_whole_account()

        typed = _make_user("rejected@example.com", verified_email=False)
        _sign_in(typed)
        self.assertEqual(_status(typed), "incomplete")

        # The moment the address is proven, it counts.
        address = EmailAddress.objects.get(user=typed)
        address.verified = True
        address.save(update_fields=["verified"])
        email_confirmed.send(
            sender=EmailAddress, request=_crush_request(), email_address=address
        )
        self.assertEqual(_status(typed), "rejected")

    def test_the_same_phone_number_is_rejected_again(self):
        self._delete_whole_account()

        again = _make_user("other-address@example.com")
        _sign_in(again)
        self.assertEqual(_status(again), "incomplete")

        self.client.force_login(again)
        PhoneOTP.issue(
            user=again,
            phone_number=PHONE,
            code="654321",
            channel=PhoneOTP.Channel.WHATSAPP,
            ttl_minutes=3,
        )
        response = self.client.post(
            "/api/phone/whatsapp/verify/",
            data=json.dumps({"code": "654321"}),
            content_type="application/json",
            HTTP_HOST=HOST,
        )
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["phone_verified"])
        self.assertEqual(_status(again), "rejected")

    def test_a_number_somebody_only_typed_is_not_looked_up(self):
        self._delete_whole_account()
        again = _make_user("typed-number@example.com")
        _make_profile(again, "incomplete", phone_number=PHONE, phone_verified=False)
        _sign_in(again)
        self.assertEqual(_status(again), "incomplete")

    def test_the_same_luxid_is_rejected_again_instead_of_verified(self):
        """The scenario of the finding: LuxID verified the new profile."""
        self._delete_whole_account()

        again = _make_user("brand-new@example.com")
        profile = _make_profile(again, "pending")
        SocialAccount.objects.create(user=again, provider="luxid", uid=LUXID_UID)
        crush_signals._thread_local.is_crush_luxid_login = True
        sociallogin = MagicMock()
        sociallogin.user = again
        sociallogin.account.provider = "luxid"
        sociallogin.email_addresses = []
        with patch("crush_lu.notification_service.notify_profile_approved") as told:
            social_account_added.send(
                sender=SocialAccount, request=_crush_request(), sociallogin=sociallogin
            )

        profile.refresh_from_db()
        self.assertEqual(profile.verification_status, "rejected")
        self.assertFalse(profile.is_approved)
        told.assert_not_called()

    def test_no_path_verifies_them_except_the_door_and_crush_admin(self):
        self._delete_whole_account()
        again = _make_user("rejected@example.com")
        profile = _make_profile(again, "pending")

        for method, claim_from in (
            ("luxid", ("pending",)),
            ("coach_call", ("incomplete", "pending")),
        ):
            # As if nothing had recognised them yet (an address proven some
            # way no hook sees): the claim itself is the net.
            CrushProfile.objects.filter(pk=profile.pk).update(
                verification_status="pending"
            )
            self.assertFalse(
                claim_profile_verification(
                    profile,
                    method=method,
                    approved_at=timezone.now(),
                    claim_from=claim_from,
                ),
                method,
            )
            self.assertEqual(_status(again), "rejected", method)
            self.assertEqual(profile.verification_status, "rejected", method)

    def test_a_coach_at_the_door_lifts_it_for_good(self):
        from crush_lu.views_checkin import MANUAL_VERIFY_CLAIM_FROM

        self._delete_whole_account()
        again = _make_user("rejected@example.com")
        _sign_in(again)
        profile = CrushProfile.objects.get(user=again)
        self.assertEqual(profile.verification_status, "rejected")

        self.assertTrue(
            claim_profile_verification(
                profile,
                method="coach_event",
                approved_at=timezone.now(),
                claim_from=MANUAL_VERIFY_CLAIM_FROM,
            )
        )
        self.assertEqual(_status(again), "verified")
        # Every fingerprint of the person is gone, not only the address that
        # matched: the number they confirm next week must not undo the coach.
        self.assertFalse(ReturnBlock.objects.exists())
        profile.phone_number = PHONE
        profile.phone_verified = True
        profile.save()
        self.assertEqual(return_blocks.enforce(again), return_blocks.NOTHING)
        self.assertEqual(_status(again), "verified")

    def test_the_door_verifies_a_returner_nothing_had_recognised_yet(self):
        """The coach's check is the overruling: it is not wiped a moment before."""
        from crush_lu.views_checkin import MANUAL_VERIFY_CLAIM_FROM

        self._delete_whole_account()
        again = _make_user("rejected@example.com")
        profile = _make_profile(again, "pending")
        CrushProfile.objects.filter(pk=profile.pk).update(verification_status="pending")

        self.assertTrue(
            claim_profile_verification(
                profile,
                method="coach_event",
                approved_at=timezone.now(),
                claim_from=MANUAL_VERIFY_CLAIM_FROM,
            )
        )
        self.assertEqual(_status(again), "verified")
        self.assertFalse(ReturnBlock.objects.exists())

    def test_an_administrator_lifts_it_for_good(self):
        from crush_lu.admin.profiles import _admin_approve_profile

        self._delete_whole_account()
        again = _make_user("rejected@example.com")
        _sign_in(again)
        profile = CrushProfile.objects.get(user=again)

        self.assertTrue(_admin_approve_profile(profile, timezone.now()))
        self.assertEqual(_status(again), "verified")
        self.assertFalse(ReturnBlock.objects.exists())

    def test_an_administrator_sending_them_back_to_the_start_lifts_it_too(self):
        from crush_lu.admin.profiles import _admin_revoke_profile

        self._delete_whole_account()
        again = _make_user("rejected@example.com")
        _sign_in(again)
        profile = CrushProfile.objects.get(user=again)

        self.assertTrue(_admin_revoke_profile(profile, "incomplete"))
        self.assertFalse(ReturnBlock.objects.exists())
        # Or their next sign-in would quietly reject them again.
        _sign_in(again)
        self.assertEqual(_status(again), "incomplete")

    def test_a_profile_somebody_verified_since_is_never_taken_down_by_a_match(self):
        self._delete_whole_account()
        again = _make_user("rejected@example.com", verified_email=False)
        _make_profile(again, "verified")
        EmailAddress.objects.filter(user=again).update(verified=True)

        with self.assertLogs(
            "crush_lu.services.return_blocks", level="WARNING"
        ) as logs:
            outcome = return_blocks.enforce(again)

        self.assertTrue(outcome.rejected)
        self.assertEqual(_status(again), "verified")
        self.assertIn("left verified", "\n".join(logs.output))

    def test_a_member_verified_since_is_not_told_that_a_fingerprint_is_kept(self):
        """The rejection was never put back on them, so their own deletion
        records nothing, and the deletion pages must not say that it does."""
        self._delete_whole_account()
        again = _make_user("rejected@example.com")
        _make_profile(again, "verified")
        on_record = set(ReturnBlock.objects.values_list("pk", flat=True))

        self.assertFalse(return_blocks.keeps_fingerprint(again))
        self.client.force_login(again)
        for path in (DELETE_PROFILE, DATA_PAGE):
            html = self.client.get(path, HTTP_HOST=HOST).content.decode()
            self.assertNotIn("data-keeps-fingerprint", html, path)

        with no_storage:
            delete_crushlu_profile_only(again)
        self.assertEqual(
            set(ReturnBlock.objects.values_list("pk", flat=True)), on_record
        )
        self.assertEqual(_consent(again).crushlu_ban_reason, "user_deletion")

    def test_deleting_only_the_profile_does_not_clear_it_either(self):
        self.client.force_login(self.old)
        with no_storage:
            response = self.client.post(
                DELETE_PROFILE, {"confirm_email": self.old.email}, HTTP_HOST=HOST
            )
        self.assertEqual(response.status_code, 302)
        # They left: not a ban, and they may come back...
        self.assertEqual(_consent(self.old).crushlu_ban_reason, "user_deletion")
        html = self.client.get(BANNED_PAGE, HTTP_HOST=HOST).content.decode()
        self.assertIn('data-account-state="left"', html)
        # ...but they read, before pressing the button, what it will not do.
        self.assertIn("data-rejection-on-record", html)

        self.client.post(REJOIN, AGREED, HTTP_HOST=HOST)
        self.assertFalse(_consent(self.old).crushlu_banned)
        self.assertEqual(_status(self.old), "rejected")

        response = self.client.get("/en/onboarding/", HTTP_HOST=HOST)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/profile/rejected/", response["Location"])
        # And that page does not greet them with "you start again".
        html = self.client.get(response["Location"], HTTP_HOST=HOST).content.decode()
        self.assertNotIn("you start again with a new one", html)

    def test_deleting_again_carries_the_decision_to_what_they_proved_since(self):
        self._delete_whole_account()
        second = _make_user("rejected@example.com")
        _sign_in(second)
        self.assertEqual(_status(second), "rejected")
        # They add an address the first account never had, then delete again.
        EmailAddress.objects.create(
            user=second, email="second-address@example.com", verified=True
        )
        with no_storage:
            delete_full_account(second)

        self.assertEqual(
            len(set(ReturnBlock.objects.values_list("group", flat=True))), 1
        )
        third = _make_user("second-address@example.com")
        _sign_in(third)
        self.assertEqual(_status(third), "rejected")

    def test_a_member_nobody_rejected_or_banned_leaves_nothing_behind(self):
        fine = _make_user("fine@example.com")
        _make_profile(
            fine, "verified", phone_number="+352621555002", phone_verified=True
        )
        with no_storage:
            delete_full_account(fine)
        self.assertFalse(ReturnBlock.objects.exists())

        again = _make_user("fine@example.com")
        _sign_in(again)
        self.assertEqual(_status(again), "incomplete")
        self.assertFalse(_consent(again).crushlu_banned)

    def test_a_lookup_failure_never_breaks_a_sign_in(self):
        again = _make_user("anybody@example.com")
        with patch.object(
            return_blocks, "enforce", side_effect=RuntimeError("database away")
        ):
            with self.assertLogs("crush_lu.services.return_blocks", level="ERROR"):
                _sign_in(again)
        self.assertEqual(_status(again), "incomplete")

    def test_a_lookup_failure_inside_a_transaction_leaves_it_usable(self):
        from django.db import connection, transaction

        again = _make_user("anybody@example.com")

        def lookup_on_a_missing_table(*_args, **_kwargs):
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1 FROM crush_lu_no_such_table")

        with patch.object(
            return_blocks, "enforce", side_effect=lookup_on_a_missing_table
        ):
            with self.assertLogs("crush_lu.services.return_blocks", level="ERROR"):
                with transaction.atomic():
                    return_blocks.enforce_quietly(again)
                    # The caller's next query still runs.
                    self.assertTrue(User.objects.filter(pk=again.pk).exists())


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class BanSurvivesDeletionTests(TestCase):
    """Banned by the team, erased (only the Facebook callback can do that for
    a banned member: their login is off), signed up again."""

    def setUp(self):
        cache.clear()
        self.old = _make_user("banned@example.com")
        _make_profile(self.old, "verified", phone_number=PHONE, phone_verified=True)
        _staff_ban(self.old)
        with no_storage:
            delete_full_account(self.old)
        self.old.refresh_from_db()

    def test_the_erased_shell_keeps_a_staff_reason(self):
        consent = _consent(self.old)
        self.assertTrue(consent.crushlu_banned)
        self.assertEqual(consent.crushlu_ban_reason, "admin_action")
        self.assertEqual(
            set(ReturnBlock.objects.values_list("block", flat=True)), {"banned"}
        )

    def test_the_same_verified_email_is_banned_again_at_sign_in(self):
        again = _make_user("banned@example.com")
        _sign_in(again)

        consent = _consent(again)
        self.assertTrue(consent.crushlu_banned)
        self.assertEqual(consent.crushlu_ban_reason, "returned_after_ban")
        self.assertIsNotNone(consent.crushlu_ban_date)
        self.assertFalse(consent.crushlu_consent_given)
        # The login stays on: the page is where they read why, and appeal.
        again.refresh_from_db()
        self.assertTrue(again.is_active)

        self.client.force_login(again)
        response = self.client.get("/en/dashboard/", HTTP_HOST=HOST)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/account/banned/", response["Location"])
        html = self.client.get(BANNED_PAGE, HTTP_HOST=HOST).content.decode()
        self.assertIn('data-account-state="suspended"', html)
        self.assertIn("suspended an earlier account", html)
        self.assertNotIn(f'action="{REJOIN}"', html)
        # They can see and erase their own data without writing to anybody.
        self.assertIn("data-manage-data", html)
        self.assertEqual(self.client.get(DATA_PAGE, HTTP_HOST=HOST).status_code, 200)
        # And the button for members who left does nothing for them.
        self.client.post(REJOIN, AGREED, HTTP_HOST=HOST)
        self.assertTrue(_consent(again).crushlu_banned)

    def test_a_banned_returner_is_never_verified(self):
        again = _make_user("banned@example.com")
        profile = _make_profile(again, "pending")
        UserDataConsent.objects.filter(user=again).update(crushlu_banned=False)

        with self.assertLogs("crush_lu.services.profile_verification", "WARNING"):
            claimed = claim_profile_verification(
                profile,
                method="admin",
                approved_at=timezone.now(),
                claim_from=("incomplete", "pending", "rejected"),
            )
        self.assertFalse(claimed)
        self.assertEqual(_status(again), "pending")
        self.assertTrue(_consent(again).crushlu_banned)

    def test_unbanning_lifts_it_for_good(self):
        again = _make_user("banned@example.com")
        _sign_in(again)
        self.assertTrue(_consent(again).crushlu_banned)

        self.assertEqual(return_blocks.unban(again), "unbanned")

        consent = _consent(again)
        self.assertFalse(consent.crushlu_banned)
        self.assertFalse(consent.crushlu_ban_reason)
        self.assertFalse(ReturnBlock.objects.exists())
        # The number of the banned account, proven a week later, changes nothing.
        CrushProfile.objects.filter(user=again).update(
            phone_number=PHONE, phone_verified=True
        )
        _sign_in(again)
        self.assertFalse(_consent(again).crushlu_banned)

    def test_deleting_again_does_not_shed_the_ban(self):
        again = _make_user("banned@example.com")
        _sign_in(again)
        EmailAddress.objects.create(
            user=again, email="new-address@example.com", verified=True
        )
        with no_storage:
            delete_full_account(again)

        third = _make_user("new-address@example.com")
        _sign_in(third)
        self.assertEqual(_consent(third).crushlu_ban_reason, "returned_after_ban")

    def test_a_returner_who_deletes_only_the_profile_can_still_delete_the_rest(self):
        again = _make_user("banned@example.com")
        _sign_in(again)
        self.assertEqual(_consent(again).crushlu_ban_reason, "returned_after_ban")

        with no_storage:
            delete_crushlu_profile_only(again)

        # Still the team's decision, never "left": no way back by a button.
        consent = _consent(again)
        self.assertTrue(consent.crushlu_banned)
        self.assertEqual(consent.crushlu_ban_reason, "returned_after_ban")
        again.refresh_from_db()
        self.assertTrue(again.is_active)
        self.client.force_login(again)
        html = self.client.get(BANNED_PAGE, HTTP_HOST=HOST).content.decode()
        self.assertIn('data-account-state="suspended"', html)
        self.assertNotIn(f'action="{REJOIN}"', html)
        # And the login account is still theirs to erase.
        self.assertIn("data-manage-data", html)
        self.assertEqual(self.client.get(DATA_PAGE, HTTP_HOST=HOST).status_code, 200)

    def test_a_match_never_shuts_out_somebody_on_the_team(self):
        from crush_lu.models import CrushCoach

        coach_user = _make_user("coach@example.com")
        CrushCoach.objects.create(user=coach_user, is_active=True)
        profile = _make_profile(
            coach_user, "pending", phone_number=PHONE, phone_verified=True
        )

        # A coach whose new number once belonged to the banned member.
        with self.assertLogs("crush_lu.services.return_blocks", "WARNING"):
            _sign_in(coach_user)
        self.assertFalse(_consent(coach_user).crushlu_banned)
        # And the team may verify them like anybody else.
        self.assertTrue(
            claim_profile_verification(
                profile, method="admin", approved_at=timezone.now()
            )
        )
        self.assertEqual(_status(coach_user), "verified")
        self.assertFalse(_consent(coach_user).crushlu_banned)
        # What is on record stays, for the day the number changes hands again.
        self.assertTrue(ReturnBlock.objects.exists())

    def test_a_coach_who_only_matches_has_left_after_deleting_their_profile(self):
        """Nothing was applied to them while they were there, so deleting
        their own dating profile must not apply it either."""
        from crush_lu.models import CrushCoach

        coach_user = _make_user("coach@example.com")
        CrushCoach.objects.create(user=coach_user, is_active=True)
        _make_profile(coach_user, "verified", phone_number=PHONE, phone_verified=True)
        on_record = set(ReturnBlock.objects.values_list("pk", flat=True))

        # The deletion pages do not tell a coach that the team suspended them.
        self.assertFalse(return_blocks.keeps_fingerprint(coach_user))
        self.client.force_login(coach_user)
        for path in (DELETE_PROFILE, DATA_PAGE):
            html = self.client.get(path, HTTP_HOST=HOST).content.decode()
            self.assertNotIn("data-keeps-fingerprint", html, path)

        with no_storage:
            delete_crushlu_profile_only(coach_user)

        # They left: no ban, and none of their own identifiers was added to
        # the banned member's.
        self.assertEqual(_consent(coach_user).crushlu_ban_reason, "user_deletion")
        self.assertEqual(
            set(ReturnBlock.objects.values_list("pk", flat=True)), on_record
        )
        html = self.client.get(BANNED_PAGE, HTTP_HOST=HOST).content.decode()
        self.assertIn('data-account-state="left"', html)
        self.client.post(REJOIN, AGREED, HTTP_HOST=HOST)
        self.assertFalse(_consent(coach_user).crushlu_banned)

    def test_a_ban_of_somebody_on_the_team_is_kept_like_any_other(self):
        """The exemption is for a match, not for the team's own decision."""
        from crush_lu.models import CrushCoach

        coach_user = _make_user("banned-coach@example.com")
        CrushCoach.objects.create(user=coach_user, is_active=True)
        _make_profile(coach_user, "verified")
        _staff_ban(coach_user)
        self.assertTrue(return_blocks.keeps_fingerprint(coach_user))
        with no_storage:
            delete_full_account(coach_user)

        self.assertEqual(_consent(coach_user).crushlu_ban_reason, "admin_action")
        again = _make_user("banned-coach@example.com")
        _sign_in(again)
        self.assertEqual(_consent(again).crushlu_ban_reason, "returned_after_ban")

    def test_a_ban_recognised_on_an_account_that_had_left_replaces_left(self):
        left = _make_user("banned@example.com")
        UserDataConsent.objects.filter(user=left).update(
            crushlu_banned=True,
            crushlu_ban_reason="user_deletion",
            crushlu_consent_given=False,
        )
        self.client.force_login(left)
        response = self.client.post(REJOIN, AGREED, HTTP_HOST=HOST)
        self.assertIn("/account/banned/", response["Location"])
        consent = _consent(left)
        self.assertTrue(consent.crushlu_banned)
        self.assertEqual(consent.crushlu_ban_reason, "returned_after_ban")
        self.assertFalse(consent.crushlu_consent_given)


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class AccountRowDeletedByAnAdministratorTests(TestCase):
    """A banned member cannot log in, so they ask by email to be erased and
    an administrator deletes the account in crush-admin. Same trace."""

    def setUp(self):
        cache.clear()

    def test_a_ban_outlives_the_account_row(self):
        old = _make_user("banned@example.com")
        _make_profile(old, "verified", phone_number=PHONE, phone_verified=True)
        _staff_ban(old)

        old.delete()

        rows = set(ReturnBlock.objects.values_list("block", "identifier"))
        # Not the account: its row is gone and its number never comes back.
        self.assertEqual(rows, {("banned", "email"), ("banned", "phone")})
        again = _make_user("banned@example.com")
        _sign_in(again)
        self.assertEqual(_consent(again).crushlu_ban_reason, "returned_after_ban")

    def test_a_rejection_outlives_the_account_row(self):
        old = _make_user("rejected@example.com")
        _make_profile(old, "rejected")

        old.delete()

        again = _make_user("rejected@example.com")
        _sign_in(again)
        self.assertEqual(_status(again), "rejected")

    def test_a_decision_kept_by_an_earlier_profile_deletion_travels_on(self):
        old = _make_user("rejected@example.com")
        _make_profile(old, "rejected")
        with no_storage:
            delete_crushlu_profile_only(old)
        ReturnBlock.objects.filter(identifier="email").delete()

        # Only the fingerprint of the account is left, and the row goes now.
        User.objects.get(pk=old.pk).delete()

        again = _make_user("rejected@example.com")
        _sign_in(again)
        self.assertEqual(_status(again), "rejected")

    def test_an_ordinary_account_leaves_nothing(self):
        user = _make_user("anybody@example.com")
        _make_profile(user, "verified", phone_number=PHONE, phone_verified=True)
        user.delete()
        self.assertFalse(ReturnBlock.objects.exists())

    def test_a_banned_account_that_proved_nothing_leaves_nothing(self):
        bot = _make_user("bot@example.com", verified_email=False)
        _staff_ban(bot)
        bot.delete()
        self.assertFalse(ReturnBlock.objects.exists())

    def test_a_failure_to_record_never_stops_the_deletion(self):
        old = _make_user("banned@example.com")
        _staff_ban(old)
        with patch.object(
            return_blocks, "record_for_deletion", side_effect=RuntimeError("away")
        ):
            with self.assertLogs("crush_lu.services.return_blocks", level="ERROR"):
                old.delete()
        self.assertFalse(User.objects.filter(email="banned@example.com").exists())


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class StaffActionsTests(TestCase):
    """Ban and unban from crush-admin (finding L18)."""

    def setUp(self):
        cache.clear()
        self.user = _make_user("member@example.com")
        _make_profile(self.user, "verified")
        self.admin_user = User.objects.create_superuser(
            "boss", "boss@example.com", "pw-123456"
        )
        self.coach_user = User.objects.create_user(
            "staffer", "staffer@example.com", "pw-123456", is_staff=True
        )

    def _admin_request(self, user=None):
        request = RequestFactory().post("/crush-admin/", HTTP_HOST=HOST)
        request.user = user or self.admin_user
        request.session = SessionStore()
        request._messages = FallbackStorage(request)
        return request

    def _messages(self, request):
        return [str(message) for message in request._messages]

    def test_a_ban_switches_the_login_off_and_an_unban_back_on(self):
        _staff_ban(self.user)
        consent = _consent(self.user)
        self.assertEqual(consent.crushlu_ban_reason, "admin_action")
        self.assertFalse(consent.crushlu_consent_given)
        self.assertFalse(self.user.is_active)
        # Banning twice changes nothing.
        self.assertFalse(return_blocks.ban(self.user))

        self.assertEqual(return_blocks.unban(self.user), "unbanned")
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)
        self.assertFalse(_consent(self.user).crushlu_banned)
        self.assertEqual(return_blocks.unban(self.user), "not_banned")

    @no_storage
    def test_a_member_who_left_can_be_banned_for_real(self, _s):
        """They can come back on their own now, so "already banned" was wrong."""
        delete_crushlu_profile_only(self.user)
        self.assertEqual(_consent(self.user).crushlu_ban_reason, "user_deletion")

        self.assertTrue(return_blocks.ban(self.user))

        self.user.refresh_from_db()
        self.assertFalse(self.user.is_active)
        self.assertEqual(_consent(self.user).crushlu_ban_reason, "admin_action")
        self.client.force_login(self.user)
        self.client.post(REJOIN, AGREED, HTTP_HOST=HOST)
        self.assertTrue(_consent(self.user).crushlu_banned)

    @no_storage
    def test_unban_lets_a_member_who_left_back_in(self, _s):
        delete_crushlu_profile_only(self.user)
        self.assertEqual(return_blocks.unban(self.user), "unbanned")
        self.assertFalse(_consent(self.user).crushlu_banned)

    @no_storage
    def test_unban_never_revives_an_erased_account(self, _s):
        delete_full_account(self.user)
        self.user.refresh_from_db()
        self.assertTrue(_consent(self.user).crushlu_banned)

        self.assertEqual(return_blocks.unban(self.user), "erased")

        self.user.refresh_from_db()
        self.assertFalse(self.user.is_active)
        self.assertTrue(_consent(self.user).crushlu_banned)

    def test_unban_leaves_an_unfinished_deletion_alone(self):
        UserDataConsent.objects.filter(user=self.user).update(
            crushlu_banned=True, crushlu_ban_reason="deletion_in_progress"
        )
        self.assertEqual(return_blocks.unban(self.user), "deleting")
        self.assertTrue(_consent(self.user).crushlu_banned)

    @no_storage
    def test_both_admin_actions_report_what_they_skipped(self, _s):
        from crush_lu.admin import crush_admin_site

        erased = _make_user("erased@example.com")
        delete_full_account(erased)
        _staff_ban(self.user)

        user_admin = crush_admin_site._registry[User]
        request = self._admin_request()
        unban = dict(user_admin.get_actions(request))["unban_users"][0]
        unban(
            user_admin, request, User.objects.filter(pk__in=[self.user.pk, erased.pk])
        )
        told = "\n".join(self._messages(request))
        self.assertIn("1 user(s) unbanned.", told)
        self.assertIn("Skipped 1 deleted account(s)", told)
        self.assertFalse(_consent(self.user).crushlu_banned)
        erased.refresh_from_db()
        self.assertFalse(erased.is_active)

        profile_admin = crush_admin_site._registry[CrushProfile]
        request = self._admin_request()
        profiles = CrushProfile.objects.filter(user=self.user)
        profile_admin.ban_users(request, profiles)
        self.assertEqual(_consent(self.user).crushlu_ban_reason, "admin_action")
        request = self._admin_request()
        profile_admin.unban_users(request, profiles)
        self.assertIn("1 user(s) unbanned.", "\n".join(self._messages(request)))
        self.assertFalse(_consent(self.user).crushlu_banned)
        request = self._admin_request()
        profile_admin.unban_users(request, profiles)
        self.assertIn("No users to unban", "\n".join(self._messages(request)))

    @no_storage
    def test_admin_tells_a_ban_from_a_member_who_left(self, _s):
        self.assertEqual(return_blocks.admin_summary(_consent(self.user))[0], "")
        delete_crushlu_profile_only(self.user)
        state, text = return_blocks.admin_summary(_consent(self.user))
        self.assertEqual(state, "left")
        self.assertIn("Left Crush.lu", text)
        self.assertNotIn("BANNED", text)

        return_blocks.ban(self.user)
        state, text = return_blocks.admin_summary(_consent(self.user))
        self.assertEqual(state, "banned")
        self.assertIn("BANNED", text)

    def test_the_admin_form_moving_a_profile_out_of_rejected_lifts_it(self):
        from crush_lu.admin import crush_admin_site

        rejected = _make_user("form@example.com")
        _make_profile(rejected, "rejected")
        with no_storage:
            delete_full_account(rejected)
        again = _make_user("form@example.com")
        _sign_in(again)
        profile = CrushProfile.objects.get(user=again)
        self.assertEqual(profile.verification_status, "rejected")

        profile_admin = crush_admin_site._registry[CrushProfile]
        profile.verification_status = "pending"
        form = MagicMock()
        form.changed_data = ["verification_status"]
        profile_admin.save_model(self._admin_request(), profile, form, change=True)

        self.assertEqual(_status(again), "pending")
        self.assertFalse(ReturnBlock.objects.exists())
        _sign_in(again)
        self.assertEqual(_status(again), "pending")


class FingerprintListAndRetentionTests(TestCase):
    def setUp(self):
        self.rejected = _make_user("listed@example.com")
        _make_profile(
            self.rejected, "rejected", phone_number=PHONE, phone_verified=True
        )
        with no_storage:
            delete_full_account(self.rejected)
        self.superuser = User.objects.create_superuser(
            "boss", "boss@example.com", "pw-123456"
        )
        self.staff = User.objects.create_user(
            "staffer", "staffer@example.com", "pw-123456", is_staff=True
        )

    def _request(self, user):
        request = RequestFactory().get("/crush-admin/crush_lu/returnblock/")
        request.user = user
        request.session = SessionStore()
        request._messages = FallbackStorage(request)
        return request

    def _admin(self):
        from crush_lu.admin import crush_admin_site

        return crush_admin_site._registry[ReturnBlock]

    def test_the_list_is_for_superusers_and_read_only(self):
        model_admin = self._admin()
        boss, staffer = self._request(self.superuser), self._request(self.staff)
        self.assertTrue(model_admin.has_view_permission(boss))
        self.assertTrue(model_admin.has_module_permission(boss))
        self.assertFalse(model_admin.has_view_permission(staffer))
        self.assertFalse(model_admin.has_module_permission(staffer))
        for request in (boss, staffer):
            self.assertFalse(model_admin.has_add_permission(request))
            self.assertFalse(model_admin.has_change_permission(request))
            self.assertFalse(model_admin.has_delete_permission(request))

    def test_somebody_is_found_by_a_complete_identifier_only(self):
        model_admin = self._admin()
        request = self._request(self.superuser)
        everything = ReturnBlock.objects.all()

        def found(term):
            rows, _distinct = model_admin.get_search_results(request, everything, term)
            return sorted(rows.values_list("identifier", flat=True))

        self.assertEqual(found("listed@example.com"), ["email"])
        self.assertEqual(found("  Listed@Example.com "), ["email"])
        self.assertEqual(found(PHONE), ["phone"])
        self.assertEqual(found("00352 621 555 001"), ["phone"])
        self.assertEqual(found("listed"), [])
        self.assertEqual(found("example.com"), [])
        self.assertEqual(len(found("")), ReturnBlock.objects.count())

    def test_the_action_lifts_the_whole_person(self):
        other = _make_user("someone-else@example.com")
        _make_profile(other, "rejected")
        with no_storage:
            delete_full_account(other)
        model_admin = self._admin()
        request = self._request(self.superuser)

        one_row = ReturnBlock.objects.filter(pk=return_blocks.lookup(PHONE).get().pk)
        model_admin.lift_for_person(request, one_row)

        self.assertFalse(return_blocks.lookup("listed@example.com").exists())
        self.assertFalse(return_blocks.lookup(PHONE).exists())
        # Somebody else's rows stay.
        self.assertTrue(return_blocks.lookup("someone-else@example.com").exists())

    def test_fingerprints_are_dropped_after_the_retention_window(self):
        total = ReturnBlock.objects.count()
        self.assertGreater(total, 0)
        ReturnBlock.objects.filter(identifier="email").update(
            created_at=timezone.now() - timedelta(days=1096)
        )

        out = StringIO()
        call_command("gdpr_retention_cleanup", stdout=out)
        self.assertEqual(ReturnBlock.objects.count(), total)
        self.assertIn("ReturnBlock older than 1095d: 1 row(s)", out.getvalue())

        call_command("gdpr_retention_cleanup", "--apply", stdout=StringIO())
        self.assertEqual(ReturnBlock.objects.count(), total - 1)
        self.assertFalse(ReturnBlock.objects.filter(identifier="email").exists())

        # After the window the address is free again.
        again = _make_user("listed@example.com")
        _make_profile(again, "incomplete")
        self.assertEqual(return_blocks.enforce(again), return_blocks.NOTHING)

    def test_a_negative_window_is_refused(self):
        with self.assertRaises(CommandError):
            call_command(
                "gdpr_retention_cleanup", "--return-block-days", "-1", stdout=StringIO()
            )

    def test_without_a_dedicated_key_a_fallback_secret_still_matches(self):
        with override_settings(ERASURE_DIGEST_KEY="", SECRET_KEY="a" * 50):
            member = _make_user("fallback@example.com")
            _make_profile(member, "rejected")
            with no_storage:
                delete_full_account(member)

        with override_settings(
            ERASURE_DIGEST_KEY="", SECRET_KEY="b" * 50, SECRET_KEY_FALLBACKS=["a" * 50]
        ):
            self.assertTrue(return_blocks.lookup("fallback@example.com").exists())
        # Which is why production has the dedicated key: once the old secret
        # is dropped from the fallbacks, nothing can rebuild the fingerprint.
        with override_settings(
            ERASURE_DIGEST_KEY="", SECRET_KEY="b" * 50, SECRET_KEY_FALLBACKS=[]
        ):
            self.assertFalse(return_blocks.lookup("fallback@example.com").exists())

    def test_the_dedicated_key_survives_a_secret_key_rotation(self):
        with override_settings(
            ERASURE_DIGEST_KEY="dedicated-stable-key", SECRET_KEY="a" * 50
        ):
            member = _make_user("dedicated@example.com")
            _make_profile(member, "rejected")
            with no_storage:
                delete_full_account(member)

        # SECRET_KEY rotated and the fallback already dropped.
        with override_settings(
            ERASURE_DIGEST_KEY="dedicated-stable-key",
            SECRET_KEY="b" * 50,
            SECRET_KEY_FALLBACKS=[],
        ):
            self.assertTrue(return_blocks.lookup("dedicated@example.com").exists())
            again = _make_user("dedicated@example.com")
            _make_profile(again, "pending")
            self.assertEqual(_status(again), "rejected")

    def test_the_digest_is_not_the_one_kept_for_erased_phone_numbers(self):
        from hub.models import ErasedPhoneNumber

        ours = set(ReturnBlock.objects.values_list("digest", flat=True))
        theirs = set(ErasedPhoneNumber.objects.values_list("digest", flat=True))
        self.assertTrue(theirs)
        self.assertFalse(ours & theirs)


class RejectedProfilesGoStraightToTheirPageTests(TestCase):
    def test_a_rejection_on_a_blank_profile_is_not_hidden_behind_the_first_steps(self):
        user = _make_user("blank@example.com")
        profile = _make_profile(user, "incomplete")
        self.assertIsNone(profile.welcome_seen_at)
        self.assertEqual(onboarding.get_current_step(profile), 1)

        self.assertTrue(
            transition_unverified_profile(profile, target_status="rejected")
        )
        self.assertEqual(onboarding.get_current_step(profile), onboarding.STEP_REJECTED)


class TextsTests(TestCase):
    """What members read about it, in all three languages."""

    NEW_STRINGS = (
        "You left Crush.lu",
        "Your deletion is not finished",
        "You deleted your Crush.lu profile. Your profile, your photos and your "
        "event history are gone. Your login account still exists.",
        "Want to come back?",
        "You are welcome back at any time. You start again with a new profile, "
        "and it has to be verified again.",
        "Our team did not approve your earlier profile. That decision still "
        "applies if you come back.",
        "Come back to Crush.lu",
        "Delete my login account too",
        "Part of your Crush.lu data could not be deleted yet. Until the deletion "
        "is complete, this account cannot be used for anything else.",
        "Finish the deletion",
        "Download or delete my data",
        "Our team suspended an earlier account that used the same email "
        "address, phone number or LuxID. That decision also applies to this "
        "account.",
        "Welcome back! Your earlier profile was deleted, so you start again "
        "with a new one.",
        "Your Crush.lu profile and its data have been permanently deleted.",
        "Does not ban you: you can come back later and start again with a new, "
        "unverified profile",
        "Are you absolutely sure? Your profile and its data cannot be restored.",
        "Are you sure? Your profile and its data cannot be restored.",
        "Warning: This cannot be undone.",
        "You can come back later, and start again with a new, unverified profile.",
        "Our team suspended your account or did not approve your profile. That "
        "decision stays in place after the deletion: we keep a coded "
        "fingerprint of your verified email address, your verified phone "
        "number and your LuxID. Nobody can read them back from it. It only "
        "lets us recognise them if they are used to sign up again.",
        # Privacy policy
        "Decisions kept after a deletion: if our team suspended your account "
        "or did not approve your profile, and you then delete your profile or "
        "your account, we keep that decision together with a coded fingerprint "
        "(a keyed hash) of your account, of the email address and the phone "
        "number you had verified, and of your LuxID identifier. We cannot read "
        "them back from the fingerprint. It is only used to recognise them if "
        "they are used to sign up again, so that the decision still applies. "
        "Nothing of this kind is kept when a member simply leaves.",
        "Keeping a suspension or a profile refusal in force after a deletion",
        "Coded fingerprints of the account, verified email address, verified "
        "phone number and LuxID identifier",
        "Coded fingerprints kept after a suspended or refused member deletes",
        "3 years after the deletion",
        # Public "Data deletion" page
        "Decisions of Our Team:",
        "If our team suspended your account or did not approve your profile, we "
        "keep that decision for 3 years with a coded fingerprint of your "
        "account, your verified email address, your verified phone number and "
        "your LuxID identifier, so that it still applies if you sign up again",
        "Create a new account (you can use the same email address again)",
        "If our team had suspended your account or had not approved your "
        "profile, that decision still applies to a new account.",
    )

    def test_every_new_text_is_translated_into_french_and_german(self):
        for language in ("fr", "de"):
            catalogue = polib.pofile(
                str(
                    REPO_ROOT
                    / "crush_lu"
                    / "locale"
                    / language
                    / "LC_MESSAGES"
                    / "django.po"
                )
            )
            translated = {
                entry.msgid: entry.msgstr
                for entry in catalogue
                if not entry.obsolete and "fuzzy" not in entry.flags
            }
            for text in self.NEW_STRINGS:
                self.assertTrue(translated.get(text), f"{language}: {text}")
                self.assertNotEqual(translated[text], text, f"{language}: {text}")

    def test_the_privacy_policy_says_what_is_kept_and_for_how_long(self):
        policy = (
            REPO_ROOT / "crush_lu" / "templates" / "crush_lu" / "privacy_policy.html"
        ).read_text(encoding="utf-8")
        self.assertIn("coded fingerprint", policy)
        self.assertIn("3 years", policy)


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class PublicDataDeletionPageTests(TestCase):
    """The public page about deletion says the same as the product does."""

    def _page(self, language):
        response = self.client.get(f"/{language}/data-deletion/", HTTP_HOST=HOST)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_nobody_is_told_to_come_back_with_another_email_address(self):
        html = self._page("en")
        self.assertNotIn("with a new email address", html)
        self.assertIn("you can use the same email address again", html)

    def test_it_says_which_decisions_outlive_a_deletion(self):
        html = self._page("en")
        self.assertIn("Decisions of Our Team:", html)
        self.assertIn("we keep that decision for 3 years", html)
        self.assertIn("that decision still applies to a new account", html)

    def test_it_says_so_in_french_and_german(self):
        self.assertIn("vous pouvez réutiliser la même adresse e-mail", self._page("fr"))
        self.assertIn(
            "du kannst dieselbe E-Mail-Adresse wieder verwenden", self._page("de")
        )
