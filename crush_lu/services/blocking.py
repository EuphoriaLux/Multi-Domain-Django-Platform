"""
Peer-block enforcement helpers.

A ``UserBlock`` is one-directional in storage but enforced *symmetrically*: once
A blocks B, neither should encounter the other on Connect, coach-pick, or event
connection surfaces. Centralising the symmetric ``Q(...) | Q(...)`` here keeps it
out of every call site and matches the ``existing_connection_subq`` idiom already
used in ``services.crush_connect``.
"""

from __future__ import annotations

from django.db.models import Exists, OuterRef, Q

from crush_lu.request_memo import remember


def blocked_user_ids(user) -> set[int]:
    """Set of user ids ``user`` can no longer see (symmetric — blocked + blockers)."""
    from crush_lu.models import UserBlock

    ids = remember(
        ("blocked_user_ids", getattr(user, "pk", user)),
        lambda: frozenset(UserBlock.objects.blocked_ids_for(user)),
    )
    return set(ids)


def is_blocked_pair(user_a, user_b) -> bool:
    """True if either user has blocked the other (order-independent)."""
    from crush_lu.models import UserBlock

    return UserBlock.objects.between(user_a, user_b).exists()


def blocked_pairs_among(user_ids) -> frozenset[frozenset[int]]:
    """Every blocked pair (either direction) whose two members are in ``user_ids``.

    One query. Returns ``frozenset({a, b})`` entries so callers can test a pair
    without caring about which side blocked. Block direction and reason never
    leave this helper.
    """
    from crush_lu.models import UserBlock

    ids = {uid for uid in user_ids if uid is not None}
    if len(ids) < 2:
        return frozenset()
    rows = (
        UserBlock.objects.filter(blocker_id__in=ids, blocked_id__in=ids)
        .order_by()
        .values_list("blocker_id", "blocked_id")
        .distinct()
    )
    return frozenset(
        frozenset((blocker_id, blocked_id))
        for blocker_id, blocked_id in rows
        if blocker_id != blocked_id
    )


def block_exists_subquery(user, outer_field: str = "pk"):
    """``Exists`` subquery flagging rows whose user is block-related to ``user``.

    Mirror of ``existing_connection_subq`` — annotate a User queryset with this
    and ``.filter(<alias>=False)`` to drop blocked counterparts. ``outer_field``
    is the column on the outer queryset holding the candidate user's pk.
    """
    from crush_lu.models import UserBlock

    ref = OuterRef(outer_field)
    return Exists(
        UserBlock.objects.filter(
            Q(blocker=user, blocked=ref) | Q(blocker=ref, blocked=user)
        )
    )


def terminate_active_connections(user_a, user_b) -> int:
    """Decline any in-flight EventConnection between the two users.

    Hiding connections from member pages isn't enough: the coach-facilitation
    queue (``views_coach``) still surfaces ``accepted``/``coach_reviewing`` pairs
    and lets a coach approve them. Blocking must stop that too, so on block we
    flip every non-terminal connection between the pair to ``declined``.

    ``shared`` is left untouched — contact was already exchanged, so there's
    nothing left to facilitate (and it can't be un-shared). The update is a bulk
    ``.update()`` on purpose: it's silent (no decline notification), matching the
    silent-block semantic. Returns the number of connections terminated.
    """
    from django.utils import timezone

    from crush_lu.models import EventConnection

    return (
        EventConnection.objects.filter(
            Q(requester=user_a, recipient=user_b)
            | Q(requester=user_b, recipient=user_a)
        )
        .exclude(status__in=["declined", "shared"])
        .update(status="declined", responded_at=timezone.now())
    )


def withdraw_active_coach_picks(user_a, user_b) -> int:
    """Withdraw any live ``ConnectCoachPick`` between the two users on block.

    Companion to ``terminate_active_connections`` for the coach-pick workflow:
    ``coach_connect_members`` surfaces ``proposed``/``accepted`` picks to the
    coach for facilitation, so a block placed after a pick was accepted must
    withdraw it too — otherwise the coach can still facilitate the blocked pair.
    The pick is symmetric in spirit (member↔candidate), so both directions are
    covered. Returns the number of picks withdrawn.
    """
    from django.utils import timezone

    from crush_lu.models import ConnectCoachPick

    return (
        ConnectCoachPick.objects.filter(
            Q(member=user_a, candidate=user_b) | Q(member=user_b, candidate=user_a)
        )
        .exclude(status__in=["declined", "withdrawn"])
        .update(status="withdrawn", responded_at=timezone.now())
    )


def apply_block(blocker, blocked, reason="") -> None:
    """Create the block (idempotent) and terminate every in-flight
    facilitation surface between the pair.

    The single choke point behind every "block" entry point on the platform:
    the member-card/report flow (``views_moderation._block``, a thin wrapper
    around this) and the Connect Cycle temp-chat 1-click block
    (``services.connect_chat.block_chat_partner``) both call this so a block
    placed from either surface reaches the other's facilitation queues too.
    Declining EventConnections and coach picks is what makes the block
    actually stop contact, not just hide it from member pages.

    Connect Cycle re-matching and the temp chat itself are NOT touched here
    — a general block doesn't know about Cycle-specific rows, and not every
    block happens from inside an active Cycle chat. Callers that need that
    (the temp-chat block flow) layer ``ConnectPairExclusion.exclude_pair``
    and chat closure on top, via ``services.connect_chat``.
    """
    from crush_lu.models import UserBlock

    valid = {c for c, _label in UserBlock.REASON_CHOICES}
    UserBlock.objects.get_or_create(
        blocker=blocker,
        blocked=blocked,
        defaults={"reason": reason if reason in valid else ""},
    )
    terminate_active_connections(blocker, blocked)
    withdraw_active_coach_picks(blocker, blocked)
    cancel_legacy_sparks(blocker, blocked)


def cancel_legacy_sparks(user_a, user_b) -> int:
    """Cancel any in-flight legacy ``CrushSpark`` (Wonderland journey) between the pair.

    Every member-facing Spark page (``sparks/``, ``spark_detail`` and
    ``spark_create_journey``) now 301-redirects to the Connect hub (UX Wave 3
    finding 5-13, Wave 4 WP12), but a legacy row can still be in flight and
    the coach panel still resolves it, so a block must cancel an
    identified-pair Spark -- otherwise both sides keep seeing it. Only rows
    with an identified recipient form a pair; terminal states are left
    alone. Returns the count.
    """
    from crush_lu.models import CrushSpark

    return (
        CrushSpark.objects.filter(
            Q(sender=user_a, recipient=user_b) | Q(sender=user_b, recipient=user_a)
        )
        .exclude(status__in=["completed", "cancelled", "expired"])
        .update(status="cancelled")
    )


def purge_user_from_connect_queues(user) -> None:
    """Withdraw every live coach pick involving ``user``.

    Used by the coach panic button so an excluded member cannot remain in a
    coach's active arrangement queue.
    """
    from django.utils import timezone

    from crush_lu.models import ConnectCoachPick

    now = timezone.now()
    ConnectCoachPick.objects.filter(Q(member=user) | Q(candidate=user)).exclude(
        status__in=["declined", "withdrawn"]
    ).update(status="withdrawn", responded_at=now)
