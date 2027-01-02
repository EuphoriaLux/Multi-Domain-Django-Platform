from contextlib import nullcontext

from django.db import models, transaction
from django.db.models.functions import Lower
from django.contrib.auth.models import User
from django.core.validators import RegexValidator
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from datetime import timedelta, timezone as dt_timezone
import logging
import os
import uuid

# Storage selection for ImageField using Django 4.2+ storages utility
# Using storages.backends ensures consistent migration state across environments
# because Django stores the alias reference, not the evaluated storage instance
from django.core.files.storage import storages, default_storage

from crush_lu.request_memo import remember

logger = logging.getLogger(__name__)


def get_crush_photo_storage():
    """
    Return the appropriate storage backend for crush profile photos.
    - Production: Uses 'crush_private' storage alias (CrushProfilePhotoStorage with SAS tokens)
    - Development: Uses default storage (local filesystem)

    Using the storages utility ensures Django's migration system sees a consistent
    callable reference, preventing false "model changes detected" warnings.
    """
    try:
        from django.core.files.storage.base import Storage

        storage = storages["crush_private"]
        # Validate the backend is a proper Storage instance (guards against
        # broken native extensions where AzureStorage falls back to object)
        if not isinstance(storage, Storage):
            return default_storage
        return storage
    except Exception:
        # Fall back to default storage in development
        return default_storage


# Callable used by all photo fields - Django calls this when needed
crush_photo_storage = get_crush_photo_storage


def user_photo_path(instance, filename):
    """
    Generate user-organized path for profile photos.
    Structure: users/{user_id}/photos/{uuid}_{filename}

    Benefits:
    - Easy to find all photos for a specific user
    - Simple GDPR deletion (delete user folder)
    - Better organization in Azure Storage Explorer
    - UUID prefix prevents filename conflicts
    """
    # Get file extension
    ext = os.path.splitext(filename)[1].lower()
    # Generate unique filename with UUID
    unique_filename = f"{uuid.uuid4().hex}{ext}"
    # Return path: users/{user_id}/photos/{unique_filename}
    return f"users/{instance.user.id}/photos/{unique_filename}"


def coach_photo_path(instance, filename):
    """
    Generate path for coach profile photos.
    Structure: coaches/{user_id}/{uuid}.{ext}
    """
    ext = os.path.splitext(filename)[1].lower()
    unique_filename = f"{uuid.uuid4().hex}{ext}"
    return f"coaches/{instance.user.id}/{unique_filename}"


def user_export_path(instance, filename):
    """
    Generate path for user data exports (GDPR compliance, profile exports).
    Structure: users/{user_id}/exports/{uuid}_{filename}

    Used for:
    - GDPR data export requests
    - Profile backup exports
    - Any user-generated exportable data

    Args:
        instance: Model instance with a 'user' attribute
        filename: Original filename

    Returns:
        str: Path in format users/{user_id}/exports/{uuid}_{filename}
    """
    ext = os.path.splitext(filename)[1].lower()
    # Keep original filename for clarity in exports
    base_name = os.path.splitext(os.path.basename(filename))[0]
    unique_filename = f"{uuid.uuid4().hex}_{base_name}{ext}"
    return f"users/{instance.user.id}/exports/{unique_filename}"


class SpecialUserExperience(models.Model):
    """
    Admin-configurable special user experience for VIP/special users.
    The user it is linked to (``linked_user``) receives a personalized,
    unique Crush.lu experience. first_name/last_name only label the record:
    matching on them let any namesake open someone else's private journey,
    so legacy name-only experiences must be linked once with
    ``manage.py link_special_experiences`` (or by hand in the admin).
    """

    first_name = models.CharField(
        max_length=150, help_text=_("First name to match (case-insensitive)")
    )
    last_name = models.CharField(
        max_length=150, help_text=_("Last name to match (case-insensitive)")
    )
    linked_user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="special_experiences",
        help_text=_(
            "Direct link to user (bypasses name matching). Used for gifted journeys."
        ),
    )
    is_active = models.BooleanField(
        default=True, help_text=_("Enable/disable this special experience")
    )

    # Customization options
    custom_welcome_title = models.CharField(
        max_length=200,
        default="Welcome to Your Special Journey",
        help_text=_("Custom welcome message title"),
    )
    custom_welcome_message = models.TextField(
        default="Something magical awaits you...",
        help_text=_("Custom welcome message body"),
    )
    custom_theme_color = models.CharField(
        max_length=7,
        default="#FF1493",
        help_text=_("Hex color code for custom theme (e.g., #FF1493 for deep pink)"),
    )
    animation_style = models.CharField(
        max_length=20,
        choices=[
            ("hearts", _("Floating Hearts")),
            ("stars", _("Sparkling Stars")),
            ("roses", _("Falling Rose Petals")),
            ("fireworks", _("Fireworks")),
            ("aurora", _("Aurora Borealis")),
        ],
        default="hearts",
        help_text=_("Animation effect on welcome screen"),
    )

    # Auto-approve and special permissions
    auto_approve_profile = models.BooleanField(
        default=True,
        help_text=_("Automatically approve this user's profile (skip coach review)"),
    )
    skip_waitlist = models.BooleanField(
        default=True, help_text=_("Skip event waitlists - always get confirmed spot")
    )
    vip_badge = models.BooleanField(
        default=True, help_text=_("Display VIP badge on profile")
    )

    # Custom landing page URL (optional)
    custom_landing_url = models.CharField(
        max_length=200,
        blank=True,
        help_text=_("Optional: Custom landing page path (e.g., 'special-welcome')"),
    )

    # Tracking
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    last_triggered_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_("Last time this special experience was triggered"),
    )
    trigger_count = models.PositiveIntegerField(
        default=0, help_text=_("Number of times this experience has been triggered")
    )

    class Meta:
        verbose_name = _("Special User Experience")
        verbose_name_plural = _("Special User Experiences")
        constraints = [
            # For legacy name-matching: unique (first_name, last_name) when no linked_user
            models.UniqueConstraint(
                fields=["first_name", "last_name"],
                condition=models.Q(linked_user__isnull=True),
                name="unique_name_when_no_linked_user",
            ),
            # Each user can only have one directly-linked special experience
            models.UniqueConstraint(
                fields=["linked_user"],
                condition=models.Q(linked_user__isnull=False),
                name="unique_linked_user",
            ),
        ]

    def __str__(self):
        return f"Special Experience for {self.first_name} {self.last_name}"

    @classmethod
    def active_for_user(cls, user):
        """Return the active experience linked to ``user``, or None.

        The single access check for special journeys: only a direct
        ``linked_user`` link grants access, never a first/last name match.
        """
        if user is None or not user.is_authenticated:
            return None
        return cls.objects.filter(linked_user=user, is_active=True).first()

    def matches_user(self, user):
        """Check if this special experience belongs to the given user.

        Only an active experience whose ``linked_user`` is ``user`` matches;
        first_name/last_name are never used (a namesake must not match).
        """
        if not self.is_active:
            return False
        return bool(self.linked_user_id) and self.linked_user_id == user.id

    def trigger(self):
        """Mark this experience as triggered"""
        self.last_triggered_at = timezone.now()
        self.trigger_count += 1
        self.save(update_fields=["last_triggered_at", "trigger_count"])

    @property
    def journey(self):
        """
        Backwards compatibility: return the Wonderland journey.
        Use this for code that expects the old OneToOne relationship.
        """
        return self.journeys.filter(journey_type="wonderland").first()

    @property
    def advent_calendar_journey(self):
        """Get the Advent Calendar journey for this user"""
        return self.journeys.filter(journey_type="advent_calendar").first()

    def get_journey(self, journey_type="wonderland"):
        """Get a specific journey by type"""
        return self.journeys.filter(journey_type=journey_type).first()

    def has_journey(self, journey_type):
        """Check if user has a specific journey type"""
        return self.journeys.filter(journey_type=journey_type).exists()


class CrushCoach(models.Model):
    """Crush coaches who review and approve profiles"""

    user = models.OneToOneField(User, on_delete=models.CASCADE)
    bio = models.TextField(max_length=500, blank=True)
    specializations = models.CharField(
        max_length=200,
        blank=True,
        help_text=_("e.g., Young professionals, Students, 30+, etc."),
    )
    # Coach profile photo (stored in same private container as user photos)
    photo = models.ImageField(
        upload_to=coach_photo_path,
        blank=True,
        null=True,
        storage=crush_photo_storage,
        help_text=_("Coach profile photo shown to users"),
    )
    spoken_languages = models.JSONField(
        default=list,
        blank=True,
        help_text=_("Languages the coach can speak for profile reviews"),
    )
    phone_number = models.CharField(
        max_length=20,
        blank=True,
        validators=[
            RegexValidator(
                regex=r"^\+?[\d\s\-().]{7,20}$",
                message=_("Enter a valid phone number (e.g., +352 621 123 456)."),
            )
        ],
        help_text=_("Coach's direct phone number for WhatsApp and calls"),
    )
    # Meta Cloud API phone number ID of the coach's WhatsApp number, once it
    # has moved off the phone app into the Crush Luxembourg WABA. Inbound
    # messages to that number land in the coach's crush.lu inbox instead of a
    # phone. Admin-only: a coach repointing it would read someone else's chats.
    # db_default: code from before this column (rollback re-swap) inserts
    # coaches without it.
    whatsapp_phone_number_id = models.CharField(
        max_length=32,
        blank=True,
        default="",
        db_default="",
        help_text=_(
            "Meta phone number ID of this coach's WhatsApp Cloud API number. "
            "Set it once the number is registered in WhatsApp Manager; leave "
            "blank while the coach still uses the WhatsApp app."
        ),
    )
    # Admin-only: whoever sets it decides whose Microsoft photo gets replaced.
    # db_default on both: code from before these columns still inserts coaches.
    microsoft_account = models.EmailField(
        blank=True,
        default="",
        db_default="",
        help_text=(
            "Sign-in address of this coach's Microsoft 365 account, e.g. "
            "Alex@crush.lu. Their coach photo is then used as the Microsoft "
            "profile photo too. Leave blank for no sync."
        ),
    )
    # Which account and photo were uploaded last (services/coach_microsoft_photo).
    microsoft_photo_key = models.CharField(
        max_length=400, blank=True, default="", db_default="", editable=False
    )
    is_active = models.BooleanField(default=True)
    max_active_reviews = models.PositiveIntegerField(
        default=10,
        help_text=_("Maximum number of profiles this coach can review simultaneously"),
    )

    # Premium membership — members choose a coach from the directory.
    accepting_premium = models.BooleanField(
        default=False,
        help_text=_("Show this coach in the premium directory for members to choose"),
    )
    max_premium_members = models.PositiveIntegerField(
        default=15,
        help_text=_("Maximum number of premium members this coach takes on"),
    )

    # What this coach may do with the "Create a post" page (hub.coach_posts).
    # Admin-only: it decides who can publish on the Crush.lu accounts.
    # db_default: code from before this column still inserts coaches.
    POSTING_OFF = "off"
    POSTING_REVIEW = "review"
    POSTING_DIRECT = "direct"
    POSTING_CHOICES = [
        (POSTING_OFF, "Off: the page is hidden"),
        (POSTING_REVIEW, "With approval in the Hub"),
        (POSTING_DIRECT, "Direct publication"),
    ]
    posting_right = models.CharField(
        max_length=10,
        choices=POSTING_CHOICES,
        default=POSTING_DIRECT,
        db_default=POSTING_DIRECT,
        help_text="What this coach may do on the 'Create a post' page.",
    )

    # Hybrid Coach Review System (see plan: crush-lu-hybrid-cached-catmull.md)
    WORKING_MODE_CHOICES = [
        ("spontaneous", _("Spontaneous — I call users on my own schedule")),
        ("hybrid", _("Hybrid — I call users but also accept bookings")),
        ("booking", _("Booking-first — users pick a slot from my calendar")),
    ]
    working_mode = models.CharField(
        max_length=20,
        choices=WORKING_MODE_CHOICES,
        default="spontaneous",
        help_text=_("How this coach prefers to conduct screening calls"),
    )
    availability_windows = models.JSONField(
        default=list,
        blank=True,
        help_text=_(
            "List of weekly availability windows, each {'day': 'tuesday', "
            "'start': '18:00', 'end': '21:00', 'label': 'Tuesday evenings'}"
        ),
    )
    is_away = models.BooleanField(
        default=False,
        help_text=_("Temporarily exclude this coach from new assignments"),
    )
    away_until = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_("Optional end date for the away period. NULL = indefinite"),
    )
    hybrid_features_enabled = models.BooleanField(
        default=False,
        help_text=_(
            "Per-coach opt-in flag for the Hybrid Coach Review System. "
            "Gated in addition to settings.HYBRID_COACH_SYSTEM_ENABLED."
        ),
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["whatsapp_phone_number_id"],
                condition=~models.Q(whatsapp_phone_number_id=""),
                name="crushcoach_unique_whatsapp_phone_number_id",
            ),
            models.UniqueConstraint(
                Lower("microsoft_account"),
                condition=~models.Q(microsoft_account=""),
                name="crushcoach_unique_microsoft_account",
                violation_error_message=(
                    "Another coach already uses this Microsoft account."
                ),
            ),
        ]

    LANGUAGE_DISPLAY = {
        "en": {"name": _("English"), "flag": "\U0001f1ec\U0001f1e7"},
        "de": {"name": _("Deutsch"), "flag": "\U0001f1e9\U0001f1ea"},
        "fr": {"name": _("Français"), "flag": "\U0001f1eb\U0001f1f7"},
        "lu": {"name": _("Lëtzebuergesch"), "flag": "\U0001f1f1\U0001f1fa"},
    }

    def __str__(self):
        return f"Coach: {self.user.get_full_name() or self.user.username}"

    @property
    def has_coaching_planning(self):
        """True when members can book this coach for a 1:1 coaching session.

        Spontaneous coaches always can: the member sends a request and the
        coach calls back to set a time (Tom, 2026-12-03). Hybrid and
        booking-first coaches need at least one weekly hours window. Same
        rule as ``crush_lu.models.coaching.bookable_coaches``.
        """
        from crush_lu.models.coaching import (
            COACHING_CALLBACK_MODE,
            COACHING_WORKING_MODES,
        )

        if self.working_mode == COACHING_CALLBACK_MODE:
            return True
        return self.working_mode in COACHING_WORKING_MODES and bool(
            self.availability_windows
        )

    @property
    def coaching_by_callback(self):
        """Members request a coaching session and this coach calls back."""
        from crush_lu.models.coaching import COACHING_CALLBACK_MODE

        return self.working_mode == COACHING_CALLBACK_MODE

    @property
    def get_spoken_languages_display(self):
        """Return list of dicts with code/name/flag for each spoken language."""
        if not self.spoken_languages:
            return []
        return [
            {
                "code": code,
                "name": str(self.LANGUAGE_DISPLAY.get(code, {}).get("name", code)),
                "flag": self.LANGUAGE_DISPLAY.get(code, {}).get("flag", ""),
            }
            for code in self.spoken_languages
            if code in self.LANGUAGE_DISPLAY
        ]

    @property
    def whatsapp_number(self):
        """Return phone_number formatted for wa.me links (digits only, no +)."""
        if not self.phone_number:
            return ""
        import re

        return re.sub(r"[^\d]", "", self.phone_number)

    def get_active_reviews_count(self):
        return self.profilesubmission_set.filter(status="pending").count()

    def can_accept_reviews(self):
        return (
            self.is_active and self.get_active_reviews_count() < self.max_active_reviews
        )

    def get_premium_members_count(self):
        """Number of ACTIVE paid/comped premium members with this coach.

        Counts ``PremiumMembership`` rows that grant Premium, NOT
        ``assigned_members`` — coach assignment also happens without payment
        (0150 backfill, attendance auto-assign), and counting those would
        wrongly exhaust ``max_premium_members`` capacity.
        """
        # Memberships that still grant Premium (services/premium_billing): an
        # expired one stops holding a seat even if the lapse sweep never ran.
        from crush_lu.services.premium_billing import entitled_q

        return self.premium_memberships.filter(entitled_q()).count()

    def can_accept_premium(self):
        """Whether this coach is available to be chosen by a new premium member."""
        return (
            self.is_active
            and self.accepting_premium
            and not self.is_away
            and self.get_premium_members_count() < self.max_premium_members
        )


class CrushProfile(models.Model):
    """User profile for Crush.lu platform"""

    GENDER_CHOICES = [
        ("M", _("Male")),
        ("F", _("Female")),
        ("NB", _("Non-binary")),
        ("O", _("Other")),
        ("P", _("Prefer not to say")),
    ]

    COMPLETION_STATUS_CHOICES = [
        ("not_started", _("Not Started")),
        ("step1", _("Step 1: Basic Info Saved")),
        ("step2", _("Step 2: About You Saved")),
        ("step3", _("Step 3: Photos Saved")),
        # Historical value — the 4-step wizard used to have a "Coach Selected"
        # sub-step before coach selection moved out to step 3 of the outer
        # onboarding journey. Kept as a legacy choice so migrations don't break,
        # but renamed to "Review" to match the current wizard's fourth sub-step.
        ("step4", _("Step 4: Review")),
        ("submitted", _("Submitted for Review")),
    ]

    VERIFICATION_STATUS_CHOICES = [
        ("incomplete", _("Incomplete")),  # profile form not done / not submitted
        (
            "pending",
            _("Pending"),
        ),  # submitted, awaiting verification (LuxID or coach at event)
        ("verified", _("Verified")),  # LuxId verified or grandfathered coach-approved
        ("rejected", _("Rejected")),  # admin/system rejected
    ]

    # Records HOW a profile reached verification_status='verified'. Empty until
    # verified. Enables distinct badges and method-based event gating.
    VERIFICATION_METHOD_CHOICES = [
        ("luxid", _("LuxID identity")),  # government OIDC self-serve
        ("coach_event", _("Coach at event")),  # any coach verified a walk-in in person
        ("premium_coach", _("Premium coach")),  # member's assigned premium coach
        ("coach_call", _("Coach call")),  # checked on a call, not in person
        ("admin", _("Verified by Crush.lu")),  # manual approval by staff/admin
        ("legacy", _("Legacy")),  # grandfathered / pre-method approvals
    ]

    user = models.OneToOneField(User, on_delete=models.CASCADE)

    # Completion tracking (legacy — kept for migration; replaced by verification_status)
    completion_status = models.CharField(
        max_length=20,
        choices=COMPLETION_STATUS_CHOICES,
        default="not_started",
        help_text=_("Track which step user completed"),
    )
    # Note: Screening call tracking has been consolidated into ProfileSubmission.review_call_completed
    # The Step 1 screening system was redundant and has been removed

    # Verification status — single source of truth replacing completion_status + is_approved
    verification_status = models.CharField(
        max_length=20,
        choices=VERIFICATION_STATUS_CHOICES,
        default="incomplete",
        db_index=True,
        help_text=_("User's verification and profile completion state"),
    )
    submitted_for_verification_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_(
            "When the member last submitted the profile and started waiting to "
            "get verified. Drives the verification reminders; empty for "
            "profiles submitted before this field existed."
        ),
    )
    verification_method = models.CharField(
        max_length=20,
        choices=VERIFICATION_METHOD_CHOICES,
        blank=True,
        default="",
        db_index=True,
        help_text=_("How the profile became verified (set at the verification point)"),
    )
    is_community_supporter = models.BooleanField(
        default=False,
        db_index=True,
        help_text=_("Whether user has donated to support Crush.lu"),
    )

    # Onboarding Journey (Step 1 of 7: /welcome/)
    INTENT_PROBE_CHOICES = [
        ("events", _("I want to meet people at real events")),
        ("curious", _("I'm curious but still exploring")),
        ("online", _("I want online dating, events are a bonus")),
        ("friend", _("A friend recommended it")),
    ]
    welcome_seen_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_("First time the user saw the /welcome/ page. Gates re-entry."),
    )
    intent_probe = models.CharField(
        max_length=16,
        blank=True,
        choices=INTENT_PROBE_CHOICES,
        help_text=_("Which of the 4 intent options the user picked on /welcome/."),
    )
    coach_intro_seen_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_(
            "First time the user saw the step-3 coach intro page. Advances the journey past step 3."
        ),
    )

    # Draft storage for profile creation
    draft_data = models.JSONField(
        default=dict,
        blank=True,
        help_text=_("Temporary storage for incomplete/invalid step data"),
    )
    last_draft_saved = models.DateTimeField(
        null=True, blank=True, help_text=_("Timestamp of last auto-save")
    )
    draft_expires_at = models.DateTimeField(
        null=True, blank=True, help_text=_("Auto-delete inactive drafts after 30 days")
    )

    # Basic Info (Step 1 - REQUIRED for initial save)
    date_of_birth = models.DateField(null=True, blank=True)
    gender = models.CharField(max_length=2, choices=GENDER_CHOICES, blank=True)
    phone_number = models.CharField(
        max_length=20,
        blank=True,
        db_index=True,
        validators=[
            RegexValidator(
                regex=r"^\+[\d\s\-().]{7,20}$",
                message=_("Enter a valid phone number (e.g., +352 621 123 456)."),
            )
        ],
    )  # Required in form, not model
    phone_verified = models.BooleanField(
        default=False, help_text=_("Whether phone was verified via SMS OTP")
    )
    phone_verified_at = models.DateTimeField(
        null=True, blank=True, help_text=_("When phone was verified")
    )
    phone_verification_uid = models.CharField(
        max_length=128,
        null=True,
        blank=True,
        db_index=True,
        help_text=_("Firebase UID from phone verification (for audit/anti-replay)"),
    )
    not_on_whatsapp = models.BooleanField(
        default=False,
        help_text=_(
            "Set when Meta reports this number is not a WhatsApp user (error 131026). "
            "We stop attempting WhatsApp and fall back to email."
        ),
    )
    location = models.CharField(
        max_length=100, blank=True, help_text=_("City/Region in Luxembourg")
    )

    # Profile Content (Step 2 - Optional until completion)
    # DEPRECATED (2026 Event Identity redesign): bio/interests are being
    # replaced by the structured Event Identity fields below (interests_new,
    # ask_me_about, event_vibe). The columns are retained during the transition
    # — hidden from all member/attendee surfaces, coach-visible only — and are
    # hard-deleted later (spec O6). Do not add new writers.
    bio = models.TextField(
        max_length=500,
        blank=True,
        help_text=_(
            "DEPRECATED (Event Identity redesign): legacy free-text bio, coach-visible only"
        ),
    )
    interests = models.TextField(
        max_length=300,
        blank=True,
        help_text=_(
            "DEPRECATED (Event Identity redesign): legacy free-text interests, coach-visible only"
        ),
    )
    # Ideal Crush Preferences (optional)
    preferred_age_min = models.PositiveSmallIntegerField(
        default=18, help_text=_("Minimum preferred age")
    )
    preferred_age_max = models.PositiveSmallIntegerField(
        default=99, help_text=_("Maximum preferred age")
    )
    preferred_genders = models.JSONField(
        default=list, blank=True, help_text=_("Gender codes the user is interested in")
    )

    FIRST_STEP_CHOICES = [
        ("i_initiate", _("I prefer to make the first step")),
        ("they_initiate", _("I prefer the other person to make the first step")),
        ("no_preference", _("No preference")),
    ]

    first_step_preference = models.CharField(
        max_length=20,
        choices=FIRST_STEP_CHOICES,
        blank=True,
        default="",
        help_text=_("Who should make the first step?"),
    )

    # Matching: Qualities, Defects, and Sought Qualities
    qualities = models.ManyToManyField(
        "crush_lu.Trait",
        blank=True,
        related_name="profiles_as_quality",
        limit_choices_to={"trait_type": "quality"},
        help_text=_("Your top 5 qualities (max 5)"),
    )
    defects = models.ManyToManyField(
        "crush_lu.Trait",
        blank=True,
        related_name="profiles_as_defect",
        limit_choices_to={"trait_type": "defect"},
        help_text=_("Your top 5 defects (max 5)"),
    )
    sought_qualities = models.ManyToManyField(
        "crush_lu.Trait",
        blank=True,
        related_name="profiles_seeking",
        limit_choices_to={"trait_type": "quality"},
        help_text=_("Top 5 qualities you seek in a partner (max 5)"),
    )
    astro_enabled = models.BooleanField(
        default=True,
        help_text=_("Include zodiac compatibility in matching score"),
    )

    # Photos (using private storage in production with SAS tokens)
    # Path structure: users/{user_id}/photos/{uuid}.{ext}
    # Using lazy storage ensures consistent migration state across environments
    photo_1 = models.ImageField(
        upload_to=user_photo_path, blank=True, null=True, storage=crush_photo_storage
    )
    photo_verification_key = models.CharField(
        max_length=255,
        blank=True,
        default="",
        editable=False,
        help_text=_(
            "Exact photo_1 storage key last verified in person. A different "
            "current key invalidates the verified-photo badge."
        ),
    )
    photo_verified_at = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        help_text=_("When the current primary photo was verified in person"),
    )
    photo_2 = models.ImageField(
        upload_to=user_photo_path, blank=True, null=True, storage=crush_photo_storage
    )
    photo_3 = models.ImageField(
        upload_to=user_photo_path, blank=True, null=True, storage=crush_photo_storage
    )

    # Online Coach Photo Review / Vetting (for Crush Connect and safe discovery)
    PHOTO_REVIEW_STATUS_CHOICES = [
        ("pending", _("Pending Review")),
        ("approved", _("Approved / Authentic")),
        ("needs_revision", _("Needs Revision (Unclear / Inappropriate)")),
        ("flagged_fake", _("Flagged Fake / Suspicious")),
    ]
    photo_review_status = models.CharField(
        max_length=20,
        choices=PHOTO_REVIEW_STATUS_CHOICES,
        default="pending",
        db_index=True,
        help_text=_("Coach online photo review status for Crush Connect"),
    )
    photo_review_key = models.CharField(
        max_length=255,
        blank=True,
        default="",
        editable=False,
        help_text=_("Storage key of photo_1 when reviewed; change invalidates review"),
    )
    photo_reviewed_at = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        help_text=_("When the current photo was reviewed by a coach"),
    )
    photo_reviewed_by = models.ForeignKey(
        "crush_lu.CrushCoach",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="photo_reviews_conducted",
        help_text=_("Coach who reviewed the current photo"),
    )
    photo_review_notes = models.CharField(
        max_length=255,
        blank=True,
        default="",
        help_text=_("Internal note from coach on photo decision"),
    )

    # Privacy Settings
    show_full_name = models.BooleanField(
        default=False,
        help_text=_("Show full name (if false, only first name is shown)"),
    )
    show_exact_age = models.BooleanField(
        default=True, help_text=_("Show exact age (if false, show age range)")
    )
    # Language Preference
    preferred_language = models.CharField(
        max_length=5,
        choices=[
            ("en", _("English")),
            ("de", _("Deutsch")),
            ("fr", _("Français")),
        ],
        default="en",
        help_text=_("Preferred language for emails and notifications"),
    )
    # Whether preferred_language above is an answer or just the default.
    #
    # The field is default="en" and non-blank, so "en" alone cannot tell a
    # member who chose English from one who never opened the setting — and the
    # two want opposite treatment on routes outside i18n_patterns, which have
    # no /fr/ prefix and fall back to Accept-Language. Without this flag the
    # only safe reading of a stored "en" is "no answer given", which hands an
    # explicit-English member a French page on a French browser.
    #
    # Set by the language switcher (views_language.set_language_with_profile),
    # and only there: values inferred on the member's behalf — signup's
    # request.LANGUAGE_CODE, a LuxID locale claim — deliberately leave it
    # False, because inferring a language is not the member answering.
    # Read by utils.i18n.get_onscreen_language.
    language_explicitly_set = models.BooleanField(
        default=False,
        help_text=_(
            "True when the member picked their language themselves, rather "
            "than it being inferred from their browser or LuxID locale."
        ),
    )

    # --- Event Identity (2026 redesign) ------------------------------------
    # Structured replacement for the free-text bio/interests fields above:
    # "what people discover about you at events." See the Event Identity spec
    # (ai-memory-hub/specs/2026-07-21-crush-event-identity-redesign.md).
    interests_new = models.ManyToManyField(
        "crush_lu.Interest",
        blank=True,
        related_name="event_profiles",
        help_text=_("Curated event interests (max 8) — replaces free-text interests"),
    )
    # Up to 3 Interest ids (a subset of interests_new) highlighted as
    # "Ask me about…" conversation-starter chips on event slides / attendee cards.
    ask_me_about = models.JSONField(
        default=list,
        blank=True,
        help_text=_("Up to 3 interest ids to highlight as conversation starters"),
    )

    EVENT_VIBE_CHOICES = [
        ("dance_floor", _("First one on the dance floor")),
        ("quiet_corner", _("Quiet corner conversations")),
        ("meet_everyone", _("Here to meet everyone")),
        ("dragged_along", _("Dragged along by friends")),
        ("at_the_bar", _("I'll be at the bar — come say hi")),
    ]
    event_vibe = models.CharField(
        max_length=20,
        choices=EVENT_VIBE_CHOICES,
        blank=True,
        default="",
        help_text=_("Your event vibe — one chip shown on event surfaces"),
    )

    # Event Languages (languages user can speak at in-person events)
    EVENT_LANGUAGE_CHOICES = [
        ("en", _("English")),
        ("de", _("Deutsch")),
        ("fr", _("Français")),
        ("lu", _("Lëtzebuergesch")),
    ]
    event_languages = models.JSONField(
        default=list,
        blank=True,
        help_text=_("Languages the user can speak at in-person events"),
    )

    # Wallet passes
    apple_pass_serial = models.CharField(
        max_length=64, blank=True, help_text=_("Apple Wallet pass serial number")
    )
    apple_auth_token = models.CharField(
        max_length=64, blank=True, help_text=_("Apple Wallet authentication token")
    )
    google_wallet_object_id = models.CharField(
        max_length=128, blank=True, help_text=_("Google Wallet object ID")
    )
    show_photo_on_wallet = models.BooleanField(
        default=True, help_text=_("Show profile photo on wallet card")
    )

    # Outlook contact sync
    outlook_contact_id = models.CharField(
        max_length=255,
        blank=True,
        help_text=_("Microsoft Graph contact ID for Outlook sync"),
    )
    outlook_photo_key = models.CharField(
        max_length=255,
        blank=True,
        help_text=_(
            "photo_1 storage key last uploaded to the Outlook contact, so "
            "unchanged photos are not re-uploaded on every sync"
        ),
    )

    # Referral Rewards
    MEMBERSHIP_TIER_CHOICES = [
        ("basic", _("Basic")),
        ("bronze", _("Bronze")),
        ("silver", _("Silver")),
        ("gold", _("Gold")),
    ]
    referral_points = models.PositiveIntegerField(
        default=0, help_text=_("Points earned from referrals")
    )
    membership_tier = models.CharField(
        max_length=20,
        choices=MEMBERSHIP_TIER_CHOICES,
        default="basic",
        help_text=_("Membership tier based on referral activity"),
    )

    # Status (is_approved is legacy — replaced by verification_status == 'verified')
    is_approved = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    approved_at = models.DateTimeField(null=True, blank=True)

    # Self-service, reversible "Take a break" (UX Wave 3 · WP13). Distinct
    # from `is_active` (soft-deactivation/ban) and from ProfileSubmission's
    # coach-SLA `is_paused` (an unrelated review-workflow field). While set,
    # the member is excluded from event invitation/campaign audiences and
    # marketing sends (see newsletter_service.exclude_on_break_users) and
    # Connect matching (mirrored onto CrushConnectMembership.pause()/
    # reactivate() by take_a_break()/resume_from_break() below). No expiry —
    # the member resumes from the dashboard banner. Transactional/security
    # emails are unaffected; they never go through the marketing audience
    # resolvers this field gates.
    on_break_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        help_text=_(
            "Set while the member has taken a self-service break — hides them "
            "from events, Connect matching and marketing until they resume."
        ),
    )

    # Coach assignment — permanent per-user, set at first event or ticket purchase
    assigned_coach = models.ForeignKey(
        "crush_lu.CrushCoach",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="assigned_members",
        help_text=_("Permanently assigned coach (set at first event attendance)"),
    )
    assigned_coach_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_("When this coach was assigned"),
    )

    # Metadata
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["phone_number"],
                condition=~models.Q(phone_number=""),
                name="unique_non_empty_phone_number",
            ),
        ]

    def __str__(self):
        return f"{self.user.get_full_name() or self.user.username}'s Crush Profile"

    @property
    def age(self):
        if not self.date_of_birth:
            return None
        # Defensive check: date_of_birth should be a date object but may be corrupted
        if not hasattr(self.date_of_birth, "year"):
            return None
        today = timezone.now().date()
        return (
            today.year
            - self.date_of_birth.year
            - (
                (today.month, today.day)
                < (self.date_of_birth.month, self.date_of_birth.day)
            )
        )

    @property
    def age_range(self):
        age = self.age
        if age is None:
            return "Not specified"
        if age < 25:
            return "18-24"
        elif age < 30:
            return "25-29"
        elif age < 35:
            return "30-34"
        elif age < 40:
            return "35-39"
        elif age < 45:
            return "40-44"
        elif age < 50:
            return "45-49"
        elif age < 55:
            return "50-54"
        elif age < 60:
            return "55-59"
        else:
            return "60+"

    def get_age_range(self):
        """Method version of age_range for templates"""
        return self.age_range

    @property
    def age_display(self):
        """Returns age string respecting show_exact_age privacy setting."""
        if self.age is None:
            return ""
        if self.show_exact_age:
            return str(self.age)
        return self.age_range

    @property
    def display_name(self):
        if self.show_full_name:
            return self.user.get_full_name() or self.user.username
        return self.user.first_name or self.user.username.split("@")[0]

    @property
    def city(self):
        """Alias for location field"""
        return self.location

    # --- Event Identity display helpers (2026 redesign, spec §7) -----------
    # Read-only accessors for the structured fields that replace the free-text
    # bio/interests snippet on member/attendee/coach surfaces. All of these read
    # ``interests_new`` through the relation manager, so a caller that renders
    # them in a loop must ``prefetch_related("interests_new")`` (and callers do)
    # to keep the display N+1-free.

    @property
    def ask_me_about_interests(self):
        """The ``Interest`` objects flagged as conversation starters.

        Returned in the member's declared ``ask_me_about`` order and restricted
        to interests that are *still* selected, so a retired-but-kept or
        de-selected id can never render a dangling chip (mirrors the form's
        subset rule). See the Event Identity form's ``clean`` (forms.py).
        """
        ids = self.ask_me_about or []
        if not ids:
            return []
        by_pk = {interest.pk: interest for interest in self.interests_new.all()}
        return [by_pk[i] for i in ids if i in by_pk]

    @property
    def event_interest_chips(self):
        """All selected interests, conversation-starters first.

        Ask-me-about interests sort to the front (in declared order) so that a
        truncated chip row — e.g. the attendee card's ``|slice:":3"`` — always
        keeps the starters the member chose to highlight.
        """
        ask = self.ask_me_about or []
        order = {pk: idx for idx, pk in enumerate(ask)}
        ask_set = set(ask)
        interests = list(self.interests_new.all())
        highlighted = sorted(
            (i for i in interests if i.pk in ask_set),
            key=lambda i: order.get(i.pk, 0),
        )
        rest = [i for i in interests if i.pk not in ask_set]
        return highlighted + rest

    @property
    def has_event_identity(self):
        """True when there is *displayable* structured Event Identity content.

        Only the vibe and selected interests count. ``ask_me_about`` is
        deliberately excluded: it is a subset of ``interests_new`` when valid, so
        it adds nothing here, and a stale id left after de-selection would
        otherwise flag identity that resolves to zero chips — rendering an empty
        heading/container on the surfaces that gate on this (see
        ``ask_me_about_interests``).
        """
        return bool(self.event_vibe or list(self.interests_new.all()))

    def checkin_interest_labels(self, limit=3):
        """Up to ``limit`` taxonomy labels for the check-in toast (no free text).

        Repurposes the toast's ``interests`` line to structured labels so event
        staff still see a themed hint without the legacy free-text field ever
        leaving the server (spec §7 / §13 JSON-producer coverage).
        """
        return [interest.label for interest in list(self.interests_new.all())[:limit]]

    def get_missing_fields(self):
        """
        Returns a list of missing required fields for profile completion.
        Used to show users what they need to fill in.
        """
        missing = []

        # Step 1: Basic Info (Required)
        if not self.date_of_birth:
            missing.append(
                {"field": "date_of_birth", "label": _("Date of Birth"), "step": 1}
            )
        if not self.gender:
            missing.append({"field": "gender", "label": _("Gender"), "step": 1})
        if not self.phone_number:
            missing.append(
                {"field": "phone_number", "label": _("Phone Number"), "step": 1}
            )
        if not self.phone_verified:
            missing.append(
                {"field": "phone_verified", "label": _("Phone Verification"), "step": 1}
            )
        # Location is optional for fast-track event verification
        # if not self.location:
        #     missing.append({"field": "location", "label": _("Location"), "step": 1})

        # Step 2: About You (bio and interests are optional)

        # Step 3: Photos (At least one required for Connect, optional for event verification)
        # if not self.photo_1:
        #     missing.append({"field": "photo_1", "label": _("Profile Photo"), "step": 3})

        # Step 3: Event Languages (At least one required)
        if not self.event_languages:
            missing.append(
                {"field": "event_languages", "label": _("Event Languages"), "step": 3}
            )

        return missing

    @property
    def is_profile_complete(self):
        """Check if all required fields are filled"""
        return len(self.get_missing_fields()) == 0

    @property
    def wizard_step(self):
        """
        Returns the next incomplete wizard sub-step, or None when the profile
        is fully filled in and ready to submit for verification. Derived from
        field presence so no DB write is needed.

        The numbers match the Alpine create-profile wizard sub-steps so the
        value can be written straight to ``data-initial-step``:
            1 Basic Info · 2 About You · 3 Photos · 4 Review
        "About You" (step 2) holds only optional fields, so it is never a
        resume target — a returning user is taken to the first *required*
        missing step instead.
        Preferences (Ideal Crush) were removed from the wizard and moved to
        the Crush Connect onboarding flow.

        Mirrors get_missing_fields() requirements: phone_verified is required
        for non-LuxId users; LuxId users have it set automatically by the signal.
        """
        if not (
            self.date_of_birth
            and self.gender
            and self.phone_number
            and self.phone_verified
        ):
            return 1  # Basic Info
        # event_languages lives on the Photos sub-step and is required by
        # get_missing_fields() — without this check a user missing only their
        # event languages would resume on Basic Info instead of step 3.
        if not self.event_languages:
            return 3  # Photos & event languages
        return None  # complete — can submit

    @property
    def review_status(self):
        """Status of the latest ProfileSubmission (pending/approved/rejected/revision/recontact_coach), or None."""
        latest = self.profilesubmission_set.order_by("-submitted_at").first()
        return latest.status if latest else None

    @staticmethod
    def luxid_account_querysets(user_ref):
        """Querysets identifying a LuxID link for ``user_ref`` (pk or OuterRef).

        LuxID is reached two ways: the dedicated ``luxid`` provider, or the
        generic ``openid_connect`` provider configured as the LuxID SocialApp
        (``provider_id="luxid"``). The generic OIDC provider is shared with
        other platforms (e.g. LinkedIn on Entreprinder), so a bare
        ``openid_connect`` account must NOT be assumed to be LuxID — only
        accounts whose token belongs to the LuxID app count. Mirrors the
        runtime check in views and the 0153 backfill.

        Returns ``(native_qs, oidc_token_qs)`` — a user has LuxID when either
        is non-empty.
        """
        from allauth.socialaccount.models import SocialAccount, SocialToken

        native = SocialAccount.objects.filter(user=user_ref, provider="luxid")
        oidc_token = SocialToken.objects.filter(
            account__user=user_ref,
            account__provider="openid_connect",
            app__provider="openid_connect",
            app__provider_id="luxid",
        )
        return native, oidc_token

    @property
    def has_luxid_connected(self) -> bool:
        """True when the user has a LuxID social account linked.

        ``verification_method`` only records how the profile FIRST became
        verified, so a coach-verified member who links LuxID later keeps
        ``method='coach_event'`` — the SocialAccount is the authoritative
        store for "LuxID is connected". Used by the Crush Connect catalogue
        gate (LuxID is the ticket into the candidate pool).
        """
        native, oidc_token = self.luxid_account_querysets(self.user_id)
        return remember(
            ("luxid_connected", self.user_id),
            lambda: native.exists() or oidc_token.exists(),
        )

    @property
    def has_attended_event(self) -> bool:
        """True when the user has coach-verified in-person event attendance.

        In-person attendance confirmed by a coach (recorded via verification_method
        in ('coach_event', 'premium_coach') or an attended event registration
        stamped with coach check-in provenance) provides physical identity/age
        verification, serving as an alternative verification path to LuxID for
        members without a Luxembourgish digital ID (Issue #539 / Task 4.2).
        """
        from crush_lu.real_person_check_rules import (
            COACH_ATTESTED_VERIFICATION_METHODS,
        )

        from .events import EventRegistration

        if self.verification_status != "verified":
            return False

        if self.verification_method in COACH_ATTESTED_VERIFICATION_METHODS:
            return True

        attended = EventRegistration.objects.filter(
            user_id=self.user_id,
            status="attended",
        )
        # A coach scanning a member who already has a coach grants no new one,
        # and the event may be run by someone other than the assigned coach —
        # the photo attestation is the trace that scan does leave. Kept in step
        # with `services.crush_connect.filter_connect_identity_verified`, which
        # is the queryset form of this same gate.
        evidence = (
            models.Q(checkin_scanned_by_coach__isnull=False)
            | models.Q(checkin_granted_coach__isnull=False)
            | ~models.Q(checkin_attested_photo_key="")
        )
        if self.assigned_coach_id is not None:
            evidence |= models.Q(event__coaches=self.assigned_coach_id)
        return remember(
            ("attended_event", self.user_id, self.assigned_coach_id),
            attended.filter(evidence).exists,
        )

    @property
    def is_coach_call_verified(self) -> bool:
        """True while the profile is verified and a coach did it on a call.

        A call shows that a real person answered; nobody saw them. It opens
        Crush Connect and the Mix (see ``is_connect_identity_verified``) and
        never Connect Week, which reads ``has_attended_event`` or a video
        check instead.
        """
        from crush_lu.real_person_check_rules import COACH_CALL_VERIFICATION_METHOD

        return (
            self.verification_status == "verified"
            and self.verification_method == COACH_CALL_VERIFICATION_METHOD
        )

    @property
    def is_connect_identity_verified(self) -> bool:
        """True when the user may enter Crush Connect (onboarding, the Mix).

        Satisfied by:
        1. A coach verified the member on a call (owner decision, 2026-12-13), OR
        2. LuxID connected (cryptographic government digital ID / DOB), OR
        3. In-person event attendance (physically verified at door check-in by coaches).

        Kept in step with ``services.crush_connect.filter_connect_identity_verified``,
        the queryset form of this gate. Connect Week is a separate, stricter
        gate (``connect_phase.cycle_access_open``).
        """
        return (
            self.is_coach_call_verified
            or self.has_luxid_connected
            or self.has_attended_event
        )

    @property
    def is_photo_verified(self) -> bool:
        """Whether the currently displayed primary photo was attested in person.

        Attendance and ``verification_method`` describe the member, not a
        particular file. The badge is therefore valid only while ``photo_1``
        still has the exact storage key a coach saw at the door.
        """
        current_key = getattr(self.photo_1, "name", "") or ""
        return bool(
            current_key
            and self.photo_verification_key
            and self.photo_verification_key == current_key
        )

    @property
    def public_verification(self):
        """Strongest verification to display, independent of Connect eligibility."""
        from crush_lu.services.public_verification import public_verification

        return public_verification(self)

    @property
    def real_person_badge(self) -> str:
        """Evidence specific to the current photo or a real-person check.

        ``"in_person"`` when a coach attested the current photo at the door;
        otherwise ``"video"`` or ``"voice"`` from a Connect real-person check;
        otherwise ``""``. Precedence matters: the door badge is the stronger
        claim and costs no query, and with the badge flag off nothing but the
        door badge is ever shown, without touching the database.

        A check badge is valid only while the profile is still verified and
        active and ``approved_at`` still equals the value it was granted
        against, so a de-verification or re-verification ends it. A save that
        takes the profile out of ``verified`` also deletes the badge row
        (``end_real_person_badge_if_deverified``), for the one writer that
        leaves ``approved_at`` alone: the admin change form. A video
        badge is also tied to the photo the coach compared: if ``photo_1`` was
        replaced since, the badge becomes ``"voice"``, which stays true (a
        coach did speak to the person behind this account).

        Spec: ai-memory-hub/specs/2026-10-24-crush-connect-real-person-check.md
        """
        from crush_lu.services.real_person_check import (
            granted_badge_medium,
            real_person_badge_visible,
        )

        if self.is_photo_verified:
            return "in_person"
        if not real_person_badge_visible():
            return ""
        return granted_badge_medium(self)

    def end_real_person_badge_if_deverified(self, was_verified: bool) -> None:
        """End the Connect badge and video admission when this profile left verified.

        ``was_verified`` is the stored status before the write. The badge's
        ``approved_at`` snapshot already ends it for every writer that moves
        that value; this covers one that does not (the admin change form, where
        ``approved_at`` is read-only), so ticking a member verified again never
        brings back a badge no coach has re-granted. Costs a query only on that
        transition. A queryset ``update()`` never reaches here, which is why the
        snapshot stays the primary mechanism.

        Spec: ai-memory-hub/specs/2026-10-24-crush-connect-real-person-check.md
        """
        if was_verified and self.verification_status != "verified":
            from crush_lu.services.connect_verification import (
                invalidate_video_admissions,
            )
            from crush_lu.services.real_person_check import discard_badge

            discard_badge(self.pk)
            invalidate_video_admissions(self.pk)

    @property
    def is_photo_review_approved(self) -> bool:
        """Whether the current primary image has a coach's online approval."""
        return self.is_photo_field_review_approved("photo_1")

    def get_photo_field_review_state(self, photo_field: str):
        """Return the current exact-file decision, treating stale keys as pending."""
        if photo_field not in ("photo_1", "photo_2", "photo_3"):
            raise ValueError(f"Unsupported profile photo field: {photo_field}")
        current_key = getattr(getattr(self, photo_field), "name", "") or ""
        if not current_key:
            return None
        if not self.pk:
            return None

        state = None
        prefetched = getattr(self, "_prefetched_objects_cache", {}).get(
            "photo_review_states"
        )
        if prefetched is not None:
            state = next(
                (
                    item
                    for item in prefetched
                    if item.photo_field == photo_field and item.photo_key == current_key
                ),
                None,
            )
        else:
            state = remember(
                ("photo_review_state", self.pk, photo_field, current_key),
                self.photo_review_states.filter(
                    photo_field=photo_field, photo_key=current_key
                ).first,
            )
        if state is not None:
            return state

        # The legacy primary fields remain a compatibility fallback for rows
        # written before the per-slot review migration or by older code.
        if (
            photo_field == "photo_1"
            and self.photo_review_key == current_key
            and self.photo_review_status in ("approved", "needs_revision")
        ):
            return None
        return None

    def get_photo_field_review_status(self, photo_field: str) -> str:
        """Return the current status for a slot; absent/stale decisions are pending."""
        current_key = getattr(getattr(self, photo_field), "name", "") or ""
        if photo_field == "photo_1":
            if self.photo_review_status == "flagged_fake":
                return "flagged_fake"
            if self.photo_review_status == "needs_revision":
                return "needs_revision"
        state = self.get_photo_field_review_state(photo_field)
        if state is not None:
            return state.status
        if photo_field == "photo_1":
            if current_key and self.photo_review_key == current_key:
                return self.photo_review_status
        return "pending"

    def get_public_photo(self, photo_field: str):
        """The file other members may see for a slot (see photo_publication)."""
        from crush_lu.services.photo_publication import get_public_photo

        return get_public_photo(self, photo_field)

    def is_photo_field_review_approved(self, photo_field: str) -> bool:
        current_key = getattr(getattr(self, photo_field, None), "name", "") or ""
        if photo_field == "photo_1" and (
            self.photo_review_status == "flagged_fake"
            or self.photo_review_status == "needs_revision"
        ):
            return False
        state = self.get_photo_field_review_state(photo_field)
        if state is not None:
            return state.status == "approved"
        return bool(
            photo_field == "photo_1"
            and current_key
            and self.photo_review_status == "approved"
            and self.photo_review_key == current_key
        )

    def get_coach_reviewed_secondary_photo_fields(self):
        """Secondary slots safe to include in a Connect member-facing gallery.

        A slot whose replacement waits for review (or was refused) still
        shows its earlier approved photo, like the primary slot.
        """
        from crush_lu.services.photo_publication import get_public_photo_key

        return [
            photo_field
            for photo_field in ("photo_2", "photo_3")
            if getattr(self, photo_field) and get_public_photo_key(self, photo_field)
        ]

    def mark_current_photo_verified(
        self, *, verified_at=None, allowed_statuses=("pending", "verified")
    ) -> bool:
        """Attest the current ``photo_1`` without racing a concurrent upload.

        Coach workflows call this only after their own authorization checks.
        Matching the key in the UPDATE means a photo replaced between the read
        and this write cannot accidentally inherit the badge.
        """
        current_key = getattr(self.photo_1, "name", "") or ""
        if not self.pk or not current_key:
            return False

        verified_at = verified_at or timezone.now()
        updated = (
            type(self)
            .objects.filter(
                pk=self.pk,
                photo_1=current_key,
                verification_status__in=tuple(allowed_statuses),
            )
            .update(
                photo_verification_key=current_key,
                photo_verified_at=verified_at,
            )
        )
        if not updated:
            return False

        self.photo_verification_key = current_key
        self.photo_verified_at = verified_at
        self._loaded_photo_verification = (
            current_key,
            current_key,
            verified_at,
        )
        return True

    @property
    def has_active_premium(self) -> bool:
        """True when the user holds an ACTIVE ``PremiumMembership``.

        This — not ``assigned_coach`` — is the Premium entitlement. A coach can
        be assigned without payment (the 0150 backfill, the attendance
        auto-assign signal), so ``assigned_coach`` only expresses the service
        relationship; every Premium entitlement gate must key off this property.
        """
        from crush_lu.services.premium_billing import entitled_q

        # Lazy expiry: a period that ended (past grace) stops granting Premium
        # here even before the lapse sweep marks the row cancelled.
        return remember(
            ("active_premium", self.user_id),
            PremiumMembership.objects.filter(entitled_q(), user_id=self.user_id).exists,
        )

    @property
    def premium_coach_lock(self):
        """The coach who alone may claim and verify this member, or ``None``.

        A Premium member chose their coach, and only that coach works on
        them: the call queue, the coach panel, the review page, the door's
        Verify and "photo mismatch" buttons and the Connect real-person and
        video checks all ask here, so the rule exists once.

        The lock opens when the chosen coach is deactivated (owner decision,
        2026-12-13): a coach who left never comes back, and their Premium
        members could otherwise be verified by nobody. A coach who is only
        away keeps the lock, because the member paid to choose that coach and
        can ask for another one for free.
        """
        if self.assigned_coach_id is None or not self.has_active_premium:
            return None
        coach = self.assigned_coach
        if not coach.is_active or not coach.user.is_active:
            return None
        return coach

    def premium_locked_to_other_coach(self, coach) -> bool:
        """True when this member is a Premium member of a coach other than ``coach``."""
        lock = self.premium_coach_lock
        return lock is not None and lock.pk != getattr(coach, "pk", None)

    @classmethod
    def from_db(cls, db, field_names, values, *, fetch_mode=None):
        # ``fetch_mode`` is keyword-only and was added to Model.from_db() in
        # Django 6.1, which passes it on *every* row read. An override without it
        # raises TypeError for every single row loaded — it took out 900+ tests on
        # the 6.0 → 6.1 bump. The release notes call this a deprecation ("required
        # in 7.0"), which undersells it: 6.1 already passes the argument.
        #
        # Forwarded only when set, so this method still works on Django 6.0, whose
        # Model.from_db() has no such parameter. That keeps the code and the pin
        # independently revertible — a Django rollback should not need an app-code
        # rollback with it.
        if fetch_mode is None:
            instance = super().from_db(db, field_names, values)
        else:
            instance = super().from_db(db, field_names, values, fetch_mode=fetch_mode)
        # Remember what the language columns held when this instance was read,
        # so save() below can tell "this code path chose a language" from "this
        # code path never touched it and is about to write back a stale copy".
        # Skipped for deferred loads, which Django saves via update_fields
        # anyway and so cannot clobber.
        if (
            "preferred_language" in field_names
            and "language_explicitly_set" in field_names
        ):
            instance._loaded_language = (
                instance.preferred_language,
                instance.language_explicitly_set,
            )
        verification_fields = (
            "is_approved",
            "verification_status",
            "approved_at",
            "verification_method",
        )
        if all(field in field_names for field in verification_fields):
            instance._loaded_verification = tuple(
                getattr(instance, field) for field in verification_fields
            )
        photo_verification_fields = (
            "photo_1",
            "photo_verification_key",
            "photo_verified_at",
        )
        if all(field in field_names for field in photo_verification_fields):
            instance._loaded_photo_verification = (
                getattr(instance.photo_1, "name", "") or "",
                instance.photo_verification_key,
                instance.photo_verified_at,
            )
        photo_fields = ("photo_1", "photo_2", "photo_3")
        if all(field in field_names for field in photo_fields):
            instance._loaded_photo_keys = tuple(
                getattr(getattr(instance, field), "name", "") or ""
                for field in photo_fields
            )
        review_fields = (
            "photo_review_status",
            "photo_review_key",
            "photo_reviewed_at",
            "photo_reviewed_by_id",
            "photo_review_notes",
        )
        if all(field in field_names for field in review_fields):
            instance._loaded_photo_review = tuple(
                getattr(instance, field) for field in review_fields
            )
        return instance

    def save(self, *args, **kwargs):
        """
        Override save to:
        1. Keep verification_status in sync with legacy is_approved field.
        2. Enforce phone verification protection at model level.
        3. Delete old photo blobs when photos are replaced to prevent orphans.
        4. Protect an untouched language choice from stale full-row saves.
        5. Protect an untouched verification decision from stale full-row saves.
        6. Invalidate photo attestation when the primary photo changes.
        7. Omit untouched online photo-review columns from unrelated updates.
        8. Keep a photo slot's current file when this save left it untouched.
        9. End a Connect real-person badge when the save de-verifies the profile.
        """
        loaded_verification = getattr(self, "_loaded_verification", None)
        verification_fields = (
            "is_approved",
            "verification_status",
            "approved_at",
            "verification_method",
        )
        preserve_current_verification = (
            kwargs.get("update_fields") is None
            and loaded_verification is not None
            and tuple(getattr(self, field) for field in verification_fields)
            == loaded_verification
        )

        # Sync legacy is_approved → verification_status (backward compat while
        # old code still writes is_approved directly).
        if self.is_approved and self.verification_status != "verified":
            self.verification_status = "verified"

        # Safety net: a verified profile must always record HOW it was verified
        # so the UI can render a badge. Paths with an explicit method (luxid,
        # coach_event, premium_coach) set it before save and are never touched
        # here — this only fills the gap left by manual/legacy approvals that
        # set is_approved without a method.
        if self.verification_status == "verified" and not self.verification_method:
            self.verification_method = "admin"

        omit_review_fields = ()
        uploaded_slots = []
        cleared_slots = []
        discarded_keys = []
        was_verified = False
        if self.pk:  # Only on update, not create
            try:
                old_instance = CrushProfile.objects.get(pk=self.pk)
                was_verified = old_instance.verification_status == "verified"
                if old_instance.phone_verified:
                    # Preserve verified phone data - cannot be changed
                    self.phone_number = old_instance.phone_number
                    self.phone_verified = old_instance.phone_verified
                    self.phone_verified_at = old_instance.phone_verified_at
                    self.phone_verification_uid = old_instance.phone_verification_uid

                # A social-photo download or OAuth/profile request can hold a
                # profile instance for seconds before calling a bare save(). If
                # a coach rejects that profile meanwhile, writing the stale
                # verification columns here would silently resurrect access.
                # Preserve the database decision only when this caller left the
                # entire verification tuple untouched since loading. Explicit
                # verification transitions change that tuple and still save.
                if preserve_current_verification:
                    for field in verification_fields:
                        setattr(self, field, getattr(old_instance, field))

                # A coach can reorder photos (services/photo_order.py) while
                # another request holds this instance. A slot this caller left
                # untouched since loading keeps the row's file, so a stale copy
                # never writes an old key back, counts it as an upload or
                # deletes the file the slot holds now.
                loaded_photo_keys = getattr(self, "_loaded_photo_keys", None)
                if loaded_photo_keys is not None:
                    for field_name, loaded_key in zip(
                        ("photo_1", "photo_2", "photo_3"), loaded_photo_keys
                    ):
                        row_photo = getattr(old_instance, field_name)
                        row_key = getattr(row_photo, "name", "") or ""
                        own_key = getattr(getattr(self, field_name), "name", "") or ""
                        if own_key == loaded_key != row_key:
                            setattr(self, field_name, row_photo)

                old_photo_key = getattr(old_instance.photo_1, "name", "") or ""
                new_photo_key = getattr(self.photo_1, "name", "") or ""
                update_fields = kwargs.get("update_fields")
                written_photo_fields = {
                    field_name
                    for field_name in ("photo_1", "photo_2", "photo_3")
                    if update_fields is None or field_name in set(update_fields)
                }
                writes_primary_photo = "photo_1" in written_photo_fields
                primary_photo_changed = (
                    writes_primary_photo and old_photo_key != new_photo_key
                )
                if primary_photo_changed:
                    # Invalidate photo attestation on photo change unless this save
                    # is carrying forward an attestation from an old photo that was
                    # verified in the DB up to this write (e.g. reprocess_photos).
                    attested_key = old_instance.photo_verification_key
                    kept_keys = set()
                    for field_name in ("photo_2", "photo_3"):
                        source = (
                            self if field_name in written_photo_fields else old_instance
                        )
                        kept_keys.add(
                            getattr(getattr(source, field_name), "name", "") or ""
                        )
                    if (
                        old_photo_key
                        and old_instance.photo_verification_key == old_photo_key
                        and self.photo_verification_key == new_photo_key
                        and self.photo_verified_at is not None
                    ):
                        pass
                    elif attested_key and attested_key in kept_keys:
                        # A coach moved the attested file out of the main slot
                        # (services/photo_order.py). The attestation names that
                        # file, so it stays while the member keeps the file and
                        # the badge returns if it becomes the main photo again.
                        self.photo_verification_key = attested_key
                        self.photo_verified_at = old_instance.photo_verified_at
                    else:
                        self.photo_verification_key = ""
                        self.photo_verified_at = None

                    # Reset online coach photo review on photo change unless carrying forward
                    if old_instance.photo_review_status == "flagged_fake":
                        # A fake-profile flag judges the member, not one file:
                        # a new upload must not launder it back into the
                        # queue. Only the stale key goes; lifting the flag
                        # stays an explicit coach or admin decision.
                        self.photo_review_status = "flagged_fake"
                        self.photo_review_key = ""
                        self.photo_reviewed_at = old_instance.photo_reviewed_at
                        self.photo_reviewed_by_id = old_instance.photo_reviewed_by_id
                        self.photo_review_notes = old_instance.photo_review_notes
                    elif (
                        old_photo_key
                        and old_instance.photo_review_key == old_photo_key
                        and self.photo_review_key == new_photo_key
                        and self.photo_reviewed_at is not None
                    ):
                        pass
                    else:
                        self.photo_review_status = "pending"
                        self.photo_review_key = ""
                        self.photo_reviewed_at = None
                        self.photo_reviewed_by = None
                        self.photo_review_notes = ""

                    if update_fields is not None:
                        kwargs["update_fields"] = set(update_fields) | {
                            "photo_verification_key",
                            "photo_verified_at",
                            "photo_review_status",
                            "photo_review_key",
                            "photo_reviewed_at",
                            "photo_reviewed_by",
                            "photo_review_notes",
                        }
                else:
                    # Preserve moderation written while an unrelated request
                    # held this instance, without reviving its stale pending state.
                    review_fields = (
                        "photo_review_status",
                        "photo_review_key",
                        "photo_reviewed_at",
                        "photo_reviewed_by_id",
                        "photo_review_notes",
                    )
                    loaded_review = getattr(self, "_loaded_photo_review", None)
                    if (
                        update_fields is None
                        and loaded_review is not None
                        and tuple(getattr(self, field) for field in review_fields)
                        == loaded_review
                    ):
                        for field in review_fields:
                            setattr(self, field, getattr(old_instance, field))
                        omit_review_fields = review_fields
                    # A coach may attest the photo while another request holds
                    # an older profile instance. Preserve that newer decision
                    # across an unrelated full-row save, just like the profile
                    # verification tuple above.
                    loaded_photo_verification = getattr(
                        self, "_loaded_photo_verification", None
                    )
                    current_photo_verification = (
                        new_photo_key,
                        self.photo_verification_key,
                        self.photo_verified_at,
                    )
                    if (
                        update_fields is None
                        and loaded_photo_verification is not None
                        and current_photo_verification == loaded_photo_verification
                    ):
                        self.photo_verification_key = (
                            old_instance.photo_verification_key
                        )
                        self.photo_verified_at = old_instance.photo_verified_at

                # Preserve a language choice this save never made, for the same
                # reason and off the same read as the verified phone above.
                #
                # A full-row save writes every column from an instance that was
                # loaded when the request began, so any of the ~33 profile saves
                # across the app will happily push a minutes-old language back
                # over one the member changed in another tab meanwhile. That
                # became load-bearing with language_explicitly_set: reverting it
                # to False turns an answered English back into "never asked",
                # and off-prefix pages start following Accept-Language again.
                #
                # Only values this save did not set are restored — comparing
                # against what the instance was loaded with is what tells the
                # difference, so a deliberate change still writes normally.
                # Callers naming update_fields are already precise and are left
                # alone; the language switcher is one of them.
                #
                # KNOWN RESIDUAL, and deliberate. This read is not locked, so a
                # switch committing between it and the UPDATE below is still
                # lost. What it buys is scale: the window shrinks from a whole
                # request — a member filling in a form for minutes while
                # autosave fires — to the gap between two adjacent queries. The
                # verified-phone protection above has had exactly this window in
                # production since it was written.
                #
                # Closing it needs the read and the write in one statement, and
                # both routes there cost more than the bug:
                #   - select_for_update() here raises TransactionManagementError
                #     for any of the ~33 profile saves not already inside an
                #     atomic block, because ATOMIC_REQUESTS is off. CI cannot
                #     catch that: it runs SQLite, where the lock is a silent
                #     no-op (has_select_for_update is False), so the breakage
                #     would only appear on production Postgres.
                #   - Computing update_fields to omit these two columns turns
                #     post_save's update_fields from None into a frozenset on
                #     every profile save, and code deliberately reads a
                #     update_fields-less save as "refresh everything" (see
                #     trigger_wallet_pass_update_on_profile_change).
                # The real fix is for these columns not to sit on a row that 33
                # callers full-row save — i.e. their own table, written only by
                # the switcher. That is a schema change, not a patch.
                loaded_language = getattr(self, "_loaded_language", None)
                if (
                    kwargs.get("update_fields") is None
                    and loaded_language is not None
                    and (
                        self.preferred_language,
                        self.language_explicitly_set,
                    )
                    == loaded_language
                ):
                    self.preferred_language = old_instance.preferred_language
                    self.language_explicitly_set = old_instance.language_explicitly_set

                # Clean up old photo blobs when replaced or cleared, except a
                # published one: other members keep seeing it until a coach
                # approves the replacement (services/photo_publication.py).
                from crush_lu.models.moderation import PublishedProfilePhoto
                from crush_lu.services import photo_publication

                for field_name in ("photo_1", "photo_2", "photo_3"):
                    old_photo = getattr(old_instance, field_name)
                    new_photo = getattr(self, field_name)
                    old_key = getattr(old_photo, "name", "") or ""
                    new_key = getattr(new_photo, "name", "") or ""
                    if old_key == new_key or field_name not in written_photo_fields:
                        # An unwritten slot keeps the row's file: never
                        # delete it for a stale in-memory key.
                        continue
                    if not new_key:
                        # Removed: its published file goes too, once the
                        # save below has succeeded (the old live file stays
                        # until then if it is the published one).
                        cleared_slots.append(field_name)
                    elif not getattr(self, "_skip_photo_upload_record", False):
                        # A reprocessed file keeps its image; anything else
                        # is a member upload counted for the daily limit,
                        # once the save below has succeeded.
                        uploaded_slots.append(field_name)
                    if (
                        old_key
                        and not PublishedProfilePhoto.objects.filter(
                            profile_id=self.pk,
                            photo_field=field_name,
                            photo_key=old_key,
                        ).exists()
                    ):
                        try:
                            old_photo.storage.delete(old_key)
                        except Exception:
                            pass  # Don't block save if cleanup fails
                        # Its coach-set focus goes with it (photo_framing),
                        # in the transaction of the save below.
                        discarded_keys.append(old_key)
            except CrushProfile.DoesNotExist:
                pass
        if omit_review_fields:
            # Copying the latest tuple above keeps this instance useful, but
            # only omitting its columns protects a decision that commits
            # between that read and this UPDATE. Keep all other loaded fields,
            # including auto_now fields and wallet signal inputs.
            kwargs["update_fields"] = {
                field.name
                for field in self._meta.concrete_fields
                if not field.primary_key
                and not field.generated
                and field.attname in self.__dict__
                and field.attname not in omit_review_fields
            }
        written_fields = kwargs.get("update_fields")
        writes_status = (
            written_fields is None or "verification_status" in written_fields
        )
        de_verifies = (
            writes_status and was_verified and self.verification_status != "verified"
        )
        # Commit de-verification and admission invalidation together, including
        # the admin path that preserves approved_at. Ordinary saves keep their
        # existing transaction behavior.
        with transaction.atomic() if de_verifies else nullcontext():
            if uploaded_slots or cleared_slots or discarded_keys:
                from crush_lu.models.moderation import ProfilePhotoFraming
                from crush_lu.services import photo_publication

                with transaction.atomic():
                    super().save(*args, **kwargs)
                    for field_name in uploaded_slots:
                        photo_publication.record_photo_upload(self, field_name)
                    for field_name in cleared_slots:
                        photo_publication.drop_publication(self, field_name)
                    ProfilePhotoFraming.objects.filter(
                        profile_id=self.pk, photo_key__in=discarded_keys
                    ).delete()
            else:
                super().save(*args, **kwargs)
            if writes_status:
                self.end_real_person_badge_if_deverified(was_verified)
        # This instance is now in step with the row, so a later save on it
        # judges "touched since" against what was actually written.
        self._loaded_language = (
            self.preferred_language,
            self.language_explicitly_set,
        )
        self._loaded_verification = tuple(
            getattr(self, field) for field in verification_fields
        )
        self._loaded_photo_verification = (
            getattr(self.photo_1, "name", "") or "",
            self.photo_verification_key,
            self.photo_verified_at,
        )
        self._loaded_photo_keys = tuple(
            getattr(getattr(self, field), "name", "") or ""
            for field in ("photo_1", "photo_2", "photo_3")
        )
        self._loaded_photo_review = (
            self.photo_review_status,
            self.photo_review_key,
            self.photo_reviewed_at,
            self.photo_reviewed_by_id,
            self.photo_review_notes,
        )

    def reset_phone_verification(self):
        """
        Explicitly reset phone verification (admin/support use only).
        This is the only way to change a verified phone number.
        """
        self.phone_verified = False
        self.phone_verified_at = None
        self.phone_verification_uid = None
        # Use update_fields to bypass the save() protection
        super().save(
            update_fields=[
                "phone_verified",
                "phone_verified_at",
                "phone_verification_uid",
            ]
        )

    @property
    def is_on_break(self) -> bool:
        return self.on_break_at is not None

    def take_a_break(self) -> None:
        """Self-service, reversible pause (UX Wave 3 · WP13).

        Hides the member from event invitation/campaign audiences and
        marketing sends (`newsletter_service.exclude_on_break_users`) and
        mirrors the pause onto the Crush Connect membership, if any, so
        matching stops using `CrushConnectMembership.pause()`'s existing
        score-cache cleanup. Does not touch existing event registrations —
        those are a separate, deliberate decision left to the member.

        Passes `by_break=True` so the membership records that *this* pause
        was taken on the break's behalf. `CrushConnectMembership.pause()` is
        a no-op when the member already paused Connect independently via
        `crush_connect_pause` — that pre-existing pause, and its reason,
        stay untouched, and `resume_from_break()` below will not lift it.
        """
        if self.on_break_at is None:
            self.on_break_at = timezone.now()
            self.save(update_fields=["on_break_at"])
        membership = getattr(self.user, "crush_connect_membership", None)
        if membership is not None:
            membership.pause(by_break=True)

    def resume_from_break(self) -> None:
        """Undo `take_a_break()` — restores events and marketing.

        Only reactivates Crush Connect matching when the membership's current
        pause was itself set by `take_a_break()`
        (`CrushConnectMembership.paused_by_break`). A member who separately
        paused Connect on purpose via `crush_connect_pause` keeps that pause;
        resuming from a break must never silently resume Connect matching
        they deliberately stopped for unrelated reasons.
        """
        if self.on_break_at is not None:
            self.on_break_at = None
            self.save(update_fields=["on_break_at"])
        membership = getattr(self.user, "crush_connect_membership", None)
        if membership is not None and membership.paused_by_break:
            membership.reactivate()


class ProfileSubmission(models.Model):
    """Track profile submissions for coach review"""

    STATUS_CHOICES = [
        ("pending", _("Pending Review")),
        ("approved", _("Approved")),
        ("rejected", _("Rejected")),
        ("revision", _("Needs Revision")),
        ("recontact_coach", _("Recontact Coach Required")),
        ("expired", _("Expired — routed to self-serve verification")),
    ]

    # States where a coach review is still expected. "expired" is terminal:
    # the submission is closed and the user verifies via LuxID or at an event
    # (user-facing surfaces treat an expired submission like no submission).
    ACTIVE_REVIEW_STATUSES = ("pending", "revision", "recontact_coach")

    profile = models.ForeignKey(CrushProfile, on_delete=models.CASCADE)
    coach = models.ForeignKey(
        CrushCoach, on_delete=models.SET_NULL, null=True, blank=True
    )
    status = models.CharField(
        max_length=20, choices=STATUS_CHOICES, default="pending", db_index=True
    )

    # Review details
    coach_notes = models.TextField(blank=True, help_text=_("Internal notes from coach"))
    feedback_to_user = models.TextField(
        blank=True, help_text=_("Feedback shown to user if revision needed")
    )
    revision_round = models.PositiveIntegerField(
        default=0,
        help_text=_(
            "Number of completed revision cycles. 0 = first review. "
            "Incremented when a coach issues a 'revision' verdict so the next "
            "review surfaces the resubmission banner."
        ),
    )

    # Screening call during review (required before approval)
    review_call_completed = models.BooleanField(
        default=False,
        help_text=_("Coach must complete screening call before approving profile"),
    )
    review_call_date = models.DateTimeField(
        null=True, blank=True, help_text=_("When coach completed the screening call")
    )
    review_call_notes = models.TextField(
        blank=True, help_text=_("Notes from coach's screening call during review")
    )
    review_call_checklist = models.JSONField(
        default=dict,
        blank=True,
        help_text=_("Structured checklist data from screening call"),
    )
    screening_call_mode = models.CharField(
        max_length=20,
        choices=[
            ("legacy", _("Legacy 5-section")),
            ("calibration", _("Calibration 3-section")),
        ],
        default="legacy",
        help_text=_("Which call-checklist shape applies to this submission"),
    )

    # Pre-screening questionnaire (user-submitted, optional, fills in before call)
    pre_screening_responses = models.JSONField(
        default=dict,
        blank=True,
        help_text=_("User-submitted answers to pre-screening questionnaire"),
    )
    pre_screening_submitted_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        help_text=_("When the user finalized their pre-screening answers"),
    )
    pre_screening_version = models.PositiveIntegerField(
        default=0,
        help_text=_("Schema version the user answered (0 = not offered yet)"),
    )
    pre_screening_readiness_score = models.IntegerField(
        null=True,
        blank=True,
        help_text=_("Rule-based 0–10 readiness score, null if no pre-screening"),
    )
    pre_screening_flags = models.JSONField(
        default=list,
        blank=True,
        help_text=_("Flag identifiers surfaced to the Coach for attention"),
    )

    # Candidate-to-coach note (write-once, submitted during review wait)
    candidate_note = models.TextField(
        blank=True,
        help_text=_("Optional note from candidate to coach during review wait"),
    )
    candidate_note_at = models.DateTimeField(
        null=True, blank=True, help_text=_("When the candidate submitted their note")
    )

    # Timestamps
    submitted_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)

    # --- Hybrid Coach Review System fields (see plan) ---
    assigned_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        help_text=_("When a coach was assigned. Used as the SLA anchor."),
    )
    sla_deadline = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        help_text=_("When this submission must be reviewed by (assigned_at + 48h)."),
    )
    fallback_offered_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_("When the user was shown the self-booking fallback."),
    )
    # Delivery lease for the fallback email (see api_admin_hybrid.sla_sweep).
    # claimed_at is the last attempt; sent_at is set once the email went out or
    # was terminally skipped (unsubscribed / suppressed). A claim with no
    # sent_at older than the lease is a crashed worker and is retried; a failed
    # attempt keeps claimed_at so it backs off instead of starving the queue.
    # Rows offered before these fields existed have both NULL and are left alone.
    fallback_offer_claimed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_(
            "When the sweep last claimed this submission for a fallback email."
        ),
    )
    fallback_offer_sent_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_("When the fallback email was sent or terminally skipped."),
    )
    escalated_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_("When this submission was auto-reassigned after SLA breach."),
    )
    recontact_started_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_("When status became 'recontact_coach' (used for 14-day expiry)."),
    )
    nudge_sent_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_("When the 36h coach nudge was sent (sentinel to prevent repeats)."),
    )

    # Paused state — orthogonal to `status` so we preserve recontact history.
    is_paused = models.BooleanField(
        default=False,
        help_text=_("User action required before the submission can proceed."),
    )
    paused_at = models.DateTimeField(null=True, blank=True)
    paused_reason = models.CharField(
        max_length=64,
        blank=True,
        help_text=_("Short machine-readable reason, e.g. 'recontact_timeout'."),
    )

    # Audit log for automated actions (task runs, nudges, escalations, …).
    # Schema: [{'type': str, 'at': iso, 'actor': 'system|coach:<id>|user:<id>',
    # 'details': {...}}, ...].
    system_actions = models.JSONField(default=list, blank=True)

    # User-facing self-booking link (issued when fallback_offered_at is set).
    booking_token = models.UUIDField(
        null=True,
        blank=True,
        unique=True,
        db_index=True,
        help_text=_("Opaque token used in booking URLs; 30-day expiry."),
    )
    booking_token_expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-submitted_at"]
        indexes = [
            # Composite index for coach workload queries
            # Used by: assign_coach() and coach performance queries
            models.Index(
                fields=["coach", "status"], name="crush_lu_prof_coach_status_idx"
            ),
            # Pending submissions sorted by date (coach dashboard queue)
            models.Index(
                fields=["status", "submitted_at"], name="crush_lu_prof_status_date_idx"
            ),
            # Coach-assigned submissions filtered by status
            models.Index(
                fields=["status", "coach"], name="crush_lu_prof_status_coach_idx"
            ),
        ]

    def __str__(self):
        return f"{self.profile.user.username} - {self.get_status_display()}"

    @classmethod
    def latest_for_profile(cls, profile, *, select_related=None, for_update=False):
        """Latest submission for a profile, treating an expired latest row
        as no submission at all.

        Deliberately does NOT fall back to an older non-expired row: the
        expired row closed out the user's whole coach-review story, so
        resurrecting an older revision/pending row would pull them back
        into the legacy flow the cleanup routed them out of.

        ``for_update=True`` row-locks the returned submission, so it must run
        inside ``transaction.atomic()``; the expired check then reads the
        locked row. The lock is ``of=("self",)`` because ``coach`` is nullable:
        with ``select_related("coach")`` a plain ``FOR UPDATE`` would reach the
        nullable side of an outer join, which PostgreSQL refuses — and SQLite,
        which ignores row locks, would never show it.
        """
        qs = cls.objects.filter(profile=profile)
        if select_related:
            qs = qs.select_related(*select_related)
        if for_update:
            qs = qs.select_for_update(of=("self",))
        latest = qs.order_by("-submitted_at").first()
        if latest is not None and latest.status == "expired":
            return None
        return latest

    @property
    def sla_state(self):
        """Current SLA bucket: ok / warning / urgent / breach / escalated.

        Drives coach-side urgency coloring. Users see `hybrid_user_state`.
        Returns 'ok' when no SLA deadline is set yet.
        """
        if self.escalated_at:
            return "escalated"
        if not self.sla_deadline:
            return "ok"
        now = timezone.now()
        if now >= self.sla_deadline:
            return "breach"
        remaining_hours = (self.sla_deadline - now).total_seconds() / 3600
        if remaining_hours <= 12:
            return "urgent"
        if remaining_hours <= 24:
            return "warning"
        return "ok"

    @property
    def hybrid_user_state(self):
        """User-facing hybrid-review state bucket.

        One of: just_submitted, coach_working, fallback_offered,
        escalated, in_recontact, paused. Used by profile_submitted.html
        to render a reassuring, actionable status banner. Does not
        replace the existing pending timeline — it augments it.
        """
        if self.is_paused:
            return "paused"
        if self.status == "recontact_coach":
            return "in_recontact"
        if self.escalated_at:
            return "escalated"
        if self.fallback_offered_at:
            return "fallback_offered"
        # Default pending branch: has a coach done anything yet?
        try:
            has_activity = self.call_attempts.exists()
        except Exception:
            has_activity = False
        hours_since = (timezone.now() - self.submitted_at).total_seconds() / 3600
        if has_activity or hours_since >= 24:
            return "coach_working"
        return "just_submitted"

    @property
    def recontact_days_remaining(self):
        """Days left before auto-pause when status is recontact_coach.

        Returns None if not in recontact, negative/zero if already past
        the 14-day window (Phase 6 will auto-pause on the next run).
        """
        if self.status != "recontact_coach" or not self.recontact_started_at:
            return None
        elapsed = (timezone.now() - self.recontact_started_at).days
        return 14 - elapsed

    def is_self_booking_open(self):
        """True while a self-booking link for this submission can still work.

        Single source of truth for "the submission is still bookable": the
        booking landing page (``views_booking._resolve_token``), the slot claim
        and the fallback email sender all use it, so an email is never sent for
        a link that would 404. Token expiry is separate (it depends on a clock).
        """
        return (
            self.status == "pending"
            and not self.review_call_completed
            and not self.is_paused
        )

    def log_system_action(self, type_: str, actor: str = "system", **details):
        """Append an audit entry to system_actions.

        Uses a write-back pattern because JSONField mutations in place
        aren't persisted by Django. Caller is responsible for saving
        the parent with update_fields=['system_actions'] when batching.
        """
        entry = {
            "type": type_,
            "at": timezone.now().isoformat(),
            "actor": actor,
        }
        if details:
            entry["details"] = details
        actions = list(self.system_actions or [])
        actions.append(entry)
        self.system_actions = actions
        return entry

    def assign_coach(self):
        """Auto-assign to an available coach, preferring language matches"""
        available_coaches = (
            CrushCoach.objects.filter(is_active=True)
            .annotate(
                active_reviews=models.Count(
                    "profilesubmission",
                    filter=models.Q(profilesubmission__status="pending"),
                )
            )
            .filter(active_reviews__lt=models.F("max_active_reviews"))
            .order_by("active_reviews")
        )

        # Try language-matching coach first
        user_languages = getattr(self.profile, "event_languages", None) or []
        if user_languages:
            for coach in available_coaches:
                coach_langs = coach.spoken_languages or []
                if set(coach_langs) & set(user_languages):
                    self.coach = coach
                    self.save()
                    return True

        # Fallback: any available coach (original behavior)
        available_coach = available_coaches.first()
        if available_coach:
            self.coach = available_coach
            self.save()
            return True
        return False


class CallAttempt(models.Model):
    """Track all call attempts (both successful and failed) for audit trail"""

    RESULT_CHOICES = [
        ("success", _("Call Completed")),
        ("failed", _("Call Failed")),
        ("sms_sent", _("SMS Sent")),
        ("whatsapp_sent", _("WhatsApp Sent")),
        ("event_invite_sms", _("Event Invite SMS")),
        ("custom_sms", _("Custom SMS")),
    ]

    FAILURE_REASON_CHOICES = [
        ("no_answer", _("No answer")),
        ("voicemail", _("Voicemail left")),
        ("wrong_number", _("Wrong number")),
        ("user_busy", _("User busy")),
        ("scheduled_callback", _("Scheduled callback")),
    ]

    submission = models.ForeignKey(
        "ProfileSubmission",
        on_delete=models.CASCADE,
        related_name="call_attempts",
        null=True,
        blank=True,
        help_text=_("The profile submission this call attempt is for"),
    )
    profile = models.ForeignKey(
        "CrushProfile",
        on_delete=models.CASCADE,
        related_name="call_attempts",
        null=True,
        blank=True,
        help_text=_("Direct profile link (for profiles without a submission)"),
    )
    attempt_date = models.DateTimeField(
        auto_now_add=True, db_index=True, help_text=_("When the call attempt was made")
    )
    result = models.CharField(
        max_length=20,
        choices=RESULT_CHOICES,
        help_text=_("Whether the call succeeded or failed"),
    )
    failure_reason = models.CharField(
        max_length=50,
        choices=FAILURE_REASON_CHOICES,
        null=True,
        blank=True,
        help_text=_("Reason why call failed (if applicable)"),
    )
    notes = models.TextField(
        blank=True, help_text=_("Additional notes about the call attempt")
    )
    coach = models.ForeignKey(
        "CrushCoach",
        on_delete=models.SET_NULL,
        null=True,
        help_text=_("Coach who made the call attempt"),
    )
    logged_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="logged_call_attempts",
        help_text=_(
            "Account that recorded this attempt — kept alongside coach so a "
            "superuser without a coach row (e.g. on the Custom SMS page) is "
            "still attributed"
        ),
    )
    event = models.ForeignKey(
        "crush_lu.MeetupEvent",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text=_("Related event (for event invite SMS)"),
    )
    real_person_check = models.ForeignKey(
        "crush_lu.ConnectRealPersonCheck",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="call_attempts",
        help_text=_(
            "The Connect real-person check this contact attempt belongs to. "
            "Such rows are not screening calls and stay out of those metrics."
        ),
    )

    class Meta:
        ordering = ["-attempt_date"]
        verbose_name = _("Call Attempt")
        verbose_name_plural = _("Call Attempts")
        indexes = [
            models.Index(fields=["submission", "-attempt_date"]),
        ]

    def __str__(self):
        profile = self.profile or (
            self.submission.profile if self.submission_id else None
        )
        if profile and profile.user_id:
            who = profile.user.get_full_name() or profile.user.get_username()
        else:
            who = "unknown"
        return f"Call attempt for {who} - {self.result} - {self.attempt_date.strftime('%Y-%m-%d %H:%M')}"

    @property
    def is_failed(self):
        return self.result == "failed"


class ScreeningSlot(models.Model):
    """A screening-call time slot offered by a coach (Hybrid Review System).

    Slots can be pre-created by booking-first coaches or materialised on the
    fly from a hybrid coach's availability_windows when a user books. The
    user-facing booking token lives on ProfileSubmission; slots are addressed
    by PK once the user is authenticated via that token.
    """

    STATUS_CHOICES = [
        ("available", _("Available")),
        ("booked", _("Booked")),
        ("completed", _("Completed")),
        ("cancelled", _("Cancelled")),
        ("no_show", _("No-show")),
    ]

    MIN_DURATION = timedelta(minutes=10)
    MAX_DURATION = timedelta(minutes=60)

    coach = models.ForeignKey(
        "CrushCoach",
        on_delete=models.CASCADE,
        related_name="screening_slots",
    )
    submission = models.ForeignKey(
        "ProfileSubmission",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="booked_slots",
    )
    real_person_check = models.ForeignKey(
        "ConnectRealPersonCheck",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="appointments",
    )
    start_at = models.DateTimeField(db_index=True)
    end_at = models.DateTimeField()
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="available",
        db_index=True,
    )
    cancelled_reason = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["start_at"]
        indexes = [
            models.Index(fields=["coach", "status", "start_at"]),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(end_at__gt=models.F("start_at")),
                name="screening_slot_end_after_start",
            ),
            models.CheckConstraint(
                condition=models.Q(submission__isnull=True)
                | models.Q(real_person_check__isnull=True),
                name="screening_slot_one_owner_kind",
            ),
            models.UniqueConstraint(
                fields=["real_person_check"],
                condition=models.Q(status="booked", real_person_check__isnull=False),
                name="screening_slot_one_video_booking",
            ),
            # Partial unique index: at most one booked slot per
            # (coach, start_at, end_at). Prevents the virtual-slot race
            # where two submissions pass `bookable_slots()` concurrently
            # and both insert the same time — application-level checks
            # (clean(), bookable_slots re-check) can't serialize across
            # transactions, so this DB guardrail is the authoritative stop.
            models.UniqueConstraint(
                fields=["coach", "start_at", "end_at"],
                condition=models.Q(status="booked"),
                name="screening_slot_unique_booked_per_coach_time",
            ),
        ]

    def __str__(self):
        return f"ScreeningSlot({self.coach_id}, {self.start_at:%Y-%m-%d %H:%M}, {self.status})"

    def clean(self):
        """Enforce duration bounds and no overlap with sibling slots."""
        from django.core.exceptions import ValidationError

        if self.start_at and self.end_at:
            duration = self.end_at - self.start_at
            if duration < self.MIN_DURATION:
                raise ValidationError(_("Slot must be at least 10 minutes long."))
            if duration > self.MAX_DURATION:
                raise ValidationError(_("Slot must be at most 60 minutes long."))

        if self.coach_id and self.start_at and self.end_at:
            overlap = ScreeningSlot.objects.filter(
                coach_id=self.coach_id,
                start_at__lt=self.end_at,
                end_at__gt=self.start_at,
            ).exclude(status__in=("cancelled", "no_show"))
            if self.pk:
                overlap = overlap.exclude(pk=self.pk)
            if overlap.exists():
                raise ValidationError(
                    _("This slot overlaps another for the same coach.")
                )

    @classmethod
    def claim_for_submission(cls, *, coach_id, start_at, end_at, submission_token):
        """Atomically bind a slot (real or virtual) to a submission.

        Race-safe: takes the submission row lock first, then either locks
        the pre-existing slot or creates a fresh one. If the submission's
        currently-assigned coach differs from the booked coach, reassigns
        and logs the reassignment in system_actions.

        Returns (slot, submission). Raises ProfileSubmission.DoesNotExist
        on bad token, ValidationError on overlap or expiry issues.

        LOCK ORDER: panel verification (`views_coach._record_panel_verification`)
        takes this same submission lock before it releases booked slots, while
        already holding the member's CrushProfile row. Keep this path free of
        CrushProfile writes, or the two deadlock on PostgreSQL.
        """
        from django.core.exceptions import ValidationError
        from django.db import IntegrityError, transaction

        with transaction.atomic():
            from crush_lu.services.verification_appointments import lock_calendar

            lock_calendar(coach_id)
            submission = ProfileSubmission.objects.select_for_update().get(
                booking_token=submission_token
            )
            if (
                submission.booking_token_expires_at
                and submission.booking_token_expires_at < timezone.now()
            ):
                raise ValidationError(_("This booking link has expired."))

            # Defense in depth against tokens used after the submission moved
            # on (approved / rejected / call completed / paused). The view-level
            # `_resolve_token` already rejects the same states, but a
            # concurrent admin action between resolve and claim could flip them
            # — only this post-lock check sees the final state.
            if submission.status != "pending":
                raise ValidationError(_("This booking link is no longer valid."))
            if submission.review_call_completed or submission.is_paused:
                raise ValidationError(_("This booking link is no longer valid."))

            # One active booking per submission. Without this, a valid token
            # can claim multiple different slots and `book_screening` /
            # `cancel_booking` — which both read the first booked row — end up
            # with orphans. Users who want to change their slot must cancel
            # first via `cancel_booking`.
            if cls.objects.filter(submission=submission, status="booked").exists():
                raise ValidationError(
                    _(
                        "You already have a booked slot for this submission. "
                        "Please cancel it before picking a new time."
                    )
                )

            # (coach_id, start_at, end_at) arrives from a hidden form field,
            # so re-validate against the live offered set before we trust it.
            # `bookable_slots()` re-applies the coach `is_active` +
            # `hybrid_features_enabled` gates, the away window, the 14-day
            # horizon, and the past-time filter. Applying this to BOTH the
            # existing-available-slot path and the virtual-slot path closes
            # the case where a coach was toggled away / opted out after a
            # pre-created available row was written — the stale row would
            # otherwise still be claimable via a tampered POST.
            coach = CrushCoach.objects.filter(pk=coach_id, is_active=True).first()
            if coach is None:
                raise ValidationError(_("That coach is not available for booking."))

            from crush_lu.services.slot_generator import bookable_slots

            # Match instants, not datetimes. The view parses a fixed UTC
            # offset, and PEP 495 makes `==` between datetimes with different
            # tzinfo False whenever either falls in a DST fold or gap, even
            # for the same instant. A naive time names no instant at all.
            offered = (
                timezone.is_aware(start_at)
                and timezone.is_aware(end_at)
                and any(
                    candidate["coach_id"] == coach_id
                    and candidate["start_at"].astimezone(dt_timezone.utc)
                    == start_at.astimezone(dt_timezone.utc)
                    and candidate["end_at"].astimezone(dt_timezone.utc)
                    == end_at.astimezone(dt_timezone.utc)
                    for candidate in bookable_slots(coach)
                )
            )
            if not offered:
                raise ValidationError(
                    _("That time is no longer available. " "Please pick another slot.")
                )

            # Try to lock an existing 'available' slot at this exact time.
            existing = (
                cls.objects.select_for_update()
                .filter(
                    coach_id=coach_id,
                    start_at=start_at,
                    end_at=end_at,
                    status="available",
                )
                .first()
            )
            if existing:
                slot = existing
                slot.status = "booked"
                slot.submission = submission
                slot.save(update_fields=["status", "submission", "updated_at"])
            else:
                slot = cls(
                    coach_id=coach_id,
                    submission=submission,
                    start_at=start_at,
                    end_at=end_at,
                    status="booked",
                )
                slot.full_clean()
                # Partial unique constraint on (coach, start_at, end_at)
                # filtered to status='booked' is the authoritative race stop:
                # two concurrent virtual-slot claims from different submissions
                # can both pass the application-level checks above, and only
                # the DB insert order decides the winner.
                try:
                    slot.save()
                except IntegrityError:
                    raise ValidationError(
                        _(
                            "That time was just booked by someone else. "
                            "Please pick another slot."
                        )
                    )

            # Reassign on-the-fly if user booked with a different coach.
            if submission.coach_id != coach_id:
                prev_coach = submission.coach_id
                submission.coach_id = coach_id
                submission.log_system_action(
                    "reassigned_via_booking",
                    actor=f"user:{submission.profile.user_id}",
                    from_coach=prev_coach,
                    to_coach=coach_id,
                )
                submission.save(update_fields=["coach", "system_actions"])

            return slot, submission


class VerificationCallInvite(models.Model):
    """Current phone call proposal for one review. Only acceptance books a slot."""

    submission = models.OneToOneField(
        ProfileSubmission, on_delete=models.CASCADE, related_name="call_invite"
    )
    coach = models.ForeignKey(CrushCoach, on_delete=models.CASCADE)
    revision = models.UUIDField(default=uuid.uuid4, editable=False)
    status = models.CharField(
        max_length=12,
        choices=[(s, s) for s in ("offered", "booked", "requested", "cancelled")],
    )
    first = models.DateTimeField()
    second = models.DateTimeField(null=True, blank=True)
    third = models.DateTimeField(null=True, blank=True)
    slot = models.OneToOneField(
        ScreeningSlot, null=True, blank=True, on_delete=models.SET_NULL
    )
    # Keep the initial delivery receipt separate from the most recent prompt.
    # Only a response to that prompt may progress the conversation.
    whatsapp_message = models.ForeignKey(
        "hub.WhatsAppMessage",
        null=True,
        blank=True,
        related_name="+",
        on_delete=models.SET_NULL,
    )
    whatsapp_prompt = models.ForeignKey(
        "hub.WhatsAppMessage",
        null=True,
        blank=True,
        related_name="+",
        on_delete=models.SET_NULL,
    )
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def starts(self):
        return [t for t in (self.first, self.second, self.third) if t]

    @property
    def state(self):
        now = timezone.now()
        if self.status == "offered" and self.starts[-1] <= now:
            return "expired"
        if self.status == "booked":
            if not self.slot or self.slot.status != "booked":
                return "cancelled"
            if self.slot.end_at <= now:
                return "past"
        return self.status


class CoachSession(models.Model):
    """Track interactions between coaches and users"""

    SESSION_TYPE_CHOICES = [
        ("onboarding", _("Onboarding Session")),
        ("feedback", _("Profile Feedback")),
        ("guidance", _("Dating Guidance")),
        ("followup", _("Follow-up")),
    ]

    coach = models.ForeignKey(CrushCoach, on_delete=models.CASCADE)
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    session_type = models.CharField(max_length=20, choices=SESSION_TYPE_CHOICES)

    notes = models.TextField(help_text=_("Session notes and key points discussed"))
    scheduled_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return (
            f"{self.coach} - {self.user.username} ({self.get_session_type_display()})"
        )


class UserActivity(models.Model):
    """
    Tracks user activity and online status.
    Helps identify active vs inactive users and PWA usage.
    """

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name="activity",
        help_text=_("User being tracked"),
    )

    # Activity timestamps
    last_seen = models.DateTimeField(
        db_index=True, help_text=_("Last time user made a request")
    )
    last_pwa_visit = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        help_text=_("Last time user accessed via PWA (standalone mode)"),
    )

    # PWA usage
    is_pwa_user = models.BooleanField(
        default=False, help_text=_("Has this user ever used the installed PWA?")
    )

    # Activity stats
    total_visits = models.PositiveIntegerField(
        default=0, help_text=_("Total number of visits/requests")
    )

    # Re-engagement tracking
    last_reminder_sent = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_("Last time a reminder email was sent to this user"),
    )
    reminders_sent_count = models.PositiveIntegerField(
        default=0, help_text=_("Total number of reminder emails sent to this user")
    )

    # Metadata
    first_seen = models.DateTimeField(
        auto_now_add=True, help_text=_("First time user was tracked")
    )

    class Meta:
        verbose_name = _("User Activity")
        verbose_name_plural = _("User Activities")
        ordering = ["-last_seen"]

    def __str__(self):
        return f"{self.user.username} - Last seen: {self.last_seen}"

    @property
    def is_online(self):
        """User is considered online if seen in last 5 minutes"""
        if not self.last_seen:
            return False
        return (timezone.now() - self.last_seen).seconds < 300

    @property
    def minutes_since_last_seen(self):
        """Minutes since last activity"""
        if not self.last_seen:
            return None
        return int((timezone.now() - self.last_seen).total_seconds() / 60)

    @property
    def is_active_user(self):
        """Active if seen in last 7 days"""
        if not self.last_seen:
            return False
        return (timezone.now() - self.last_seen).days < 7

    @property
    def uses_pwa(self):
        """Check if user actively uses PWA (visited via PWA in last 30 days)"""
        if not self.is_pwa_user or not self.last_pwa_visit:
            return False
        return (timezone.now() - self.last_pwa_visit).days < 30

    @property
    def days_inactive(self):
        """Days since last activity"""
        if not self.last_seen:
            return None
        return (timezone.now() - self.last_seen).days

    @property
    def needs_reengagement(self):
        """True if user is inactive and hasn't been contacted recently."""
        if not self.days_inactive or self.days_inactive < 7:
            return False
        if self.last_reminder_sent:
            days_since_reminder = (timezone.now() - self.last_reminder_sent).days
            return days_since_reminder >= 7
        return True


class DailyUserActivity(models.Model):
    """
    Immutable per-(user, day) activity marker.

    Unlike ``UserActivity`` — which keeps a single mutable ``last_seen`` that is
    overwritten on every request — this records one row the first time a user is
    seen on a given calendar day. The weekly KPI snapshot counts distinct users
    with a row inside the week window, so WAU for a completed week is stable no
    matter when (or how late) the Monday job runs (issue #523).

    Written by ``UserActivityMiddleware._record_daily_activity``; pruned after a
    short retention window by the ``cleanup_daily_activity`` command.
    """

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="daily_activity",
        help_text=_("User active on this day"),
    )
    activity_date = models.DateField(
        db_index=True, help_text=_("Calendar date the user was active (local TZ)")
    )
    was_pwa = models.BooleanField(
        default=False,
        help_text=_("User accessed via the installed PWA at least once this day"),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("Daily User Activity")
        verbose_name_plural = _("Daily User Activities")
        ordering = ["-activity_date", "user_id"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "activity_date"],
                name="daily_activity_unique_per_day",
            )
        ]

    def __str__(self):
        return f"{self.user.username} - {self.activity_date.isoformat()}"


class PWADeviceInstallation(models.Model):
    """
    Tracks individual PWA installations across user devices.
    Each user can have multiple installations (phone, tablet, desktop).
    Admin-only visibility - not exposed to end users.
    """

    OS_CHOICES = [
        ("ios", _("iOS")),
        ("android", _("Android")),
        ("windows", _("Windows")),
        ("macos", _("macOS")),
        ("linux", _("Linux")),
        ("chromeos", _("ChromeOS")),
        ("unknown", _("Unknown")),
    ]

    FORM_FACTOR_CHOICES = [
        ("phone", _("Phone")),
        ("tablet", _("Tablet")),
        ("desktop", _("Desktop")),
        ("unknown", _("Unknown")),
    ]

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="pwa_installations",
        help_text=_("User who installed the PWA"),
    )

    # Device identification
    device_fingerprint = models.CharField(
        max_length=64,
        db_index=True,
        help_text=_("Stable browser fingerprint for device identification"),
    )

    # Device classification
    os_type = models.CharField(
        max_length=20,
        choices=OS_CHOICES,
        default="unknown",
        help_text=_("Operating system type"),
    )
    form_factor = models.CharField(
        max_length=20,
        choices=FORM_FACTOR_CHOICES,
        default="unknown",
        help_text=_("Device form factor (phone, tablet, desktop)"),
    )
    device_category = models.CharField(
        max_length=50,
        help_text=_("Combined category like 'Android Phone', 'Windows Desktop'"),
    )
    browser = models.CharField(
        max_length=50,
        blank=True,
        help_text=_("Browser name (Chrome, Safari, Edge, etc.)"),
    )

    # Raw data for debugging
    user_agent = models.TextField(blank=True, help_text=_("Full user agent string"))

    # Timestamps
    installed_at = models.DateTimeField(
        auto_now_add=True, help_text=_("When PWA was first installed on this device")
    )
    last_used_at = models.DateTimeField(
        auto_now=True, help_text=_("Last time PWA was used on this device")
    )

    class Meta:
        unique_together = ("user", "device_fingerprint")
        ordering = ["-last_used_at"]
        verbose_name = _("PWA Device Installation")
        verbose_name_plural = _("PWA Device Installations")

    def __str__(self):
        return f"{self.user.username} - {self.device_category}"

    @property
    def days_since_last_use(self):
        """Days since last PWA usage on this device."""
        return (timezone.now() - self.last_used_at).days

    @property
    def is_recently_active(self):
        """Active within last 7 days."""
        return self.days_since_last_use < 7


class PushSubscription(models.Model):
    """
    Stores Web Push API subscription data for sending push notifications to PWA users.
    Each user can have multiple subscriptions (different devices/browsers).
    """

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="push_subscriptions",
        help_text=_("User who owns this push subscription"),
    )

    # Push subscription data (from browser's PushManager API)
    endpoint = models.URLField(max_length=500, help_text=_("Push service endpoint URL"))
    p256dh_key = models.CharField(
        max_length=255, help_text=_("Public key for encryption (p256dh)")
    )
    auth_key = models.CharField(
        max_length=255, help_text=_("Authentication secret (auth)")
    )

    # Device/browser information (optional but helpful)
    user_agent = models.TextField(blank=True, help_text=_("Browser user agent string"))
    device_name = models.CharField(
        max_length=100,
        blank=True,
        help_text=_("Friendly device name (e.g., 'Android Chrome', 'iPhone Safari')"),
    )
    device_fingerprint = models.CharField(
        max_length=64,
        blank=True,
        db_index=True,
        help_text=_(
            "Browser fingerprint hash for stable device identification across sessions"
        ),
    )

    # Notification preferences
    enabled = models.BooleanField(
        default=True,
        help_text=_("User can disable notifications without unsubscribing"),
    )
    notify_new_messages = models.BooleanField(
        default=True, help_text=_("Notify about new connection messages")
    )
    notify_event_reminders = models.BooleanField(
        default=True, help_text=_("Notify about upcoming events")
    )
    notify_new_connections = models.BooleanField(
        default=True, help_text=_("Notify about new connection requests")
    )
    notify_profile_updates = models.BooleanField(
        default=True, help_text=_("Notify about profile approval status")
    )

    # Metadata
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    last_used_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_("Last time a notification was successfully sent"),
    )
    failure_count = models.PositiveIntegerField(
        default=0,
        help_text=_(
            "Number of consecutive failed deliveries (auto-delete after threshold)"
        ),
    )

    class Meta:
        unique_together = ("user", "endpoint")
        ordering = ["-created_at"]
        verbose_name = _("Push Notification Subscription")
        verbose_name_plural = _("Push Notification Subscriptions")

    def __str__(self):
        device = self.device_name or "Unknown Device"
        return f"{self.user.username} - {device}"

    def mark_success(self):
        """Mark successful notification delivery"""
        self.last_used_at = timezone.now()
        self.failure_count = 0
        self.save(update_fields=["last_used_at", "failure_count"])

    def mark_failure(self):
        """Mark failed notification delivery (auto-delete after 5 failures)"""
        self.failure_count += 1
        if self.failure_count >= 5:
            # Subscription likely expired/invalid - delete it
            self.delete()
        else:
            self.save(update_fields=["failure_count"])


class EmailPreference(models.Model):
    """
    User email notification preferences with GDPR-compliant unsubscribe support.

    - All transactional/engagement emails ON by default
    - Marketing emails OFF by default (GDPR compliance)
    - Secure unsubscribe token for one-click unsubscribe without login
    """

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name="email_preference",
        help_text=_("User who owns these email preferences"),
    )

    # Secure unsubscribe token (no login required for unsubscribe)
    unsubscribe_token = models.UUIDField(
        default=uuid.uuid4,
        unique=True,
        editable=False,
        help_text=_("Secure token for one-click unsubscribe links"),
    )

    # Email categories - mirrors PushSubscription preferences
    email_profile_updates = models.BooleanField(
        default=True, help_text=_("Emails about profile approval, revision requests")
    )
    email_event_reminders = models.BooleanField(
        default=True,
        help_text=_("Reminders about upcoming events you're registered for"),
    )
    email_new_connections = models.BooleanField(
        default=True, help_text=_("Notifications about new connection requests")
    )
    email_new_messages = models.BooleanField(
        default=True, help_text=_("Notifications about new messages from connections")
    )
    email_newsletter = models.BooleanField(
        default=True,  # ON by default - service-related announcements about events/community
        help_text=_("Newsletter emails about upcoming events and community news"),
    )
    email_marketing = models.BooleanField(
        default=False,  # OFF by default - GDPR compliance
        help_text=_(
            "Marketing emails, newsletters, promotions (requires explicit opt-in)"
        ),
    )
    whatsapp_opt_in = models.BooleanField(
        default=False,
        help_text=_("User has opted in to receive WhatsApp notifications"),
    )

    # Master unsubscribe switch
    unsubscribed_all = models.BooleanField(
        default=False, help_text=_("User has unsubscribed from ALL emails")
    )

    # Tracking
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Email Preference")
        verbose_name_plural = _("Email Preferences")
        ordering = ["-updated_at"]

    def __str__(self):
        status = "Unsubscribed" if self.unsubscribed_all else "Subscribed"
        return f"{self.user.email} - {status}"

    def can_send(self, email_type):
        """
        Check if we can send a specific type of email to this user.

        Args:
            email_type: One of 'profile_updates', 'event_reminders',
                       'new_connections', 'new_messages', 'marketing'

        Returns:
            bool: True if email can be sent, False otherwise
        """
        # Master switch - if unsubscribed from all, never send
        if self.unsubscribed_all:
            return False

        # Check specific category
        category_map = {
            "profile_updates": self.email_profile_updates,
            "event_reminders": self.email_event_reminders,
            "new_connections": self.email_new_connections,
            "new_messages": self.email_new_messages,
            # Explicit opt-in: the visible Marketing & Promotions toggle decides.
            "newsletter": self.email_newsletter and self.email_marketing,
            "marketing": self.email_marketing,
        }

        return category_map.get(email_type, True)

    def get_enabled_categories(self):
        """Return list of enabled email categories (for admin display)"""
        categories = []
        if self.email_profile_updates:
            categories.append("profile_updates")
        if self.email_event_reminders:
            categories.append("event_reminders")
        if self.email_new_connections:
            categories.append("new_connections")
        if self.email_new_messages:
            categories.append("new_messages")
        if self.email_newsletter:
            categories.append("newsletter")
        if self.email_marketing:
            categories.append("marketing")
        return categories

    @classmethod
    def get_or_create_for_user(cls, user):
        """
        Get or create email preferences for a user.
        Used as a fallback when sending emails to ensure preferences exist.
        """
        preference, created = cls.objects.get_or_create(user=user)
        return preference


class UserDataConsent(models.Model):
    """
    Tracks user consent for data processing across PowerUp (identity layer)
    and Crush.lu (profile layer).

    Two-tier consent architecture:
    1. PowerUp consent (identity): Implicit during account creation (User + Allauth)
    2. Crush.lu consent (profile): Explicit during profile creation
    """

    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name="data_consent"
    )

    # PowerUp Layer Consent (User + Allauth)
    powerup_consent_given = models.BooleanField(
        default=False,
        help_text=_(
            "User consents to PowerUp identity layer (User model + OAuth data)"
        ),
    )
    powerup_consent_date = models.DateTimeField(null=True, blank=True)
    powerup_consent_ip = models.GenericIPAddressField(null=True, blank=True)
    powerup_terms_version = models.CharField(max_length=10, default="1.0")

    # Crush.lu Layer Consent (CrushProfile + related data)
    crushlu_consent_given = models.BooleanField(
        default=False,
        help_text=_(
            "User consents to Crush.lu profile layer (dating profile + photos)"
        ),
    )
    crushlu_consent_date = models.DateTimeField(null=True, blank=True)
    crushlu_consent_ip = models.GenericIPAddressField(null=True, blank=True)
    crushlu_terms_version = models.CharField(max_length=10, default="1.0")

    # Shut out of Crush.lu. The reason says by whom: the team (a ban), or the
    # member, who deleted their own profile and may come back by themselves
    # (``views_account.account_rejoin``). Every list that must leave such
    # accounts alone reads this one flag.
    crushlu_banned = models.BooleanField(
        default=False,
        help_text=_(
            "Shut out of Crush.lu: banned by the team, or the member deleted "
            "their own profile (see the reason)"
        ),
    )
    crushlu_ban_date = models.DateTimeField(null=True, blank=True)
    crushlu_ban_reason = models.CharField(
        max_length=50,
        choices=[
            ("user_deletion", _("User deleted profile")),
            ("admin_action", _("Admin action")),
            ("terms_violation", _("Terms violation")),
            # Applied by ``services.return_blocks``: this account proved an
            # identifier of a member the team had banned before they deleted.
            ("returned_after_ban", _("Returned after a ban")),
        ],
        null=True,
        blank=True,
    )

    # Marketing consent (optional)
    marketing_consent = models.BooleanField(
        default=False, help_text=_("User consents to marketing communications")
    )
    marketing_consent_date = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("User Data Consent")
        verbose_name_plural = _("User Data Consents")

    # (given flag, date field, terms-version field) per consent layer.
    _CONSENT_LAYERS = (
        ("powerup_consent_given", "powerup_consent_date", "powerup_terms_version"),
        ("crushlu_consent_given", "crushlu_consent_date", "crushlu_terms_version"),
    )

    def save(self, *args, **kwargs):
        """Stamp ``legal.CURRENT_TERMS_VERSION`` on every consent (re)recorded.

        A layer is stamped when consent is given and the row is new, consent
        flipped from not-given to given, or the consent date was re-recorded.
        Rows saved for unrelated reasons keep their historical version.
        """
        from crush_lu import legal

        old = None
        if not self._state.adding and self.pk:
            old = (
                type(self)
                .objects.filter(pk=self.pk)
                .values(*[f for layer in self._CONSENT_LAYERS for f in layer[:2]])
                .first()
            )
        stamped = []
        for given_f, date_f, version_f in self._CONSENT_LAYERS:
            if not getattr(self, given_f):
                continue
            if old is None or not old[given_f] or old[date_f] != getattr(self, date_f):
                setattr(self, version_f, legal.CURRENT_TERMS_VERSION)
                stamped.append(version_f)
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and stamped:
            kwargs["update_fields"] = list(set(update_fields) | set(stamped))
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Consent for {self.user.username}"

    def has_powerup_consent(self):
        """Check if user has given PowerUp consent"""
        return self.powerup_consent_given

    def has_crushlu_consent(self):
        """Check if user has given Crush.lu consent"""
        return self.crushlu_consent_given


class CoachPushSubscription(models.Model):
    """
    Stores Web Push API subscription data for Crush Coaches.
    Completely separate from user PushSubscription to avoid conflicts.
    Each coach can have multiple subscriptions (different devices/browsers).
    """

    coach = models.ForeignKey(
        CrushCoach,
        on_delete=models.CASCADE,
        related_name="push_subscriptions",
        help_text=_("Coach who owns this push subscription"),
    )

    # Push subscription data (from browser's PushManager API)
    endpoint = models.URLField(max_length=500, help_text=_("Push service endpoint URL"))
    p256dh_key = models.CharField(
        max_length=255, help_text=_("Public key for encryption (p256dh)")
    )
    auth_key = models.CharField(
        max_length=255, help_text=_("Authentication secret (auth)")
    )

    # Device/browser information
    user_agent = models.TextField(blank=True, help_text=_("Browser user agent string"))
    device_name = models.CharField(
        max_length=100,
        blank=True,
        help_text=_("Friendly device name (e.g., 'Android Chrome', 'iPhone Safari')"),
    )
    device_fingerprint = models.CharField(
        max_length=64,
        blank=True,
        db_index=True,
        help_text=_(
            "Browser fingerprint hash for stable device identification across sessions"
        ),
    )

    # Coach-specific notification preferences
    enabled = models.BooleanField(
        default=True,
        help_text=_("Coach can disable notifications without unsubscribing"),
    )
    notify_new_submissions = models.BooleanField(
        default=True, help_text=_("Notify when new profile is assigned for review")
    )
    notify_screening_reminders = models.BooleanField(
        default=True, help_text=_("Notify about pending screening calls")
    )
    notify_user_responses = models.BooleanField(
        default=True, help_text=_("Notify when user submits revision")
    )
    notify_system_alerts = models.BooleanField(
        default=True, help_text=_("Notify about system/admin messages")
    )

    # Metadata
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    last_used_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_("Last time a notification was successfully sent"),
    )
    failure_count = models.PositiveIntegerField(
        default=0,
        help_text=_(
            "Number of consecutive failed deliveries (auto-delete after threshold)"
        ),
    )

    class Meta:
        unique_together = ("coach", "endpoint")
        ordering = ["-created_at"]
        verbose_name = _("Coach Push Subscription")
        verbose_name_plural = _("Coach Push Subscriptions")

    def __str__(self):
        device = self.device_name or "Unknown Device"
        return f"Coach {self.coach.user.get_full_name()} - {device}"

    def mark_success(self):
        """Mark successful notification delivery"""
        self.last_used_at = timezone.now()
        self.failure_count = 0
        self.save(update_fields=["last_used_at", "failure_count"])

    def mark_failure(self):
        """Mark failed notification delivery (auto-delete after 5 failures)"""
        self.failure_count += 1
        if self.failure_count >= 5:
            # Subscription likely expired/invalid - delete it
            self.delete()
        else:
            self.save(update_fields=["failure_count"])


class ProfileReminder(models.Model):
    """
    Tracks profile completion reminder emails sent to users.
    Used to ensure we don't spam users with multiple reminders of the same type.
    """

    REMINDER_TYPE_CHOICES = [
        ("24h", _("24 Hour")),
        ("72h", _("72 Hour")),
        ("7d", _("7 Day Final")),
        # Verification reminders: the profile is submitted (pending) but the
        # member never got verified (LuxID or an entry event).
        ("v24h", _("Verification 24 Hour")),
        ("v72h", _("Verification 72 Hour")),
        ("v7d", _("Verification 7 Day Final")),
        ("vlegacy", _("Verification catch-up (submitted before reminders)")),
        # Sent when something happens, not on the daily timer.
        ("ready", _("Profile submitted: what happens next")),
        ("missedcall", _("A coach called and got no answer")),
    ]
    #: Not reminders. Every new member who submits gets "ready", so counting it
    #: would turn "verified after a reminder" into "verified at all".
    EVENT_TYPES = ("ready", "missedcall")

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="profile_reminders",
        help_text=_("User who received this reminder"),
    )
    reminder_type = models.CharField(
        max_length=10,
        choices=REMINDER_TYPE_CHOICES,
        help_text=_("Type of reminder sent"),
    )
    sent_at = models.DateTimeField(
        auto_now_add=True, help_text=_("When the reminder was sent")
    )

    class Meta:
        unique_together = ["user", "reminder_type"]  # One of each type per user
        ordering = ["-sent_at"]
        verbose_name = _("Profile Reminder")
        verbose_name_plural = _("Profile Reminders")

    def __str__(self):
        return f"{self.user.email} - {self.get_reminder_type_display()} ({self.sent_at.date()})"


class PremiumMembership(models.Model):
    """A member's request to go premium with a self-chosen coach.

    Payment is handled out-of-band (mirrors event registrations, where an admin
    toggles ``payment_confirmed``). Confirming a membership assigns the chosen
    coach, but it is *not* the only writer of ``CrushProfile.assigned_coach``:
    the attendance auto-assign signal grants one free (``signals.py``), the 0150
    migration backfilled it from approved submissions, and ``coach_undo_checkin``
    takes it back. Which is exactly why premium gating must NOT key off that FK
    — the entitlement is ``CrushProfile.has_active_premium``, and an ``active``
    row of this model is what that property reads.
    """

    STATUS_CHOICES = [
        ("pending", _("Pending payment")),
        ("active", _("Active")),
        ("cancelled", _("Cancelled")),
    ]

    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="premium_memberships"
    )
    # Empty only for a founder on the coach waitlist (founders' campaign,
    # services/founder_premium.py): Premium starts when they pay, the coach
    # when a place is free (``assign_coach``). Every other membership names
    # its coach from the start.
    coach = models.ForeignKey(
        "crush_lu.CrushCoach",
        on_delete=models.PROTECT,
        related_name="premium_memberships",
        null=True,
        blank=True,
        help_text=_(
            "The coach the member chose. Empty: a founder waiting for a coach place."
        ),
    )
    status = models.CharField(
        max_length=20, choices=STATUS_CHOICES, default="pending", db_index=True
    )
    payment_confirmed = models.BooleanField(default=False)
    payment_date = models.DateTimeField(null=True, blank=True)
    confirmed_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="confirmed_premium_memberships",
        help_text=_("Staff member who confirmed payment"),
    )
    # The onboarding part of the checkout amount, written when the checkout is
    # published (views_payments.create_sumup_premium_checkout). Above zero means
    # the member is owed the coach review session it includes; zero means they
    # were event-verified and skipped it; NULL predates the fee or was settled
    # out of band.
    onboarding_fee = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
        help_text=_(
            "One-time onboarding fee in this membership's checkout; above zero "
            "includes a coach review session"
        ),
    )
    # Billing period (services/premium_billing.py). NULL never expires: the
    # testers comped by migration 0184 and memberships confirmed before
    # renewals existed keep Premium with no data migration stamping them.
    current_period_end = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        help_text=_("End of the paid period; empty means the membership never expires"),
    )
    # db_default too: migrations run on the production database at swap
    # warm-up, and code from before this column (still serving then, or back
    # after a rollback re-swap) inserts rows without it.
    cancel_at_period_end = models.BooleanField(
        default=False,
        db_default=False,
        help_text=_("The member cancelled: Premium ends at the period end, no renewal"),
    )
    # When cancel_active() took the row out of ``active``; the weekly KPI reads
    # it to count a membership in the weeks before it ended. A lapse sweep that
    # runs late stamps its own run time: the period fields above still bound
    # the entitlement (premium_billing.entitled_as_of_q), so do not backdate it.
    ended_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=_(
            "When the active membership was ended (lapse, refund, cancellation)"
        ),
    )
    # Mollie recurring payments (views_mollie.open_mollie_premium_checkout).
    # The customer is created when the first payment opens; the mandate is the
    # one that payment left, read from Mollie once it is paid. An empty mandate
    # means nothing can charge this membership's renewals automatically.
    # db_default for the same reason as cancel_at_period_end above.
    mollie_customer_id = models.CharField(
        max_length=64,
        blank=True,
        default="",
        db_default="",
        help_text=_("Mollie customer (cst_...) the first payment was made under"),
    )
    mollie_mandate_id = models.CharField(
        max_length=64,
        blank=True,
        default="",
        db_default="",
        help_text=_(
            "Mollie mandate (mdt_...) left by the first payment; empty means "
            "renewals cannot be charged automatically"
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("Premium Membership")
        verbose_name_plural = _("Premium Memberships")

    def __str__(self):
        coach = self.coach if self.coach_id else "waiting for a coach"
        return f"{self.user.email} → {coach} ({self.get_status_display()})"

    @property
    def renewal_overdue(self):
        """The period ended unpaid and the renewal grace is running."""
        return (
            self.current_period_end is not None
            and not self.cancel_at_period_end
            and self.current_period_end <= timezone.now()
        )

    def confirm(self, by_user=None):
        """Confirm payment and permanently assign the chosen coach.

        Race-safe: the coach's premium capacity is re-checked under a row lock.
        Returns True on success; raises ValueError if the coach is full or the
        membership is not pending (e.g. already cancelled).
        """
        from django.db import transaction

        with transaction.atomic():
            # Lock this membership row and re-check status at write time so a
            # concurrent cancel() serialises behind us. Without the lock, the
            # admin confirm action could race the cancel endpoint and reactivate
            # a request the user just cancelled (or vice-versa).
            locked = PremiumMembership.objects.select_for_update().get(pk=self.pk)
            if locked.status != "pending":
                raise ValueError("Only a pending membership can be confirmed.")

            coach = CrushCoach.objects.select_for_update().get(pk=self.coach_id)
            if coach.get_premium_members_count() >= coach.max_premium_members:
                raise ValueError(
                    "This coach has reached their premium member capacity."
                )

            from crush_lu.services.premium_billing import (
                add_months,
                first_period_months,
            )
            from crush_lu.views_premium import premium_onboarding_fee

            now = timezone.now()
            # A staff/cash confirm never went through checkout, so it has no
            # recorded onboarding fee yet: the member's current status decides.
            onboarding_fee = locked.onboarding_fee
            if onboarding_fee is None:
                onboarding_fee = premium_onboarding_fee(self.user)
            self.onboarding_fee = onboarding_fee
            self.current_period_end = add_months(
                now, first_period_months(onboarding_fee)
            )
            self.cancel_at_period_end = False
            self.status = "active"
            self.payment_confirmed = True
            self.payment_date = now
            self.confirmed_by = by_user
            self.save(
                update_fields=[
                    "status",
                    "payment_confirmed",
                    "payment_date",
                    "confirmed_by",
                    "onboarding_fee",
                    "current_period_end",
                    "cancel_at_period_end",
                ]
            )

            profile = CrushProfile.objects.select_for_update().get(user=self.user)
            profile.assigned_coach = coach
            profile.assigned_coach_at = now
            profile.save(update_fields=["assigned_coach", "assigned_coach_at"])
        return True

    def cancel(self, by_user=None):
        """Cancel a still-pending membership request.

        Only ``pending`` requests can be cancelled here — no coach is ever
        assigned while pending, so there is nothing to unwind on the profile.
        An ``active`` membership has a coach to give back and goes through
        :meth:`cancel_active` instead. Returns True on success, False if not
        cancellable.

        Locks the membership row and re-checks status at write time so this
        cannot race a concurrent confirm() (admin action) and clobber a
        just-confirmed row back to cancelled.
        """
        from django.db import transaction

        with transaction.atomic():
            locked = PremiumMembership.objects.select_for_update().get(pk=self.pk)
            if locked.status != "pending":
                return False
            self.status = "cancelled"
            self.save(update_fields=["status"])
        return True

    def cancel_active(self, reason="", keep_payment_record=False):
        """End an ``active`` membership; a returned payment also gives back the coach.

        The counterpart to :meth:`confirm`, and the one guarded door for ending a
        paid membership. :meth:`cancel` covers only the ``pending`` case, which
        left ``reconcile_sumup_payments`` writing ``CrushProfile.assigned_coach``
        by hand after an external refund; this gives the invariant an owner, so a
        second caller (a staff-clicked cancellation, a lapsed subscription) does
        not have to rediscover the rules below.

        Whether the member keeps the coach follows ``keep_payment_record``
        (owner decision, 2026-12-13):

        * ``True``: the membership was paid for and simply ended (it ran out,
          the member stopped renewing, staff ended it). The coach the member
          chose stays their coach, as a free contact without the Premium
          services. Premium is read from ``has_active_premium``, never from
          the coach, so nothing Premium survives with it.
        * ``False``: the money went back (refund, chargeback). The purchase is
          undone, and the coach this membership assigned with it.

        In the second case the coach is cleared only when *this* membership is
        what assigned it. A coach held for another reason (the attendance
        auto-assign, the 0150 backfill) names a different coach and is left
        alone — that one is the service relationship, not the entitlement, and
        returning a payment must not confiscate it. Accepted edge, carried
        over from the sweep this replaces: a member who earned coach A by
        attending, bought Premium with that same coach A and was refunded
        does lose the assignment here.
        ``EventRegistration.checkin_granted_coach`` records the earned provenance,
        but restoring from it is a separate product decision.

        Lock order mirrors :meth:`confirm` — PremiumMembership, then CrushProfile
        — so the two cannot deadlock against each other.

        Returns True on success, False when the membership is not ``active``.
        """
        from django.db import transaction

        with transaction.atomic():
            locked = PremiumMembership.objects.select_for_update().get(pk=self.pk)
            if locked.status != "active":
                return False
            self.status = "cancelled"
            self.ended_at = timezone.now()
            if keep_payment_record:
                # A membership that simply ran out was still paid for: KPIs
                # and the data export read these fields (premium_billing sweep).
                self.save(update_fields=["status", "ended_at"])
            else:
                self.payment_confirmed = False
                self.payment_date = None
                self.save(
                    update_fields=[
                        "status",
                        "ended_at",
                        "payment_confirmed",
                        "payment_date",
                    ]
                )

            if keep_payment_record:
                # Paid for and over: the member keeps the coach they chose.
                return True

            profile = (
                CrushProfile.objects.select_for_update()
                .filter(user_id=self.user_id)
                .first()
            )
            from crush_lu.services.premium_billing import entitled_q

            # Another membership of the same member that still grants Premium
            # and names this coach owns the assignment now: a lapsed member who
            # bought again with the same coach before the sweep ended the old row.
            reassigned = (
                PremiumMembership.objects.filter(
                    entitled_q(), user_id=self.user_id, coach_id=self.coach_id
                )
                .exclude(pk=self.pk)
                .exists()
            )
            if (
                profile
                and self.coach_id is not None
                and profile.assigned_coach_id == self.coach_id
                and not reassigned
            ):
                profile.assigned_coach = None
                profile.assigned_coach_at = None
                profile.save(update_fields=["assigned_coach", "assigned_coach_at"])
                logger.warning(
                    "Cleared assigned_coach %s from profile %s: the premium "
                    "membership that assigned it was cancelled (%s).",
                    self.coach_id,
                    profile.pk,
                    reason or "no reason given",
                )
        return True

    def assign_coach(self, coach):
        """Give a founder on the coach waitlist their personal coach.

        Only an active membership with no coach yet. The coach's capacity is
        re-checked under a row lock, as in :meth:`confirm`, and the coach is
        assigned on the profile the same way. Raises ValueError when the coach
        is full or the membership is not waiting for one.
        """
        from django.db import transaction

        with transaction.atomic():
            locked = PremiumMembership.objects.select_for_update().get(pk=self.pk)
            if locked.status != "active" or locked.coach_id is not None:
                raise ValueError("Only an active membership without a coach.")
            coach = CrushCoach.objects.select_for_update().get(pk=coach.pk)
            if coach.get_premium_members_count() >= coach.max_premium_members:
                raise ValueError(
                    "This coach has reached their premium member capacity."
                )
            self.coach = coach
            self.save(update_fields=["coach"])
            profile = CrushProfile.objects.select_for_update().get(user=self.user)
            profile.assigned_coach = coach
            profile.assigned_coach_at = timezone.now()
            profile.save(update_fields=["assigned_coach", "assigned_coach_at"])
        return True
