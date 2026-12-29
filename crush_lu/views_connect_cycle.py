"""
Crush Connect — Connect Cycle views (Epic 13 / Task 13.2).

Daily card generation, the 24h "Deine Connect-Woche" review grid, the
one-or-none weekly request, and the recipient inbox. Kept in its own module
(rather than growing the 1547-line ``views_crush_connect.py``) since the
Cycle is a distinct surface with its own access gate.

See ``crush_lu.services.connect_cycle`` for the mechanics and its module
docstring for this PR's documented scope simplifications.
"""

from datetime import timedelta

from django.utils import timezone
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.db.models import prefetch_related_objects
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import urlencode
from django.utils.translation import gettext_lazy as _

from crush_lu.connect_phase import candidate_access_open, cycle_access_open
from crush_lu.decorators import crush_login_required
from crush_lu.models.crush_connect_cycle import (
    ConnectCycleCard,
    ConnectCycleFeedback,
    ConnectWeeklyRequest,
    ConnectWeekSession,
)
from crush_lu.services.connect_cycle import (
    CYCLE_LENGTH_DAYS,
    get_or_create_active_session,
    get_or_create_todays_cards,
    get_pending_feedback_session,
    get_pending_inbox,
    get_review_cards,
    record_card_answer,
    record_cycle_feedback,
    respond_to_weekly_request,
    send_weekly_request,
    sync_request_state,
    sync_session_state,
    visible_cycle_cards,
    refresh_compatibility_highlight,
    week_timeline_state,
)

User = get_user_model()


def _connect_week_access_blocker(user):
    """``None`` when the user may access the Connect Week surfaces (home,
    cards, review, sending a request), otherwise the redirect to send them.

    Gated by ``cycle_access_open`` rather than only ``candidate_access_open``.
    The Connect Week beta rule admits event-verified
    members without requiring Premium (see ``connect_phase.cycle_access_open``
    docstring), then applies staff bypass, coach-exclusion, photo-moderation
    and onboarding checks.
    """
    if user.is_staff:
        return None
    if not cycle_access_open(user):
        return redirect("crush_lu:crush_connect_teaser")

    membership = getattr(user, "crush_connect_membership", None)
    if membership is not None and membership.excluded_by_coach:
        return redirect("crush_lu:crush_connect_teaser")
    if membership is not None and membership.is_paused:
        return redirect("crush_lu:crush_connect_hub")

    # Photo moderation applies at render time too: cards persisted before the
    # decision must not keep a moderated member in the week. A fake flag
    # bounces like an exclusion (the teaser treats it as one, so no loop); a
    # revision request sends the member to replace the photo.
    profile = getattr(user, "crushprofile", None)
    if profile is not None and profile.photo_review_status == "flagged_fake":
        return redirect("crush_lu:crush_connect_teaser")
    if profile is not None and profile.photo_review_status == "needs_revision":
        query = urlencode(
            {"section": "photos", "next": reverse("crush_lu:connect_week_home")}
        )
        return redirect(f"{reverse('crush_lu:edit_profile')}?{query}")
    from crush_lu.services.photo_publication import primary_photo_in_review

    if primary_photo_in_review(profile):
        # Not shown to others until a coach approves the photo, so no cards
        # either; the hub's photo step explains the wait.
        return redirect("crush_lu:crush_connect_hub")

    if membership is None or membership.onboarded_at is None:
        if (
            profile is None
            or not profile.is_approved
            or not profile.is_connect_identity_verified
        ):
            return redirect("crush_lu:crush_connect_teaser")
        return redirect("crush_lu:crush_connect_onboarding")

    return None


# The functions below hold everything the week's pages and the member app's API
# (``api_member_app_connect``) decide alike, so the two cannot drift apart.
# Callers check ``_connect_week_access_blocker`` / ``connect_inbox_blocker``.


def week_photo_blocker(user):
    """``(redirect, text)`` for a member whose own photo is missing or was sent
    back by a coach, else ``None``. Today asks for it before any other gate."""
    profile = getattr(user, "crushprofile", None)
    needs_revision = bool(profile and profile.photo_review_status == "needs_revision")
    if user.is_staff or not profile or (profile.photo_1 and not needs_revision):
        return None
    text = (
        _(
            "A coach requested an updated profile photo. Please upload a clear photo showing your face to continue."
        )
        if needs_revision
        else _(
            "Your profile photo is missing. It blocks access to your daily Connect Week suggestions; add it now in Photos."
        )
    )
    # Carry a same-app ``next`` so the member returns to Today, instead
    # of the photo editor, once the photo is added (UX Wave 3, 6-01).
    query = urlencode(
        {"section": "photos", "next": reverse("crush_lu:connect_week_home")}
    )
    return redirect(f"{reverse('crush_lu:edit_profile')}?{query}"), text


def week_home_state(user):
    """Today's cards and the week around them; ``None`` once the review is
    open. Starts a new session for a member with none in progress."""
    session = sync_session_state(get_or_create_active_session(user))

    if session.status == ConnectWeekSession.Status.REVIEW_OPEN:
        return None

    cards = visible_cycle_cards(get_or_create_todays_cards(session), user)
    answered_ids = {c.target_user_id for c in cards if c.is_completed}

    # "Your chats" entry point: the review page it's also linked from stops
    # existing once the session completes (a new cycle starts here), so this
    # home page must stay a reachable path back into an open chat.
    from crush_lu.services.connect_chat import user_has_non_closed_chat

    return {
        "session": session,
        "cards": cards,
        "answered_ids": answered_ids,
        "completed_count": sum(card.is_completed for card in cards),
        "next_card_id": next(
            (card.pk for card in cards if not card.is_completed), None
        ),
        "review_date": timezone.localtime(session.started_at).date()
        + timedelta(days=CYCLE_LENGTH_DAYS),
        "timeline": week_timeline_state(session),
        "day_number": session.current_day_number,
        "cycle_length": CYCLE_LENGTH_DAYS,
        "cycle_days": range(1, CYCLE_LENGTH_DAYS + 1),
        "has_non_closed_chat": user_has_non_closed_chat(user),
        # The cycle that just ENDED, if it is still owed a verdict. This page
        # is the only reliable place to ask: a completed session has no page of
        # its own (the review closes with it) and `get_or_create_active_session`
        # above has already started the member's next week.
        "feedback_session": get_pending_feedback_session(user),
        "feedback_sentiments": ConnectCycleFeedback.Sentiment.choices,
        "feedback_match_qualities": ConnectCycleFeedback.MatchQuality.choices,
    }


@crush_login_required
def connect_week_home(request):
    """Connect Week home: today's cards, or a redirect to the review once the
    last cycle day has fully elapsed. Starts a new session on first visit for a
    cycle-eligible member with no session in progress."""
    photo_blocker = week_photo_blocker(request.user)
    if photo_blocker is not None:
        response, text = photo_blocker
        messages.warning(request, text)
        return response

    blocker = _connect_week_access_blocker(request.user)
    if blocker is not None:
        return blocker

    context = week_home_state(request.user)
    if context is None:
        return redirect("crush_lu:connect_week_review")
    return render(request, "crush_lu/crush_connect/week_home.html", context)


def answer_card(user, card_id: int, pick):
    """Save ``user``'s guesses for one of today's cards.

    ``pick(question_id)`` gives ``"yes"`` or ``"no"``. Returns the ``messages``
    level and the text for the member; only ``"success"`` saved anything.
    """
    card = get_object_or_404(
        ConnectCycleCard.objects.select_related(
            "session", "target_user__crush_connect_membership"
        ),
        pk=card_id,
        session__user=user,
    )
    session = sync_session_state(card.session)
    still_current = (
        session.status == ConnectWeekSession.Status.ACTIVE
        and card.day_number == session.current_day_number
    )
    if not still_current or card.is_completed or card.is_expired:
        return "info", _("This card is no longer open.")

    membership = getattr(card.target_user, "crush_connect_membership", None)
    from crush_lu.services.crush_connect import is_catalogue_eligible

    if not is_catalogue_eligible(card.target_user):
        return "info", _("This member isn't available right now.")
    gate_questions = list(membership.active_gate_questions) if membership else []
    if not gate_questions:
        # The target cleared/re-picked their gate questions between the card
        # being rendered and this POST landing (or a direct/racy POST with no
        # prior render) — nothing to score, so don't silently complete the
        # card with zero guesses. The template only renders the answer form
        # when gate_questions is non-empty; this is the view-layer guard for
        # everything that bypasses the template (direct POST, stale tab).
        return "error", _("Please answer all three questions.")

    guesses = {}
    for gq in gate_questions:
        raw = pick(gq.question_id)
        if raw not in ("yes", "no"):
            return "error", _("Please answer all three questions.")
        guesses[gq.question_id] = raw == "yes"

    record_card_answer(card, guesses)
    remaining = bool(
        visible_cycle_cards(
            session.cards.filter(
                day_number=session.current_day_number,
                is_completed=False,
                is_expired=False,
            ).select_related(
                "target_user__crushprofile", "target_user__crush_connect_membership"
            ),
            user,
        )
    )
    return "success", (
        _("Answer saved. Continue with your next available card.")
        if remaining
        else _("All available cards are complete. Come back tomorrow.")
    )


@crush_login_required
def connect_week_card_answer(request, card_id: int):
    """Submit private guesses for one of today's cards (POST only)."""
    if request.method != "POST":
        return redirect("crush_lu:connect_week_home")

    blocker = _connect_week_access_blocker(request.user)
    if blocker is not None:
        return blocker

    level, text = answer_card(
        request.user, card_id, lambda pk: request.POST.get(f"answer_{pk}")
    )
    getattr(messages, level)(request, text)
    return redirect("crush_lu:connect_week_home")


def week_review_state(user):
    """The member's latest week for review, or ``None`` while it still runs
    (or none was started)."""
    from crush_lu.models import ConnectQuestion

    session = (
        ConnectWeekSession.objects.filter(user=user).order_by("-started_at").first()
    )
    if session is None:
        return None

    session = sync_session_state(session)
    if session.status == ConnectWeekSession.Status.ACTIVE:
        return None

    cards = get_review_cards(session)
    # Every card lists its member's interests.
    prefetch_related_objects(
        cards, "target_user__crush_connect_membership__interests"
    )
    refresh_compatibility_highlight(session, cards)

    # Resolve display text from the STORED guesses (answers_json), never from
    # the target's current CrushConnectMembership.active_gate_questions —
    # that's a live pointer that moves if the target re-picks their 3
    # questions after this member answered, which would otherwise show the
    # wrong questions next to an old guess. Only the guess itself is shown —
    # never gate_align or the target's truth (that would leak their private
    # answer, exactly what the "Read-the-Photo" privacy contract forbids).
    question_ids = set()
    for card in cards:
        guesses = (card.answers_json or {}).get("guesses") or {}
        question_ids.update(int(qid) for qid in guesses)
    questions_by_id = ConnectQuestion.objects.in_bulk(question_ids)

    review_items = []
    for card in cards:
        guesses = (card.answers_json or {}).get("guesses") or {}
        answers = [
            {"text": questions_by_id[int(qid)].text, "guess": guess}
            for qid, guess in guesses.items()
            if int(qid) in questions_by_id
        ]
        review_items.append(
            {"card": card, "target": card.target_user, "answers": answers}
        )

    # The requester's own review is the one page they reliably revisit — sync
    # it here so a stale PENDING request (recipient never opened their inbox)
    # flips to EXPIRED and writes its ConnectPairExclusion instead of showing
    # "waiting for their answer" forever.
    sent_request = session.weekly_requests.select_related("recipient").first()
    if sent_request is not None:
        sent_request = sync_request_state(sent_request)

    return {
        "session": session,
        "review_items": review_items,
        "highlight_user_id": session.compatibility_highlight_user_id,
        "sent_request": sent_request,
        "review_active": session.is_review_active,
    }


@crush_login_required
def connect_week_review(request):
    """The 24h "Deine Connect-Woche" review grid."""
    blocker = _connect_week_access_blocker(request.user)
    if blocker is not None:
        return blocker

    context = week_review_state(request.user)
    if context is None:
        return redirect("crush_lu:connect_week_home")
    return render(request, "crush_lu/crush_connect/week_review.html", context)


def refusal(error, texts, otherwise):
    """The code and the text for a service's ``ValueError``. Only codes listed
    in ``texts`` are passed on, never the text of an unexpected error."""
    code = next((code for code in texts if code == str(error)), "refused")
    return code, texts.get(code, otherwise)


def request_reviewed_member(user, card_id: int, request):
    """Send the week's single request to the member on ``card_id``. Returns
    ``("", text)`` once sent, else the reason and the text for the member."""
    card = get_object_or_404(
        ConnectCycleCard.objects.select_related("session", "target_user"),
        pk=card_id,
        session__user=user,
    )
    session = sync_session_state(card.session)

    try:
        send_weekly_request(session, user, card.target_user, request=request)
    except ValueError as exc:
        reasons = {
            "not_owner": _("This isn't your Connect Week."),
            "review_closed": _("The review window for this week has closed."),
            "not_in_review": _("This profile isn't part of this week's review."),
            "already_sent": _("You've already sent your one request for this week."),
            "recipient_unavailable": _("This member isn't available right now."),
            "requester_unavailable": _(
                "Your Connect profile is unavailable. Check your photo, sharing consent and verification in Connect home before trying again."
            ),
            "blocked": _("This member isn't available right now."),
            "excluded": _("This member isn't available right now."),
        }
        return refusal(exc, reasons, _("That request isn't possible right now."))
    return "", _("Request sent. They have 24 hours to respond.")


@crush_login_required
def connect_week_request_send(request, card_id: int):
    """Send the session's single weekly request to one reviewed profile
    (POST only)."""
    if request.method != "POST":
        return redirect("crush_lu:connect_week_review")

    blocker = _connect_week_access_blocker(request.user)
    if blocker is not None:
        return blocker

    refused, text = request_reviewed_member(request.user, card_id, request)
    (messages.info if refused else messages.success)(request, text)
    if refused == "requester_unavailable":
        return redirect("crush_lu:crush_connect_hub")
    return redirect("crush_lu:connect_week_review")


def connect_inbox_blocker(user):
    """``None`` when ``user`` may read and answer requests, else the redirect.

    Open to any catalogue-eligible member — deliberately NOT gated by
    ``cycle_access_open``: the trust table lets a LuxID-only member (who
    can't browse or send from the Cycle) still accept a request and chat.
    Uses the same eligibility and privacy gate as the rest of Connect Week.
    """
    from crush_lu.services.crush_connect import is_catalogue_eligible

    membership = getattr(user, "crush_connect_membership", None)
    if membership is not None and membership.is_paused:
        return redirect("crush_lu:crush_connect_hub")
    if not user.is_staff and not (
        candidate_access_open() and is_catalogue_eligible(user)
    ):
        return redirect("crush_lu:crush_connect_teaser")
    return None


@crush_login_required
def connect_week_inbox(request):
    """The recipient's inbox of pending weekly requests."""
    user = request.user
    blocker = connect_inbox_blocker(user)
    if blocker is not None:
        return blocker

    # A LuxID-only recipient can accept and chat here without ever having
    # cycle_access_open (see docstring) — connect_week_home's "Your chats"
    # link is unreachable to them, so this is their only path back into an
    # already-open chat once the accept redirect's tab is gone.
    from crush_lu.services.connect_chat import user_has_non_closed_chat

    return render(
        request,
        "crush_lu/crush_connect/week_inbox.html",
        {
            "requests": get_pending_inbox(user),
            "has_non_closed_chat": user_has_non_closed_chat(user),
        },
    )


def answer_request(user, request_id: int, accept: bool, request):
    """Record the recipient's answer; returns the request as it now stands."""
    weekly_request = get_object_or_404(
        ConnectWeeklyRequest.objects.select_related("requester", "recipient"),
        pk=request_id,
        recipient=user,
    )
    return respond_to_weekly_request(weekly_request, accept=accept, request=request)


def answered_request_text(weekly_request):
    """What an answered request says to the recipient.

    respond_to_weekly_request can no-op either direction (already resolved
    in another tab, or an accept left PENDING because the requester lost
    eligibility / a block appeared) — so this reads the ACTUAL resulting
    status rather than trusting the requested action, and a no-op decline
    doesn't falsely tell the user "Declined" when nothing was recorded.
    """
    Status = ConnectWeeklyRequest.Status
    return {
        Status.ACCEPTED: _("It's mutual! Say hello — your chat is open."),
        Status.DECLINED: _("Declined — they won't be told."),
    }.get(weekly_request.status, _("This request is no longer available."))


@crush_login_required
def connect_week_request_respond(request, request_id: int):
    """Accept or decline a pending weekly request (POST only, recipient
    only). Same gate as ``connect_week_inbox``."""
    if request.method != "POST":
        return redirect("crush_lu:connect_week_inbox")

    blocker = connect_inbox_blocker(request.user)
    if blocker is not None:
        return blocker

    action = request.POST.get("action")
    if action not in {"accept", "decline"}:
        # Someone else's request is still a 404, with or without an action.
        get_object_or_404(ConnectWeeklyRequest, pk=request_id, recipient=request.user)
        return redirect("crush_lu:connect_week_inbox")
    updated = answer_request(request.user, request_id, action == "accept", request)
    text = answered_request_text(updated)
    if updated.status == ConnectWeeklyRequest.Status.ACCEPTED:
        messages.success(request, text)
        # The chat row exists by now (respond_to_weekly_request opens it via
        # get_or_create on this same accept), so land the recipient straight
        # in it instead of the pending-requests inbox they just cleared.
        return redirect("crush_lu:connect_week_chat_detail", chat_id=updated.chat.pk)
    messages.info(request, text)
    return redirect("crush_lu:connect_week_inbox")


def save_week_feedback(user, answers):
    """Store the verdict on the member's last completed week.

    ``answers`` holds ``action`` (``"dismiss"``), ``sentiment``,
    ``match_quality`` and ``comment``. Returns ``"none"`` (nothing is waiting
    for an answer), ``"dismissed"``, ``"incomplete"`` or ``"saved"``.
    """
    session = get_pending_feedback_session(user)
    if session is None:
        # Already answered, dismissed, or outside the window — say nothing and
        # send them back; a second tab that submitted first is not an error.
        return "none"

    if answers.get("action") == "dismiss":
        record_cycle_feedback(session, dismissed=True)
        return "dismissed"

    sentiment = answers.get("sentiment", "")
    if sentiment not in {c.value for c in ConnectCycleFeedback.Sentiment}:
        return "incomplete"

    # The second question is optional, so a junk value costs the member that
    # one answer rather than their whole submission. Validated against its own
    # choices even though the values currently match Sentiment's — the two
    # scales are separate questions and may diverge.
    match_quality = answers.get("match_quality", "")
    if match_quality not in {c.value for c in ConnectCycleFeedback.MatchQuality}:
        match_quality = ""

    record_cycle_feedback(
        session,
        sentiment=sentiment,
        match_quality=match_quality,
        comment=answers.get("comment", ""),
    )
    return "saved"


@crush_login_required
def connect_week_feedback(request):
    """Record the member's verdict on their last completed cycle (POST only).

    ``action=dismiss`` stores a dismissal so the prompt stops asking (see
    ``get_pending_feedback_session`` for why absence cannot mean "no"); any
    other action stores the answers.

    The session is re-resolved through ``get_pending_feedback_session`` rather
    than trusted from a posted id, so this endpoint can only ever write
    feedback for a cycle of the poster's own that is genuinely awaiting an
    answer — a stale form, a replayed POST, or a hand-crafted session id all
    land on "nothing pending" instead of writing a row.
    """
    if request.method != "POST":
        return redirect("crush_lu:connect_week_home")

    blocker = _connect_week_access_blocker(request.user)
    if blocker is not None:
        return blocker

    result = save_week_feedback(request.user, request.POST)
    if result == "incomplete":
        messages.error(request, _("Please tell us how the week went."))
    elif result == "saved":
        messages.success(request, _("Thank you — that helps us shape the next week."))
    return redirect("crush_lu:connect_week_home")
