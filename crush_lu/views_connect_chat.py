"""
Crush Connect — Temporary Chat, Venue Picker, Post-Meeting Confirmation, and
1-Click Block views (Epic 13 follow-up to Task 13.2 / PR #886).

Kept in its own module (mirrors ``views_connect_cycle``'s own rationale) —
this is the surface a mutual weekly-request accept opens onto, distinct
from the Cycle's daily-card/review mechanics. See
``crush_lu.services.connect_chat`` for the mechanics and its module
docstring for the scope notes (rolling inactivity timer, block choke point,
``ConnectReport`` reuse).
"""

from uuid import UUID

from django.http import JsonResponse, Http404
from django.views.decorators.http import require_GET, require_POST
from django.contrib import messages
from django.db.models import Q, prefetch_related_objects
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from crush_lu.decorators import crush_login_required
from crush_lu.models.crush_connect_cycle import ConnectTemporaryChat
from crush_lu.services.connect_chat import (
    CHAT_MESSAGE_MAX_LENGTH,
    accept_venue,
    block_chat_partner,
    cancel_venue,
    chat_is_open,
    confirm_meeting,
    get_partner_venues,
    propose_venue,
    send_message,
    sync_chat_state,
)

# What a refusal of ``services.connect_chat`` says to the member, here and in
# the member app (``api_member_app_connect``).
SEND_REFUSALS = {
    "chat_closed": _("This conversation has ended."),
    "empty_message": _("Write something first."),
}
PLAN_REFUSALS = {
    "chat_closed": _("This conversation has ended."),
    "already_confirmed": _(
        "This meeting is already confirmed — the plan can't change now."
    ),
    "missing_venue": _("Choose a partner venue or enter your own."),
    "invalid_date": _("Please pick a valid date."),
}
PLAN_ANSWER_REFUSALS = {"chat_closed": _("This conversation has ended.")}
MEETING_REFUSALS = {
    "chat_closed": _("This conversation has ended."),
    "already_confirmed": _("Already confirmed — thanks!"),
    "not_accepted": _(
        "Confirm the plan with your match before marking the meeting as done."
    ),
}


def _get_participant_chat(user, chat_id):
    """A chat the user is actually a participant of, or 404 — a stranger
    guessing another pair's chat id must never see or act on it."""
    chat = get_object_or_404(
        ConnectTemporaryChat.objects.select_related(
            "participant_1__crushprofile",
            "participant_2__crushprofile",
            "participant_1__crush_connect_membership",
            "participant_2__crush_connect_membership",
            "coffee_date__venue_location",
        ),
        Q(participant_1=user) | Q(participant_2=user),
        pk=chat_id,
    )
    if not _participants_available(chat):
        raise Http404
    return chat


def _participants_available(chat):
    """Both members may still talk to each other in this chat.

    A chat outlives catalogue eligibility, but not a verification: a member
    who was rejected, or whose approval was withdrawn, used to keep every
    open conversation, and their partner kept seeing them as a verified
    member. The chat comes back if the member is verified again. Twins:
    ``views_media._are_connect_paired`` and ``connect_summary._open_chats``.
    """
    for member in (chat.participant_1, chat.participant_2):
        membership = getattr(member, "crush_connect_membership", None)
        profile = getattr(member, "crushprofile", None)
        if (
            not member.is_active
            or not profile
            or not profile.is_active
            or profile.verification_status != "verified"
            or not membership
            or not membership.is_onboarded
            or membership.excluded_by_coach
        ):
            return False
    if chat.event_connection_id:
        # A swipe-match chat follows the match page's safety rule: a pending
        # or approved removal of the pair's confirmed encounter hides it from
        # both, exactly like ``connection_detail``.
        from crush_lu.services.event_lobby import hidden_encounter_user_ids

        if chat.participant_2_id in hidden_encounter_user_ids(chat.participant_1):
            return False
    return True


def _may_view_partner_photo(user, partner):
    """Whether this chat may render the partner's photo: only with their
    Connect photo consent (another relationship, e.g. an event connection,
    must not bring it back onto a Connect surface), and only when the photo
    endpoint's own gate agrees — otherwise the fallback shows instead of a
    403 image, while the conversation itself stays reachable."""
    from crush_lu.views_media import can_view_profile_photo

    membership = getattr(partner, "crush_connect_membership", None)
    if membership is None or not membership.photo_share_consent:
        return False
    profile = getattr(partner, "crushprofile", None)
    return (
        profile is not None
        and profile.photo_review_status not in ("needs_revision", "flagged_fake")
        and can_view_profile_photo(user, profile)
    )


def member_chats(user):
    """The member's Connect Cycle temp chats, most recent first.

    ``get_other_participant`` takes an argument the template layer can't
    supply (Django templates only call zero-arg callables), so the partner
    is resolved here into ``chat.partner`` for the template to read as a
    plain attribute.
    """
    chats = []
    for chat in (
        ConnectTemporaryChat.objects.filter(
            Q(participant_1=user) | Q(participant_2=user)
        )
        .select_related(
            "participant_1__crushprofile",
            "participant_2__crushprofile",
            "participant_1__crush_connect_membership",
            "participant_2__crush_connect_membership",
        )
        .order_by("-created_at")
    ):
        if not _participants_available(chat):
            continue
        chat = sync_chat_state(chat)
        chat.partner = chat.get_other_participant(user)
        chat.partner_photo_hidden = not _may_view_partner_photo(user, chat.partner)
        chat.latest_message = (
            chat.messages.order_by("-pk").first() if chat_is_open(chat) else None
        )
        chat.unread_count = (
            chat.messages.filter(read_at__isnull=True).exclude(sender=user).count()
            if chat_is_open(chat)
            else 0
        )
        chats.append(chat)
    # Each partner photo looks up its coach-set focus (photo_framing): one
    # query for the list, not one per chat.
    partner_profiles = [
        chat.partner.crushprofile
        for chat in chats
        if hasattr(chat.partner, "crushprofile")
    ]
    prefetch_related_objects(partner_profiles, "photo_framings")
    return chats


@crush_login_required
def connect_week_chats(request):
    return render(
        request,
        "crush_lu/crush_connect/week_chats.html",
        {"chats": member_chats(request.user)},
    )


def chat_state(user, chat_id: int):
    """One chat with its latest messages, which this marks as read, the
    partner and the coffee-date plan."""
    # The partner's header may show their coach-verified badge. Loaded by
    # ``sync_chat_state``: its row refresh replaces the participants fetched above.
    chat = sync_chat_state(_get_participant_chat(user, chat_id), with_badges=True)
    partner = chat.get_other_participant(user)
    partner_photo_hidden = not _may_view_partner_photo(user, partner)
    coffee_date = getattr(chat, "coffee_date", None)
    is_p1 = chat.participant_1_id == user.id

    my_confirmed_at = None
    partner_confirmed_at = None
    is_proposer = False
    if coffee_date is not None:
        my_confirmed_at = (
            coffee_date.participant_1_confirmed_at
            if is_p1
            else coffee_date.participant_2_confirmed_at
        )
        partner_confirmed_at = (
            coffee_date.participant_2_confirmed_at
            if is_p1
            else coffee_date.participant_1_confirmed_at
        )
        is_proposer = coffee_date.proposer_id == user.id

    chat_messages = list(
        reversed(list(chat.messages.select_related("sender").order_by("-pk")[:50]))
    )
    is_open = chat_is_open(chat)
    if is_open:
        # Rendering the thread is reading it. The JavaScript /read/ call is an
        # enhancement; without it the unread badge would never clear. Same
        # open-chat gate as connect_chat_read.
        unread_ids = [
            m.pk for m in chat_messages if m.sender_id != user.id and m.read_at is None
        ]
        if unread_ids:
            chat.messages.filter(pk__in=unread_ids, read_at__isnull=True).update(
                read_at=timezone.now()
            )

    return {
        "chat": chat,
        "partner": partner,
        "partner_photo_hidden": partner_photo_hidden,
        "chat_messages": chat_messages,
        # A full page (50) DOESN'T necessarily mean there is older history —
        # a chat with exactly 50 total messages has nothing before the
        # oldest one loaded. Check for an older row directly, matching
        # connect_chat_messages' own `has_older` logic, instead of the
        # length heuristic (UX Wave 3 · WP12 / follow-up). Setting `hidden`
        # here avoids the layout jump of the button rendering visible then
        # disappearing once connect-live-chat.js runs (UX Wave 3 · WP12 /
        # 6-08).
        "has_older": (
            chat.messages.filter(pk__lt=chat_messages[0].pk).exists()
            if chat_messages
            else False
        ),
        "coffee_date": coffee_date,
        "is_proposer": is_proposer,
        "my_confirmed_at": my_confirmed_at,
        "partner_confirmed_at": partner_confirmed_at,
        "venues": get_partner_venues(),
        "is_open": is_open,
        "message_max_length": CHAT_MESSAGE_MAX_LENGTH,
        "today": timezone.localdate(),
    }


@crush_login_required
def connect_week_chat_detail(request, chat_id: int):
    """One chat: message thread, venue picker / coffee-date plan, post-meeting
    confirmation loop, and the 1-click block form."""
    return render(
        request,
        "crush_lu/crush_connect/chat_detail.html",
        chat_state(request.user, chat_id),
    )


def post_message(chat, user, text, raw_submission_id):
    """Send a message; returns it with the chat's new deadline as JSON.

    ``raw_submission_id`` is the client's UUID for this message, so sending it
    again after a lost answer does not post it twice. Raises ``ValueError``.
    """
    try:
        submission_id = UUID(raw_submission_id) if raw_submission_id else None
    except (AttributeError, TypeError, ValueError):
        raise ValueError("invalid_submission_id") from None
    message = send_message(chat, user, text, submission_id)
    chat.refresh_from_db()
    return {"message": _message_json(message, user), **_chat_expiry_json(chat)}


@crush_login_required
def connect_week_chat_send(request, chat_id: int):
    """Post a message (POST only)."""
    if request.method != "POST":
        return redirect("crush_lu:connect_week_chat_detail", chat_id=chat_id)

    user = request.user
    chat = _get_participant_chat(user, chat_id)
    try:
        sent = post_message(
            chat,
            user,
            request.POST.get("message", ""),
            request.POST.get("client_submission_id"),
        )
        if request.headers.get("Accept") == "application/json":
            return JsonResponse(sent)
    except ValueError as exc:
        error = SEND_REFUSALS.get(str(exc), _("Couldn't send that message."))
        if request.headers.get("Accept") == "application/json":
            return JsonResponse({"error": str(error)}, status=409)
        messages.info(request, error)
    return redirect("crush_lu:connect_week_chat_detail", chat_id=chat_id)


@crush_login_required
def connect_week_chat_venue(request, chat_id: int):
    """Propose or update the coffee-date plan (POST only)."""
    if request.method != "POST":
        return redirect("crush_lu:connect_week_chat_detail", chat_id=chat_id)

    user = request.user
    chat = _get_participant_chat(user, chat_id)

    try:
        propose_venue(
            chat,
            user,
            venue_location_id=request.POST.get("venue_location_id") or None,
            custom_venue_name=request.POST.get("custom_venue_name", ""),
            custom_venue_address=request.POST.get("custom_venue_address", ""),
            proposed_date=request.POST.get("proposed_date", ""),
            proposed_time_slot=request.POST.get("proposed_time_slot", ""),
        )
    except ValueError as exc:
        messages.info(
            request, PLAN_REFUSALS.get(str(exc), _("Couldn't save that plan."))
        )
    else:
        messages.success(request, _("Coffee date plan saved."))
    return redirect("crush_lu:connect_week_chat_detail", chat_id=chat_id)


@crush_login_required
def connect_week_chat_venue_respond(request, chat_id: int):
    """Accept or cancel the pending coffee-date plan (POST only)."""
    if request.method != "POST":
        return redirect("crush_lu:connect_week_chat_detail", chat_id=chat_id)

    user = request.user
    chat = _get_participant_chat(user, chat_id)
    coffee_date = getattr(chat, "coffee_date", None)
    if coffee_date is None:
        return redirect("crush_lu:connect_week_chat_detail", chat_id=chat_id)

    action = request.POST.get("action")
    try:
        if action == "accept":
            accept_venue(coffee_date, user)
            messages.success(request, _("Plan confirmed — see you there!"))
        elif action == "cancel":
            cancel_venue(coffee_date, user)
            messages.info(request, _("Plan cancelled."))
    except ValueError as exc:
        messages.info(
            request,
            PLAN_ANSWER_REFUSALS.get(
                str(exc), _("That plan can't be changed right now.")
            ),
        )
    return redirect("crush_lu:connect_week_chat_detail", chat_id=chat_id)


@crush_login_required
def connect_week_chat_confirm(request, chat_id: int):
    """Post-meeting confirmation — "we met" (POST only)."""
    if request.method != "POST":
        return redirect("crush_lu:connect_week_chat_detail", chat_id=chat_id)

    user = request.user
    chat = _get_participant_chat(user, chat_id)
    coffee_date = getattr(chat, "coffee_date", None)
    if coffee_date is None:
        return redirect("crush_lu:connect_week_chat_detail", chat_id=chat_id)

    try:
        confirm_meeting(chat, coffee_date, user)
    except ValueError as exc:
        messages.info(
            request, MEETING_REFUSALS.get(str(exc), _("Couldn't record that."))
        )
    else:
        messages.success(request, _("Thanks — recorded. Hope it was a great coffee!"))
    return redirect("crush_lu:connect_week_chat_detail", chat_id=chat_id)


@crush_login_required
def connect_week_chat_block(request, chat_id: int):
    """1-click block: exits the chat, permanently excludes the pair from
    future Connect Cycle re-matching, and blocks platform-wide (POST only).
    """
    if request.method != "POST":
        return redirect("crush_lu:connect_week_chats")

    user = request.user
    chat = _get_participant_chat(user, chat_id)
    escalate = request.POST.get("escalate_to_coach") == "1"
    details = request.POST.get("details", "")

    try:
        block_chat_partner(chat, user, escalate=escalate, details=details)
    except ValueError:
        messages.error(request, _("Couldn't block this member."))
    else:
        messages.success(
            request,
            _(
                "Blocked. They won't be able to reach you, and you won't see each other again."
            ),
        )
    return redirect("crush_lu:connect_week_chats")


def _chat_expiry_json(chat):
    """The header's rolling expiry chip (UX Wave 3 · WP12 / 6-08) reads
    ``chat.expires_at`` at page load only. Every successful ``send_message``
    moves it 7 days forward (either participant's send rolls the window), so
    the live send and poll responses must carry a fresh value too, or the
    chip keeps showing the stale deadline — eventually one already in the
    past — until the page is reloaded. Pre-renders the same translated
    label the template builds (``{% blocktrans %}Closes {{ when }}{%
    endblocktrans %}``, msgid ``"Closes %(when)s"``) so the client has
    nothing to translate itself.
    """
    from django.utils import dateformat
    from django.utils.translation import gettext

    if not chat_is_open(chat):
        return {"expires_at": None, "closes_label": None}
    local_when = timezone.localtime(chat.expires_at)
    return {
        "expires_at": chat.expires_at.isoformat(),
        "closes_label": gettext("Closes %(when)s")
        % {"when": dateformat.format(local_when, "D H:i")},
    }


def _message_json(message, user):
    # Deliberate allowlist: no read receipts, private answers, or model dumps.
    return {
        "id": message.pk,
        "text": message.message,
        "mine": message.sender_id == user.pk,
        "sent_at": message.sent_at.isoformat(),
    }


def message_rows(messages, query):
    """Up to 50 of ``messages``, oldest first: the newest ones, or those
    ``after`` or ``before`` an id. Also whether there are older and newer ones.
    Raises ``ValueError`` for a bad cursor."""
    after = int(query.get("after", 0))
    before = int(query.get("before", 0))
    if min(after, before) < 0 or (after and before):
        raise ValueError
    if after:
        rows = list(messages.filter(pk__gt=after).order_by("pk")[:50])
    else:
        older = messages.filter(pk__lt=before) if before else messages
        rows = list(reversed(list(older.order_by("-pk")[:50])))
    return (
        rows,
        bool(rows and messages.filter(pk__lt=rows[0].pk).exists()),
        bool(rows and messages.filter(pk__gt=rows[-1].pk).exists()),
    )


def message_page(chat, user, query):
    """``message_rows`` of a chat as JSON."""
    rows, has_older, has_more = message_rows(chat.messages.all(), query)
    return {
        "is_open": chat_is_open(chat),
        "messages": [_message_json(row, user) for row in rows],
        "has_older": has_older,
        "has_more": has_more,
        # The OTHER participant's sends also roll expires_at forward, so
        # the poll (not just this participant's own send) must refresh
        # the header chip — see _chat_expiry_json.
        **_chat_expiry_json(chat),
    }


@crush_login_required
@require_GET
def connect_chat_messages(request, chat_id):
    chat = sync_chat_state(_get_participant_chat(request.user, chat_id))
    # Preserve participants' read-only history after closure. Sending and read
    # acknowledgements keep their separate open-chat gates.
    try:
        return JsonResponse(message_page(chat, request.user, request.GET))
    except ValueError:
        return JsonResponse({"error": "invalid_cursor"}, status=400)


def mark_read(chat, user, message_ids):
    """Mark the partner's messages as read. Raises ``ValueError``."""
    ids = [int(value) for value in message_ids]
    if len(ids) > 100 or any(value < 1 for value in ids):
        raise ValueError
    chat.messages.filter(pk__in=ids, read_at__isnull=True).exclude(sender=user).update(
        read_at=timezone.now()
    )


@crush_login_required
@require_POST
def connect_chat_read(request, chat_id):
    chat = sync_chat_state(_get_participant_chat(request.user, chat_id))
    if not chat_is_open(chat):
        return JsonResponse(
            {"error": str(_("This conversation has ended."))}, status=410
        )
    try:
        mark_read(chat, request.user, request.POST.getlist("message_ids"))
    except ValueError:
        return JsonResponse({"error": "invalid_message_ids"}, status=400)
    return JsonResponse({"ok": True})


@crush_login_required
@require_GET
def connect_summary_json(request):
    from crush_lu.services.connect_summary import get_connect_summary

    summary = get_connect_summary(request.user)
    return JsonResponse(
        {
            key: summary[key]
            for key in (
                "pending_requests",
                "coach_pick_status",
                "unread_chats",
                "chat_count",
                "daily_total",
                "daily_completed",
            )
        }
    )
