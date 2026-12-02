"""Premium for founders (slice 2 of the founders' campaign).

Tom, 2026-11-30: there is no separate founder access. A founder gets normal
Premium, with the personal coach they choose at the Premium onboarding step
(/premium/coaches/) and access to the coaches' 1:1 coaching. When every coach
is full, Premium still starts at once and the founder waits for a coach place
in the order they contributed ("Premium now, coach waitlist").

- ``start_founder_premium`` runs when the contribution is paid
  (views_payments._apply_paid_checkout): an active ``PremiumMembership`` with
  no coach yet, running to the campaign end plus the tier's months after
  launch. A second contribution of the same member extends that membership.
- ``choose_founder_coach`` is the onboarding step: the founder picks a coach
  with a free place (``PremiumMembership.assign_coach``).
- ``coach_places_reserved_for_founders`` keeps freed places for the waitlist:
  while founders wait, a new non-founder buyer sees no coach that founders
  would need.
- ``end_founder_premium`` runs on a full refund or chargeback.

The membership is marked to end at its date (``cancel_at_period_end``): there
is no mandate to renew it, so it ends without the renewal grace and the member
can subscribe to Premium normally afterwards. Partner tiers (venues and
businesses) do not start Premium.
"""

import logging

from django.db import transaction

from crush_lu.models.founders import FounderContribution, founder_waitlist
from crush_lu.models.profiles import PremiumMembership
from crush_lu.services.premium_billing import entitled_q

logger = logging.getLogger(__name__)

PAID = "paid"


def founder_membership(user):
    """The active membership a founder's contributions pay for, or None."""
    if not getattr(user, "is_authenticated", False):
        return None
    return (
        PremiumMembership.objects.filter(
            entitled_q(), user=user, founder_contributions__isnull=False
        )
        .distinct()
        .order_by("-created_at")
        .first()
    )


def waiting_for_coach(user):
    """The founder's membership while it has no coach yet, or None."""
    membership = founder_membership(user)
    if membership is not None and membership.coach_id is None:
        return membership
    return None


def waitlist_position(membership):
    """1-based place of ``membership`` on the coach waitlist, or None."""
    for position, pk in enumerate(
        founder_waitlist().values_list("pk", flat=True), start=1
    ):
        if pk == membership.pk:
            return position
    return None


def coach_places_reserved_for_founders():
    return founder_waitlist().count()


def start_founder_premium(contribution):
    """Start (or extend) the Premium a just-paid contribution pays for.

    Called inside ``_apply_paid_checkout``'s transaction, which holds the
    payment row; lock order payment, then membership, as everywhere else.
    Returns the membership, or None when the contribution starts nothing.
    """
    if contribution.tier.is_partner_tier:
        return None
    ends_at = contribution.premium_ends_at()
    from django.contrib.auth import get_user_model

    # Two contributions of one member settling at once must not each create
    # a membership: the member's row serialises them (payment, then user).
    user = get_user_model().objects.select_for_update().get(pk=contribution.user_id)

    existing = (
        PremiumMembership.objects.select_for_update()
        .filter(entitled_q(), user=user)
        .order_by("-created_at")
        .first()
    )
    if existing is not None and not existing.founder_contributions.exists():
        # Already a paying Premium member: their own subscription stands.
        # The contribution is recorded; what it adds is for staff to settle.
        logger.warning(
            "Founder contribution %s paid by user %s who already has Premium "
            "membership %s; Premium not changed, staff review.",
            contribution.pk,
            user.pk,
            existing.pk,
        )
        return None

    if existing is not None:
        membership = existing
        if membership.current_period_end and membership.current_period_end < ends_at:
            membership.current_period_end = ends_at
            membership.save(update_fields=["current_period_end"])
    else:
        from django.utils import timezone

        now = timezone.now()
        membership = PremiumMembership.objects.create(
            user=user,
            coach=None,
            status="active",
            payment_confirmed=True,
            payment_date=now,
            current_period_end=ends_at,
            cancel_at_period_end=True,
        )
    contribution.premium_membership = membership
    contribution.save(update_fields=["premium_membership"])
    logger.info(
        "Founder contribution %s: Premium membership %s until %s (coach %s)",
        contribution.pk,
        membership.pk,
        membership.current_period_end,
        membership.coach_id or "waitlist",
    )
    return membership


def choose_founder_coach(user, coach):
    """The founder picks their personal coach. Raises ValueError when they
    are not waiting for one or the coach is full."""
    membership = waiting_for_coach(user)
    if membership is None:
        raise ValueError("No founder membership waiting for a coach.")
    with transaction.atomic():
        membership.assign_coach(coach)
    return membership


def end_founder_premium(contribution, reason):
    """The contribution's money went back: take off the Premium it paid for.

    The membership ends when no other paid contribution backs it; otherwise
    it runs to the latest end the remaining contributions pay for.
    """
    if contribution.premium_membership_id is None:
        return
    with transaction.atomic():
        # LOCK ORDER: the caller holds this payment; the shared membership
        # comes second. Two refunds of contributions backing one membership
        # serialise here, so the second re-reads the first's committed REFUNDED
        # status below instead of counting it as still paid.
        membership = PremiumMembership.objects.select_for_update().get(
            pk=contribution.premium_membership_id
        )
        others = FounderContribution.objects.filter(
            premium_membership=membership, payment__status=PAID
        ).exclude(pk=contribution.pk)
        if not others.exists():
            if not membership.cancel_active(reason=reason):
                logger.info(
                    "Founder contribution %s refunded; membership %s was not active",
                    contribution.pk,
                    membership.pk,
                )
            return
        from crush_lu.services.premium_billing import add_months

        latest = max(
            add_months(other.campaign.ends_at, other.tier.premium_months_after_launch)
            for other in others.select_related("campaign", "tier")
        )
        membership.current_period_end = latest
        membership.save(update_fields=["current_period_end"])
