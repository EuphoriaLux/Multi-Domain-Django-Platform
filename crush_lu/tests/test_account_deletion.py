"""
Account deletion tests for Crush.lu.

Run with: pytest crush_lu/tests/test_account_deletion.py -v
"""

from datetime import date, timedelta
from unittest.mock import patch

from django.test import TestCase, RequestFactory
from django.utils import timezone


class AccountDeletionTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        from crush_lu.models import MeetupEvent, CrushProfile

        self.factory = RequestFactory()
        self.User = get_user_model()

        self.user = self.User.objects.create_user(
            username="deleteme@example.com",
            email="deleteme@example.com",
            password="testpass123",
            first_name="Delete",
            last_name="Me",
        )

        self.other_user = self.User.objects.create_user(
            username="other@example.com",
            email="other@example.com",
            password="testpass123",
            first_name="Other",
            last_name="User",
        )

        self.event = MeetupEvent.objects.create(
            title="Deletion Test Event",
            description="Event for deletion tests",
            event_type="mixer",
            date_time=timezone.now() - timedelta(hours=2),
            location="Luxembourg",
            address="123 Test Street",
            max_participants=20,
            registration_deadline=timezone.now() - timedelta(days=3),
            is_published=True,
        )

        for user, gender in [(self.user, "M"), (self.other_user, "F")]:
            CrushProfile.objects.create(
                user=user,
                date_of_birth=date(1995, 5, 15),
                gender=gender,
                location="Luxembourg",
                is_approved=True,
                is_active=True,
            )

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_delete_full_account_removes_connections_and_messages(self, _mock_storage):
        from crush_lu.models import EventConnection, ConnectionMessage
        from crush_lu.views import delete_full_account

        connection = EventConnection.objects.create(
            event=self.event, requester=self.user, recipient=self.other_user
        )
        ConnectionMessage.objects.create(
            connection=connection, sender=self.user, message="hello"
        )

        delete_full_account(self.user)

        self.assertFalse(EventConnection.objects.exists())
        self.assertFalse(ConnectionMessage.objects.exists())

    def test_crush_user_context_handles_deleted_profile(self):
        from crush_lu.context_processors import crush_user_context

        profile = self.user.crushprofile
        profile.delete()

        request = self.factory.get("/fake-path/")
        request.user = self.user

        context = crush_user_context(request)

        self.assertNotIn("profile_completion_status", context)


class AccountErasureCompletenessTests(TestCase):
    """#1183: User-keyed personal rows must not outlive account deletion."""

    def setUp(self):
        from django.contrib.auth import get_user_model
        from crush_lu.models import CrushProfile

        User = get_user_model()
        self.user = User.objects.create_user(
            username="del@example.com",
            email="del@example.com",
            password="x",
            first_name="Del",
            last_name="Me",
        )
        self.other = User.objects.create_user(
            username="o@example.com",
            email="o@example.com",
            password="x",
        )
        for user in (self.user, self.other):
            CrushProfile.objects.create(
                user=user,
                date_of_birth=date(1995, 5, 15),
                gender="M",
                location="Luxembourg",
                is_approved=True,
                is_active=True,
            )

    def _seed(self):
        from crush_lu.models import (
            IOSAppDevice,
            Notification,
            PhoneOTP,
            PushSubscription,
            PWADeviceInstallation,
            UserBlock,
            UserReport,
        )
        from crush_lu.models.crush_connect_cycle import (
            ConnectChatMessage,
            ConnectTemporaryChat,
            ConnectWeekSession,
            ConnectWeeklyRequest,
        )

        PushSubscription.objects.create(
            user=self.user,
            endpoint="https://push.example/abc",
            p256dh_key="k",
            auth_key="a",
        )
        PhoneOTP.objects.create(
            user=self.user,
            phone_number="+352621000000",
            code_hash="h",
            expires_at=timezone.now() + timedelta(minutes=5),
        )
        PWADeviceInstallation.objects.create(
            user=self.user,
            device_fingerprint="fp",
            device_category="mobile",
        )
        Notification.objects.create(
            user=self.user,
            notification_type="x",
            title="hello",
        )
        IOSAppDevice.objects.create(user=self.user, device_token="tok")
        UserBlock.objects.create(blocker=self.user, blocked=self.other)
        UserReport.objects.create(
            reporter=self.user,
            reported_user=self.other,
            reason="spam",
        )
        session = ConnectWeekSession.objects.create(user=self.user)
        request = ConnectWeeklyRequest.objects.create(
            session=session,
            requester=self.user,
            recipient=self.other,
            expires_at=timezone.now() + timedelta(days=1),
        )
        chat = ConnectTemporaryChat.objects.create(
            request=request,
            participant_1=self.user,
            participant_2=self.other,
            expires_at=timezone.now() + timedelta(days=1),
        )
        ConnectChatMessage.objects.create(
            chat=chat,
            sender=self.user,
            message="private text",
        )
        ConnectChatMessage.objects.create(
            chat=chat,
            sender=self.other,
            message="their reply",
        )

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_full_deletion_purges_user_keyed_personal_rows(self, _storage):
        from crush_lu.models import (
            IOSAppDevice,
            Notification,
            PhoneOTP,
            PushSubscription,
            PWADeviceInstallation,
            UserBlock,
            UserReport,
        )
        from crush_lu.models.crush_connect_cycle import (
            ConnectChatMessage,
            ConnectTemporaryChat,
        )
        from crush_lu.views import delete_full_account

        self._seed()
        delete_full_account(self.user)

        for model in (
            PushSubscription,
            PhoneOTP,
            PWADeviceInstallation,
            Notification,
            IOSAppDevice,
            ConnectChatMessage,
            ConnectTemporaryChat,
        ):
            self.assertEqual(model.objects.count(), 0, model.__name__)
        # Decided 2026-10-15: blocks go with the account, reports stay.
        self.assertEqual(UserBlock.objects.count(), 0)
        self.assertEqual(UserReport.objects.count(), 1)

    def _seed_shared_records(self, third):
        """Blocks, reports and "we met" rows on both sides of the member."""
        from crush_lu.models import (
            ConfirmedEncounter,
            ConfirmedEncounterRemovalRequest,
            EventMeetingConfirmation,
            EventMeetSignal,
            MeetupEvent,
            UserBlock,
            UserReport,
        )
        from crush_lu.models.crush_connect_cycle import ConnectReport

        event = MeetupEvent.objects.create(
            title="Lobby",
            description="d",
            event_type="mixer",
            date_time=timezone.now() - timedelta(hours=2),
            location="Lux",
            address="1 Street",
            max_participants=20,
            registration_deadline=timezone.now() - timedelta(days=1),
            is_published=True,
        )
        UserBlock.objects.create(blocker=self.user, blocked=self.other)
        UserBlock.objects.create(blocker=third, blocked=self.user)
        UserBlock.objects.create(blocker=third, blocked=self.other)
        UserReport.objects.create(
            reporter=self.user,
            reported_user=self.other,
            reason="spam",
        )
        UserReport.objects.create(
            reporter=third,
            reported_user=self.user,
            reason="spam",
        )
        ConnectReport.objects.create(
            reporter=third,
            reported_user=self.user,
            reason="other",
        )
        EventMeetSignal.objects.create(
            event=event,
            sender=self.user,
            recipient=self.other,
        )
        EventMeetSignal.objects.create(
            event=event,
            sender=third,
            recipient=self.user,
        )
        EventMeetSignal.objects.create(
            event=event,
            sender=third,
            recipient=self.other,
        )
        EventMeetingConfirmation.objects.create(
            event=event,
            confirmer=self.other,
            other_user=self.user,
        )

        def encounter(a, b):
            low, high = sorted((a, b), key=lambda u: u.pk)
            return ConfirmedEncounter.objects.create(user_low=low, user_high=high)

        encounter(self.user, self.other)
        under_review = encounter(self.user, third)
        ConfirmedEncounterRemovalRequest.objects.create(
            encounter=under_review,
            requested_by=third,
            reason="safety",
        )
        encounter(self.other, third)
        return under_review

    def _assert_shared_records_handled(self, third, under_review):
        from django.db.models import Q

        from crush_lu.models import (
            ConfirmedEncounter,
            ConfirmedEncounterRemovalRequest,
            EventMeetingConfirmation,
            EventMeetSignal,
            UserBlock,
            UserReport,
        )
        from crush_lu.models.crush_connect_cycle import ConnectReport

        user = self.user
        # Blocks go in both directions; blocks between other members stay.
        self.assertFalse(
            UserBlock.objects.filter(Q(blocker=user) | Q(blocked=user)).exists()
        )
        self.assertTrue(
            UserBlock.objects.filter(blocker=third, blocked=self.other).exists()
        )
        # "We met" rows involving the member go; other members' rows stay.
        self.assertFalse(
            EventMeetSignal.objects.filter(Q(sender=user) | Q(recipient=user)).exists()
        )
        self.assertEqual(EventMeetSignal.objects.count(), 1)
        self.assertFalse(EventMeetingConfirmation.objects.exists())
        # The encounter under a removal request is a moderation record: it and
        # the request stay. The member's other encounter goes.
        self.assertEqual(
            list(
                ConfirmedEncounter.objects.filter(
                    Q(user_low=user) | Q(user_high=user)
                ).values_list("pk", flat=True)
            ),
            [under_review.pk],
        )
        self.assertEqual(ConfirmedEncounterRemovalRequest.objects.count(), 1)
        self.assertEqual(ConfirmedEncounter.objects.count(), 2)
        # Reports by and about the member are kept (safety records).
        self.assertEqual(UserReport.objects.count(), 2)
        self.assertEqual(ConnectReport.objects.count(), 1)

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_full_deletion_purges_blocks_and_we_met_records(self, _storage):
        """Decisions of 2026-10-15 (#1183)."""
        from django.contrib.auth import get_user_model

        from crush_lu.models import UserReport
        from crush_lu.views import delete_full_account

        third = get_user_model().objects.create_user(
            username="t@example.com",
            email="t@example.com",
            password="x",
        )
        under_review = self._seed_shared_records(third)
        delete_full_account(self.user)
        self._assert_shared_records_handled(third, under_review)
        # Kept reports now point only at the anonymised, inactive account.
        for report in UserReport.objects.select_related("reporter", "reported_user"):
            for party in (report.reporter, report.reported_user):
                if party.pk == self.user.pk:
                    self.assertFalse(party.is_active)
                    self.assertNotIn("del@example.com", party.email)

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_profile_only_deletion_purges_blocks_and_we_met_records(self, _storage):
        from django.contrib.auth import get_user_model

        from crush_lu.views_account import delete_crushlu_profile_only

        third = get_user_model().objects.create_user(
            username="t@example.com",
            email="t@example.com",
            password="x",
        )
        under_review = self._seed_shared_records(third)
        delete_crushlu_profile_only(self.user)
        self._assert_shared_records_handled(third, under_review)

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_erasure_does_not_touch_other_members_data(self, _storage):
        from crush_lu.models import PushSubscription
        from crush_lu.views import delete_full_account

        PushSubscription.objects.create(
            user=self.other,
            endpoint="https://push.example/keep",
            p256dh_key="k",
            auth_key="a",
        )
        delete_full_account(self.user)
        self.assertEqual(PushSubscription.objects.filter(user=self.other).count(), 1)

    def test_every_user_fk_model_is_purged_or_explicitly_retained(self):
        """A new table keyed on User must be classified, not silently kept."""
        from django.apps import apps
        from django.contrib.auth import get_user_model

        from crush_lu.views_account import (
            ACCOUNT_ERASURE_ANONYMIZE,
            ACCOUNT_ERASURE_PURGE,
            ACCOUNT_ERASURE_RETAINED,
        )

        user_model = get_user_model()
        purged = {name for name, _fields in ACCOUNT_ERASURE_PURGE}
        anonymized = {name for name, _field in ACCOUNT_ERASURE_ANONYMIZE}
        classified = purged | anonymized | set(ACCOUNT_ERASURE_RETAINED)
        self.assertFalse(purged & set(ACCOUNT_ERASURE_RETAINED))
        unclassified = []
        for model in apps.get_app_config("crush_lu").get_models():
            if model._meta.proxy:
                continue
            owns_user_row = any(
                f.is_relation and f.related_model is user_model
                for f in model._meta.concrete_fields
            )
            if owns_user_row and model.__name__ not in classified:
                unclassified.append(model.__name__)
        self.assertEqual(
            unclassified,
            [],
            "Classify these in ACCOUNT_ERASURE_PURGE or ACCOUNT_ERASURE_RETAINED "
            "(crush_lu/views_account.py)",
        )

    def test_every_other_app_user_fk_is_handled_or_deferred(self):
        """Full-account deletion covers other installed apps too."""
        from django.apps import apps
        from django.contrib.auth import get_user_model

        from crush_lu.views_account import (
            ACCOUNT_ERASURE_ANONYMIZE_OTHER_APPS,
            ACCOUNT_ERASURE_PURGE_OTHER_APPS,
        )

        handled = (
            {(app, name) for app, name, _f in ACCOUNT_ERASURE_PURGE_OTHER_APPS}
            | {(app, name) for app, name, _f in ACCOUNT_ERASURE_ANONYMIZE_OTHER_APPS}
            # Venue claims are released by _release_venue_claims.
            | {("hub", "Location")}
        )
        deferred = {
            ("hub", "SocialPost"),
            ("hub", "WhatsAppMessage"),
            ("token_blacklist", "OutstandingToken"),
            ("hub", "PartnerOnboardingStep"),
            ("onboarding", "OnboardingSession"),
            ("arborist", "ArboristLead"),
            ("arborist", "LeadEvent"),
        }
        user_model = get_user_model()
        unclassified = []
        for model in apps.get_models():
            label = model._meta.app_label
            if label in (
                "crush_lu",
                "auth",
                "admin",
                "sessions",
                "contenttypes",
                "account",
                "socialaccount",
            ):
                continue
            if model._meta.proxy:
                continue
            if (
                any(
                    f.is_relation and f.related_model is user_model
                    for f in model._meta.concrete_fields
                )
                and (label, model.__name__) not in handled | deferred
            ):
                unclassified.append(f"{label}.{model.__name__}")
        self.assertEqual(unclassified, [])

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_nullable_links_and_send_logs_are_anonymized_in_place(self, _s):
        from crush_lu.models import (
            Campaign,
            CampaignRecipient,
            Newsletter,
            NewsletterRecipient,
            ReferralAttribution,
        )
        from crush_lu.models.referrals import ReferralCode
        from crush_lu.views import delete_full_account
        from hub.models import WhatsAppMessage

        newsletter = Newsletter.objects.create(
            subject="S",
            body_html="x",
            audience="all_users",
        )
        NewsletterRecipient.objects.create(
            newsletter=newsletter,
            user=self.user,
            email="del@example.com",
            status="sent",
            error_message="bounce for del@example.com",
        )
        campaign = Campaign.objects.create(
            name="c",
            channels=["whatsapp"],
            audience="all_users",
        )
        wa = WhatsAppMessage.objects.create(
            user=self.other,
            recipient="+352621000000",
            template_name="t",
            language="en",
            parameters={"1": "Del", "2": "del@example.com"},
            status="sent",
        )
        CampaignRecipient.objects.create(
            campaign=campaign,
            channel="whatsapp",
            user=self.user,
            status="sent",
            whatsapp_message=wa,
        )
        code = ReferralCode.objects.create(referrer=self.other.crushprofile)
        ReferralAttribution.objects.create(
            referral_code=code,
            referrer=self.other.crushprofile,
            referred_user=self.user,
            ip_address="1.2.3.4",
            user_agent="UA",
            landing_path="/x",
            session_key="sk",
        )

        delete_full_account(self.user)

        nr = NewsletterRecipient.objects.get(newsletter=newsletter)
        self.assertEqual((nr.email, nr.error_message, nr.status), ("", "", "sent"))
        wa.refresh_from_db()
        self.assertEqual((wa.recipient, wa.parameters), ("", {}))
        self.assertEqual(
            CampaignRecipient.objects.get(campaign=campaign).status, "sent"
        )
        attribution = ReferralAttribution.objects.get()
        self.assertIsNone(attribution.referred_user)
        self.assertEqual((attribution.ip_address, attribution.user_agent), ("", ""))

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_full_deletion_purges_other_app_profiles_profile_only_does_not(self, _s):
        from crush_lu.views import delete_crushlu_profile_only, delete_full_account
        from entreprinder.models import EntrepreneurProfile
        from hub.models import HubProfile

        for user in (self.user, self.other):
            HubProfile.objects.create(user=user, organization="Acme")
            EntrepreneurProfile.objects.create(user=user)
        delete_crushlu_profile_only(self.user)
        self.assertTrue(HubProfile.objects.filter(user=self.user).exists())
        delete_full_account(self.user)
        self.assertFalse(HubProfile.objects.filter(user=self.user).exists())
        self.assertFalse(EntrepreneurProfile.objects.filter(user=self.user).exists())
        self.assertTrue(HubProfile.objects.filter(user=self.other).exists())

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_purged_models_files_outside_user_folder_are_deleted(self, _s):
        """JourneyGift QR codes live in public storage, not users/<id>/ (#1183)."""
        from django.core.files.base import ContentFile
        from django.core.files.storage import InMemoryStorage

        from crush_lu.models import JourneyGift
        from crush_lu.views import delete_full_account

        storage = InMemoryStorage()
        qr_name = storage.save("journey_gifts/qr/ABC123.png", ContentFile(b"png"))
        other_name = storage.save("journey_gifts/qr/KEEP.png", ContentFile(b"png"))
        gift = JourneyGift.objects.create(
            sender=self.user,
            recipient_name="R",
            date_first_met=date(2024, 1, 1),
            location_first_met="Lux",
        )
        keep = JourneyGift.objects.create(
            sender=self.other,
            recipient_name="R",
            date_first_met=date(2024, 1, 1),
            location_first_met="Lux",
        )
        JourneyGift.objects.filter(pk=gift.pk).update(qr_code_image=qr_name)
        JourneyGift.objects.filter(pk=keep.pk).update(qr_code_image=other_name)
        # A missing file must not abort the purge.
        JourneyGift.objects.create(
            sender=self.user,
            recipient_name="R2",
            qr_code_image="gone/missing.png",
            date_first_met=date(2024, 1, 1),
            location_first_met="Lux",
        )

        field = JourneyGift._meta.get_field("qr_code_image")
        with patch.object(field, "storage", storage):
            delete_full_account(self.user)

        self.assertFalse(storage.exists(qr_name))
        self.assertTrue(storage.exists(other_name))
        self.assertFalse(JourneyGift.objects.filter(sender=self.user).exists())
        self.assertTrue(JourneyGift.objects.filter(pk=keep.pk).exists())

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_severed_links_also_blank_identifying_payload(self, _s):
        from crush_lu.models import (
            EventInvitation,
            JourneyGift,
            MeetupEvent,
            SpecialUserExperience,
        )
        from crush_lu.views import delete_full_account

        event = MeetupEvent.objects.create(
            title="E",
            description="d",
            event_type="mixer",
            date_time=timezone.now() + timedelta(days=5),
            location="L",
            address="A",
            max_participants=10,
            registration_deadline=timezone.now() + timedelta(days=3),
        )
        invitation = EventInvitation.objects.create(
            event=event,
            guest_email="g@example.com",
            guest_first_name="Gus",
            guest_last_name="Guest",
            created_user=self.user,
            coach_notes="note about Gus",
        )
        special = SpecialUserExperience.objects.create(
            first_name="Gus",
            last_name="Guest",
            linked_user=self.user,
        )
        gift = JourneyGift.objects.create(
            sender=self.other,
            recipient_name="Gus",
            recipient_email="g@example.com",
            claimed_by=self.user,
            date_first_met=date(2024, 1, 1),
            location_first_met="Lux",
        )

        delete_full_account(self.user)

        invitation.refresh_from_db()
        special.refresh_from_db()
        gift.refresh_from_db()
        self.assertIsNone(invitation.created_user)
        self.assertEqual(
            (
                invitation.guest_email,
                invitation.guest_first_name,
                invitation.guest_last_name,
                invitation.coach_notes,
            ),
            ("", "", "", ""),
        )
        self.assertIsNone(special.linked_user)
        self.assertNotEqual(special.first_name, "Gus")
        self.assertNotEqual(special.last_name, "Guest")
        self.assertIsNone(gift.claimed_by)
        self.assertEqual((gift.recipient_name, gift.recipient_email), ("", ""))

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_leftover_tables_of_moved_apps_are_purged(self, _s):
        """delegations moved to power-up-platform; its tables can outlive it."""
        from django.db import connection

        from crush_lu.views import delete_full_account

        with connection.cursor() as cursor:
            cursor.execute(
                "CREATE TABLE delegations_delegationprofile "
                "(id integer PRIMARY KEY, user_id integer)"
            )
            cursor.execute(
                "CREATE TABLE delegations_accesslog "
                "(id integer PRIMARY KEY, profile_id integer)"
            )
            cursor.execute(
                "INSERT INTO delegations_delegationprofile VALUES (7, %s), (8, %s)",
                [self.user.pk, self.other.pk],
            )
            cursor.execute("INSERT INTO delegations_accesslog VALUES (1, 7), (2, 8)")
        delete_full_account(self.user)
        with connection.cursor() as cursor:
            cursor.execute("SELECT id FROM delegations_delegationprofile")
            self.assertEqual(cursor.fetchall(), [(8,)])
            cursor.execute("SELECT id FROM delegations_accesslog")
            self.assertEqual(cursor.fetchall(), [(2,)])

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_consent_is_revoked_before_anything_is_purged(self, _s):
        from crush_lu import views_account
        from crush_lu.email_helpers import can_send_email
        from crush_lu.models import EmailPreference
        from crush_lu.models.profiles import UserDataConsent

        UserDataConsent.objects.filter(user=self.user).update(
            crushlu_consent_given=True
        )
        EmailPreference.get_or_create_for_user(self.user)
        seen = {}
        real = views_account._anonymize_send_logs

        def spy(user, **kwargs):
            consent = UserDataConsent.objects.get(user=user)
            seen.setdefault(
                "state",
                (
                    consent.crushlu_consent_given,
                    consent.crushlu_banned,
                    EmailPreference.objects.filter(user=user).exists(),
                ),
            )
            return real(user, **kwargs)

        with patch.object(views_account, "_anonymize_send_logs", side_effect=spy):
            views_account.delete_crushlu_profile_only(self.user)
        self.assertEqual(seen["state"], (False, True, True))
        # Purged prefs are not resurrected for the banned account.
        self.assertFalse(can_send_email(self.user, "newsletter"))
        self.assertFalse(EmailPreference.objects.filter(user=self.user).exists())

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_user_m2m_memberships_and_quiz_rows_are_erased(self, _s):
        from crush_lu.models import MeetupEvent, QuizEvent, QuizTable
        from crush_lu.models import QuizTableMembership
        from crush_lu.views import delete_full_account
        from hub.models import HubResource

        event = MeetupEvent.objects.create(
            title="Q",
            description="d",
            event_type="mixer",
            date_time=timezone.now() + timedelta(days=5),
            location="L",
            address="A",
            max_participants=10,
            registration_deadline=timezone.now() + timedelta(days=3),
        )
        event.invited_users.add(self.user, self.other)
        resource = HubResource.objects.create(title="R")
        resource.audience.add(self.user, self.other)
        quiz = QuizEvent.objects.create(event=event, created_by=self.other)
        table = QuizTable.objects.create(quiz=quiz, table_number=1)
        QuizTableMembership.objects.create(table=table, user=self.user)
        QuizTableMembership.objects.create(table=table, user=self.other)

        delete_full_account(self.user)

        self.assertEqual(list(event.invited_users.all()), [self.other])
        self.assertEqual(list(resource.audience.all()), [self.other])
        self.assertEqual(
            list(QuizTableMembership.objects.values_list("user", flat=True)),
            [self.other.pk],
        )

    def test_every_user_m2m_relation_is_handled(self):
        from django.apps import apps
        from django.contrib.auth import get_user_model

        from crush_lu.views_account import (
            ACCOUNT_ERASURE_M2M_CRUSH,
            ACCOUNT_ERASURE_M2M_OTHER_APPS,
            ACCOUNT_ERASURE_M2M_VIA_PURGED_THROUGH,
        )

        handled = (
            set(ACCOUNT_ERASURE_M2M_CRUSH)
            | set(ACCOUNT_ERASURE_M2M_OTHER_APPS)
            | set(ACCOUNT_ERASURE_M2M_VIA_PURGED_THROUGH)
        )
        user_model = get_user_model()
        unhandled = [
            f"{m._meta.app_label}.{m.__name__}.{f.name}"
            for m in apps.get_models()
            for f in m._meta.local_many_to_many
            if f.related_model is user_model
            and (m._meta.app_label, m.__name__, f.name) not in handled
        ]
        self.assertEqual(unhandled, [])

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_two_erased_special_experiences_do_not_collide(self, _s):
        from django.contrib.auth import get_user_model
        from crush_lu.models import CrushProfile, SpecialUserExperience
        from crush_lu.views import delete_full_account

        third = get_user_model().objects.create_user(
            username="third@example.com",
            email="third@example.com",
            password="x",
        )
        CrushProfile.objects.create(
            user=third,
            date_of_birth=date(1995, 5, 15),
            gender="F",
            location="Luxembourg",
            is_approved=True,
            is_active=True,
        )
        for user, first in ((self.user, "Ann"), (third, "Bob")):
            SpecialUserExperience.objects.create(
                first_name=first,
                last_name="Same",
                linked_user=user,
            )
        delete_full_account(self.user)
        delete_full_account(third)
        rows = list(SpecialUserExperience.objects.all())
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r.linked_user_id is None for r in rows))
        self.assertEqual(len({(r.first_name, r.last_name) for r in rows}), 2)
        self.assertNotIn("Ann", {r.first_name for r in rows})

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_cache_attempt_photo_is_deleted_when_link_is_severed(self, _s):
        from django.core.files.base import ContentFile
        from django.core.files.storage import InMemoryStorage

        from crush_lu.models import CacheChallengeAttempt
        from crush_lu.views import delete_full_account

        station_attempt, challenge = self._setup_cache()
        storage = InMemoryStorage()
        name = storage.save("cache/answer.jpg", ContentFile(b"img"))
        attempt = CacheChallengeAttempt.objects.create(
            station_attempt=station_attempt,
            challenge=challenge,
            answered_by=self.user,
            photo=name,
            last_answer="secret",
        )
        field = CacheChallengeAttempt._meta.get_field("photo")
        with patch.object(field, "storage", storage):
            delete_full_account(self.user)
        attempt.refresh_from_db()
        self.assertFalse(storage.exists(name))
        self.assertFalse(attempt.photo)
        self.assertEqual(attempt.last_answer, "")
        self.assertIsNone(attempt.answered_by)

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_coach_record_is_anonymised_in_place(self, _s):
        from django.core.files.base import ContentFile
        from django.core.files.storage import InMemoryStorage

        from crush_lu.models import CoachPushSubscription, CrushCoach
        from crush_lu.views import delete_full_account

        storage = InMemoryStorage()
        name = storage.save("coaches/1/p.jpg", ContentFile(b"img"))
        coach = CrushCoach.objects.create(
            user=self.user,
            bio="about me",
            specializations="x",
            phone_number="+352621111111",
            photo=name,
            spoken_languages=["en"],
        )
        CoachPushSubscription.objects.create(
            coach=coach,
            endpoint="https://p.example/c",
            p256dh_key="k",
            auth_key="a",
        )
        field = CrushCoach._meta.get_field("photo")
        with patch.object(field, "storage", storage):
            delete_full_account(self.user)
        coach.refresh_from_db()  # row kept for referential integrity
        self.assertEqual(
            (coach.bio, coach.phone_number, coach.specializations), ("", "", "")
        )
        self.assertFalse(coach.photo)
        self.assertFalse(coach.is_active)
        self.assertFalse(storage.exists(name))
        self.assertFalse(CoachPushSubscription.objects.filter(coach=coach).exists())

    def _setup_cache(self):
        from crush_lu.models import (
            CacheChallenge,
            CacheHunt,
            CacheStation,
            CacheStationAttempt,
            CacheTeam,
            MeetupEvent,
        )

        event = MeetupEvent.objects.create(
            title="H",
            description="d",
            event_type="mixer",
            date_time=timezone.now() + timedelta(days=5),
            location="L",
            address="A",
            max_participants=10,
            registration_deadline=timezone.now() + timedelta(days=3),
        )
        hunt = CacheHunt.objects.create(
            event=event,
            title="Hunt",
            created_by=self.other,
        )
        station = CacheStation.objects.create(hunt=hunt, order=1, name="S")
        challenge = CacheChallenge.objects.create(station=station)
        team = CacheTeam.objects.create(hunt=hunt, name="T", join_code="JOIN01")
        station_attempt = CacheStationAttempt.objects.create(
            team=team,
            station=station,
        )
        return station_attempt, challenge

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_whatsapp_inbound_messages_are_anonymised_by_phone(self, _s):
        from crush_lu.models import CrushProfile, PhoneOTP
        from crush_lu.views import delete_full_account
        from hub.models import WhatsAppInboundMessage

        CrushProfile.objects.filter(user=self.user).update(
            phone_number="+352 621 111 111", phone_verified=True
        )
        PhoneOTP.objects.create(
            user=self.user,
            phone_number="+352621222222",
            code_hash="h",
            expires_at=timezone.now() + timedelta(minutes=5),
            consumed=True,
        )
        # A consumed row can just be a code superseded by a resend, and an OTP
        # can be requested for someone else's number: neither proves ownership.
        PhoneOTP.objects.create(
            user=self.user,
            phone_number="+352699999999",
            code_hash="h",
            expires_at=timezone.now() + timedelta(minutes=5),
            consumed=False,
        )

        def inbound(wa_id, number):
            return WhatsAppInboundMessage.objects.create(
                wa_message_id=wa_id,
                from_number=number,
                contact_name="Del Me",
                text="hello",
                payload={"x": 1},
                received_at=timezone.now(),
            )

        mine = inbound("wamid.1", "352621111111")
        superseded = inbound("wamid.2", "+352621222222")  # consumed != verified
        theirs = inbound("wamid.3", "352699999999")  # only an unverified OTP

        delete_full_account(self.user)

        mine.refresh_from_db()
        self.assertEqual(
            (mine.from_number, mine.contact_name, mine.text, mine.payload),
            ("erased", "", "", {}),
        )
        for row in (superseded, theirs):
            row.refresh_from_db()
            self.assertEqual((row.contact_name, row.text), ("Del Me", "hello"))

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_erased_user_pk_is_removed_from_manual_sms_batches(self, _s):
        from crush_lu.models.custom_sms import CustomSmsBatch
        from crush_lu.views import delete_crushlu_profile_only, delete_full_account

        batch = CustomSmsBatch.objects.create(
            manual_user_ids=[self.user.pk, self.other.pk],
        )
        keep = CustomSmsBatch.objects.create(manual_user_ids=[self.other.pk])
        delete_crushlu_profile_only(self.user)
        batch.refresh_from_db()
        self.assertEqual(batch.manual_user_ids, [self.other.pk])
        delete_full_account(self.user)  # second path stays idempotent
        keep.refresh_from_db()
        self.assertEqual(keep.manual_user_ids, [self.other.pk])

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_final_sweep_cleans_receipts_written_during_the_purge(self, _s):
        """A receipt written by an in-flight sender mid-purge is blanked."""
        from crush_lu import views_account
        from crush_lu.models import Newsletter, NewsletterRecipient

        newsletter = Newsletter.objects.create(
            subject="S",
            body_html="x",
            audience="all_users",
        )
        real = views_account._remove_user_from_id_lists

        def late_receipt(user):
            NewsletterRecipient.objects.update_or_create(
                newsletter=newsletter,
                user=user,
                defaults={"email": "del@example.com", "status": "sent"},
            )
            return real(user)

        with patch.object(
            views_account, "_remove_user_from_id_lists", side_effect=late_receipt
        ):
            views_account.delete_crushlu_profile_only(self.user, full_account=True)
        # Full-account deletion anonymises the User, so the row stays, blank.
        row = NewsletterRecipient.objects.get(newsletter=newsletter)
        self.assertEqual((row.status, row.email), ("sent", ""))

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_final_sweep_removes_late_receipts_on_profile_only_deletion(self, _s):
        """The User stays real there, so a late receipt's link must go too."""
        from crush_lu import views_account
        from crush_lu.models import Newsletter, NewsletterRecipient

        newsletter = Newsletter.objects.create(
            subject="S",
            body_html="x",
            audience="all_users",
        )
        real = views_account._remove_user_from_id_lists

        def late_receipt(user):
            NewsletterRecipient.objects.update_or_create(
                newsletter=newsletter,
                user=user,
                defaults={"email": "del@example.com", "status": "sent"},
            )
            return real(user)

        with patch.object(
            views_account, "_remove_user_from_id_lists", side_effect=late_receipt
        ):
            views_account.delete_crushlu_profile_only(self.user)
        self.assertFalse(
            NewsletterRecipient.objects.filter(newsletter=newsletter).exists()
        )


class NewsletterReceiptErasureTests(TestCase):
    """Receipts never keep the address after deletion (#1184 race)."""

    def setUp(self):
        from django.contrib.auth import get_user_model
        from crush_lu.models import CrushProfile, Newsletter

        self.user = get_user_model().objects.create_user(
            username="nr@example.com",
            email="nr@example.com",
            password="x",
        )
        CrushProfile.objects.create(
            user=self.user,
            date_of_birth=date(1995, 5, 15),
            gender="M",
            location="Luxembourg",
            is_approved=True,
            is_active=True,
        )
        self.newsletter = Newsletter.objects.create(
            subject="S",
            body_html="x",
            audience="all_users",
        )

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_receipt_written_before_deletion_is_blanked(self, _s):
        from crush_lu.models import NewsletterRecipient
        from crush_lu.models.profiles import UserDataConsent
        from crush_lu.newsletter_service import write_receipt
        from crush_lu.views import delete_crushlu_profile_only

        UserDataConsent.objects.filter(user=self.user).update(
            crushlu_consent_given=True
        )
        write_receipt(self.newsletter, self.user, {"status": "sent"})
        self.assertEqual(NewsletterRecipient.objects.get().email, "nr@example.com")
        # Full-account path: the User is anonymised, so the row is kept blank.
        delete_crushlu_profile_only(self.user, full_account=True)
        row = NewsletterRecipient.objects.get()
        self.assertEqual((row.status, row.email), ("sent", ""))

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_receipt_is_never_created_after_revocation(self, _s):
        from crush_lu.models import NewsletterRecipient
        from crush_lu.newsletter_service import write_receipt
        from crush_lu.views import delete_crushlu_profile_only

        delete_crushlu_profile_only(self.user)
        result = write_receipt(self.newsletter, self.user, {"status": "sent"})
        # A late writer must not restore the (severed) user link.
        self.assertFalse(result.allowed)
        self.assertFalse(NewsletterRecipient.objects.exists())


class ConsentAndCoachErasureTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        from crush_lu.models import CrushProfile

        self.user = get_user_model().objects.create_user(
            username="cc@example.com",
            email="cc@example.com",
            password="x",
        )
        CrushProfile.objects.create(
            user=self.user,
            date_of_birth=date(1995, 5, 15),
            gender="M",
            location="Luxembourg",
            is_approved=True,
            is_active=True,
        )

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_full_deletion_sanitises_identity_layer_consent(self, _s):
        from crush_lu.models.profiles import UserDataConsent
        from crush_lu.views import delete_full_account

        UserDataConsent.objects.filter(user=self.user).update(
            powerup_consent_given=True,
            powerup_consent_date=timezone.now(),
            powerup_consent_ip="1.2.3.4",
            marketing_consent=True,
            marketing_consent_date=timezone.now(),
            crushlu_consent_given=True,
            crushlu_consent_ip="1.2.3.4",
        )
        delete_full_account(self.user)
        consent = UserDataConsent.objects.get(user=self.user)
        self.assertFalse(consent.powerup_consent_given)
        self.assertIsNone(consent.powerup_consent_date)
        self.assertIsNone(consent.powerup_consent_ip)
        self.assertFalse(consent.marketing_consent)
        self.assertIsNone(consent.marketing_consent_date)
        self.assertFalse(consent.crushlu_consent_given)
        self.assertIsNone(consent.crushlu_consent_ip)
        self.assertTrue(consent.crushlu_banned)  # minimal audit record kept

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_profile_only_deletion_keeps_identity_layer_consent(self, _s):
        from crush_lu.models.profiles import UserDataConsent
        from crush_lu.views import delete_crushlu_profile_only

        UserDataConsent.objects.filter(user=self.user).update(
            powerup_consent_given=True,
            powerup_consent_ip="1.2.3.4",
        )
        from django.contrib.auth import get_user_model

        fresh = get_user_model().objects.get(pk=self.user.pk)
        delete_crushlu_profile_only(fresh)
        consent = UserDataConsent.objects.get(user=self.user)
        self.assertTrue(consent.powerup_consent_given)
        self.assertEqual(consent.powerup_consent_ip, "1.2.3.4")

    def test_every_consent_and_coach_field_is_classified(self):
        from crush_lu.models import CrushCoach
        from crush_lu.models.profiles import UserDataConsent
        from crush_lu.views_account import (
            ACCOUNT_ERASURE_COACH_RESET,
            ACCOUNT_ERASURE_COACH_RETAINED,
            ACCOUNT_ERASURE_CONSENT_RETAINED,
            ACCOUNT_ERASURE_CONSENT_SANITIZED,
        )

        consent_fields = {f.name for f in UserDataConsent._meta.concrete_fields}
        classified = set(ACCOUNT_ERASURE_CONSENT_SANITIZED) | set(
            ACCOUNT_ERASURE_CONSENT_RETAINED
        )
        self.assertEqual(consent_fields - classified, set())
        self.assertEqual(classified - consent_fields, set())
        coach_fields = {f.name for f in CrushCoach._meta.concrete_fields}
        classified = set(ACCOUNT_ERASURE_COACH_RESET) | set(
            ACCOUNT_ERASURE_COACH_RETAINED
        )
        self.assertEqual(coach_fields - classified, set())
        self.assertEqual(classified - coach_fields, set())

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_coach_scheduling_state_is_reset(self, _s):
        from crush_lu.models import CrushCoach
        from crush_lu.views import delete_full_account

        coach = CrushCoach.objects.create(
            user=self.user,
            bio="x",
            working_mode="scheduled",
            is_away=True,
            away_until=timezone.now() + timedelta(days=3),
        )
        delete_full_account(self.user)
        coach.refresh_from_db()
        self.assertEqual(coach.working_mode, "spontaneous")
        self.assertFalse(coach.is_away)
        self.assertIsNone(coach.away_until)


class Round8ErasureTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        from crush_lu.models import CrushProfile

        self.user = get_user_model().objects.create_user(
            username="r8@example.com",
            email="r8@example.com",
            password="x",
        )
        CrushProfile.objects.create(
            user=self.user,
            date_of_birth=date(1995, 5, 15),
            gender="M",
            location="Luxembourg",
            is_approved=True,
            is_active=True,
        )

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_refund_reminder_survives_profile_only_deletion_not_full(self, _s):
        from crush_lu.email_helpers import can_send_email
        from crush_lu.views import delete_crushlu_profile_only, delete_full_account

        delete_crushlu_profile_only(self.user)
        # Banned for marketing, but the refund-right notice still goes out.
        self.assertTrue(can_send_email(self.user, "crush_credit_expiry"))
        self.assertFalse(can_send_email(self.user, "newsletter"))
        self.assertFalse(can_send_email(self.user, "event_reminders"))
        delete_full_account(self.user)
        self.assertFalse(can_send_email(self.user, "crush_credit_expiry"))

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_email_delivery_records_are_sanitised_suppression_stays_effective(self, _s):
        from allauth.account.models import EmailAddress

        from crush_lu.models import EmailBounceEvent, EmailSuppression
        from crush_lu.views import delete_full_account

        # Only a VERIFIED address keys the erasure of delivery records.
        EmailAddress.objects.create(
            user=self.user,
            email=self.user.email,
            verified=True,
            primary=True,
        )
        EmailSuppression.objects.create(
            email="r8@example.com", diagnostic="550 r8@example.com"
        )
        EmailSuppression.objects.create(email="other@example.com", diagnostic="keep")
        EmailBounceEvent.objects.create(
            source_message_id="m1",
            recipient="R8@example.com",
            subject="Undeliverable: hi r8",
            diagnostic="550 r8@example.com",
        )
        delete_full_account(self.user)
        mine = EmailSuppression.objects.get(email="r8@example.com")
        self.assertEqual(mine.diagnostic, "")
        self.assertTrue(mine.is_active)  # still protects against re-sending
        self.assertEqual(
            EmailSuppression.objects.get(email="other@example.com").diagnostic, "keep"
        )
        event = EmailBounceEvent.objects.get()
        self.assertEqual(
            (event.recipient, event.subject, event.diagnostic), ("", "", "")
        )
        self.assertEqual(event.classification, "unknown")

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_whatsapp_message_linked_after_erasure_is_sanitised(self, _s):
        """A send in flight during deletion must not attach phone/params."""
        from crush_lu.models import Campaign
        from crush_lu.services.campaigns import CHANNEL_ADAPTERS
        from hub.models import WhatsAppMessage

        campaign = Campaign.objects.create(
            name="c",
            channels=["whatsapp"],
            audience="all_users",
        )
        message = WhatsAppMessage.objects.create(
            user=self.user,
            recipient="+352621000001",
            template_name="t",
            language="en",
            parameters={"1": "r8@example.com"},
            status="sent",
            status_history=[{"error_message": "+352621000001"}],
        )
        # Consent is gone (deletion committed) when the send returns.
        from crush_lu.models.profiles import UserDataConsent

        UserDataConsent.objects.filter(user=self.user).update(
            crushlu_consent_given=False, crushlu_banned=True
        )
        CHANNEL_ADAPTERS["whatsapp"]._record(
            campaign, self.user, "sent", message=message, error="boom +352621000001"
        )
        message.refresh_from_db()
        self.assertEqual(
            (message.recipient, message.parameters, message.status_history),
            ("", {}, []),
        )
        from crush_lu.models import CampaignRecipient

        # The message is sanitised and no receipt is created once consent is gone.
        self.assertFalse(CampaignRecipient.objects.exists())

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_oauth_state_rows_are_deleted_and_scalar_ids_are_audited(self, _s):
        from django.apps import apps
        from django.db import models as dj_models

        from crush_lu.models import OAuthState
        from crush_lu.views import delete_full_account
        from crush_lu.views_account import ACCOUNT_ERASURE_SCALAR_USER_IDS

        OAuthState.objects.create(
            state_id="s1",
            state_data="{}",
            auth_user_id=self.user.pk,
            expires_at=timezone.now() + timedelta(minutes=5),
            ip_address="1.2.3.4",
            user_agent="UA",
        )
        OAuthState.objects.create(
            state_id="s2",
            state_data="{}",
            auth_user_id=self.user.pk + 99,
            expires_at=timezone.now() + timedelta(minutes=5),
        )
        delete_full_account(self.user)
        self.assertEqual(
            list(OAuthState.objects.values_list("state_id", flat=True)), ["s2"]
        )

        handled = {(a, m, f) for a, m, f in ACCOUNT_ERASURE_SCALAR_USER_IDS}
        scalar = {
            (m._meta.app_label, m.__name__, f.name)
            for m in apps.get_models()
            for f in m._meta.concrete_fields
            if not f.is_relation
            and isinstance(f, (dj_models.IntegerField, dj_models.CharField))
            and (f.name.endswith("user_id") or f.name == "auth_user_id")
        }
        self.assertEqual(scalar - handled, set())

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_special_experience_journey_graph_and_files_are_erased(self, _s):
        from django.core.files.base import ContentFile
        from django.core.files.storage import InMemoryStorage

        from crush_lu.models import (
            AdventCalendar,
            JourneyConfiguration,
            SpecialUserExperience,
        )
        from crush_lu.views import delete_full_account

        storage = InMemoryStorage()
        bg = storage.save("advent_backgrounds/bg.jpg", ContentFile(b"img"))
        special = SpecialUserExperience.objects.create(
            first_name="Ann",
            last_name="Z",
            linked_user=self.user,
            custom_welcome_title="For Ann",
            custom_landing_url="https://x/ann",
        )
        journey = JourneyConfiguration.objects.create(
            special_experience=special,
            journey_name="Ann journey",
            final_message="Dear Ann",
        )
        AdventCalendar.objects.create(
            journey=journey,
            year=2026,
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 24),
            calendar_title="Ann advent",
            background_image=bg,
        )
        field = AdventCalendar._meta.get_field("background_image")
        with patch.object(field, "storage", storage):
            delete_full_account(self.user)
        special.refresh_from_db()
        self.assertEqual(
            (special.custom_welcome_title, special.custom_landing_url), ("", "")
        )
        self.assertFalse(JourneyConfiguration.objects.exists())
        self.assertFalse(AdventCalendar.objects.exists())
        self.assertFalse(storage.exists(bg))


class Round9ErasureTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        from crush_lu.models import CrushProfile

        User = get_user_model()
        self.user = User.objects.create_user(
            username="r9@example.com",
            email="r9@example.com",
            password="x",
        )
        self.sender = User.objects.create_user(
            username="sender9@example.com",
            email="sender9@example.com",
            password="x",
        )
        for u in (self.user, self.sender):
            CrushProfile.objects.create(
                user=u,
                date_of_birth=date(1995, 5, 15),
                gender="M",
                location="Luxembourg",
                is_approved=True,
                is_active=True,
            )

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_claimed_gift_media_and_personal_details_are_erased(self, _s):
        from django.core.files.base import ContentFile
        from django.core.files.storage import InMemoryStorage

        from crush_lu.models import JourneyGift
        from crush_lu.views import delete_full_account

        storage = InMemoryStorage()
        photo = storage.save("journey_gifts/c1.jpg", ContentFile(b"x"))
        audio = storage.save("journey_gifts/a.mp3", ContentFile(b"x"))
        gift = JourneyGift.objects.create(
            sender=self.sender,
            recipient_name="R9",
            claimed_by=self.user,
            sender_message="From the sender",
            date_first_met=date(2024, 3, 3),
            location_first_met="Cafe Rue X",
            chapter1_image=photo,
            chapter4_audio=audio,
        )
        with patch.object(
            JourneyGift._meta.get_field("chapter1_image"), "storage", storage
        ), patch.object(
            JourneyGift._meta.get_field("chapter4_audio"), "storage", storage
        ):
            delete_full_account(self.user)
        gift.refresh_from_db()
        self.assertFalse(storage.exists(photo))
        self.assertFalse(storage.exists(audio))
        self.assertEqual((gift.chapter1_image.name, gift.chapter4_audio.name), ("", ""))
        self.assertEqual((gift.location_first_met, gift.recipient_name), ("", ""))
        self.assertEqual(gift.date_first_met, gift.created_at.date())
        self.assertEqual(gift.sender_message, "From the sender")
        self.assertIsNone(gift.claimed_by)

    def test_whatsapp_link_is_serialised_with_the_consent_lock(self):
        """Revoked between the recheck and the link => stored message is blank."""
        from crush_lu.models import Campaign, CampaignRecipient
        from crush_lu.models.profiles import UserDataConsent
        from crush_lu.services import campaigns
        from hub.models import WhatsAppMessage

        campaign = Campaign.objects.create(
            name="c",
            channels=["whatsapp"],
            audience="all_users",
        )
        message = WhatsAppMessage.objects.create(
            user=self.sender,
            recipient="+352621000009",
            template_name="t",
            language="en",
            parameters={"1": "r9"},
            status="sent",
        )
        UserDataConsent.objects.filter(user=self.user).update(
            crushlu_consent_given=True
        )
        real = campaigns.newsletter_service.locked_consent_holds

        def revoke_then_lock(user):
            UserDataConsent.objects.filter(user=user).update(
                crushlu_consent_given=False, crushlu_banned=True
            )
            return real(user)

        with patch.object(
            campaigns.newsletter_service,
            "locked_consent_holds",
            side_effect=revoke_then_lock,
        ):
            campaigns.CHANNEL_ADAPTERS["whatsapp"]._record(
                campaign, self.user, "sent", message=message
            )
        message.refresh_from_db()
        self.assertEqual((message.recipient, message.parameters), ("", {}))
        # Sanitised, and never linked: no receipt is created once consent is gone.
        self.assertFalse(CampaignRecipient.objects.exists())


class Round10ErasureTests(TestCase):
    """Codex round on #1225: spark payload, verified-only addresses, pending rows."""

    def setUp(self):
        from allauth.account.models import EmailAddress
        from django.contrib.auth import get_user_model
        from crush_lu.models import CrushProfile, MeetupEvent

        User = get_user_model()
        self.user = User.objects.create_user(
            username="del@example.com",
            email="del@example.com",
            password="x",
        )
        self.other = User.objects.create_user(
            username="o@example.com",
            email="o@example.com",
            password="x",
        )
        for user in (self.user, self.other):
            CrushProfile.objects.create(
                user=user,
                date_of_birth=date(1995, 5, 15),
                gender="M",
                location="Luxembourg",
            )
        EmailAddress.objects.create(
            user=self.user,
            email="del@example.com",
            verified=True,
            primary=True,
        )
        self.event = MeetupEvent.objects.create(
            title="E",
            description="d",
            event_type="mixer",
            date_time=timezone.now() + timedelta(days=5),
            location="L",
            address="A",
            max_participants=10,
            registration_deadline=timezone.now() + timedelta(days=3),
        )

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_received_spark_payload_and_media_are_erased(self, _s):
        from django.core.files.base import ContentFile
        from django.core.files.storage import InMemoryStorage

        from crush_lu.models import CrushSpark
        from crush_lu.views import delete_full_account

        storage = InMemoryStorage()
        name = storage.save("sparks/c1.png", ContentFile(b"img"))
        spark = CrushSpark.objects.create(
            event=self.event,
            sender=self.other,
            recipient=self.user,
            sender_description="tall, red scarf",
            coach_notes="shy",
            sender_message="sender-authored",
        )
        CrushSpark.objects.filter(pk=spark.pk).update(chapter1_image=name)

        field = CrushSpark._meta.get_field("chapter1_image")
        with patch.object(field, "storage", storage):
            delete_full_account(self.user)

        spark.refresh_from_db()
        self.assertIsNone(spark.recipient)
        self.assertEqual((spark.sender_description, spark.coach_notes), ("", ""))
        self.assertFalse(spark.chapter1_image)
        self.assertFalse(storage.exists(name))
        self.assertEqual(spark.sender_message, "sender-authored")

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_pending_invitation_and_gift_for_verified_address_are_blanked(self, _s):
        from crush_lu.models import EventInvitation, JourneyGift
        from crush_lu.views import delete_full_account

        invitation = EventInvitation.objects.create(
            event=self.event,
            guest_email="Del@Example.com",
            guest_first_name="Del",
            guest_last_name="Me",
            coach_notes="n",
        )
        gift = JourneyGift.objects.create(
            sender=self.other,
            recipient_name="Del",
            recipient_email="del@example.com",
            date_first_met=date(2024, 1, 1),
            location_first_met="Lux",
        )

        delete_full_account(self.user)

        invitation.refresh_from_db()
        gift.refresh_from_db()
        self.assertEqual(
            (
                invitation.guest_email,
                invitation.guest_first_name,
                invitation.guest_last_name,
                invitation.coach_notes,
            ),
            ("", "", "", ""),
        )
        self.assertEqual(
            (gift.recipient_name, gift.recipient_email, gift.location_first_met),
            ("", "", ""),
        )
        self.assertEqual(gift.date_first_met, gift.created_at.date())

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_unverified_secondary_address_does_not_key_erasure(self, _s):
        from allauth.account.models import EmailAddress

        from crush_lu.models import EmailBounceEvent, EventInvitation
        from crush_lu.views import delete_full_account

        # Someone else's mailbox, added but never verified.
        EmailAddress.objects.create(
            user=self.user,
            email="victim@example.com",
            verified=False,
        )
        invitation = EventInvitation.objects.create(
            event=self.event,
            guest_email="victim@example.com",
            guest_first_name="Vic",
            guest_last_name="Tim",
        )
        bounce = EmailBounceEvent.objects.create(
            source_message_id="m1",
            recipient="victim@example.com",
            subject="s",
            diagnostic="d",
        )

        delete_full_account(self.user)

        invitation.refresh_from_db()
        bounce.refresh_from_db()
        self.assertEqual(invitation.guest_email, "victim@example.com")
        self.assertEqual(bounce.recipient, "victim@example.com")

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_pending_gift_media_is_deleted_before_blanking(self, _s):
        from django.core.files.base import ContentFile
        from django.core.files.storage import InMemoryStorage

        from crush_lu.models import JourneyGift
        from crush_lu.views import delete_full_account

        storage = InMemoryStorage()
        name = storage.save("journey_gifts/qr/PEND.png", ContentFile(b"png"))
        gift = JourneyGift.objects.create(
            sender=self.other,
            recipient_name="Del",
            recipient_email="del@example.com",
            date_first_met=date(2024, 1, 1),
            location_first_met="Lux",
        )
        JourneyGift.objects.filter(pk=gift.pk).update(qr_code_image=name)

        field = JourneyGift._meta.get_field("qr_code_image")
        with patch.object(field, "storage", storage):
            delete_full_account(self.user)

        gift.refresh_from_db()
        self.assertFalse(gift.qr_code_image)
        self.assertFalse(storage.exists(name))

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_failed_full_deletion_stays_retryable_until_it_finishes(self, _s):
        from crush_lu.models.profiles import UserDataConsent
        from crush_lu.views import delete_full_account

        UserDataConsent.objects.update_or_create(
            user=self.user, defaults={"crushlu_consent_given": True}
        )
        with patch(
            "crush_lu.views_account._purge_other_apps_personal_data",
            side_effect=RuntimeError("boom"),
        ):
            with self.assertRaises(RuntimeError):
                delete_full_account(self.user)

        consent = UserDataConsent.objects.get(user=self.user)
        self.assertTrue(consent.crushlu_banned)
        # ConsentMiddleware only lets the retry endpoints through for this.
        self.assertEqual(consent.crushlu_ban_reason, "deletion_in_progress")

        delete_full_account(self.user)
        consent.refresh_from_db()
        self.assertEqual(consent.crushlu_ban_reason, "user_deletion")

    def test_legacy_consent_confirm_opt_in_enables_newsletters_too(self):
        from django.core.cache import cache
        from django.test import Client

        from crush_lu.models import EmailPreference
        from crush_lu.newsletter_service import newsletter_opted_in_user_ids

        cache.clear()
        EmailPreference.objects.update_or_create(
            user=self.user,
            defaults={"email_marketing": False, "email_newsletter": False},
        )
        client = Client()
        client.force_login(self.user)

        response = client.post(
            "/en/consent/confirm/",
            {"crushlu_consent": "on", "marketing_consent": "on"},
            HTTP_HOST="crush.lu",
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn(self.user.pk, set(newsletter_opted_in_user_ids()))

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_storage_failure_fails_the_erasure_and_keeps_the_reference(self, _s):
        from django.core.files.storage import InMemoryStorage

        from crush_lu.models import JourneyGift
        from crush_lu.views_account import StorageErasureError
        from crush_lu.views import delete_full_account

        storage = InMemoryStorage()
        gift = JourneyGift.objects.create(
            sender=self.user,
            recipient_name="R",
            date_first_met=date(2024, 1, 1),
            location_first_met="Lux",
        )
        JourneyGift.objects.filter(pk=gift.pk).update(
            qr_code_image="journey_gifts/qr/STUCK.png"
        )
        field = JourneyGift._meta.get_field("qr_code_image")
        with patch.object(field, "storage", storage), patch.object(
            storage, "delete", side_effect=OSError("azure unavailable")
        ):
            with self.assertRaises(StorageErasureError):
                delete_full_account(self.user)

        # The row (and so the key that locates the file) survives for a retry.
        gift.refresh_from_db()
        self.assertEqual(gift.qr_code_image.name, "journey_gifts/qr/STUCK.png")

    @patch("crush_lu.storage.delete_user_storage", return_value=(False, 0))
    def test_failed_user_storage_sweep_fails_the_erasure(self, _s):
        from crush_lu.views_account import StorageErasureError
        from crush_lu.views import delete_crushlu_profile_only

        with self.assertRaises(StorageErasureError):
            delete_crushlu_profile_only(self.user)


class FollowupErasureTests(TestCase):
    """Codex findings left open on the merged #1225 (#1183)."""

    def setUp(self):
        from allauth.account.models import EmailAddress
        from django.contrib.auth import get_user_model
        from django.core.cache import cache
        from crush_lu.models import CrushProfile, MeetupEvent

        cache.clear()
        User = get_user_model()
        self.user = User.objects.create_user(
            username="fu@example.com",
            email="fu@example.com",
            password="x",
            first_name="Fu",
            last_name="Ture",
        )
        self.other = User.objects.create_user(
            username="fo@example.com",
            email="fo@example.com",
            password="x",
        )
        for user in (self.user, self.other):
            CrushProfile.objects.create(
                user=user,
                date_of_birth=date(1995, 5, 15),
                gender="M",
                location="Luxembourg",
            )
        EmailAddress.objects.create(
            user=self.user,
            email="fu@example.com",
            verified=True,
            primary=True,
        )
        self.event = MeetupEvent.objects.create(
            title="E",
            description="d",
            event_type="mixer",
            date_time=timezone.now() + timedelta(days=5),
            location="L",
            address="A",
            max_participants=10,
            registration_deadline=timezone.now() + timedelta(days=3),
        )

    # 1 -- fallible storage cleanup happens before the account is deactivated
    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_pending_gift_storage_failure_leaves_the_account_able_to_retry(self, _s):
        from django.core.files.storage import InMemoryStorage

        from crush_lu.models import JourneyGift
        from crush_lu.models.profiles import UserDataConsent
        from crush_lu.views_account import StorageErasureError
        from crush_lu.views import delete_full_account

        storage = InMemoryStorage()
        gift = JourneyGift.objects.create(
            sender=self.other,
            recipient_name="Fu",
            recipient_email="fu@example.com",
            date_first_met=date(2024, 1, 1),
            location_first_met="Lux",
        )
        JourneyGift.objects.filter(pk=gift.pk).update(
            qr_code_image="journey_gifts/qr/PEND.png"
        )
        field = JourneyGift._meta.get_field("qr_code_image")
        with patch.object(field, "storage", storage), patch.object(
            storage, "delete", side_effect=OSError("azure unavailable")
        ):
            with self.assertRaises(StorageErasureError):
                delete_full_account(self.user)

        self.user.refresh_from_db()
        # Still able to sign in and retry: not anonymised, not deactivated.
        self.assertTrue(self.user.is_active)
        self.assertEqual(self.user.email, "fu@example.com")
        self.assertEqual(
            UserDataConsent.objects.get(user=self.user).crushlu_ban_reason,
            "deletion_in_progress",
        )

    # 2 -- profile-only deletion severs the send-log links
    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_profile_only_deletion_removes_recipient_links(self, _s):
        from crush_lu.models import (
            Campaign,
            CampaignRecipient,
            Newsletter,
            NewsletterRecipient,
        )
        from crush_lu.views import delete_crushlu_profile_only

        newsletter = Newsletter.objects.create(subject="s", body_html="b")
        NewsletterRecipient.objects.create(
            newsletter=newsletter,
            user=self.user,
            email="fu@example.com",
            status="sent",
        )
        NewsletterRecipient.objects.create(
            newsletter=newsletter,
            user=self.other,
            email="fo@example.com",
            status="sent",
        )
        campaign = Campaign.objects.create(
            name="c",
            channels=["email"],
            audience="all_users",
        )
        CampaignRecipient.objects.create(
            campaign=campaign,
            channel="email",
            user=self.user,
            status="sent",
        )

        delete_crushlu_profile_only(self.user)

        self.assertFalse(NewsletterRecipient.objects.filter(user=self.user).exists())
        self.assertFalse(CampaignRecipient.objects.filter(user=self.user).exists())
        self.assertTrue(NewsletterRecipient.objects.filter(user=self.other).exists())

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_full_deletion_keeps_anonymised_recipient_rows(self, _s):
        from crush_lu.models import Newsletter, NewsletterRecipient
        from crush_lu.views import delete_full_account

        newsletter = Newsletter.objects.create(subject="s", body_html="b")
        NewsletterRecipient.objects.create(
            newsletter=newsletter,
            user=self.user,
            email="fu@example.com",
            status="sent",
        )

        delete_full_account(self.user)

        row = NewsletterRecipient.objects.get(user=self.user)
        self.assertEqual((row.email, row.status), ("", "sent"))

    # 3 -- the master opt-out survives profile-only deletion
    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_master_opt_out_survives_profile_only_deletion(self, _s):
        from crush_lu.email_helpers import can_send_email
        from crush_lu.models import EmailPreference
        from crush_lu.views import delete_crushlu_profile_only

        EmailPreference.objects.update_or_create(
            user=self.user, defaults={"unsubscribed_all": True}
        )

        delete_crushlu_profile_only(self.user)

        self.assertTrue(
            EmailPreference.objects.filter(
                user=self.user, unsubscribed_all=True
            ).exists()
        )
        self.assertFalse(can_send_email(self.user, "crush_credit_expiry"))

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_refund_notice_does_not_recreate_default_preferences(self, _s):
        from crush_lu.email_helpers import can_send_email
        from crush_lu.models import EmailPreference
        from crush_lu.views import delete_crushlu_profile_only

        delete_crushlu_profile_only(self.user)
        self.assertFalse(EmailPreference.objects.filter(user=self.user).exists())

        self.assertTrue(can_send_email(self.user, "crush_credit_expiry"))
        self.assertFalse(EmailPreference.objects.filter(user=self.user).exists())

    # 4 -- bounce detail is decided under a lock held through the write
    def test_bounce_detail_check_locks_the_matching_user(self):
        from unittest.mock import patch as _patch

        from django.db.models.query import QuerySet

        from crush_lu.services.email_bounces import _belongs_to_live_account

        calls = []
        real = QuerySet.select_for_update

        def spy(qs, *args, **kwargs):
            calls.append(kwargs)
            return real(qs, *args, **kwargs)

        with _patch.object(QuerySet, "select_for_update", spy):
            self.assertTrue(_belongs_to_live_account("fu@example.com", lock=True))

        self.assertEqual(calls, [{"of": ("self",)}])

    def test_bounce_for_an_account_erased_before_the_check_stores_no_detail(self):
        from crush_lu.services.email_bounces import _belongs_to_live_account
        from crush_lu.views import delete_full_account

        with patch("crush_lu.storage.delete_user_storage", return_value=(True, 0)):
            delete_full_account(self.user)

        self.assertFalse(_belongs_to_live_account("fu@example.com", lock=True))

    # 5 -- a late inbound webhook is stored sanitised
    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_late_inbound_message_from_an_erased_number_is_sanitised(self, _s):
        from crush_lu.models import CrushProfile
        from crush_lu.views import delete_full_account
        from hub.models import ErasedPhoneNumber, WhatsAppInboundMessage
        from hub.views_whatsapp import WhatsAppWebhookView

        CrushProfile.objects.filter(user=self.user).update(
            phone_number="+352 621 555 555", phone_verified=True
        )
        delete_full_account(self.user)
        self.assertTrue(ErasedPhoneNumber.is_erased("+352621555555"))
        # The number itself is never stored, only a keyed digest.
        self.assertFalse(
            ErasedPhoneNumber.objects.filter(digest__contains="352621555555").exists()
        )

        WhatsAppWebhookView()._store_inbound(
            {
                "id": "wamid.late",
                "from": "352621555555",
                "type": "text",
                "text": {"body": "hello again"},
                "timestamp": "1790000000",
            },
            {"352621555555": "Fu Ture"},
        )

        row = WhatsAppInboundMessage.objects.get(wa_message_id="wamid.late")
        self.assertEqual(
            (row.from_number, row.contact_name, row.text, row.payload),
            ("erased", "", "", {}),
        )

    def test_inbound_message_from_an_unrelated_number_is_stored_normally(self):
        from hub.models import WhatsAppInboundMessage
        from hub.views_whatsapp import WhatsAppWebhookView

        WhatsAppWebhookView()._store_inbound(
            {
                "id": "wamid.ok",
                "from": "352621000999",
                "type": "text",
                "text": {"body": "hi"},
                "timestamp": "1790000000",
            },
            {"352621000999": "Someone"},
        )

        row = WhatsAppInboundMessage.objects.get(wa_message_id="wamid.ok")
        self.assertEqual((row.from_number, row.text), ("352621000999", "hi"))

    # 6 -- WhatsApp messages sent straight from the Hub CRM
    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_direct_outbound_whatsapp_messages_are_sanitised_by_recipient(self, _s):
        from crush_lu.models import CrushProfile
        from crush_lu.views import delete_full_account
        from hub.models import WhatsAppMessage

        CrushProfile.objects.filter(user=self.user).update(
            phone_number="+352 621 777 777", phone_verified=True
        )
        mine = WhatsAppMessage.objects.create(
            user=self.other,
            recipient="+352621777777",
            template_name="t",
            language="en",
            parameters={"1": "Fu"},
            status="sent",
            status_history=[{"error_message": "+352621777777"}],
        )
        theirs = WhatsAppMessage.objects.create(
            user=self.other,
            recipient="+352621000111",
            template_name="t",
            language="en",
            parameters={"1": "X"},
            status="sent",
        )

        delete_full_account(self.user)

        mine.refresh_from_db()
        theirs.refresh_from_db()
        self.assertEqual(
            (mine.recipient, mine.parameters, mine.status_history), ("", {}, [])
        )
        # Sender and audit fields stay.
        self.assertEqual((mine.user_id, mine.template_name), (self.other.pk, "t"))
        self.assertEqual(theirs.recipient, "+352621000111")

    # --- round 2 of Codex on #1234 -------------------------------------------
    @patch("crush_lu.storage.delete_user_storage", return_value=(False, 0))
    def test_erased_number_is_persisted_even_if_profile_deletion_fails(self, _s):
        from crush_lu.models import CrushProfile
        from crush_lu.views_account import StorageErasureError
        from crush_lu.views import delete_full_account
        from hub.models import ErasedPhoneNumber, WhatsAppInboundMessage

        CrushProfile.objects.filter(user=self.user).update(
            phone_number="+352 621 333 333", phone_verified=True
        )
        inbound = WhatsAppInboundMessage.objects.create(
            wa_message_id="wamid.keep",
            from_number="352621333333",
            contact_name="Fu",
            text="hi",
            payload={"x": 1},
            received_at=timezone.now(),
        )

        with self.assertRaises(StorageErasureError):
            delete_full_account(self.user)

        # The number is recorded and swept BEFORE the fallible stage, because a
        # retry no longer has the profile that holds it.
        self.assertTrue(ErasedPhoneNumber.is_erased("+352621333333"))
        inbound.refresh_from_db()
        self.assertEqual((inbound.from_number, inbound.text), ("erased", ""))

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_outbound_match_ignores_phone_formatting(self, _s):
        from crush_lu.models import CrushProfile
        from crush_lu.views import delete_full_account
        from hub.models import WhatsAppMessage

        CrushProfile.objects.filter(user=self.user).update(
            phone_number="+352621888888", phone_verified=True
        )
        rows = [
            WhatsAppMessage.objects.create(
                user=self.other,
                recipient=recipient,
                template_name="t",
                language="en",
                parameters={"1": "Fu"},
                status="sent",
            )
            for recipient in (
                "+352 621 888 888",
                "352-621-888-888",
                "(352) 621.888.888",
            )
        ]

        delete_full_account(self.user)

        for row in rows:
            row.refresh_from_db()
            self.assertEqual((row.recipient, row.parameters), ("", {}))

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_hub_send_to_an_erased_number_stores_a_sanitised_row(self, _s):
        from hub.models import ErasedPhoneNumber, WhatsAppMessage
        from hub.whatsapp_service import send_whatsapp_template

        ErasedPhoneNumber.record(["+352621999999"])
        response = patch("hub.whatsapp_service.requests.post").start()
        self.addCleanup(patch.stopall)
        response.return_value.status_code = 200
        response.return_value.json.return_value = {"messages": [{"id": "wamid.x"}]}

        message = send_whatsapp_template(
            sender=self.other,
            recipient="+352 621 999 999",
            template_name="t",
            language="en",
            parameters={"1": "Fu"},
        )

        stored = WhatsAppMessage.objects.get(pk=message.pk)
        self.assertEqual(
            (stored.recipient, stored.parameters, stored.status_history), ("", {}, [])
        )

    def test_erasure_digests_survive_secret_key_rotation(self):
        from django.test import override_settings

        from hub.models import ErasedPhoneNumber

        with override_settings(SECRET_KEY="old-key-1234567890-old-key-1234567890"):
            ErasedPhoneNumber.record(["+352621222111"])
            self.assertTrue(ErasedPhoneNumber.is_erased("+352621222111"))

        with override_settings(
            SECRET_KEY="new-key-1234567890-new-key-1234567890",
            SECRET_KEY_FALLBACKS=["old-key-1234567890-old-key-1234567890"],
        ):
            self.assertTrue(ErasedPhoneNumber.is_erased("+352621222111"))
            # Migrated to the current key, so it keeps working once the
            # fallback is dropped.
            self.assertEqual(ErasedPhoneNumber.objects.count(), 2)

        with override_settings(
            SECRET_KEY="new-key-1234567890-new-key-1234567890", SECRET_KEY_FALLBACKS=[]
        ):
            self.assertTrue(ErasedPhoneNumber.is_erased("+352621222111"))

    def test_a_new_verified_owner_is_not_silenced_by_an_old_tombstone(self):
        from crush_lu.models import CrushProfile
        from hub.models import ErasedPhoneNumber

        ErasedPhoneNumber.record(["+352621444444"])
        self.assertTrue(ErasedPhoneNumber.is_erased("352621444444"))

        CrushProfile.objects.filter(user=self.other).update(
            phone_number="+352 621 444 444", phone_verified=True
        )

        self.assertFalse(ErasedPhoneNumber.is_erased("352621444444"))

    # --- round 3 of Codex on #1234 -------------------------------------------
    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_member_being_erased_is_not_a_live_owner_during_the_sweeps(self, _s):
        from crush_lu import views_account
        from crush_lu.models import CrushProfile
        from crush_lu.views import delete_full_account
        from hub.models import ErasedPhoneNumber

        CrushProfile.objects.filter(user=self.user).update(
            phone_number="+352 621 616 616", phone_verified=True
        )
        seen = {}
        real = views_account._anonymize_whatsapp_inbound

        def spy(numbers):
            # The profile and active User still exist here; the tombstone must
            # already be effective for a webhook or Hub send landing now.
            seen["profile_exists"] = CrushProfile.objects.filter(
                user=self.user
            ).exists()
            seen["erased"] = ErasedPhoneNumber.is_erased("+352621616616")
            return real(numbers)

        with patch.object(
            views_account, "_anonymize_whatsapp_inbound", side_effect=spy
        ):
            delete_full_account(self.user)

        self.assertEqual(seen, {"profile_exists": True, "erased": True})

    def test_dedicated_erasure_key_survives_secret_key_rotation(self):
        from django.test import override_settings

        from hub.models import ErasedPhoneNumber

        with override_settings(
            ERASURE_DIGEST_KEY="dedicated-stable-key",
            SECRET_KEY="a" * 50,
        ):
            ErasedPhoneNumber.record(["+352621717171"])

        # SECRET_KEY rotated and the fallback already dropped.
        with override_settings(
            ERASURE_DIGEST_KEY="dedicated-stable-key",
            SECRET_KEY="b" * 50,
            SECRET_KEY_FALLBACKS=[],
        ):
            self.assertTrue(ErasedPhoneNumber.is_erased("+352621717171"))

    def test_status_callback_keeps_a_sanitised_row_history_blank(self):
        from hub.models import WhatsAppMessage
        from hub.views_whatsapp import WhatsAppWebhookView

        message = WhatsAppMessage.objects.create(
            user=self.other,
            recipient="",
            template_name="t",
            language="en",
            parameters={},
            status="sent",
            status_history=[],
            wa_message_id="wamid.sanitised",
        )

        WhatsAppWebhookView()._apply_status(
            {
                "id": "wamid.sanitised",
                "status": "failed",
                "timestamp": "1790000000",
                "errors": [{"code": 131026, "title": "to +352621717171 failed"}],
            }
        )

        message.refresh_from_db()
        self.assertEqual(message.status_history, [])
        self.assertEqual(message.status, "failed")

    def test_status_callback_still_records_history_for_a_normal_row(self):
        from hub.models import WhatsAppMessage
        from hub.views_whatsapp import WhatsAppWebhookView

        message = WhatsAppMessage.objects.create(
            user=self.other,
            recipient="+352621000222",
            template_name="t",
            language="en",
            parameters={},
            status="sent",
            status_history=[],
            wa_message_id="wamid.normal",
        )

        WhatsAppWebhookView()._apply_status(
            {"id": "wamid.normal", "status": "delivered", "timestamp": "1790000000"}
        )

        message.refresh_from_db()
        self.assertEqual(len(message.status_history), 1)

    # --- round 4 of Codex on #1234 -------------------------------------------
    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_outbound_match_strips_every_non_digit(self, _s):
        from crush_lu.models import CrushProfile
        from crush_lu.views import delete_full_account
        from hub.models import WhatsAppMessage

        CrushProfile.objects.filter(user=self.user).update(
            phone_number="+352621666555", phone_verified=True
        )
        rows = [
            WhatsAppMessage.objects.create(
                user=self.other,
                recipient=recipient,
                template_name="t",
                language="en",
                parameters={"1": "Fu"},
                status="sent",
            )
            for recipient in (
                "+352/621/666/555",
                "+352 621 666 555",
                "tel:+352_621_666_555",
            )
        ]
        keep = WhatsAppMessage.objects.create(
            user=self.other,
            recipient="+352621000444",
            template_name="t",
            language="en",
            parameters={"1": "X"},
            status="sent",
        )

        delete_full_account(self.user)

        for row in rows:
            row.refresh_from_db()
            self.assertEqual((row.recipient, row.parameters), ("", {}))
        keep.refresh_from_db()
        self.assertEqual(keep.recipient, "+352621000444")

    def test_get_unsubscribe_url_never_creates_a_preference_when_told_not_to(self):
        from crush_lu.email_helpers import get_unsubscribe_url
        from crush_lu.models import EmailPreference

        EmailPreference.objects.filter(user=self.user).delete()

        self.assertIsNone(
            get_unsubscribe_url(self.user, None, create_preferences=False)
        )
        self.assertFalse(EmailPreference.objects.filter(user=self.user).exists())

    @patch("crush_lu.email_helpers.send_domain_email", return_value=1)
    def test_credit_expiry_notice_does_not_recreate_purged_preferences(self, _send):
        from types import SimpleNamespace

        from crush_lu.email_helpers import send_crush_credit_expiry_reminder
        from crush_lu.models import EmailPreference

        EmailPreference.objects.filter(user=self.user).delete()
        credit = SimpleNamespace(
            remaining_cents=2000,
            expires_at=timezone.now() + timedelta(days=5),
            cash_refund_still_available=True,
        )

        send_crush_credit_expiry_reminder(self.user, [credit])

        self.assertFalse(EmailPreference.objects.filter(user=self.user).exists())


class MergedAccountErasureTests(TestCase):
    """An erasure request covers every account merged into the member's.

    ``merge_accounts`` leaves the Connect, spark, safety and lobby rows on the
    deactivated duplicate. Merges are seeded directly (inactive duplicate plus
    its AccountMerge row) so each test holds only what a merge leaves behind.
    """

    def setUp(self):
        from allauth.account.models import EmailAddress
        from django.contrib.auth import get_user_model

        from crush_lu.models import CrushProfile, MeetupEvent, UserBlock
        from crush_lu.models.crush_connect_cycle import ConnectWeekSession

        self.User = get_user_model()
        self.keeper = self.User.objects.create_user(
            username="keeper@example.com",
            email="keeper@example.com",
            password="x",
            first_name="Kim",
            last_name="Keeper",
        )
        CrushProfile.objects.create(
            user=self.keeper,
            date_of_birth=date(1995, 5, 15),
            gender="M",
            location="Luxembourg",
            is_approved=True,
            is_active=True,
        )
        EmailAddress.objects.create(
            user=self.keeper,
            email="keeper@example.com",
            verified=True,
            primary=True,
        )
        self.other = self.User.objects.create_user(
            username="o@example.com",
            email="o@example.com",
            password="x",
        )
        self.third = self.User.objects.create_user(
            username="t@example.com",
            email="t@example.com",
            password="x",
        )
        UserBlock.objects.create(blocker=self.third, blocked=self.other)
        ConnectWeekSession.objects.create(user=self.other)
        self.event = MeetupEvent.objects.create(
            title="Lobby",
            description="d",
            event_type="mixer",
            date_time=timezone.now() - timedelta(hours=2),
            location="Lux",
            address="1 Street",
            max_participants=20,
            registration_deadline=timezone.now() - timedelta(days=1),
            is_published=True,
        )

    def _duplicate(self, name):
        """An account with the rows ``merge_accounts`` leaves on a duplicate."""
        from crush_lu.models import (
            CrushSpark,
            EventRegistration,
            PushSubscription,
            UserBlock,
            UserReport,
        )
        from crush_lu.models.crush_connect_cycle import (
            ConnectChatMessage,
            ConnectTemporaryChat,
            ConnectWeekSession,
            ConnectWeeklyRequest,
        )
        from crush_lu.models.event_lobby import EventLobbyParticipation

        dup = self.User.objects.create_user(
            username=f"{name}@example.com",
            email=f"{name}@example.com",
            password="x",
            first_name=name.title(),
            last_name="Duplicate",
        )
        request = ConnectWeeklyRequest.objects.create(
            session=ConnectWeekSession.objects.create(user=dup),
            requester=dup,
            recipient=self.other,
            expires_at=timezone.now() + timedelta(days=1),
        )
        chat = ConnectTemporaryChat.objects.create(
            request=request,
            participant_1=dup,
            participant_2=self.other,
            expires_at=timezone.now() + timedelta(days=1),
        )
        ConnectChatMessage.objects.create(chat=chat, sender=dup, message="mine")
        ConnectChatMessage.objects.create(
            chat=chat,
            sender=self.other,
            message="their reply",
        )
        CrushSpark.objects.create(
            event=self.event,
            sender=dup,
            recipient=self.other,
            sender_description="blue coat",
            sender_message="hello",
        )
        UserBlock.objects.create(blocker=dup, blocked=self.other)
        UserBlock.objects.create(blocker=self.third, blocked=dup)
        UserReport.objects.create(
            reporter=dup,
            reported_user=self.other,
            reason="spam",
        )
        UserReport.objects.create(
            reporter=self.third,
            reported_user=dup,
            reason="spam",
        )
        EventLobbyParticipation.objects.create(
            event=self.event,
            user=dup,
            event_registration=EventRegistration.objects.create(
                event=self.event,
                user=dup,
                status="confirmed",
            ),
        )
        PushSubscription.objects.create(
            user=dup,
            endpoint=f"https://push.example/{name}",
            p256dh_key="k",
            auth_key="a",
        )
        return dup

    def _merge(self, duplicate, keeper):
        from crush_lu.models import AccountMerge

        duplicate.is_active = False
        duplicate.save(update_fields=["is_active"])
        AccountMerge.objects.create(duplicate=duplicate, keeper=keeper)

    def _chain(self):
        """``first`` merged into ``second``, then ``second`` into the keeper."""
        first, second = self._duplicate("first"), self._duplicate("second")
        self._merge(first, second)
        self._merge(second, self.keeper)
        return first, second

    def _assert_erased_like_the_keeper(self, dup):
        from django.db.models import Q

        from crush_lu.models import (
            CrushSpark,
            EventRegistration,
            PushSubscription,
            UserBlock,
            UserReport,
        )
        from crush_lu.models.crush_connect_cycle import (
            ConnectChatMessage,
            ConnectTemporaryChat,
            ConnectWeekSession,
            ConnectWeeklyRequest,
        )
        from crush_lu.models.event_lobby import EventLobbyParticipation
        from crush_lu.models.profiles import UserDataConsent

        for model, condition in (
            (ConnectWeekSession, Q(user=dup)),
            (ConnectWeeklyRequest, Q(requester=dup) | Q(recipient=dup)),
            (ConnectTemporaryChat, Q(participant_1=dup) | Q(participant_2=dup)),
            (ConnectChatMessage, Q(sender=dup)),
            (CrushSpark, Q(sender=dup)),
            (UserBlock, Q(blocker=dup) | Q(blocked=dup)),
            (EventLobbyParticipation, Q(user=dup)),
            (EventRegistration, Q(user=dup)),
            (PushSubscription, Q(user=dup)),
        ):
            self.assertFalse(model.objects.filter(condition).exists(), model.__name__)
        # Reports by and about the member are safety records: kept.
        self.assertEqual(
            UserReport.objects.filter(Q(reporter=dup) | Q(reported_user=dup)).count(),
            2,
        )
        self.assertEqual(
            UserDataConsent.objects.get(user=dup).crushlu_ban_reason,
            "user_deletion",
        )

    def _assert_others_untouched(self):
        from crush_lu.models import UserBlock
        from crush_lu.models.crush_connect_cycle import (
            ConnectChatMessage,
            ConnectWeekSession,
        )

        # The other person's reply goes with the duplicate's chat, exactly as
        # it does with the keeper's own; rows between other members stay.
        self.assertFalse(ConnectChatMessage.objects.exists())
        self.assertTrue(
            UserBlock.objects.filter(blocker=self.third, blocked=self.other).exists()
        )
        self.assertTrue(ConnectWeekSession.objects.filter(user=self.other).exists())

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_profile_only_deletion_erases_the_merged_duplicate(self, storage):
        from crush_lu.models import AccountMerge, CrushProfile
        from crush_lu.views_account import delete_crushlu_profile_only

        dup = self._duplicate("dup")
        self._merge(dup, self.keeper)

        delete_crushlu_profile_only(self.keeper)

        self._assert_erased_like_the_keeper(dup)
        self._assert_others_untouched()
        self.assertFalse(CrushProfile.objects.filter(user=self.keeper).exists())
        # The duplicate's own storage folder (users/<id>/) is swept too.
        self.assertEqual(
            {call.args[0] for call in storage.call_args_list},
            {self.keeper.pk, dup.pk},
        )
        self.assertTrue(
            AccountMerge.objects.filter(duplicate=dup, keeper=self.keeper).exists()
        )
        # Profile-only deletion leaves the login accounts, the duplicate's too.
        dup.refresh_from_db()
        self.assertEqual(dup.email, "dup@example.com")
        self.assertFalse(dup.is_active)

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_full_deletion_erases_and_anonymises_the_merged_duplicate(self, _s):
        from allauth.account.models import EmailAddress
        from allauth.socialaccount.models import SocialAccount

        from crush_lu.models import (
            AccountMerge,
            CrushProfile,
            JourneyGift,
            UserReport,
        )
        from crush_lu.views import delete_full_account
        from hub.models import ErasedPhoneNumber

        dup = self._duplicate("dup")
        # A real merge moves these to the keeper. Left on the duplicate here,
        # they show its own logins go and its verified address and phone are
        # collected like the keeper's.
        EmailAddress.objects.create(
            user=dup,
            email="dup@example.com",
            verified=True,
            primary=True,
        )
        SocialAccount.objects.create(user=dup, provider="apple", uid="dup-apple")
        CrushProfile.objects.create(
            user=dup,
            date_of_birth=date(1995, 5, 15),
            gender="M",
            location="Luxembourg",
            phone_number="+352 621 818 818",
            phone_verified=True,
        )
        self._merge(dup, self.keeper)
        gift = JourneyGift.objects.create(
            sender=self.other,
            recipient_name="Dup",
            recipient_email="dup@example.com",
            date_first_met=date(2024, 1, 1),
            location_first_met="Lux",
        )

        delete_full_account(self.keeper)

        self._assert_erased_like_the_keeper(dup)
        self._assert_others_untouched()
        self.assertFalse(CrushProfile.objects.filter(user=dup).exists())
        self.assertTrue(ErasedPhoneNumber.is_erased("+352621818818"))
        gift.refresh_from_db()
        self.assertEqual((gift.recipient_name, gift.recipient_email), ("", ""))
        for account in (self.keeper, dup):
            account.refresh_from_db()
            self.assertEqual(account.email, f"deleted_{account.pk}@deleted.crush.lu")
            self.assertEqual(account.username, f"deleted_user_{account.pk}")
            self.assertEqual((account.first_name, account.last_name), ("", ""))
            self.assertFalse(account.has_usable_password())
            self.assertFalse(account.is_active)
            self.assertFalse(EmailAddress.objects.filter(user=account).exists())
            self.assertFalse(SocialAccount.objects.filter(user=account).exists())
        # Kept reports now point only at the anonymised account.
        for report in UserReport.objects.select_related("reporter", "reported_user"):
            for party in (report.reporter, report.reported_user):
                self.assertNotIn("dup@example.com", party.email)
        self.assertTrue(
            AccountMerge.objects.filter(duplicate=dup, keeper=self.keeper).exists()
        )

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_profile_only_deletion_follows_a_merge_chain(self, _s):
        from crush_lu.models import AccountMerge
        from crush_lu.views_account import delete_crushlu_profile_only

        first, second = self._chain()

        delete_crushlu_profile_only(self.keeper)

        for dup in (first, second):
            self._assert_erased_like_the_keeper(dup)
            dup.refresh_from_db()
            self.assertEqual(dup.email, f"{dup.first_name.lower()}@example.com")
        self._assert_others_untouched()
        self.assertEqual(AccountMerge.objects.count(), 2)

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_full_deletion_follows_a_merge_chain(self, _s):
        from crush_lu.models import AccountMerge
        from crush_lu.views import delete_full_account

        first, second = self._chain()

        delete_full_account(self.keeper)

        for dup in (first, second):
            self._assert_erased_like_the_keeper(dup)
            dup.refresh_from_db()
            self.assertEqual(dup.email, f"deleted_{dup.pk}@deleted.crush.lu")
            self.assertEqual((dup.first_name, dup.last_name), ("", ""))
            self.assertFalse(dup.has_usable_password())
        self._assert_others_untouched()
        self.assertEqual(AccountMerge.objects.count(), 2)

    @patch("crush_lu.storage.delete_user_storage", return_value=(True, 0))
    def test_erasing_a_duplicate_does_not_reach_its_keeper(self, _s):
        from crush_lu.models import CrushProfile
        from crush_lu.views_account import delete_crushlu_profile_only

        dup = self._duplicate("dup")
        self._merge(dup, self.keeper)

        delete_crushlu_profile_only(dup)

        self._assert_erased_like_the_keeper(dup)
        self.assertTrue(CrushProfile.objects.filter(user=self.keeper).exists())

    def test_failure_on_a_duplicate_leaves_the_request_retryable(self):
        from crush_lu.models.profiles import UserDataConsent
        from crush_lu.views import delete_full_account
        from crush_lu.views_account import StorageErasureError

        UserDataConsent.objects.update_or_create(
            user=self.keeper, defaults={"crushlu_consent_given": True}
        )
        dup = self._duplicate("dup")
        self._merge(dup, self.keeper)

        def sweep_fails_for_the_duplicate(user_id):
            return (user_id != dup.pk, 0)

        with patch(
            "crush_lu.storage.delete_user_storage",
            side_effect=sweep_fails_for_the_duplicate,
        ):
            with self.assertRaises(StorageErasureError):
                delete_full_account(self.keeper)

        # Nothing is finalized and the member can still sign in to retry.
        self.keeper.refresh_from_db()
        self.assertTrue(self.keeper.is_active)
        self.assertEqual(self.keeper.email, "keeper@example.com")
        for account in (self.keeper, dup):
            self.assertEqual(
                UserDataConsent.objects.get(user=account).crushlu_ban_reason,
                "deletion_in_progress",
            )

        with patch("crush_lu.storage.delete_user_storage", return_value=(True, 0)):
            delete_full_account(self.keeper)

        self._assert_erased_like_the_keeper(dup)
        self.keeper.refresh_from_db()
        self.assertFalse(self.keeper.is_active)
        self.assertEqual(
            UserDataConsent.objects.get(user=self.keeper).crushlu_ban_reason,
            "user_deletion",
        )

    def test_profile_only_failure_on_a_duplicate_finalizes_nothing(self):
        from crush_lu.models import CrushProfile
        from crush_lu.models.profiles import UserDataConsent
        from crush_lu.views_account import (
            StorageErasureError,
            delete_crushlu_profile_only,
        )

        dup = self._duplicate("dup")
        self._merge(dup, self.keeper)

        def sweep_fails_for_the_duplicate(user_id):
            return (user_id != dup.pk, 0)

        with patch(
            "crush_lu.storage.delete_user_storage",
            side_effect=sweep_fails_for_the_duplicate,
        ):
            with self.assertRaises(StorageErasureError):
                delete_crushlu_profile_only(self.keeper)

        # The keeper's own part ran, but its ban stays retryable.
        self.assertFalse(CrushProfile.objects.filter(user=self.keeper).exists())
        self.assertEqual(
            UserDataConsent.objects.get(user=self.keeper).crushlu_ban_reason,
            "deletion_in_progress",
        )

        with patch("crush_lu.storage.delete_user_storage", return_value=(True, 0)):
            delete_crushlu_profile_only(self.keeper)

        self._assert_erased_like_the_keeper(dup)
        self.assertEqual(
            UserDataConsent.objects.get(user=self.keeper).crushlu_ban_reason,
            "user_deletion",
        )


class VenueClaimErasureTests(TestCase):
    """A departed coach's Hub venue claims are released on erasure (#1364)."""

    def test_full_account_deletion_releases_the_coachs_venue_claims(self):
        from django.contrib.auth import get_user_model

        from crush_lu.views_account import delete_full_account
        from hub.models import Location

        User = get_user_model()
        coach = User.objects.create_user(
            username="anna@crush.lu",
            email="anna@crush.lu",
            password="x",
            first_name="Anna",
            last_name="Muller",
            is_staff=True,
        )
        other = User.objects.create_user(
            username="ben@crush.lu", email="ben@crush.lu", password="x", is_staff=True
        )
        claimed_at = timezone.now() - timedelta(days=3)
        mine = Location.objects.create(
            name="Café Anna",
            address="1 Rue Test, L-2229 Luxembourg",
            city="Luxembourg",
            max_capacity=40,
            claimed_by=coach,
            claimed_at=claimed_at,
            account_manager="Anna Muller",
        )
        theirs = Location.objects.create(
            name="Café Ben",
            address="2 Rue Test, L-2229 Luxembourg",
            city="Luxembourg",
            max_capacity=40,
            claimed_by=other,
            claimed_at=claimed_at,
            account_manager="Ben",
        )

        delete_full_account(coach)

        mine.refresh_from_db()
        self.assertIsNone(mine.claimed_by_id)
        self.assertIsNone(mine.claimed_at)
        self.assertEqual(mine.account_manager, "")
        theirs.refresh_from_db()
        self.assertEqual(theirs.claimed_by_id, other.pk)
        self.assertEqual(theirs.claimed_at, claimed_at)
        self.assertEqual(theirs.account_manager, "Ben")
