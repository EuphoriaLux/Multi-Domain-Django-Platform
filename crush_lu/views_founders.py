"""The founders' campaign page (/founders/) and its Mollie checkout.

See crush_lu/models/founders.py for the campaign itself. The switches are
on the campaign in the admin, never an app setting (Tom, 2026-12-01):
``is_published`` shows the page to members, ``accepting_contributions`` (with
a seller name and the dates) lets them pay. Both are off as seeded, so the
page is a 404 for members and nobody can pay. While a campaign is
unpublished, staff see it with a preview banner and cannot pay either. The
seller is not fixed in code: Tom decided on 2026-11-30 that a new
S.à r.l.-S, founded from January 2027, runs the campaign. Its name, details
and VAT line are campaign fields, and the checkout refuses while the seller
name is empty (``FounderCampaign.is_open``).

The checkout follows the Mollie donation checkout (views_mollie): the row is
written before Mollie is asked, the webhook and the return page re-read the
payment, and ``_apply_paid_checkout`` / ``_settle_paid`` settle it. A refund
or chargeback needs nothing undone here: a contribution only counts while its
payment is PAID.
"""

import logging
import uuid

from django.contrib import messages
from django.core.cache import cache
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from crush_lu.decorators import crush_login_required
from crush_lu.ios_app_utils import premium_hidden
from crush_lu.models.founders import (
    FounderCampaign,
    FounderContribution,
    FounderTier,
    is_founder,
)
from crush_lu.models.payments import PaymentTransaction
from crush_lu.services import mollie
from crush_lu.services.founder_premium import waiting_for_coach
from crush_lu.utils.i18n import get_onscreen_language

logger = logging.getLogger(__name__)

CREATE_COOLDOWN_SECONDS = 10
WALL_LIMIT = 60
WALL_NAME_MAX = 60


def visible_campaign(user):
    """The campaign the page shows ``user``, or None.

    Members see the published campaign. Staff also see the newest unpublished
    one as a preview, so the page can be checked before it is switched on.
    """
    campaign = FounderCampaign.objects.current()
    if campaign is not None:
        return campaign
    if user.is_authenticated and user.is_staff:
        return FounderCampaign.objects.order_by("-starts_at", "-id").first()
    return None


def _wall(campaign):
    """Founders who agreed to be listed, oldest first, one entry per member."""
    rows = (
        campaign.paid_contributions()
        .filter(show_on_wall=True)
        .exclude(wall_name="")
        .select_related("tier")
        .order_by("payment__paid_at", "id")
    )
    founders, partners, seen = [], [], set()
    for row in rows:
        key = (row.user_id, row.tier.is_partner_tier)
        if key in seen:
            continue
        seen.add(key)
        (partners if row.tier.is_partner_tier else founders).append(row.wall_name)
    return founders, partners


def _tier_cards(campaign, now):
    tiers = []
    for tier in campaign.tiers.filter(is_active=True):
        left = tier.places_left(now)
        tiers.append(
            {
                "tier": tier,
                "perks": tier.perk_list(),
                "places_left": left,
                "sold_out": left == 0,
            }
        )
    return tiers


def founders_campaign(request):
    return render(request, "crush_lu/founders/campaign.html", campaign_context(request))


def campaign_context(request):
    """The campaign and where it stands, for the page and the app."""
    # Every tier unlocks Premium, which the iOS app must not offer or mention.
    if premium_hidden(request):
        raise Http404
    campaign = visible_campaign(request.user)
    if campaign is None:
        raise Http404

    now = timezone.now()
    raised, founder_count = campaign.totals()
    goal = campaign.goal_amount
    pct = min(100, int(raised * 100 / goal)) if goal else 0
    tiers = _tier_cards(campaign, now)
    coach_places_left = sum(
        card["places_left"] or 0
        for card in tiers
        if card["tier"].includes_coach_place and card["places_left"] is not None
    )
    wall, partners = _wall(campaign)

    selectable = [card for card in tiers if not card["sold_out"]]
    wanted = request.GET.get("tier", "")
    selected = next(
        (card["tier"].pk for card in selectable if str(card["tier"].pk) == wanted),
        None,
    )
    if selected is None and selectable:
        # The mockup preselects the second tier (Founding friend).
        selected = selectable[min(1, len(selectable) - 1)]["tier"].pk

    user = request.user
    return {
        "campaign": campaign,
        "raised": raised,
        "goal": goal,
        "remaining": max(goal - raised, 0),
        "pct": pct,
        "founder_count": founder_count,
        "days_left": campaign.days_left(now),
        "coach_places_left": coach_places_left,
        "has_coach_tiers": any(c["tier"].includes_coach_place for c in tiers),
        "tiers": tiers,
        "selected_tier": selected,
        "wall": wall[:WALL_LIMIT],
        "more_founders": max(0, len(wall) - WALL_LIMIT),
        "partners": partners,
        "is_founder": is_founder(user),
        "founder_waiting_coach": waiting_for_coach(user) is not None,
        "is_open": campaign.is_open(now),
        "can_pay": campaign.is_published and campaign.is_open(now),
        "staff_preview": not campaign.is_published,
        "default_wall_name": (user.first_name if user.is_authenticated else "")[
            :WALL_NAME_MAX
        ],
    }


def _back(request, level, text, tier=None):
    getattr(messages, level)(request, text)
    url = "crush_lu:founders_campaign"
    response = redirect(url)
    if tier is not None:
        response["Location"] += f"?tier={tier}#tiers"
    else:
        response["Location"] += "#tiers"
    return response


@crush_login_required
@require_POST
def create_founder_checkout(request):
    """Open a Mollie payment for one tier and send the member to it."""
    from crush_lu.views_mollie import RETURN_PATH, _webhook_url
    from crush_lu.views_payments import _native_commerce_suppressed

    # Only a published campaign takes money, staff included: production
    # holds the live Mollie key.
    campaign = FounderCampaign.objects.current()
    if campaign is None:
        raise Http404

    tier_id = request.POST.get("tier", "")
    if _native_commerce_suppressed(request):
        return _back(request, "error", _("Available outside the mobile app."))
    if not mollie.mollie_configured():
        return _back(
            request,
            "error",
            _("Online contributions are paused for now. Thank you for your support!"),
        )
    if not campaign.is_open():
        return _back(request, "error", _("The campaign is not taking contributions."))

    show_on_wall = request.POST.get("show_on_wall") == "1"
    wall_name = " ".join((request.POST.get("wall_name") or "").split())[:WALL_NAME_MAX]
    if show_on_wall and not wall_name:
        wall_name = (request.user.first_name or "")[:WALL_NAME_MAX]

    claimed = cache.add(
        f"founders:create:{request.user.id}", 1, timeout=CREATE_COOLDOWN_SECONDS
    )
    if claimed is False:
        return _back(
            request, "warning", _("Please wait a moment before trying again."), tier_id
        )

    reference = f"CRUSH-FND-{request.user.id}-{uuid.uuid4().hex[:6]}"
    with transaction.atomic():
        # The tier row is the lock that keeps two checkouts from taking the
        # last place of a limited tier.
        tier = (
            FounderTier.objects.select_for_update()
            .filter(pk=tier_id if str(tier_id).isdigit() else None)
            .filter(campaign=campaign, is_active=True)
            .first()
        )
        if tier is None:
            return _back(request, "error", _("Please choose a tier."))
        if tier.places_left() == 0:
            return _back(
                request,
                "error",
                _("This tier is sold out. Please choose another one."),
            )
        # Written before Mollie is asked, so a payment Mollie opened always
        # has a row to land on: the webhook only acts on ids found here.
        tx = PaymentTransaction.objects.create(
            transaction_reference=reference,
            provider=PaymentTransaction.Provider.MOLLIE,
            amount=tier.price,
            currency="EUR",
            status=PaymentTransaction.Status.PENDING,
            purpose=PaymentTransaction.Purpose.FOUNDER_CONTRIBUTION,
            user=request.user,
        )
        FounderContribution.objects.create(
            campaign=campaign,
            tier=tier,
            user=request.user,
            amount=tier.price,
            payment=tx,
            show_on_wall=show_on_wall and bool(wall_name),
            wall_name=wall_name if show_on_wall else "",
        )

    payment, failure = None, ""
    try:
        payment = mollie.MollieClient().create_payment(
            amount=tier.price,
            description=f"Crush.lu founders' campaign: {tier.name} (€{tier.price:.2f})",
            redirect_url=request.build_absolute_uri(f"{RETURN_PATH}?ref={reference}"),
            webhook_url=_webhook_url(request),
            metadata={"transaction_reference": reference},
            locale=mollie.mollie_locale(
                get_onscreen_language(user=request.user, request=request)
            ),
        )
    except mollie.MollieError as exc:
        failure = str(exc)

    payment_id = (payment or {}).get("id") or ""
    url = mollie.checkout_url(payment) if payment else None
    if not mollie.PAYMENT_ID_RE.match(payment_id) or not url:
        failure = failure or "no payment id or checkout link in the response"
        logger.error("Mollie founder checkout %s not opened: %s", reference, failure)
        # Nothing was charged, and a FAILED row no longer holds a place.
        tx.status = PaymentTransaction.Status.FAILED
        tx.failure_reason = f"Mollie did not open a checkout: {failure}"
        tx.raw_response = payment or {}
        tx.save(
            update_fields=["status", "failure_reason", "raw_response", "updated_at"]
        )
        return _back(
            request,
            "error",
            _("Unable to open the payment page. Please try again later."),
            tier.pk,
        )

    tx.mollie_payment_id = payment_id
    tx.raw_response = payment
    tx.save(update_fields=["mollie_payment_id", "raw_response", "updated_at"])
    return redirect(url)
