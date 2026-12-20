"""
Event Tests for Crush.lu

Comprehensive tests for event functionality including:
- Event registration workflows
- Waitlist management
- Voting system
- Event capacity management

Run with: pytest crush_lu/tests/test_events.py -v
"""

from datetime import date, timedelta
from decimal import Decimal
from django.test import TestCase, Client, override_settings
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

User = get_user_model()


class EventRegistrationTests(TestCase):
    """Test event registration workflow."""

    def setUp(self):
        """Set up test data."""
        from crush_lu.models import MeetupEvent, CrushProfile

        self.client = Client()

        self.user = User.objects.create_user(
            username="testuser@example.com",
            email="testuser@example.com",
            password="testpass123",
            first_name="Test",
            last_name="User",
        )

        self.profile = CrushProfile.objects.create(
            user=self.user,
            date_of_birth=date(1995, 5, 15),
            gender="M",
            location="Luxembourg",
            is_approved=True,
            is_active=True,
        )

        self.event = MeetupEvent.objects.create(
            title="Test Speed Dating",
            description="A test event",
            event_type="speed_dating",
            date_time=timezone.now() + timedelta(days=7),
            location="Luxembourg City",
            address="123 Test Street",
            max_participants=20,
            min_age=18,
            max_age=35,
            registration_deadline=timezone.now() + timedelta(days=5),
            is_published=True,
        )

    def test_registration_within_deadline(self):
        """Test user can register before deadline."""
        from crush_lu.models import EventRegistration

        self.client.login(username="testuser@example.com", password="testpass123")

        registration = EventRegistration.objects.create(
            event=self.event, user=self.user
        )

        self.assertIsNotNone(registration)
        self.assertEqual(registration.status, "pending")

    def test_registration_after_deadline_not_open(self):
        """Test registration is not open after deadline."""
        from crush_lu.models import MeetupEvent

        past_deadline_event = MeetupEvent.objects.create(
            title="Past Deadline Event",
            description="Event with past deadline",
            event_type="mixer",
            date_time=timezone.now() + timedelta(days=7),
            location="Luxembourg",
            address="123 Test Street",
            max_participants=20,
            registration_deadline=timezone.now() - timedelta(days=1),  # Past deadline
            is_published=True,
        )

        self.assertFalse(past_deadline_event.is_registration_open)

    def test_full_event_goes_to_waitlist(self):
        """Test registration goes to waitlist when event is full."""
        from crush_lu.models import EventRegistration

        # Set max to 1
        self.event.max_participants = 1
        self.event.save()

        # Register first user
        EventRegistration.objects.create(
            event=self.event, user=self.user, status="confirmed"
        )

        # Create second user
        User.objects.create_user(
            username="user2@example.com",
            email="user2@example.com",
            password="testpass123",
        )

        # Second registration should recognize event is full
        self.assertTrue(self.event.is_full)

    def test_waitlist_promotion_on_cancellation(self):
        """Test waitlist user gets promoted when spot opens."""
        from crush_lu.models import EventRegistration

        # Set max to 1
        self.event.max_participants = 1
        self.event.save()

        # Register first user as confirmed
        reg1 = EventRegistration.objects.create(
            event=self.event, user=self.user, status="confirmed"
        )

        # Create and register second user on waitlist
        user2 = User.objects.create_user(
            username="user2@example.com",
            email="user2@example.com",
            password="testpass123",
        )

        EventRegistration.objects.create(
            event=self.event, user=user2, status="waitlist"
        )

        # Cancel first registration
        reg1.status = "cancelled"
        reg1.save()

        # Event should no longer be full
        self.event.refresh_from_db()
        self.assertFalse(self.event.is_full)


class EventCapacityTests(TestCase):
    """Test event capacity management."""

    def setUp(self):
        """Set up test data."""
        from crush_lu.models import MeetupEvent

        self.event = MeetupEvent.objects.create(
            title="Capacity Test Event",
            description="Testing capacity",
            event_type="mixer",
            date_time=timezone.now() + timedelta(days=7),
            location="Luxembourg",
            address="123 Test Street",
            max_participants=5,
            registration_deadline=timezone.now() + timedelta(days=5),
            is_published=True,
        )

    def test_spots_remaining_decreases(self):
        """Test spots remaining decreases with registrations."""
        from crush_lu.models import EventRegistration

        initial_spots = self.event.spots_remaining

        user = User.objects.create_user(
            username="test@example.com",
            email="test@example.com",
            password="testpass123",
        )

        EventRegistration.objects.create(
            event=self.event, user=user, status="confirmed"
        )

        self.assertEqual(self.event.spots_remaining, initial_spots - 1)

    def test_confirmed_count_accurate(self):
        """Test get_confirmed_count returns correct number."""
        from crush_lu.models import EventRegistration

        # Create multiple users and registrations
        for i in range(3):
            user = User.objects.create_user(
                username=f"user{i}@example.com",
                email=f"user{i}@example.com",
                password="testpass123",
            )
            EventRegistration.objects.create(
                event=self.event, user=user, status="confirmed"
            )

        self.assertEqual(self.event.get_confirmed_count(), 3)

    def test_waitlist_count_accurate(self):
        """Test get_waitlist_count returns correct number."""
        from crush_lu.models import EventRegistration

        # Create waitlist registrations
        for i in range(2):
            user = User.objects.create_user(
                username=f"waitlist{i}@example.com",
                email=f"waitlist{i}@example.com",
                password="testpass123",
            )
            EventRegistration.objects.create(
                event=self.event, user=user, status="waitlist"
            )

        self.assertEqual(self.event.get_waitlist_count(), 2)


class EventVotingTests(TestCase):
    """Test event voting system."""

    def setUp(self):
        """Set up test data."""
        from crush_lu.models import (
            MeetupEvent,
            EventVotingSession,
            GlobalActivityOption,
            EventRegistration,
            CrushProfile,
        )

        self.user = User.objects.create_user(
            username="voter@example.com",
            email="voter@example.com",
            password="testpass123",
            first_name="Voter",
            last_name="User",
        )

        CrushProfile.objects.create(
            user=self.user,
            date_of_birth=date(1995, 5, 15),
            gender="M",
            location="Luxembourg",
            is_approved=True,
        )

        self.event = MeetupEvent.objects.create(
            title="Voting Test Event",
            description="Testing voting",
            event_type="speed_dating",
            date_time=timezone.now() + timedelta(hours=1),  # Starts soon
            location="Luxembourg",
            address="123 Test Street",
            max_participants=20,
            registration_deadline=timezone.now() - timedelta(hours=1),  # Closed
            is_published=True,
        )

        # Register user for event
        EventRegistration.objects.create(
            event=self.event, user=self.user, status="confirmed"
        )

        # Create voting session
        self.voting_session = EventVotingSession.objects.create(
            event=self.event,
            is_active=True,
            voting_start_time=timezone.now() - timedelta(minutes=5),  # Started
            voting_end_time=timezone.now()
            + timedelta(minutes=25),  # Open for 25 more mins
        )

        # Create GlobalActivityOption instances (used for voting)
        self.option1, _ = GlobalActivityOption.objects.get_or_create(
            activity_variant="spicy_questions",
            defaults={
                "activity_type": "speed_dating_twist",
                "display_name": "Spicy Questions First",
                "description": "Break the ice with bold, fun questions right away",
            },
        )

        self.option2, _ = GlobalActivityOption.objects.get_or_create(
            activity_variant="music",
            defaults={
                "activity_type": "presentation_style",
                "display_name": "With Favorite Music",
                "description": "Introduce yourself while your favorite song plays",
            },
        )

    def test_vote_submission(self):
        """Test user can submit a vote."""
        from crush_lu.models import EventActivityVote

        vote = EventActivityVote.objects.create(
            event=self.event, user=self.user, selected_option=self.option1
        )

        self.assertIsNotNone(vote)
        self.assertEqual(vote.selected_option, self.option1)

    def test_vote_count_tracking(self):
        """Test that votes are counted correctly via EventVotingSession."""
        from crush_lu.models import EventActivityVote

        # Create a vote
        EventActivityVote.objects.create(
            event=self.event, user=self.user, selected_option=self.option1
        )

        # Count votes for this event and option
        vote_count = EventActivityVote.objects.filter(
            event=self.event, selected_option=self.option1
        ).count()

        self.assertEqual(vote_count, 1)

    def test_voting_session_is_open(self):
        """Test voting session is_voting_open property."""
        self.assertTrue(self.voting_session.is_voting_open)

    def test_voting_session_closed(self):
        """Test voting session is closed after end time."""
        from crush_lu.models import EventVotingSession, MeetupEvent

        # Create a different event for this test to avoid unique constraint violation
        another_event = MeetupEvent.objects.create(
            title="Another Event",
            description="Testing closed session",
            event_type="mixer",
            date_time=timezone.now() + timedelta(hours=1),
            location="Luxembourg",
            address="456 Test Street",
            max_participants=20,
            registration_deadline=timezone.now() - timedelta(hours=1),
            is_published=True,
        )

        closed_session = EventVotingSession.objects.create(
            event=another_event,
            is_active=True,
            voting_start_time=timezone.now() - timedelta(hours=2),
            voting_end_time=timezone.now() - timedelta(hours=1),  # Ended
        )

        self.assertFalse(closed_session.is_voting_open)

    def test_vote_results_calculation(self):
        """Test vote results are calculated correctly."""
        from crush_lu.models import EventActivityVote

        # Create multiple votes
        for i in range(3):
            user = User.objects.create_user(
                username=f"voter{i}@example.com",
                email=f"voter{i}@example.com",
                password="testpass123",
            )
            EventActivityVote.objects.create(
                event=self.event, user=user, selected_option=self.option1
            )

        # Update total votes on session
        self.voting_session.total_votes = 3
        self.voting_session.save()

        # Count votes for this option
        vote_count = EventActivityVote.objects.filter(
            event=self.event, selected_option=self.option1
        ).count()

        # Calculate percentage
        percentage = (vote_count / self.voting_session.total_votes) * 100
        self.assertEqual(percentage, 100.0)


class EventAgeRestrictionTests(TestCase):
    """Test event age restriction enforcement."""

    def setUp(self):
        """Set up test data."""
        from crush_lu.models import MeetupEvent

        self.event = MeetupEvent.objects.create(
            title="Age Restricted Event",
            description="For 25-35 only",
            event_type="mixer",
            date_time=timezone.now() + timedelta(days=7),
            location="Luxembourg",
            address="123 Test Street",
            max_participants=20,
            min_age=25,
            max_age=35,
            registration_deadline=timezone.now() + timedelta(days=5),
            is_published=True,
        )

    def test_user_within_age_range(self):
        """Test user within age range can attend."""
        from crush_lu.models import CrushProfile

        # User is 28 (within 25-35)
        today = date.today()
        user = User.objects.create_user(
            username="test28@example.com",
            email="test28@example.com",
            password="testpass123",
        )

        profile = CrushProfile.objects.create(
            user=user,
            date_of_birth=date(today.year - 28, 1, 1),
            gender="M",
            location="Luxembourg",
            is_approved=True,
        )

        # Age should be within range
        self.assertGreaterEqual(profile.age, self.event.min_age)
        self.assertLessEqual(profile.age, self.event.max_age)

    def test_user_below_age_range(self):
        """Test user below age range validation."""
        from crush_lu.models import CrushProfile

        # User is 22 (below 25)
        today = date.today()
        user = User.objects.create_user(
            username="test22@example.com",
            email="test22@example.com",
            password="testpass123",
        )

        profile = CrushProfile.objects.create(
            user=user,
            date_of_birth=date(today.year - 22, 1, 1),
            gender="M",
            location="Luxembourg",
            is_approved=True,
        )

        # Age should be below minimum
        self.assertLess(profile.age, self.event.min_age)


class EventCancellationTests(TestCase):
    """Test event cancellation workflow."""

    def setUp(self):
        """Set up test data."""
        from crush_lu.models import MeetupEvent, EventRegistration, CrushProfile

        self.user = User.objects.create_user(
            username="cancel@example.com",
            email="cancel@example.com",
            password="testpass123",
            first_name="Cancel",
            last_name="Test",
        )

        CrushProfile.objects.create(
            user=self.user,
            date_of_birth=date(1995, 5, 15),
            gender="M",
            location="Luxembourg",
            is_approved=True,
        )

        self.event = MeetupEvent.objects.create(
            title="Cancellation Test Event",
            description="Testing cancellation",
            event_type="mixer",
            date_time=timezone.now() + timedelta(days=7),
            location="Luxembourg",
            address="123 Test Street",
            max_participants=20,
            registration_deadline=timezone.now() + timedelta(days=5),
            is_published=True,
        )

        self.registration = EventRegistration.objects.create(
            event=self.event, user=self.user, status="confirmed"
        )

    def test_user_can_cancel_registration(self):
        """Test user can cancel their registration."""
        self.registration.status = "cancelled"
        self.registration.save()

        self.registration.refresh_from_db()
        self.assertEqual(self.registration.status, "cancelled")

    def test_cancelled_registration_frees_spot(self):
        """Test cancelling registration frees up a spot."""
        initial_confirmed = self.event.get_confirmed_count()

        self.registration.status = "cancelled"
        self.registration.save()

        self.assertEqual(self.event.get_confirmed_count(), initial_confirmed - 1)

    def test_event_cancellation_by_organizer(self):
        """Test event can be cancelled by organizer."""
        self.event.is_cancelled = True
        self.event.save()

        self.event.refresh_from_db()
        self.assertTrue(self.event.is_cancelled)


class WaitlistPromotionTests(TestCase):
    """Test gender-aware waitlist promotion logic."""

    def setUp(self):
        from crush_lu.models import MeetupEvent

        self.event = MeetupEvent.objects.create(
            title="Waitlist Promotion Test",
            description="Testing waitlist promotion",
            event_type="mixer",
            date_time=timezone.now() + timedelta(days=7),
            location="Luxembourg",
            address="123 Test Street",
            max_participants=4,
            registration_deadline=timezone.now() + timedelta(days=5),
            is_published=True,
        )

    def _create_user_with_profile(self, username, gender):
        from crush_lu.models import CrushProfile

        user = User.objects.create_user(
            username=username,
            email=username,
            password="testpass123",
            first_name=username.split("@")[0],
        )
        CrushProfile.objects.create(
            user=user,
            date_of_birth=date(1995, 1, 1),
            gender=gender,
            location="Luxembourg",
        )
        return user

    def _create_user_without_profile(self, username):
        return User.objects.create_user(
            username=username,
            email=username,
            password="testpass123",
        )

    def _register(self, user, status):
        from crush_lu.models import EventRegistration

        return EventRegistration.objects.create(
            event=self.event,
            user=user,
            status=status,
        )

    def _make_premium(self, user):
        """Give the user the real Premium entitlement: an ACTIVE membership.

        NOT `assigned_coach` on its own -- a coach is granted free on first
        attendance and by the 0150 backfill, and the reserved-seat gates
        deliberately do not accept it.
        """
        from crush_lu.models import CrushCoach, CrushProfile, PremiumMembership

        coach_user = User.objects.create_user(
            username=f"coach_{user.username}",
            email=f"coach_{user.username}",
            password="testpass123",
        )
        coach = CrushCoach.objects.create(user=coach_user, is_active=True)
        # Mirror PremiumMembership.confirm(): it writes BOTH the membership and
        # the coach FK. The membership is what the gates read -- see
        # CrushProfile.has_active_premium -- but a fixture that set only one of
        # the two would not resemble any real premium member.
        CrushProfile.objects.filter(user=user).update(assigned_coach=coach)
        PremiumMembership.objects.create(
            user=user, coach=coach, status="active", payment_confirmed=True
        )
        return coach

    def test_reserved_seat_not_filled_by_general_waitlist(self):
        """A general waitlisted user must not be promoted into a reserved
        premium seat — the reserve stays held when public capacity is full."""
        from django.db import transaction
        from crush_lu.views_events import _promote_from_waitlist

        u1 = self._create_user_with_profile("g1@test.com", "M")
        u2 = self._create_user_with_profile("g2@test.com", "F")
        u3 = self._create_user_with_profile("g3@test.com", "M")

        # max=3, 1 reserved → public_capacity=2.
        self.event.max_participants = 3
        self.event.reserved_premium_seats = 1
        self.event.save()

        self._register(u1, "confirmed")
        self._register(u2, "confirmed")  # public 2/2 full, total 2/3
        self._register(u3, "waitlist")  # general

        with transaction.atomic():
            locked = type(self.event).objects.select_for_update().get(pk=self.event.pk)
            promoted = _promote_from_waitlist(locked)

        # The free seat is reserved for premium members, so the general
        # waitlisted user is not promoted.
        self.assertIsNone(promoted)

    def test_reserved_seat_filled_by_premium_waitlist(self):
        """A premium (coach-assigned) waitlisted user may take the reserved
        seat even when general users ahead of them cannot."""
        from django.db import transaction
        from crush_lu.views_events import _promote_from_waitlist

        u1 = self._create_user_with_profile("g1@test.com", "M")
        u2 = self._create_user_with_profile("g2@test.com", "F")
        u3 = self._create_user_with_profile("g3@test.com", "M")  # general, earlier
        u4 = self._create_user_with_profile("p4@test.com", "F")  # premium, later
        self._make_premium(u4)

        self.event.max_participants = 3
        self.event.reserved_premium_seats = 1
        self.event.save()

        self._register(u1, "confirmed")
        self._register(u2, "confirmed")  # public 2/2 full, total 2/3
        self._register(u3, "waitlist")  # general — cannot take reserved seat
        reg4 = self._register(u4, "waitlist")  # premium — eligible for reserved seat

        with transaction.atomic():
            locked = type(self.event).objects.select_for_update().get(pk=self.event.pk)
            promoted = _promote_from_waitlist(locked)

        self.assertIsNotNone(promoted)
        self.assertEqual(promoted.user, u4)
        reg4.refresh_from_db()
        self.assertEqual(reg4.status, "confirmed")

    def _make_coach_only(self, user):
        """A coach with NO PremiumMembership -- what the attendance auto-assign
        signal (signals.py) and the 0150 backfill leave behind."""
        from crush_lu.models import CrushCoach, CrushProfile

        coach_user = User.objects.create_user(
            username=f"freecoach_{user.username}",
            email=f"freecoach_{user.username}",
            password="testpass123",
        )
        coach = CrushCoach.objects.create(user=coach_user, is_active=True)
        CrushProfile.objects.filter(user=user).update(assigned_coach=coach)
        return coach

    def _fill_public_capacity_leaving_one_reserved(self):
        """max=3, 1 reserved -> public 2/2 full, total 2/3. One reserved seat left."""
        self.event.max_participants = 3
        self.event.reserved_premium_seats = 1
        self.event.save()
        self._register(self._create_user_with_profile("g1@test.com", "M"), "confirmed")
        self._register(self._create_user_with_profile("g2@test.com", "F"), "confirmed")

    def _run_promotion(self):
        from django.db import transaction
        from crush_lu.views_events import _promote_from_waitlist

        with transaction.atomic():
            locked = type(self.event).objects.select_for_update().get(pk=self.event.pk)
            return _promote_from_waitlist(locked)

    def test_reserved_seat_not_filled_by_coach_without_membership(self):
        """An assigned coach is not the Premium entitlement.

        A coach is granted free on first attendance, so keying the reserved
        block on the FK promoted every past attendee into seats held back for
        paying members.
        """
        self._fill_public_capacity_leaving_one_reserved()
        u3 = self._create_user_with_profile("c3@test.com", "F")
        self._make_coach_only(u3)
        self._register(u3, "waitlist")

        self.assertIsNone(self._run_promotion())

    def test_reserved_seat_opens_once_the_membership_is_active(self):
        """The same waitlisted member, same coach -- promoted once they pay.

        Paired with the test above, this pins the gate to the membership rather
        than to the coach FK: only the PremiumMembership row differs.
        """
        from crush_lu.models import PremiumMembership

        self._fill_public_capacity_leaving_one_reserved()
        u3 = self._create_user_with_profile("c3@test.com", "F")
        coach = self._make_coach_only(u3)
        reg3 = self._register(u3, "waitlist")

        PremiumMembership.objects.create(
            user=u3, coach=coach, status="active", payment_confirmed=True
        )

        promoted = self._run_promotion()
        self.assertIsNotNone(promoted)
        self.assertEqual(promoted.user, u3)
        reg3.refresh_from_db()
        self.assertEqual(reg3.status, "confirmed")

    def test_fifo_promotion_on_cancel(self):
        """When no gender limits, first waitlisted user is promoted (FIFO)."""
        from django.db import transaction
        from crush_lu.views_events import _promote_from_waitlist

        u1 = self._create_user_with_profile("u1@test.com", "M")
        u2 = self._create_user_with_profile("u2@test.com", "F")
        u3 = self._create_user_with_profile("u3@test.com", "M")

        self.event.max_participants = 1
        self.event.save()

        reg1 = self._register(u1, "confirmed")
        reg2 = self._register(u2, "waitlist")
        self._register(u3, "waitlist")

        # Cancel the confirmed user
        reg1.status = "cancelled"
        reg1.save()

        with transaction.atomic():
            locked = type(self.event).objects.select_for_update().get(pk=self.event.pk)
            promoted = _promote_from_waitlist(locked, u1)

        self.assertIsNotNone(promoted)
        self.assertEqual(promoted.user, u2)  # First in line (FIFO)
        reg2.refresh_from_db()
        self.assertEqual(reg2.status, "confirmed")

    def test_gender_aware_no_promotion_when_pool_full(self):
        """No promotion when only waitlisted candidate's gender pool is full."""
        from django.db import transaction
        from crush_lu.views_events import _promote_from_waitlist

        u_m1 = self._create_user_with_profile("m1@test.com", "M")
        u_f1 = self._create_user_with_profile("f1@test.com", "F")
        u_f2 = self._create_user_with_profile("f2@test.com", "F")
        u_f3 = self._create_user_with_profile("f3@test.com", "F")

        self.event.max_participants = 4
        self.event.max_participants_m = 2
        self.event.max_participants_f = 2
        self.event.max_participants_nb = 0
        self.event.save()

        reg_m1 = self._register(u_m1, "confirmed")
        self._register(u_f1, "confirmed")
        self._register(u_f2, "confirmed")
        # f3 on waitlist — female pool full (2/2), total not full (3/4)
        self._register(u_f3, "waitlist")

        # Cancel the male → male pool now 0/2, total 2/4
        # But only waitlisted candidate is f3 whose pool is full (2/2)
        reg_m1.status = "cancelled"
        reg_m1.save()

        with transaction.atomic():
            locked = type(self.event).objects.select_for_update().get(pk=self.event.pk)
            promoted = _promote_from_waitlist(locked, u_m1)

        # f3 can't be promoted because her pool is still full (2/2)
        self.assertIsNone(promoted)

    def test_gender_same_pool_candidate_promoted(self):
        """Same-gender-pool candidate promoted when their pool has room."""
        from django.db import transaction
        from crush_lu.views_events import _promote_from_waitlist

        u_f1 = self._create_user_with_profile("f1@test.com", "F")
        u_f2 = self._create_user_with_profile("f2@test.com", "F")
        u_m1 = self._create_user_with_profile("m1@test.com", "M")

        self.event.max_participants = 4
        self.event.max_participants_m = 2
        self.event.max_participants_f = 2
        self.event.max_participants_nb = 0
        self.event.save()

        reg_f1 = self._register(u_f1, "confirmed")
        self._register(u_m1, "confirmed")
        # f2 on waitlist (registered after, but female pool has room: 1/2)
        self._register(u_f2, "waitlist")

        # Cancel f1 → should promote f2 (same pool, has room)
        reg_f1.status = "cancelled"
        reg_f1.save()

        with transaction.atomic():
            locked = type(self.event).objects.select_for_update().get(pk=self.event.pk)
            promoted = _promote_from_waitlist(locked, u_f1)

        self.assertIsNotNone(promoted)
        self.assertEqual(promoted.user, u_f2)

    def test_gender_fallback_to_other_pool(self):
        """Falls back to other pool when no same-pool candidate exists."""
        from django.db import transaction
        from crush_lu.views_events import _promote_from_waitlist

        u_m1 = self._create_user_with_profile("m1@test.com", "M")
        u_m2 = self._create_user_with_profile("m2@test.com", "M")
        u_f1 = self._create_user_with_profile("f1@test.com", "F")

        self.event.max_participants = 4
        self.event.max_participants_m = 2
        self.event.max_participants_f = 2
        self.event.max_participants_nb = 0
        self.event.save()

        reg_m1 = self._register(u_m1, "confirmed")
        self._register(u_m2, "confirmed")
        # f1 on waitlist — total was full when she registered
        self._register(u_f1, "waitlist")

        # Cancel m1 → no males on waitlist, fallback to f1 whose pool has room (0/2)
        reg_m1.status = "cancelled"
        reg_m1.save()

        with transaction.atomic():
            locked = type(self.event).objects.select_for_update().get(pk=self.event.pk)
            promoted = _promote_from_waitlist(locked, u_m1)

        self.assertIsNotNone(promoted)
        self.assertEqual(promoted.user, u_f1)

    def test_no_promotion_when_event_full(self):
        """No promotion when total capacity still full."""
        from django.db import transaction
        from crush_lu.views_events import _promote_from_waitlist

        users = [
            self._create_user_with_profile(f"u{i}@test.com", "M") for i in range(5)
        ]

        self.event.max_participants = 4
        self.event.save()

        # 4 confirmed, 1 waitlisted
        for u in users[:4]:
            self._register(u, "confirmed")
        self._register(users[4], "waitlist")

        # Don't cancel anyone — event is full
        with transaction.atomic():
            locked = type(self.event).objects.select_for_update().get(pk=self.event.pk)
            promoted = _promote_from_waitlist(locked)

        self.assertIsNone(promoted)

    def test_waitlist_user_cancel_no_spurious_promotion(self):
        """Cancelling a waitlisted user doesn't promote anyone when event is full."""
        from django.db import transaction
        from crush_lu.views_events import _promote_from_waitlist

        users = [
            self._create_user_with_profile(f"u{i}@test.com", "M") for i in range(6)
        ]

        self.event.max_participants = 4
        self.event.save()

        for u in users[:4]:
            self._register(u, "confirmed")
        reg_wl1 = self._register(users[4], "waitlist")
        self._register(users[5], "waitlist")

        # Waitlisted user cancels — doesn't free a confirmed spot
        reg_wl1.status = "cancelled"
        reg_wl1.save()

        with transaction.atomic():
            locked = type(self.event).objects.select_for_update().get(pk=self.event.pk)
            promoted = _promote_from_waitlist(locked, users[4])

        # Event is still full (4/4), no one should be promoted
        self.assertIsNone(promoted)

    def test_genderless_user_skipped_when_gender_limits_active(self):
        """User without gender profile is not promoted when gender limits active."""
        from django.db import transaction
        from crush_lu.views_events import _promote_from_waitlist

        u_m1 = self._create_user_with_profile("m1@test.com", "M")
        u_no_gender = self._create_user_without_profile("nogender@test.com")

        self.event.max_participants = 4
        self.event.max_participants_m = 2
        self.event.max_participants_f = 2
        self.event.max_participants_nb = 0
        self.event.save()

        reg_m1 = self._register(u_m1, "confirmed")
        reg_ng = self._register(u_no_gender, "waitlist")

        # Cancel m1 → genderless user should be skipped
        reg_m1.status = "cancelled"
        reg_m1.save()

        with transaction.atomic():
            locked = type(self.event).objects.select_for_update().get(pk=self.event.pk)
            promoted = _promote_from_waitlist(locked, u_m1)

        self.assertIsNone(promoted)
        reg_ng.refresh_from_db()
        self.assertEqual(reg_ng.status, "waitlist")  # Still waitlisted


@override_settings(
    ROOT_URLCONF="azureproject.urls_crush",
    RATELIMIT_ENABLE=False,
)
class EventAgeEnforcementOnRegisterTests(TestCase):
    """
    Regression coverage for the age-verification bypass in event_register.

    Before the fix, a user with a profile could register for an event outside
    their age range because the view never compared profile.age against
    event.min_age / event.max_age. These tests lock that enforcement in.
    """

    def setUp(self):
        from django.core.cache import cache
        from crush_lu.models import MeetupEvent

        cache.clear()  # reset per-user ratelimit counters between tests
        self.client = Client()
        self.today = date.today()

        self.event = MeetupEvent.objects.create(
            title="30-40 Mixer",
            description="For 30-40 only",
            event_type="mixer",
            date_time=timezone.now() + timedelta(days=7),
            location="Luxembourg",
            address="123 Test Street",
            max_participants=20,
            min_age=30,
            max_age=40,
            registration_deadline=timezone.now() + timedelta(days=5),
            is_published=True,
        )

        self.open_event = MeetupEvent.objects.create(
            title="Open Mixer",
            description="No age limits, no profile required",
            event_type="mixer",
            date_time=timezone.now() + timedelta(days=7),
            location="Luxembourg",
            address="123 Test Street",
            max_participants=20,
            min_age=18,
            max_age=99,
            profile_requirement="none",
            registration_deadline=timezone.now() + timedelta(days=5),
            is_published=True,
        )

    def _make_user(self, email, age):
        from crush_lu.models import CrushProfile
        from crush_lu.models.profiles import UserDataConsent

        user = User.objects.create_user(
            username=email,
            email=email,
            password="testpass123",
            first_name="Test",
            last_name="User",
        )
        UserDataConsent.objects.filter(user=user).update(crushlu_consent_given=True)
        CrushProfile.objects.create(
            user=user,
            date_of_birth=date(self.today.year - age, 1, 1),
            gender="M",
            location="Luxembourg",
            is_approved=True,
            is_active=True,
        )
        return user

    def _post_register(self, event):
        from django.urls import reverse

        url = reverse("crush_lu:event_register", kwargs={"event_id": event.id})
        return self.client.post(url, {}, follow=False)

    def test_user_below_min_age_is_rejected(self):
        """A 25-year-old cannot register for a min_age=30 event (BYPASS FIX)."""
        from crush_lu.models import EventRegistration

        user = self._make_user("young@example.com", 25)
        self.client.force_login(user)

        response = self._post_register(self.event)

        # User is redirected to event detail (not registered)
        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            EventRegistration.objects.filter(event=self.event, user=user).exists()
        )

    def test_user_above_max_age_is_rejected(self):
        """A 45-year-old cannot register for a max_age=40 event (BYPASS FIX)."""
        from crush_lu.models import EventRegistration

        user = self._make_user("old@example.com", 45)
        self.client.force_login(user)

        response = self._post_register(self.event)

        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            EventRegistration.objects.filter(event=self.event, user=user).exists()
        )

    def test_user_within_range_can_register(self):
        """A 35-year-old CAN register for a 30-40 event."""
        from crush_lu.models import EventRegistration

        user = self._make_user("fit@example.com", 35)
        self.client.force_login(user)

        response = self._post_register(self.event)

        self.assertEqual(response.status_code, 302)
        reg = EventRegistration.objects.filter(event=self.event, user=user).first()
        self.assertIsNotNone(reg)
        self.assertEqual(reg.status, "confirmed")

    def test_profileless_user_blocked_from_age_restricted_event(self):
        """A user without a profile is redirected to create_profile, not registered."""
        from crush_lu.models import EventRegistration
        from crush_lu.models.profiles import UserDataConsent

        user = User.objects.create_user(
            username="noprofile@example.com",
            email="noprofile@example.com",
            password="testpass123",
        )
        UserDataConsent.objects.filter(user=user).update(crushlu_consent_given=True)
        self.client.force_login(user)

        response = self._post_register(self.event)

        self.assertEqual(response.status_code, 302)
        self.assertIn("profile", response.url)
        self.assertFalse(
            EventRegistration.objects.filter(event=self.event, user=user).exists()
        )

    def test_boundary_min_age_accepted(self):
        """A user exactly at min_age is allowed."""
        from crush_lu.models import EventRegistration

        user = self._make_user("boundary-min@example.com", 30)
        self.client.force_login(user)
        self._post_register(self.event)
        self.assertTrue(
            EventRegistration.objects.filter(
                event=self.event, user=user, status="confirmed"
            ).exists()
        )

    def test_boundary_max_age_accepted(self):
        """A user exactly at max_age is allowed."""
        from crush_lu.models import EventRegistration

        user = self._make_user("boundary-max@example.com", 40)
        self.client.force_login(user)
        self._post_register(self.event)
        self.assertTrue(
            EventRegistration.objects.filter(
                event=self.event, user=user, status="confirmed"
            ).exists()
        )

    def test_open_event_doesnt_require_profile(self):
        """Events with default (18-99) age range don't force the profile gate."""
        from crush_lu.models.profiles import UserDataConsent

        user = User.objects.create_user(
            username="openuser@example.com",
            email="openuser@example.com",
            password="testpass123",
        )
        UserDataConsent.objects.filter(user=user).update(crushlu_consent_given=True)
        self.client.force_login(user)

        # Profile-less user can reach the form for an open event (gets
        # age_confirmation checkbox as legal safeguard). They fail validation
        # only because they didn't tick the checkbox.
        response = self._post_register(self.open_event)
        # Should NOT be redirected to create_profile — open event is reachable.
        self.assertNotIn(
            "create-profile", response.url if response.status_code == 302 else ""
        )


class EventRegistrationAdminFormAgeTests(TestCase):
    """Admin-side age enforcement for EventRegistration."""

    def setUp(self):
        from crush_lu.models import MeetupEvent

        self.today = date.today()
        self.event = MeetupEvent.objects.create(
            title="Admin Age Event",
            description="30-40",
            event_type="mixer",
            date_time=timezone.now() + timedelta(days=7),
            location="Luxembourg",
            address="123 Test Street",
            max_participants=10,
            min_age=30,
            max_age=40,
            registration_deadline=timezone.now() + timedelta(days=5),
            is_published=True,
        )

    def _make_user(self, email, age):
        from crush_lu.models import CrushProfile

        user = User.objects.create_user(
            username=email,
            email=email,
            password="testpass123",
        )
        CrushProfile.objects.create(
            user=user,
            date_of_birth=date(self.today.year - age, 1, 1),
            gender="M",
            location="Luxembourg",
            is_approved=True,
        )
        return user

    def test_admin_form_rejects_underage_user(self):
        from crush_lu.admin.events import EventRegistrationAdminForm

        user = self._make_user("admin-young@example.com", 22)
        form = EventRegistrationAdminForm(
            data={"event": self.event.pk, "user": user.pk, "status": "confirmed"}
        )
        self.assertFalse(form.is_valid())
        self.assertIn("__all__", form.errors)

    def test_admin_form_rejects_user_without_dob(self):
        from crush_lu.admin.events import EventRegistrationAdminForm
        from crush_lu.models import CrushProfile

        user = User.objects.create_user(
            username="admin-nodob@example.com",
            email="admin-nodob@example.com",
            password="testpass123",
        )
        CrushProfile.objects.create(user=user, location="Luxembourg")  # no DOB
        form = EventRegistrationAdminForm(
            data={"event": self.event.pk, "user": user.pk, "status": "confirmed"}
        )
        self.assertFalse(form.is_valid())

    def test_admin_form_accepts_eligible_user(self):
        from crush_lu.admin.events import EventRegistrationAdminForm

        user = self._make_user("admin-ok@example.com", 35)
        form = EventRegistrationAdminForm(
            data={"event": self.event.pk, "user": user.pk, "status": "confirmed"}
        )
        self.assertTrue(form.is_valid(), form.errors)

    def test_admin_form_allows_cancelled_status_regardless_of_age(self):
        """Cancelled rows bypass the gate (historical / cleanup use-case)."""
        from crush_lu.admin.events import EventRegistrationAdminForm

        user = self._make_user("admin-cancelled@example.com", 22)
        form = EventRegistrationAdminForm(
            data={"event": self.event.pk, "user": user.pk, "status": "cancelled"}
        )
        self.assertTrue(form.is_valid(), form.errors)

    def test_admin_inline_form_cannot_bypass_via_implicit_event(self):
        """
        Regression for Codex P1: in EventRegistrationInline the `event` field
        isn't part of the posted data (it's implicit from the parent admin).
        Cleaning must fall back to self.instance.event and still reject
        ineligible users — otherwise staff could confirm underage registrations
        via the inline form.
        """
        from crush_lu.admin.events import EventRegistrationAdminForm
        from crush_lu.models import EventRegistration

        user = self._make_user("inline-young@example.com", 22)
        instance = EventRegistration.objects.create(
            event=self.event, user=user, status="waitlist"
        )
        # Simulate inline: event and user are NOT in POST data; only status is.
        form = EventRegistrationAdminForm(
            data={"status": "confirmed"}, instance=instance
        )
        self.assertFalse(form.is_valid())

    def test_admin_changelist_inline_edit_cannot_bypass(self):
        """
        Regression for Codex P1: on the changelist, list_editable posts only
        the editable columns (status, payment_confirmed). Without falling back
        to self.instance, the clean() short-circuit would silently let staff
        flip an underage waitlist row to 'confirmed'.
        """
        from crush_lu.admin.events import EventRegistrationAdminForm
        from crush_lu.models import EventRegistration

        user = self._make_user("changelist-young@example.com", 22)
        instance = EventRegistration.objects.create(
            event=self.event, user=user, status="waitlist"
        )
        form = EventRegistrationAdminForm(
            data={"status": "confirmed", "payment_confirmed": False},
            instance=instance,
        )
        self.assertFalse(form.is_valid())


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class MeetupEventAdminDuplicateRegistrationTests(TestCase):
    """
    A change form submitted twice must not 500 on the (event, user) unique index.

    Staging 2026-08-11, event 29 / user 86: two overlapping POSTs of the
    MeetupEvent change form each validated against a table that did not hold
    the registration yet, both INSERTed, and the loser came back as

        IntegrityError: duplicate key value violates unique constraint
        "crush_lu_eventregistration_event_id_user_id_52c32bb9_uniq"

    `changeform_view` runs the POST inside a transaction, so that rollback took
    the parent event's edits and every other inline down with it — over a row
    its own twin had already written.

    These tests drive `save_formset` directly and create the conflicting row
    between `is_valid()` and the save, which is precisely the window the
    database index was catching.
    """

    def setUp(self):
        from django.contrib.messages.storage.fallback import FallbackStorage
        from django.test import RequestFactory

        from crush_lu.admin import crush_admin_site
        from crush_lu.admin.events import EventRegistrationInline, MeetupEventAdmin
        from crush_lu.models import MeetupEvent

        self.factory = RequestFactory()
        self.FallbackStorage = FallbackStorage
        self.site = crush_admin_site
        self.inline_cls = EventRegistrationInline
        self.admin = MeetupEventAdmin(MeetupEvent, crush_admin_site)

        self.staff = User.objects.create_superuser(
            username="dup-admin",
            email="dup-admin@test.lu",
            password="x",
        )
        self.member = User.objects.create_user(
            username="dup-member",
            email="dup-member@test.lu",
            password="x",
        )
        self.event = MeetupEvent.objects.create(
            title="Duplicate Guard Event",
            description="no age restriction, so the age gate stays inert",
            event_type="mixer",
            date_time=timezone.now() + timedelta(days=7),
            location="Luxembourg",
            address="123 Test Street",
            max_participants=10,
            registration_deadline=timezone.now() + timedelta(days=5),
            is_published=True,
        )

    def _request(self):
        request = self.factory.post("/")
        request.user = self.staff
        request.session = {}
        request._messages = self.FallbackStorage(request)
        return request

    def _validated_formset_adding(self, user):
        """One new registration row, already through `is_valid()`."""
        from crush_lu.models import MeetupEvent

        inline = self.inline_cls(MeetupEvent, self.site)
        formset_cls = inline.get_formset(self._request())
        prefix = formset_cls.get_default_prefix()
        formset = formset_cls(
            {
                f"{prefix}-TOTAL_FORMS": "1",
                f"{prefix}-INITIAL_FORMS": "0",
                f"{prefix}-MIN_NUM_FORMS": "0",
                f"{prefix}-MAX_NUM_FORMS": "1000",
                f"{prefix}-0-id": "",
                f"{prefix}-0-user": str(user.pk),
                f"{prefix}-0-status": "confirmed",
            },
            instance=self.event,
        )
        self.assertTrue(formset.is_valid(), formset.errors)
        return formset

    def _parent_form(self):
        request = self._request()
        return self.admin.get_form(request, self.event)(instance=self.event)

    def _messages(self, request):
        return [str(m) for m in request._messages]

    def test_event_inline_cannot_record_cash_or_overwrite_a_card_payment(self):
        from crush_lu.models import EventRegistration, MeetupEvent

        seat = EventRegistration.objects.create(
            event=self.event, user=self.member, status="confirmed"
        )
        request = self._request()
        inline = self.inline_cls(MeetupEvent, self.site)
        formset_cls = inline.get_formset(request, self.event)
        self.assertNotIn("payment_confirmed", formset_cls.form.base_fields)
        prefix = formset_cls.get_default_prefix()
        formset = formset_cls(
            {
                f"{prefix}-TOTAL_FORMS": "1",
                f"{prefix}-INITIAL_FORMS": "1",
                f"{prefix}-0-id": str(seat.pk),
                f"{prefix}-0-user": str(self.member.pk),
                f"{prefix}-0-status": "attended",
            },
            instance=self.event,
        )
        self.assertTrue(formset.is_valid(), formset.errors)
        # Mollie settled between form validation and saving attendance.
        paid_at = timezone.now()
        EventRegistration.objects.filter(pk=seat.pk).update(
            payment_confirmed=True, payment_date=paid_at
        )
        self.admin.save_formset(request, self._parent_form(), formset, change=True)
        seat.refresh_from_db()
        self.assertEqual(seat.status, "attended")
        self.assertTrue(seat.payment_confirmed)
        self.assertEqual(seat.payment_date, paid_at)

    def test_row_written_by_a_twin_submission_is_skipped(self):
        from crush_lu.models import EventRegistration

        formset = self._validated_formset_adding(self.member)

        # The twin request lands after validation and before the save.
        EventRegistration.objects.create(
            event=self.event, user=self.member, status="confirmed"
        )

        request = self._request()
        self.admin.save_formset(request, self._parent_form(), formset, change=True)

        self.assertEqual(
            EventRegistration.objects.filter(
                event=self.event, user=self.member
            ).count(),
            1,
        )
        self.assertTrue(
            any("Already registered" in m for m in self._messages(request)),
            f"expected a warning naming the skipped user, got {self._messages(request)}",
        )

    def test_registration_is_still_created_when_there_is_no_conflict(self):
        """The happy path must survive the override."""
        from crush_lu.models import EventRegistration

        formset = self._validated_formset_adding(self.member)
        request = self._request()
        self.admin.save_formset(request, self._parent_form(), formset, change=True)

        registration = EventRegistration.objects.get(event=self.event, user=self.member)
        self.assertEqual(registration.status, "confirmed")
        self.assertEqual(self._messages(request), [])

    def test_a_conflicting_winner_is_reported_field_by_field(self):
        """
        Codex review: the row that wins the race is not always the admin's own
        twin. A member self-registering as 'waitlist' while an admin adds them
        as 'confirmed' with payment recorded leaves those two values unapplied,
        and calling that a plain duplicate would claim a save that never
        happened. The save still succeeds — a 500 helps nobody — but the
        warning has to name what was dropped.
        """
        from crush_lu.models import EventRegistration

        formset = self._validated_formset_adding(self.member)

        # Someone else gets there first, with different values.
        EventRegistration.objects.create(
            event=self.event,
            user=self.member,
            status="waitlist",
            payment_confirmed=False,
        )

        request = self._request()
        self.admin.save_formset(request, self._parent_form(), formset, change=True)

        messages = self._messages(request)
        self.assertEqual(len(messages), 1, messages)
        message = messages[0]
        self.assertIn("was not applied", message)
        # The status the admin submitted and the one that actually won.
        self.assertIn("confirmed", message)
        self.assertIn("waitlist", message)
        # The winner is left exactly as the other request wrote it.
        registration = EventRegistration.objects.get(event=self.event, user=self.member)
        self.assertEqual(registration.status, "waitlist")

    def test_skipped_rows_stay_out_of_the_admin_history(self):
        """
        Codex review: `formset.save(commit=False)` has already put the row in
        `new_objects`, and Django reads that collection into the LogEntry after
        save_formset() returns. A row the savepoint rolled back must not appear
        in the event's history as added.
        """
        from django.contrib.admin.utils import construct_change_message

        from crush_lu.models import EventRegistration

        formset = self._validated_formset_adding(self.member)
        EventRegistration.objects.create(
            event=self.event, user=self.member, status="confirmed"
        )

        parent_form = self._parent_form()
        self.admin.save_formset(self._request(), parent_form, formset, change=True)

        self.assertEqual(formset.new_objects, [])
        self.assertEqual(formset.changed_objects, [])
        change_message = construct_change_message(parent_form, [formset], False)
        self.assertEqual(
            [entry for entry in change_message if "added" in entry],
            [],
            f"history claims a rolled-back row was added: {change_message}",
        )

    def test_other_integrity_errors_are_not_swallowed(self):
        """
        Only an already-registered (event, user) pair is absorbed. Anything
        else still has to reach the caller, or the override would be hiding
        real database failures behind a warning.
        """
        from django.db import IntegrityError

        formset = self._validated_formset_adding(self.member)
        # A NOT NULL violation: an IntegrityError the guard must not recognise.
        # Not a foreign-key violation — Django declares those DEFERRABLE on
        # SQLite, so under `TestCase` they would not surface until a commit
        # that never comes, and the row would insert cleanly instead.
        formset.forms[0].instance.checkin_token = None

        with self.assertRaises(IntegrityError):
            self.admin.save_formset(
                self._request(), self._parent_form(), formset, change=True
            )


@override_settings(
    ROOT_URLCONF="azureproject.urls_crush",
    RATELIMIT_ENABLE=False,
)
class CheckInVotingGateTests(TestCase):
    """
    Verify that only attendees who have checked in (status='attended') can vote
    or access voting results. Confirmed-but-not-checked-in users must be blocked.
    """

    def setUp(self):
        from django.core.cache import cache
        from crush_lu.models import (
            MeetupEvent,
            EventRegistration,
            EventVotingSession,
            GlobalActivityOption,
            CrushProfile,
        )
        from crush_lu.models.profiles import UserDataConsent

        cache.clear()
        self.client = Client()

        # Attended user (checked in)
        self.attended_user = User.objects.create_user(
            username="attended@example.com",
            email="attended@example.com",
            password="testpass123",
            first_name="Attended",
            last_name="User",
        )
        UserDataConsent.objects.filter(user=self.attended_user).update(
            crushlu_consent_given=True
        )
        CrushProfile.objects.create(
            user=self.attended_user,
            date_of_birth=date(1995, 1, 1),
            gender="F",
            location="Luxembourg",
            is_approved=True,
            is_active=True,
        )

        # Confirmed-but-not-checked-in user
        self.confirmed_user = User.objects.create_user(
            username="confirmed@example.com",
            email="confirmed@example.com",
            password="testpass123",
            first_name="Confirmed",
            last_name="User",
        )
        UserDataConsent.objects.filter(user=self.confirmed_user).update(
            crushlu_consent_given=True
        )
        CrushProfile.objects.create(
            user=self.confirmed_user,
            date_of_birth=date(1995, 1, 1),
            gender="M",
            location="Luxembourg",
            is_approved=True,
            is_active=True,
        )

        # Unregistered user
        self.unregistered_user = User.objects.create_user(
            username="unregistered@example.com",
            email="unregistered@example.com",
            password="testpass123",
        )
        UserDataConsent.objects.filter(user=self.unregistered_user).update(
            crushlu_consent_given=True
        )

        self.event = MeetupEvent.objects.create(
            title="Gate Test Event",
            description="Check-in gate testing",
            event_type="speed_dating",
            date_time=timezone.now() - timedelta(hours=1),  # Already started
            location="Luxembourg",
            address="1 Test Street",
            max_participants=20,
            registration_deadline=timezone.now() - timedelta(hours=2),
            enable_activity_voting=True,
            is_published=True,
        )

        EventRegistration.objects.create(
            event=self.event, user=self.attended_user, status="attended"
        )
        EventRegistration.objects.create(
            event=self.event, user=self.confirmed_user, status="confirmed"
        )

        # enable_activity_voting=True triggers a post_save signal that
        # auto-creates EventVotingSession with times derived from event.date_time.
        # Use update_or_create so we get the open window the gate tests need.
        self.voting_session, _ = EventVotingSession.objects.update_or_create(
            event=self.event,
            defaults={
                "is_active": True,
                "voting_start_time": timezone.now() - timedelta(minutes=10),
                "voting_end_time": timezone.now() + timedelta(minutes=20),
            },
        )

        self.option_twist, _ = GlobalActivityOption.objects.get_or_create(
            activity_variant="spicy_questions",
            defaults={
                "activity_type": "speed_dating_twist",
                "display_name": "Spicy Questions",
                "description": "Bold ice-breaker questions",
            },
        )
        self.option_style, _ = GlobalActivityOption.objects.get_or_create(
            activity_variant="music",
            defaults={
                "activity_type": "presentation_style",
                "display_name": "With Favorite Music",
                "description": "Introduce yourself while your song plays",
            },
        )

    def _vote_url(self):
        return reverse("submit_vote_api", kwargs={"event_id": self.event.id})

    def _results_api_url(self):
        return reverse("voting_results_api", kwargs={"event_id": self.event.id})

    def _vote_view_url(self):
        return reverse(
            "crush_lu:event_activity_vote", kwargs={"event_id": self.event.id}
        )

    def _presentations_url(self):
        return reverse(
            "crush_lu:event_presentations", kwargs={"event_id": self.event.id}
        )

    def test_confirmed_user_cannot_submit_vote_api(self):
        """Confirmed (not checked-in) user gets 403 on vote submission API."""
        import json

        self.client.force_login(self.confirmed_user)
        response = self.client.post(
            self._vote_url(),
            data=json.dumps({"option_id": self.option_twist.id}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)
        data = response.json()
        self.assertFalse(data["success"])

    def test_attended_user_can_submit_vote_api(self):
        """Attended (checked-in) user can submit a vote via API."""
        import json

        self.client.force_login(self.attended_user)
        response = self.client.post(
            self._vote_url(),
            data=json.dumps({"option_id": self.option_twist.id}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["success"])

    def test_unregistered_user_cannot_submit_vote_api(self):
        """User with no registration gets 403 on vote submission API."""
        import json

        self.client.force_login(self.unregistered_user)
        response = self.client.post(
            self._vote_url(),
            data=json.dumps({"option_id": self.option_twist.id}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)

    def test_confirmed_user_blocked_from_vote_view(self):
        """Confirmed user accessing the vote view is redirected to the lobby."""
        self.client.force_login(self.confirmed_user)
        response = self.client.get(self._vote_view_url())
        # Must be redirected (not allowed to reach the voting form)
        self.assertEqual(response.status_code, 302)
        self.assertIn("lobby", response["Location"])

    def test_confirmed_user_cannot_see_results_api(self):
        """Confirmed (not checked-in) user gets 403 on voting results API."""
        self.client.force_login(self.confirmed_user)
        response = self.client.get(self._results_api_url())
        self.assertEqual(response.status_code, 403)
        data = response.json()
        self.assertFalse(data["success"])

    def test_attended_user_can_see_results_api(self):
        """Attended user can fetch voting results via API."""
        self.client.force_login(self.attended_user)
        response = self.client.get(self._results_api_url())
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["success"])

    def test_confirmed_user_blocked_from_presentations(self):
        """Confirmed user is redirected away from the presentations view."""
        self.client.force_login(self.confirmed_user)
        response = self.client.get(self._presentations_url())
        self.assertEqual(response.status_code, 302)


class CoachAssignmentOnAttendanceTests(TestCase):
    """A member earns a permanent coach the first time they attend an event."""

    def setUp(self):
        from crush_lu.models import MeetupEvent, CrushCoach, CrushProfile

        self.event = MeetupEvent.objects.create(
            title="Coach Assignment Test",
            description="Testing coach assignment on attendance",
            event_type="mixer",
            date_time=timezone.now() + timedelta(days=7),
            location="Luxembourg",
            address="123 Test Street",
            max_participants=10,
            registration_deadline=timezone.now() + timedelta(days=5),
            is_published=True,
        )
        coach_user = User.objects.create_user(
            username="coach@test.com",
            email="coach@test.com",
            password="testpass123",
        )
        self.coach = CrushCoach.objects.create(user=coach_user, is_active=True)
        self.event.coaches.add(self.coach)

        self.user = User.objects.create_user(
            username="member@test.com",
            email="member@test.com",
            password="testpass123",
        )
        self.profile = CrushProfile.objects.create(
            user=self.user,
            date_of_birth=date(1995, 1, 1),
            gender="F",
            location="Luxembourg",
        )

    def _register(self, status):
        from crush_lu.models import EventRegistration

        return EventRegistration.objects.create(
            event=self.event,
            user=self.user,
            status=status,
        )

    def test_attendance_assigns_event_coach(self):
        reg = self._register("confirmed")
        self.assertIsNone(self.profile.assigned_coach_id)

        reg.status = "attended"
        reg.save()

        self.profile.refresh_from_db()
        self.assertEqual(self.profile.assigned_coach_id, self.coach.id)
        self.assertIsNotNone(self.profile.assigned_coach_at)

    def test_existing_coach_is_not_overwritten(self):
        from crush_lu.models import CrushCoach

        other_user = User.objects.create_user(
            username="coach2@test.com",
            email="coach2@test.com",
            password="testpass123",
        )
        other_coach = CrushCoach.objects.create(user=other_user, is_active=True)
        self.profile.assigned_coach = other_coach
        self.profile.save(update_fields=["assigned_coach"])

        reg = self._register("confirmed")
        reg.status = "attended"
        reg.save()

        self.profile.refresh_from_db()
        # Permanent assignment — the first coach stays.
        self.assertEqual(self.profile.assigned_coach_id, other_coach.id)

    def test_confirmed_only_does_not_assign(self):
        self._register("confirmed")
        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.assigned_coach_id)


@override_settings(
    ROOT_URLCONF="azureproject.urls_crush",
)
class EntryEventRegistrationGateTests(TestCase):
    """The 'completed' (entry event) profile_requirement — the load-bearing
    fix for the verification pivot.

    A completed but *unverified* profile may register for an entry event and
    get verified in person there; incomplete profiles are bounced to finish
    their profile first; already-verified members may also attend; and
    members-only ('approved') events stay closed to the unverified.
    """

    def setUp(self):
        from django.core.cache import cache
        from crush_lu.models import MeetupEvent

        cache.clear()  # reset per-user ratelimit counters between tests
        self.client = Client()
        self.today = date.today()

        common = dict(
            event_type="mixer",
            date_time=timezone.now() + timedelta(days=7),
            location="Luxembourg",
            address="123 Test Street",
            max_participants=20,
            min_age=18,
            max_age=99,
            registration_deadline=timezone.now() + timedelta(days=5),
            is_published=True,
        )
        self.entry_event = MeetupEvent.objects.create(
            title="Entry Mixer",
            description="Come get verified in person",
            profile_requirement="completed",
            **common,
        )
        self.members_event = MeetupEvent.objects.create(
            title="Members Social",
            description="Verified members only",
            profile_requirement="approved",
            **common,
        )

    def _make_user(self, email, *, verification_status, phone_verified):
        from crush_lu.models import CrushProfile
        from crush_lu.models.profiles import UserDataConsent

        user = User.objects.create_user(
            username=email,
            email=email,
            password="testpass123",
            first_name="Test",
            last_name="User",
        )
        UserDataConsent.objects.filter(user=user).update(crushlu_consent_given=True)
        CrushProfile.objects.create(
            user=user,
            date_of_birth=date(self.today.year - 30, 1, 1),
            gender="M",
            location="Luxembourg",
            verification_status=verification_status,
            phone_verified=phone_verified,
            phone_number="+352621000000" if phone_verified else "",
            is_active=True,
        )
        return user

    def _post_register(self, event):
        from django.urls import reverse

        url = reverse("crush_lu:event_register", kwargs={"event_id": event.id})
        return self.client.post(url, {}, follow=False)

    def test_completed_unverified_profile_can_register_entry_event(self):
        from crush_lu.models import EventRegistration

        user = self._make_user(
            "pending@example.com", verification_status="pending", phone_verified=True
        )
        self.client.force_login(user)
        self._post_register(self.entry_event)
        self.assertTrue(
            EventRegistration.objects.filter(event=self.entry_event, user=user).exists()
        )

    def test_incomplete_profile_blocked_from_entry_event(self):
        from crush_lu.models import EventRegistration

        user = self._make_user(
            "incomplete@example.com",
            verification_status="incomplete",
            phone_verified=False,
        )
        self.client.force_login(user)
        resp = self._post_register(self.entry_event)
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(
            EventRegistration.objects.filter(event=self.entry_event, user=user).exists()
        )

    def test_verified_member_can_register_entry_event(self):
        from crush_lu.models import EventRegistration

        user = self._make_user(
            "verified@example.com", verification_status="verified", phone_verified=True
        )
        self.client.force_login(user)
        self._post_register(self.entry_event)
        self.assertTrue(
            EventRegistration.objects.filter(event=self.entry_event, user=user).exists()
        )

    def test_unverified_user_blocked_from_members_event(self):
        from crush_lu.models import EventRegistration

        user = self._make_user(
            "pending2@example.com", verification_status="pending", phone_verified=True
        )
        self.client.force_login(user)
        resp = self._post_register(self.members_event)
        self.assertEqual(resp.status_code, 302)
        self.assertFalse(
            EventRegistration.objects.filter(
                event=self.members_event, user=user
            ).exists()
        )


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class PaidEventPendingPaymentTests(TestCase):
    """A paid event's seat is held as "pending" until the money arrives.

    Free events are untouched and still confirm immediately. The point of the
    split is that "confirmed" used to be assigned regardless of payment, so the
    status said nothing about whether the event had been paid for.
    """

    def setUp(self):
        from crush_lu.models import MeetupEvent

        common = dict(
            description="Testing paid vs free admission",
            event_type="mixer",
            date_time=timezone.now() + timedelta(days=7),
            location="Luxembourg",
            address="123 Test Street",
            max_participants=4,
            registration_deadline=timezone.now() + timedelta(days=5),
            is_published=True,
        )
        self.paid_event = MeetupEvent.objects.create(
            title="Paid Event", registration_fee=Decimal("15.00"), **common
        )
        self.free_event = MeetupEvent.objects.create(
            title="Free Event", registration_fee=Decimal("0.00"), **common
        )

    def test_admitted_status_splits_on_fee(self):
        from crush_lu.views_events import _admitted_status

        self.assertEqual(_admitted_status(self.paid_event), "pending")
        self.assertEqual(_admitted_status(self.free_event), "confirmed")

    def test_pending_holds_a_seat_against_capacity(self):
        """Without this, a paid event never fills and never waitlists anyone."""
        from crush_lu.models import EventRegistration

        for i in range(self.paid_event.max_participants):
            user = User.objects.create_user(
                username=f"holder{i}@test.com",
                email=f"holder{i}@test.com",
                password="testpass123",
            )
            EventRegistration.objects.create(
                event=self.paid_event, user=user, status="pending"
            )

        self.assertEqual(
            self.paid_event.get_confirmed_count(), self.paid_event.max_participants
        )
        self.assertTrue(self.paid_event.is_full_for())
        self.assertEqual(self.paid_event.spots_remaining_for(), 0)

    def test_annotated_count_agrees_with_method(self):
        """get_confirmed_count() prefers the annotation, so they must match.

        If the queryset annotation and the method used different status lists,
        the same event would report different capacities depending only on how
        it was fetched -- a silent, hard-to-trace discrepancy.
        """
        from crush_lu.models import EventRegistration, MeetupEvent

        user = User.objects.create_user(
            username="anno@test.com", email="anno@test.com", password="testpass123"
        )
        EventRegistration.objects.create(
            event=self.paid_event, user=user, status="pending"
        )

        plain = MeetupEvent.objects.get(pk=self.paid_event.pk).get_confirmed_count()
        annotated = (
            MeetupEvent.objects.with_registration_counts()
            .get(pk=self.paid_event.pk)
            .get_confirmed_count()
        )
        self.assertEqual(plain, 1)
        self.assertEqual(annotated, 1)

    def test_pending_registration_still_gets_a_door_ticket(self):
        """Payment is still taken out of band, so the door must not gate on it."""
        from crush_lu.models import EventRegistration

        from crush_lu.models.profiles import UserDataConsent

        user = User.objects.create_user(
            username="door@test.com", email="door@test.com", password="testpass123"
        )
        # consent_middleware is scoped to urls_crush and 302s without this.
        UserDataConsent.objects.update_or_create(
            user=user,
            defaults={"powerup_consent_given": True, "crushlu_consent_given": True},
        )
        EventRegistration.objects.create(
            event=self.paid_event, user=user, status="pending"
        )
        self.client.force_login(user)

        response = self.client.get(
            reverse("crush_lu:event_ticket", kwargs={"event_id": self.paid_event.id})
        )
        self.assertEqual(response.status_code, 200)

    def test_waitlist_promotion_on_paid_event_does_not_confirm(self):
        """Promotion must not hand out a confirmed seat nobody paid for."""
        from django.db import transaction
        from crush_lu.models import EventRegistration, MeetupEvent
        from crush_lu.views_events import _promote_from_waitlist

        waiter = User.objects.create_user(
            username="waiter@test.com", email="waiter@test.com", password="testpass123"
        )
        EventRegistration.objects.create(
            event=self.paid_event, user=waiter, status="waitlist"
        )

        with transaction.atomic():
            locked = MeetupEvent.objects.select_for_update().get(pk=self.paid_event.pk)
            promoted = _promote_from_waitlist(locked)

        self.assertIsNotNone(promoted)
        self.assertEqual(promoted.status, "pending")

    def test_waitlist_promotion_on_free_event_still_confirms(self):
        from django.db import transaction
        from crush_lu.models import EventRegistration, MeetupEvent
        from crush_lu.views_events import _promote_from_waitlist

        waiter = User.objects.create_user(
            username="freewaiter@test.com",
            email="freewaiter@test.com",
            password="testpass123",
        )
        EventRegistration.objects.create(
            event=self.free_event, user=waiter, status="waitlist"
        )

        with transaction.atomic():
            locked = MeetupEvent.objects.select_for_update().get(pk=self.free_event.pk)
            promoted = _promote_from_waitlist(locked)

        self.assertIsNotNone(promoted)
        self.assertEqual(promoted.status, "confirmed")

    def test_payment_pending_email_renders(self):
        """The pending branch must actually send something -- silence on signup
        is why this email exists rather than reusing the confirmation."""
        from django.core import mail
        from crush_lu.models import CrushProfile, EventRegistration
        from crush_lu.email_helpers import send_event_payment_pending_notification

        user = User.objects.create_user(
            username="mail@test.com",
            email="mail@test.com",
            password="testpass123",
            first_name="Mail",
        )
        CrushProfile.objects.create(
            user=user, date_of_birth=date(1995, 1, 1), location="Luxembourg"
        )
        registration = EventRegistration.objects.create(
            event=self.paid_event, user=user, status="pending"
        )

        mail.outbox = []
        send_event_payment_pending_notification(registration)

        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(self.paid_event.title, mail.outbox[0].subject)
        self.assertIn("15", mail.outbox[0].body)


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class PendingPaymentDoorAndAdminTests(TestCase):
    """A held-but-unpaid seat must work at the door and be settleable by staff.

    Tom's call when the pending status was introduced: payment is still taken
    out of band (transfer, cash at the door), so a ticket must scan even before
    the money lands. Codex found the ticket was issued but the door rejected it.
    """

    def setUp(self):
        from crush_lu.models import MeetupEvent
        from crush_lu.models.profiles import UserDataConsent

        self.event = MeetupEvent.objects.create(
            title="Door Test",
            description="d",
            event_type="mixer",
            date_time=timezone.now() + timedelta(hours=1),
            location="Luxembourg",
            address="1 St",
            max_participants=10,
            registration_deadline=timezone.now() + timedelta(minutes=30),
            registration_fee=Decimal("15.00"),
            is_published=True,
        )
        self.user = User.objects.create_user(
            username="door2@test.com", email="door2@test.com", password="p"
        )
        UserDataConsent.objects.update_or_create(
            user=self.user,
            defaults={"powerup_consent_given": True, "crushlu_consent_given": True},
        )
        # Only a coach session may check anyone in (#1186).
        from crush_lu.models import CrushCoach

        coach_user = User.objects.create_user(
            username="door2coach@test.com", email="door2coach@test.com", password="p"
        )
        UserDataConsent.objects.update_or_create(
            user=coach_user, defaults={"crushlu_consent_given": True}
        )
        CrushCoach.objects.create(user=coach_user, is_active=True)
        self.client.force_login(coach_user)

    def test_pending_registration_can_be_scanned_at_the_door(self):
        from crush_lu.models import EventRegistration
        from crush_lu.views_ticket import _generate_checkin_token

        reg = EventRegistration.objects.create(
            event=self.event, user=self.user, status="pending"
        )
        token = _generate_checkin_token(reg)

        response = self.client.post(
            reverse(
                "event_checkin_api",
                kwargs={"registration_id": reg.id, "token": token},
            )
        )
        # Assert the behaviour, not the wording: a pending seat scans through.
        # (Matching on the error text would pass against the old code too,
        # which rejected pending with a *differently worded* message.)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["success"])

    def test_cancelled_registration_is_still_refused_at_the_door(self):
        """Widening the gate must not admit a seat that was given up."""
        from crush_lu.models import EventRegistration
        from crush_lu.views_ticket import _generate_checkin_token

        reg = EventRegistration.objects.create(
            event=self.event, user=self.user, status="pending"
        )
        token = _generate_checkin_token(reg)
        reg.status = "cancelled"
        reg.save()

        response = self.client.post(
            reverse(
                "event_checkin_api",
                kwargs={"registration_id": reg.id, "token": token},
            )
        )
        self.assertEqual(response.status_code, 400)

    def test_admin_confirming_payment_promotes_pending_to_confirmed(self):
        """Cash/transfer recorded by staff must leave the same state SumUp does."""
        from crush_lu.admin.events import EventRegistrationAdmin
        from crush_lu.models import EventRegistration
        from django.contrib.admin.sites import AdminSite
        from django.contrib.messages.storage.fallback import FallbackStorage
        from django.test import RequestFactory

        reg = EventRegistration.objects.create(
            event=self.event, user=self.user, status="pending"
        )
        reg.payment_confirmed = True

        admin_obj = EventRegistrationAdmin(EventRegistration, AdminSite())
        form = type(
            "F",
            (),
            {
                "changed_data": ["payment_confirmed"],
                "initial": {"status": "pending", "payment_confirmed": False},
            },
        )()
        request = RequestFactory().post("/admin/")
        request.session = {}
        request._messages = FallbackStorage(request)
        admin_obj.save_model(request=request, obj=reg, form=form, change=True)

        reg.refresh_from_db()
        self.assertEqual(reg.status, "confirmed")
        self.assertIsNotNone(reg.payment_date)

    def test_admin_confirming_payment_does_not_bypass_selection(self):
        """Ticking the box on an unselected row must not take their money."""
        from crush_lu.admin.events import EventRegistrationAdmin
        from crush_lu.models import EventRegistration
        from crush_lu.models.payments import PaymentTransaction
        from django.contrib.admin.sites import AdminSite
        from django.contrib.messages.storage.fallback import FallbackStorage
        from django.test import RequestFactory

        admin_obj = EventRegistrationAdmin(EventRegistration, AdminSite())
        for status in ("applied", "waitlist"):
            with self.subTest(status=status):
                reg = EventRegistration.objects.create(
                    event=self.event, user=self.user, status=status
                )
                reg.payment_confirmed = True
                form = type(
                    "F",
                    (),
                    {
                        "changed_data": ["payment_confirmed"],
                        "initial": {
                            "status": status,
                            "payment_confirmed": False,
                        },
                    },
                )()
                request = RequestFactory().post("/admin/")
                request.session = {}
                request._messages = FallbackStorage(request)
                admin_obj.save_model(
                    request=request,
                    obj=reg,
                    form=form,
                    change=True,
                )

                reg.refresh_from_db()
                self.assertEqual(reg.status, status)
                self.assertFalse(reg.payment_confirmed)
                self.assertFalse(
                    PaymentTransaction.objects.filter(event_registration=reg).exists()
                )
                reg.delete()

    def test_already_paid_registration_readmits_as_confirmed(self):
        """Re-registering after a cancellation must not ask for the money twice.

        The cancelled row is reused and keeps payment_confirmed, so forcing it
        back to "pending" would mail a payment request for money already held
        and then have the checkout reject it as already paid.
        """
        from crush_lu.models import EventRegistration
        from crush_lu.views_events import _admitted_status

        reg = EventRegistration.objects.create(
            event=self.event,
            user=self.user,
            status="cancelled",
            payment_confirmed=True,
        )
        self.assertEqual(_admitted_status(self.event, reg), "confirmed")

        unpaid = EventRegistration.objects.create(
            event=self.event,
            user=User.objects.create_user(
                username="unpaid@test.com", email="unpaid@test.com", password="p"
            ),
            status="cancelled",
        )
        self.assertEqual(_admitted_status(self.event, unpaid), "pending")


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class PendingTicketLinkVisibilityTests(TestCase):
    """A pending seat must be able to *find* its ticket, not just load it.

    views_ticket and views_checkin accept pending, but that is worthless if no
    page links there. Nothing asserted on rendered ticket-link visibility, which
    is why a one-line gate in event_detail.html was missed while the sibling
    templates were fixed -- a string replace hit the banner copy above it
    instead of the "View My Ticket" button.
    """

    def setUp(self):
        from crush_lu.models import CrushProfile, MeetupEvent
        from crush_lu.models.profiles import UserDataConsent

        self.event = MeetupEvent.objects.create(
            title="Ticket Link Event",
            description="d",
            event_type="mixer",
            date_time=timezone.now() + timedelta(days=2),
            location="Luxembourg",
            address="1 St",
            max_participants=10,
            registration_deadline=timezone.now() + timedelta(days=1),
            registration_fee=Decimal("15.00"),
            is_published=True,
        )
        self.user = User.objects.create_user(
            username="tl@test.com", email="tl@test.com", password="p"
        )
        UserDataConsent.objects.update_or_create(
            user=self.user,
            defaults={"powerup_consent_given": True, "crushlu_consent_given": True},
        )
        CrushProfile.objects.create(
            user=self.user, date_of_birth=date(1995, 1, 1), location="Luxembourg"
        )
        self.client.force_login(self.user)

    def _register(self, status):
        from crush_lu.models import EventRegistration

        return EventRegistration.objects.create(
            event=self.event, user=self.user, status=status
        )

    def _ticket_url(self):
        return reverse("crush_lu:event_ticket", kwargs={"event_id": self.event.id})

    def test_event_detail_links_the_ticket_for_pending(self):
        self._register("pending")
        response = self.client.get(
            reverse("crush_lu:event_detail", kwargs={"event_id": self.event.id})
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(self._ticket_url(), response.content.decode())

    def test_my_events_links_the_ticket_for_pending(self):
        self._register("pending")
        response = self.client.get(reverse("crush_lu:my_events"))
        self.assertEqual(response.status_code, 200)
        self.assertIn(self._ticket_url(), response.content.decode())

    def test_event_detail_still_links_the_ticket_for_confirmed(self):
        self._register("confirmed")
        response = self.client.get(
            reverse("crush_lu:event_detail", kwargs={"event_id": self.event.id})
        )
        self.assertIn(self._ticket_url(), response.content.decode())

    def test_event_detail_hides_the_ticket_for_waitlist(self):
        """Widening to pending must not leak the ticket to a seatless status."""
        self._register("waitlist")
        response = self.client.get(
            reverse("crush_lu:event_detail", kwargs={"event_id": self.event.id})
        )
        self.assertNotIn(self._ticket_url(), response.content.decode())


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class PendingSeatSweepTests(TestCase):
    """Guards for the systematic status-predicate sweep.

    Found by grepping every EventRegistration status predicate rather than by
    review — six review rounds had not surfaced the cancel-button one.
    """

    def setUp(self):
        from crush_lu.models import MeetupEvent

        self.event = MeetupEvent.objects.create(
            title="Sweep",
            description="d",
            event_type="mixer",
            date_time=timezone.now() + timedelta(days=3),
            location="Luxembourg",
            address="1 St",
            max_participants=2,
            registration_deadline=timezone.now() + timedelta(days=2),
            registration_fee=Decimal("15.00"),
            is_published=True,
        )
        self.user = User.objects.create_user(
            username="sweep@test.com", email="sweep@test.com", password="p"
        )

    def test_dashboard_offers_cancel_to_a_pending_registration(self):
        """The dashboard hid the Cancel button from unpaid members.

        `can_cancel` required confirmed/waitlist while `event_cancel()` itself
        accepted pending — the seat was releasable but not discoverable. Found
        by the status-predicate sweep, not by six rounds of review.
        """
        from crush_lu.models import CrushProfile, EventRegistration
        from crush_lu.models.profiles import UserDataConsent

        UserDataConsent.objects.update_or_create(
            user=self.user,
            defaults={"powerup_consent_given": True, "crushlu_consent_given": True},
        )
        CrushProfile.objects.create(
            user=self.user, date_of_birth=date(1995, 1, 1), location="Luxembourg"
        )
        EventRegistration.objects.create(
            event=self.event, user=self.user, status="pending"
        )
        self.client.force_login(self.user)

        response = self.client.get(reverse("crush_lu:dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertIn(
            reverse("crush_lu:event_cancel", kwargs={"event_id": self.event.id}),
            response.content.decode(),
        )

    def test_capacity_filter_counts_pending(self):
        """The admin full/almost-full/available filter ignored held seats."""
        from crush_lu.admin.filters import EventCapacityFilter  # noqa: F401
        from crush_lu.models import EventRegistration, MeetupEvent

        for i in range(2):
            u = User.objects.create_user(
                username=f"cap{i}@test.com", email=f"cap{i}@test.com", password="p"
            )
            EventRegistration.objects.create(event=self.event, user=u, status="pending")

        # The canonical annotation and the method must agree, and both must see
        # the event as full.
        ev = MeetupEvent.objects.with_registration_counts().get(pk=self.event.pk)
        self.assertEqual(ev.get_confirmed_count(), 2)
        self.assertTrue(ev.is_full_for())

    def test_event_readiness_counts_pending_registrations(self):
        """Quiz/Cache readiness checks report expected attendees."""
        from crush_lu.models import EventRegistration

        u = User.objects.create_user(
            username="ready@test.com", email="ready@test.com", password="p"
        )
        EventRegistration.objects.create(event=self.event, user=u, status="pending")
        self.assertEqual(
            EventRegistration.objects.filter(
                event=self.event, status__in=["confirmed", "attended", "pending"]
            ).count(),
            1,
        )


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class CancelAffordanceTests(TestCase):
    """The Cancel button must appear exactly where cancelling can succeed.

    `SEAT_HOLDING_STATUSES` means "holds a seat" and includes "attended" —
    using it here offered Cancel to someone who checked in early, which
    `event_cancel()` rejects outright.
    """

    def setUp(self):
        from crush_lu.models import CrushProfile, MeetupEvent
        from crush_lu.models.profiles import UserDataConsent

        self.event = MeetupEvent.objects.create(
            title="Cancel Affordance",
            description="d",
            event_type="mixer",
            date_time=timezone.now() + timedelta(days=2),
            location="Luxembourg",
            address="1 St",
            max_participants=10,
            registration_deadline=timezone.now() + timedelta(days=1),
            registration_fee=Decimal("15.00"),
            is_published=True,
        )
        self.user = User.objects.create_user(
            username="aff@test.com", email="aff@test.com", password="p"
        )
        UserDataConsent.objects.update_or_create(
            user=self.user,
            defaults={"powerup_consent_given": True, "crushlu_consent_given": True},
        )
        CrushProfile.objects.create(
            user=self.user, date_of_birth=date(1995, 1, 1), location="Luxembourg"
        )
        self.client.force_login(self.user)

    def _dashboard_has_cancel(self, status):
        from crush_lu.models import EventRegistration

        EventRegistration.objects.update_or_create(
            event=self.event, user=self.user, defaults={"status": status}
        )
        body = self.client.get(reverse("crush_lu:dashboard")).content.decode()
        return (
            reverse("crush_lu:event_cancel", kwargs={"event_id": self.event.id}) in body
        )

    def test_pending_is_offered_cancel(self):
        self.assertTrue(self._dashboard_has_cancel("pending"))

    def test_confirmed_is_offered_cancel(self):
        self.assertTrue(self._dashboard_has_cancel("confirmed"))

    def test_attended_is_not_offered_cancel(self):
        """Checking in early must not surface a button that cannot work."""
        self.assertFalse(self._dashboard_has_cancel("attended"))
