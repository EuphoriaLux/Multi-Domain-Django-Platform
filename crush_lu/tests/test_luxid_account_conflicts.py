"""A LuxID callback must settle ownership before writing claims or tokens."""

from datetime import date
from unittest.mock import patch

from allauth.account.models import EmailAddress
from allauth.core import context
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.internal.flows.login import pre_social_login
from allauth.socialaccount.models import SocialAccount, SocialApp, SocialToken
from allauth.socialaccount.providers.base import AuthProcess
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sites.models import Site
from django.test import RequestFactory, TestCase, override_settings
from django.utils import translation

from crush_lu import signals
from crush_lu.models import CrushCoach, CrushProfile
from crush_lu.providers.luxid.provider import LuxIDProvider
from crush_lu.providers.luxid.views import LuxIDOAuth2Adapter, oauth2_callback

User = get_user_model()
PHONE = "+352621000001"
OTHER_PHONE = "+352621000002"
DOB = date(1990, 3, 15)


@override_settings(
    ALLOWED_HOSTS=["test.crush.lu"],
    ROOT_URLCONF="azureproject.urls_crush",
    SITE_ID=None,
)
class LuxIDAccountConflictTests(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(vars(signals._thread_local), clear=True))
        self.app = SocialApp.objects.create(provider="luxid", client_id="test-luxid")
        site, _ = Site.objects.get_or_create(domain="test.crush.lu")
        self.app.sites.add(site)

    def member(self, name, phone="", *, staff=False):
        user = User.objects.create_user(
            username=name, email=f"{name}@example.com", is_staff=staff
        )
        EmailAddress.objects.create(
            user=user, email=user.email, verified=True, primary=True
        )
        CrushProfile.objects.create(
            user=user, phone_number=phone, phone_verified=bool(phone), date_of_birth=DOB
        )
        return user

    def linked(self, owner):
        account = SocialAccount.objects.create(
            user=owner, provider="luxid", uid="linked", extra_data={"original": True}
        )
        SocialToken.objects.create(account=account, app=self.app, token="old-token")
        return account

    def attempt(
        self, *, email, phone=PHONE, uid="new", connect_as=None, dob=DOB, **extra
    ):
        request = RequestFactory().get(
            "/accounts/luxid/login/callback/", HTTP_HOST="test.crush.lu"
        )
        request.user = connect_as or AnonymousUser()
        request.session = {}
        request._messages = FallbackStorage(request)
        claims = {
            "sub": uid,
            "email": email,
            "birthdate": dob.isoformat(),
            "phone_number": phone,
            "gender": "female",
            **extra,
        }
        with context.request_context(request):
            provider = LuxIDProvider(request, app=self.app)
            login = provider.sociallogin_from_response(request, {"id_token": claims})
            login.token = SocialToken(app=self.app, token="new-token")
            login.state = {
                "process": AuthProcess.CONNECT if connect_as else AuthProcess.LOGIN
            }
            pre_social_login(request, login)
            return login

    def assert_refused(self, **claims):
        # Existing-subject lookup itself can refresh both extra_data and a token.
        def snapshot():
            return {
                model.__name__: list(model.objects.order_by("pk").values())
                for model in (
                    User,
                    EmailAddress,
                    SocialAccount,
                    SocialToken,
                    CrushProfile,
                )
            }

        before = snapshot()
        with self.assertRaises(ImmediateHttpResponse) as caught:
            self.attempt(**claims)
        self.assertEqual(caught.exception.response.status_code, 302)
        self.assertEqual(snapshot(), before)

    def test_phone_alone_cannot_select_an_account_even_with_the_same_birthday(self):
        self.member("legacy", PHONE)
        self.assert_refused(email="new@example.com")

    def test_phone_alone_cannot_select_a_staff_account(self):
        self.member("coach", PHONE, staff=True)
        self.assert_refused(email="new@example.com")

    def test_coach_without_staff_flag_cannot_be_selected_even_if_both_match(self):
        coach = self.member("coach", PHONE)
        # Model a legacy coach without firing the signal that grants staff.
        CrushCoach.objects.bulk_create([CrushCoach(user=coach)])
        self.assert_refused(email=coach.email)

    def test_refused_staff_email_cannot_fall_through_to_another_members_phone(self):
        coach = self.member("coach", staff=True)
        self.member("legacy", PHONE)
        self.assert_refused(email=coach.email, dob=date(1988, 1, 2))

    def test_email_and_phone_resolve_to_different_members(self):
        owner = self.member("email")
        self.member("phone", PHONE)
        self.assert_refused(email=owner.email)

    def test_new_subject_cannot_overwrite_the_email_owners_verified_phone(self):
        owner = self.member("owner", OTHER_PHONE)
        self.assert_refused(email=owner.email)

    def test_new_subject_cannot_replace_a_different_luxid(self):
        owner = self.member("owner", PHONE)
        self.linked(owner)
        self.assert_refused(email=owner.email)

    def test_connect_cannot_take_another_members_verified_phone(self):
        member = self.member("member")
        self.member("owner", PHONE)
        self.assert_refused(email=member.email, connect_as=member)

    def test_connect_detects_other_owners_across_phone_spellings(self):
        member = self.member("member")
        self.member("owner", "00352 621 000 001")
        self.assert_refused(email=member.email, connect_as=member)

    def test_connect_with_fresh_phone_cannot_take_another_verified_email(self):
        member = self.member("member")
        owner = self.member("owner")
        self.assert_refused(email=owner.email, connect_as=member)

    def test_staff_email_is_still_owned_when_auto_connect_is_refused(self):
        member = self.member("member")
        coach = self.member("coach", staff=True)
        self.assert_refused(email=coach.email, connect_as=member)

    def test_connect_cannot_refresh_another_members_existing_link(self):
        member = self.member("member")
        self.linked(self.member("owner"))
        self.assert_refused(email=member.email, uid="linked", connect_as=member)

    def test_matching_regular_member_is_resolved(self):
        member = self.member("member", PHONE)
        login = self.attempt(email=member.email)
        self.assertEqual(login.user.pk, member.pk)

    def test_connect_verifies_a_fresh_trusted_phone_without_a_verified_flag(self):
        member = self.member("member")
        self.attempt(email=member.email, connect_as=member)
        profile = CrushProfile.objects.get(user=member)
        self.assertEqual(profile.phone_number, PHONE)
        self.assertTrue(profile.phone_verified)
        self.assertIsNotNone(profile.phone_verified_at)

    def test_existing_subject_still_resolves_its_owner_and_refreshes_token(self):
        member = self.member("member", PHONE)
        linked = self.linked(member)
        login = self.attempt(email="changed@example.com", uid=linked.uid)
        self.assertEqual(login.user.pk, member.pk)
        self.assertEqual(SocialToken.objects.get(account=linked).token, "new-token")

    def test_explicit_negative_verification_is_not_proof(self):
        member = self.member("member")
        self.attempt(email=member.email, connect_as=member, phone_number_verified=False)
        self.assertFalse(CrushProfile.objects.get(user=member).phone_verified)

    def test_ordinary_existing_subject_does_not_move_a_conflicting_number(self):
        owner = self.member("owner", PHONE)
        member = self.member("member", OTHER_PHONE)
        self.linked(member)
        login = self.attempt(email=member.email, uid="linked")
        self.assertEqual(login.user.pk, member.pk)
        for user, number in ((owner, PHONE), (member, OTHER_PHONE)):
            self.assertEqual(CrushProfile.objects.get(user=user).phone_number, number)

    def callback(self, starter, returning, uid, email):
        # Exercise the actual state handoff, provider and allauth lookup, with
        # only the external token exchange and decoded claims substituted.
        start = RequestFactory().post(
            "/accounts/luxid/login/", HTTP_HOST="test.crush.lu"
        )
        start.session = SessionStore()
        start.user = starter
        provider = LuxIDProvider(start, app=self.app)
        key = provider.stash_redirect_state(
            start, AuthProcess.CONNECT, "/fr/onboarding/phone/"
        )
        request = RequestFactory().get(
            "/accounts/luxid/login/callback/",
            {"state": key, "code": "test", "next": "https://example.org/"},
            HTTP_HOST="test.crush.lu",
        )
        request.user = returning
        request.session = start.session
        request._messages = FallbackStorage(request)
        claims = dict(
            sub=uid,
            email=email,
            given_name="Test",
            family_name="Member",
            phone_number=PHONE,
        )
        with (
            translation.override("en"),
            context.request_context(request),
            patch.object(
                LuxIDOAuth2Adapter,
                "get_provider",
                return_value=LuxIDProvider(request, app=self.app),
            ),
            patch.object(LuxIDOAuth2Adapter, "get_client"),
            patch.object(
                LuxIDOAuth2Adapter,
                "get_access_token_data",
                return_value={"access_token": "fixture", "id_token": "fixture"},
            ),
            patch.object(LuxIDOAuth2Adapter, "_decode_id_token", return_value=claims),
        ):
            return oauth2_callback(request)

    def test_expired_or_changed_session_cannot_refresh_an_existing_subject(self):
        member = self.member("owner")
        account = self.linked(member)
        other = self.member("other")
        for starter, returning in ((member, AnonymousUser()), (other, member)):
            with self.subTest(authenticated=returning.is_authenticated):
                response = self.callback(starter, returning, account.uid, member.email)
                expected = (
                    "/fr/onboarding/phone/"
                    if returning.is_authenticated
                    else "/en/login/"
                )
                self.assertEqual(response.url, expected)
                account.refresh_from_db()
                self.assertEqual(account.extra_data, {"original": True})
                self.assertEqual(
                    SocialToken.objects.get(account=account).token, "old-token"
                )
                self.assertFalse(CrushProfile.objects.get(user=member).phone_verified)

    def test_phone_conflict_returns_to_original_step_without_linking(self):
        self.member("holder", PHONE)
        member = self.member("new")
        response = self.callback(member, member, "new", member.email)
        self.assertEqual(response.url, "/fr/onboarding/phone/")
        self.assertFalse(SocialAccount.objects.exists())
        self.assertFalse(CrushProfile.objects.get(user=member).phone_verified)

    def test_fresh_connect_round_trip_links_and_verifies_without_sms(self):
        member = self.member("new")
        response = self.callback(member, member, "new", member.email)
        self.assertEqual(response.url, "/fr/onboarding/phone/")
        self.assertEqual(SocialAccount.objects.get(uid="new").user_id, member.pk)
        profile = CrushProfile.objects.get(user=member)
        self.assertEqual(profile.phone_number, PHONE)
        self.assertTrue(profile.phone_verified)

    def test_inconsistent_token_and_userinfo_subjects_are_refused(self):
        request = RequestFactory().get("/", HTTP_HOST="test.crush.lu")
        request.user = AnonymousUser()
        request.session = {}
        request._messages = FallbackStorage(request)
        with context.request_context(request), self.assertRaises(ImmediateHttpResponse):
            LuxIDProvider(request, app=self.app).sociallogin_from_response(
                request,
                {"id_token": {"sub": "one"}, "userinfo": {"sub": "two"}},
            )
