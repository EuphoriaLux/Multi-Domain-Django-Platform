"""The coach's SMS invite list puts recently active members at the top."""

from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.utils import timezone

User = get_user_model()


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class SmsInviteActivityOrderTests(TestCase):
    def setUp(self):
        from crush_lu.models import CrushCoach
        from crush_lu.models.profiles import UserDataConsent

        self.now = timezone.now()
        coach_user = User.objects.create_user(
            username="coach@test.com", email="coach@test.com", password="pass"
        )
        UserDataConsent.objects.filter(user=coach_user).update(
            crushlu_consent_given=True
        )
        self.coach = CrushCoach.objects.create(user=coach_user, is_active=True)
        self.client = Client()
        self.client.force_login(coach_user)

    def _event(self, profile_requirement):
        from crush_lu.models import MeetupEvent

        event = MeetupEvent.objects.create(
            title="Invite order",
            description="desc",
            event_type="speed_dating",
            date_time=self.now + timedelta(days=7),
            location="Luxembourg",
            address="1 Test St",
            max_participants=20,
            registration_deadline=self.now + timedelta(days=5),
            registration_fee=0,
            is_published=True,
            profile_requirement=profile_requirement,
        )
        event.coaches.add(self.coach)
        return event

    def _member(self, name, *, seen=None, login=None, joined=400, approved=True):
        """A member with a verified phone; ages are in days before now."""
        from crush_lu.models import CrushProfile, UserActivity

        def ago(days):
            return None if days is None else self.now - timedelta(days=days)

        user = User.objects.create_user(
            username=f"{name}@test.com", email=f"{name}@test.com", first_name=name
        )
        User.objects.filter(pk=user.pk).update(
            last_login=ago(login), date_joined=ago(joined)
        )
        if seen is not None:
            UserActivity.objects.create(user=user, last_seen=ago(seen))
        return CrushProfile.objects.create(
            user=user,
            date_of_birth=date(1995, 1, 1),
            gender="F",
            location="Luxembourg",
            is_approved=approved,
            verification_status="verified" if approved else "pending",
            phone_number=f"+3526910{user.pk:05d}",
            phone_verified=True,
        )

    def _get(self, event):
        response = self.client.get(f"/en/coach/events/{event.pk}/sms-invite/")
        self.assertEqual(response.status_code, 200)
        return response

    @staticmethod
    def _names(rows):
        return [row["profile"].user.first_name for row in rows]

    def test_pool_lists_the_most_recently_active_member_first(self):
        self._member("Month", seen=30)
        self._member("Today", seen=0)
        self._member("Week", seen=7)

        response = self._get(self._event("approved"))

        self.assertEqual(
            self._names(response.context["unsubmitted_profiles"]),
            ["Today", "Week", "Month"],
        )

    def test_the_visit_counts_not_the_older_sign_in(self):
        # Members stay signed in for months, so the sign-in date alone would
        # bury somebody who opened the site today.
        self._member("SignedIn", seen=20, login=5)
        self._member("Visited", seen=1, login=90)

        response = self._get(self._event("approved"))

        self.assertEqual(
            self._names(response.context["unsubmitted_profiles"]),
            ["Visited", "SignedIn"],
        )

    def test_members_without_recorded_visits_use_sign_in_then_signup_date(self):
        self._member("Joined", joined=10)
        self._member("Seen", seen=15)
        self._member("SignedIn", login=5)
        self._member("OldJoined", joined=200)

        response = self._get(self._event("approved"))

        self.assertEqual(
            self._names(response.context["unsubmitted_profiles"]),
            ["SignedIn", "Joined", "Seen", "OldJoined"],
        )

    def test_submitted_profiles_follow_activity_not_submission_date(self):
        from crush_lu.models import ProfileSubmission

        for name, seen in (("Quiet", 40), ("Active", 1)):
            ProfileSubmission.objects.create(
                profile=self._member(name, seen=seen, approved=False),
                coach=self.coach,
                status="pending",
            )

        response = self._get(self._event("unverified"))

        self.assertEqual(
            self._names(response.context["submitted_profiles"]), ["Active", "Quiet"]
        )

    def test_waitlist_keeps_registration_order(self):
        from crush_lu.models import EventRegistration

        event = self._event("approved")
        for name, seen in (("FirstInLine", 40), ("SecondInLine", 1)):
            EventRegistration.objects.create(
                event=event,
                user=self._member(name, seen=seen).user,
                status="waitlist",
            )

        response = self._get(event)

        self.assertEqual(
            self._names(response.context["waitlisted_profiles"]),
            ["FirstInLine", "SecondInLine"],
        )

    def test_row_shows_the_last_active_date(self):
        from django.utils.formats import date_format

        self._member("Shown", seen=3)

        response = self._get(self._event("approved"))

        shown = date_format(
            timezone.localtime(self.now - timedelta(days=3)), "DATE_FORMAT"
        )
        self.assertContains(response, f"Last active: {shown}")
