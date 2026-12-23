"""New members are told that a coach will call them, never when.

``services/coach_call_expectation.py`` decides who can be told: a recent,
callable member no coach has tried yet. The signup steps, the get-verified
page, the dashboard, Crush ID and the emails all follow it. Tom chose the
promise on 2026-12-23: a coach will call, with no date and no deadline.
"""

import re
from datetime import date, timedelta
from io import StringIO
from unittest import mock

from allauth.socialaccount.models import SocialAccount, SocialApp
from django.contrib.auth import get_user_model
from django.contrib.sites.models import Site
from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.template.loader import render_to_string
from django.test import RequestFactory, TestCase, override_settings
from django.utils import timezone, translation

from crush_lu.models import CallAttempt, CrushCoach, CrushProfile, ProfileSubmission
from crush_lu.models.profiles import UserDataConsent
from crush_lu.services import verification_nudges as nudges
from crush_lu.services.coach_call_expectation import (
    EXPECT_CALL_WINDOW,
    coach_call_expected,
)

User = get_user_model()

HOST = "crush.lu"
PHONE = "+352621009911"
VERIFY_PAGE = "/en/id/verify/"
COACH_STEP = "/en/onboarding/coach-intro/"
CALL_LINE = "Your profile is ready. A coach will call you."
CALL_CARD = 'data-verification-option="coach-call-expected"'

#: Anything that would read as a date or a deadline for the call.
DEADLINE = re.compile(
    r"within \d|\d+ ?h\b|\d+ hours|\d+ days|today|tomorrow|by (mon|tues|wednes|"
    r"thurs|fri|satur|sun)day|this week|soon\b",
    re.I,
)


def make_member(username="mia", joined_days_ago=1, **profile_kwargs):
    user = User.objects.create_user(
        username=f"{username}@example.com",
        email=f"{username}@example.com",
        password="pass-pass-pass",
        first_name=username.capitalize(),
        date_joined=timezone.now() - timedelta(days=joined_days_ago),
    )
    UserDataConsent.objects.update_or_create(
        user=user, defaults={"crushlu_consent_given": True}
    )
    now = timezone.now()
    defaults = dict(
        welcome_seen_at=now,
        phone_verified=True,
        # A verified number belongs to one member: "mia" has PHONE.
        phone_number=PHONE if username == "mia" else f"+35262200{user.pk:04d}",
        coach_intro_seen_at=now,
        completion_status="submitted",
        verification_status="pending",
        date_of_birth=date(1994, 4, 4),
        gender="F",
        location="Luxembourg",
        submitted_for_verification_at=now - timedelta(hours=30),
    )
    defaults.update(profile_kwargs)
    CrushProfile.objects.create(user=user, **defaults)
    return user


def make_coach(username="nora"):
    user = User.objects.create_user(
        username=f"{username}@example.com",
        email=f"{username}@example.com",
        password="pass-pass-pass",
        first_name=username.capitalize(),
    )
    return CrushCoach.objects.create(user=user, bio="Coach bio", is_active=True)


def link_luxid(user):
    SocialAccount.objects.create(user=user, provider="luxid", uid=f"lux-{user.pk}")


def add_luxid_app():
    Site.objects.get_or_create(domain=HOST, defaults={"name": "Crush.lu"})
    app = SocialApp.objects.create(
        provider="luxid", name="LuxID", client_id="test", secret="test"
    )
    app.sites.set(Site.objects.all())


class ExpectationTests(TestCase):
    """Who may be told that a coach will call."""

    def expected(self, user):
        return coach_call_expected(CrushProfile.objects.get(user=user))

    def test_new_member_before_and_after_submitting(self):
        self.assertTrue(self.expected(make_member("pending")))
        self.assertTrue(
            self.expected(make_member("building", verification_status="incomplete"))
        )

    def test_nobody_without_a_profile_or_already_settled(self):
        self.assertFalse(coach_call_expected(None))
        for status in ("verified", "rejected"):
            self.assertFalse(
                self.expected(make_member(status, verification_status=status))
            )

    def test_a_coach_must_be_able_to_phone_them(self):
        self.assertFalse(self.expected(make_member("unverified", phone_verified=False)))
        self.assertFalse(self.expected(make_member("nonumber", phone_number="")))
        self.assertFalse(self.expected(make_member("paused", is_active=False)))

    def test_not_without_consent_or_after_a_ban(self):
        user = make_member()
        UserDataConsent.objects.filter(user=user).update(crushlu_consent_given=False)
        self.assertFalse(self.expected(user))
        UserDataConsent.objects.filter(user=user).update(
            crushlu_consent_given=True, crushlu_banned=True
        )
        self.assertFalse(self.expected(user))

    def test_the_old_backlog_is_not_promised_a_call(self):
        days = EXPECT_CALL_WINDOW.days
        self.assertTrue(self.expected(make_member("recent", joined_days_ago=days - 1)))
        self.assertFalse(self.expected(make_member("old", joined_days_ago=days + 1)))

    def test_luxid_needs_no_call(self):
        user = make_member()
        link_luxid(user)
        self.assertFalse(self.expected(user))

    def test_a_logged_call_ends_the_promise_a_message_does_not(self):
        coach = make_coach()
        texted, called, reached = (make_member(n) for n in ("ana", "bea", "cleo"))
        CallAttempt.objects.create(
            profile=texted.crushprofile, coach=coach, result="sms_sent"
        )
        CallAttempt.objects.create(
            profile=called.crushprofile, coach=coach, result="failed"
        )
        submission = ProfileSubmission.objects.create(
            profile=reached.crushprofile, coach=coach, status="pending"
        )
        CallAttempt.objects.create(submission=submission, coach=coach, result="success")
        self.assertTrue(self.expected(texted))
        self.assertFalse(self.expected(called))
        self.assertFalse(self.expected(reached))


class _PageTests(TestCase):
    def setUp(self):
        cache.clear()

    def page(self, user, path):
        self.client.force_login(user)
        response = self.client.get(path, HTTP_HOST=HOST)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()


class SignupStepTests(_PageTests):
    def test_coach_step_announces_the_call_on_their_number(self):
        user = make_member(verification_status="incomplete", coach_intro_seen_at=None)
        make_coach()
        html = self.page(user, COACH_STEP)
        self.assertIn("A coach will call you.", html)
        self.assertIn(f"<strong>{PHONE}</strong>", html)
        self.assertIn("What happens on the call", html)
        self.assertIn("It could be one of them", html)
        self.assertNotIn("Real coaches, real events.", html)
        block = html[html.index("data-coach-call-expected") : html.index("It could be")]
        self.assertIsNone(DEADLINE.search(re.sub(r"<[^>]+>", " ", block)))

    def test_coach_step_offers_luxid_and_comes_back_to_it(self):
        user = make_member(verification_status="incomplete")
        self.assertNotIn("Use LuxID instead", self.page(user, COACH_STEP))
        add_luxid_app()
        html = self.page(user, COACH_STEP)
        self.assertIn("Use LuxID instead", html)
        self.assertRegex(
            html,
            r'action="[^"]*luxid/login/\?process=connect&amp;'
            r'next=%2Fen%2Fonboarding%2Fcoach-intro%2F"',
        )

    def test_coach_step_promises_a_luxid_member_no_verification_call(self):
        user = make_member(verification_status="incomplete")
        link_luxid(user)
        html = self.page(user, COACH_STEP)
        self.assertIn("data-luxid-connected", html)
        # Coaches do call LuxID members nobody has met yet (#1528).
        self.assertIn("A coach may still call you to say hello.", html)
        self.assertNotIn("No call needed", html)
        self.assertNotIn("A coach will call you.", html)
        self.assertNotIn("Verifies you face-to-face when you arrive", html)

    def test_coach_step_keeps_the_old_text_for_the_backlog(self):
        user = make_member(verification_status="incomplete", joined_days_ago=200)
        html = self.page(user, COACH_STEP)
        self.assertIn("Real coaches, real events.", html)
        self.assertNotIn("A coach will call you.", html)

    def test_welcome_names_the_three_ways_and_saved_starts_hidden(self):
        html = self.page(make_member(), "/en/welcome/")
        self.assertIn("A call with a coach, LuxID or an event", html)
        self.assertIn("We check every member", html)
        # "hidden" next to "flex" on one element lost, so "Saved" always showed.
        self.assertRegex(html, r'id="intent-saved" class="hidden"')

    def test_profile_review_step_announces_the_call(self):
        user = make_member(verification_status="incomplete", completion_status="step3")
        text = "A coach calls you to verify your profile."
        self.assertIn(text, self.page(user, "/en/create-profile/"))
        old = make_member(
            "old", 200, verification_status="incomplete", completion_status="step3"
        )
        self.assertNotIn(text, self.page(old, "/en/create-profile/"))


class GetVerifiedPageTests(_PageTests):
    def test_the_call_comes_first_then_the_ways_not_to_wait(self):
        add_luxid_app()
        html = self.page(make_member(), VERIFY_PAGE)
        self.assertIn(CALL_LINE, html)
        self.assertIn(f"<strong>{PHONE}</strong>", html)
        order = [
            html.index(part)
            for part in (
                CALL_LINE,
                CALL_CARD,
                "want to wait?",
                'data-verification-option="luxid"',
                'data-verification-option="event"',
            )
        ]
        self.assertEqual(order, sorted(order))
        self.assertNotIn("Two ways to get verified", html)
        # Nobody is sold Premium while they wait to be let in.
        self.assertNotIn("Discover Premium", html)
        card = html[html.index(CALL_CARD) : html.index("want to wait?")]
        self.assertIsNone(DEADLINE.search(re.sub(r"<[^>]+>", " ", card)))

    def test_without_luxid_only_the_event_is_offered_as_a_shortcut(self):
        html = self.page(make_member(), VERIFY_PAGE)
        self.assertIn("You can also get verified at an event.", html)
        self.assertNotIn("You can also get verified with LuxID", html)

    def test_after_a_missed_call_the_page_no_longer_promises_one(self):
        user = make_member()
        CallAttempt.objects.create(
            profile=user.crushprofile, coach=make_coach(), result="failed"
        )
        html = self.page(user, VERIFY_PAGE)
        self.assertNotIn(CALL_LINE, html)
        self.assertNotIn(CALL_CARD, html)
        self.assertIn("Next: get verified at an event", html)

    @override_settings(VERIFICATION_COACH_CALL_REQUESTS_ENABLED=True)
    def test_no_request_button_next_to_an_announced_call(self):
        requested = 'data-verification-option="coach-call"'
        self.assertNotIn(requested, self.page(make_member(), VERIFY_PAGE))
        old = make_member("old", joined_days_ago=200)
        self.assertIn(requested, self.page(old, VERIFY_PAGE))

    def test_german_and_french(self):
        user = make_member()
        self.assertIn("Ein Coach ruft dich an.", self.page(user, "/de/id/verify/"))
        self.assertIn("Un coach va vous appeler.", self.page(user, "/fr/id/verify/"))

    def test_dashboard_and_crush_id_say_the_same(self):
        new, old = make_member(), make_member("old", joined_days_ago=200)
        for path in ("/en/dashboard/", "/en/id/"):
            self.assertIn("A coach will call you", self.page(new, path))
            self.assertNotIn("A coach will call you", self.page(old, path))


class EmailTests(TestCase):
    def setUp(self):
        cache.clear()

    def _reminder(self, user, reminder_type):
        context = nudges.build_context(user, user.crushprofile, "en")
        context["reminder_type"] = reminder_type
        with translation.override("en"):
            return render_to_string(
                "crush_lu/emails/verification_reminder.html", context
            )

    def test_reminders_announce_the_call_without_a_deadline(self):
        user = make_member()
        for reminder_type, text in (
            ("v24h", "The last step is a short call"),
            ("v72h", "A coach will call you for that."),
            ("v7d", "still on our coaches"),
        ):
            html = self._reminder(user, reminder_type)
            self.assertIn(text, html)
            self.assertIn("Use LuxID", html)
            body = re.sub(r"<style.*?</style>|<[^>]+>", " ", html, flags=re.S)
            self.assertIsNone(DEADLINE.search(body), DEADLINE.search(body))

    def test_reminders_keep_the_self_serve_text_for_everyone_else(self):
        html = self._reminder(make_member("old", joined_days_ago=200), "v24h")
        self.assertIn("get verified, so other members know", html)
        self.assertNotIn("short call", html)

    def test_reminder_is_sent_with_the_call_text(self):
        make_member()
        call_command("send_verification_reminders", stdout=StringIO())
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("short call", mail.outbox[0].body)

    def test_unfinished_profile_reminder_mentions_the_call(self):
        from crush_lu.email_helpers import send_profile_incomplete_reminder

        for user, expected in (
            (make_member(verification_status="incomplete"), True),
            (make_member("old", 200, verification_status="incomplete"), False),
        ):
            mail.outbox.clear()
            self.assertTrue(send_profile_incomplete_reminder(user, "24h"))
            self.assertEqual("may also call you" in mail.outbox[0].body, expected)

    def test_welcome_email_follows_luxid(self):
        from crush_lu.email_helpers import send_welcome_email

        request = RequestFactory().get("/", HTTP_HOST=HOST)
        plain, luxid = make_member(), make_member("lux")
        link_luxid(luxid)
        with mock.patch(
            "crush_lu.email_helpers.send_domain_email", return_value=1
        ) as send:
            send_welcome_email(plain, request)
            send_welcome_email(luxid, request)
        first, second = (c.kwargs["html_message"] for c in send.call_args_list)
        self.assertIn("A coach calls you to say hello", first)
        self.assertNotIn("A coach calls you", second)
        self.assertIn("Your LuxID is connected", second)
