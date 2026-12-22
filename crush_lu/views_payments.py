import json
import logging
import time
from datetime import timedelta
import uuid
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from functools import partial

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.core.cache import cache
from django.db import transaction
from django.db.models import Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import override
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from crush_lu.connect_phase import is_selected_beta_tester
from crush_lu.models.events import (
    SEAT_HOLDING_STATUSES,
    EventRegistration,
    MeetupEvent,
)
from crush_lu.models.payments import EventCheckoutCreationClaim, PaymentTransaction
from crush_lu.models.founders import FounderContribution
from crush_lu.models.premium_recovery import PremiumPaymentRecoveryCase
from crush_lu.models.booking_cases import BookingCase
from crush_lu.models.profiles import CrushProfile, PremiumMembership
from crush_lu.services.event_payments import (
    mollie_event_payments_active,
    mollie_premium_active,
    online_payments_paused,
    registration_is_payable,
    sumup_payments_paused,
)
from crush_lu.services import premium_recovery
from crush_lu.services.credits import (
    cancellation_policy,
    credit_registration_for_cancelled_event,
    credit_registration_for_unavailable_curated_group,
    credit_transaction_reference,
    issue_credit,
    issue_cancellation_credits,
    payment_amount_cents,
    redeem_for_registration,
    settle_pending_resale_credit,
)
from crush_lu.services.sumup import (
    CLOSED_CHECKOUT_STATUSES,
    SumUpClient,
    SumUpConfigurationError,
    SumUpError,
)
from crush_lu.utils.i18n import get_onscreen_language
from crush_lu.views_ticket import _generate_checkin_token

logger = logging.getLogger(__name__)

# How long one checkout's status may be served from our own row before a
# browser-driven path is allowed to hit SumUp about it again.
SUMUP_SYNC_THROTTLE_SECONDS = 3

# Bounds on a voluntary support donation. The floor keeps the card fee from
# eating the whole contribution; the ceiling is a typo guard, not a policy on
# generosity — the error points anyone genuinely wanting to give more at us.
DONATION_MIN_EUR = Decimal("2.00")
DONATION_MAX_EUR = Decimal("500.00")

# How long one member must wait between opening donation checkouts. Long enough
# that a stuck button or a script cannot mint provider resources in a loop,
# short enough that someone who genuinely mistyped an amount just retries.
DONATION_CREATE_COOLDOWN_SECONDS = 10


def _online_payments_paused_response():
    """The 503 every card checkout answers with while payments are paused.

    Refused before ``SumUpClient`` is built, so a revoked key or a provider
    that forbids new checkouts never turns into a 500 for the member.
    """
    return JsonResponse(
        {
            "error": _(
                "Online card payments are paused for now. For events, "
                "please pay at the door."
            ),
            "payments_paused": True,
        },
        status=503,
    )


def _native_commerce_suppressed(request):
    """Is this a native-app session that may not take payment?

    Mirrors ``crush_user_context``'s ``suppress_native_commerce`` exactly -- the
    template gate and the endpoint must not be able to disagree about whether a
    surface is purchasable.
    """
    from crush_lu.ios_app_utils import (
        is_android_native_request,
        is_ios_native_request,
    )

    if is_ios_native_request(request):
        return not getattr(settings, "IOS_NATIVE_COMMERCE_ENABLED", False)
    if is_android_native_request(request):
        return not getattr(settings, "ANDROID_NATIVE_COMMERCE_ENABLED", False)
    return False


def _may_ask_sumup(scope, checkout_id):
    """Claim the right to make one provider call for this checkout, or don't.

    ``cache.add`` is the atomic form and the reason this is a function rather
    than an inline get-then-set: two requests landing in the same tick — two
    tabs, a fast retry — can both pass a ``cache.get`` check before either
    ``set`` lands, and then both call SumUp. ``add`` is a single operation, so
    exactly one of them wins.

    Scoped per caller on purpose. The widget's poll and its failure report ask
    SumUp the same question, but they are not the same kind of caller: the poll
    runs on a 3s loop, and sharing one key with it would let that loop routinely
    swallow the single sync a genuine failure report needs. Separate scopes cap
    each independently, which is what the bound is actually for.

    Fails OPEN when the cache itself is unavailable. Production configures
    django-redis with IGNORE_EXCEPTIONS, so a Redis outage makes ``cache.add``
    return None rather than raise — and None is falsy, which would have turned
    "we lost the rate limiter" into "refuse every provider read". A member who
    had just completed 3DS would then sit on the polling screen for the whole
    five-minute window while SumUp had the payment marked paid all along. The
    throttle protects a quota; the read it gates is how someone gets their seat.
    Losing the first must not cost the second.

    Returns True at most once per SUMUP_SYNC_THROTTLE_SECONDS per scope, and
    True whenever the cache cannot answer.
    """
    claimed = cache.add(
        f"sumup-{scope}:{checkout_id}", True, timeout=SUMUP_SYNC_THROTTLE_SECONDS
    )
    # None means the backend swallowed an error; False means the key was
    # genuinely already there. Only the second is a real "no".
    return True if claimed is None else claimed


def _lock_event_checkout_state(registration_id, event_id):
    """Lock one checkout's database scope in the global payment-first order."""

    payments = list(
        PaymentTransaction.objects.select_for_update()
        .filter(
            event_registration_id=registration_id,
            purpose=PaymentTransaction.Purpose.EVENT_REGISTRATION,
        )
        .order_by("pk")
    )
    payment_ids = {payment.pk for payment in payments}
    event = MeetupEvent.objects.select_for_update().get(pk=event_id)

    from crush_lu.services.curated_group_workflow import (
        lock_event_group_payment_state,
        requires_curated_group_certification,
    )

    if requires_curated_group_certification(event):
        event, _groups = lock_event_group_payment_state(event.pk)
    registration = (
        EventRegistration.objects.select_for_update()
        .select_related("event", "user")
        .get(pk=registration_id)
    )
    # A competing creator can have committed a payment while this transaction
    # waited for the event.  Do not lock that late row after the event (which
    # would invert the callback order); ask the caller to release and retry the
    # payment-first acquisition instead.
    current_ids = set(
        PaymentTransaction.objects.filter(
            event_registration_id=registration_id,
            purpose=PaymentTransaction.Purpose.EVENT_REGISTRATION,
        ).values_list("pk", flat=True)
    )
    return payments, event, registration, bool(current_ids - payment_ids)


def _event_checkout_validation_error(
    registration, event, *, acting_user, payment_method
):
    """Return a member-facing response when a freshly locked seat is not payable."""

    from crush_lu.models.profiles import UserDataConsent

    if UserDataConsent.objects.filter(
        user_id=registration.user_id,
        crushlu_banned=True,
    ).exists():
        return JsonResponse(
            {"error": _("This registration is no longer available.")},
            status=409,
        )

    if registration.user_id != acting_user.pk and (
        not acting_user.is_staff or payment_method == "credit"
    ):
        return JsonResponse(
            {"error": _("Unauthorized access to this registration.")}, status=403
        )
    if registration.payment_confirmed:
        return JsonResponse(
            {"error": _("This registration is already paid.")}, status=400
        )
    # These two checks are registration_is_payable() (services/event_payments.py)
    # spelled out so each branch keeps its own error message; every other
    # surface that offers or narrates a payment calls that shared helper
    # instead of re-deriving this allowlist (UX Wave 3 · WP8 follow-up).
    if registration.status not in ("pending", "confirmed"):
        return JsonResponse(
            {"error": _("This registration cannot be paid for in its current state.")},
            status=400,
        )
    if event.is_cancelled:
        return JsonResponse({"error": _("This event has been cancelled.")}, status=400)
    if event.registration_fee <= Decimal("0.00"):
        return JsonResponse(
            {"error": _("This event does not require payment.")}, status=400
        )

    from crush_lu.services.curated_group_workflow import (
        registration_has_certified_payable_group,
    )

    if not registration_has_certified_payable_group(registration, event=event):
        logger.warning(
            "Refused checkout for curated registration %s without a current "
            "certified payable group.",
            registration.pk,
        )
        return JsonResponse(
            {"error": _("This registration cannot be paid for in its current state.")},
            status=400,
        )
    return None


def _release_event_checkout_claim(_registration_id, token):
    # Token is globally unique and survives registration SET_NULL on erasure.
    EventCheckoutCreationClaim.objects.filter(
        token=token,
        state=EventCheckoutCreationClaim.State.ACTIVE,
    ).delete()


def _sumup_checkout_creation_was_definitively_rejected(error):
    """Return whether SumUp proved that the checkout POST was rejected.

    ``SumUpClient`` preserves the underlying ``requests`` exception as the
    cause of ``SumUpError``. Explicit validation/auth/content rejections prove
    that no checkout was created. Transport errors, 5xx responses, request
    timeouts and conflicts remain outcome-ambiguous: a duplicate-reference
    conflict can itself be evidence that an earlier POST created a checkout.
    """

    if isinstance(error, SumUpConfigurationError):
        return True
    response = getattr(error.__cause__, "response", None)
    status_code = getattr(response, "status_code", None)
    return status_code in {400, 401, 403, 404, 405, 415, 422, 429}


def _publish_event_checkout_provider_id(token, checkout_id):
    """Bind the remote ID or return the durable state that refused it."""

    with transaction.atomic():
        claim = (
            EventCheckoutCreationClaim.objects.select_for_update()
            .filter(token=token)
            .first()
        )
        if claim is None:
            return None
        if claim.state != EventCheckoutCreationClaim.State.ACTIVE:
            return claim.state
        claim.provider_checkout_id = checkout_id
        claim.save(update_fields=["provider_checkout_id"])
        return EventCheckoutCreationClaim.State.ACTIVE


def _discard_compensated_retiring_event_claim(token):
    """Finish a cleanup lease after this worker proved its checkout closed."""

    with transaction.atomic():
        claim = (
            EventCheckoutCreationClaim.objects.select_for_update()
            .filter(token=token)
            .first()
        )
        if (
            claim is not None
            and claim.state == EventCheckoutCreationClaim.State.RETIRING
            and not claim.provider_checkout_id
        ):
            claim.delete()


@login_required
@require_POST
def create_sumup_event_checkout(request, registration_id):
    """Create a fresh event checkout without locking a roster over network I/O.

    Three short database phases surround the SumUp calls.  A durable one-row
    claim serializes the first-checkout case (where there is no payment row to
    lock yet), while every phase that combines state follows the same order as
    the callback: payments -> event -> registrations/group state -> claim.
    """

    initial = get_object_or_404(EventRegistration, pk=registration_id)
    try:
        payload = (
            json.loads(request.body or b"{}")
            if request.content_type == "application/json"
            else {}
        )
    except (TypeError, ValueError):
        return JsonResponse({"error": _("Invalid payment request.")}, status=400)
    payment_method = payload.get("payment_method", "card")
    if payment_method not in {"card", "credit"}:
        return JsonResponse({"error": _("Invalid payment method.")}, status=400)
    if payment_method == "card" and online_payments_paused():
        return _online_payments_paused_response()
    if payment_method == "card" and mollie_event_payments_active():
        # Mollie is the event provider: same URL and JSON contract, so the
        # member-facing button is unchanged (its ``widget_url`` is Mollie's page).
        from crush_lu.views_mollie import open_mollie_event_checkout

        return open_mollie_event_checkout(request, registration_id)

    claim_state = None
    for _attempt in range(3):
        with transaction.atomic():
            try:
                payments, event, registration, scope_changed = (
                    _lock_event_checkout_state(initial.pk, initial.event_id)
                )
            except (EventRegistration.DoesNotExist, MeetupEvent.DoesNotExist):
                return JsonResponse(
                    {"error": _("This registration is no longer available.")},
                    status=409,
                )
            if scope_changed:
                continue
            error = _event_checkout_validation_error(
                registration,
                event,
                acting_user=request.user,
                payment_method=payment_method,
            )
            if error is not None:
                return error

            claim = (
                EventCheckoutCreationClaim.objects.select_for_update()
                .filter(registration_id=registration.pk)
                .first()
            )
            if claim is not None:
                # Age does not prove that the remote POST failed. A timeout or
                # stopped worker may have created a live checkout whose ID was
                # never stored, so request traffic never takes over a claim.
                # The provider-safe cleanup command owns stale retirement.
                return JsonResponse(
                    {
                        "error": _(
                            "A payment checkout is already being prepared. "
                            "Please wait and try again."
                        )
                    },
                    status=409,
                )

            # A Mollie row written before Mollie answered has no payment id to
            # cancel yet, and its creator will publish a payable checkout once
            # it does. Switching the seat now would leave that checkout live.
            if any(
                payment.provider == PaymentTransaction.Provider.MOLLIE
                and payment.status == PaymentTransaction.Status.PENDING
                and not payment.mollie_payment_id
                and timezone.now() - payment.created_at < timedelta(seconds=120)
                for payment in payments
            ):
                return JsonResponse(
                    {
                        "error": _(
                            "A payment checkout is already being prepared. "
                            "Please wait and try again."
                        )
                    },
                    status=409,
                )

            checkout_ref = f"CRUSH-EVT-{registration.pk}-{uuid.uuid4().hex[:10]}"
            claim = EventCheckoutCreationClaim.objects.create(
                registration=registration,
                registration_id_snapshot=registration.pk,
                event_id_snapshot=event.pk,
                transaction_reference=checkout_ref,
                payment_method=payment_method,
            )
            superseded = tuple(
                (
                    payment.pk,
                    payment.sumup_checkout_id,
                )
                for payment in payments
                if payment.status == PaymentTransaction.Status.PENDING
                and payment.sumup_checkout_id
            )
            superseded_mollie = tuple(
                (payment.pk, payment.mollie_payment_id)
                for payment in payments
                if payment.provider == PaymentTransaction.Provider.MOLLIE
                and payment.status == PaymentTransaction.Status.PENDING
                and payment.mollie_payment_id
            )
            claim_state = {
                "superseded_mollie": superseded_mollie,
                "token": claim.token,
                "checkout_ref": checkout_ref,
                "registration_id": registration.pk,
                "event_id": event.pk,
                "amount": event.registration_fee,
                "title": event.title,
                "superseded": superseded,
            }
        break

    if claim_state is None:
        return JsonResponse(
            {
                "error": _(
                    "A payment checkout is already being prepared. "
                    "Please wait and try again."
                )
            },
            status=409,
        )

    # Crush Credit with no earlier card checkout needs no provider at all, so
    # the client is only built when SumUp has work to do. That keeps credit
    # payable while online payments are paused, even without an API key.
    client = (
        SumUpClient() if payment_method == "card" or claim_state["superseded"] else None
    )
    deactivated = {
        payment_id: client.deactivate_checkout(checkout_id)
        for payment_id, checkout_id in claim_state["superseded"]
    }

    # A still-open Mollie checkout must be closed too, or the seat could be paid
    # twice (credit here, card there). Unproven closure refuses the switch.
    mollie_closed = {}
    if claim_state["superseded_mollie"]:
        from crush_lu.services.mollie import MollieClient, MollieError

        try:
            mollie_client = MollieClient()
        except MollieError:
            mollie_client = None
        mollie_closed = {
            payment_id: bool(mollie_client and mollie_client.ensure_not_payable(mid))
            for payment_id, mid in claim_state["superseded_mollie"]
        }

    # Publish provider deactivations under the payment rows, then the event and
    # claim.  No network request runs in this transaction.
    supersede_failed = False
    with transaction.atomic():
        old_rows = {
            row.pk: row
            for row in PaymentTransaction.objects.select_for_update()
            .filter(pk__in=[*deactivated, *mollie_closed])
            .order_by("pk")
        }
        for payment_id, closed in mollie_closed.items():
            row = old_rows.get(payment_id)
            if (
                row is None
                or row.status == PaymentTransaction.Status.PAID
                or not closed
            ):
                supersede_failed = True
            elif row.status == PaymentTransaction.Status.PENDING:
                row.status = PaymentTransaction.Status.CANCELLED
                row.failure_reason = (
                    "Superseded by a newer checkout - cancelled at Mollie before "
                    "any payment was taken."
                )
                row.save(update_fields=["status", "failure_reason", "updated_at"])
        MeetupEvent.objects.select_for_update().get(pk=claim_state["event_id"])
        EventRegistration.objects.select_for_update().get(
            pk=claim_state["registration_id"]
        )
        claim = (
            EventCheckoutCreationClaim.objects.select_for_update()
            .filter(
                registration_id=claim_state["registration_id"],
                token=claim_state["token"],
            )
            .first()
        )
        if claim is None:
            supersede_failed = True
        for payment_id, accepted in deactivated.items():
            row = old_rows.get(payment_id)
            if row is None or row.status == PaymentTransaction.Status.PAID:
                supersede_failed = True
                continue
            if not accepted and row.status == PaymentTransaction.Status.PENDING:
                supersede_failed = True
                continue
            if accepted and row.status == PaymentTransaction.Status.PENDING:
                row.status = PaymentTransaction.Status.CANCELLED
                row.failure_reason = (
                    "Superseded by a newer checkout — the member re-opened the "
                    "payment page, so this one was deactivated at SumUp before "
                    "any card was charged."
                )
                row.save(update_fields=["status", "failure_reason", "updated_at"])
        if supersede_failed and claim is not None:
            claim.delete()

    if supersede_failed:
        logger.warning(
            "Could not safely supersede every checkout for registration %s",
            claim_state["registration_id"],
        )
        return JsonResponse(
            {
                "error": _(
                    "Your earlier card checkout could not be closed. "
                    "Please wait and try again."
                )
            },
            status=409,
        )

    checkout_data = None
    checkout_id = None
    if payment_method == "card":
        return_url = request.build_absolute_uri(
            f"/payments/sumup/return/?ref={claim_state['checkout_ref']}"
        )
        try:
            checkout_data = client.create_checkout(
                amount=float(claim_state["amount"]),
                currency="EUR",
                checkout_reference=claim_state["checkout_ref"],
                description=f"Crush.lu Event: {claim_state['title'][:50]}",
                return_url=return_url,
            )
        except SumUpError as exc:
            # A provider-side rejection proves that no checkout was created,
            # so the member may retry after the request/configuration is fixed.
            # Ambiguous transport/server failures keep the durable reference:
            # SumUp may have accepted the POST before the failure surfaced.
            if _sumup_checkout_creation_was_definitively_rejected(exc):
                _release_event_checkout_claim(
                    claim_state["registration_id"], claim_state["token"]
                )
            logger.error("Failed to create SumUp event checkout: %s", exc)
            return JsonResponse(
                {
                    "error": _(
                        "Unable to initiate payment at the moment. Please try again later."
                    )
                },
                status=500,
            )
        checkout_id = checkout_data.get("id")
        if not checkout_id:
            return JsonResponse(
                {"error": _("SumUp did not return a valid checkout ID.")}, status=500
            )
        published_state = _publish_event_checkout_provider_id(
            claim_state["token"], checkout_id
        )
        if published_state != EventCheckoutCreationClaim.State.ACTIVE:
            if published_state == EventCheckoutCreationClaim.State.RETIRED:
                return JsonResponse(
                    {"error": _("Payment state changed. Please try again.")},
                    status=409,
                )
            if client.deactivate_checkout(checkout_id):
                _discard_compensated_retiring_event_claim(claim_state["token"])
            else:
                with transaction.atomic():
                    claim = (
                        EventCheckoutCreationClaim.objects.select_for_update()
                        .filter(token=claim_state["token"])
                        .first()
                    )
                    if (
                        claim is not None
                        and claim.state != EventCheckoutCreationClaim.State.RETIRED
                    ):
                        claim.provider_checkout_id = checkout_id
                        claim.state = EventCheckoutCreationClaim.State.ACTIVE
                        claim.save(update_fields=["provider_checkout_id", "state"])
            return JsonResponse(
                {"error": _("Payment state changed. Please try again.")},
                status=409,
            )

    credit_tx = None
    hidden_card_tx = None
    final_error = None
    for _attempt in range(3):
        with transaction.atomic():
            try:
                payments, event, registration, scope_changed = (
                    _lock_event_checkout_state(
                        claim_state["registration_id"], claim_state["event_id"]
                    )
                )
            except (EventRegistration.DoesNotExist, MeetupEvent.DoesNotExist):
                final_error = JsonResponse(
                    {
                        "error": _(
                            "The registration changed while payment was being "
                            "prepared. Please try again."
                        )
                    },
                    status=409,
                )
                break
            if scope_changed:
                continue
            claim_record = (
                EventCheckoutCreationClaim.objects.select_for_update()
                .filter(
                    registration_id=registration.pk,
                    token=claim_state["token"],
                )
                .first()
            )
            retired_by_deletion = bool(
                claim_record is not None
                and claim_record.state == EventCheckoutCreationClaim.State.RETIRED
            )
            claim = (
                claim_record
                if claim_record is not None
                and claim_record.state == EventCheckoutCreationClaim.State.ACTIVE
                else None
            )
            if retired_by_deletion:
                final_error = JsonResponse(
                    {"error": _("Payment state changed. Please try again.")},
                    status=409,
                )
            elif claim is None:
                final_error = JsonResponse(
                    {
                        "error": _(
                            "The registration changed while payment was being "
                            "prepared. Please try again."
                        )
                    },
                    status=409,
                )
            else:
                final_error = _event_checkout_validation_error(
                    registration,
                    event,
                    acting_user=request.user,
                    payment_method=payment_method,
                )
                if (
                    final_error is None
                    and event.registration_fee != claim_state["amount"]
                ):
                    final_error = JsonResponse(
                        {
                            "error": _(
                                "The event price changed while payment was being "
                                "prepared. Please try again."
                            )
                        },
                        status=409,
                    )

            if payment_method == "card" and not retired_by_deletion:
                # Persist every provider checkout, including one that failed
                # final revalidation, so a rare failed deactivation still has
                # a webhook/reconciliation target and the automatic remedy.
                hidden_card_tx = PaymentTransaction.objects.create(
                    transaction_reference=claim_state["checkout_ref"],
                    provider=PaymentTransaction.Provider.SUMUP,
                    sumup_checkout_id=checkout_id,
                    amount=claim_state["amount"],
                    currency="EUR",
                    status=PaymentTransaction.Status.PENDING,
                    purpose=PaymentTransaction.Purpose.EVENT_REGISTRATION,
                    user=request.user,
                    event_registration=registration,
                    raw_response=checkout_data,
                )
            elif final_error is None:
                credit_tx = _pay_registration_with_credit(
                    registration, claim_state["amount"]
                )
                if credit_tx is None:
                    final_error = JsonResponse(
                        {
                            "error": _(
                                "Your Crush Credit balance does not cover this event."
                            )
                        },
                        status=400,
                    )
            if claim is not None:
                claim.delete()
        break

    if payment_method == "credit":
        if credit_tx is None:
            _release_event_checkout_claim(
                claim_state["registration_id"], claim_state["token"]
            )
            return final_error or JsonResponse(
                {"error": _("Payment state changed. Please try again.")}, status=409
            )
        destination = reverse(
            "crush_lu:event_detail", kwargs={"event_id": claim_state["event_id"]}
        )
        return JsonResponse(
            {
                "success": True,
                "paid_with_credit": True,
                "amount": float(claim_state["amount"]),
                "currency": "EUR",
                "transaction_reference": credit_tx.transaction_reference,
                "redirect_url": destination,
                "widget_url": destination,
            }
        )

    if hidden_card_tx is None:
        # The checkout exists at SumUp but could not be published locally.
        # Try to close it and report a retryable state; it was never exposed.
        if client.deactivate_checkout(checkout_id):
            _release_event_checkout_claim(
                claim_state["registration_id"], claim_state["token"]
            )
        return final_error or JsonResponse(
            {"error": _("Payment state changed. Please try again.")}, status=409
        )

    if final_error is not None:
        if client.deactivate_checkout(checkout_id):
            with transaction.atomic():
                hidden = PaymentTransaction.objects.select_for_update().get(
                    pk=hidden_card_tx.pk
                )
                if hidden.status == PaymentTransaction.Status.PENDING:
                    hidden.status = PaymentTransaction.Status.CANCELLED
                    hidden.failure_reason = (
                        "Checkout creation lost final eligibility revalidation; "
                        "the unexposed SumUp checkout was deactivated."
                    )
                    hidden.save(
                        update_fields=["status", "failure_reason", "updated_at"]
                    )
        return final_error

    return JsonResponse(
        {
            "success": True,
            "checkout_id": checkout_id,
            "checkout_reference": claim_state["checkout_ref"],
            "amount": float(claim_state["amount"]),
            "currency": "EUR",
            "widget_url": f"/payments/sumup/widget/{checkout_id}/",
        }
    )


_PREMIUM_CHECKOUT_RETIRED_REASON = (
    "Retired while settling this membership's checkouts — deactivated at SumUp "
    "before any card was charged, so at most one checkout stays payable."
)
_PREMIUM_CHECKOUT_ABANDONED_REASON = (
    "Retired because the membership stopped being pending — deactivated at "
    "SumUp before any card was charged."
)
# Old rows closed per click; the rest wait for the next click (#925 D6). The
# time budget keeps a slow SumUp (10 s timeouts) well under gunicorn's 120 s.
_PREMIUM_CHECKOUT_RETIRE_LIMIT = 10
_PREMIUM_CHECKOUT_RETIRE_BUDGET_SECONDS = 30
_monotonic = time.monotonic  # patched by tests
_SUMUP_PAID_STATUSES = frozenset({"PAID", "SUCCESSFUL"})


def _sumup_status(remote):
    return (remote.get("status") or "").upper()


def _lock_member_and_check_blocked(user_id):
    """Lock the member's User row, then re-ask premium_recovery's rule. A case
    insert locks the same row first (premium_recovery.open_case), so one of
    the two waits for the other."""
    from django.contrib.auth import get_user_model

    member = get_user_model().objects.select_for_update().get(pk=user_id)
    return premium_recovery.blocks_new_charge(member)


def _premium_payment_received_response():
    return JsonResponse(
        {
            "error": _(
                "We have already received a payment for this membership. "
                "Please contact support@crush.lu so we can finish setting "
                "it up."
            )
        },
        status=409,
    )


def _premium_checkout_retry_response(membership):
    logger.warning(
        "Could not close every earlier checkout for premium membership %s",
        membership.id,
    )
    return JsonResponse(
        {
            "error": _(
                "Your earlier card checkout could not be closed. "
                "Please wait and try again."
            )
        },
        status=409,
    )


def _reusable_premium_checkout(row, remote, *, amount, customer_id, description):
    """True when ``row`` can be handed out again instead of opening another.

    Only a checkout SumUp still reports as PENDING, for the price, customer and
    coach description this request would use, qualifies: a stale price,
    another opener's tokenised customer or a receipt naming the previous coach
    must be retired, not reused.
    """
    try:
        remote_amount = Decimal(str(remote.get("amount")))
    except (ArithmeticError, TypeError, ValueError):
        return False
    return (
        _sumup_status(remote) == "PENDING"
        and remote_amount == amount
        and remote.get("description") == description
        and (remote.get("currency") or "").upper() == "EUR"
        and row.amount == amount
        and row.currency == "EUR"
        and row.sumup_customer_id == customer_id
    )


def _sumup_checkout_gone(error):
    """True when SumUp answered 404/410: the checkout no longer exists, so it
    is as unpayable as a closed one (same rule as ``deactivate_checkout``)."""
    response = getattr(error.__cause__, "response", None)
    return getattr(response, "status_code", None) in {404, 410}


def _close_premium_checkout(client, checkout_id, paid_payload=None):
    """``"closed"``, ``"paid"`` or ``"open"`` for one checkout at SumUp.

    Same proof as ``ensure_checkout_not_payable`` (a DELETE, else one read),
    but that single read also tells a captured checkout apart; on ``"paid"``
    that read is copied into ``paid_payload`` so the caller can record the
    capture without a second read. Any SumUpError (including a missing API
    key) counts as ``"open"`` so the caller answers with its JSON refusal
    instead of a 500.
    """
    try:
        if client.deactivate_checkout(checkout_id):
            return "closed"
        remote = client.get_checkout(checkout_id)
    except SumUpError:
        return "open"
    status = _sumup_status(remote)
    if status in _SUMUP_PAID_STATUSES:
        if paid_payload is not None:
            paid_payload.update(remote)
        return "paid"
    return "closed" if status in CLOSED_CHECKOUT_STATUSES else "open"


def _settle_pending_premium_checkouts(
    client,
    membership,
    *,
    amount=None,
    customer_id=None,
    description=None,
    captured=False,
    paid_payloads=None,
    only_ids=None,
):
    """Reuse or retire this membership's PENDING checkouts (#925 D6).

    Network phase, no lock held. Every click used to insert another payable
    checkout, so a member who opened the page twice could be charged twice.
    The newest one is reused when SumUp still reports it payable on the same
    terms (read-only ``get_checkout``); every other one is closed with
    _close_premium_checkout, which never reports a captured checkout as
    closed. Returns ``(state, reuse_row, retired_ids, known_ids)`` where
    ``state`` is ``"ok"``, ``"paid"`` (SumUp captured one -- leave it to
    _apply_paid_checkout / reconciliation, but still close the others) or
    ``"open"`` (one could not be proven closed, the newest one's state is
    unknown, or the per-click count or time budget ran out). A capture never
    excuses an unproven close: that stays ``"open"`` so the next click retries.
    ``captured=True`` (a PAID row is already recorded) closes every PENDING
    checkout, the newest included, and reuses none.
    """
    pending = list(
        PaymentTransaction.objects.filter(
            premium_membership=membership,
            status=PaymentTransaction.Status.PENDING,
        ).order_by("-created_at", "-pk")
    )
    if only_ids is not None:
        # A caller's snapshot: rows published after it are not this call's.
        pending = [row for row in pending if row.pk in only_ids]
    known_ids = {row.pk for row in pending}
    reuse_row, retired_ids, paid = None, set(), captured
    deadline = _monotonic() + _PREMIUM_CHECKOUT_RETIRE_BUDGET_SECONDS
    for index, row in enumerate(r for r in pending if r.sumup_checkout_id):
        if index == 0 and not captured:
            try:
                remote = client.get_checkout(row.sumup_checkout_id)
            except SumUpError as exc:
                if _sumup_checkout_gone(exc):
                    retired_ids.add(row.pk)
                    continue
                # Possibly live (mid-3DS in another tab): never close it blind.
                return "open", None, retired_ids, known_ids
            if _sumup_status(remote) in _SUMUP_PAID_STATUSES:
                paid = True
                if paid_payloads is not None:
                    paid_payloads[row.pk] = remote
                continue
            if _reusable_premium_checkout(
                row,
                remote,
                amount=amount,
                customer_id=customer_id,
                description=description,
            ):
                reuse_row = row
                continue
        if (
            len(retired_ids) >= _PREMIUM_CHECKOUT_RETIRE_LIMIT
            or _monotonic() > deadline
        ):
            return "open", None, retired_ids, known_ids
        payload = {}
        outcome = _close_premium_checkout(client, row.sumup_checkout_id, payload)
        if outcome == "paid":
            paid = True
            if paid_payloads is not None:
                paid_payloads[row.pk] = payload
        elif outcome != "closed":
            return "open", None, retired_ids, known_ids
        else:
            retired_ids.add(row.pk)
    if paid:
        # A capture exists: the kept newest checkout must not take a second one.
        if reuse_row is not None:
            payload = {}
            outcome = _close_premium_checkout(
                client, reuse_row.sumup_checkout_id, payload
            )
            if outcome == "paid" and paid_payloads is not None:
                paid_payloads[reuse_row.pk] = payload
            if outcome == "open":
                return "open", None, retired_ids, known_ids
            if outcome == "closed":
                retired_ids.add(reuse_row.pk)
        return "paid", None, retired_ids, known_ids
    return "ok", reuse_row, retired_ids, known_ids


def _lock_premium_checkout_state(
    membership_id, retired_ids, reason=_PREMIUM_CHECKOUT_RETIRED_REASON
):
    """Lock payments -> membership, retire closed rows, report what is left.

    LOCK ORDER matches the refund sweep (reconcile_sumup_payments.
    _reconcile_refunded: related payment rows in PK order, then
    PremiumMembership) and completion (payment row, then confirm() locks the
    membership), so no cycle is possible. Must run inside ``atomic()``.
    Returns ``(membership_or_None, PENDING rows still open)``; a row that
    SumUp closed is CANCELLED here unless a capture made it PAID meanwhile.
    """
    locked_rows = list(
        PaymentTransaction.objects.select_for_update()
        .filter(premium_membership_id=membership_id)
        .order_by("pk")
    )
    locked_membership = (
        PremiumMembership.objects.select_for_update().filter(pk=membership_id).first()
    )
    for row in locked_rows:
        if row.pk in retired_ids and row.status == PaymentTransaction.Status.PENDING:
            row.status = PaymentTransaction.Status.CANCELLED
            row.failure_reason = reason
            row.save(update_fields=["status", "failure_reason", "updated_at"])
    # A fresh read now that the membership lock is held: inserts happen under
    # that lock, so a checkout another click published meanwhile is visible.
    still_pending = list(
        PaymentTransaction.objects.filter(
            premium_membership_id=membership_id,
            status=PaymentTransaction.Status.PENDING,
        ).order_by("pk")
    )
    return locked_membership, still_pending


@login_required
@require_POST
@premium_recovery.bounded_request
def create_sumup_premium_checkout(request, membership_id):
    """
    Creates a SumUp checkout session for a Crush Connect Premium Membership.
    Configures card tokenization (`SETUP_RECURRING_PAYMENT`) for monthly billing.
    """
    membership = get_object_or_404(PremiumMembership, pk=membership_id)

    if membership.user != request.user and not request.user.is_staff:
        return JsonResponse(
            {"error": _("Unauthorized access to this membership.")}, status=403
        )

    if mollie_premium_active():
        # Mollie takes Premium (MOLLIE_PREMIUM_ENABLED): the same button and
        # endpoint, another provider, as for event seats.
        from crush_lu.views_mollie import open_mollie_premium_checkout

        return open_mollie_premium_checkout(request, membership)

    if sumup_payments_paused():
        return _online_payments_paused_response()

    if membership.status != "pending":
        return JsonResponse(
            {"error": _("This membership is not pending payment.")}, status=400
        )

    # A captured payment that never became an entitlement leaves this membership
    # PENDING with a PAID transaction against it -- the coach filled up, the
    # request stopped being pending, or the buyer lost their beta seat. "Pending"
    # was the only thing this endpoint required, so the member was then one
    # button away from paying for the same membership twice, and re-selecting a
    # de-selected tester is exactly the moment that button comes back.
    # Re-opening the ORIGINAL checkout cannot repair it either: _apply_paid_
    # checkout returns immediately for a row that is already PAID.
    #
    # Refuse until a human reconciles, rather than trying to self-heal. The
    # remedies differ per cause (refund, coach reassignment, re-selection) and
    # each needs a decision this endpoint cannot make.
    if _premium_payment_captured(membership):
        logger.error(
            "Refused a second premium checkout for membership %s (user=%s): a "
            "PAID transaction is already recorded against it and Premium was "
            "never granted — needs reconciliation, not another charge.",
            membership.id,
            membership.user_id,
        )
        # Still close any checkout left PENDING: a close that failed after the
        # capture must be retried here, or its widget link stays payable.
        state, _reuse, retired_ids, _known = _settle_pending_premium_checkouts(
            SumUpClient(), membership, captured=True
        )
        if retired_ids:
            with transaction.atomic():
                _lock_premium_checkout_state(membership.pk, retired_ids)
        if state == "open":
            return _premium_checkout_retry_response(membership)
        return _premium_payment_received_response()

    # #925: any unresolved captured payment (even on an older request) is
    # settled by staff before the member can be charged again.
    if premium_recovery.blocks_new_charge(membership.user):
        return _premium_payment_received_response()

    # Ask the beta allowlist again, here, at the moment money is about to move.
    # views_premium checks it when the pending membership is MINTED, and nothing
    # between there and confirm() ever re-asked -- so the pending row was a
    # capability that outlived the permission that created it. De-selecting a
    # tester in the admin bounced them off the coach directory while leaving
    # this endpoint, which they already hold a link to, fully payable: they
    # could still be charged and still have a coach permanently assigned.
    # Rotating testers in and out is the normal way to run the beta, so that
    # gap is a matter of when, not if.
    if _premium_purchase_refused(membership):
        logger.warning(
            "Blocked premium checkout for membership %s: user %s is not a "
            "selected beta tester",
            membership.id,
            membership.user_id,
        )
        return JsonResponse(
            {"error": _("Premium is invite-only during the beta.")}, status=403
        )

    from .views_premium import premium_monthly_fee, premium_onboarding_fee

    # Read again at payment time: attending an event between the request and
    # the click waives the onboarding fee, and the reuse check below retires a
    # checkout opened for the old amount.
    onboarding_fee = premium_onboarding_fee(membership.user)
    # From the one classification read above, never a second attendance query:
    # a check-in committing in between must not split the amount from the
    # recorded fee and description (same rule as premium_first_charge).
    amount = onboarding_fee if onboarding_fee > 0 else premium_monthly_fee()
    sumup_customer_id = f"crush-user-{request.user.id}"
    description = f"Crush Connect Premium - Coach {membership.coach}"
    if not onboarding_fee:
        # The classification travels in the description, which the reuse
        # check compares: a checkout opened as onboarding is never handed out
        # again as a first month (or the reverse) even when both cost the same.
        description += " - first month"
    client = SumUpClient()

    # At most one payable checkout per membership (#925 D6): reuse the newest
    # one or close the older ones before a new one can exist.
    paid_payloads = {}
    state, reuse_row, retired_ids, known_ids = _settle_pending_premium_checkouts(
        client,
        membership,
        amount=amount,
        customer_id=sumup_customer_id,
        description=description,
        paid_payloads=paid_payloads,
    )
    # Record every checkout SumUp closed now, whatever happens next: an early
    # return below must not leave closed checkouts PENDING for the sweep.
    if retired_ids:
        with transaction.atomic():
            _lock_premium_checkout_state(membership.pk, retired_ids)
    if state == "paid":
        logger.error(
            "Refused a premium checkout for membership %s (user=%s): SumUp "
            "reports an earlier checkout PAID that is not recorded yet — left "
            "for completion or reconciliation, not another charge.",
            membership.id,
            membership.user_id,
        )
        # #925: apply it now -- the hourly sweep only reads PAID rows, so a
        # missed webhook would otherwise leave the charge unapplied for good.
        # The payload SumUp already returned is applied as is, so a failing
        # second read cannot leave it unrecorded.
        # Capped like the recovery close (premium_recovery.SIBLING_SYNC_LIMIT):
        # once one is PAID, the hourly tick closes or records the rest.
        rows = sorted(
            PaymentTransaction.objects.filter(
                premium_membership=membership,
                status=PaymentTransaction.Status.PENDING,
                sumup_checkout_id__isnull=False,
            ),
            # Captures already read first: they need no further request.
            key=lambda row: (row.pk not in paid_payloads, row.pk),
        )
        for row in rows[: premium_recovery.SIBLING_SYNC_LIMIT]:
            # Recorded now (nothing else would read it again); its mails and
            # cleanup run on the request's one deadline (bounded_request).
            if row.pk in paid_payloads:
                _apply_paid_checkout(row, paid_payloads[row.pk])
            elif not _sync_checkout_with_sumup(row):
                logger.critical(
                    "Premium checkout %s may be captured at SumUp but could not "
                    "be read to record it; retried on the member's next click.",
                    row.transaction_reference,
                )
        return _premium_payment_received_response()
    if state == "open":
        # #925: a capture read before a later close failed is recorded now --
        # left PENDING, neither the sweep nor the recovery tick would find it.
        for row in PaymentTransaction.objects.filter(
            pk__in=list(paid_payloads)[: premium_recovery.SIBLING_SYNC_LIMIT],
            status=PaymentTransaction.Status.PENDING,
        ).order_by("pk"):
            _apply_paid_checkout(row, paid_payloads[row.pk])
        return _premium_checkout_retry_response(membership)

    # #925: the SumUp calls below start only while their worst case still fits
    # the request's one deadline (bounded_request): creating a checkout
    # (customer, checkout) plus a possible final deactivate, or a reused
    # checkout's possible close (a DELETE and one read). Settlement above may
    # already have spent most of it.
    from crush_lu.management.commands.reconcile_sumup_payments import (
        SUMUP_REQUEST_WORST_CASE_SECONDS,
    )

    sumup_calls = 2 if reuse_row is not None else 3
    if not premium_recovery.fits(sumup_calls * SUMUP_REQUEST_WORST_CASE_SECONDS):
        logger.warning(
            "Premium checkout for membership %s deferred: the request deadline "
            "no longer fits its SumUp calls.",
            membership.id,
        )
        return JsonResponse(
            {
                "error": _(
                    "Unable to initiate payment at the moment. Please try again later."
                )
            },
            status=503,
        )

    if reuse_row is not None:
        checkout_ref = reuse_row.transaction_reference
        checkout_id = reuse_row.sumup_checkout_id
    else:
        checkout_ref = f"CRUSH-PREM-{membership.id}-{uuid.uuid4().hex[:6]}"
        return_url = request.build_absolute_uri(
            f"/payments/sumup/return/?ref={checkout_ref}"
        )

        # Ensure customer object exists on SumUp side
        try:
            client.create_customer(
                customer_id=sumup_customer_id,
                email=request.user.email or f"user{request.user.id}@crush.lu",
                name=request.user.get_full_name() or request.user.username,
            )
        except SumUpError as exc:
            logger.info("SumUp customer creation returned (may already exist): %s", exc)

        try:
            checkout_data = client.create_checkout(
                amount=float(amount),
                currency="EUR",
                checkout_reference=checkout_ref,
                description=description,
                return_url=return_url,
                customer_id=sumup_customer_id,
                purpose="SETUP_RECURRING_PAYMENT",
            )
        except SumUpError as exc:
            logger.error("Failed to create SumUp premium checkout: %s", exc)
            return JsonResponse(
                {
                    "error": _(
                        "Unable to initiate payment at the moment. Please try again later."
                    )
                },
                status=500,
            )

        checkout_id = checkout_data.get("id")
        if not checkout_id:
            return JsonResponse(
                {"error": _("SumUp did not return a valid checkout ID.")}, status=500
            )

    # Re-check under the payments -> membership lock before publishing. The
    # checks above ran unlocked and around SumUp calls, so the refund sweep
    # (reconcile_sumup_payments) can have cancelled this membership, a capture
    # paid it, or another click published its own checkout in between.
    with transaction.atomic():
        locked_membership, still_pending = _lock_premium_checkout_state(
            membership.pk, set()
        )
        pending_ids = {row.pk for row in still_pending}
        error, not_pending = None, False
        if (
            locked_membership is None
            or locked_membership.status != "pending"
            # A merge that won the membership lock deactivated this account.
            or not locked_membership.user.is_active
            or _premium_payment_captured(membership)
            # Under the member's row lock (after payment -> membership, like
            # capture): a capture on another request that opens a case
            # meanwhile either committed first or waits for this insert.
            or _lock_member_and_check_blocked(locked_membership.user_id)
        ):
            error, not_pending = _("This membership is not pending payment."), True
        elif not pending_ids <= known_ids or (
            reuse_row is not None and reuse_row.pk not in pending_ids
        ):
            error = _(
                "A payment checkout is already being prepared. "
                "Please wait and try again."
            )
        if error is None:
            locked_membership.onboarding_fee = onboarding_fee
            locked_membership.save(update_fields=["onboarding_fee"])
        if error is None and reuse_row is None:
            PaymentTransaction.objects.create(
                transaction_reference=checkout_ref,
                provider=PaymentTransaction.Provider.SUMUP,
                sumup_checkout_id=checkout_id,
                sumup_customer_id=sumup_customer_id,
                amount=amount,
                currency="EUR",
                status=PaymentTransaction.Status.PENDING,
                purpose=PaymentTransaction.Purpose.PREMIUM_MEMBERSHIP,
                user=request.user,
                premium_membership=membership,
                raw_response=checkout_data,
            )
    if error is not None:
        if reuse_row is None:
            client.deactivate_checkout(checkout_id)
        elif not_pending:
            payload = {}
            outcome = _close_premium_checkout(client, checkout_id, payload)
            if outcome == "closed":
                # A saved widget link must not charge a membership that ended.
                with transaction.atomic():
                    _lock_premium_checkout_state(
                        membership.pk,
                        {reuse_row.pk},
                        reason=_PREMIUM_CHECKOUT_ABANDONED_REASON,
                    )
            elif outcome == "paid":
                # #925: captured since the read above. Record it from this read
                # (applied, or its own case): an account a merge deactivated
                # never clicks again, and the sweep reads PAID rows only.
                _apply_paid_checkout(
                    PaymentTransaction.objects.get(pk=reuse_row.pk), payload
                )
        return JsonResponse({"error": error}, status=409)

    return JsonResponse(
        {
            "success": True,
            "checkout_id": checkout_id,
            "checkout_reference": checkout_ref,
            "amount": float(amount),
            "currency": "EUR",
            "widget_url": f"/payments/sumup/widget/{checkout_id}/",
        }
    )


def _parse_donation_amount(request):
    """``(amount, None)`` for a valid donation amount, else ``(None, response)``.

    Shared by the SumUp and Mollie donation checkouts so both enforce the same
    parsing, rounding and bounds. ``amount`` is quantized to the cent.
    """
    try:
        if request.body:
            data = json.loads(request.body.decode("utf-8"))
            # A JSON body is not necessarily an object. ``[1,2]`` and ``"x"``
            # both parse fine and then have no .get(), which would be an
            # AttributeError the except clause below deliberately does not
            # catch -- a malformed body has to be a 400, not a 500.
            if not isinstance(data, dict):
                return None, JsonResponse(
                    {"error": _("Invalid donation amount.")}, status=400
                )
            raw_amount = data.get("amount")
        else:
            raw_amount = request.POST.get("amount")
        if raw_amount is None:
            return None, JsonResponse(
                {"error": _("Donation amount is required.")}, status=400
            )
        amount = Decimal(str(raw_amount))
    except (TypeError, ValueError, InvalidOperation):
        # Named exceptions, not a bare ``Exception``. The amount is the only
        # thing being parsed here; anything else that raises is a bug in this
        # view and must surface as a 500 rather than be reported to the member
        # as "your amount was invalid".
        return None, JsonResponse({"error": _("Invalid donation amount.")}, status=400)

    # "Infinity" and "NaN" are perfectly valid Decimal literals. Infinity slips
    # past the range check below (no comparison is ever true for it in the
    # rejecting direction) and reaches SumUp as ``inf``; NaN raises
    # InvalidOperation from the comparison itself, outside the try above, and
    # would 500. Neither is a donation, so both are refused up front.
    if not amount.is_finite():
        return None, JsonResponse({"error": _("Invalid donation amount.")}, status=400)

    # Money, to the cent, before anything reads the value. Left un-quantized, a
    # custom amount of 2.355 produced three different numbers for one donation:
    # the description said EUR 2.35, ``float(amount)`` handed SumUp 2.355, and
    # PaymentTransaction.amount (decimal_places=2) stored a rounded third. The
    # member must be charged, shown and recorded the same figure. Quantizing
    # before the range checks also means 1.999 is treated as the EUR 2.00 it
    # will actually be charged, rather than rejected against a value nothing
    # downstream would have used.
    #
    # Guarded, because quantize() is not total: a finite Decimal whose result
    # would exceed the context precision raises InvalidOperation. "1e30" clears
    # both the parse and the is_finite() check above and would 500 here -- the
    # ceiling below never gets to reject it, because this line runs first.
    try:
        amount = amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return None, JsonResponse({"error": _("Invalid donation amount.")}, status=400)

    if amount < DONATION_MIN_EUR:
        return None, JsonResponse(
            {"error": _("Minimum donation amount is €2.00.")}, status=400
        )

    # The amount is chosen by the member -- the card offers presets but also a
    # free-text field, so a slipped decimal point or a hand-rolled POST can ask
    # for an arbitrary sum. Cap it so a typo cannot open a five-figure checkout
    # (and cannot leave a bogus PENDING row behind when SumUp then refuses it).
    if amount > DONATION_MAX_EUR:
        return None, JsonResponse(
            {
                "error": _(
                    "Maximum donation amount is €%(max)s. Please contact us for larger contributions."
                )
                % {"max": f"{DONATION_MAX_EUR:.0f}"}
            },
            status=400,
        )

    return amount, None


@login_required
@require_POST
def create_sumup_donation_checkout(request):
    """
    Creates a SumUp checkout session for a voluntary project donation.
    """
    # Store-compliance gate, enforced here and not only in the template. Apple
    # and Google both treat taking payment for a digital good outside their
    # billing as grounds for rejection, and _products.html already hides its
    # Premium CTA on a native session with commerce disabled. A hidden button
    # is not a closed endpoint -- the webview can still reach this URL -- so the
    # same condition has to hold on the server.
    if _native_commerce_suppressed(request):
        return JsonResponse(
            {"error": _("Available outside the mobile app.")}, status=403
        )

    if sumup_payments_paused():
        return _online_payments_paused_response()

    # Refuse the money we cannot deliver against. The Community Supporter badge
    # is a CrushProfile field, and this card renders on my_events, which is
    # login-only -- so a coach without a dating profile, or anyone who signed up
    # and never finished onboarding, could reach it and pay for a badge with
    # nowhere to live. _apply_paid_checkout used to log that at error level and
    # move on, which meant a real charge with nothing granted and no automatic
    # repair: a profile created afterwards starts at is_community_supporter
    # False, and the callback will not run again because it returns early on an
    # already-paid transaction.
    #
    # Refusing here rather than granting retroactively is deliberate. There is
    # no refund path anywhere in this codebase -- PaymentTransaction.REFUNDED is
    # a status nothing sets -- so "charge now, reconcile later" has no way back
    # if the reconciliation never happens. The only safe moment to say no is
    # before SumUp is ever asked for a checkout.
    #
    # Ordered before the amount parsing so the answer does not depend on what
    # the member typed: this is about who they are, not how much they offered.
    if not CrushProfile.objects.filter(user=request.user).exists():
        return JsonResponse(
            {"error": _("Please complete your profile before contributing.")},
            status=400,
        )

    amount, error_response = _parse_donation_amount(request)
    if error_response is not None:
        return error_response

    # Throttle here rather than at the top of the view: this is the first line
    # past which a request costs anything. Every call beyond it is a live SumUp
    # request plus a PENDING row, and nothing but a disabled button stood
    # between a held-down key (or a script) and an unbounded number of both.
    # Charging the cooldown before validation instead would lock out a member
    # for ten seconds over a typo they never got to correct. cache.add is the
    # atomic form, the same primitive _may_ask_sumup uses.
    claimed = cache.add(
        f"sumup:donation:create:{request.user.id}",
        1,
        timeout=DONATION_CREATE_COOLDOWN_SECONDS,
    )
    # None is not False. django-redis runs with IGNORE_EXCEPTIONS, so a Redis
    # outage makes cache.add return None -- and treating that falsy value as a
    # live cooldown would turn a cache blip into "nobody may donate at all",
    # which is a far worse failure than the burst the throttle exists to stop.
    # _may_ask_sumup draws exactly this distinction; this follows it.
    if claimed is False:
        return JsonResponse(
            {"error": _("Please wait a moment before trying again.")}, status=429
        )

    checkout_ref = f"CRUSH-DON-{request.user.id}-{uuid.uuid4().hex[:6]}"
    description = f"Crush.lu Project Support (€{amount:.2f})"
    return_url = request.build_absolute_uri(
        f"/payments/sumup/return/?ref={checkout_ref}"
    )

    client = SumUpClient()
    try:
        checkout_data = client.create_checkout(
            amount=float(amount),
            currency="EUR",
            checkout_reference=checkout_ref,
            description=description,
            return_url=return_url,
        )
    except SumUpError as exc:
        # No DEBUG mock-checkout fallback here. Neither sibling
        # (create_sumup_event_checkout, create_sumup_premium_checkout) has one,
        # and fabricating a checkout id writes a PaymentTransaction pointing at
        # a checkout SumUp has never heard of -- which then fails every later
        # status sync in a way that looks like a provider problem.
        logger.error("Failed to create SumUp donation checkout: %s", exc)
        return JsonResponse(
            {
                "error": _(
                    "Unable to initiate donation checkout. Please try again later."
                )
            },
            status=500,
        )

    checkout_id = checkout_data.get("id")
    if not checkout_id:
        return JsonResponse(
            {"error": _("SumUp did not return a valid checkout ID.")}, status=500
        )

    PaymentTransaction.objects.create(
        transaction_reference=checkout_ref,
        provider=PaymentTransaction.Provider.SUMUP,
        sumup_checkout_id=checkout_id,
        amount=amount,
        currency="EUR",
        status=PaymentTransaction.Status.PENDING,
        purpose=PaymentTransaction.Purpose.DONATION,
        user=request.user,
        raw_response=checkout_data,
    )

    return JsonResponse(
        {
            "success": True,
            "checkout_id": checkout_id,
            "checkout_reference": checkout_ref,
            "amount": float(amount),
            "currency": "EUR",
            "widget_url": f"/payments/sumup/widget/{checkout_id}/",
        }
    )


def _send_registration_confirmation_safely(registration):
    """Send the post-payment confirmation without letting it break the payment.

    The money is already captured by the time this runs; a mail failure must not
    surface as an error to SumUp's callback or to the returning browser.
    """
    from .email_helpers import send_event_registration_confirmation

    try:
        send_event_registration_confirmation(registration)
    except Exception as exc:
        logger.error(
            "Failed to send post-payment confirmation for registration %s: %s",
            registration.id,
            type(exc).__name__,
        )


def _write_payment_confirmed_bell(registration):
    """The on-site record of a paid seat, for a member whose email never came.

    Written with the payment, once per confirmation, in its own savepoint: it
    must never cost the payment.
    """
    from crush_lu.models import Notification
    from crush_lu.notification_service import NotificationService, NotificationType

    kind = NotificationType.EVENT_REGISTRATION
    try:
        with transaction.atomic():
            payload = NotificationService._render_inapp_payload(
                registration.user,
                kind,
                {"registration": registration, "event": registration.event},
                None,
            )
            Notification.objects.get_or_create(
                user=registration.user,
                notification_type=kind.value,
                dedupe_key=(
                    f"payment-confirmed:{registration.pk}:"
                    f"{registration.payment_date:%Y%m%d%H%M%S%f}"
                ),
                defaults={
                    "title": str(payload["title"])[:200],
                    "body": str(payload["body"]),
                    "link_url": payload["link_url"],
                    "metadata": {"registration_id": registration.pk},
                },
            )
    except Exception as exc:  # noqa: BLE001
        logger.error(
            "Could not write the payment bell for registration %s: %s",
            registration.pk,
            type(exc).__name__,
        )


def queue_registration_confirmation(registration):
    """Confirm a paid seat by email once this transaction commits."""
    from crush_lu.models.booking_notices import BookingNotice
    from crush_lu.services import booking_notices

    _write_payment_confirmed_bell(registration)
    booking_notices.queue(
        BookingNotice.Kind.PAYMENT_CONFIRMED,
        registration,
        # One notice per confirmation: a refund and a new payment is another.
        discriminator=registration.payment_date,
        inline=lambda: _send_registration_confirmation_safely(registration),
    )


def queue_member_cancellation(registration, credits, **kwargs):
    """Send the cancellation (or credit) email once this transaction commits."""
    from crush_lu.services import booking_notices

    credits = list(credits or [])
    notice = booking_notices.record_cancellation(registration, credits, **kwargs)
    transaction.on_commit(
        partial(_send_member_cancellation_safely, registration, credits, **kwargs)
        if notice is None
        else partial(booking_notices.deliver_now, [notice])
    )


def _send_premium_membership_receipt_safely(payment):
    """Send a Premium receipt without affecting an already-captured payment."""
    from .email_helpers import send_premium_membership_payment_receipt

    try:
        send_premium_membership_payment_receipt(payment)
    except Exception as exc:
        logger.error(
            "Failed to send Premium payment receipt for transaction %s: %s",
            payment.id,
            type(exc).__name__,
        )


MANUAL_CONFIRMATION_DETAIL = (
    "Member notice withheld: staff confirmed this membership by hand, so this "
    "capture may be the one that confirmation applied."
)


def _queue_premium_recovery_case(payment, reason, detail=""):
    """Open the #925 recovery case in the PAID transaction; mail on commit.

    Same transaction, so PAID never commits without its case: a failed insert
    leaves the row PENDING for the next return/webhook/reconcile to retry, and
    a merge waiting on the payment lock sees the case.

    A membership staff confirmed by hand may have been confirmed for this very
    capture (a confirmation racing the callback): which payment it applied is
    unknown, so the case is staff-only, never a definitive member notice."""
    membership_id = payment.premium_membership_id
    staff_only = bool(
        membership_id
        and PremiumMembership.objects.filter(
            pk=membership_id, confirmed_by__isnull=False
        ).exists()
    )
    if staff_only:
        detail = f"{MANUAL_CONFIRMATION_DETAIL} {detail}".strip()
    case, created = premium_recovery.open_case(
        payment, reason, detail, staff_only=staff_only
    )
    if created:
        # robust: the money is captured; a failing callback must never turn
        # the return page or webhook into a 500.
        # One request budget, taken now, for every callback after commit.
        transaction.on_commit(
            lambda deadline=premium_recovery.request_deadline(): (
                premium_recovery.notify_safely(case.pk, deadline)
            ),
            robust=True,
        )


def _send_donation_receipt_safely(payment):
    """Send a donation receipt without affecting an already-captured payment."""
    from .email_helpers import send_donation_payment_receipt

    try:
        send_donation_payment_receipt(payment)
    except Exception as exc:
        logger.error(
            "Failed to send donation receipt for transaction %s: %s",
            payment.id,
            type(exc).__name__,
        )


def _send_founder_receipt_safely(payment):
    """Thank a founder without affecting an already-captured payment."""
    from .email_helpers import send_founder_contribution_receipt

    try:
        send_founder_contribution_receipt(payment)
    except Exception as exc:
        logger.error(
            "Failed to send founder receipt for transaction %s: %s",
            payment.id,
            type(exc).__name__,
        )


def _send_organiser_cancellation_safely(
    registration, credits, *, recipient_user=None, mark_notified=True
):
    """Tell a captured member about credit and the cash-refund option."""
    from .email_helpers import send_event_cancelled_by_organiser

    try:
        send_event_cancelled_by_organiser(
            registration,
            credits,
            recipient_user=recipient_user,
            mark_notified=mark_notified,
        )
    except Exception as exc:
        logger.error(
            "Failed to send organiser-cancellation email for registration %s: %s",
            registration.id,
            type(exc).__name__,
        )


def _send_member_cancellation_safely(
    registration,
    credits,
    *,
    awaiting_resale=False,
    recipient_user=None,
    cash_refunded=False,
):
    """Tell a cancelled member when credit is issued or remains conditional."""
    from .email_helpers import send_event_cancellation_confirmation

    user = recipient_user or registration.user
    try:
        send_event_cancellation_confirmation(
            user,
            registration.event,
            None,
            credits,
            awaiting_resale=awaiting_resale,
            cash_refunded=cash_refunded,
        )
    except Exception as exc:
        logger.error(
            "Failed to send member-cancellation email for registration %s: %s",
            registration.id,
            type(exc).__name__,
        )


class _CreditNotApplied(Exception):
    """Credit was consumed but the seat did not confirm. Rolls the spend back."""


def _pay_registration_with_credit(registration, amount):
    """Buy this seat with Crush Credit, or leave the credit alone.

    Returns the ``CREDIT`` ``PaymentTransaction`` when the seat is paid and
    confirmed, or ``None`` when the balance did not cover the price — in which
    case nothing has been written and the caller charges the card as before.

    The transaction is created **PENDING** and handed to ``_apply_paid_checkout``
    rather than being written PAID outright. That function early-returns for a
    row already PAID, so a pre-PAID row would skip the whole confirmation
    block: no ``payment_confirmed``, no check-in token, no confirmation email —
    a member holding a seat they cannot scan into. Going through it also means
    a credit payment confirms a registration by exactly the same code a card
    payment does, which is the only way the two cannot drift.

    ⚠️ It carries **no** ``sumup_checkout_id`` and provider ``CREDIT``. That is
    what keeps ``sumup_checkout_status`` and the reconciliation sweep from
    walking this row and going hunting for a checkout that was never opened.

    The whole thing runs in a savepoint so that a decline inside
    ``_apply_paid_checkout`` — event cancelled or the fee changed under us
    between the checks above and here — takes the redemptions and the
    transaction row back out with it. Credit that has been spent for nothing is
    money the member cannot get back without a human.
    """
    price_cents = int(
        (amount * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    )
    tx_obj = None
    try:
        with transaction.atomic():
            redemptions = redeem_for_registration(
                registration.user, registration, price_cents
            )
            if redemptions is None:
                return None

            tx_obj = PaymentTransaction.objects.create(
                transaction_reference=credit_transaction_reference(registration),
                provider=PaymentTransaction.Provider.CREDIT,
                sumup_checkout_id="",
                amount=amount,
                currency="EUR",
                status=PaymentTransaction.Status.PENDING,
                purpose=PaymentTransaction.Purpose.EVENT_REGISTRATION,
                user=registration.user,
                event_registration=registration,
                raw_response={
                    "paid_with": "crush_credit",
                    "redemptions": [
                        {"credit_id": r.credit_id, "amount_cents": r.amount_cents}
                        for r in redemptions
                    ],
                },
            )
            _apply_paid_checkout(tx_obj, tx_obj.raw_response)

            registration.refresh_from_db()
            if not registration.payment_confirmed:
                raise _CreditNotApplied(registration.pk)
            return tx_obj
    except _CreditNotApplied:
        # _apply_paid_checkout has already logged the specific reason at error
        # level. Returning None puts the member back on the card path with
        # their balance intact, which is the safe half of a bad situation.
        #
        # The savepoint has undone the CREDIT row and the redemptions, so the
        # database carries no trace that this happened — this log line IS the
        # audit trail. Its leading marker is one greppable token (issue #847)
        # that an App Insights alert on the traces table can count:
        #   traces
        #   | where message contains "crush_credit_redemption_rollback"
        # Without it a recurrence hides inside otherwise successful checkouts.
        # The reference names the would-be transaction — it never existed
        # anywhere else — and the registration id pairs it with the card
        # payment that follows.
        logger.error(
            "crush_credit_redemption_rollback registration_id=%s "
            "transaction_reference=%s — Crush Credit payment rolled back: "
            "the seat did not confirm; credit restored, member sent to card.",
            registration.pk,
            tx_obj.transaction_reference if tx_obj is not None else "-",
        )
        return None


def _premium_payment_captured(membership):
    """True when a PAID transaction is already recorded against ``membership``.

    For a still-``pending`` membership this means the money was captured but
    Premium was never granted, which needs staff reconciliation rather than
    another charge. One predicate for everyone who must agree on it: both
    guards in create_sumup_premium_checkout and the pricing page
    (``views_premium.pending_premium_state``), so the page never offers a
    checkout this view would refuse with 409.
    """
    return PaymentTransaction.objects.filter(
        premium_membership=membership,
        status=PaymentTransaction.Status.PAID,
    ).exists()


def _premium_purchase_refused(membership, *, lock=False):
    """True when the beta allowlist refuses this membership's BUYER.

    A premium purchase gets judged at three separate moments -- opening the
    checkout, opening the widget, and granting Premium at completion -- and each
    is a place revocation has to reach. One predicate for all three so they
    cannot drift into disagreeing about who may buy, the same reason
    ``_payment_owner_ids`` is shared.

    Always asks about ``membership.user``. Both checkout creators deliberately
    let staff act for a member, so reading the allowlist off the requester would
    ask about the staff account -- which has no waitlist row -- and would let the
    staff bypass launder the allowlist. The entitlement belongs to the buyer.

    ``lock=True`` reads the waitlist row ``FOR UPDATE`` and belongs to the
    completion path ONLY. That path is inside a transaction that is about to
    grant a permanent entitlement, and an unlocked read leaves a window: an
    admin de-selecting between the read and ``confirm()`` would be overtaken and
    Premium granted despite the revocation. Holding the lock orders the two
    deterministically -- the de-selection either lands before the read (refused)
    or blocks until after the grant.

    The other two call sites deliberately stay unlocked. They run outside any
    transaction, and the checkout creator goes on to make SumUp network calls --
    holding a row lock across provider I/O is exactly the shape to avoid. Being
    advisory there is fine, because the completion check is the one that
    actually gates the entitlement.
    """
    if membership is None:
        return False
    if not getattr(settings, "PREMIUM_REDIRECTS_TO_BETA", False):
        return False
    if not lock:
        return not is_selected_beta_tester(membership.user)

    from crush_lu.models.crush_connect import CrushConnectWaitlist

    entry = (
        CrushConnectWaitlist.objects.select_for_update()
        .filter(user_id=membership.user_id)
        .first()
    )
    # Mirrors is_selected_beta_tester's semantics exactly: no row, or a row that
    # is not selected, both mean "not a tester".
    return not (entry and entry.selected_as_tester)


def _released_seat_is_free(reg):
    """Whether ``reg``'s member could take a seat on its event right now.

    The same capacity rules as signup and waitlist promotion: premium members
    measure against the full capacity, everyone else against the public one,
    and the member's gender pool must have room. The caller holds the event
    lock, so the answer cannot change before the seat is written.
    """
    from crush_lu.services.premium_billing import entitled_q

    event = reg.event
    is_premium = PremiumMembership.objects.filter(
        entitled_q(), user_id=reg.user_id
    ).exists()
    if event.is_full_for(is_premium=is_premium):
        return False
    if event.gender_limits_active:
        profile = CrushProfile.objects.filter(user_id=reg.user_id).first()
        gender = getattr(profile, "gender", None)
        if gender and event.is_gender_pool_full(gender):
            return False
    return True


def _capture_is_for_released_seat(locked, reg):
    """Whether ``locked`` was opened for a seat the sweep later released.

    ``checkout_released_at`` is kept across re-registration, so the answer
    survives the member signing up again (onto the waitlist, say) before the
    late payment lands. A seat the member holds again goes through the
    ordinary path instead.
    """
    return (
        reg.checkout_released_at is not None
        and locked.created_at <= reg.checkout_released_at
        # "waitlist_closed": the event ended while they were still waiting
        # (services.waitlist_closing); the late capture is credited the same way.
        and reg.status in ("cancelled", "waitlist", "waitlist_closed")
    )


def _settle_capture_for_released_seat(locked, reg, resale_source=None):
    """Apply a capture for a seat the abandoned-checkout sweep released.

    Re-confirms the seat when the sweep's own cancellation still stands (no
    later re-registration or member cancellation), the event has not started,
    the amount still
    matches the fee and a seat is free for this member, and then settles any
    resale claim the seat carried (it may itself have been a waitlist
    replacement for a late canceller), as the ordinary confirmation does.
    Otherwise the payment stays PAID as the record of the charge and its full
    value becomes Crush Credit (cash on request), with an email saying so.
    Curated events are never released by the sweep, so no curated-group rule
    applies here. The caller holds the payment, event and registration locks
    (and the resale source's, as ``_apply_paid_checkout`` takes them).
    """
    from crush_lu.services.credits import credit_registration_for_released_seat

    event = reg.event
    now = timezone.now()
    reg.payment_confirmed = True
    reg.payment_date = now
    # Only the sweep's own cancellation may be undone. A member who signed up
    # again and then cancelled, or who is waiting on the waitlist, made a later
    # choice that a late payment must not overturn: they get the credit.
    released_by_sweep = (
        reg.status == "cancelled" and reg.cancelled_at == reg.checkout_released_at
    )
    if (
        released_by_sweep
        and event.date_time > now
        and locked.amount == event.registration_fee
        and _released_seat_is_free(reg)
    ):
        reg.status = "confirmed"
        reg.cancelled_at = None
        reg.checkout_released_at = None
        reg.save()
        resale_credits = settle_pending_resale_credit(
            reg, source_registration=resale_source
        )
        if resale_credits:
            queue_member_cancellation(
                resale_source or reg,
                resale_credits,
                recipient_user=resale_credits[0].user,
            )
        _generate_checkin_token(reg)
        logger.warning(
            "Payment %s completed after registration %s was released for an "
            "abandoned checkout; a seat was free, so it is confirmed again.",
            locked.transaction_reference,
            reg.pk,
        )
        queue_registration_confirmation(reg)
        return

    reg.save(update_fields=["payment_confirmed", "payment_date"])
    credits = credit_registration_for_released_seat(reg, payment=locked)
    logger.error(
        "Payment %s completed after registration %s was released for an "
        "abandoned checkout and no seat is free; full value issued as Crush "
        "Credit (%s).",
        locked.transaction_reference,
        reg.pk,
        [credit.pk for credit in credits],
    )
    if credits:
        from crush_lu.models.booking_notices import BookingNotice
        from crush_lu.services import booking_notices

        booking_notices.queue(
            BookingNotice.Kind.RELEASED_SEAT_CREDIT,
            reg,
            payment=locked,
            payload={"credit_ids": [credit.pk for credit in credits]},
            inline=partial(_send_released_seat_credit_safely, reg, credits),
        )


def _send_released_seat_credit_safely(registration, credits):
    """Tell the member their late payment became Crush Credit."""
    from .email_helpers import send_released_seat_credit

    try:
        send_released_seat_credit(registration, credits)
    except Exception as exc:
        logger.error(
            "Failed to send released-seat credit email for registration %s: %s",
            registration.id,
            type(exc).__name__,
        )


def open_booking_case(kind, **kwargs):
    """Open a staff case inside the caller's payment transaction."""
    from crush_lu.services.booking_cases import open_case

    return open_case(kind, **kwargs)


def _apply_paid_checkout(tx_obj, data):
    """Mark the transaction paid and unlock whatever it bought.

    Callers must have read the paid state *from the provider* (SumUp, or Mollie
    for donations in views_mollie) — never from a request body. Idempotent
    under concurrency: the browser return and the provider's server callback
    routinely race each other, so the row is locked and re-checked before any
    side effect (a second run would re-issue the check-in token).
    """
    with transaction.atomic():
        # select_for_update() has to run inside a transaction — ATOMIC_REQUESTS
        # is off, so locking outside one raises TransactionManagementError.
        locked = PaymentTransaction.objects.select_for_update().get(pk=tx_obj.pk)
        if locked.status == PaymentTransaction.Status.PAID:
            return

        locked.status = PaymentTransaction.Status.PAID
        locked.raw_response = data
        # A declined attempt leaves the checkout payable and records a reason,
        # so the SAME row can go on to be paid by a second card. Leaving the
        # reason behind would file every such payment under a failure that no
        # longer applies — and the Coach Panel promises this field is blank on
        # a payment that went through. The refused attempt is not lost: it is
        # still in the transactions array on raw_response, which this replaces
        # with the payload that reports the success.
        locked.failure_reason = ""
        locked.save()

        # Legacy rows may have lost their registration before the deletion
        # guards in this PR existed. A late provider capture must not become
        # paid-without-any-remedy merely because the FK is already NULL. The
        # user-owned SumUp transaction is still enough evidence to record the
        # full liability in the same atomic callback.
        if (
            locked.purpose == PaymentTransaction.Purpose.EVENT_REGISTRATION
            and not locked.event_registration_id
        ):
            credit = None
            if locked.user_id and locked.provider == PaymentTransaction.Provider.SUMUP:
                from crush_lu.models.credits import CrushCredit

                credit = issue_credit(
                    locked.user,
                    payment_amount_cents(locked),
                    CrushCredit.Reason.CURATED_GROUP_UNAVAILABLE,
                    payment=locked,
                    cash_refund_eligible=True,
                    note=(
                        "Full captured value returned because a legacy event "
                        "checkout no longer had a registration to fulfil."
                    ),
                )
            locked.failure_reason = (
                "Captured after the event registration link was already erased; "
                + (
                    "full value recorded as refundable Crush Credit."
                    if credit is not None
                    else "manual financial reconciliation required."
                )
            )
            locked.save(update_fields=["failure_reason", "updated_at"])
            if credit is None:
                open_booking_case(
                    BookingCase.Kind.UNATTRIBUTED_CAPTURE,
                    payment=locked,
                    detail=locked.failure_reason,
                )
            logger.critical(
                "SumUp event payment %s completed without registration "
                "attribution — payment recorded; remedy_credit=%s.",
                locked.transaction_reference,
                getattr(credit, "pk", None),
            )
            return

        if (
            locked.purpose == PaymentTransaction.Purpose.PREMIUM_MEMBERSHIP
            and not locked.premium_membership_id
        ):
            # #925: the membership was deleted while its widget stayed payable
            # (SET_NULL). Keep PAID and hand the money to a human, like the
            # unlinked event capture above.
            logger.critical(
                "SumUp Premium payment %s completed without a membership — "
                "payment recorded, NOT applied, recovery case opened.",
                locked.transaction_reference,
            )
            _queue_premium_recovery_case(
                locked,
                PremiumPaymentRecoveryCase.Reason.OTHER,
                "Captured after its Premium membership was deleted.",
            )
            return

        if (
            locked.purpose == PaymentTransaction.Purpose.EVENT_REGISTRATION
            and locked.event_registration_id
        ):
            # Lock and re-read the registration before deciding anything about
            # it. Locking only the PaymentTransaction left the revalidation
            # non-atomic: event_cancel() locks and updates the registration
            # independently, so this could read "pending", block behind that
            # cancellation committing, and then overwrite it with "confirmed".
            registration_id = locked.event_registration_id
            snapshot = EventRegistration.objects.only(
                "event_id", "resale_source_registration_id"
            ).get(pk=registration_id)
            # PaymentTransaction is already locked.  Take the event before any
            # registration, then (for configured curated nights) the complete
            # roster and schedule.  This makes the digest/status predicate one
            # atomic fact rather than an unlocked series of queries.
            locked_event = MeetupEvent.objects.select_for_update().get(
                pk=snapshot.event_id
            )
            from crush_lu.services.curated_group_workflow import (
                lock_event_group_payment_state,
                requires_curated_group_certification,
            )

            if requires_curated_group_certification(locked_event):
                locked_event, _groups = lock_event_group_payment_state(locked_event.pk)
            registration_ids = {registration_id}
            if snapshot.resale_source_registration_id:
                registration_ids.add(snapshot.resale_source_registration_id)
            # A checkout can capture after its member cancelled. The waitlist
            # replacement then carries a contingent claim pointing back to
            # this registration/payment; lock it in the same ordered batch so
            # we can settle the claim if the replacement already paid.
            registration_ids.update(
                EventRegistration.objects.filter(
                    Q(resale_source_registration_id=registration_id)
                    | Q(resale_source_payment_id=locked.pk)
                ).values_list("pk", flat=True)
            )
            locked_registrations = {
                row.pk: row
                for row in EventRegistration.objects.select_for_update(of=("self",))
                .select_related("event", "user", "resale_beneficiary")
                .filter(pk__in=registration_ids)
                .order_by("pk")
            }
            reg = locked_registrations[registration_id]
            resale_source = locked_registrations.get(reg.resale_source_registration_id)
            resale_replacements = [
                row
                for row in locked_registrations.values()
                if row.pk != reg.pk
                and (
                    row.resale_source_registration_id == reg.pk
                    or row.resale_source_payment_id == locked.pk
                )
            ]

            # The checkout was opened while the event was live, but SumUp
            # captured it after the organiser cancelled. Keep the PAID audit
            # row, do not restore the seat, and issue the same premium/cash
            # remedy as the cancellation sweep. All three writes share this
            # transaction, so a retry cannot leave paid-without-credit state.
            if reg.event.is_cancelled:
                reg.payment_confirmed = True
                reg.payment_date = timezone.now()
                reg.save(update_fields=["payment_confirmed", "payment_date"])
                resale_credits = settle_pending_resale_credit(
                    reg, source_registration=resale_source
                )
                if resale_credits:
                    resale_email_registration = resale_source or reg
                    resale_recipient = (
                        None if resale_source is not None else resale_credits[0].user
                    )
                    transaction.on_commit(
                        partial(
                            _send_organiser_cancellation_safely,
                            resale_email_registration,
                            resale_credits,
                            recipient_user=resale_recipient,
                            mark_notified=resale_source is not None,
                        )
                    )
                credits = credit_registration_for_cancelled_event(reg, payment=locked)
                transaction.on_commit(
                    lambda r=reg, c=credits: _send_organiser_cancellation_safely(r, c)
                )
                logger.error(
                    "SumUp payment %s completed after event cancellation for "
                    "registration %s — seat not restored; cancellation remedy issued.",
                    locked.transaction_reference,
                    reg.id,
                )
                return

            # The abandoned-checkout sweep released this unpaid seat
            # (release_abandoned_event_checkouts), and the payment completed
            # anyway. The member did not cancel, so the member-cancellation
            # policy below (nothing inside 48h) is the wrong remedy: give the
            # seat back if one is still free, otherwise the full value as
            # Crush Credit, refundable on request.
            if _capture_is_for_released_seat(locked, reg):
                _settle_capture_for_released_seat(locked, reg, resale_source)
                return

            # The member released this seat while the SumUp widget was still
            # payable. The capture is real, but restoring the seat would undo
            # their cancellation. Record that we hold their money and apply
            # the ordinary member-cancellation policy instead: full credit
            # outside the late window, or a durable 50% claim once the promoted
            # replacement pays inside it.
            if reg.status == "cancelled":
                reg.payment_confirmed = True
                reg.payment_date = timezone.now()
                reg.save(update_fields=["payment_confirmed", "payment_date"])

                credits = issue_cancellation_credits(reg, moment=reg.cancelled_at)
                if credits:
                    queue_member_cancellation(reg, credits)
                else:
                    settled = []
                    for replacement in resale_replacements:
                        # The promotion may have recorded an older pending
                        # checkout. The capture in hand is authoritative.
                        if replacement.resale_source_payment_id != locked.pk:
                            replacement.resale_source_payment = locked
                            replacement.save(update_fields=["resale_source_payment"])
                        settled.extend(
                            settle_pending_resale_credit(
                                replacement, source_registration=reg
                            )
                        )
                    queue_member_cancellation(
                        reg,
                        settled,
                        awaiting_resale=not bool(settled),
                    )
                logger.error(
                    "SumUp payment %s completed after member cancellation for "
                    "registration %s — seat not restored; cancellation policy "
                    "applied.",
                    locked.transaction_reference,
                    reg.id,
                )
                return

            # A no-show has already consumed the organiser's reserved place
            # under the ordinary attendance/cancellation policy.  A late card
            # capture is real money and remains attributable, but it must not
            # restore attendance and must not mint the curated-group failure
            # remedy reserved for innocent members whose promised group
            # disappeared.
            if reg.status == "no_show":
                reg.payment_confirmed = True
                reg.payment_date = timezone.now()
                reg.save(update_fields=["payment_confirmed", "payment_date"])
                open_booking_case(
                    BookingCase.Kind.CAPTURE_WITHOUT_SEAT,
                    payment=locked,
                    registration=reg,
                    detail=(
                        "Paid after the registration was marked no-show. "
                        "Attendance was not restored and no credit was issued: "
                        "decide on credit or refund."
                    ),
                )
                logger.error(
                    "SumUp payment %s completed after registration %s was marked "
                    "no-show — payment recorded, attendance not restored, and "
                    "no curated-group remedy issued.",
                    locked.transaction_reference,
                    reg.pk,
                )
                return

            # Selection can change while a SumUp widget is open.  The capture
            # is real and remains PAID in our audit row, but a stale/cancelled
            # curated group must never turn that capture into a seat.  The
            # helper compares the current roster/schedule digest with the
            # provisional certification and also rechecks active statuses.
            from crush_lu.services.curated_group_workflow import (
                registration_has_certified_payable_group,
            )

            if not registration_has_certified_payable_group(reg):
                credits = credit_registration_for_unavailable_curated_group(
                    reg,
                    payment=locked,
                )
                from crush_lu.services.curated_group_notifications import (
                    deliver_curated_group_notifications,
                    enqueue_remedy_notification,
                )

                enqueue_remedy_notification(reg, credits)
                transaction.on_commit(
                    partial(
                        deliver_curated_group_notifications,
                        registration_ids=[reg.pk],
                        kinds=["remedy"],
                    )
                )
                logger.error(
                    "SumUp payment %s completed for curated registration %s but "
                    "its group certification is no longer current — payment "
                    "recorded, seat NOT confirmed, full-value remedy issued.",
                    locked.transaction_reference,
                    reg.pk,
                )
                return

            # Re-validate at completion, not just at checkout creation. A member
            # can open the widget and then lose its ordinary direct-event seat
            # while payment is in flight. Curated waitlist/no-show exits were
            # handled above first: those captures have an automatic full-value
            # remedy rather than this legacy manual-refund path.
            if reg.status not in SEAT_HOLDING_STATUSES:
                open_booking_case(
                    BookingCase.Kind.CAPTURE_WITHOUT_SEAT,
                    payment=locked,
                    registration=reg,
                    detail=(
                        f"Paid while the registration was '{reg.status}', not "
                        "holding a seat. Seat not restored, no credit issued: "
                        "restore the seat, issue credit, or refund in the "
                        "provider dashboard."
                    ),
                )
                logger.error(
                    "SumUp payment %s completed for registration %s but it "
                    "no longer holds a seat (registration=%s, event_cancelled=%s) "
                    "— payment recorded, seat NOT restored, refund required.",
                    locked.transaction_reference,
                    reg.id,
                    reg.status,
                    reg.event.is_cancelled,
                )
                return

            # The seat must have been paid for at its CURRENT price. A widget
            # left open across an admin fee change captures the old amount, and
            # the fresh-checkout refactor removed the pre-payment price check
            # without leaving anything at completion -- so a stale-priced
            # payment bought the seat outright. Judged here, where the amount
            # actually captured is known.
            if locked.amount != reg.event.registration_fee:
                if requires_curated_group_certification(reg.event):
                    credits = credit_registration_for_unavailable_curated_group(
                        reg,
                        payment=locked,
                        note=(
                            "Full payment value returned because the event price "
                            "changed while the certified curated checkout was open."
                        ),
                    )
                    from crush_lu.services.curated_group_notifications import (
                        deliver_curated_group_notifications,
                        enqueue_remedy_notification,
                    )

                    enqueue_remedy_notification(reg, credits)
                    transaction.on_commit(
                        partial(
                            deliver_curated_group_notifications,
                            registration_ids=[reg.pk],
                            kinds=["remedy"],
                        )
                    )
                    logger.error(
                        "SumUp payment %s completed for curated registration %s "
                        "at %s %s after its certified price changed to %s EUR — "
                        "seat NOT confirmed; full-value remedy issued.",
                        locked.transaction_reference,
                        reg.pk,
                        locked.amount,
                        locked.currency,
                        reg.event.registration_fee,
                    )
                    return
                open_booking_case(
                    BookingCase.Kind.STALE_PRICE,
                    payment=locked,
                    registration=reg,
                    detail=(
                        f"Paid {locked.amount} {locked.currency}; the event fee "
                        f"is now {reg.event.registration_fee} EUR. Seat not "
                        "confirmed: ask for a top-up, issue credit or refund."
                    ),
                )
                logger.error(
                    "SumUp payment %s completed for registration %s at %s %s but "
                    "the event fee is now %s EUR — payment recorded, seat NOT "
                    "confirmed, refund or top-up required.",
                    locked.transaction_reference,
                    reg.id,
                    locked.amount,
                    locked.currency,
                    reg.event.registration_fee,
                )
                return

            if reg.status != "confirmed" or not reg.payment_confirmed:
                reg.payment_confirmed = True
                reg.payment_date = timezone.now()
                # Never walk "attended" back to "confirmed". A pending seat can
                # be scanned at the door while its payment is still settling
                # (that is the whole point of admitting pending at check-in), and
                # downgrading here would drop a person who physically attended
                # out of every attended-only report, the lobby and the recap --
                # while checked_in_at still says they were there.
                if reg.status != "attended":
                    reg.status = "confirmed"
                reg.save()
                resale_credits = settle_pending_resale_credit(
                    reg, source_registration=resale_source
                )
                if resale_credits:
                    queue_member_cancellation(
                        resale_source or reg,
                        resale_credits,
                        recipient_user=resale_credits[0].user,
                    )
                _generate_checkin_token(reg)
                logger.info("Confirmed EventRegistration %s via SumUp", reg.id)

                # The payment-pending email promises "you'll receive a
                # confirmation email once payment is received" -- nothing was
                # keeping that promise, so a paying customer heard nothing.
                # on_commit, because this runs inside the atomic block above and
                # the mail must not go out if the transaction rolls back. It sits
                # inside the idempotency guard, so the browser return racing
                # SumUp's callback still sends exactly one.
                queue_registration_confirmation(reg)

        elif (
            locked.purpose == PaymentTransaction.Purpose.PREMIUM_MEMBERSHIP
            and locked.premium_membership
        ):
            pm = locked.premium_membership

            # Re-validate the allowlist at completion, exactly as the seat
            # branch above re-validates the registration. Blocking checkout
            # creation is not enough on its own: a tester who opened a checkout
            # and was de-selected while it was in flight still holds a payable
            # widget, and granting here would hand them the permanent coach
            # assignment that de-selection was meant to prevent.
            #
            # Same contract as every other refusal in this function -- SumUp has
            # already captured the money, so the transaction stays PAID because
            # dropping it would lose the only record of a real charge. What we
            # refuse to do is grant Premium. Logged at error level because it
            # needs a human: refund, or re-select the member if the de-selection
            # was the mistake.
            if _premium_purchase_refused(pm, lock=True):
                logger.error(
                    "SumUp payment %s completed for PremiumMembership %s "
                    "(user=%s, coach=%s) but the buyer is no longer a selected "
                    "beta tester — payment recorded, Premium NOT granted, "
                    "refund or re-selection required.",
                    locked.transaction_reference,
                    pm.id,
                    pm.user_id,
                    pm.coach_id,
                )
                _queue_premium_recovery_case(
                    locked,
                    (
                        PremiumPaymentRecoveryCase.Reason.BETA_REVOKED
                        if pm.status == "pending"
                        else premium_recovery.reason_for_membership_status(pm.status)
                    ),
                )
                return

            if pm.status != "pending":
                # Already active (duplicate capture) or cancelled first.
                logger.error(
                    "SumUp payment %s completed for PremiumMembership %s "
                    "(user=%s, status=%s) — payment recorded, NOT applied, "
                    "manual refund review required.",
                    locked.transaction_reference,
                    pm.id,
                    pm.user_id,
                    pm.status,
                )
                _queue_premium_recovery_case(
                    locked, premium_recovery.reason_for_membership_status(pm.status)
                )
            else:
                # No pre-setting of payment_confirmed/payment_date here.
                # ``confirm()`` sets both itself on success, and on failure it
                # raises *before* its own save(), so assigning them first only
                # ever produced in-memory values that were silently discarded —
                # which read like the money had been recorded on the membership
                # when it had not. The charge is recorded on this
                # PaymentTransaction either way; that is the money's home.
                try:
                    pm.confirm()
                    logger.info("Confirmed PremiumMembership %s via SumUp", pm.id)
                    # SumUp has captured the money, but this still runs inside
                    # the transaction recording the entitlement. Send only after
                    # it commits, and keep mail delivery incapable of changing
                    # the already-captured payment's outcome.
                    transaction.on_commit(
                        lambda payment=locked: _send_premium_membership_receipt_safely(
                            payment
                        )
                    )
                    # #925: this capture is the membership's payment, so no
                    # other checkout of it may take a second one.
                    # robust: the entitlement is committed; a failing cleanup
                    # must not 500 the return/webhook (the tick retries it).
                    # Its deadline is taken now, so the receipt above spends
                    # from the same request budget.
                    transaction.on_commit(
                        lambda membership=pm, deadline=premium_recovery.request_deadline(): (
                            premium_recovery.close_after_activation_safely(
                                membership, deadline
                            )
                        ),
                        robust=True,
                    )
                except Exception as exc:
                    # Any failure, not only the two confirm() raises on purpose
                    # (#1164): confirm() runs in its own atomic block, so its
                    # writes are undone and this transaction is still usable.
                    # Letting an unexpected error escape rolled PAID back, so a
                    # captured charge had no record and no recovery case, and
                    # the member's return page answered 500. If the case below
                    # cannot be written either, that error does escape and the
                    # next return or webhook retries the whole capture.
                    #
                    # Same contract as the event-registration branch above:
                    # SumUp has already captured the money by the time this
                    # runs, so the transaction stays PAID — dropping it would
                    # lose the only record of a real charge. What we refuse to
                    # do is grant Premium.
                    #
                    # confirm() raises for two distinct reasons, and the
                    # remedies differ: the chosen coach filled up while the
                    # payment was in flight (reassign the member to a coach with
                    # capacity — that keeps the sale), or the request stopped
                    # being pending mid-flight, i.e. it was cancelled (refund).
                    # Both need a human, so this is logged at error level with
                    # the same "payment recorded, NOT granted" phrasing the
                    # seat path uses, and carries the ids needed to act on it.
                    logger.error(
                        "SumUp payment %s completed for PremiumMembership %s "
                        "(user=%s, coach=%s) but it could not be confirmed: %s "
                        "— payment recorded, Premium NOT granted, coach "
                        "reassignment or refund required.",
                        locked.transaction_reference,
                        pm.id,
                        pm.user_id,
                        pm.coach_id,
                        exc,
                        # The traceback only for an error nobody planned for.
                        exc_info=not isinstance(
                            exc, (ValueError, CrushProfile.DoesNotExist)
                        ),
                    )
                    # confirm() re-reads status under its own lock: ask the DB
                    # why it refused (still pending = coach full).
                    status = (
                        PremiumMembership.objects.filter(pk=pm.pk)
                        .values_list("status", flat=True)
                        .first()
                    )
                    _queue_premium_recovery_case(
                        locked,
                        (
                            premium_recovery.reason_for_membership_status(status)
                            if isinstance(exc, ValueError)
                            else PremiumPaymentRecoveryCase.Reason.OTHER
                        ),
                        detail=str(exc),
                    )

        elif locked.purpose == PaymentTransaction.Purpose.DONATION:
            # A donation buys nothing revocable — there is no seat to re-validate
            # and no membership to grant, so unlike the two branches above this
            # one cannot fail in a way that needs a refund. It only marks the
            # badge. Guarded on the current value so a repeat donation does not
            # rewrite a row that already says the same thing; the enclosing
            # PAID check already makes the whole block run once per checkout.
            #
            # LOCK ORDER: PaymentTransaction (locked at the top of this
            # function) before CrushProfile. account_merge.merge_accounts takes
            # the same two in the same order, and it must stay that way — the
            # two of them taking them in opposite orders is an ABBA cycle that
            # PostgreSQL breaks by aborting one transaction, which here would be
            # a payment callback dying mid-confirmation. select_for_update
            # rather than a plain read because the save() below locks the row
            # anyway; taking the lock at the read closes the window in which a
            # merge could see a stale False and delete the profile.
            profile = (
                CrushProfile.objects.select_for_update()
                .filter(user_id=locked.user_id)
                .first()
                if locked.user_id
                else None
            )
            if profile is None:
                # Paid, and there is nowhere to put what it bought. The badge
                # lives on CrushProfile, and my_events -- which renders the
                # donation card -- only requires a login.
                #
                # The product question this used to leave open is now answered:
                # create_sumup_donation_checkout refuses a member without a
                # profile before SumUp is ever asked for a checkout, so the
                # ordinary route into this branch is closed. What remains is the
                # narrow race -- a checkout opened while the profile existed and
                # paid after it was deleted -- plus any transaction created
                # before that gate shipped.
                #
                # So this stays, and stays at error level. The money is
                # recorded; what must not happen is it passing in silence, and
                # a branch that should now be unreachable is exactly the kind
                # that must say so loudly when it is not.
                logger.error(
                    "%s donation %s completed for user %s but they have no "
                    "CrushProfile — payment recorded, Community Supporter NOT "
                    "granted, manual follow-up required.",
                    locked.get_provider_display(),
                    locked.transaction_reference,
                    locked.user_id,
                )
            elif not profile.is_community_supporter:
                profile.is_community_supporter = True
                profile.save(update_fields=["is_community_supporter"])
                logger.info(
                    "Granted Community Supporter badge to user %s via %s donation %s",
                    locked.user_id,
                    locked.get_provider_display(),
                    locked.transaction_reference,
                )

            # A donation is still a completed payment when the supporter badge
            # cannot be granted (a legacy row whose profile was deleted), so the
            # receipt belongs to the captured transaction, not to that optional
            # profile update. Re-entry is impossible: _apply_paid_checkout
            # returns early when the locked row is already PAID, so the browser
            # return racing SumUp's callback cannot receipt the same donation
            # twice.
            transaction.on_commit(
                lambda payment=locked: _send_donation_receipt_safely(payment)
            )

        elif locked.purpose == PaymentTransaction.Purpose.FOUNDER_CONTRIBUTION:
            # The founders' campaign (crush_lu/models/founders.py). Like a
            # donation it grants nothing that needs locking: the badge, the
            # wall and the progress bar all read the payment's PAID status.
            # A limited tier can end up one place over when a checkout outlived
            # its hold; the money is still taken, staff decide.
            contribution = (
                FounderContribution.objects.select_related("tier")
                .filter(payment=locked)
                .first()
            )
            if contribution is None:
                logger.error(
                    "Founder payment %s was captured but has no contribution "
                    "row; manual follow-up required.",
                    locked.transaction_reference,
                )
            else:
                tier = contribution.tier
                if tier.places_limit is not None:
                    paid = FounderContribution.objects.filter(
                        tier=tier, payment__status=PaymentTransaction.Status.PAID
                    ).count()
                    if paid > tier.places_limit:
                        logger.warning(
                            "Founder tier %s now has %s paid contributions for "
                            "%s places (payment %s); staff review.",
                            tier.pk,
                            paid,
                            tier.places_limit,
                            locked.transaction_reference,
                        )
                # Premium starts now; the coach comes at the onboarding step
                # or from the waitlist (services/founder_premium). A failure
                # here must not undo the captured payment.
                from crush_lu.services.founder_premium import start_founder_premium

                try:
                    with transaction.atomic():
                        start_founder_premium(contribution)
                except Exception:
                    logger.exception(
                        "Founder payment %s captured but Premium could not be "
                        "started; staff follow-up required.",
                        locked.transaction_reference,
                    )
            transaction.on_commit(
                lambda payment=locked: _send_founder_receipt_safely(payment)
            )


def describe_sumup_failure(data):
    """Say, in words, why SumUp did not pay a checkout.

    SumUp's own dashboard shows a failed online payment as nothing but "Échec"
    and a struck-through amount, which is where every "why did our test payment
    fail?" investigation starts and stops. The detail it does not show is in the
    checkout resource: each card attempt is an entry in ``transactions``, with
    its own status and — when the acquirer supplies one — a decline code.

    Returns a one-line summary suitable for the Coach Panel. Defensive about
    shape throughout: this runs on a live provider payload during a payment, and
    a KeyError here would be a 500 on somebody's checkout.
    """
    if not isinstance(data, dict):
        return ""

    status = (data.get("status") or "").upper() or "UNKNOWN"
    parts = [f"SumUp reports the checkout as {status}"]

    transactions = data.get("transactions")
    if isinstance(transactions, list) and transactions:
        for tx in transactions:
            if not isinstance(tx, dict):
                continue
            attempt = (tx.get("status") or "UNKNOWN").upper()
            # SumUp is not consistent about which of these it populates, and
            # the useful one differs by decline type, so take whichever came.
            detail = next(
                (
                    str(tx[key])
                    for key in (
                        "failure_reason",
                        "error_message",
                        "message",
                        "auth_code",
                    )
                    if tx.get(key)
                ),
                "",
            )
            summary = f"attempt {attempt}"
            if detail:
                summary += f" ({detail})"
            parts.append(summary)
    else:
        # No transactions array at all means no card was ever submitted: the
        # checkout expired, or we deactivated it. Worth stating outright,
        # because it rules out the card and points back at us.
        parts.append("no card attempt was recorded against it")

    return "; ".join(parts)


def _count_failed_attempts(data):
    """How many cards SumUp says were submitted against this checkout and refused.

    One definition of "refused", shared by the question "did anything fail?"
    and the question "has anything failed since last time?" — they must not be
    able to disagree about what counts.
    """
    if not isinstance(data, dict):
        return 0
    transactions = data.get("transactions")
    if not isinstance(transactions, list):
        return 0
    return sum(
        1
        for tx in transactions
        if isinstance(tx, dict)
        and (tx.get("status") or "").upper() not in ("SUCCESSFUL", "PAID", "PENDING")
    )


def _has_unsuccessful_attempt(data):
    """Did a card get submitted against this checkout and not go through?

    Kept separate from the status check because SumUp answers "was it paid?"
    and "was a card refused?" independently: a declined attempt leaves the
    checkout PENDING so the customer can retry, which is why a decline never
    showed up anywhere on our side.
    """
    return _count_failed_attempts(data) > 0


def _record_pending_failure(tx_obj, reason, data):
    """Write a decline against a checkout that is still open, under a lock.

    Blind writes lose a race here that they must not lose. The widget's poll
    and its failure report are deliberately allowed to ask SumUp at the same
    time (they hold separate throttle slots so the poll cannot starve the
    report), so a report holding a PENDING payload can be overtaken mid-call by
    a poll that comes back PAID and applies it. Persisting without re-reading
    then puts a failure reason and a superseded payload back onto a row that
    has just been paid — precisely the state ``_apply_paid_checkout`` clears,
    reintroduced through the back door.

    Returns True when the reason itself changed, i.e. when there is something
    new to say about this payment rather than merely a fresher payload.
    """
    with transaction.atomic():
        locked = PaymentTransaction.objects.select_for_update().get(pk=tx_obj.pk)
        # Re-read, not the caller's copy: the whole point is that it may be
        # stale by now.
        if locked.status != PaymentTransaction.Status.PENDING:
            logger.info(
                "Discarded a late SumUp decline for checkout %s — the row is "
                "%s now, so the attempt it describes has been superseded.",
                tx_obj.sumup_checkout_id,
                locked.status,
            )
            return False
        # Rewrite SumUp's half, keep the widget's. Replacing the whole field
        # dropped the record of what the customer had been shown, and moved the
        # attempt marker off the back of a refresh that learned nothing new.
        previous_provider, notes = _split_failure_reason(locked.failure_reason)
        combined = _join_failure_reason(reason, notes)
        if combined == locked.failure_reason and data == locked.raw_response:
            return False

        changed = reason != previous_provider
        locked.failure_reason = combined
        locked.raw_response = data
        locked.save(update_fields=["failure_reason", "raw_response", "updated_at"])
        return changed


def _record_terminal_failure(tx_obj, sumup_status, data):
    """Close a checkout SumUp reports as dead, under a lock.

    Same guard as the other two write paths, and it matters most here because
    this one moves ``status``. A checkout we deactivated ourselves comes back
    from SumUp as FAILED — that is what deactivation looks like from outside —
    so a poll still in flight when the member opens a replacement would
    otherwise reset the row from CANCELLED to FAILED and replace our own
    account of the supersession with a generic one.

    Returns True when the row was closed here.
    """
    with transaction.atomic():
        locked = PaymentTransaction.objects.select_for_update().get(pk=tx_obj.pk)
        if locked.status != PaymentTransaction.Status.PENDING:
            logger.info(
                "Late SumUp %s for checkout %s ignored — already %s locally.",
                sumup_status,
                tx_obj.sumup_checkout_id,
                locked.status,
            )
            return False

        locked.status = PaymentTransaction.Status.FAILED
        locked.raw_response = data
        # SumUp's half only; the widget's record of what the customer was shown
        # survives into the closed row, where a coach reading it back wants both.
        _provider, notes = _split_failure_reason(locked.failure_reason)
        locked.failure_reason = _join_failure_reason(
            describe_sumup_failure(data), notes
        )
        locked.save(
            update_fields=["status", "raw_response", "failure_reason", "updated_at"]
        )
        # The caller logs from tx_obj, so give it the values that were stored.
        tx_obj.status = locked.status
        tx_obj.failure_reason = locked.failure_reason
        return True


# ``failure_reason`` carries two things with different lifetimes: SumUp's
# account of the attempts, which a refresh legitimately rewrites in place, and
# the widget's own wording for a failure the customer has already been shown,
# which is a one-off record. One string is right for reading them — the Coach
# Panel wants both — but they must not overwrite each other, and only the first
# may move the attempt marker. Re-deriving the provider half was silently
# discarding the widget half AND moving the marker, which told the page a fresh
# card had been refused when nothing had happened but a refresh.
WIDGET_NOTE_SEPARATOR = "\n— widget: "
# What separates one widget note from the next. Nothing is counted from it —
# the attempt marker is the provider's count alone — so this is only for
# reading the notes back in the Coach Panel.
NOTE_JOIN = " | "

# Which statuses a widget failure note may still be written onto.
#
# FAILED belongs here, and leaving it out cost us the only record of WHY a card
# was refused. `report_sumup_widget_failure` asks SumUp first and writes the
# note second, so when SumUp has already declared the checkout FAILED — the
# ordinary case for a declined card — the sync marked the row FAILED and the
# note was then discarded as "the payment is failed now". The widget's wording
# is frequently the only account of the decline in existence: SumUp's checkout
# resource returns a bare FAILED with no `failure_reason`, `error_message` or
# `auth_code` (measured against live refusals on 2026-08-07, where the sole
# difference between a refused and an approved attempt was the auth code).
#
# PAID and REFUNDED stay out, which is the point of the guard: an in-flight
# poll can apply a successful payment between this request's SumUp read and
# this save, and stamping a failure note onto a row `_apply_paid_checkout` has
# just cleared would describe a payment that went through as one that did not.
# CANCELLED stays out too — its `failure_reason` is the "superseded by a newer
# checkout" text, and no card was charged against it to have a decline to note.
_NOTEABLE_STATUSES = frozenset(
    {
        PaymentTransaction.Status.PENDING,
        PaymentTransaction.Status.FAILED,
    }
)


def _split_failure_reason(text):
    """Return (SumUp's account, the widget's own notes)."""
    provider, _sep, notes = (text or "").partition(WIDGET_NOTE_SEPARATOR)
    return provider, notes


def _join_failure_reason(provider, notes):
    if not notes:
        return provider
    return f"{provider}{WIDGET_NOTE_SEPARATOR}{notes}"


def attempt_marker(tx_obj):
    """How many refused attempts SUMUP has recorded against this checkout.

    A count, and only of SumUp's own record. Three earlier versions of this
    tried to fold in what the widget had reported, so that a decline the SDK
    saw before SumUp recorded it would still be visible — and every one of them
    broke, because the server cannot tell whether a widget report and a
    provider record that arrives later are the same refused card or two of
    them. Counting reports made a duplicated callback look like a second card;
    hashing the reason made a rewording look like one.

    So it does not try. This is a plain, monotonic count of what the provider
    says, which is unambiguous. Reconciling it with a failure the widget
    already displayed is the page's job — only the page knows which failures it
    has shown, and it knows that without asking anyone.
    """
    provider_failures = _count_failed_attempts(tx_obj.raw_response)
    return str(provider_failures) if provider_failures else ""


def _append_widget_note(tx_obj, note):
    """Add the widget's own wording to a payment that has not completed.

    Locked and re-read for the same reason ``_record_pending_failure`` is, and
    it is a separate write so it needs its own guard: an in-flight poll can
    apply a successful payment between this request's SumUp read and this save,
    and an unlocked write would then stamp a failure note onto a row
    ``_apply_paid_checkout`` had just cleared. Locking only the first of the two
    writes closed half the hole.

    Returns True when the note was recorded.
    """
    with transaction.atomic():
        locked = PaymentTransaction.objects.select_for_update().get(pk=tx_obj.pk)
        if locked.status not in _NOTEABLE_STATUSES:
            logger.info(
                "Discarded a widget failure note for checkout %s — the payment "
                "is %s now.",
                tx_obj.sumup_checkout_id,
                locked.status,
            )
            return False

        # Into the widget's half, leaving SumUp's alone. One checkout can absorb
        # several refused cards, so notes accumulate; the tail is kept because
        # the most recent attempt is the one being investigated. Truncating the
        # notes rather than the whole field is what stops a long history eating
        # the separator and taking SumUp's account with it.
        provider, notes = _split_failure_reason(locked.failure_reason)
        notes = f"{notes}{NOTE_JOIN}{note}" if notes else note
        locked.failure_reason = _join_failure_reason(provider, notes[-1000:])
        locked.save(update_fields=["failure_reason", "updated_at"])
        return True


def _report_capture_on_closed_checkout(tx_obj):
    """Shout when SumUp took money on a checkout we already closed.

    While online payments are paused, a checkout SumUp would not close is
    closed on our side only (``SumUpClient.deactivate_checkout``). If SumUp
    still lets that old link be paid, the webhook or return page lands here on
    a CANCELLED row, which nothing else would look at again. The money is not
    applied automatically: the seat may already be paid in cash, so a human
    decides between applying it and refunding. Asks SumUp only for rows a
    member or SumUp just pointed at, so it costs one read per callback.
    """
    if not tx_obj.sumup_checkout_id:
        return ""
    try:
        data = SumUpClient().get_checkout(tx_obj.sumup_checkout_id)
    except SumUpError:
        return ""
    sumup_status = (data.get("status") or "").upper()
    if sumup_status in ("PAID", "SUCCESSFUL"):
        logger.error(
            "[PAYMENTS-PAUSED] SumUp captured checkout %s (%s, %s EUR) after it "
            "was closed on our side; refund it or record it by hand",
            tx_obj.sumup_checkout_id,
            tx_obj.transaction_reference,
            tx_obj.amount,
        )
    return sumup_status


def _sync_or_report_closed_checkout(tx_obj):
    """The webhook's and return page's sync, plus the closed-checkout alarm."""
    if tx_obj.status == PaymentTransaction.Status.CANCELLED:
        return _report_capture_on_closed_checkout(tx_obj)
    return _sync_checkout_with_sumup(tx_obj)


def _sync_checkout_with_sumup(tx_obj):
    """Re-read the checkout from SumUp and apply whatever it reports.

    Every path that can mark a payment complete funnels through here, so no
    caller has to be trusted — both the webhook and the return URL are public,
    unauthenticated endpoints.

    Returns the status SumUp reported, or "" when it could not be asked at all
    — because it was unreachable, or because the row was already settled and
    there was nothing to ask. Callers that report to a human need to tell "we
    checked and nothing changed" apart from "we never got an answer"; without
    a return value, an outage looked exactly like a clean verification.
    """
    if tx_obj.status != PaymentTransaction.Status.PENDING:
        return ""

    try:
        data = SumUpClient().get_checkout(tx_obj.sumup_checkout_id)
    except SumUpError as exc:
        logger.warning(
            "SumUp verification failed for checkout %s: %s",
            tx_obj.sumup_checkout_id,
            exc,
        )
        return ""

    sumup_status = (data.get("status") or "").upper()
    if sumup_status in ("PAID", "SUCCESSFUL"):
        _apply_paid_checkout(tx_obj, data)
    elif sumup_status in ("FAILED", "CANCELLED", "EXPIRED"):
        # Locked and re-read like the other two write paths. This was the last
        # one still writing a stale in-memory row, and a full save() at that —
        # so it overwrote every field, not just its own. The interleaving that
        # bites: a poll reads the row as PENDING, the member opens a
        # replacement checkout (which locks the row, deactivates this checkout
        # at SumUp and records CANCELLED with our own supersession note), then
        # SumUp answers this poll with FAILED — because it was just deactivated
        # — and the stale save puts the row back to FAILED with a generic
        # reason, erasing the record of what actually happened.
        if _record_terminal_failure(tx_obj, sumup_status, data):
            logger.warning(
                "SumUp checkout %s (%s) ended %s: %s",
                tx_obj.sumup_checkout_id,
                tx_obj.transaction_reference,
                sumup_status,
                tx_obj.failure_reason,
            )
    elif _has_unsuccessful_attempt(data):
        # Still PENDING at SumUp, but with card attempts recorded against it.
        # That is exactly what a *declined* card looks like: SumUp leaves the
        # checkout open so the customer can try another one, so the row stays
        # PENDING here too — closing it would kill a checkout that is still
        # payable. What changes is that the decline stops being invisible.
        # (A PENDING checkout with no attempts is just one nobody has paid yet;
        # there is nothing to say about it.)
        # Two separate questions, and _record_pending_failure decides both under
        # a lock. Whether there is anything NEW TO SAY is the summary changing;
        # whether the stored payload is STALE is the payload differing. SumUp
        # can return fresh diagnostic detail — a later timestamp, a code it did
        # not have before — under a summary that reads identically, and the
        # Coach Panel's "Raw provider response" claims to be the last thing
        # SumUp returned. Comparing rather than always writing matters because
        # this branch is re-entered every few seconds for a whole checkout.
        reason = describe_sumup_failure(data)
        if reason and _record_pending_failure(tx_obj, reason, data):
            # Only when the account of it actually changed — the log is for
            # someone reading back what happened, not a per-poll heartbeat.
            logger.info(
                "SumUp checkout %s (%s) is still open after a failed attempt: %s",
                tx_obj.sumup_checkout_id,
                tx_obj.transaction_reference,
                reason,
            )

    tx_obj.refresh_from_db()
    return sumup_status


def refresh_sumup_snapshot(tx_obj):
    """Re-read a checkout we have already settled, for its detail only.

    ``_sync_checkout_with_sumup`` returns immediately for any non-PENDING row,
    which is what stops a terminal row being re-applied — and it also means the
    Coach Panel's "Re-check with SumUp" did nothing whatsoever on a FAILED or
    CANCELLED payment while reporting that it had checked. Rows that failed
    before ``failure_reason`` existed could never be given one.

    So: fetch, record what SumUp says, change nothing else. ``status`` is not
    touched here on purpose. If SumUp reports a checkout PAID that we have
    written off, that is a discrepancy for a human to look at — quietly
    confirming a seat from an admin refresh is not this function's call to
    make, and the caller surfaces the mismatch instead.

    Returns SumUp's reported status, or "" if it could not be reached.
    """
    if not tx_obj.sumup_checkout_id:
        return ""

    try:
        data = SumUpClient().get_checkout(tx_obj.sumup_checkout_id)
    except SumUpError as exc:
        logger.warning(
            "SumUp refresh failed for checkout %s: %s", tx_obj.sumup_checkout_id, exc
        )
        return ""

    reported = (data.get("status") or "").upper()
    was = tx_obj.status
    with transaction.atomic():
        # The fourth writer, and the last one that was doing this unlocked. The
        # provider read above takes real time, and a reconciliation that loaded
        # this row as PENDING can apply PAID while it is in flight — clearing
        # the failure reason as it goes. Writing a diagnostic snapshot blind
        # then puts a failed payload and a reason back onto a payment that has
        # just been paid.
        locked = PaymentTransaction.objects.select_for_update().get(pk=tx_obj.pk)
        if locked.status != was:
            logger.info(
                "Discarded an admin refresh for checkout %s — the row moved "
                "from %s to %s while SumUp was being read.",
                tx_obj.sumup_checkout_id,
                was,
                locked.status,
            )
            tx_obj.refresh_from_db()
            return reported

        locked.raw_response = data
        if reported in ("PAID", "SUCCESSFUL"):
            # Don't describe a success as a failure. A checkout SumUp reports as
            # paid has nothing to explain, whatever our row says about it.
            locked.failure_reason = ""
        elif locked.status != PaymentTransaction.Status.CANCELLED:
            _provider, notes = _split_failure_reason(locked.failure_reason)
            locked.failure_reason = _join_failure_reason(
                describe_sumup_failure(data), notes
            )
        else:
            # A CANCELLED row carries a reason WE wrote — "superseded by a
            # newer checkout" — and SumUp has no idea that is what happened: it
            # reports a deactivated checkout as a plain FAILED with no card
            # attempt. Taking its wording here would replace the one sentence
            # that distinguishes a checkout we killed from a card a bank
            # refused, which is the whole reason CANCELLED exists as a separate
            # status. The snapshot still refreshes; only the account is ours.
            pass
        locked.save(update_fields=["raw_response", "failure_reason", "updated_at"])

    tx_obj.refresh_from_db()
    return reported


@csrf_exempt
@require_POST
def sumup_webhook(request):
    """
    Asynchronous webhook receiver for SumUp payment status notifications.
    Endpoint: POST /payments/sumup/webhook/

    The endpoint is public and unauthenticated, so the posted status is a
    *hint only* — it names a checkout to go and re-read. Acting on
    payload["status"] directly would let anyone confirm a registration, and
    mint themselves a check-in token, with a forged POST.
    """
    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return HttpResponse("Invalid payload", status=400)

    checkout_id = payload.get("id") or payload.get("checkout_id")
    if not checkout_id:
        return HttpResponse("Missing checkout_id", status=400)

    logger.info(
        "Received SumUp webhook for checkout %s with status %s",
        checkout_id,
        (payload.get("status") or payload.get("event_type") or "").upper(),
    )

    tx_obj = PaymentTransaction.objects.filter(sumup_checkout_id=checkout_id).first()
    if not tx_obj:
        logger.warning(
            "PaymentTransaction not found for SumUp checkout ID %s", checkout_id
        )
        return JsonResponse({"status": "ignored", "reason": "transaction not found"})

    _sync_or_report_closed_checkout(tx_obj)
    return JsonResponse({"status": "ok"})


def _payment_owner_ids(tx_obj):
    """Who this payment is FOR — not who happened to create the row.

    BOTH checkout creators let staff act for a member and stamp
    ``user=request.user``, so ``tx.user`` on a staff-opened checkout is the
    *staff* account, not the buyer. The linked registration or membership
    therefore wins outright wherever one exists; ``tx.user`` is the fallback
    only for unlinked rows that name nobody else.

    Including ``tx.user`` alongside the real owner outlived its usefulness the
    moment staff access could be revoked: a former staff member who once opened
    a checkout for someone kept a permanent, personal route to that member's
    widget and return page — including the Premium and coach disclosure — long
    after the ``is_staff`` bypass at the call sites stopped applying to them.
    Current staff are unaffected; they still pass via that bypass.

    Shared by the widget and the return page so the two cannot drift into
    disagreeing about who may see a payment.

    The answer is ``tx.owner_id()``: the buyer stamped at checkout creation,
    which outlives the registration (deleting one SET_NULLs the link, and the
    old link-only derivation then handed the payment to the staff opener).
    A buyer since merged into another account is followed to the account that
    survived, which is the only one that can still sign in -- a registration
    the merge moved still opens for the member who now holds it.
    """
    from crush_lu.models import AccountMerge

    owner_id = tx_obj.owner_id()
    return {owner_id, AccountMerge.surviving_user_id(owner_id)}


@csrf_exempt
def sumup_payment_return(request):
    """
    Return URL for a SumUp checkout.

    Two very different callers land here. The browser arrives by GET once the
    widget reports success. SumUp's platform *also* POSTs the checkout status
    server-to-server (user agent ReactorNetty, no session, no CSRF token) —
    that request was being rejected with 403, so a customer who closed the tab
    before the redirect never had their registration confirmed. Neither path
    trusts the request: both re-read the checkout from SumUp.
    """
    ref = request.GET.get("ref") or request.GET.get("checkout_reference")
    checkout_id = request.GET.get("checkout_id")

    tx_obj = None
    if ref:
        tx_obj = PaymentTransaction.objects.filter(transaction_reference=ref).first()
    elif checkout_id:
        tx_obj = PaymentTransaction.objects.filter(
            sumup_checkout_id=checkout_id
        ).first()

    if request.method == "POST":
        if not tx_obj:
            logger.warning(
                "SumUp return POST for unknown reference %s", ref or checkout_id
            )
            return JsonResponse(
                {"status": "ignored", "reason": "transaction not found"}
            )
        _sync_or_report_closed_checkout(tx_obj)
        return JsonResponse({"status": "ok"})

    # Everything below is the human-facing page, so the login gate applies here
    # rather than as a decorator — a decorator would bounce SumUp's POST to the
    # login form and silently drop the notification.
    if not request.user.is_authenticated:
        return redirect_to_login(request.get_full_path())

    # Ownership, not merely authentication. The reference is a short string
    # that travels in a URL — browser history, a shared link, a support ticket
    # — and this page now names the member's coach, so "somebody is logged in"
    # was enough to hand one member's Premium status and coach to another.
    # An unowned reference is answered exactly like an unknown one, so this
    # cannot be used to probe which references exist.
    if not tx_obj or (
        request.user.id not in _payment_owner_ids(tx_obj) and not request.user.is_staff
    ):
        if tx_obj:
            logger.warning(
                "User %s opened the SumUp return for transaction %s they do not own",
                request.user.id,
                tx_obj.transaction_reference,
            )
        messages.error(request, _("Payment transaction reference not found."))
        return redirect("crush_lu:home")

    _sync_or_report_closed_checkout(tx_obj)
    # The sync writes a separately locked row, so re-read the status the
    # response below reports.
    tx_obj.refresh_from_db()

    # This route lives OUTSIDE i18n_patterns (urls_crush.py), so there is no
    # /fr/ or /de/ prefix for LocaleMiddleware to read and it falls back to the
    # language cookie or Accept-Language. Django only sets that cookie from the
    # set_language view, so a member who browsed in French without ever
    # touching the language switcher can still reach this page in English.
    #
    # NOT get_user_preferred_language. That one is profile-first, which is
    # right for email and wrong here: preferred_language is default="en" and
    # non-blank, so preferring it pins English on everyone who never opened
    # the setting. Using it here made this page WORSE than no override at all
    # — measured, for a default-profile member sending Accept-Language: fr it
    # turned a French message and a /fr/ redirect into English and /en/.
    # get_onscreen_language reads a stored "en" as "no answer" and defers to
    # the request, while still honouring an explicit de/fr choice.
    #
    # The redirects stay inside the override deliberately: reverse() picks the
    # language prefix from the active language, so this is also what stops a
    # translated confirmation from landing on an English page.
    lang = get_onscreen_language(user=request.user, request=request)
    with override(lang):
        if request.user.id not in _payment_owner_ids(tx_obj):
            return _sumup_return_staff_response(request, tx_obj)
        return _sumup_return_response(request, tx_obj)


def _sumup_return_staff_response(request, tx_obj):
    """Staff opening a member's return page (#1079): the member copy ("your
    spot is reserved… retry below", "You're Premium") and the member pages
    (event detail looks up the *viewer's* registration) describe someone
    else, so staff get the status and the transaction's admin page."""
    messages.info(
        request,
        _("This checkout belongs to another member. Payment status: %(status)s.")
        % {"status": tx_obj.get_status_display()},
    )
    from crush_lu.admin import crush_admin_site

    # Only (logged-in, hence active) staff reach this, and
    # crush_admin_site.has_permission admits every active staff member.
    model_admin = crush_admin_site._registry.get(PaymentTransaction)
    if model_admin is not None and model_admin.has_view_permission(request, tx_obj):
        return redirect("crush_admin:crush_lu_paymenttransaction_change", tx_obj.pk)
    # Decision E: staff without PaymentTransaction view access (the change
    # page would 403) land on the admin index instead.
    return redirect("crush_admin:index")


def _sumup_return_response(request, tx_obj):
    """Messages + destination for the human-facing return, under the caller's
    activated language. Split out only so the ``override`` block above stays
    readable — every path here returns a redirect."""
    if tx_obj.status == PaymentTransaction.Status.PAID:
        open_cases = PremiumPaymentRecoveryCase.objects.filter(
            payment=tx_obj, status=PremiumPaymentRecoveryCase.Status.OPEN
        )
        # A staff-only case (premium_recovery.STAFF_ONLY_Q) tells the member
        # nothing definitive: neither "not applied" nor "completed".
        recovery_case = open_cases.exclude(premium_recovery.STAFF_ONLY_Q).exists()
        if not open_cases.exists():
            # #925: no "completed successfully" next to the D1 warning.
            messages.success(request, _("Payment completed successfully! Thank you."))
        if tx_obj.event_registration:
            # event_detail 404s an unpublished event (#1079).
            if not tx_obj.event_registration.event.is_published:
                return redirect("crush_lu:my_events")
            # The route is events/<int:event_id>/ — passing pk raises
            # NoReverseMatch, and it fires *after* the payment is recorded, so
            # the user sees a 500 on a purchase that actually succeeded.
            return redirect(
                "crush_lu:event_detail", event_id=tx_obj.event_registration.event.pk
            )
        elif tx_obj.purpose == PaymentTransaction.Purpose.PREMIUM_MEMBERSHIP:
            # The hub's Premium badge is not reachable on the one page-load
            # that matters most. premium_choose_coach requires a profile but
            # NOT a CrushConnectMembership, so buying before finishing Connect
            # onboarding is a supported path — and _hub_access_blocker bounces
            # exactly that member straight back out of the hub (to the wizard,
            # or to the teaser without LuxID) before the badge is rendered.
            # A message survives the redirect chain and lands wherever they
            # end up, so the confirmation is not conditional on onboarding.
            pm = tx_obj.premium_membership  # None once deleted (#925 case)
            if pm:
                pm.refresh_from_db()
            if recovery_case:
                # #925 D1, first: a duplicate capture finds pm active.
                messages.warning(request, premium_recovery.member_notice(tx_obj))
            elif pm and pm.status == "active":
                # Only claim Premium once confirm() actually granted it. When
                # the coach filled up mid-flight the charge is real but the
                # entitlement is not (see _apply_paid_checkout) — telling that
                # member they are Premium would be a lie the hub then denies.
                #
                # Reads the CURRENT assignment, not pm.coach. This URL is
                # replayable from history long after the purchase, and both
                # CrushProfile.assigned_coach and PremiumMembership.coach are
                # editable in the admin — reassigning a member to a coach with
                # capacity is the documented remedy when confirm() fails. Two
                # fields meant the message could name the purchase-time coach
                # while the hub it redirects to named the current one, telling
                # the member two different coaches on one page-load. The hub
                # renders profile.assigned_coach, so this reads the same field
                # and the two cannot disagree.
                member_profile = getattr(pm.user, "crushprofile", None)
                coach_user = getattr(
                    getattr(member_profile, "assigned_coach", None), "user", None
                )
                coach_name = (
                    (coach_user.get_full_name() or coach_user.username)
                    if coach_user
                    else ""
                )
                if coach_name:
                    messages.success(
                        request,
                        _("You're Premium — your coach is %(name)s.")
                        % {"name": coach_name},
                    )
                else:
                    messages.success(request, _("You're now a Premium member."))
            elif not open_cases.exists():
                # A staff-only case (above) says nothing definitive here either.
                # PAID but not granted. Three ways to get here and they are all
                # the same to the customer: the coach filled up mid-flight, the
                # request stopped being pending, or the buyer is no longer a
                # selected tester. _apply_paid_checkout logs each at error level
                # for a human, but until now this page said only "Payment
                # completed successfully" and dropped them on the hub with
                # nothing to show for it -- the charge is real, so silence here
                # reads as a purchase that worked.
                #
                # Deliberately vague about the cause: the remedies differ
                # (refund, coach reassignment, re-selection) and none of them is
                # the member's to action. What they need is to know the money
                # moved and that they did not get what they paid for.
                #
                # It does NOT say "our team has been notified". The only signal
                # this path emits is logger.error, which lands in App Insights
                # as an ordinary trace on a SUCCESSFUL request -- and
                # infra/alerts.bicep alerts on failed requests, server
                # exceptions, response time and availability, none of which this
                # trips. Nothing pages anyone and no work item exists, so
                # promising proactive contact would be false, and worse, it
                # would talk the member out of the one action that actually
                # reaches a human.
                messages.warning(
                    request,
                    _(
                        "Your payment went through, but we could not activate "
                        "your Premium membership yet. Please contact "
                        "support@crush.lu and we will sort it out."
                    ),
                )
            return redirect("crush_lu:crush_connect_hub")
        elif tx_obj.purpose == PaymentTransaction.Purpose.DONATION:
            # A donation has neither an event_registration nor a
            # premium_membership, so before this branch existed it fell past
            # both and landed on the public home page -- the one page that
            # shows a donor nothing about what they just bought, and not a page
            # any of them was on when they started.
            #
            # my_events, not dashboard. Both render the support card, but
            # dashboard is @crush_login_required *and* redirects to
            # create_profile when the profile is missing, which is the same
            # trap the Premium branch above documents: bounced off the landing
            # page before the thing you paid for is rendered. my_events needs
            # only a login, so it holds for every donor the checkout gate lets
            # through -- and it is where the freshly granted Community
            # Supporter badge and thank-you state now show.
            return redirect("crush_lu:my_events")
    else:
        # A non-PAID event checkout used to land here too, and this branch
        # sent it to home with no link back to the event it was paying for
        # (#4-05) -- the seat is still reserved (pending stays reserved until
        # the event's own cleanup, this view never cancels it), so home was
        # simply the wrong page, not a safer one. Every other purpose
        # (premium, donation, unlinked) keeps the pre-existing behaviour.
        if tx_obj.event_registration:
            registration = tx_obj.event_registration
            # A registration cancelled after checkout started (event_cancel
            # sets status="cancelled" without touching this transaction) is
            # no longer payable, and create_sumup_event_checkout refuses a
            # retry the same way — so the copy must not promise a reserved
            # spot or a retry the endpoint will reject (Codex finding,
            # UX Wave 3 · WP8 follow-up).
            if registration.payment_confirmed:
                messages.success(request, _("This registration is already paid."))
            elif (
                registration.event.is_published
                and registration_is_payable(registration, registration.event)
                and sumup_payments_paused()
            ):
                # The card retry is gone while payments are paused; the
                # verification above still ran, only the advice changes.
                messages.warning(
                    request,
                    _(
                        "Your card payment was not completed. Your spot is "
                        "reserved — please pay in cash at the door."
                    ),
                )
            elif registration.event.is_published and registration_is_payable(
                registration, registration.event
            ):
                messages.warning(
                    request,
                    _(
                        "Your payment is still pending or was not completed. "
                        "Your spot is reserved — you can retry payment below."
                    ),
                )
            else:
                messages.warning(request, _("Payment is pending or was not completed."))
            if not registration.event.is_published:
                # Unpublished mid-checkout (#1079): event_detail would 404 and
                # drop the message above, and there is no retry to point at.
                return redirect("crush_lu:my_events")
            return redirect("crush_lu:event_detail", event_id=registration.event.pk)
        messages.warning(request, _("Payment is pending or was not completed."))

    return redirect("crush_lu:home")


@login_required
@require_GET
def sumup_widget_status(request, checkout_id):
    """Has this checkout resolved yet? Polled by the widget after 3DS.

    The card widget does not reliably announce the end of a 3-D Secure
    challenge. SumUp's own guidance for widget integrations is that
    ``onResponse`` emits ``auth-screen`` when the challenge *starts*, and that
    the final result must then be read back from the checkout resource on the
    server — the SDK is not the source of truth once the bank takes over.
    Without that second half, a customer who completed 3DS sat on the payment
    page forever: the widget had nothing more to say, and the page had no other
    way to learn the payment had gone through.

    Answers from our row after re-reading SumUp, so it can never be talked into
    a "paid" it has not verified. Side effects are the webhook's, deliberately:
    a payment that completed while the browser was stuck on the challenge is
    applied here — seat confirmed, ticket issued — rather than waiting for a
    callback that may never come.
    """
    tx_obj = get_object_or_404(PaymentTransaction, sumup_checkout_id=checkout_id)
    if request.user.id not in _payment_owner_ids(tx_obj) and not request.user.is_staff:
        raise Http404("No payment found.")

    # Bound the provider calls: the browser owns the polling interval, so the
    # ceiling has to live here. A throttled answer costs nothing — it is read
    # from a row that another worker may just have updated, and the next poll
    # picks up anything it missed.
    if tx_obj.status == PaymentTransaction.Status.PENDING and _may_ask_sumup(
        "poll", checkout_id
    ):
        _sync_checkout_with_sumup(tx_obj)

    settled = tx_obj.status != PaymentTransaction.Status.PENDING
    return JsonResponse(
        {
            "status": tx_obj.status,
            # The one field the page acts on: stop polling and move on.
            "settled": settled,
            "paid": tx_obj.status == PaymentTransaction.Status.PAID,
            # A refused card is not "settled" — SumUp keeps the checkout open so
            # another one can be tried, which is why the row stays PENDING. But
            # the page cannot be left waiting on it: if the SDK went quiet
            # (exactly the case this polling exists for) the customer would
            # watch "Confirming your payment" for the full five minutes over a
            # card that was declined a moment after the 3DS screen. Telling the
            # page an attempt failed lets it stop, say so, and let them try
            # another card on the same still-payable checkout.
            "attempt_failed": not settled and bool(tx_obj.failure_reason),
            # WHICH failure, so the page can tell a new one from the one it has
            # already shown — see attempt_marker().
            "attempt_marker": attempt_marker(tx_obj),
        }
    )


@login_required
@require_POST
def report_sumup_widget_failure(request, checkout_id):
    """The card widget telling us a payment attempt did not go through.

    Until this existed, a declined card was silent server-side. The widget
    printed a message in the customer's browser and stopped; SumUp left the
    checkout PENDING so another card could be tried, so neither the webhook nor
    the return page ever fired, and the PaymentTransaction sat PENDING forever
    with nothing recorded. The only trace of the whole event was a row in
    SumUp's dashboard reading "Échec" — off in a different system, with no
    reference tying it back to a member or a registration.

    The posted body is a *hint*, exactly as in the webhook: it is written by the
    browser, so it names the checkout and supplies the widget's own wording, and
    then the checkout is re-read from SumUp for anything authoritative. It
    cannot move a payment to PAID; ``_sync_checkout_with_sumup`` is the only
    thing that decides status, and it asks SumUp.
    """
    tx_obj = get_object_or_404(PaymentTransaction, sumup_checkout_id=checkout_id)
    if request.user.id not in _payment_owner_ids(tx_obj) and not request.user.is_staff:
        raise Http404("No payment found.")

    try:
        payload = json.loads(request.body.decode("utf-8")) if request.body else {}
    except (json.JSONDecodeError, UnicodeDecodeError):
        payload = {}
    if not isinstance(payload, dict):
        payload = {}

    widget_type = str(payload.get("type") or "error")[:40]
    # Truncated because it is attacker-controlled in the sense that any logged-in
    # owner can post arbitrary text here; it lands in a TextField and in the log.
    # "|" removed because notes are counted by their joiner, and that count is
    # what tells the page whether another card was refused. Left in, a member
    # could inflate their own failure count by typing it into a card form.
    widget_message = str(payload.get("message") or "")[:300].replace("|", "/")

    logger.warning(
        "SumUp widget reported '%s' for checkout %s (%s), user %s: %s",
        widget_type,
        checkout_id,
        tx_obj.transaction_reference,
        request.user.id,
        widget_message or "(no message)",
    )

    # Ask SumUp first — if the checkout is genuinely terminal, its verdict and
    # its wording are better than the widget's, and this is also the path that
    # would catch a payment that actually succeeded despite a widget error.
    #
    # Bounded like the poll is. Nothing stops an owner (or a retry loop in some
    # future version of the widget) posting here as fast as it likes, and while
    # the checkout stays PENDING — the normal state after a decline — every one
    # of those posts would otherwise be a live call to SumUp. The report itself
    # is still always recorded below; only the provider call is rationed.
    if _may_ask_sumup("report", checkout_id):
        _sync_checkout_with_sumup(tx_obj)

    note = f"Card widget reported '{widget_type}'"
    if widget_message:
        note += f": {widget_message}"
    _append_widget_note(tx_obj, note)

    # Answer with where the payment actually stands, not just "noted".
    #
    # The sync above can find the checkout PAID — an SDK error raised after the
    # money was captured is a real sequence, and the page has already stopped
    # polling by the time it calls this. Saying only "recorded" left that
    # customer looking at a decline for a payment that went through, with
    # nothing left running to correct it. This is the last thing the page hears
    # on that path, so it has to carry the verdict.
    tx_obj.refresh_from_db()
    settled = tx_obj.status != PaymentTransaction.Status.PENDING
    return JsonResponse(
        {
            "status": "recorded",
            "settled": settled,
            "paid": tx_obj.status == PaymentTransaction.Status.PAID,
            "attempt_marker": attempt_marker(tx_obj),
        }
    )


@login_required
def sumup_widget_view(request, checkout_id):
    """
    Renders the standalone SumUp Payment Card Widget page.
    """
    # Authorise by who the payment is FOR, not by who happened to create the row.
    # create_sumup_event_checkout explicitly lets staff act for a member, and
    # stamps user=request.user -- so a staff-opened checkout stored the staff
    # user and 404'd when the member clicked Pay and was handed it for reuse (and
    # vice versa). The registration's owner is the authority; staff keep access.
    tx_obj = get_object_or_404(PaymentTransaction, sumup_checkout_id=checkout_id)
    if request.user.id not in _payment_owner_ids(tx_obj) and not request.user.is_staff:
        raise Http404("No payment found.")

    # A saved card-form link must not take money while payments are paused:
    # it would land in an account we can no longer use. Send the member back
    # to the pay-at-the-door instructions. Like the gates below, not applied
    # to the return page or the status endpoints, which report on money that
    # may already have moved. A settled checkout goes to the return handling
    # instead, so a paid member is never told to pay again at the door.
    if sumup_payments_paused() and tx_obj.status != PaymentTransaction.Status.PENDING:
        return _sumup_return_response(request, tx_obj)
    if sumup_payments_paused():
        messages.info(
            request,
            _(
                "Online card payments are paused for now. For events, "
                "please pay at the door."
            ),
        )
        event_id = (
            tx_obj.event_registration.event_id
            if tx_obj.event_registration_id
            else tx_obj.event_id
        )
        if event_id:
            return redirect("crush_lu:event_detail", event_id=event_id)
        return redirect("crush_lu:dashboard")

    # Revocation has to reach the card form, not only checkout creation. THIS is
    # the step that prevents the charge; refusing at completion only withholds
    # the entitlement, after SumUp has captured the money and a human owes a
    # refund. Deliberately NOT applied to the return page or the status/failure
    # endpoints below -- those report on a payment that may already have
    # happened, and someone who just handed over money is owed the truth about
    # it. Answers exactly like an unknown checkout, so it is not an oracle for
    # which checkouts exist.
    if _premium_purchase_refused(tx_obj.premium_membership):
        logger.warning(
            "Blocked SumUp widget for checkout %s: the buyer of membership %s "
            "is not a selected beta tester",
            checkout_id,
            tx_obj.premium_membership_id,
        )
        raise Http404("No payment found.")

    # #925: the rule checkout creation refuses on (409) reaches the card form
    # too. A saved widget link to a checkout left PENDING -- its close failed
    # or did not fit, and the hourly tick has not retired it yet -- must not
    # take a second capture while a recovery case or a recorded capture
    # stands. Answers like an unknown checkout, as above.
    membership = tx_obj.premium_membership
    if membership is not None and (
        _premium_payment_captured(membership)
        or premium_recovery.blocks_new_charge(membership.user)
    ):
        logger.warning(
            "Blocked SumUp widget for checkout %s: membership %s must not be "
            "charged again (#925)",
            checkout_id,
            membership.pk,
        )
        raise Http404("No payment found.")

    # Store compliance, for the same reason and by the same logic as the line
    # above: closing the creation endpoint is not enough, because a checkout
    # created on the web stays payable from its URL, and opening that URL in the
    # native shell mounts the SumUp SDK — the exact external purchase surface
    # the gate exists to remove. THIS is the step that prevents the charge.
    #
    # Scoped to the purposes whose surfaces the app already suppresses: the
    # donation card and the Premium tiles in _products.html both disappear when
    # suppress_native_commerce is set. Event registration is deliberately NOT
    # included — a ticket to a real-world event is not the kind of purchase the
    # stores require to go through their billing, and refusing it here would
    # stop members paying for seats inside the app for no reason.
    #
    # Like the Premium refusal, this answers exactly as an unknown checkout so
    # it is not an oracle, and it is NOT applied to the return page or the
    # status/failure endpoints: those report on a payment that may already have
    # been taken, and someone who just handed over money is owed the truth.
    if tx_obj.purpose in (
        PaymentTransaction.Purpose.DONATION,
        PaymentTransaction.Purpose.PREMIUM_MEMBERSHIP,
    ) and _native_commerce_suppressed(request):
        logger.warning(
            "Blocked SumUp widget for checkout %s (%s): native session with "
            "commerce disabled",
            checkout_id,
            tx_obj.purpose,
        )
        raise Http404("No payment found.")

    # What is being bought, shown above the card form: a card-entry page that
    # does not name the purchase is a trust breaker.
    event = (
        tx_obj.event_registration.event
        if tx_obj.event_registration_id
        else tx_obj.event
    )
    context = {
        "checkout_id": checkout_id,
        "transaction": tx_obj,
        "amount": tx_obj.amount,
        "currency": tx_obj.currency,
        "order_event": event,
        "order_town": (event.address_town or event.location) if event else "",
        # Member-cancellation terms only: once Crush.lu has cancelled the
        # event, a capture gets the organiser remedy instead, so don't quote
        # terms that would not apply. Likewise once the member has already
        # cancelled this registration: a late capture is then settled at
        # ``cancelled_at``, not at page load, so today's deadline would lie.
        # Nor once the event has started: member cancellation is closed then.
        "cancellation_policy": (
            cancellation_policy(event)
            if event
            and not event.is_cancelled
            and event.date_time > timezone.now()
            and not (
                tx_obj.event_registration_id
                and tx_obj.event_registration.status == "cancelled"
            )
            else None
        ),
        # The failure baseline, rendered into the page rather than fetched by
        # it. Fetching cannot be made safe here however early it is started:
        # the status endpoint does a live provider read, so its answer can
        # reflect state recorded AFTER the customer submitted a card, and the
        # page would file that failure as one it had already seen. Serving the
        # value with the HTML makes it true by construction — it is the record
        # as it stood before this page existed, so nothing the customer does
        # from here can be inside it.
        "attempt_marker": attempt_marker(tx_obj),
        "return_url": request.build_absolute_uri(
            f"/payments/sumup/return/?ref={tx_obj.transaction_reference}"
        ),
    }
    return render(request, "crush_lu/payments/sumup_widget.html", context)
