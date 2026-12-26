"""Crush Connect Week service layer.

Builds the daily-card generation, 24h weekly review, one-or-none request,
and recipient-inbox mechanics on top of the models PR #883 shipped
(``crush_lu.models.crush_connect_cycle``) and the entitlement gate it added
(``crush_lu.connect_phase.cycle_access_open``).

Important design notes:

- Weekly request submission locks the owning session and rechecks eligibility
  and the one-request limit inside the transaction. Request responses and
  expiry also lock and refresh the request before transitioning it. SQLite
  ignores these row locks; concurrent behavior must be checked on PostgreSQL.
  Starting an active session retains the existing lifecycle behavior.
- Card questions reuse the *target's* existing 3 "Read-the-Photo" gate
  questions (``CrushConnectMembership.active_gate_questions``) instead of a
  new question bank. Guesses are recorded only in
  ``ConnectCycleCard.answers_json``; completing a card never creates a match,
  message, or request. The pool is narrowed to targets who already picked
  their 3 gate questions (mirrors ``GATE_QUESTION_COUNT``).
- Cross-cycle cards cool down for 30 elapsed days after assignment; current
  sessions never repeat a target. History remains intact. Unanswered requests
  cool down for 30 days after their deadline; refusals and safety exclusions
  remain permanent. Pending/accepted requests stay excluded in both directions.
- Accepting a weekly request opens a ``ConnectTemporaryChat`` row so a
  follow-up PR has something to build the coffee-planning chat UI on top of.
  This PR ships no chat UI — accepting just confirms the match.
- Daily-card selection is a seeded deterministic sample. Gender, age, identity,
  consent, prior connections, blocks, and cycle exclusions remain hard gates.
"""

from __future__ import annotations

import hashlib
import random
from datetime import date, timedelta
from typing import List, Tuple

from django.contrib.auth import get_user_model
from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.db.models import Count, Exists, OuterRef, Q
from django.utils import timezone
from crush_lu.services.photo_publication import primary_photo_in_review
from crush_lu.services.public_verification import (
    annotate_badges,
    badge_prefetch,
    bind_badges,
)

User = get_user_model()

# 2 x 5 = 10 targets per cycle (was 3 x 7 = 21). Measured on prod
# 2026-09-17: only 8 of 52 cycle members had >= 21 mutually eligible
# candidates; the median was 10.5. Under 3 x 7 the median member saw three
# days of cards and four empty ones. The shorter format is one the supply
# can actually fill, and closer to "deliberate and few" than 21 was.
CYCLE_LENGTH_DAYS = 5
CARDS_PER_DAY = 2
REVIEW_WINDOW_HOURS = 24


def _years_ago(years: int) -> date:
    """Approximate date offset by ``years``; good enough for age-range filters.
    Deliberately duplicated from ``services.crush_connect`` (a private helper
    there) rather than imported, to keep this module's dependency surface to
    public names only."""
    today = date.today()
    try:
        return today.replace(year=today.year - years)
    except ValueError:  # Feb-29 edge case
        return today.replace(year=today.year - years, day=28)


def _seeded_sample(candidates: List["User"], k: int, seed_key: str) -> List["User"]:
    """Deterministic, unweighted sample of up to ``k`` users from
    ``candidates``, seeded by ``seed_key`` — same inputs always produce the
    same picks (idempotent regeneration, agrees across workers)."""
    if k <= 0 or not candidates:
        return []
    seed = int.from_bytes(hashlib.sha256(seed_key.encode()).digest()[:8], "big")
    rng = random.Random(seed)
    ordered = sorted(candidates, key=lambda u: u.pk)
    keyed = sorted((rng.random(), u.pk, u) for u in ordered)
    return [u for _, _, u in keyed[:k]]


# ---------------------------------------------------------------------------
# Eligible pool
# ---------------------------------------------------------------------------


def _excluding_pair_requests(user, other_user):
    """Shared discovery/action protection, including historical refusals and closed chats."""
    from crush_lu.models.crush_connect_cycle import ConnectWeeklyRequest

    return ConnectWeeklyRequest.objects.filter(
        Q(requester=user, recipient=other_user)
        | Q(recipient=user, requester=other_user),
        status__in=[
            ConnectWeeklyRequest.Status.PENDING,
            ConnectWeeklyRequest.Status.ACCEPTED,
            ConnectWeeklyRequest.Status.DECLINED,
        ],
    )


def get_cycle_eligible_pool(user):
    """
    Users eligible to appear as one of ``user``'s Connect Week cards.

    Requester gate: ``cycle_access_open`` + approved profile + onboarded
    Connect membership. Unlike the coach-pick pool, this does not require
    Premium.

    Candidate filters mirror ``get_eligible_pool``'s target side (verified,
    onboarded, not coach-excluded, photo-share consent, has a photo, active
    within the inactivity window, identity-verified, not an assigned-coach
    pair) plus two Cycle-specific rules: the candidate must have their 3 gate
    questions picked (the cards need something to ask), and must not already
    have appeared in the current session or in the last 30 elapsed days.
    A legacy card has only a local date: conservatively exclude the whole
    cutoff date, rather than invent an impression time. Completed, ignored,
    and expired cards all use assignment time, not answer/expiry time.
    Active pair exclusions and pending/accepted requests apply symmetrically.
    """
    from crush_lu.connect_phase import cycle_access_open
    from crush_lu.models import EventConnection
    from crush_lu.models.crush_connect_cycle import (
        CONNECT_COOLDOWN_DAYS,
        ConnectCycleCard,
        ConnectPairExclusion,
        ConnectWeekSession,
    )
    from crush_lu.services.blocking import block_exists_subquery
    from crush_lu.services.crush_connect import (
        CONNECT_INACTIVITY_WINDOW_DAYS,
        GATE_QUESTION_COUNT,
        exclude_assigned_coach_pairs,
        filter_connect_identity_verified,
        filter_primary_photo_review_approved,
        recent_connect_activity,
    )

    if not cycle_access_open(user):
        return User.objects.none()

    user_profile = getattr(user, "crushprofile", None)
    if (
        user_profile is None
        or not user_profile.is_approved
        or not user_profile.is_active
        or user_profile.photo_review_status in ("needs_revision", "flagged_fake")
        # Not shown to others until a coach approves the photo: same both ways.
        or primary_photo_in_review(user_profile)
        or not user.is_active
    ):
        return User.objects.none()

    user_membership = getattr(user, "crush_connect_membership", None)
    if user_membership is None or not user_membership.is_participating:
        return User.objects.none()

    now = timezone.now()
    inactivity_cutoff = now - timedelta(days=CONNECT_INACTIVITY_WINDOW_DAYS)
    card_cutoff = now - timedelta(days=CONNECT_COOLDOWN_DAYS)
    already_carded_ids = (
        ConnectCycleCard.objects.filter(session__user=user)
        .filter(
            Q(generated_at__gt=card_cutoff)
            | Q(
                generated_at__isnull=True,
                generated_date__gte=timezone.localdate(
                    card_cutoff, timezone.get_default_timezone()
                ),
            )
            | Q(
                session__status__in=[
                    ConnectWeekSession.Status.ACTIVE,
                    ConnectWeekSession.Status.REVIEW_OPEN,
                ]
            )
        )
        .values("target_user_id")
    )

    sync_overdue_requests(user)
    active_request_subq = _excluding_pair_requests(user, OuterRef("pk"))

    excluded_ids: set[int] = set()
    for a, b in (
        ConnectPairExclusion.active(now=now)
        .filter(Q(user_a=user) | Q(user_b=user))
        .values_list("user_a_id", "user_b_id")
    ):
        excluded_ids.add(a)
        excluded_ids.add(b)
    excluded_ids.discard(user.pk)

    # A pair with any existing EventConnection (crush declared, connection
    # requested) is excluded from each other's cards, symmetrically — the
    # Connect Week doesn't carry the coach-pick pool's directional pre-`shared`-crush
    # exemption (no equivalent privacy concern here).
    existing_connection_subq = EventConnection.objects.filter(
        Q(requester=user, recipient=OuterRef("pk"))
        | Q(requester=OuterRef("pk"), recipient=user)
    )

    qs = filter_primary_photo_review_approved(
        (
            User.objects.filter(
                recent_connect_activity(inactivity_cutoff),
                is_active=True,
                crushprofile__verification_status="verified",
                crushprofile__is_active=True,
                crush_connect_membership__onboarded_at__isnull=False,
                crush_connect_membership__excluded_by_coach=False,
                crush_connect_membership__paused_at__isnull=True,
                crush_connect_membership__photo_share_consent=True,
            )
            .exclude(
                Q(crushprofile__photo_1="") | Q(crushprofile__photo_1__isnull=True)
            )
            .exclude(
                crushprofile__photo_review_status__in=["needs_revision", "flagged_fake"]
            )
            .exclude(pk__in=already_carded_ids)
            .exclude(pk__in=excluded_ids)
            .exclude(pk=user.pk)
            .annotate(
                _gate_q_count=Count(
                    "crush_connect_membership__gate_questions", distinct=True
                ),
                _has_connection=Exists(existing_connection_subq),
                _has_active_request=Exists(active_request_subq),
                _has_block=block_exists_subquery(user),
            )
            .filter(_gate_q_count__gte=GATE_QUESTION_COUNT)
            .filter(_has_connection=False)
            .filter(_has_active_request=False)
        )
        .filter(_has_block=False)
        .select_related("crushprofile", "crush_connect_membership")
    )
    qs = filter_connect_identity_verified(qs)
    qs = exclude_assigned_coach_pairs(qs, user)

    # --- Mutual gender preference (empty list = no preference, pass-through).
    # Copied from get_eligible_pool: JSONField array-containment lookups are
    # unreliable on SQLite, so the candidate-side check runs in Python.
    user_pref_genders = user_membership.preferred_genders or []
    if user_pref_genders:
        qs = qs.filter(crushprofile__gender__in=user_pref_genders)

    if user_profile.gender:
        gender = user_profile.gender
        eligible_pks = [
            u.pk
            for u in qs
            if not u.crush_connect_membership.preferred_genders
            or gender in u.crush_connect_membership.preferred_genders
        ]
        qs = User.objects.filter(pk__in=eligible_pks).select_related(
            "crushprofile", "crush_connect_membership"
        )

    # --- Mutual age range.
    user_age = user_profile.age
    if user_age is not None:
        qs = qs.filter(
            crush_connect_membership__preferred_age_min__lte=user_age,
            crush_connect_membership__preferred_age_max__gte=user_age,
        )

    pref_min = user_membership.preferred_age_min or 18
    pref_max = user_membership.preferred_age_max or 99
    latest_dob = _years_ago(pref_min)
    earliest_dob = _years_ago(pref_max + 1) + timedelta(days=1)
    qs = qs.filter(
        crushprofile__date_of_birth__lte=latest_dob,
        crushprofile__date_of_birth__gte=earliest_dob,
    )

    return qs.order_by("pk")


# ---------------------------------------------------------------------------
# Session lifecycle
# ---------------------------------------------------------------------------


def get_or_create_active_session(user):
    """Return the user's in-progress ``ConnectWeekSession`` (ACTIVE or
    REVIEW_OPEN), creating a new ACTIVE one only if they have none. Does NOT
    check ``cycle_access_open`` — callers gate access before calling this."""
    from crush_lu.models.crush_connect_cycle import ConnectWeekSession

    session = (
        ConnectWeekSession.objects.filter(
            user=user,
            status__in=[
                ConnectWeekSession.Status.ACTIVE,
                ConnectWeekSession.Status.REVIEW_OPEN,
            ],
        )
        .order_by("-started_at")
        .first()
    )
    if session is not None:
        return session
    return ConnectWeekSession.objects.create(user=user)


def _expire_incomplete_cards(session, up_to_day: int | None = None) -> None:
    """Flip every still-open card up to ``up_to_day`` (all days when
    ``None``) to expired."""
    from crush_lu.models.crush_connect_cycle import ConnectCycleCard

    qs = ConnectCycleCard.objects.filter(
        session=session, is_completed=False, is_expired=False
    )
    if up_to_day is not None:
        qs = qs.filter(day_number__lte=up_to_day)
    qs.update(is_expired=True)


def _compute_compatibility_highlight(session, completed=None):
    """Pick the session's one "Passt besonders gut zu dir" profile among its
    completed cards: highest cached Ideal-Crush ``MatchScore`` (neutral 0.5
    fallback, mirroring ``services.crush_connect._weight_for``), tie-broken
    by how well the member read that person's gate questions, then a
    deterministic seeded jitter so a genuine tie is stable but not always the
    lowest pk. Returns ``None`` if no card was completed."""
    from crush_lu.models import MatchScore
    from crush_lu.services.crush_connect import MATCHSCORE_NEUTRAL

    if completed is None:
        completed = get_review_cards(session)
    if not completed:
        return None

    target_ids = [c.target_user_id for c in completed]
    match_scores = {}
    for row in MatchScore.objects.filter(
        Q(user_a=session.user, user_b_id__in=target_ids)
        | Q(user_b=session.user, user_a_id__in=target_ids)
    ).values("user_a_id", "user_b_id", "score_final"):
        other = (
            row["user_b_id"]
            if row["user_a_id"] == session.user_id
            else row["user_a_id"]
        )
        match_scores[other] = row["score_final"]

    seed = int.from_bytes(
        hashlib.sha256(f"{session.pk}:highlight".encode()).digest()[:8], "big"
    )
    rng = random.Random(seed)

    def sort_key(card):
        base = match_scores.get(card.target_user_id, MATCHSCORE_NEUTRAL)
        align = (card.answers_json or {}).get("gate_align", 0)
        return (-base, -align, rng.random(), card.target_user_id)

    ranked = sorted(completed, key=sort_key)
    return ranked[0].target_user


def refresh_compatibility_highlight(session, visible_cards):
    """Keep the weekly highlight stable while visible, replacing stale targets."""
    if session.compatibility_highlight_user_id in {
        card.target_user_id for card in visible_cards
    }:
        return
    highlight = _compute_compatibility_highlight(session, completed=visible_cards)
    highlight_id = highlight.pk if highlight else None
    if session.compatibility_highlight_user_id != highlight_id:
        session.compatibility_highlight_user_id = highlight_id
        session.save(update_fields=["compatibility_highlight_user"])


def sync_session_state(session):
    """Advance a session's day/review bookkeeping to "now".

    Source of truth is wall-clock elapsed days since ``started_at``, not the
    lazily-updated ``current_day_number`` display field — so a session that
    hasn't been visited in a few days still catches up correctly on the next
    visit: any still-incomplete cards for elapsed days flip ``is_expired``,
    ``current_day_number`` advances, and the 24h review opens once the last
    cycle day has fully elapsed. The review itself closes (-> COMPLETED) independently once
    its own 24h window elapses; a still-pending weekly request is NOT forced
    to resolve at that point (the recipient's response window is tracked on
    the request, not the session — see ``sync_request_state``). Idempotent:
    calling this twice in a row without time passing is a no-op the second
    time. Terminal sessions (COMPLETED/EXPIRED/ABANDONED) are returned as-is.
    """
    from crush_lu.models.crush_connect_cycle import ConnectWeekSession

    Status = ConnectWeekSession.Status
    if session.status not in (Status.ACTIVE, Status.REVIEW_OPEN):
        return session

    now = timezone.now()

    if session.status == Status.ACTIVE:
        start_date = timezone.localtime(session.started_at).date()
        elapsed_days = (timezone.localdate() - start_date).days
        wall_day = elapsed_days + 1  # 1-indexed: elapsed_days=0 -> still day 1

        if wall_day > CYCLE_LENGTH_DAYS:
            # Every day, not just up to CYCLE_LENGTH_DAYS: a session that
            # started under a longer cycle (the 7 -> 5 change shipped with
            # 35 sessions in flight) still owns cards with a higher
            # day_number, and those must not stay live behind a review.
            _expire_incomplete_cards(session)
            if session.current_day_number != CYCLE_LENGTH_DAYS:
                session.current_day_number = CYCLE_LENGTH_DAYS
                session.save(update_fields=["current_day_number"])
            highlight = _compute_compatibility_highlight(session)
            session.open_weekly_review(highlight_user=highlight)
        else:
            _expire_incomplete_cards(session, up_to_day=wall_day - 1)
            if wall_day != session.current_day_number:
                session.current_day_number = wall_day
                session.save(update_fields=["current_day_number"])
        return session

    # REVIEW_OPEN
    if session.review_expires_at and now >= session.review_expires_at:
        session.status = Status.COMPLETED
        session.is_review_open = False
        session.completed_at = now
        session.save(update_fields=["status", "is_review_open", "completed_at"])
    return session


# ---------------------------------------------------------------------------
# Daily cards
# ---------------------------------------------------------------------------


def get_or_create_todays_cards(session):
    """Idempotently return (creating on first visit) today's up-to-``CARDS_PER_DAY``
    for an ACTIVE session. Returns the persisted cards for a day already
    generated (even fewer, if the pool ran dry) without re-rolling.
    Returns ``[]`` for a non-ACTIVE session or a day beyond the cycle."""
    from crush_lu.models.crush_connect_cycle import ConnectCycleCard, ConnectWeekSession

    day = session.current_day_number
    existing = list(
        ConnectCycleCard.objects.filter(session=session, day_number=day)
        .select_related(
            "target_user__crushprofile", "target_user__crush_connect_membership"
        )
        .order_by("card_index")
    )
    if existing:
        # The persisted day is an immutable snapshot, but a member-controlled
        # pause (or an account/moderation deactivation) takes effect at render
        # time. Do not refill vacated slots: doing so would silently change the
        # already-issued day and can exceed the per-day card contract on resume.
        return [
            card
            for card in existing
            if card.target_user.is_active
            and card.target_user.crushprofile.is_active
            and card.target_user.crush_connect_membership.is_participating
        ]

    if session.status != ConnectWeekSession.Status.ACTIVE or day > CYCLE_LENGTH_DAYS:
        return []

    pool = list(
        get_cycle_eligible_pool(session.user).prefetch_related(
            "crush_connect_membership__gate_questions__question"
        )
    )
    if not pool:
        return []

    # The cooldown lets a past target re-enter the pool, so a repeat must not
    # compete on equal terms with someone this member has never been shown:
    # fresh targets fill the day first, repeats only fill what is left.
    seen_ids = set(
        ConnectCycleCard.objects.filter(
            session__user=session.user, target_user_id__in=[u.pk for u in pool]
        ).values_list("target_user_id", flat=True)
    )
    fresh = [u for u in pool if u.pk not in seen_ids]
    repeats = [u for u in pool if u.pk in seen_ids]
    wanted = min(CARDS_PER_DAY, len(pool))
    seed_key = f"{session.pk}:{day}"
    chosen = _seeded_sample(fresh, wanted, seed_key=seed_key)
    if len(chosen) < wanted:
        chosen += _seeded_sample(
            repeats, wanted - len(chosen), seed_key=f"{seed_key}:repeat"
        )

    cards = []
    with transaction.atomic():
        for idx, target in enumerate(chosen, start=1):
            card, _created = ConnectCycleCard.objects.get_or_create(
                session=session,
                day_number=day,
                card_index=idx,
                defaults={
                    "target_user": target,
                    "generated_date": timezone.localdate(),
                },
            )
            cards.append(card)
    return cards


def record_card_answer(card, guesses: dict):
    """Record a member's private guesses at one of today's cards.

    ``guesses`` is ``{question_id: bool}`` for the target's 3 gate questions.
    Stored only on the card. Also stores ``gate_align`` (0-3), used to break
    ties when picking the review's compatibility highlight.
    """
    from crush_lu.services.crush_connect import owner_gate_truths

    truths = owner_gate_truths(card.target_user)
    align = sum(1 for qid, truth in truths.items() if guesses.get(qid) == truth)
    card.answers_json = {
        "guesses": {str(qid): bool(val) for qid, val in guesses.items()},
        "gate_align": align,
    }
    card.is_completed = True
    card.completed_at = timezone.now()
    card.save(update_fields=["answers_json", "is_completed", "completed_at"])
    return card


def visible_cycle_cards(cards, viewer):
    """Recheck photo consent and safety before exposing stored card snapshots."""
    from django.db.models import QuerySet
    from crush_lu.models import ConnectCycleCard
    from crush_lu.services.blocking import blocked_user_ids
    from crush_lu.services.crush_connect import (
        exclude_assigned_coach_pairs,
        filter_catalogue_eligible,
    )

    eligible = filter_catalogue_eligible(User.objects.all())
    from crush_lu.services.event_lobby import hidden_encounter_user_ids

    eligible = exclude_assigned_coach_pairs(eligible, viewer).exclude(
        pk__in=blocked_user_ids(viewer) | hidden_encounter_user_ids(viewer)
    )
    # Reviews and summaries stay lazy until all eligibility predicates apply.
    # Generation can return a list; reload its surviving rows in one query,
    # preserving its original order and preloading the permitted profile fields.
    card_ids = None
    if not isinstance(cards, QuerySet):
        card_ids = [card.pk for card in cards]
        if not card_ids:
            return []
        cards = ConnectCycleCard.objects.filter(pk__in=card_ids)

    visible = list(
        annotate_badges(
            cards.filter(target_user_id__in=eligible.values("pk")), "target_user_id"
        )
        .select_related(
            "target_user__crushprofile", "target_user__crush_connect_membership"
        )
        .select_related("target_user__crushprofile__connect_real_person_badge")
        .prefetch_related(
            "target_user__crushprofile__photo_review_states",
            "target_user__crushprofile__photo_framings",
        )
    )
    for card in visible:
        bind_badges(card, card.target_user.crushprofile)
    if card_ids is None:
        return visible
    by_id = {card.pk: card for card in visible}
    return [by_id[pk] for pk in card_ids if pk in by_id]


def week_timeline_state(session, sent_request=None):
    """Compact 5-step Connect Week timeline state: Discover -> Review ->
    One request -> Chat -> Coffee. Never invents a duration — every value
    is read off the session / request state machine (``CYCLE_LENGTH_DAYS``,
    ``REVIEW_WINDOW_HOURS``, the model's own ``review_expires_at`` /
    ``ConnectWeeklyRequest.expires_at``).

    Returns ``{"step": 1-5, "next_kind": "opens"|"closes"|"waiting"|None,
    "next_at": date/datetime or None}``, or ``None`` ("no timeline to
    show") when there is no reliable step to report:

    - the weekly request ended without a chat (DECLINED / EXPIRED /
      CANCELLED). ``can_send_weekly_request()`` rejects a second request,
      so reverting to "Review closes …" would imply the member can still
      choose;
    - the session left ACTIVE/REVIEW_OPEN (COMPLETED/EXPIRED/ABANDONED)
      without an open chat. A session completes on its review-window
      timeout whatever the request state, so an ACCEPTED request whose chat
      is still open keeps its Chat/Coffee step instead of vanishing;
    - the request was ACCEPTED but its chat has since closed, expired or
      been blocked — in any session status, the chat is synced first.

    ``sent_request`` is the session's single ``ConnectWeeklyRequest`` (or
    ``None``) when the caller already has it; passing it avoids a redundant
    query.
    """
    if session is None:
        return {"step": 1, "next_kind": None, "next_at": None}
    if session.status == session.Status.REVIEW_OPEN:
        if sent_request is None:
            sent_request = session.weekly_requests.order_by("-sent_at").first()
        if sent_request is None:
            return {
                "step": 2,
                "next_kind": "closes",
                "next_at": session.review_expires_at,
            }
        if sent_request.status == sent_request.Status.ACCEPTED:
            return _open_chat_timeline_step(sent_request)
        if sent_request.status == sent_request.Status.PENDING:
            return {
                "step": 3,
                "next_kind": "waiting",
                "next_at": sent_request.expires_at,
            }
        # DECLINED / EXPIRED / CANCELLED: the one-shot flow has ended.
        return None
    if session.status == session.Status.ACTIVE:
        review_date = timezone.localtime(session.started_at).date() + timedelta(
            days=CYCLE_LENGTH_DAYS
        )
        return {"step": 1, "next_kind": "opens", "next_at": review_date}
    # Terminal statuses (COMPLETED / EXPIRED / ABANDONED): falling through to
    # the ACTIVE branch above would show "Review opens <date>" with
    # started_at + CYCLE_LENGTH_DAYS already in the past. Only an accepted
    # request whose chat is still open has a later step to report.
    if sent_request is None:
        sent_request = session.weekly_requests.order_by("-sent_at").first()
    if sent_request is None or sent_request.status != sent_request.Status.ACCEPTED:
        return None
    return _open_chat_timeline_step(sent_request)


def _open_chat_timeline_step(sent_request):
    """The Chat/Coffee step for an ACCEPTED request, or ``None`` once its
    chat is missing or no longer open. Shared by the REVIEW_OPEN and the
    terminal-session branches so neither trusts the request status alone."""
    from crush_lu.services.connect_summary import _open_chats

    try:
        chat = sent_request.chat
    except ObjectDoesNotExist:
        return None
    # A read-only check against the Chats tab's own definition of "open"
    # (expiry, blocks from any surface, inactive or excluded participants).
    # Summaries must not run sync_chat_state: rendering the hub may not
    # close a chat as a side effect.
    if not _open_chats(chat.participant_1).filter(pk=chat.pk).exists():
        return None
    return _chat_timeline_step(sent_request)


def _chat_timeline_step(sent_request):
    """Step 4 ("Chat") until a coffee plan exists on the opened chat; once
    one is proposed/accepted/rescheduled/confirmed, step 5 ("Coffee") — a
    cancelled plan drops back to step 4 since the pair is still just
    chatting."""
    step = 4
    try:
        coffee_date = sent_request.chat.coffee_date
    except ObjectDoesNotExist:
        coffee_date = None
    if coffee_date is not None and coffee_date.status != coffee_date.Status.CANCELLED:
        step = 5
    return {"step": step, "next_kind": None, "next_at": None}


def get_review_cards(session):
    """Every completed card from the session, for the 24h review grid —
    normally up to ``CARDS_PER_DAY x CYCLE_LENGTH_DAYS``, fewer if the pool ran dry some days or
    a day was missed.

    No gate-questions prefetch here deliberately: the review must show the
    questions the member's stored ``answers_json.guesses`` were actually
    scored against, not the target's CURRENT (possibly re-picked) gate
    questions — see the caller (``views_connect_cycle.connect_week_review``),
    which resolves question text from the stored guess keys instead of
    ``CrushConnectMembership.active_gate_questions``.
    """
    return visible_cycle_cards(
        session.cards.filter(
            is_completed=True,
            target_user__is_active=True,
            target_user__crushprofile__is_active=True,
            target_user__crush_connect_membership__paused_at__isnull=True,
            target_user__crush_connect_membership__excluded_by_coach=False,
        )
        .select_related(
            "target_user__crushprofile", "target_user__crush_connect_membership"
        )
        .order_by("day_number", "card_index"),
        session.user,
    )


# ---------------------------------------------------------------------------
# Weekly request (one-or-none) + recipient inbox
# ---------------------------------------------------------------------------


@transaction.atomic
def sync_request_state(weekly_request):
    """Flip a PENDING request past its 24h ``expires_at`` to EXPIRED and
    start a pair cooldown from that deadline — re-checked at every read/action point
    since the row itself is immutable once sent.

    Both writes are one ``transaction.atomic()`` block: this function's only
    entry guard is ``status == PENDING``, so a partial failure that left
    ``status`` at EXPIRED without the exclusion row would never be retried —
    every future call would see the row as already EXPIRED and skip both
    writes, silently breaking the request cooldown guarantee.
    Atomicity makes a mid-write failure roll back to
    PENDING instead, so the next sync retries both writes together.
    """
    from crush_lu.models.crush_connect_cycle import (
        ConnectPairExclusion,
        ConnectWeeklyRequest,
    )

    fresh = (
        type(weekly_request)
        .objects.select_for_update(of=("self",))
        .get(pk=weekly_request.pk)
    )
    weekly_request.status = fresh.status
    weekly_request.expires_at = fresh.expires_at
    weekly_request.responded_at = fresh.responded_at
    if (
        weekly_request.status == ConnectWeeklyRequest.Status.PENDING
        and timezone.now() > weekly_request.expires_at
    ):
        with transaction.atomic():
            weekly_request.status = ConnectWeeklyRequest.Status.EXPIRED
            weekly_request.save(update_fields=["status"])
            ConnectPairExclusion.exclude_pair(
                weekly_request.requester,
                weekly_request.recipient,
                reason=ConnectPairExclusion.Reason.REQUEST_EXPIRED,
            )
    return weekly_request


def sync_overdue_requests(user, other_user=None):
    """Expire ``user``'s overdue PENDING requests (optionally only those with
    ``other_user``) so the rolling cooldown starts from the original deadline.

    Expiry is otherwise lazy: a request nobody revisits would stay PENDING and,
    because the pair filters treat PENDING as excluding, block the pair forever.
    Bounded by the member's own requests, which are one-shot per session.
    """
    from crush_lu.models.crush_connect_cycle import ConnectWeeklyRequest

    overdue = ConnectWeeklyRequest.objects.filter(
        Q(requester=user) | Q(recipient=user),
        status=ConnectWeeklyRequest.Status.PENDING,
        expires_at__lt=timezone.now(),
    )
    if other_user is not None:
        overdue = overdue.filter(Q(requester=other_user) | Q(recipient=other_user))
    for weekly_request in overdue.select_related("requester", "recipient"):
        sync_request_state(weekly_request)


def can_send_weekly_request(session, requester, recipient) -> Tuple[bool, str]:
    """Whether ``requester`` may send their one weekly request to
    ``recipient`` from ``session``'s review. Returns ``(allowed, reason)`` —
    reason is a machine code for the view layer. The card is an immutable
    snapshot, so live eligibility is re-checked before acting on it —
    the completed card was pinned when it was generated; the recipient may
    have been rejected, coach-excluded, or unlinked LuxID since. Also
    re-checks ``is_assigned_coach_pair``: ``get_cycle_eligible_pool`` only
    excludes coach/member pairs at card-*generation* time, and a coach
    assignment made after that (the door assigns one on first attendance)
    must retire the card, not just hide it from future pools."""
    from crush_lu.models.crush_connect_cycle import ConnectPairExclusion
    from crush_lu.services.blocking import is_blocked_pair
    from crush_lu.services.crush_connect import (
        is_assigned_coach_pair,
        is_catalogue_eligible,
    )

    if session.user_id != requester.pk:
        return False, "not_owner"
    if not session.is_review_active:
        return False, "review_closed"
    if not session.cards.filter(target_user=recipient, is_completed=True).exists():
        return False, "not_in_review"
    if session.weekly_requests.exists():
        # One-or-none is a one-shot action: once used, it's used regardless of
        # the outcome (pending/accepted/declined/expired/cancelled).
        return False, "already_sent"
    if is_assigned_coach_pair(requester, recipient):
        return False, "recipient_unavailable"
    if not is_catalogue_eligible(requester):
        return False, "requester_unavailable"
    if not is_catalogue_eligible(recipient):
        return False, "recipient_unavailable"
    if is_blocked_pair(requester, recipient):
        return False, "blocked"
    sync_overdue_requests(requester, recipient)
    if _excluding_pair_requests(requester, recipient).exists():
        return False, "excluded"
    if ConnectPairExclusion.are_excluded(requester, recipient):
        return False, "excluded"
    return True, "ok"


def send_weekly_request(session, requester, recipient, request=None):
    """Create the session's single ``ConnectWeeklyRequest`` and notify the
    recipient. Raises ``ValueError(reason)`` when ``can_send_weekly_request``
    fails — callers should have checked first; this is the race-condition
    safety net."""
    from crush_lu.models.crush_connect_cycle import (
        ConnectWeeklyRequest,
        ConnectWeekSession,
    )

    with transaction.atomic():
        session = ConnectWeekSession.objects.select_for_update().get(pk=session.pk)
        # Each member's request locks only their own session, so reciprocal
        # sends would both pass the pair check. Serialize on the pair by
        # locking both user rows in pk order, so two sends cannot deadlock
        # each other. The lock must be FOR NO KEY UPDATE: it still conflicts
        # with itself, but not with the FOR KEY SHARE that PostgreSQL's
        # deferred FK checks take at COMMIT. Writers that lock a request first
        # and then insert a ConnectPairExclusion (sync_request_state,
        # respond_to_weekly_request) take that KEY SHARE on
        # these users at commit, while the pair sync in can_send_weekly_request
        # waits on their request lock, so a plain FOR UPDATE here would
        # deadlock with them. SQLite ignores row locks; this is structural.
        list(
            User.objects.select_for_update(no_key=True)
            .filter(pk__in=[requester.pk, recipient.pk])
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        requester = User.objects.select_related(
            "crushprofile", "crush_connect_membership"
        ).get(pk=requester.pk)
        recipient = User.objects.select_related(
            "crushprofile", "crush_connect_membership"
        ).get(pk=recipient.pk)
        allowed, reason = can_send_weekly_request(session, requester, recipient)
        if not allowed:
            raise ValueError(reason)
        card = session.cards.get(target_user=recipient, is_completed=True)
        weekly_request = ConnectWeeklyRequest.objects.create(
            session=session,
            requester=requester,
            recipient=recipient,
            target_card=card,
        )
    _notify_weekly_request_received(weekly_request, request=request)
    return weekly_request


@transaction.atomic
def respond_to_weekly_request(weekly_request, accept: bool, request=None):
    """Record the recipient's decision on a pending weekly request.

    Accept -> opens a ``ConnectTemporaryChat`` (no UI yet — a follow-up PR
    builds on this row) and notifies the requester.
    Decline (explicit, ``accept=False``) -> always permanently excludes the
    pair; the requester is never told a decline happened (only that it's no
    longer pending), preserving the product's silent-decline privacy contract.

    An accept where a block appeared, the requester lost catalogue
    eligibility (rejection, coach exclusion, LuxID unlink), or the pair
    became an assigned coach/client pair (a door check-in during the 24h
    response window), since the request was sent leaves the request
    untouched (still PENDING) rather than silently declining it — same
    Unlike an explicit decline, this is often a transient/recoverable state
    (re-verify, re-link), so it must NOT write a permanent exclusion; the
    view layer's inbox listing (``get_pending_inbox``) already hides it from
    the recipient in the meantime, and this is the race-condition safety net
    for a request already open in a stale tab.
    """
    from crush_lu.models.crush_connect_cycle import (
        ConnectPairExclusion,
        ConnectTemporaryChat,
        ConnectWeeklyRequest,
    )
    from crush_lu.services.blocking import is_blocked_pair
    from crush_lu.services.crush_connect import (
        is_assigned_coach_pair,
        is_catalogue_eligible,
    )

    weekly_request = (
        ConnectWeeklyRequest.objects.select_for_update(of=("self",))
        .select_related(
            "requester__crushprofile",
            "requester__crush_connect_membership",
            "recipient__crushprofile",
            "recipient__crush_connect_membership",
        )
        .get(pk=weekly_request.pk)
    )
    sync_request_state(weekly_request)
    if weekly_request.status != ConnectWeeklyRequest.Status.PENDING:
        return weekly_request

    if accept and (
        is_blocked_pair(weekly_request.requester, weekly_request.recipient)
        or is_assigned_coach_pair(weekly_request.requester, weekly_request.recipient)
        or not is_catalogue_eligible(weekly_request.requester)
        or not is_catalogue_eligible(weekly_request.recipient)
    ):
        return weekly_request

    weekly_request.responded_at = timezone.now()

    # Each branch's status save + its dependent row (chat / permanent
    # exclusion) is one atomic unit — same reasoning as sync_request_state's:
    # this function only acts on status == PENDING, so a write that leaves
    # the status changed without its dependent row would never be retried.
    if accept:
        with transaction.atomic():
            weekly_request.status = ConnectWeeklyRequest.Status.ACCEPTED
            weekly_request.save(update_fields=["status", "responded_at"])
            ConnectTemporaryChat.objects.get_or_create(
                request=weekly_request,
                defaults={
                    "participant_1": weekly_request.requester,
                    "participant_2": weekly_request.recipient,
                },
            )
        transaction.on_commit(
            lambda: _notify_weekly_request_accepted(weekly_request, request=request)
        )
    else:
        with transaction.atomic():
            weekly_request.status = ConnectWeeklyRequest.Status.DECLINED
            weekly_request.save(update_fields=["status", "responded_at"])
            ConnectPairExclusion.exclude_pair(
                weekly_request.requester,
                weekly_request.recipient,
                reason=ConnectPairExclusion.Reason.REQUEST_DECLINED,
            )
    return weekly_request


def get_pending_inbox(user):
    """The recipient's live pending weekly requests — sync-checked for 24h
    expiry, filtered against blocks and assigned-coach pairs, and hidden once
    the requester loses catalogue eligibility (rejection, coach exclusion,
    LuxID unlink) since sending. Accepting a request from someone who can
    no longer be reached on the platform, or who has since become the
    recipient's assigned coach/client, must not be offered."""
    from crush_lu.models.crush_connect_cycle import ConnectWeeklyRequest
    from crush_lu.services.blocking import blocked_user_ids
    from crush_lu.services.crush_connect import (
        exclude_assigned_coach_pairs,
        is_catalogue_eligible,
        require_crush_activity,
    )
    from crush_lu.services.event_lobby import hidden_encounter_user_ids

    candidates = (
        exclude_assigned_coach_pairs(
            ConnectWeeklyRequest.objects.filter(
                recipient=user, status=ConnectWeeklyRequest.Status.PENDING
            ),
            user,
            field="requester_id",
        )
        .exclude(
            requester_id__in=blocked_user_ids(user) | hidden_encounter_user_ids(user)
        )
        .select_related(
            "requester__crushprofile",
            "requester__crush_connect_membership",
            "target_card",
            # The coach-verified badge each request card may show.
            "requester__crushprofile__connect_real_person_badge",
        )
        .prefetch_related(
            badge_prefetch("requester__crushprofile"),
            "requester__crush_connect_membership__interests",
            # Each request card shows up to three photos (photo_framing).
            "requester__crushprofile__photo_framings",
        )
        .order_by("-sent_at")
    )
    if require_crush_activity():
        candidates = candidates.select_related("requester__activity")
    fresh = [sync_request_state(r) for r in candidates]
    return [
        r
        for r in fresh
        if r.status == ConnectWeeklyRequest.Status.PENDING
        and is_catalogue_eligible(r.requester)
    ]


# ---------------------------------------------------------------------------
# Reminder for a request that is still unanswered (hourly sweep)
# ---------------------------------------------------------------------------

# Measured on prod over the 90 days to 2026-11-10: 58% of requests expired
# unanswered although the request email went out for ~97% of them. The one
# notice arrives at whatever hour the sender chose, and nothing followed it.
#
# The reminder goes out at the first sweep, in waking hours, that finds the
# request within REQUEST_REMINDER_LEAD_HOURS of its deadline. The quiet period
# is 11 hours and the sweep is hourly, so a 14-hour lead always contains a
# waking sweep that leaves the member about two hours or more to answer.
# Expressed relative to ``expires_at``, so it holds if the window changes.
REQUEST_REMINDER_LEAD_HOURS = 14
# Not worth a nudge the member cannot act on (only reached after an outage).
REQUEST_REMINDER_MIN_HOURS_LEFT = 1
# No reminder between 21:00 and 08:00 Luxembourg time.
REQUEST_REMINDER_QUIET_FROM_HOUR = 21
REQUEST_REMINDER_QUIET_UNTIL_HOUR = 8
# Sends are synchronous inside the timer's request; the rest waits an hour.
REQUEST_REMINDER_BATCH = 20


def send_due_request_reminders(*, now=None, dry_run=False) -> dict:
    """Remind each recipient once about a request that is about to expire.

    Reads ``ConnectWeeklyRequest`` rows only. It must never advance a
    session: syncing a dormant member's session opens their 24h review while
    they are away (ai-memory-hub/memories/crush-connect-cycle-lazy-state-machine.md).
    Syncing the recipient's own overdue *requests*, which ``get_pending_inbox``
    does, is safe: those are already dead.

    A request is reminded only if the recipient's inbox would show it right
    now, so nobody is sent to a page that hides the request (block, assigned
    coach pair, requester no longer eligible).

    Once only: the bell row carries a ``dedupe_key`` that the database accepts
    a single time. The claim is written before the email and the push, so a
    delivery that fails afterwards is not retried; the reminder is best
    effort and the request's own notice has already gone out.

    Returns counters for the sweep's log line.
    """
    from crush_lu.connect_phase import candidate_access_open
    from crush_lu.models import Notification
    from crush_lu.models.crush_connect_cycle import ConnectWeeklyRequest
    from crush_lu.notification_service import (
        NotificationType,
        connect_week_request_reminder_key,
        notify_connect_week_request_reminder,
    )
    from crush_lu.services.crush_connect import is_catalogue_eligible

    import logging

    logger = logging.getLogger(__name__)
    now = now if now is not None else timezone.now()
    counts = {
        "quiet_hours": False,
        "due": 0,
        "sent": 0,
        "hidden": 0,
        "already_claimed": 0,
        "failed": 0,
    }

    # Only the hour is read off the local clock; the window itself is
    # computed on the UTC ``now``, so a daylight-saving change cannot skew it.
    local_hour = timezone.localtime(now).hour
    if not (
        REQUEST_REMINDER_QUIET_UNTIL_HOUR
        <= local_hour
        < REQUEST_REMINDER_QUIET_FROM_HOUR
    ):
        counts["quiet_hours"] = True
        return counts

    reminder_type = NotificationType.CONNECT_WEEK_REQUEST_REMINDER.value
    candidates = list(
        ConnectWeeklyRequest.objects.filter(
            status=ConnectWeeklyRequest.Status.PENDING,
            expires_at__gt=now + timedelta(hours=REQUEST_REMINDER_MIN_HOURS_LEFT),
            expires_at__lte=now + timedelta(hours=REQUEST_REMINDER_LEAD_HOURS),
            recipient__is_active=True,
        )
        .select_related("requester__crushprofile", "recipient__crushprofile")
        .order_by("expires_at", "pk")
    )
    # The claim keys are per request, so the "already reminded" test is one
    # query over the candidates' keys rather than a correlated subquery.
    claimed = set(
        Notification.objects.filter(
            notification_type=reminder_type,
            dedupe_key__in=[connect_week_request_reminder_key(r) for r in candidates],
        ).values_list("user_id", "dedupe_key")
    )
    due = [
        r
        for r in candidates
        if (r.recipient_id, connect_week_request_reminder_key(r)) not in claimed
    ][:REQUEST_REMINDER_BATCH]
    counts["due"] = len(due)
    if dry_run:
        return counts

    for weekly_request in due:
        try:
            recipient = weekly_request.recipient
            # The gate of views_connect_cycle.connect_week_inbox (a paused
            # member is not catalogue eligible), then the inbox's own list.
            visible = (
                candidate_access_open()
                and is_catalogue_eligible(recipient)
                and any(
                    shown.pk == weekly_request.pk
                    for shown in get_pending_inbox(recipient)
                )
            )
            if not visible:
                counts["hidden"] += 1
                continue
            result = notify_connect_week_request_reminder(recipient, weekly_request)
            if result.deduped:
                counts["already_claimed"] += 1
            else:
                counts["sent"] += 1
                logger.info(
                    "Connect Week request %s: reminder sent "
                    "(email=%s, push=%s, errors=%s)",
                    weekly_request.pk,
                    result.email_sent,
                    result.push_success_count,
                    len(result.errors),
                )
        except Exception:  # noqa: BLE001 - one request must not stop the sweep
            counts["failed"] += 1
            logger.exception(
                "Connect Week request %s: reminder failed", weekly_request.pk
            )
    return counts


# ---------------------------------------------------------------------------
# Notifications — in-app bell + email, never block the caller
# ---------------------------------------------------------------------------


def _notify_weekly_request_received(weekly_request, request=None):
    """Email + push + bell to the recipient, in *their* language, via
    ``NotificationService`` — and never blocks the caller.

    This used to write a bell row only, rendered in whatever locale the
    sender's view had active. On prod (2026-09-17) 17 of 24 requests
    expired without the recipient ever seeing them."""
    try:
        from crush_lu.notification_service import notify_connect_week_request

        notify_connect_week_request(
            weekly_request.recipient, weekly_request, request=request
        )
    except Exception:  # pragma: no cover - notification must never block
        import logging

        logging.getLogger(__name__).exception(
            "Connect Week request-received notification failed"
        )


def _notify_weekly_request_accepted(weekly_request, request=None):
    try:
        from django.urls import reverse
        from django.utils.translation import gettext as _g

        from crush_lu.models import Notification

        Notification.objects.create(
            user=weekly_request.requester,
            notification_type="connect_week_request_accepted",
            title=_g("It's mutual!"),
            body=_g("%(name)s said yes — your chat is open.")
            % {"name": weekly_request.recipient.first_name or _g("They")},
            link_url=reverse("crush_lu:connect_week_home"),
            metadata={"weekly_request_id": weekly_request.pk},
        )
    except Exception:  # pragma: no cover
        import logging

        logging.getLogger(__name__).exception(
            "Connect Week request-accepted notification failed"
        )

    from crush_lu import member_app_push

    member_app_push.alert_request_accepted(weekly_request)


# ---------------------------------------------------------------------------
# Post-cycle feedback (Task 13.4)
# ---------------------------------------------------------------------------

FEEDBACK_PROMPT_WINDOW_DAYS = 7


def get_pending_feedback_session(user):
    """The member's most recently COMPLETED cycle that still deserves a
    feedback prompt, or ``None``.

    Three conditions, and all three matter:

    - **Completed.** A cycle in REVIEW_OPEN is still being played; asking "how
      was your week" before the member has sent their one request would bias
      the answer and cost them the review time.
    - **No feedback row.** ``ConnectCycleFeedback`` is a ``OneToOne``, and a
      dismissal writes a row just like a submission does — so a member who
      closed the prompt is never asked about that cycle again.
    - **Completed within ``FEEDBACK_PROMPT_WINDOW_DAYS``.** This is the exit.
      ``connect_week_home`` opens a NEW session the moment the old one
      completes, so no page ever naturally stops rendering the prompt; without
      a recency window an unanswered, undismissed cycle would follow the member
      into every future week forever. A week-old verdict is also worth little,
      so nothing is lost by letting it lapse.

    Only the latest completed session is considered — a member returning after
    a long absence is asked about the week they just finished, never handed a
    backlog of surveys.
    """
    from crush_lu.models.crush_connect_cycle import ConnectWeekSession

    cutoff = timezone.now() - timedelta(days=FEEDBACK_PROMPT_WINDOW_DAYS)
    return (
        ConnectWeekSession.objects.filter(
            user=user,
            status=ConnectWeekSession.Status.COMPLETED,
            completed_at__isnull=False,
            completed_at__gte=cutoff,
            feedback__isnull=True,
        )
        .order_by("-completed_at")
        .first()
    )


def record_cycle_feedback(
    session, sentiment="", match_quality="", comment="", dismissed=False
):
    """Store one member's verdict on ``session`` (or their dismissal).

    ``get_or_create`` on the session, not ``create``: the prompt is a plain
    form POST, so a double-submit (impatient tap, back button) must land on the
    existing row rather than raising ``IntegrityError`` at the user. The first
    answer wins — a later POST for the same cycle is ignored, which is also why
    a stray dismissal cannot erase a verdict already given.

    Returns:
        tuple[ConnectCycleFeedback, bool]: the row and whether it was created.
    """
    from crush_lu.models.crush_connect_cycle import ConnectCycleFeedback

    return ConnectCycleFeedback.objects.get_or_create(
        session=session,
        defaults={
            "user": session.user,
            "sentiment": sentiment,
            "match_quality": match_quality,
            "comment": (comment or "").strip()[:1000],
            "dismissed": dismissed,
        },
    )
