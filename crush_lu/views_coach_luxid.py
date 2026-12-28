"""Coach list "LuxID members not met yet": call them, message them, log it.

The rules for who is listed live in ``services.luxid_unmet``. Nothing here
changes a member's verification, badges or access: a coach reaches out, and the
only write is a ``CallAttempt``.
"""

from urllib.parse import urlencode, urlsplit

from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponse, QueryDict
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext as _
from django.utils.translation import pgettext
from django.views.decorators.http import require_GET, require_POST

from crush_lu.decorators import coach_required
from crush_lu.models import (
    CallAttempt,
    CrushConnectMembership,
    CrushCoach,
    EmailPreference,
    EventRegistration,
)
from crush_lu.services import coach_whatsapp, luxid_unmet
from crush_lu.services.event_doors import (
    DOOR_VISIBLE_REGISTRATION_STATUSES,
    live_or_future_event_ids,
)
from crush_lu.services.verification_channel import latest_contacts
from crush_lu.services.whatsapp import can_send_whatsapp
from crush_lu.views_coach import _outreach_links
from crush_lu.views_coach_real_person import _dial_number, _member_language

PAGE_SIZE = 25

#: What the log buttons post, and the ``CallAttempt`` each one writes.
OUTCOMES = {
    "reached": {"result": "success"},
    "no_answer": {"result": "failed", "failure_reason": "no_answer"},
    "sms_sent": {"result": "sms_sent"},
    "whatsapp_sent": {"result": "whatsapp_sent"},
}


def welcome_text(coach, profile):
    """The prefilled SMS / WhatsApp text, in the member's language."""
    with translation.override(_member_language(profile)):
        return _(
            "Hi %(first_name)s, this is %(coach_name)s from Crush.lu. I'm one of "
            "our coaches and would love to say hello on a short call and tell you "
            "about our next events. When would suit you?"
        ) % {
            "first_name": profile.display_name,
            "coach_name": coach.user.first_name
            or pgettext(
                "real-person check text message: no coach first name", "a coach"
            ),
        }


def _attach_contact_links(coach, profiles):
    """``tel:`` / ``sms:`` / ``wa.me`` links, for verified numbers only.

    The WhatsApp link needs the member's WhatsApp opt-in. A coach whose number
    lives in the Crush inbox never gets one: it would open their personal
    WhatsApp, and the template they could send instead talks about an open
    verification, which these members don't have.
    """
    opted_in = set()
    if not coach_whatsapp.has_inbox(coach):
        opted_in = set(
            EmailPreference.objects.filter(
                user_id__in=[p.user_id for p in profiles],
                whatsapp_opt_in=True,
                unsubscribed_all=False,
            ).values_list("user_id", flat=True)
        )
    for profile in profiles:
        profile.tel_href = profile.sms_href = profile.whatsapp_url = ""
        dial = _dial_number(profile.phone_number) if profile.phone_verified else ""
        if not dial:
            continue
        links = _outreach_links(profile.phone_number, welcome_text(coach, profile))
        profile.tel_href = f"tel:{dial}"
        profile.sms_href = f"sms:{dial}?body={links['sms_template_encoded']}"
        if profile.user_id in opted_in and can_send_whatsapp(profile):
            profile.whatsapp_url = links["whatsapp_url"]


def _attach_row_details(coach, profiles, now):
    """Everything a row shows besides the profile, one query per kind."""
    user_ids = [p.user_id for p in profiles]
    upcoming = {}
    for reg in (
        EventRegistration.objects.filter(
            user_id__in=user_ids,
            event_id__in=live_or_future_event_ids(now),
            status__in=DOOR_VISIBLE_REGISTRATION_STATUSES,
        )
        .select_related("event")
        .order_by("event__date_time")
    ):
        upcoming.setdefault(reg.user_id, []).append(reg)
    in_connect = set(
        CrushConnectMembership.objects.filter(
            user_id__in=user_ids, onboarded_at__isnull=False
        ).values_list("user_id", flat=True)
    )
    contacts = latest_contacts([p.pk for p in profiles], include_checks=True)
    for profile in profiles:
        profile.upcoming_events = upcoming.get(profile.user_id, [])
        profile.in_connect = profile.user_id in in_connect
        profile.last_contact = contacts.get(profile.pk)
        profile.is_new = bool(
            profile.approved_at
            and profile.approved_at >= now - luxid_unmet.NEW_MEMBER_WINDOW
        )
        profile.language_labels = [
            CrushCoach.LANGUAGE_DISPLAY.get(code, {}).get("name", code)
            for code in (profile.event_languages or [profile.preferred_language])
        ]
    _attach_contact_links(coach, profiles)


@coach_required
@require_GET
def coach_luxid_unmet(request):
    """LuxID members no coach has met at an event or reached on a call."""
    coach = request.coach
    now = timezone.now()
    query = (request.GET.get("q") or "").strip()

    profiles = luxid_unmet.luxid_unmet_profiles(coach, now)
    if query:
        # The columns `display_name` is built from: it is not one itself.
        profiles = profiles.filter(
            Q(user__first_name__icontains=query)
            | Q(user__last_name__icontains=query)
            | Q(user__username__icontains=query)
            | Q(user__email__icontains=query)
        )

    # Counts follow the search, like the chips on the unverified page.
    chips = [
        {
            "value": value,
            "label": label,
            "count": luxid_unmet.narrow(profiles, value, now).count(),
        }
        for value, label in (
            (luxid_unmet.SHOW_ALL, _("All")),
            (luxid_unmet.SHOW_NEW, _("Verified in the last 30 days")),
            (luxid_unmet.SHOW_NOT_CALLED, _("Not called yet")),
            (luxid_unmet.SHOW_NO_ANSWER, _("No answer")),
        )
    ]
    show = request.GET.get("show")
    if show not in {chip["value"] for chip in chips}:
        show = luxid_unmet.SHOW_ALL

    paginator = Paginator(
        luxid_unmet.narrow(profiles, show, now)
        .select_related("user", "assigned_coach__user")
        .prefetch_related("photo_framings"),
        PAGE_SIZE,
    )
    page_obj = paginator.get_page(request.GET.get("page"))
    rows = list(page_obj.object_list)
    _attach_row_details(coach, rows, now)

    view_params = {}
    if show != luxid_unmet.SHOW_ALL:
        view_params["show"] = show
    if query:
        view_params["q"] = query

    return TemplateResponse(
        request,
        "crush_lu/coach_luxid_unmet.html",
        {
            "coach": coach,
            "profiles": rows,
            "page_obj": page_obj,
            "total_count": paginator.count,
            "chips": chips,
            "show": show,
            "query": query,
            "querystring": urlencode(view_params),
            "current_url": request.get_full_path(),
        },
    )


def _back_to_list(request):
    """The list as the coach left it.

    Only the known query keys of ``next`` are kept, on our own path, so the
    form can't send anyone to another address.
    """
    params = QueryDict(urlsplit(request.POST.get("next") or "").query)
    kept = {key: params[key] for key in ("q", "show", "page") if params.get(key)}
    url = reverse("crush_lu:coach_luxid_unmet")
    return redirect(f"{url}?{urlencode(kept)}" if kept else url)


@coach_required
@require_POST
def coach_luxid_log_contact(request, profile_id):
    """Log a call or message. Only "reached" takes the member off the list."""
    coach = request.coach
    outcome = request.POST.get("outcome")
    if outcome not in OUTCOMES:
        return HttpResponse(status=400)

    profile = (
        luxid_unmet.luxid_unmet_profiles(coach)
        .select_related("user")
        .filter(pk=profile_id, phone_verified=True)
        .first()
    )
    if profile is None:
        # Another coach reached them first, or they came to an event since.
        messages.info(request, _("This member is no longer on the list."))
        return _back_to_list(request)

    CallAttempt.objects.create(
        profile=profile, coach=coach, logged_by=request.user, **OUTCOMES[outcome]
    )
    name = {"name": profile.display_name}
    if outcome == "reached":
        messages.success(
            request,
            _("Call with %(name)s logged. They are off this list now.") % name,
        )
    elif outcome == "no_answer":
        messages.info(request, _("No answer from %(name)s logged.") % name)
    elif outcome == "sms_sent":
        messages.success(request, _("SMS logged."))
    else:
        messages.success(request, _("WhatsApp logged."))
    return _back_to_list(request)
