"""Schedule a verification phone call without sharing a public booking token."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from crush_lu.decorators import coach_required, crush_login_required, ratelimit
from crush_lu.services.call_invites import (
    available_choices,
    member_invite,
    update_invite,
)

_DRAFT_KEY = "coach_call_invite_draft"


def workspace_invite_context(request, profile_id, invite):
    """Restore a failed form once, never across profiles or invite revisions."""
    draft = request.session.get(_DRAFT_KEY)
    if not draft or draft["profile_id"] != profile_id:
        return {}
    del request.session[_DRAFT_KEY]
    context = {"invite_error": draft["error"]}
    revision = str(invite.revision) if invite else ""
    if draft["revision"] == revision and draft["starts"]:
        context.update(invite_draft=draft, invite_starts=draft["starts"])
    return context


def submit_invite(request, coach, profile_id, *, by_coach, data=None):
    """``(what happened, error)``, one of them None."""
    try:
        invite = update_invite(request, coach, profile_id, by_coach=by_coach, data=data)
    except ValidationError as exc:
        return None, exc
    except IntegrityError:
        return None, ValidationError(
            _("This time is no longer available. Please choose another.")
        )
    return {
        "offered": _("Invitation posted on the member’s dashboard."),
        "booked": _("Verification call confirmed"),
        "requested": _("Your coach will suggest new times."),
        "cancelled": _("Verification call cancelled"),
    }[invite.status], None


def _submit(request, coach, profile_id, *, by_coach):
    done, error = submit_invite(request, coach, profile_id, by_coach=by_coach)
    if error is None:
        messages.success(request, done)
    else:
        messages.error(request, error.messages[0])
    return error


@coach_required
@require_POST
@ratelimit(key="user", rate="60/h", method="POST")
def coach_invite(request, profile_id):
    error = _submit(request, request.coach, profile_id, by_coach=True)
    data = request.POST
    if (
        not error
        and request.session.get(_DRAFT_KEY, {}).get("profile_id") == profile_id
    ):
        del request.session[_DRAFT_KEY]
    needs_review = getattr(error, "code", None) == "photo_review_required"
    if not needs_review and data.get("guided_verification") != "1":
        return redirect("crush_lu:coach_call", profile_id=profile_id)

    anchor = "photos" if needs_review else "appointment"
    if error:
        # Keep dates and delivery choices out of URLs and access logs. Bound the
        # session entry to one form and keep the original revision for retries.
        request.session[_DRAFT_KEY] = {
            "profile_id": profile_id,
            "revision": data.get("revision", "")[:36],
            "error": error.messages[0] if anchor == "appointment" else "",
            "starts": (
                [data.get(f"start_{n}", "")[:16] for n in (1, 2, 3)]
                if data.get("action") == "offer"
                else []
            ),
            "send_whatsapp": data.get("send_whatsapp") == "1",
            "language": data.get("whatsapp_language", "")[:2],
        }
    return redirect(
        reverse("crush_lu:coach_verify_workspace", args=[profile_id], fragment=anchor)
    )


@crush_login_required
@never_cache
@require_http_methods(["GET", "POST"])
@ratelimit(key="user", rate="20/h", method="POST")
def member_call(request):
    invite = member_invite(request.user)
    if request.method == "POST":
        if invite:
            _submit(request, invite.coach, invite.submission.profile_id, by_coach=False)
        return redirect("crush_lu:verification_call_invite")
    return render(
        request,
        "crush_lu/verification_call_invite.html",
        {
            "invite": invite,
            "choices": available_choices(invite) if invite else [],
            "now": timezone.now(),
        },
    )
