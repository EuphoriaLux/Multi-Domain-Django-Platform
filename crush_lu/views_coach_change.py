"""A member asks for a different coach, for free (Tom, 2026-12-03).

The coach who verified a member becomes their coach. Choosing another coach
is part of Premium, but anyone can ask support for a different one after a
bad experience: the request is stored for staff (crush-admin) and support is
emailed. Nothing changes until staff pick the new coach.
"""

import logging

from django.contrib import messages
from django.core.mail import send_mail
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from crush_lu.decorators import crush_login_required
from crush_lu.ios_app_utils import premium_active_here
from crush_lu.models import CoachChangeRequest, CrushProfile, ProfileSubmission

logger = logging.getLogger(__name__)

SUPPORT_ADDRESS = "support@crush.lu"


def member_coach(profile):
    """The coach a member sees on their dashboard: assigned first, else the
    coach on their latest review."""
    if profile.assigned_coach_id:
        return profile.assigned_coach
    latest = ProfileSubmission.latest_for_profile(profile)
    return latest.coach if latest else None


def open_coach_change(user):
    """The request the team has not answered yet, or None."""
    return CoachChangeRequest.objects.filter(
        user=user, resolved_at__isnull=True
    ).first()


def ask_for_another_coach(user, coach, reason, note):
    """Store the request and tell support: ``(thanks, error)``, one of them
    None."""
    if reason not in dict(CoachChangeRequest.REASON_CHOICES):
        return None, _("Choose a reason.")
    change = CoachChangeRequest.objects.create(
        user=user, current_coach=coach, reason=reason, note=note.strip()[:1000]
    )
    _notify_support(change)
    return (
        _(
            "Thanks, we got your request. The Crush.lu team will pick "
            "another coach for you and let you know."
        ),
        None,
    )


@crush_login_required
@never_cache
@require_http_methods(["GET", "POST"])
def coach_change_request(request):
    profile = CrushProfile.objects.filter(user=request.user).first()
    coach = member_coach(profile) if profile else None
    if coach is None:
        messages.info(request, _("You don't have a coach yet."))
        return redirect("crush_lu:dashboard")

    open_request = open_coach_change(request.user)
    error = ""
    if request.method == "POST" and open_request is None:
        thanks, error = ask_for_another_coach(
            request.user,
            coach,
            request.POST.get("reason", ""),
            request.POST.get("note") or "",
        )
        if thanks:
            messages.success(request, thanks)
            return redirect("crush_lu:dashboard")

    return render(
        request,
        "crush_lu/coach_change_request.html",
        {
            "coach": coach,
            "open_request": open_request,
            "reasons": CoachChangeRequest.REASON_CHOICES,
            "error": error,
            "is_premium": premium_active_here(request, profile),
        },
    )


def _notify_support(change):
    """Best effort: the stored request is the record, the email a nudge."""
    try:
        send_mail(
            subject=f"Coach change request #{change.pk}",
            message=(
                f"Member user id {change.user_id} asks for a different coach.\n"
                f"Current coach id: {change.current_coach_id}\n"
                f"Reason: {change.reason}\n\n"
                "Open it in the crush-admin under Coach change requests."
            ),
            from_email=None,
            recipient_list=[SUPPORT_ADDRESS],
            fail_silently=False,
        )
    except Exception:
        logger.exception("Could not email support about coach change %s", change.pk)
