"""
Premium membership — member-facing coach directory and selection.

A member browses coaches who are open to new premium members and chooses one.
Choosing creates a ``PremiumMembership`` in the ``pending`` state; payment is
confirmed out-of-band by staff (see ``PremiumMembership.confirm`` and the admin
action), which is the single place that assigns the coach.
"""

import logging
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Count, F
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from .connect_phase import is_event_verified_member, is_selected_beta_tester
from .models import CrushCoach, CrushProfile, PremiumMembership
from .ios_app_utils import premium_hidden
from .services import premium_recovery
from .services.premium_billing import entitled_q

logger = logging.getLogger(__name__)


def premium_monthly_fee():
    """The Premium monthly price as a Decimal, read from the one setting.

    Shared by the coach picker and the public pricing page (/membership/) so
    neither can advertise a different amount than the SumUp checkout charges
    (views_payments.create_sumup_premium_checkout reads the same setting).
    """
    from django.conf import settings as _settings

    return Decimal(str(getattr(_settings, "SUMUP_PREMIUM_MONTHLY_FEE", "9.99")))


def premium_onboarding_fee(user):
    """The one-time onboarding fee ``user`` pays when going Premium.

    Zero for an event-verified member: a coach has already met them in person,
    which is what the onboarding's coach review session is for. Everyone else
    (including an anonymous visitor reading the pricing page) sees the full fee.
    """
    from django.conf import settings as _settings

    if is_event_verified_member(user):
        return Decimal("0")
    return Decimal(str(getattr(_settings, "PREMIUM_ONBOARDING_FEE", "10.00")))


def premium_first_charge(user):
    """What ``user`` is charged at Premium checkout.

    The onboarding fee alone when it applies (month 1 is then free), otherwise
    the first month (month 2 is then free). Provider-neutral on purpose: SumUp
    refused the platform, and the next provider's checkout should call this
    rather than re-derive the price.
    """
    onboarding = premium_onboarding_fee(user)
    return onboarding if onboarding > 0 else premium_monthly_fee()


def active_premium_membership(user):
    """The membership currently granting ``user`` Premium, or None."""
    from .services.premium_billing import entitled_q

    if not getattr(user, "is_authenticated", False):
        return None
    return (
        PremiumMembership.objects.filter(entitled_q(), user=user)
        .order_by("-created_at")
        .first()
    )


def premium_pricing_context(user):
    """Template context for every surface that states the Premium price."""
    return {
        "premium_monthly_fee": premium_monthly_fee(),
        "premium_onboarding_fee": premium_onboarding_fee(user),
    }


def pending_premium_membership(user):
    """The user's open (``pending``) PremiumMembership, or None.

    One predicate for "has a Premium request still to pay, change or cancel":
    premium_choose_coach lets these members past the Crush Connect beta
    funnel, and the pricing page (/membership/) must offer them the same way
    back in instead of the waitlist.
    """
    if not getattr(user, "is_authenticated", False):
        return None
    return (
        PremiumMembership.objects.filter(user=user, status="pending")
        .select_related("coach__user")
        .first()
    )


def pending_premium_state(user):
    """How the pricing page may address the user's open Premium request.

    ``None`` when there is no pending request. ``"paid"`` when a payment was
    already captured against it but Premium was never granted
    (``views_payments._premium_payment_captured``, the predicate that makes
    create_sumup_premium_checkout answer 409): only staff can reconcile that,
    so the member is pointed at support, never at checkout. ``"complete"``
    when checkout would accept it. ``"manage"`` when the beta allowlist
    refuses its buyer (``views_payments._premium_purchase_refused``, the same
    predicate that makes create_sumup_premium_checkout answer 403): such a
    member can still change or cancel the request, but must not be promised
    completion. ``"paid"`` is checked first, mirroring the checkout's order.
    """
    pending = pending_premium_membership(user)
    if pending is None:
        return None
    from .views_payments import _premium_payment_captured, _premium_purchase_refused

    from .services.premium_recovery import blocks_new_charge

    # #925: the same rule the checkout endpoint refuses on -- never offer a
    # pay button that would 409.
    if _premium_payment_captured(pending) or blocks_new_charge(user):
        return "paid"
    return "manage" if _premium_purchase_refused(pending) else "complete"


@premium_recovery.bounded_request
def _cancel_premium_request(membership, by_user):
    """#925: cancel unless money moved. Returns ``"cancelled"``, ``"captured"``,
    ``"open"`` (a checkout could still capture) or None (not pending).

    Closes its PENDING SumUp checkouts first (never refunds), then cancels
    under the same payment -> membership locks checkout publication takes, so
    no checkout can be published for a request once it is cancelled."""
    from .models import PaymentTransaction
    from .views_payments import (
        SumUpClient,
        _apply_paid_checkout,
        _lock_premium_checkout_state,
        _premium_payment_captured,
        _settle_pending_premium_checkouts,
    )

    # A capture does not end the job: sibling checkouts left PENDING (from
    # before one-checkout-per-membership) are still closed below.
    captured = _premium_payment_captured(membership)
    state, retired_ids = "ok", set()
    pending = PaymentTransaction.objects.filter(
        premium_membership=membership, status=PaymentTransaction.Status.PENDING
    )
    mollie_pending = list(pending.filter(provider=PaymentTransaction.Provider.MOLLIE))
    if mollie_pending:
        # A Mollie payment is cancelled (or applied, when already paid) here;
        # one left open keeps the request, as "open" below.
        from .views_mollie import close_mollie_premium_payments

        if not close_mollie_premium_payments(mollie_pending):
            state = "open"
        captured = captured or _premium_payment_captured(membership)
    if pending.exclude(provider=PaymentTransaction.Provider.MOLLIE).exists():
        # captured=True closes every PENDING checkout, newest included. One
        # SumUp already captured is recorded now from the read that found it
        # (the sweep reads PAID rows only), before the locks below.
        paid_payloads = {}
        sumup_state, _reuse, retired_ids, _known = _settle_pending_premium_checkouts(
            SumUpClient(), membership, captured=True, paid_payloads=paid_payloads
        )
        if state != "open":
            state = sumup_state
        # Capped like the recovery close; once one is PAID the hourly tick
        # closes or records the rest (_close_checkouts_beside_a_capture).
        from .services.premium_recovery import SIBLING_SYNC_LIMIT

        for row in PaymentTransaction.objects.filter(pk__in=paid_payloads).order_by(
            "pk"
        )[:SIBLING_SYNC_LIMIT]:
            # Always recorded (nothing else would read it again); its mails and
            # cleanup run on the request's one deadline (bounded_request).
            _apply_paid_checkout(row, paid_payloads[row.pk])
    with transaction.atomic():
        locked, still_pending = _lock_premium_checkout_state(membership.pk, retired_ids)
        if captured or (locked is not None and _premium_payment_captured(locked)):
            return "captured"
        if state == "open" or still_pending:
            return "open"
        if locked is None or not locked.cancel(by_user=by_user):
            return None
    return "cancelled"


def open_recovery_case(user):
    """The member's OPEN recovery case (#925): pages show it, not a pay CTA.

    Any open case counts while the member has no current (pending/active)
    request; once one exists, only a case on that request does, so an old
    case never takes over a new request."""
    from .models import PremiumPaymentRecoveryCase

    if not user.is_authenticated:
        return None
    from .services.premium_recovery import STAFF_ONLY_Q

    # A member-unknown case is the staff opener's to handle, not their own.
    cases = PremiumPaymentRecoveryCase.objects.filter(
        user=user, status=PremiumPaymentRecoveryCase.Status.OPEN
    ).exclude(STAFF_ONLY_Q)
    current = ("pending", "active")
    if PremiumMembership.objects.filter(user=user, status__in=current).exists():
        cases = cases.filter(premium_membership__status__in=current)
    return cases.select_related("payment").first()


def _coaches_with_free_places():
    """Coaches open to new premium members and not yet at capacity.

    Capacity counts ACTIVE PremiumMemberships, not assigned_members — coach
    assignment also happens without payment (backfill, attendance
    auto-assign) and must not exhaust premium capacity.
    """
    return (
        CrushCoach.objects.filter(is_active=True, accepting_premium=True, is_away=False)
        .annotate(
            member_count=Count(
                "premium_memberships",
                filter=entitled_q("premium_memberships__"),
            )
        )
        .filter(member_count__lt=F("max_premium_members"))
        .select_related("user")
        .order_by("user__first_name")
    )


def _free_coach_places(coaches):
    return sum(c.max_premium_members - c.member_count for c in coaches)


def _available_coaches():
    """The coaches a new (non-founder) Premium buyer may choose.

    Founders on the coach waitlist come first (Tom, 2026-11-30): while they
    wait, the free places they need are not offered to anyone else.
    """
    from .services.founder_premium import coach_places_reserved_for_founders

    coaches = list(_coaches_with_free_places())
    reserved = coach_places_reserved_for_founders()
    if reserved and _free_coach_places(coaches) <= reserved:
        return []
    return coaches


def _founder_coach_context(user, membership):
    """The Premium onboarding step for a founder: choose a coach or wait."""
    from .services.founder_premium import waitlist_position

    coaches = list(_coaches_with_free_places())
    position = waitlist_position(membership) or 1
    can_choose = position <= _free_coach_places(coaches)
    return {
        "founder_membership": membership,
        "founder_waitlist_position": position,
        "coaches": coaches if can_choose else [],
        "founder_waiting": not can_choose,
        **premium_pricing_context(user),
    }


def _leave_premium(request):
    """Where a Premium link leads in the iOS app: Events, without a word.

    The app neither sells nor mentions Premium (ios_app_utils.premium_hidden),
    so a link from an email or a notification lands on the app's start page.
    """
    return redirect("crush_lu:event_list")


def premium_overview(request):
    """Public presentation of Premium: coaching, workshops, Crush Connect.

    The landing spot for every "Go Premium" button while Premium is not on
    open sale (``PREMIUM_REDIRECTS_TO_BETA``). It used to be the Crush Connect
    teaser, which forwards an approved member straight into Connect and so
    never explained Premium at all.

    No price is printed here on purpose: the page states the offer, and the
    amount stays on /membership/ where it is read from the pricing settings.
    """
    if premium_hidden(request):
        return _leave_premium(request)
    return render(
        request,
        "crush_lu/premium/overview.html",
        premium_overview_context(request.user),
    )


def premium_overview_context(user):
    """Where ``user`` stands with Premium, for the page and the app."""
    from django.conf import settings as _settings

    from .models.crush_connect import CrushConnectWaitlist

    authenticated = user.is_authenticated
    profile = getattr(user, "crushprofile", None) if authenticated else None
    invite_only = getattr(_settings, "PREMIUM_REDIRECTS_TO_BETA", False)
    return {
        "is_premium": bool(profile and profile.has_active_premium),
        "pending_premium_state": pending_premium_state(user),
        "premium_recovery_case": open_recovery_case(user),
        "premium_purchase_blocked": authenticated
        and premium_recovery.blocks_new_charge(user),
        # Purchase is open to this visitor: Premium is on open sale, or they
        # are a hand-picked tester (the same predicate premium_choose_coach
        # uses, so the button never leads to a page that bounces back here).
        "can_choose_coach": authenticated
        and (not invite_only or is_selected_beta_tester(user)),
        "premium_invite_only": invite_only,
        # The interest list is the Crush Connect waitlist: it is the list staff
        # already pick Premium testers from (selected_as_tester).
        "on_interest_list": authenticated
        and CrushConnectWaitlist.objects.filter(user=user).exists(),
        "founders_campaign_link": _founders_campaign_link(user),
        # /coaching/ is only the "available in 2027" teaser while the offers
        # are switched off: no "See coaching" link to a page with nothing on it.
        "coaching_open": _coaching_open(user),
    }


def _coaching_open(user):
    from .views_crush_id import coaching_access

    return coaching_access(user) != "soon"


def _founders_campaign_link(user):
    """Point /premium/ at /founders/ while the campaign page is visible."""
    from .views_founders import visible_campaign

    return visible_campaign(user) is not None


@login_required
@require_POST
def premium_notify_me(request):
    """Put the member on the list that is told first when Premium opens."""
    from .models.crush_connect import CrushConnectWaitlist

    if premium_hidden(request):
        return _leave_premium(request)
    _entry, created = CrushConnectWaitlist.objects.get_or_create(user=request.user)
    if created:
        logger.info("User %s asked to be told when Premium opens", request.user.id)
    messages.success(
        request, _("You're on the list. We'll write to you as soon as Premium opens.")
    )
    return redirect("crush_lu:premium_overview")


@login_required
def premium_choose_coach(request):
    """Show the premium coach directory."""
    context = choose_coach_context(request)
    if not isinstance(context, dict):
        return context
    return render(request, "crush_lu/premium/choose_coach.html", context)


def choose_coach_context(request):
    """What the coach directory shows this member, for the page and the app, or
    the redirect of who has nothing to choose there."""
    from django.conf import settings as _settings

    if premium_hidden(request):
        return _leave_premium(request)

    from .services.founder_premium import waiting_for_coach

    founder = waiting_for_coach(request.user)
    if founder is not None:
        return _founder_coach_context(request.user, founder)

    pending = pending_premium_membership(request.user)

    # Crush Connect beta: funnel premium-seekers into the beta waitlist. This
    # runs before the profile gate because the waitlist is open to authenticated
    # users with no profile yet (a profile-less user can't have a pending request
    # anyway). Members with a pending request fall through so they can manage it.
    #
    # Hand-picked testers (``CrushConnectWaitlist.selected_as_tester``) are the
    # deliberate exception: the funnel stays on for everyone else, so selecting
    # someone in the admin is the ONLY way to open self-serve purchase during the
    # beta. The selected-tester flag also admits Connect Week; Premium itself
    # remains the human coach-pick entitlement.
    if (
        getattr(_settings, "PREMIUM_REDIRECTS_TO_BETA", False)
        and not pending
        and not is_selected_beta_tester(request.user)
    ):
        return redirect("crush_lu:premium_overview")

    try:
        profile = request.user.crushprofile
    except CrushProfile.DoesNotExist:
        messages.info(request, _("Create your profile first to go premium."))
        return redirect("crush_lu:dashboard")

    # Already premium — nothing to choose. Checks the membership, not
    # assigned_coach: a coach assigned without payment (backfill, attendance
    # auto-assign) must not lock the member out of actually buying Premium.
    if profile.has_active_premium:
        messages.info(request, _("You already have a personal coach."))
        return redirect("crush_lu:dashboard")

    # #925: with no current request, an open case blocks a fresh one
    # (premium_select_coach) -- show the notice, not "Choose" buttons that
    # can only bounce back here.
    recovery_case = None if pending else open_recovery_case(request.user)
    return {
        "coaches": _available_coaches(),
        "premium_recovery_case": recovery_case,
        # A staff-only case shows no notice but still blocks a fresh request
        # (premium_select_coach): offer no "Choose" buttons either.
        "fresh_request_blocked": not pending
        and premium_recovery.blocks_new_charge(request.user),
        "pending_membership": pending,
        # "manage" = the beta allowlist refuses this buyer at checkout (403), so
        # the template must not offer the pay button (same predicate as /membership/).
        "pending_premium_state": pending_premium_state(request.user),
        # The price shown must come from the same helpers the checkout charges
        # (views_payments.create_sumup_premium_checkout calls them too). The label
        # used to hard-code "€10.00 / month", so changing SUMUP_PREMIUM_MONTHLY_FEE
        # would have advertised one price and billed another.
        **premium_pricing_context(request.user),
    }


def _refuse_own_coach(request):
    """A coach who is also a member cannot be their own Premium coach.

    Only a Premium member's own coach may verify them, and nobody verifies
    themself: a coach who picked their own name could be verified by no one,
    while holding one of their own Premium places.
    """
    messages.error(request, _("You cannot choose yourself as your coach."))
    return redirect("crush_lu:premium_choose_coach")


@login_required
@require_POST
def premium_select_coach(request, coach_id):
    """Create a pending premium membership for the chosen coach."""
    from django.conf import settings as _settings

    if premium_hidden(request):
        return _leave_premium(request)

    # Crush Connect beta: while the funnel is on, don't let a member start a
    # *fresh* premium request (stale directory form or a direct POST). Members
    # who already have a pending request may still change their chosen coach.
    # Runs before the profile gate, mirroring premium_choose_coach.
    # Selected testers are exempt, mirroring premium_choose_coach — this POST is
    # the step that mints the pending membership, which is the capability token
    # create_sumup_premium_checkout requires, so the allowlist must hold here too
    # or a selected tester could see the directory and still not buy.
    from .services.founder_premium import (
        choose_founder_coach,
        waiting_for_coach,
        waitlist_position,
    )

    founder = waiting_for_coach(request.user)
    if founder is not None:
        # Founders' campaign: Premium is already paid for; this step only
        # gives the founder their coach, first contributor first.
        coach = get_object_or_404(CrushCoach, id=coach_id)
        if coach.user_id == request.user.id:
            return _refuse_own_coach(request)
        free = _free_coach_places(list(_coaches_with_free_places()))
        if (waitlist_position(founder) or 1) > free or not coach.can_accept_premium():
            messages.error(
                request,
                _("Sorry, this coach is no longer available. Please choose another."),
            )
            return redirect("crush_lu:premium_choose_coach")
        try:
            choose_founder_coach(request.user, coach)
        except (ValueError, CrushProfile.DoesNotExist):
            messages.error(
                request,
                _("Sorry, this coach is no longer available. Please choose another."),
            )
            return redirect("crush_lu:premium_choose_coach")
        messages.success(
            request,
            _("%(coach)s is now your personal coach. Welcome to Premium!")
            % {"coach": coach.user.first_name or _("your coach")},
        )
        return redirect("crush_lu:dashboard")

    has_pending = PremiumMembership.objects.filter(
        user=request.user, status="pending"
    ).exists()
    if (
        getattr(_settings, "PREMIUM_REDIRECTS_TO_BETA", False)
        and not has_pending
        and not is_selected_beta_tester(request.user)
    ):
        return redirect("crush_lu:premium_overview")

    try:
        profile = request.user.crushprofile
    except CrushProfile.DoesNotExist:
        messages.info(request, _("Create your profile first to go premium."))
        return redirect("crush_lu:dashboard")

    if profile.has_active_premium:
        messages.info(request, _("You already have a personal coach."))
        return redirect("crush_lu:dashboard")

    if not has_pending and premium_recovery.blocks_new_charge(request.user):
        # #925: an unresolved captured payment must be settled by staff before
        # a fresh request (and a second charge) can start -- the same rule the
        # checkout refuses on, staff-only cases of a known member included.
        messages.info(
            request,
            _("We have already received a payment for your Premium request."),
        )
        return redirect("crush_lu:premium_choose_coach")

    coach = get_object_or_404(CrushCoach, id=coach_id)
    if coach.user_id == request.user.id:
        return _refuse_own_coach(request)
    if not coach.can_accept_premium():
        messages.error(
            request,
            _("Sorry, this coach is no longer available. Please choose another."),
        )
        return redirect("crush_lu:premium_choose_coach")

    # One open request at a time — reuse any existing pending row.
    membership, created = PremiumMembership.objects.get_or_create(
        user=request.user,
        status="pending",
        defaults={"coach": coach},
    )
    if not created and membership.coach_id != coach.id:
        membership.coach = coach
        membership.save(update_fields=["coach"])

    logger.info(
        "Premium membership %s (pending) for user %s with coach %s",
        membership.id,
        request.user_id if hasattr(request, "user_id") else request.user.id,
        coach.id,
    )
    messages.success(
        request,
        _(
            "Great choice! We've reserved %(coach)s for you. We'll be in touch to "
            "complete your premium membership."
        )
        % {"coach": coach.user.first_name or _("your coach")},
    )
    return redirect("crush_lu:dashboard")


@login_required
@require_POST
def premium_cancel_membership(request):
    """Cancel a pending premium membership so the member can re-choose."""
    membership = (
        PremiumMembership.objects.filter(user=request.user, status="pending")
        .select_related("coach__user")
        .first()
    )
    outcome = membership and _cancel_premium_request(membership, request.user)
    if outcome in ("captured", "open"):
        # #925: cancelling would hide the recovery case (or a capture still in
        # flight) and reopen checkout for a new request, i.e. a second charge.
        messages.info(
            request,
            (
                _("We have already received a payment for your Premium request.")
                if outcome == "captured"
                else _(
                    "Your earlier card checkout could not be closed. "
                    "Please wait and try again."
                )
            ),
        )
        return redirect("crush_lu:premium_choose_coach")
    if outcome == "cancelled":
        logger.info(
            "Premium membership %s cancelled by user %s",
            membership.id,
            request.user.id,
        )
        messages.success(
            request,
            _("Your premium request has been cancelled. You can choose again anytime."),
        )
    else:
        messages.info(request, _("You have no pending premium request to cancel."))
    return redirect("crush_lu:premium_choose_coach")


@login_required
@require_POST
def premium_cancel_renewal(request):
    """Stop renewing: Premium stays until the end of the paid month."""
    from .services import premium_billing

    membership = active_premium_membership(request.user)
    if membership and premium_billing.schedule_cancellation(membership):
        logger.info(
            "Premium membership %s set to end at its period end by user %s",
            membership.id,
            request.user.id,
        )
        messages.success(
            request,
            _(
                "Your Premium will not renew. You keep it, and your coach, "
                "until %(date)s."
            )
            % {
                "date": date_format(
                    timezone.localtime(membership.current_period_end), "DATE_FORMAT"
                )
            },
        )
    else:
        messages.info(request, _("There is no Premium renewal to cancel."))
    return redirect("crush_lu:membership")


@login_required
@require_POST
def premium_resume_renewal(request):
    """Undo a cancellation before the paid month ends."""
    from .services import premium_billing

    membership = active_premium_membership(request.user)
    if membership and premium_billing.resume(membership):
        logger.info(
            "Premium membership %s renewal resumed by user %s",
            membership.id,
            request.user.id,
        )
        messages.success(request, _("Your Premium will renew as before."))
    else:
        messages.info(request, _("There is no cancelled Premium to resume."))
    return redirect("crush_lu:membership")
