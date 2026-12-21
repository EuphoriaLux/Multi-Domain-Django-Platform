"""Bookings that need a person: ``/crush-admin/bookings/attention/``.

Superusers only, like the other crush-admin tools that show payments. The page
never moves money: staff do that in Mollie or the registration admin, then
write here what they did.
"""

from django.contrib import messages
from django.contrib.auth.decorators import login_required, user_passes_test
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods

from crush_lu.models.booking_cases import BookingCase
from crush_lu.models.booking_notices import BookingNotice
from crush_lu.services import booking_attention, booking_notices
from crush_lu.services.booking_cases import resolve_case


def _pk(request):
    try:
        return int(request.POST.get("id", ""))
    except ValueError:
        return None


def _resolve_case(request):
    note = request.POST.get("note", "").strip()
    if not note:
        messages.error(request, "Write what you did before closing the case.")
        return
    case = BookingCase.objects.filter(pk=_pk(request)).first()
    if case is not None and resolve_case(case, actor=request.user, note=note):
        messages.success(request, f"Case {case.pk} marked resolved.")
    else:
        messages.warning(request, "That case was already closed.")


def _retry_notice(request):
    if booking_notices.outbox_mode() != booking_notices.ON:
        messages.error(
            request,
            "The booking outbox is switched off, so nothing would be sent. "
            "Contact the member yourself, then close the notice.",
        )
        return
    notice = BookingNotice.objects.filter(pk=_pk(request)).first()
    if notice is None or not booking_notices.retry_now([notice]):
        messages.warning(request, "That notice is no longer waiting.")
        return
    booking_notices.deliver_now([notice])
    notice.refresh_from_db()
    if notice.status == BookingNotice.Status.PENDING:
        messages.warning(
            request,
            f"Still not delivered ({notice.last_error or 'no detail'}). "
            "It will be tried again automatically.",
        )
    else:
        messages.success(request, f"Notice {notice.pk}: {notice.get_status_display()}.")


def _close_notice(request):
    if booking_notices.close_by_staff(_pk(request), actor=request.user):
        messages.success(request, "Notice closed. It will not be sent.")
    else:
        messages.warning(request, "That notice is no longer waiting.")


ACTIONS = {
    "resolve_case": _resolve_case,
    "retry_notice": _retry_notice,
    "close_notice": _close_notice,
}


@login_required
@user_passes_test(lambda u: u.is_superuser)
@require_http_methods(["GET", "POST"])
def booking_attention_queue(request):
    if request.method == "POST":
        action = ACTIONS.get(request.POST.get("action"))
        if action is None:
            messages.error(request, "Unknown action.")
        else:
            action(request)
        return redirect("booking_attention_queue")

    limit = booking_attention.PAGE_LIMIT
    cases = booking_attention.open_cases()
    notices = booking_attention.stuck_notices()
    promotions = booking_attention.unreached_promotions()
    return render(
        request,
        "admin/crush_lu/booking_attention.html",
        {
            "title": "Bookings needing attention",
            "cases": [
                {"case": case, "next_step": booking_attention.NEXT_STEPS.get(case.kind)}
                for case in cases[:limit]
            ],
            "case_total": cases.count(),
            "notices": notices[:limit],
            "notice_total": notices.count(),
            "promotions": promotions[:limit],
            "promotion_total": promotions.count(),
            "limit": limit,
            "outbox_mode": booking_notices.outbox_mode(),
        },
    )
