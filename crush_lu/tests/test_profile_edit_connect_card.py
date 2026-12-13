"""
Tests for the Crush Connect entry points added to the member-facing pages:

- The "Crush Connect Profile" section card on /profile/edit/ (unlocked once
  Connect onboarding is complete, locked upsell into the teaser otherwise,
  hidden entirely pre-launch for non-staff).
- The dashboard verifier card dedupe (the verifier highlight is dropped when
  the full "Your Crush Coach" section renders the same coach right below it).
  That section shows the member's own coach: the assigned one first, else the
  coach on their latest review.
"""

from datetime import date, timedelta

from allauth.account.models import EmailAddress
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from crush_lu.models import (
    CrushCoach,
    CrushConnectMembership,
    EventRegistration,
    MeetupEvent,
    PremiumMembership,
)
from crush_lu.models.profiles import (
    CrushProfile,
    ProfileSubmission,
    UserDataConsent,
)


def _make_member(username="member@example.com", *, is_staff=False):
    """A logged-in-ready, approved (=verified) crush.lu member."""
    user = User.objects.create_user(
        username=username,
        email=username,
        password="testpass123",
        first_name="Mem",
        is_staff=is_staff,
    )
    CrushProfile.objects.create(
        user=user,
        date_of_birth=date(1995, 5, 15),
        gender="M",
        location="canton-luxembourg",
        is_approved=True,
        is_active=True,
    )
    consent, _ = UserDataConsent.objects.get_or_create(user=user)
    consent.crushlu_consent_given = True
    consent.save()
    EmailAddress.objects.update_or_create(
        user=user,
        email=user.email,
        defaults={"verified": True, "primary": True},
    )
    return user


def _make_coach(username, phone):
    coach_user = User.objects.create_user(
        username=username, email=f"{username}@example.com", first_name=username.title()
    )
    return CrushCoach.objects.create(
        user=coach_user,
        bio="Test coach",
        specializations="General",
        phone_number=phone,
        is_active=True,
    )


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class EditProfileConnectCardTests(TestCase):
    UNLOCKED_SUBTITLE = "Story, lifestyle, ideal match"
    LOCKED_SUBTITLE = "Not yet unlocked"

    def setUp(self):
        self.user = _make_member()
        self.client.login(username="member@example.com", password="testpass123")

    def _get(self):
        return self.client.get(reverse("crush_lu:edit_profile"), HTTP_HOST="crush.lu")

    @override_settings(CRUSH_CONNECT_LAUNCHED=True)
    def test_onboarded_member_gets_unlocked_card(self):
        CrushConnectMembership.objects.create(
            user=self.user, onboarded_at=timezone.now()
        )
        response = self._get()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["connect_onboarded"])
        self.assertContains(response, self.UNLOCKED_SUBTITLE)
        self.assertContains(response, reverse("crush_lu:crush_connect_profile_edit"))
        self.assertNotContains(response, self.LOCKED_SUBTITLE)

    @override_settings(CRUSH_CONNECT_LAUNCHED=True)
    def test_member_without_membership_gets_locked_card(self):
        response = self._get()
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["connect_onboarded"])
        self.assertContains(response, self.LOCKED_SUBTITLE)
        self.assertContains(response, reverse("crush_lu:crush_connect_teaser"))
        # The Connect editor must not be reachable from the locked card (nor
        # from the navbar, which is gated on the same onboarded state).
        self.assertNotContains(response, reverse("crush_lu:crush_connect_profile_edit"))

    @override_settings(CRUSH_CONNECT_LAUNCHED=True)
    def test_coach_excluded_membership_stays_locked(self):
        CrushConnectMembership.objects.create(
            user=self.user, onboarded_at=timezone.now(), excluded_by_coach=True
        )
        response = self._get()
        self.assertFalse(response.context["connect_onboarded"])
        self.assertContains(response, self.LOCKED_SUBTITLE)

    @override_settings(CRUSH_CONNECT_LAUNCHED=False, CRUSH_CONNECT_CANDIDATE_OPEN=False)
    def test_card_hidden_pre_launch_for_non_staff(self):
        response = self._get()
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Crush Connect Profile")
        self.assertNotContains(response, self.LOCKED_SUBTITLE)

    @override_settings(CRUSH_CONNECT_LAUNCHED=False, CRUSH_CONNECT_CANDIDATE_OPEN=False)
    def test_card_visible_pre_launch_for_staff(self):
        _make_member("staff@example.com", is_staff=True)
        self.client.login(username="staff@example.com", password="testpass123")
        response = self._get()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Crush Connect Profile")

    @override_settings(CRUSH_CONNECT_LAUNCHED=True)
    def test_locked_card_renders_in_german(self):
        """The new strings ship translated (staging showed English fallbacks
        for untranslated Connect strings on /de/ pages)."""
        response = self.client.get("/de/profile/edit/", HTTP_HOST="crush.lu")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Crush-Connect-Profil")
        self.assertContains(response, "Noch nicht freigeschaltet")


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class DashboardVerifierDedupeTests(TestCase):
    def setUp(self):
        self.user = _make_member("dash@example.com")
        self.coach = _make_coach("coach_a", "+352111111")
        profile = self.user.crushprofile
        profile.assigned_coach = self.coach
        profile.save()
        # Premium = active membership, not the coach assignment alone.
        PremiumMembership.objects.create(
            user=self.user, coach=self.coach, status="active", payment_confirmed=True
        )
        self.client.login(username="dash@example.com", password="testpass123")

    def _get(self):
        return self.client.get(reverse("crush_lu:dashboard"), HTTP_HOST="crush.lu")

    def test_verifier_card_suppressed_when_same_coach_shown_below(self):
        ProfileSubmission.objects.create(
            profile=self.user.crushprofile, coach=self.coach, status="approved"
        )
        response = self._get()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["coach"].id, self.coach.id)
        self.assertIsNone(response.context["verifier"])

    def test_own_coach_is_shown_when_another_coach_reviewed(self):
        """The member's coach is the assigned one, not whoever reviewed them.

        Only the review used to count: the reviewer filled the "Your Crush
        Coach" section, under a text about "your personal coach" and with an
        email button, next to a card for the coach the member had chosen.
        """
        reviewer = _make_coach("coach_b", "+352222222")
        ProfileSubmission.objects.create(
            profile=self.user.crushprofile, coach=reviewer, status="approved"
        )
        response = self._get()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["coach"].id, self.coach.id)
        # The section shows that same coach in full, so no second card.
        self.assertIsNone(response.context["verifier"])

    def test_own_coach_is_shown_without_a_review(self):
        """A member no coach ever reviewed (verified at a door or with LuxID,
        or who chose a coach for Premium) still sees their coach, and with
        them the way to ask for another one."""
        response = self._get()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["coach"].id, self.coach.id)
        self.assertIsNone(response.context["verifier"])
        self.assertContains(response, "data-coach-change-link")

    def test_coach_from_the_latest_review_is_the_fallback(self):
        """Nobody assigned: the coach on the latest review, as before."""
        reviewer = _make_coach("coach_b", "+352222222")
        PremiumMembership.objects.filter(user=self.user).delete()
        profile = self.user.crushprofile
        profile.assigned_coach = None
        profile.save()
        ProfileSubmission.objects.create(
            profile=profile, coach=reviewer, status="approved"
        )
        response = self._get()
        self.assertEqual(response.context["coach"].id, reviewer.id)

    def test_verifier_card_kept_when_coaches_differ(self):
        """Their own coach in the section, and above it the card for the
        other coach, who checked them in at an event."""
        PremiumMembership.objects.filter(user=self.user).delete()
        door_coach = _make_coach("coach_b", "+352222222")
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
        event.coaches.add(door_coach)
        EventRegistration.objects.create(
            event=event,
            user=self.user,
            status="attended",
            checkin_scanned_by_coach=door_coach,
        )
        response = self._get()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["coach"].id, self.coach.id)
        self.assertIsNotNone(response.context["verifier"])
        self.assertEqual(response.context["verifier"]["coach_id"], door_coach.id)

    def test_coach_who_left_the_team_is_not_offered_as_a_contact(self):
        """A switched-off coach is nobody's contact: no section with their
        email button, for the assigned coach and for a reviewer alike."""
        PremiumMembership.objects.filter(user=self.user).delete()
        ProfileSubmission.objects.create(
            profile=self.user.crushprofile, coach=self.coach, status="approved"
        )
        self.coach.is_active = False
        self.coach.save()
        response = self._get()
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context["coach"])
        self.assertNotContains(response, f"mailto:{self.coach.user.email}")

    def test_dead_waitlist_context_removed(self):
        response = self._get()
        self.assertNotIn("on_crush_connect_waitlist", response.context)
        self.assertNotIn("crush_connect_position", response.context)
        self.assertNotIn("crush_connect_total", response.context)

    def test_events_section_uses_du_form_in_german(self):
        """The events surface must not slip back into the formal Sie.

        "Your Events" used to be the formal-Sie straggler on an otherwise
        informal dashboard ("Ihre" → "Deine"). That heading is gone — the
        dashboard now shows a single next-event card and links the history to
        my_events — so what is guarded here is the tone itself, on whichever
        events wording the page currently carries.
        """
        response = self.client.get("/de/dashboard/", HTTP_HOST="crush.lu")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Ihre Veranstaltungen")
        self.assertNotContains(response, "Ihre Events")
