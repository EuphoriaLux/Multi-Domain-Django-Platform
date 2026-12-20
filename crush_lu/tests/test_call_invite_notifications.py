"""Verification call notices use the recipient's language and email preferences."""

from datetime import timedelta

from django.core import mail
from django.test import RequestFactory, override_settings
from django.urls import reverse
from django.utils import timezone, translation

from crush_lu.models import (
    EmailPreference,
    EmailSuppression,
    Notification,
    ProfileSubmission,
    ScreeningSlot,
    VerificationCallInvite,
)
from crush_lu.services.call_invite_notifications import notify_call_invite
from crush_lu.tests.test_coach_unverified_profiles import (
    CRUSH_LU_URL_SETTINGS,
    CoachUnverifiedBase,
)


@override_settings(**CRUSH_LU_URL_SETTINGS)
class CallInviteNotificationTests(CoachUnverifiedBase):
    def setUp(self):
        super().setUp()
        self.request = RequestFactory().post("/", HTTP_HOST="crush.lu", secure=True)
        self.member = self._profile(
            "member@example.com",
            preferred_language="fr",
            phone_verified=True,
            phone_number="+352621111111",
        )
        self.submission = ProfileSubmission.objects.create(
            profile=self.member, coach=self.coach
        )
        self.start = (timezone.localtime() + timedelta(days=2)).replace(
            hour=18, minute=15, second=0, microsecond=0
        )
        self.invite = VerificationCallInvite.objects.create(
            submission=self.submission,
            coach=self.coach,
            first=self.start,
            second=self.start + timedelta(hours=1),
            status="offered",
        )
        self.notices = Notification.objects.filter(
            notification_type="verification_call"
        )
        mail.outbox.clear()

    def test_once_only_localized_offer_links_to_the_signed_in_member_page(self):
        with translation.override("de"):
            for _ in range(2):
                notify_call_invite(self.request, self.invite, "offered")
            self.assertEqual(translation.get_language(), "de")
        with translation.override("fr"):
            path = reverse("crush_lu:verification_call_invite")
        notice = self.notices.get()
        self.assertEqual(notice.user, self.member.user)
        self.assertEqual(notice.link_url, path)
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, [self.member.user.email])
        self.assertEqual(message.subject, notice.title)
        self.assertIn("https://crush.lu" + path, message.body)
        self.assertIn("18:15", message.body)
        self.assertIn("19:15", message.body)
        self.assertFalse(message.attachments)

    def test_profile_email_opt_out_keeps_the_bell(self):
        prefs = EmailPreference.get_or_create_for_user(self.member.user)
        prefs.email_profile_updates = False
        prefs.save(update_fields=["email_profile_updates"])
        notify_call_invite(self.request, self.invite, "offered")
        self.assertEqual(self.notices.get().user, self.member.user)
        self.assertFalse(mail.outbox)

    def test_suppressed_email_keeps_the_bell(self):
        EmailSuppression.objects.create(email=self.member.user.email)
        notify_call_invite(self.request, self.invite, "offered")
        self.assertEqual(self.notices.get().user, self.member.user)
        self.assertFalse(mail.outbox)

    def test_booking_notifies_both_without_disclosing_the_coachs_surname(self):
        self.coach_user.last_name = "Unshared"
        self.coach_user.save(update_fields=["last_name"])
        self.invite.slot = ScreeningSlot.objects.create(
            start_at=self.start,
            end_at=self.start + timedelta(minutes=15),
            coach=self.coach,
            submission=self.submission,
            status="booked",
        )
        self.invite.status = "booked"
        self.invite.save()
        notify_call_invite(self.request, self.invite, "offered")  # obsolete callback
        notify_call_invite(self.request, self.invite, "booked")
        self.assertEqual(self.notices.count(), 2)
        self.assertEqual(len(mail.outbox), 2)
        messages = {message.to[0]: message for message in mail.outbox}
        coach_message = messages[self.coach_user.email]
        workspace = reverse(
            "crush_lu:coach_verify_workspace",
            args=[self.member.pk],
            fragment="appointment",
        )
        self.assertIn(workspace, coach_message.body)
        self.assertEqual(self.notices.get(user=self.coach_user).link_url, workspace)
        member_message = messages[self.member.user.email]
        self.assertIn("18:15", member_message.body)
        self.assertNotIn("19:15", member_message.body)
        calendar = member_message.attachments[0].content
        if isinstance(calendar, bytes):
            calendar = calendar.decode()
        self.assertIn("BEGIN:VEVENT", calendar)
        self.assertNotIn("Unshared", calendar)
        self.assertNotIn(self.coach_user.email, calendar)
