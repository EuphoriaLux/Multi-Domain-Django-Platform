"""Coaching offers: what a member can book with a coach on /coaching/.

Coaching is the third product line beside Events and Crush Connect (thread
"Build coaching offers on crush.lu", 2026-11-29). An offer is one kind of
bookable 1:1 session: video, phone or in person, a length and a price. A
price of zero is allowed, so a free intro call is just another offer.

Staff create the offers in the admin (Tom, 2026-11-29). Several coaches can
give the same offer (Tom, 2026-11-30): staff assign them, and each coach can
tick the offers they give in Coach Settings. Only members with an active
Premium membership see Coaching. Booking and Mollie payment are
the next step: until then /coaching/ only lists the offers, behind
``COACHING_OFFERS_ENABLED``. Group workshops are not offers: they are events
with the ``coaching_workshop`` type, so seats, payment and door check-in work
as for any other event.
"""

from decimal import Decimal

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _

# Working modes in which a coach plans their week (Tom, 2026-11-30). These
# coaches need weekly hours before members can book them.
COACHING_WORKING_MODES = ("hybrid", "booking")
# Spontaneous coaches give coaching too (Tom, 2026-12-03): the member sends a
# request and the coach calls back to set a time, so no weekly hours needed.
COACHING_CALLBACK_MODE = "spontaneous"


def bookable_coaches():
    """Coaches a member can book a 1:1 coaching session with.

    Active and not away. Spontaneous coaches always qualify: they call the
    member back to set a time (Tom, 2026-12-03). Hybrid and booking-first
    coaches need at least one weekly hours window. Same rule as
    ``CrushCoach.has_coaching_planning``.
    """
    from crush_lu.models import CrushCoach

    planned = (
        models.Q(working_mode__in=COACHING_WORKING_MODES)
        & models.Q(availability_windows__isnull=False)
        & ~models.Q(availability_windows=[])
    )
    return CrushCoach.objects.filter(is_active=True, is_away=False).filter(
        models.Q(working_mode=COACHING_CALLBACK_MODE) | planned
    )


class CoachingOfferQuerySet(models.QuerySet):
    def visible(self):
        """Offers a member may see: switched on, with at least one bookable coach."""
        coach = bookable_coaches().filter(coaching_offers=models.OuterRef("pk"))
        return self.filter(is_active=True).filter(models.Exists(coach))


class CoachingOffer(models.Model):
    class Format(models.TextChoices):
        VIDEO = "video", _("Video call")
        PHONE = "phone", _("Phone call")
        IN_PERSON = "in_person", _("In person")

    MIN_DURATION_MINUTES = 10
    MAX_DURATION_MINUTES = 180

    objects = CoachingOfferQuerySet.as_manager()

    coaches = models.ManyToManyField(
        "crush_lu.CrushCoach",
        blank=True,
        related_name="coaching_offers",
        help_text=_("Coaches who give this session"),
    )
    # Replaced by ``coaches`` (2026-11-30); copied there by migration 0310.
    # Kept nullable for one release because production already ran the
    # release that reads it: a rollback re-swap must still find the column.
    # Drop it in a later migration. Do not read it.
    legacy_coach = models.ForeignKey(
        "crush_lu.CrushCoach",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        db_column="coach_id",
        related_name="+",
        editable=False,
    )
    title = models.CharField(
        max_length=120,
        help_text=_("Short name members see, e.g. 'Profile review call'"),
    )
    description = models.TextField(
        blank=True,
        help_text=_("What the member gets from the session"),
    )
    format = models.CharField(
        max_length=20,
        choices=Format.choices,
        default=Format.VIDEO,
    )
    duration_minutes = models.PositiveSmallIntegerField(
        default=45,
        validators=[
            MinValueValidator(MIN_DURATION_MINUTES),
            MaxValueValidator(MAX_DURATION_MINUTES),
        ],
        help_text=_("Length of the session in minutes"),
    )
    price = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
        help_text=_("Price in euros, VAT included. 0 makes the session free."),
    )
    coach_share_percent = models.PositiveSmallIntegerField(
        default=0,
        validators=[MaxValueValidator(100)],
        help_text=_("Part of the price paid out to the coach, in percent"),
    )
    is_active = models.BooleanField(
        default=False,
        help_text=_("Show this offer on the Coaching page"),
    )
    sort_order = models.PositiveSmallIntegerField(
        default=0,
        help_text=_("Lower numbers are shown first"),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sort_order", "price", "id"]
        verbose_name = _("Coaching offer")
        verbose_name_plural = _("Coaching offers")
        constraints = [
            models.CheckConstraint(
                condition=models.Q(price__gte=0),
                name="coachingoffer_price_not_negative",
            ),
            models.CheckConstraint(
                condition=models.Q(coach_share_percent__lte=100),
                name="coachingoffer_share_at_most_100",
            ),
            models.CheckConstraint(
                condition=models.Q(duration_minutes__gte=10)
                & models.Q(duration_minutes__lte=180),
                name="coachingoffer_duration_in_range",
            ),
        ]

    def __str__(self):
        return self.title

    @property
    def is_free(self):
        return self.price <= 0

    @property
    def coach_share_amount(self):
        """The coach's part of one paid session, in euros."""
        return (self.price * self.coach_share_percent / Decimal(100)).quantize(
            Decimal("0.01")
        )


class CoachPresentation(models.Model):
    """A coach presents a few Crush Connect members to a member during a call.

    Tom, 2026-11-30: on a verification call (phone or video) the coach
    prepares up to three of the ten best fits, then shows them live in the
    member's Crush.lu app while they talk. The member sees each one once,
    as other members see them; the cards are gone when the presentation
    ends. Who may appear lives in ``services.coach_presentation``.
    """

    MAX_CANDIDATES = 3
    LIVE_MINUTES = 60

    class Status(models.TextChoices):
        PREPARED = "prepared", _("Prepared")
        LIVE = "live", _("Live")
        ENDED = "ended", _("Ended")

    coach = models.ForeignKey(
        "crush_lu.CrushCoach", on_delete=models.CASCADE, related_name="presentations"
    )
    member = models.ForeignKey(
        "auth.User", on_delete=models.CASCADE, related_name="coach_presentations"
    )
    candidate_ids = models.JSONField(
        default=list, help_text=_("User ids of the presented members, in order")
    )
    current_index = models.PositiveSmallIntegerField(default=0)
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.PREPARED
    )
    code = models.CharField(max_length=4, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    joined_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["member", "status"])]

    def __str__(self):
        return f"Presentation {self.pk} for user {self.member_id}"

    @property
    def is_live(self):
        """Live and not past the time limit (a forgotten one ends on its own)."""
        from datetime import timedelta

        from django.utils import timezone

        return (
            self.status == self.Status.LIVE
            and self.started_at is not None
            and timezone.now() - self.started_at < timedelta(minutes=self.LIVE_MINUTES)
        )

    @property
    def current_candidate_id(self):
        if not self.candidate_ids:
            return None
        return self.candidate_ids[min(self.current_index, len(self.candidate_ids) - 1)]
