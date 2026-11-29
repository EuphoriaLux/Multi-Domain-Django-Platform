"""Coaching offers: what a member can book with a coach on /coaching/.

Coaching is the third product line beside Events and Crush Connect (thread
"Build coaching offers on crush.lu", 2026-11-29). An offer is one bookable
1:1 session with one coach: video, phone or in person, a length and a price.
A price of zero is allowed, so a free intro call is just another offer.

Staff create offers in the admin, one coach at a time (Tom, 2026-11-29);
coaches editing their own offers comes later. Booking and Mollie payment are
the next step: until then /coaching/ only lists the offers, behind
``COACHING_OFFERS_ENABLED``. Group workshops are not offers: they are events
with the ``coaching_workshop`` type, so seats, payment and door check-in work
as for any other event.
"""

from decimal import Decimal

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils.translation import gettext_lazy as _


class CoachingOfferQuerySet(models.QuerySet):
    def visible(self):
        """Offers a member may see: switched on, with an active coach."""
        return self.filter(is_active=True, coach__is_active=True)


class CoachingOffer(models.Model):
    class Format(models.TextChoices):
        VIDEO = "video", _("Video call")
        PHONE = "phone", _("Phone call")
        IN_PERSON = "in_person", _("In person")

    MIN_DURATION_MINUTES = 10
    MAX_DURATION_MINUTES = 180

    objects = CoachingOfferQuerySet.as_manager()

    # PROTECT: once bookings and payments point at an offer, deleting the
    # coach must not take the offer (and what was sold) with it. Switch the
    # offer off instead.
    coach = models.ForeignKey(
        "crush_lu.CrushCoach",
        on_delete=models.PROTECT,
        related_name="coaching_offers",
        help_text=_("The coach who gives this session"),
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
        return f"{self.title} ({self.coach})"

    @property
    def is_free(self):
        return self.price <= 0

    @property
    def coach_share_amount(self):
        """The coach's part of one paid session, in euros."""
        return (self.price * self.coach_share_percent / Decimal(100)).quantize(
            Decimal("0.01")
        )
