"""What a member sees before (and right after) their first event.

Thread 2026-12-02: walking the site as a member with no attended event showed
a Premium button promising a free month that led to an "invite only" page, a
"See coaching" link to the 2027 teaser, a donation ask before the first
event, a LuxID card repeating the verified bar, and Connect links that
skipped the "Unlock Crush Connect" card the locked tab points to.
"""

from datetime import date, timedelta

from allauth.account.models import EmailAddress
from allauth.socialaccount.models import SocialAccount
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import dateformat, timezone, translation

from crush_lu.models import CrushCoach, CrushProfile, EventRegistration, MeetupEvent
from crush_lu.models.profiles import UserDataConsent

HOST = "crush.lu"


def _member(username, *, luxid=False, method=""):
    user = User.objects.create_user(
        username=username, email=username, password="testpass123", first_name="Lea"
    )
    profile = CrushProfile.objects.create(
        user=user,
        date_of_birth=date(1995, 5, 15),
        gender="F",
        location="canton-luxembourg",
        is_approved=True,
        is_active=True,
        phone_verified=True,
    )
    if method:
        profile.verification_method = method
        profile.save(update_fields=["verification_method"])
    consent, _ = UserDataConsent.objects.get_or_create(user=user)
    consent.crushlu_consent_given = True
    consent.save()
    EmailAddress.objects.update_or_create(
        user=user, email=user.email, defaults={"verified": True, "primary": True}
    )
    if luxid:
        SocialAccount.objects.create(user=user, provider="luxid", uid=username)
    return user, profile


def _attend(user):
    coach_user = User.objects.create_user(username=f"coach-{user.pk}@example.com")
    coach = CrushCoach.objects.create(user=coach_user, is_active=True)
    when = timezone.now() - timedelta(days=10)
    event = MeetupEvent.objects.create(
        title="Past mixer",
        description="x",
        event_type="mixer",
        date_time=when,
        location="Luxembourg",
        address="1 Test St",
        max_participants=20,
        duration_minutes=120,
        registration_deadline=when - timedelta(days=2),
        is_published=True,
    )
    event.coaches.add(coach)
    EventRegistration.objects.create(
        event=event, user=user, status="attended", checkin_scanned_by_coach=coach
    )


class _Base(TestCase):
    def setUp(self):
        cache.clear()

    def _get(self, path):
        return self.client.get(path, HTTP_HOST=HOST)


class PremiumCardWhileInviteOnlyTests(_Base):
    def setUp(self):
        super().setUp()
        self.user, _ = _member("lea@example.com", luxid=True, method="luxid")
        self.client.force_login(self.user)

    @override_settings(PREMIUM_REDIRECTS_TO_BETA=True)
    def test_no_free_month_promise_and_the_button_goes_to_premium_page(self):
        html = self._get("/en/dashboard/").content.decode()
        self.assertIn("Discover Premium", html)
        self.assertIn('href="/en/premium/"', html)
        self.assertNotIn("Go Premium — one month free", html)
        self.assertNotIn("One month free", html)
        self.assertNotIn('href="/en/premium/coaches/"', html)

    @override_settings(PREMIUM_REDIRECTS_TO_BETA=False)
    def test_open_sale_keeps_the_free_month_button(self):
        html = self._get("/en/dashboard/").content.decode()
        self.assertIn("Go Premium — one month free", html)
        self.assertIn('href="/en/premium/coaches/"', html)


class SupportCardWaitsForFirstEventTests(_Base):
    def setUp(self):
        super().setUp()
        self.user, self.profile = _member("new@example.com", luxid=True)
        self.client.force_login(self.user)

    def test_hidden_before_the_first_event(self):
        for path in ("/en/dashboard/", "/en/my-events/"):
            with self.subTest(path=path):
                self.assertNotContains(self._get(path), "Support Crush.lu")

    def test_shown_after_an_attended_event(self):
        _attend(self.user)
        for path in ("/en/dashboard/", "/en/my-events/"):
            with self.subTest(path=path):
                self.assertContains(self._get(path), "Support Crush.lu")

    def test_existing_supporters_keep_it(self):
        self.profile.is_community_supporter = True
        self.profile.save(update_fields=["is_community_supporter"])
        self.assertContains(self._get("/en/my-events/"), "Community Supporter")


class LuxidVerifierCardTests(_Base):
    def test_luxid_member_gets_no_second_verified_card(self):
        user, _ = _member("lux@example.com", luxid=True, method="luxid")
        self.client.force_login(user)
        response = self._get("/en/dashboard/")
        self.assertIsNone(response.context["verifier"])
        self.assertContains(response, "Verified with LuxID")
        self.assertNotContains(response, "Your digital verifier")


class PremiumPageCoachingLinkTests(_Base):
    def setUp(self):
        super().setUp()
        self.user, _ = _member("p@example.com")
        self.client.force_login(self.user)

    @override_settings(COACHING_OFFERS_ENABLED=False)
    def test_no_link_to_the_coming_soon_teaser(self):
        response = self._get("/en/premium/")
        self.assertNotContains(response, "See coaching")

    @override_settings(COACHING_OFFERS_ENABLED=True)
    def test_link_once_coaching_is_switched_on(self):
        response = self._get("/en/premium/")
        self.assertContains(response, "See coaching")


@override_settings(CRUSH_CONNECT_CANDIDATE_OPEN=True)
class ConnectLinksFollowTheLockedTabTests(_Base):
    def test_footer_and_matches_page_lead_to_the_unlock_card(self):
        user, _ = _member("locked@example.com", luxid=True, method="luxid")
        self.client.force_login(user)
        footer = self._get("/en/dashboard/").content.decode()
        self.assertIn('href="/en/id/#unlock-connect" class="text-white/75', footer)
        matches = self._get("/en/connections/").content.decode()
        self.assertIn("Try Crush Connect", matches)
        self.assertNotIn('href="/en/crush-connect/home/"', matches)
        self.assertIn('href="/en/id/#unlock-connect" class="btn-crush-outline', matches)


class CrushIdVerifiedByLabelTests(_Base):
    def test_luxid_member_met_in_person_is_not_credited_to_luxid_alone(self):
        user, _ = _member("both@example.com", luxid=True, method="luxid")
        _attend(user)
        self.client.force_login(user)
        response = self._get("/en/id/")
        self.assertContains(response, "Verified by: LuxID, then a coach in person")

    def test_luxid_only_member_keeps_the_plain_label(self):
        user, _ = _member("lux2@example.com", luxid=True, method="luxid")
        self.client.force_login(user)
        response = self._get("/en/id/")
        self.assertContains(response, "Verified by: LuxID")
        self.assertNotContains(response, "then a coach in person")


class FrenchMonthNamesTests(TestCase):
    def test_months_are_lowercase_inside_a_french_date(self):
        with translation.override("fr"):
            text = dateformat.format(date(2026, 12, 7), "j F Y")
        self.assertEqual(text, "7 décembre 2026")


def _connect_member(user):
    from crush_lu.models.crush_connect import CrushConnectMembership

    return CrushConnectMembership.objects.create(
        user=user,
        onboarded_at=timezone.now(),
        onboarding_step=8,
        photo_share_consent=True,
    )


@override_settings(CRUSH_CONNECT_CANDIDATE_OPEN=True)
class ConnectWeekStripNeedsTheQuestionsTests(_Base):
    def test_missing_questions_are_asked_for_instead_of_week_open(self):
        user, _ = _member("noq@example.com", luxid=True, method="luxid")
        _attend(user)
        _connect_member(user)
        self.client.force_login(user)
        response = self._get("/en/dashboard/")
        self.assertFalse(response.context["connect_has_questions"])
        self.assertNotContains(response, "Your Connect Week is open")
        self.assertContains(response, "Choose my questions")


class PremiumMemberViewTests(_Base):
    def setUp(self):
        super().setUp()
        from crush_lu.models import PremiumMembership

        self.user, self.profile = _member("prem@example.com", luxid=True)
        coach_user = User.objects.create_user(
            username="coach-marie@example.com", first_name="Marie"
        )
        coach = CrushCoach.objects.create(user=coach_user, is_active=True)
        self.profile.assigned_coach = coach
        self.profile.assigned_coach_at = timezone.now()
        self.profile.save(update_fields=["assigned_coach", "assigned_coach_at"])
        PremiumMembership.objects.create(
            user=self.user,
            coach=coach,
            status="active",
            payment_confirmed=True,
            payment_date=timezone.now(),
        )
        self.client.force_login(self.user)

    def test_premium_page_does_not_ask_a_member_to_join(self):
        response = self._get("/en/premium/")
        self.assertNotContains(response, "How to join")
        self.assertContains(response, "Go to my dashboard")

    def test_crush_id_says_premium_and_names_the_coach(self):
        response = self._get("/en/id/")
        self.assertContains(response, "data-crush-id-premium")
        self.assertContains(response, "Your personal coach: Marie")

    def test_free_member_sees_neither(self):
        user, _ = _member("free@example.com")
        self.client.force_login(user)
        self.assertContains(self._get("/en/premium/"), "How to join")
        self.assertNotContains(self._get("/en/id/"), "data-crush-id-premium")


class FrenchLabelsTests(TestCase):
    def test_product_and_connect_labels_are_translated(self):
        from django.utils.translation import gettext

        with translation.override("fr"):
            self.assertEqual(gettext("LuxID Verify"), "Vérification LuxID")
            self.assertEqual(gettext("Read the Photo"), "Lire la photo")
            self.assertEqual(gettext("Active — In the Mix"), "Actif — dans le Mix")
