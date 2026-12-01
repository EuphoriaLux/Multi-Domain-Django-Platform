"""The founders' campaign: Crush Premium sold as tiers until the company exists.

Tom, 2026-11-30: promote Premium "as a Kickstarter project", with tiers until
EUR 13,000 is collected to found the S.à r.l. (share capital plus notary). The
campaign runs on crush.lu with Mollie; rewards start at once, whether or not
the goal is reached (no all-or-nothing).

- ``FounderCampaign``: the goal, the dates and the switch that accepts money.
- ``FounderTier``: what a contribution buys. Names, prices, perks and place
  limits are edited by staff in the admin; migration 0312 seeds the six tiers
  Tom approved on the mockup.
- ``FounderContribution``: one member's contribution to one tier, backed by one
  Mollie ``PaymentTransaction``. The payment's status is the truth: a
  contribution counts (progress bar, wall, founder badge, places taken) while
  its payment is PAID, and stops counting the moment Mollie reports it
  refunded or charged back. Nothing else needs undoing on a refund.

The switches are campaign fields in the admin, off as seeded (Tom,
2026-12-01: no app setting): ``is_published`` shows the page to members,
``accepting_contributions`` lets them pay. A paid contribution starts Premium
(crush_lu/services/founder_premium.py).

Shares are NOT sold here: an S.à r.l. cannot offer shares to the public. The
page only carries a "talk to us" line for patrons and partners.
"""

from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Count, Q, Sum
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

# A checkout holds its place this long, so two members cannot both pay for
# the last place of a limited tier. Mollie expires an unpaid card checkout
# well before that; a payment that lands later still counts (staff decide).
PLACE_HOLD_MINUTES = 30


def _paid():
    from crush_lu.models.payments import PaymentTransaction

    return PaymentTransaction.Status.PAID


class FounderCampaignQuerySet(models.QuerySet):
    def current(self):
        """The campaign the page shows: the newest published one."""
        return self.filter(is_published=True).order_by("-starts_at", "-id").first()


class FounderCampaign(models.Model):
    objects = FounderCampaignQuerySet.as_manager()

    name = models.CharField(max_length=120, default="Founders' campaign")
    goal_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("13000.00"),
        validators=[MinValueValidator(Decimal("1.00"))],
        help_text=_("Amount to collect, in euros"),
    )
    starts_at = models.DateTimeField(help_text=_("When contributions open"))
    ends_at = models.DateTimeField(help_text=_("When contributions close"))
    is_published = models.BooleanField(
        default=False,
        help_text=_(
            "Show this campaign to members on the founders' page. Off: only "
            "staff see a preview."
        ),
    )
    accepting_contributions = models.BooleanField(
        default=False,
        help_text=_(
            "Members can pay. Needs the campaign published, a seller name "
            "and the dates."
        ),
    )
    # Who sells. Tom, 2026-11-30: a new S.à r.l.-S founded from January 2027
    # runs the campaign; its name and VAT status are not known yet, so the
    # legal lines on the page and the receipt are fields, never template text.
    # The checkout refuses while ``seller_name`` is empty.
    seller_name = models.CharField(
        max_length=160,
        blank=True,
        help_text=_(
            "Legal name of the seller shown on the page and the receipt, "
            "e.g. 'Crush.lu S.à r.l.-S'. Empty: nobody can pay."
        ),
    )
    seller_details = models.CharField(
        max_length=255,
        blank=True,
        help_text=_("Address, RCS number or legal form, shown after the name"),
    )
    vat_note = models.CharField(
        max_length=255,
        blank=True,
        help_text=_(
            "VAT line on the page and the receipt, e.g. 'VAT included' or the "
            "exemption wording. Empty: no VAT line."
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Founders' campaign")
        verbose_name_plural = _("Founders' campaigns")
        constraints = [
            models.CheckConstraint(
                condition=Q(ends_at__gt=models.F("starts_at")),
                name="foundercampaign_ends_after_start",
            ),
        ]

    def __str__(self):
        return self.name

    def paid_contributions(self):
        return self.contributions.filter(payment__status=_paid())

    def totals(self):
        """``(raised, founders)``: paid euros and distinct paying members."""
        row = self.paid_contributions().aggregate(
            raised=Sum("amount"), founders=Count("user", distinct=True)
        )
        return row["raised"] or Decimal(0), row["founders"] or 0

    def is_open(self, now=None):
        """Money is taken: switched on, a seller named, between the two dates."""
        now = now or timezone.now()
        return (
            self.accepting_contributions
            and bool(self.seller_name.strip())
            and self.starts_at <= now < self.ends_at
        )

    def days_left(self, now=None):
        now = now or timezone.now()
        if now >= self.ends_at:
            return 0
        seconds = (self.ends_at - now).total_seconds()
        return int(-(-seconds // 86400))  # whole days, rounded up


class FounderTier(models.Model):
    campaign = models.ForeignKey(
        FounderCampaign,
        on_delete=models.CASCADE,
        related_name="tiers",
    )
    name = models.CharField(max_length=80, help_text=_("e.g. 'Founding member'"))
    price = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("1.00"))],
        help_text=_(
            "One-time contribution in euros, what the member pays. The VAT "
            "line is set on the campaign."
        ),
    )
    perks = models.TextField(
        blank=True,
        help_text=_("What this tier gives, one perk per line"),
    )
    places_limit = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text=_("Leave empty for an open tier"),
    )
    premium_months_after_launch = models.PositiveSmallIntegerField(
        default=0,
        help_text=_(
            "Months of Premium after the company launches. Recorded now, "
            "granted when the Premium unlock ships."
        ),
    )
    includes_coach_place = models.BooleanField(
        default=False,
        help_text=_("Counts towards the 'coach places left' figure on the page"),
    )
    is_partner_tier = models.BooleanField(
        default=False,
        help_text=_(
            "For venues and businesses: their name is listed under Partners "
            "instead of on the founders' wall"
        ),
    )
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "price", "id"]
        verbose_name = _("Founder tier")
        verbose_name_plural = _("Founder tiers")
        constraints = [
            models.CheckConstraint(
                condition=Q(price__gte=1),
                name="foundertier_price_at_least_one_euro",
            ),
        ]

    def __str__(self):
        return f"{self.name} (€{self.price:.0f})"

    def perk_list(self):
        return [
            line.strip() for line in (self.perks or "").splitlines() if line.strip()
        ]

    def places_taken(self, now=None):
        """Paid contributions plus checkouts still holding a place."""
        from crush_lu.models.payments import PaymentTransaction

        now = now or timezone.now()
        return self.contributions.filter(
            Q(payment__status=PaymentTransaction.Status.PAID)
            | Q(
                payment__status=PaymentTransaction.Status.PENDING,
                created_at__gte=now - timedelta(minutes=PLACE_HOLD_MINUTES),
            )
        ).count()

    def places_left(self, now=None):
        """None for an open tier, else the places still free (never negative)."""
        if self.places_limit is None:
            return None
        return max(0, self.places_limit - self.places_taken(now))


class FounderContribution(models.Model):
    campaign = models.ForeignKey(
        FounderCampaign,
        on_delete=models.PROTECT,
        related_name="contributions",
    )
    # PROTECT: what was sold must survive a tier being retired. Switch the
    # tier off instead of deleting it.
    tier = models.ForeignKey(
        FounderTier,
        on_delete=models.PROTECT,
        related_name="contributions",
    )
    # A financial record: account erasure anonymises the user, never deletes it.
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="founder_contributions",
    )
    amount = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        help_text=_("What the member paid: the tier price at checkout"),
    )
    payment = models.OneToOneField(
        "crush_lu.PaymentTransaction",
        on_delete=models.PROTECT,
        related_name="founder_contribution",
    )
    show_on_wall = models.BooleanField(
        default=False,
        help_text=_("The member agreed to be listed on the founders' wall"),
    )
    wall_name = models.CharField(
        max_length=60,
        blank=True,
        help_text=_("Name shown on the wall (first name, or the business name)"),
    )
    # The Premium this contribution paid for (Tom, 2026-11-30: founders get
    # normal Premium as soon as they pay, and choose their personal coach at
    # the Premium onboarding step, or wait for a coach place in order of
    # contribution). Several contributions of one member share one
    # membership; it runs to the latest end they pay for.
    premium_membership = models.ForeignKey(
        "crush_lu.PremiumMembership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="founder_contributions",
        help_text=_("The Premium membership this contribution pays for"),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = _("Founder contribution")
        verbose_name_plural = _("Founder contributions")

    def __str__(self):
        return f"{self.user} - {self.tier.name} (€{self.amount:.0f})"

    @property
    def is_paid(self):
        return self.payment.status == _paid()

    def premium_ends_at(self):
        """Premium runs to the campaign end plus the tier's months after launch."""
        from crush_lu.services.premium_billing import add_months

        return add_months(self.campaign.ends_at, self.tier.premium_months_after_launch)


def is_founder(user):
    """The founder badge: the member has at least one paid contribution."""
    if not getattr(user, "is_authenticated", False):
        return False
    return FounderContribution.objects.filter(
        user=user, payment__status=_paid()
    ).exists()


def founder_waitlist():
    """Founders with Premium and no coach yet, first contributor first."""
    from crush_lu.models.profiles import PremiumMembership
    from crush_lu.services.premium_billing import entitled_q

    first_paid = (
        FounderContribution.objects.filter(
            premium_membership=models.OuterRef("pk"), payment__status=_paid()
        )
        .order_by("payment__paid_at")
        .values("payment__paid_at")[:1]
    )
    return (
        PremiumMembership.objects.filter(
            entitled_q(), coach__isnull=True, founder_contributions__isnull=False
        )
        .distinct()
        .annotate(first_paid_at=models.Subquery(first_paid))
        .order_by("first_paid_at", "pk")
    )
