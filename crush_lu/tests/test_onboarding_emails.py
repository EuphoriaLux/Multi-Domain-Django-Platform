"""The emails a new member gets, one per moment, each about the next step.

Sign-up (welcome or the confirmation email), an unfinished profile (day 1, 3
and 7), the submitted profile, a call nobody picked up, and "you're verified".
None of them may name a date or a deadline for the coach's call.
"""

import re
from datetime import timedelta
from io import StringIO
from unittest import mock

from allauth.account.models import EmailAddress
from django.contrib.auth import get_user_model
from django.contrib.sites.models import Site
from django.core import mail
from django.core.cache import cache
from django.core.management import call_command
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.utils import timezone, translation

from azureproject.adapters import MultiDomainAccountAdapter
from crush_lu.email_helpers import (
    send_profile_approved_notification,
    send_profile_incomplete_reminder,
    send_welcome_email,
)
from crush_lu.models import (
    CallAttempt,
    CrushProfile,
    EmailPreference,
    MeetupEvent,
    ProfileReminder,
    ProfileSubmission,
)
from crush_lu.models.profiles import UserDataConsent
from crush_lu.onboarding import unfinished_stage
from crush_lu.services import verification_nudges as nudges
from crush_lu.tests.test_coach_call_expectation import (
    DEADLINE,
    HOST,
    PHONE,
    link_luxid,
    make_coach,
    make_member,
)

User = get_user_model()

COACH_CALLS = "Your profile is ready. A coach will call you."
MISSED = "We tried to call you"


def html_of(message):
    return message.alternatives[0][0]


def text_of(html):
    text = re.sub(r"<style.*?</style>|<[^>]+>", " ", html, flags=re.S)
    return re.sub(r"\s+", " ", text)


def make_unfinished(username="mia", stage="profile", **kwargs):
    """A member who stopped at the phone number, the profile or the button."""
    fields = {
        "phone": dict(phone_verified=False, date_of_birth=None, gender=""),
        "profile": dict(date_of_birth=None, gender=""),
        "submit": dict(event_languages=["en"]),
    }[stage]
    fields.update(
        verification_status="incomplete",
        completion_status="not_started",
        submitted_for_verification_at=None,
    )
    fields.update(kwargs)
    return make_member(username, **fields)


def make_entry_event(**kwargs):
    now = timezone.now()
    fields = dict(
        title="Entry Mixer",
        description="An evening for new members.",
        event_type="mixer",
        date_time=now + timedelta(days=5),
        location="Luxembourg City",
        address="1 Rue de la Gare, Luxembourg",
        max_participants=20,
        registration_deadline=now + timedelta(days=4),
        registration_fee=0,
        is_published=True,
        profile_requirement="completed",
    )
    fields.update(kwargs)
    return MeetupEvent.objects.create(**fields)


class EmailCase(TestCase):
    def setUp(self):
        cache.clear()
        mail.outbox.clear()

    def assertNoDeadline(self, html):
        text = text_of(html).replace("as soon as", "once")
        self.assertIsNone(DEADLINE.search(text), DEADLINE.search(text))

    def sent_types(self, user):
        return set(
            ProfileReminder.objects.filter(user=user).values_list(
                "reminder_type", flat=True
            )
        )


class SignupEmailTests(EmailCase):
    def _confirmation(self, template, host=HOST, language="en"):
        Site.objects.update_or_create(
            id=1, defaults={"domain": "crush.lu", "name": "Crush.lu"}
        )
        user = User.objects.create_user(
            username=f"new{User.objects.count()}@example.com",
            email=f"new{User.objects.count()}@example.com",
        )
        request = RequestFactory().get("/", HTTP_HOST=host)
        request.LANGUAGE_CODE = language
        with translation.override(language):
            MultiDomainAccountAdapter().send_mail(
                f"account/email/{template}",
                user.email,
                {
                    "request": request,
                    "user": user,
                    "activate_url": "https://crush.lu/confirm/test/",
                },
            )
        return mail.outbox[-1]

    def test_signup_confirmation_says_what_comes_next(self):
        for language, line in (
            ("en", "A coach calls you."),
            ("de", "Ein Coach ruft dich an."),
            ("fr", "Un coach vous appelle."),
        ):
            message = self._confirmation("email_confirmation_signup", language=language)
            self.assertIn(line, html_of(message))
            self.assertIn(line, message.body)
            self.assertIn("LuxID", message.body)
            self.assertIn("https://crush.lu/confirm/test/", message.body)

    def test_changing_the_address_later_shows_no_onboarding(self):
        message = self._confirmation("email_confirmation")
        self.assertNotIn("A coach calls you.", html_of(message))
        self.assertNotIn("A coach calls you.", message.body)

    def test_other_sites_do_not_announce_a_coach(self):
        message = self._confirmation("email_confirmation_signup", host="power-up.lu")
        self.assertNotIn("coach", message.body.lower())

    def _welcome(self, user):
        request = RequestFactory().get("/", HTTP_HOST=HOST)
        send_welcome_email(user, request)
        return mail.outbox[-1]

    def test_welcome_lists_only_the_steps_that_are_left(self):
        new = self._welcome(make_unfinished("new", "phone"))
        self.assertEqual(new.subject, "Welcome to Crush.lu: here's what happens next")
        self.assertIn("You verify your phone number.", html_of(new))
        self.assertIn("A coach calls you.", html_of(new))
        self.assertIn('/onboarding/" class="button"', html_of(new))
        self.assertNoDeadline(html_of(new))

        member = make_unfinished("lux", "profile")
        link_luxid(member)
        luxid = html_of(self._welcome(member))
        self.assertNotIn("You verify your phone number.", luxid)
        self.assertNotIn("A coach calls you.", luxid)
        self.assertIn("Your LuxID is connected", luxid)


class UnfinishedProfileTests(EmailCase):
    def test_stage_follows_what_is_missing(self):
        for stage in ("phone", "profile", "submit"):
            user = make_unfinished(stage, stage)
            self.assertEqual(unfinished_stage(user.crushprofile), stage)

    def test_each_email_is_about_the_step_the_member_stopped_at(self):
        expected = {
            ("phone", "24h"): ("Next step: verify your phone number", "never show it"),
            ("phone", "72h"): ("No code yet? Here's how to continue", "+352"),
            ("phone", "7d"): ("Our last reminder", "your phone number"),
            ("profile", "24h"): ("Next step: your Crush.lu profile", "is saved"),
            ("profile", "72h"): ("doesn't have to be perfect", "only your first name"),
            ("profile", "7d"): ("Our last reminder", "your profile"),
            ("submit", "24h"): ("ready to submit", "Submit my profile"),
            ("submit", "72h"): ("One step left", "Submit my profile"),
            ("submit", "7d"): ("Our last reminder", "submit your profile"),
        }
        for (stage, reminder), (subject, text) in expected.items():
            with self.subTest(stage=stage, reminder=reminder):
                user = make_unfinished(f"u{User.objects.count()}", stage)
                self.assertTrue(send_profile_incomplete_reminder(user, reminder))
                message = mail.outbox[-1]
                self.assertIn(subject, message.subject)
                self.assertIn(text, text_of(html_of(message)))
                # Smart resume, so the button opens the right step.
                self.assertIn("/en/onboarding/", html_of(message))
                self.assertNoDeadline(html_of(message))
                if stage == "phone":
                    self.assertNotIn("photo", text_of(html_of(message)))

    def test_last_reminder_names_real_events_or_none(self):
        send_profile_incomplete_reminder(make_unfinished("before"), "7d")
        self.assertNotIn("Coming up", html_of(mail.outbox[-1]))

        event = make_entry_event()
        make_entry_event(title="Members only", profile_requirement="approved")
        send_profile_incomplete_reminder(make_unfinished("after"), "7d")
        html = html_of(mail.outbox[-1])
        self.assertIn("Coming up", html)
        self.assertIn(f"/en/events/{event.pk}/", html)
        self.assertNotIn("Members only", html)


class ProfileReadyTests(EmailCase):
    def _submit(self, user):
        EmailAddress.objects.create(
            user=user, email=user.email, verified=True, primary=True
        )
        self.client.force_login(user)
        return self.client.post(
            "/api/profile/complete/",
            data="{}",
            content_type="application/json",
            HTTP_HOST=HOST,
        )

    def test_submitting_sends_it_once_and_shows_no_event_toast(self):
        user = make_unfinished("mia", "submit")
        with self.captureOnCommitCallbacks(execute=True):
            response = self._submit(user)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/id/verify/", response["Location"])
        user.crushprofile.refresh_from_db()
        self.assertEqual(user.crushprofile.verification_status, "pending")

        self.assertEqual([m.subject for m in mail.outbox], [COACH_CALLS])
        self.assertEqual(self.sent_types(user), {"ready"})
        self.assertFalse(nudges.send_profile_ready(user))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(list(response.wsgi_request._messages), [])

    def test_the_create_profile_form_sends_it_too(self):
        user = make_unfinished("mia", "submit")
        EmailAddress.objects.create(
            user=user, email=user.email, verified=True, primary=True
        )
        self.client.force_login(user)
        response = self.client.post(
            "/en/create-profile/",
            {
                "phone_number": PHONE,
                "date_of_birth": "1994-04-04",
                "gender": "F",
                "location": "canton-luxembourg",
                "bio": "Hello",
                "interests": "Reading",
                "event_languages": ["en"],
            },
            HTTP_HOST=HOST,
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual([m.subject for m in mail.outbox], [COACH_CALLS])

    def test_a_failing_email_does_not_stop_the_submit(self):
        user = make_unfinished("mia", "submit")
        with mock.patch(
            "azureproject.email_utils.send_domain_email", side_effect=OSError("down")
        ):
            self.assertEqual(self._submit(user).status_code, 302)
        user.crushprofile.refresh_from_db()
        self.assertEqual(user.crushprofile.verification_status, "pending")
        # Not recorded, so the day 1 reminder still reaches them.
        self.assertEqual(self.sent_types(user), set())

    def test_it_announces_the_call_without_the_full_number_or_a_deadline(self):
        self.assertTrue(nudges.send_profile_ready(make_member()))
        html = html_of(mail.outbox[0])
        self.assertIn("What happens on the call", html)
        self.assertIn("+352 ••• 911", html)
        self.assertNotIn(PHONE, html)
        self.assertIn("Use LuxID", html)
        self.assertNoDeadline(html)

    def test_no_call_is_promised_to_a_member_from_before_the_calls(self):
        self.assertTrue(nudges.send_profile_ready(make_member("old", 200)))
        self.assertEqual(
            mail.outbox[0].subject, "Your profile is ready. One step left."
        )
        self.assertNotIn("What happens on the call", html_of(mail.outbox[0]))
        self.assertIn("Fastest: LuxID", html_of(mail.outbox[0]))

    def test_who_does_not_get_it(self):
        luxid = make_member("lux")
        link_luxid(luxid)
        verified = make_member("ver", verification_status="verified")
        review = make_member("rev")
        ProfileSubmission.objects.create(profile=review.crushprofile, status="pending")
        unsubscribed = make_member("unsub")
        prefs = EmailPreference.get_or_create_for_user(unsubscribed)
        prefs.unsubscribed_all = True
        prefs.save()
        for user in (luxid, verified, review, unsubscribed):
            self.assertFalse(nudges.send_profile_ready(user), user.email)
        self.assertEqual(mail.outbox, [])

    def test_it_replaces_the_day_one_reminder(self):
        user = make_member()  # submitted 30 hours ago
        nudges.send_profile_ready(user)
        due = nudges.get_users_needing_verification_reminder
        self.assertNotIn(user, due("v24h"))
        self.assertNotIn(user, due("v72h"))

        now = timezone.now()
        CrushProfile.objects.filter(user=user).update(
            submitted_for_verification_at=now - timedelta(hours=80)
        )
        ProfileReminder.objects.filter(user=user).update(
            sent_at=now - timedelta(hours=80)
        )
        self.assertNotIn(user, due("v24h"))
        self.assertIn(user, due("v72h"))

        mail.outbox.clear()
        call_command("send_verification_reminders", stdout=StringIO())
        self.assertEqual(self.sent_types(user), {"ready", "v72h"})


class MissedCallTests(EmailCase):
    def setUp(self):
        super().setUp()
        self.coach = make_coach()
        UserDataConsent.objects.update_or_create(
            user=self.coach.user, defaults={"crushlu_consent_given": True}
        )
        self.client.force_login(self.coach.user)

    def _log(self, user, outcome="no_answer"):
        return self.client.post(
            f"/en/coach/unverified/{user.crushprofile.pk}/log-call/",
            {"outcome": outcome},
            HTTP_HOST=HOST,
        )

    def _notices(self, response):
        return " ".join(str(m) for m in response.wsgi_request._messages)

    def test_call_queue_no_answer_emails_the_member_once(self):
        user = make_member()
        self.assertIn("We emailed them", self._notices(self._log(user)))
        self.assertEqual([m.subject for m in mail.outbox], [MISSED])
        self.assertEqual(mail.outbox[0].to, [user.email])
        self.assertEqual(mail.outbox[0].reply_to, ["support@crush.lu"])
        html = html_of(mail.outbox[0])
        self.assertIn("Write to us with a day and time that suits you:", html)
        self.assertIn('href="mailto:support@crush.lu?subject=New%20time', html)
        self.assertIn("Fastest: LuxID", html)
        self.assertNotIn("A coach will call", html)
        self.assertNoDeadline(html)

        self.client.get("/en/coach/unverified/", HTTP_HOST=HOST)  # reads the notice
        self.assertNotIn("We emailed them", self._notices(self._log(user)))
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(CallAttempt.objects.filter(result="failed").count(), 2)

    def test_a_call_that_reached_the_member_sends_nothing(self):
        for outcome in ("reached", "sms_sent", "whatsapp_sent"):
            self._log(make_member(outcome), outcome)
        self.assertEqual(mail.outbox, [])

    def test_workspace_no_answer_emails_the_member(self):
        user = make_member()
        self.client.post(
            f"/en/coach/verify/{user.crushprofile.pk}/outcome/",
            {"action": "log_call", "call_outcome": "no_answer"},
            HTTP_HOST=HOST,
        )
        self.assertEqual([m.subject for m in mail.outbox], [MISSED])

    def test_review_page_emails_only_when_nobody_picked_up(self):
        for reason, sends in (
            ("no_answer", 1),
            ("voicemail", 1),
            ("wrong_number", 0),
            ("user_busy", 0),
            ("scheduled_callback", 0),
        ):
            with self.subTest(reason=reason):
                mail.outbox.clear()
                user = make_member(reason)
                submission = ProfileSubmission.objects.create(
                    profile=user.crushprofile, coach=self.coach, status="pending"
                )
                self.client.post(
                    f"/en/coach/review/{submission.pk}/call-attempt/",
                    {"failure_reason": reason, "notes": ""},
                    HTTP_HOST=HOST,
                )
                self.assertEqual(submission.call_attempts.count(), 1)
                self.assertEqual(len(mail.outbox), sends)

    def test_unfinished_member_is_sent_to_the_profile_not_to_verification(self):
        self._log(make_unfinished("mia", "profile"))
        html = html_of(mail.outbox[0])
        self.assertIn(
            "Your profile isn't finished yet", text_of(html).replace("&#x27;", "'")
        )
        self.assertIn("/en/onboarding/", html)
        self.assertNotIn("Get verified now", html)

    @override_settings(VERIFICATION_COACH_CALL_REQUESTS_ENABLED=True)
    def test_offers_a_new_call_on_the_page_while_requests_are_on(self):
        self._log(make_member())
        self.assertIn("Request a call with a Coach", html_of(mail.outbox[0]))

    def test_a_linked_luxid_member_gets_no_missed_call_email(self):
        user = make_member()
        link_luxid(user)
        self.assertFalse(nudges.send_missed_call(user.crushprofile))
        self.assertEqual(mail.outbox, [])

    def test_no_reminder_right_after_a_missed_call(self):
        user = make_member()  # due for the day 1 reminder
        self._log(user)
        due = nudges.get_users_needing_verification_reminder
        self.assertNotIn(user, due("v24h"))
        ProfileReminder.objects.filter(user=user).update(
            sent_at=timezone.now() - timedelta(hours=49)
        )
        self.assertIn(user, due("v24h"))


class VerifiedEmailTests(EmailCase):
    def _send(self, method, coach=None):
        user = make_member(f"m{User.objects.count()}")
        # As the verification paths write it: past the instance in hand.
        CrushProfile.objects.filter(user=user).update(verification_method=method)
        profile = user.crushprofile
        profile.assigned_coach = coach
        send_profile_approved_notification(
            profile, RequestFactory().get("/", HTTP_HOST=HOST)
        )
        return mail.outbox[-1]

    def test_it_says_how_the_member_was_verified(self):
        coach = make_coach()
        for method, line in (
            ("luxid", "LuxID confirmed that it's you"),
            ("coach_call", "verified you on the phone"),
            ("coach_event", "verified you in person at our event"),
        ):
            with self.subTest(method=method):
                message = self._send(method, None if method == "luxid" else coach)
                self.assertEqual(
                    message.subject, "You're verified. Welcome to Crush.lu!"
                )
                html = html_of(message)
                self.assertIn(line, html.replace("&#x27;", "'"))
                self.assertEqual("Coach Nora" in html, method != "luxid")

    def test_other_ways_claim_nothing(self):
        html = html_of(self._send("admin"))
        self.assertNotIn("verified you", html)
        self.assertNotIn("framed your photos", html)


class AdminManagerTests(EmailCase):
    def test_previews_use_the_data_the_real_emails_use(self):
        from crush_lu.admin.email_templates_config import EMAIL_TEMPLATE_METADATA
        from crush_lu.admin_views import _build_template_context
        from django.template.loader import render_to_string

        request = RequestFactory().get("/", HTTP_HOST=HOST)
        stuck = make_unfinished("stuck", "phone")
        ready = make_member("ready")
        for user, key, line in (
            (stuck, "welcome", "You verify your phone number."),
            (stuck, "profile_incomplete_24h", "Verify my number"),
            (stuck, "profile_incomplete_72h", "Check the country code"),
            (stuck, "profile_incomplete_final", "your phone number"),
            (ready, "profile_submission_confirmation", "What happens on the call"),
            (ready, "coach_call_missed", "One of our coaches tried to call you"),
        ):
            with self.subTest(key=key):
                meta = EMAIL_TEMPLATE_METADATA[key]
                context = _build_template_context(request, meta, user.pk)
                self.assertIn(line, render_to_string(meta["template"], context))


class PhoneHintTests(SimpleTestCase):
    def test_hint_never_shows_a_short_number_in_full(self):
        self.assertEqual(nudges._phone_hint("+352621009911"), "+352 ••• 911")
        for number in ("", None, "621911"):
            self.assertEqual(nudges._phone_hint(number), "")
