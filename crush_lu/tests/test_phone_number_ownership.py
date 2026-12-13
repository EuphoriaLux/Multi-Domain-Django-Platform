"""A phone number belongs to whoever proved it.

Verification review of 2026-12-13, finding M4. ``phone_number`` is unique
among non-empty values whether the number was ever verified or not, so a
number somebody typed and never proved locked its real owner out: the
WhatsApp code was refused before it was sent, the SMS code was sent and then
refused, LuxID's own number was silently dropped, and the wizard answered
"An error occurred".

The rule (``services.phone_ownership``): a verified number stays with its
member; a number somebody only typed goes to the member who proves it.
"""

import json
from unittest.mock import MagicMock, patch

from allauth.socialaccount.models import SocialAccount
from django.contrib.auth import get_user_model
from django.contrib.sites.models import Site
from django.core.cache import cache
from django.test import Client, TestCase, override_settings

from crush_lu import signals as crush_signals
from crush_lu.models import CrushProfile, PhoneOTP
from crush_lu.models.profiles import UserDataConsent
from crush_lu.services.phone_ownership import (
    other_holders,
    release_unproven_claims,
    verified_elsewhere,
)
from crush_lu.services.whatsapp import WhatsAppSendResult
from crush_lu.tests.test_luxid_auto_approve import _make_request

User = get_user_model()

CRUSH_LU_URL_SETTINGS = {"ROOT_URLCONF": "azureproject.urls_crush"}

PHONE = "+352621123456"
PHONE_SPACED = "+352 621 123 456"
IN_USE = "already associated with another account"


def _member(email, *, phone="", verified=False, **extra):
    user = User.objects.create_user(username=email, email=email, password="pw12345678")
    UserDataConsent.objects.update_or_create(
        user=user, defaults={"crushlu_consent_given": True}
    )
    profile = CrushProfile.objects.create(
        user=user, phone_number=phone, phone_verified=verified, **extra
    )
    return user, profile


class _Base(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Site.objects.get_or_create(
            id=1, defaults={"domain": "testserver", "name": "Test Server"}
        )

    def setUp(self):
        # Rate limits are counted per user id, and ids repeat across tests.
        cache.clear()
        self.user, self.profile = _member("owner@example.com")
        self.client = Client()
        self.client.force_login(self.user)

    def _post(self, url, body):
        return self.client.post(
            url, data=json.dumps(body), content_type="application/json"
        )


class OwnershipRuleTests(_Base):
    def test_holders_are_found_in_any_spelling(self):
        _user, typed = _member("typed@example.com", phone=PHONE_SPACED)
        _user, proven = _member("other@example.com", phone="+352691000111")
        self.assertEqual(other_holders(PHONE), [(typed.pk, False)])
        self.assertEqual(other_holders("00352621123456"), [(typed.pk, False)])
        self.assertEqual(other_holders(PHONE, exclude_pk=typed.pk), [])
        self.assertEqual(other_holders(""), [])
        self.assertNotIn(proven.pk, [pk for pk, _v in other_holders(PHONE)])

    def test_only_a_verified_holder_makes_a_number_taken(self):
        _member("typed@example.com", phone=PHONE)
        self.assertFalse(verified_elsewhere(PHONE))
        CrushProfile.objects.filter(phone_number=PHONE).update(phone_verified=True)
        self.assertTrue(verified_elsewhere(PHONE))

    def test_release_takes_the_number_off_unproven_holders_only(self):
        _user, typed = _member("typed@example.com", phone=PHONE_SPACED)
        _user, proven = _member("proven@example.com", phone="+352691000111")
        CrushProfile.objects.filter(pk=proven.pk).update(phone_verified=True)

        with self.assertLogs("crush_lu.services.phone_ownership", "WARNING") as logs:
            released = release_unproven_claims(PHONE, keep_pk=self.profile.pk)

        self.assertEqual(released, [typed.pk])
        typed.refresh_from_db()
        proven.refresh_from_db()
        self.assertEqual(typed.phone_number, "")
        self.assertEqual(proven.phone_number, "+352691000111")
        # Ids only: the number itself never reaches the log.
        self.assertIn(f"[{typed.pk}]", logs.output[0])
        self.assertNotIn("621", logs.output[0])

    def test_release_never_touches_a_verified_holder(self):
        _user, proven = _member("proven@example.com", phone=PHONE, verified=True)
        self.assertEqual(release_unproven_claims(PHONE, keep_pk=self.profile.pk), [])
        proven.refresh_from_db()
        self.assertEqual(proven.phone_number, PHONE)
        self.assertTrue(proven.phone_verified)


@override_settings(**CRUSH_LU_URL_SETTINGS)
@patch("crush_lu.views_phone_verification.get_firebase_uid_from_token", lambda _t: "u1")
@patch("crush_lu.views_phone_verification.get_phone_from_token", lambda _t: PHONE)
@patch("crush_lu.views_phone_verification.verify_firebase_id_token", lambda _t: {})
class SmsCodeTests(_Base):
    URL = "/api/phone/mark-verified/"

    def test_the_owner_gets_a_number_somebody_else_only_typed(self):
        """The case of the finding: it used to answer 409 after the SMS."""
        _user, typed = _member("typed@example.com", phone=PHONE)

        response = self._post(self.URL, {"idToken": "token"})

        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["phone_verified"])
        self.profile.refresh_from_db()
        typed.refresh_from_db()
        self.assertEqual(self.profile.phone_number, PHONE)
        self.assertTrue(self.profile.phone_verified)
        self.assertEqual(typed.phone_number, "")
        self.assertFalse(typed.phone_verified)

    def test_another_spelling_of_the_typed_number_is_released_too(self):
        _user, typed = _member("typed@example.com", phone=PHONE_SPACED)

        response = self._post(self.URL, {"idToken": "token"})

        self.assertEqual(response.status_code, 200, response.content)
        typed.refresh_from_db()
        self.assertEqual(typed.phone_number, "")

    def test_a_number_another_member_verified_is_refused(self):
        _user, proven = _member("proven@example.com", phone=PHONE, verified=True)

        response = self._post(self.URL, {"idToken": "token"})

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error_code"], "phone_already_in_use")
        self.profile.refresh_from_db()
        proven.refresh_from_db()
        self.assertEqual(self.profile.phone_number, "")
        self.assertFalse(self.profile.phone_verified)
        self.assertEqual(proven.phone_number, PHONE)

    def test_a_verified_number_in_another_spelling_is_refused_too(self):
        """The check used to compare strings, so this one slipped through."""
        _member("proven@example.com", phone=PHONE_SPACED, verified=True)

        response = self._post(self.URL, {"idToken": "token"})

        self.assertEqual(response.status_code, 409)
        self.profile.refresh_from_db()
        self.assertFalse(self.profile.phone_verified)

    def test_the_availability_check_agrees_with_the_verification(self):
        """It runs before the SMS is paid for, so it must say the same."""
        url = "/api/phone/check-available/"
        _user, typed = _member("typed@example.com", phone=PHONE)
        self.assertTrue(self._post(url, {"phone_number": PHONE}).json()["available"])

        CrushProfile.objects.filter(pk=typed.pk).update(phone_verified=True)
        answer = self._post(url, {"phone_number": PHONE_SPACED}).json()
        self.assertFalse(answer["available"])
        self.assertIn(IN_USE, answer["error"])


@override_settings(WHATSAPP_OTP_TTL_MINUTES=3, **CRUSH_LU_URL_SETTINGS)
class WhatsAppCodeTests(_Base):
    SEND = "/api/phone/whatsapp/send/"
    VERIFY = "/api/phone/whatsapp/verify/"

    @patch("crush_lu.services.whatsapp.is_configured", return_value=True)
    @patch("crush_lu.services.whatsapp.send_otp")
    def test_the_code_is_sent_and_the_number_moves_to_its_owner(self, send, _cfg):
        sent_codes = []

        def _deliver(recipient, code, language="en"):
            sent_codes.append(code)
            return WhatsAppSendResult(ok=True, wa_message_id="wamid.1")

        send.side_effect = _deliver
        _user, typed = _member("typed@example.com", phone=PHONE_SPACED)

        sent = self._post(self.SEND, {"phone_number": PHONE})
        self.assertEqual(sent.status_code, 200, sent.content)
        send.assert_called_once()
        # Sending proves nothing yet: the other profile keeps what it typed.
        typed.refresh_from_db()
        self.assertEqual(typed.phone_number, PHONE_SPACED)

        verified = self._post(self.VERIFY, {"code": sent_codes[0]})
        self.assertEqual(verified.status_code, 200, verified.content)
        self.profile.refresh_from_db()
        typed.refresh_from_db()
        self.assertEqual(self.profile.phone_number, PHONE)
        self.assertTrue(self.profile.phone_verified)
        self.assertEqual(typed.phone_number, "")

    def test_a_number_verified_meanwhile_by_somebody_else_stays_theirs(self):
        PhoneOTP.issue(
            user=self.user,
            phone_number=PHONE,
            code="123456",
            channel=PhoneOTP.Channel.WHATSAPP,
            ttl_minutes=3,
        )
        _user, proven = _member("proven@example.com", phone=PHONE, verified=True)

        response = self._post(self.VERIFY, {"code": "123456"})

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error_code"], "phone_already_in_use")
        proven.refresh_from_db()
        self.profile.refresh_from_db()
        self.assertEqual(proven.phone_number, PHONE)
        self.assertFalse(self.profile.phone_verified)


@override_settings(**CRUSH_LU_URL_SETTINGS)
class LuxIDNumberTests(_Base):
    """LuxID only releases verified numbers: it is proof like a code."""

    def setUp(self):
        super().setUp()
        crush_signals._thread_local.is_crush_luxid_login = False
        self.addCleanup(
            setattr, crush_signals._thread_local, "is_crush_luxid_login", False
        )

    def _login_with_luxid(self, phone):
        from allauth.socialaccount.signals import pre_social_login

        account = MagicMock()
        account.provider = "luxid"
        account.extra_data = {"phone_number": phone}
        sociallogin = MagicMock()
        sociallogin.user = self.user
        sociallogin.account = account
        sociallogin.token = MagicMock()
        sociallogin.token.token = "fake-token"
        pre_social_login.send(
            sender=SocialAccount, request=_make_request(), sociallogin=sociallogin
        )

    def test_luxid_s_number_is_stored_although_somebody_typed_it(self):
        """It used to be dropped without a word, for good."""
        _user, typed = _member("typed@example.com", phone=PHONE)

        self._login_with_luxid(PHONE)

        self.profile.refresh_from_db()
        typed.refresh_from_db()
        self.assertEqual(self.profile.phone_number, PHONE)
        self.assertTrue(self.profile.phone_verified)
        self.assertEqual(typed.phone_number, "")

    def test_a_number_another_member_verified_is_still_skipped(self):
        _user, proven = _member("proven@example.com", phone=PHONE_SPACED, verified=True)

        with self.assertLogs("crush_lu.signals", level="WARNING"):
            self._login_with_luxid(PHONE)

        self.profile.refresh_from_db()
        proven.refresh_from_db()
        self.assertEqual(self.profile.phone_number, "")
        self.assertFalse(self.profile.phone_verified)
        self.assertEqual(proven.phone_number, PHONE_SPACED)


@override_settings(**CRUSH_LU_URL_SETTINGS)
class WizardStepOneTests(_Base):
    """Typing proves nothing: it never takes a number, and it says why."""

    URL = "/api/profile/save-step1/"

    def _save(self, phone):
        return self._post(
            self.URL,
            {
                "phone_number": phone,
                "date_of_birth": "1990-05-04",
                "gender": "F",
                "location": "",
                "event_languages": ["en"],
            },
        )

    def test_a_number_another_account_holds_gets_a_clear_answer(self):
        """It used to be a bare "An error occurred" with status 500."""
        for verified in (True, False):
            with self.subTest(holder_verified=verified):
                _user, holder = _member(
                    f"holder-{verified}@example.com",
                    phone=PHONE if verified else "+352691222333",
                    verified=verified,
                )
                response = self._save(holder.phone_number)

                self.assertEqual(response.status_code, 400, response.content)
                body = response.json()
                self.assertIn(IN_USE, body["error"])
                self.assertIn(IN_USE, body["errors"]["phone_number"])
                self.assertEqual(body["error_code"], "phone_already_in_use")
                self.profile.refresh_from_db()
                holder.refresh_from_db()
                self.assertEqual(self.profile.phone_number, "")
                # What was typed is kept as a draft, as for other refusals.
                self.assertEqual(
                    self.profile.draft_data["step1"]["phone_number"],
                    holder.phone_number,
                )
                # Nothing moved: the holder keeps the number.
                self.assertTrue(holder.phone_number)

    def test_another_spelling_of_a_held_number_is_refused_too(self):
        _member("holder@example.com", phone=PHONE, verified=True)
        response = self._save(PHONE_SPACED)
        self.assertEqual(response.status_code, 400, response.content)

    def test_a_free_number_is_saved_as_before(self):
        response = self._save(PHONE)
        self.assertEqual(response.status_code, 200, response.content)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.phone_number, PHONE)
        self.assertFalse(self.profile.phone_verified)

    def test_saving_the_same_typed_number_again_is_not_a_clash(self):
        CrushProfile.objects.filter(pk=self.profile.pk).update(phone_number=PHONE)
        response = self._save(PHONE)
        self.assertEqual(response.status_code, 200, response.content)
