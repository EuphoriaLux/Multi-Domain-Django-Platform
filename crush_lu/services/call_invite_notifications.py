"""Best-effort notices for coach-proposed verification calls, after commit."""

import logging

from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext as _

from azureproject.email_utils import html_to_plain_text, send_domain_email
from crush_lu.email_helpers import (
    can_send_email,
    get_email_context_with_unsubscribe,
    get_user_preferred_language,
)
from crush_lu.models import Notification, VerificationCallInvite
from crush_lu.services.call_invites import callable_profiles
from crush_lu.services.ics_helper import generate_screening_ics

logger = logging.getLogger(__name__)


def notify_call_invite(request, invite, event):
    """Ignore stale callbacks and keep one recipient's failure local to them."""
    current = (
        VerificationCallInvite.objects.select_related(
            "submission__profile__user", "coach__user", "slot"
        )
        .filter(
            pk=invite.pk,
            revision=invite.revision,
            status=event,
            coach__is_active=True,
            coach__user__is_active=True,
            submission__coach_id=invite.coach_id,
            submission__profile__in=callable_profiles(),
        )
        .first()
    )
    if (
        not current
        or current.state != event
        or not current.submission.is_self_booking_open()
    ):
        return
    member = current.submission.profile.user
    coach = current.coach.user
    recipients = {
        "offered": [member],
        "booked": [member, coach],
        "requested": [coach],
        "cancelled": [member],
    }
    for user in recipients[event]:
        try:
            language = get_user_preferred_language(user=user, request=request)
            with translation.override(language), timezone.override("Europe/Luxembourg"):
                _notify_recipient(request, current, event, user)
        except Exception:
            logger.warning("Verification call notice failed for invite %s", current.pk)


def _notify_recipient(request, invite, event, user):
    is_coach = user == invite.coach.user
    coach_name = " ".join(invite.coach.user.first_name.split()) or _("Crush Coach")
    path = reverse(
        (
            "crush_lu:coach_verify_workspace"
            if is_coach
            else "crush_lu:verification_call_invite"
        ),
        args=[invite.submission.profile_id] if is_coach else [],
        urlconf="azureproject.urls_crush",
        fragment="appointment" if is_coach else None,
    )
    action = _("View call details")
    starts = []
    if event == "offered":
        title = _("Choose a time for your verification call")
        body = _(
            "%(coach)s would like to call you for 15 minutes. "
            "Choose a time or ask for other options."
        ) % {"coach": coach_name}
        starts = [start for start in invite.starts if start > timezone.now()]
        action = _("Choose a time")
    elif event == "booked":
        title = _("Verification call confirmed")
        body = (
            _("Call the member at the confirmed time. Allow 15 minutes.")
            if is_coach
            else _("Your coach will call your verified phone number. Allow 15 minutes.")
        )
        starts = [invite.slot.start_at]
    elif event == "requested":
        title = _("A member asked for another time")
        body = _("Open the call page to suggest new times.")
    else:
        title = _("Verification call cancelled")
        body = _("Your coach cancelled the proposed or scheduled call.")

    # Claim the bell entry first. A repeated callback cannot send a second email.
    _notice, created = Notification.objects.get_or_create(
        user=user,
        notification_type="verification_call",
        dedupe_key=f"{event}:{invite.revision}",
        defaults={"title": title, "body": body, "link_url": path},
    )
    if not created or not user.email or not can_send_email(user, "profile_updates"):
        return

    # A signed WhatsApp reply has no member browser request or trusted site host.
    url = request.build_absolute_uri(path) if request else "https://crush.lu" + path
    context = get_email_context_with_unsubscribe(
        user,
        request,
        title=title,
        body=body,
        action=action,
        action_url=url,
        starts=starts,
    )
    html = render_to_string("crush_lu/emails/verification_call_invite.html", context)
    attachments = []
    if event == "booked" and not is_coach:
        calendar = generate_screening_ics(
            invite.submission, invite.slot, url, coach_name=coach_name
        )
        attachments.append(
            ("verification.ics", calendar, "text/calendar; method=REQUEST")
        )
    send_domain_email(
        subject=title,
        message=html_to_plain_text(html),
        html_message=html,
        recipient_list=[user.email],
        request=request,
        domain="crush.lu",
        attachments=attachments,
    )
