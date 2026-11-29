"""
Quiz Night table rotation algorithm.

Generates a rotation schedule where:
- Men are anchored at fixed tables (distributed evenly)
- Women rotate between tables (group A forwards, group B backwards)
- Every woman is seated at exactly one table in every round
- After N rounds (N = number of tables), every woman has visited every table
- Group A and group B re-pair as they pass each other

How often an A rotator meets the same B rotator is set by how far the two
groups drift apart each round, and that cannot always be made maximal: at
an even table count no step gives both full table coverage *and* a fresh
pairing every round, because a step coprime with an even N is odd, which
leaves the drift even. Coverage wins — meeting every anchor is the point of
the evening. So the pairing cycles every N rounds at odd N and every N/2 at
even N, and at 2 tables, where the only move is a swap, every round.
"""

import logging

from django.core.exceptions import ValidationError

logger = logging.getLogger(__name__)


def _distribute_evenly(people, num_buckets):
    """Distribute people into num_buckets using round-robin.

    Returns a dict mapping bucket index (0-based) to a list of people.
    Example: 5 people into 3 buckets = {0: [P0, P3], 1: [P1, P4], 2: [P2]}
    """
    buckets = {i: [] for i in range(num_buckets)}
    for idx, person in enumerate(people):
        buckets[idx % num_buckets].append(person)
    return buckets


def generate_rotation_schedule(men, women, num_rounds=3, num_tables=None):
    """
    Generate a rotation schedule for quiz night.

    Args:
        men: list of user objects/IDs to anchor at tables
        women: list of user objects/IDs to rotate between tables
        num_rounds: number of quiz rounds (default 3)
        num_tables: number of physical tables available. If None,
            auto-calculated as len(men) // 2.

    Returns:
        dict: {
            "schedule": [
                {
                    "round_number": 0,
                    "table_number": 1,
                    "user": <user>,
                    "role": "anchor" | "rotator",
                    "rotation_group": "" | "A" | "B",
                },
                ...
            ],
            "num_tables": int,
            "warnings": [str, ...],
        }

    Raises:
        ValidationError: if participant counts make rotation impossible
    """
    warnings = []

    # Determine table count
    if not num_tables:
        num_tables = max(len(men) // 2, 2)
    else:
        num_tables = int(num_tables)

    if num_tables < 2:
        raise ValidationError(
            f"Need at least 2 tables. Got {num_tables} "
            f"(with {len(men)} anchors, {len(women)} rotators)."
        )

    total_participants = len(men) + len(women)
    if total_participants < 4:
        raise ValidationError(
            f"Need at least 4 participants, got {total_participants}."
        )

    # Distribute men evenly across tables (round-robin)
    men_tables = _distribute_evenly(men, num_tables)

    # Check for empty anchor tables
    empty_anchor_tables = [i for i in range(num_tables) if not men_tables[i]]
    if empty_anchor_tables:
        warnings.append(
            f"{len(empty_anchor_tables)} table(s) have no anchors "
            f"({len(men)} anchors for {num_tables} tables)."
        )

    # Handle women distribution
    if len(women) < num_tables:
        warnings.append(
            f"Only {len(women)} rotator(s) for {num_tables} tables. "
            f"Some tables will have no rotators in some rounds."
        )

    schedule = []

    # Split women into rotation groups (all women are seated): one group-A
    # and one group-B rotator per table, everyone past that into spillover.
    # This is the same split ``assign_table_on_checkin`` and
    # ``manual_assign_table`` apply when they stamp ``rotation_group`` at
    # check-in (A while fewer than num_tables rotators exist, then B, then
    # C), so the labels this function reads back out of round 0 via
    # ``generate_rotation_rounds`` mean the same thing here.
    group_a = women[:num_tables]
    group_b = women[num_tables : num_tables * 2]
    group_c = women[num_tables * 2 :]  # spillover — everyone gets seated

    if group_c:
        warnings.append(
            f"{len(group_c)} extra rotator(s) assigned to spillover group "
            f"(groups A/B hold {len(group_a) + len(group_b)}, "
            f"spillover distributed round-robin)."
        )

    # Group A advances one table per round; group B counter-rotates by one,
    # so the two groups pass each other and re-pair as they go.
    #
    # What makes a step a rotation is not that it is non-zero but that it is
    # *coprime* with the table count — only then does repeating it reach
    # every table. The old +2 was neither at 2 tables (where it is the
    # identity, so group B never moved at all) nor at any other even count
    # (where it walks the same-parity tables and skips half the room:
    # at 4 tables, 1 → 3 → 1 → 3, meeting the same anchors all night).
    # n-1 is coprime with n for every n, consecutive integers always being
    # coprime, so this holds at every table count the quiz allows.
    step_b = num_tables - 1

    for round_num in range(num_rounds):
        for table_idx in range(num_tables):
            table_number = table_idx + 1  # 1-indexed

            # Men are anchored -- same table every round
            for man in men_tables[table_idx]:
                schedule.append(
                    {
                        "round_number": round_num,
                        "table_number": table_number,
                        "user": man,
                        "role": "anchor",
                        "rotation_group": "",
                    }
                )

            a_idx = (table_idx + round_num) % num_tables
            if a_idx < len(group_a):
                schedule.append(
                    {
                        "round_number": round_num,
                        "table_number": table_number,
                        "user": group_a[a_idx],
                        "role": "rotator",
                        "rotation_group": "A",
                    }
                )

            b_idx = (table_idx + round_num * step_b) % num_tables
            if b_idx < len(group_b):
                schedule.append(
                    {
                        "round_number": round_num,
                        "table_number": table_number,
                        "user": group_b[b_idx],
                        "role": "rotator",
                        "rotation_group": "B",
                    }
                )

        # Group C (spillover): distribute round-robin across tables each round
        for c_idx, extra_woman in enumerate(group_c):
            target_table = (c_idx + round_num) % num_tables
            schedule.append(
                {
                    "round_number": round_num,
                    "table_number": target_table + 1,  # 1-indexed
                    "user": extra_woman,
                    "role": "rotator",
                    "rotation_group": "C",
                }
            )

    return {
        "schedule": schedule,
        "num_tables": num_tables,
        "warnings": warnings,
    }


def blocked_table_conflict_count(quiz, *, upcoming_only=False):
    """Count blocked pairs seated at the same table in the same round.

    Peer blocks are enforced symmetrically. The rotation itself is a fixed
    combinatorial pattern (anchors stay, group A/B rotators advance), so it can
    only *avoid* a blocked pair at check-in (see ``assign_table_on_checkin``);
    later rounds can still put them together. This is the best-effort residual,
    surfaced as a count so the host can use a manual table move. Rounds that
    are already over are ignored. Identities and
    block direction are deliberately not returned.
    """

    from crush_lu.models.quiz import QuizRotationSchedule
    from crush_lu.services.blocking import blocked_pairs_among

    if quiz.status == "finished":
        return 0
    # Only the current and upcoming rounds matter: a table two people shared in
    # a round that is already over cannot be fixed, so it must not keep the
    # warning alive for the rest of the evening.
    first_relevant_round = quiz.get_round_number() if quiz.current_round_id else 0
    if upcoming_only:
        first_relevant_round += 1
    rows = list(
        QuizRotationSchedule.objects.filter(
            quiz=quiz, round_number__gte=first_relevant_round
        ).values_list("round_number", "table_id", "user_id")
    )
    pairs = blocked_pairs_among(user_id for _, _, user_id in rows)
    if not pairs:
        return 0
    seated = {}
    for round_number, table_id, user_id in rows:
        seated.setdefault((round_number, table_id), set()).add(user_id)
    # Distinct pairs, not pair-rounds: one pair sharing three rounds is one pair.
    return len(
        {pair for members in seated.values() for pair in pairs if pair <= members}
    )


def current_block_warnings(quiz):
    """The one block-warning helper every quiz surface uses.

    Informational only (a block mostly means "not interested", so the two may
    attend the same evening): returns a list (empty when there is nothing to
    mention) covering blocked pairs that share a table in the current or an
    upcoming round. Call sites: quiz start
    (via ``generate_rotation_rounds`` / ``compute_rotation_warnings``), rotate,
    resume (consumers ``get_block_warnings``), manual table assign and
    consolidation (via the regenerated schedule). Counts only; identities and
    block direction never leave the service.
    """

    count = blocked_table_conflict_count(quiz)
    return [_blocked_table_warning(count)] if count else []


def _merge_warnings(*groups):
    merged = []
    for group in groups:
        for warning in group or ():
            if warning not in merged:
                merged.append(warning)
    return merged


def _order_round0(anchors_by_table, rotators_by_table, num_tables):
    """Anchor/rotator order that reproduces the persisted round-0 layout.

    Shared by ``generate_rotation_rounds`` (real rows) and the consolidation
    preview (planned layout) so both feed ``generate_rotation_schedule``
    identically.
    """
    ordered_men = []
    max_anchors = (
        max(len(v) for v in anchors_by_table.values()) if anchors_by_table else 0
    )
    for rank in range(max_anchors):
        for t in range(num_tables):
            if rank < len(anchors_by_table.get(t, [])):
                ordered_men.append(anchors_by_table[t][rank])
    ordered_women = []
    for group in ["A", "B", "C"]:
        for t in range(num_tables):
            ordered_women.extend(rotators_by_table.get((group, t), []))
    return ordered_men, ordered_women


def _blocked_table_warning(count):
    return (
        f"For your information: {count} blocked pair(s) share a table in at least "
        "one round. A block usually just means they are not interested, so they "
        "may not want to be together; you can move one of them if you prefer."
    )


def assign_table_on_checkin(quiz_event, user):
    """
    Incrementally assign a user to a quiz table at check-in time (round 0).

    Uses the same gender-based role logic as the batch algorithm:
    M → anchor, F → rotator, NB/O/P → whichever pool is smaller.

    Returns:
        dict with {"table_number": int, "role": str} (plus "warnings": list[str]
        when a late check-in regenerated the schedule and it has warnings for
        the host), or None if no tables.
    """
    from django.db import transaction
    from django.db.models import Count

    from crush_lu.models.quiz import (
        QuizEvent,
        QuizRotationSchedule,
        QuizTable,
        QuizTableMembership,
    )

    if not quiz_event.num_tables:
        return None

    # Determine role based on gender (outside atomic — read-only)
    profile = getattr(user, "crushprofile", None)
    gender = profile.gender if profile else ""

    # Find table with fewest members of the same role, tie-break by table_number
    with transaction.atomic():
        # Quiz row first, then the tables — the order every other seat
        # operation takes (release_table_on_undo, dissolve_table,
        # manual_assign_table, generate_rotation_rounds). This path used to
        # take only the tables and then reach the quiz row indirectly, via the
        # generate_rotation_rounds call below: that runs inside the caller's
        # transaction, so the table locks are still held when it locks the
        # quiz, which is the same tables-then-quiz inversion that deadlocks
        # against a host dissolving a table.
        QuizEvent.objects.select_for_update().filter(pk=quiz_event.pk).first()

        # Create QuizTable rows on demand if they don't exist yet. The
        # initial batch generate_rotation_rounds normally creates them,
        # but it can fail (e.g. host pressed Start before enough people
        # arrived) or simply not have run yet (early check-ins while
        # quiz is still draft). Either way, every check-in needs a
        # table row to anchor a round-0 placement to. get_or_create is
        # race-safe under the (quiz, table_number) unique_together.
        for n in range(1, quiz_event.num_tables + 1):
            QuizTable.objects.get_or_create(quiz=quiz_event, table_number=n)

        # Lock tables to prevent race conditions
        locked_tables = list(
            QuizTable.objects.filter(quiz=quiz_event)
            .select_for_update()
            .order_by("table_number")
        )

        # Idempotent check inside atomic block to prevent race condition
        existing = (
            QuizTableMembership.objects.filter(table__quiz=quiz_event, user=user)
            .select_related("table")
            .first()
        )
        if existing:
            rotation = QuizRotationSchedule.objects.filter(
                quiz=quiz_event, round_number=0, user=user
            ).first()
            return {
                "table_number": existing.table.table_number,
                "role": rotation.role if rotation else "",
            }

        if gender == "M":
            role = "anchor"
        elif gender == "F":
            role = "rotator"
        else:
            # Flexible: join the smaller pool
            anchor_count = QuizRotationSchedule.objects.filter(
                quiz=quiz_event, round_number=0, role="anchor"
            ).count()
            rotator_count = QuizRotationSchedule.objects.filter(
                quiz=quiz_event, round_number=0, role="rotator"
            ).count()
            role = "anchor" if anchor_count <= rotator_count else "rotator"

        # Count role members per table from rotation schedule
        role_counts = dict(
            QuizRotationSchedule.objects.filter(
                quiz=quiz_event, round_number=0, role=role
            )
            .values_list("table_id")
            .annotate(cnt=Count("id"))
            .values_list("table_id", "cnt")
        )

        # Pick table with fewest members of this role
        target_table = min(
            locked_tables,
            key=lambda t: (role_counts.get(t.id, 0), t.table_number),
        )

        # Determine rotation group for rotators
        rotation_group = ""
        if role == "rotator":
            num_tables = quiz_event.num_tables
            existing_rotators = QuizRotationSchedule.objects.filter(
                quiz=quiz_event, round_number=0, role="rotator"
            ).count()
            if existing_rotators < num_tables:
                rotation_group = "A"
            elif existing_rotators < num_tables * 2:
                rotation_group = "B"
            else:
                rotation_group = "C"

        QuizTableMembership.objects.create(table=target_table, user=user)
        QuizRotationSchedule.objects.create(
            quiz=quiz_event,
            round_number=0,
            table=target_table,
            user=user,
            role=role,
            rotation_group=rotation_group,
        )

    # If the quiz has already been started, (re)build future rounds so
    # this late arrival is seated for the remainder of the quiz. We
    # trigger on status alone — not on "round 1+ rows already exist" —
    # because the very first auto-generation at quiz start can fail
    # (e.g. fewer than 4 attendees at that moment), in which case no
    # rows 1+ exist yet and subsequent check-ins must still be able to
    # build the schedule. generate_rotation_rounds is idempotent and
    # serializes on a quiz row lock, so calling it per check-in is
    # safe. We deliberately preserve the current round and any already-
    # played rounds via preserve_current_round=True: the boundary is
    # recomputed under that lock so a concurrent
    # advance_round_and_rotate cannot make the preserved range stale.
    rotation_warnings = []
    if quiz_event.status in ("active", "paused"):
        try:
            regenerated = generate_rotation_rounds(
                quiz_event, preserve_current_round=True
            )
            rotation_warnings = list((regenerated or {}).get("warnings") or [])
        except Exception:
            import logging

            logging.getLogger(__name__).exception(
                "Failed to regenerate rotation rounds for late arrival "
                "(quiz=%s user=%s)",
                quiz_event.pk,
                user.pk,
            )

    assignment = {
        "table_number": target_table.table_number,
        "role": role,
    }
    if rotation_warnings:
        # Host-only: the check-in broadcast carries these to the quiz host
        # group; they never go into a participant-facing response.
        assignment["warnings"] = rotation_warnings
    return assignment


def release_table_on_undo(quiz_event, user):
    """
    Give back the seat ``assign_table_on_checkin`` took — the inverse of it.

    A check-in that is undone leaves the registration correct and the quiz
    wrong: the ``QuizTableMembership`` and the rotation rows are separate
    objects that no status flip touches, so the mistakenly scanned person
    keeps a chair in the table-fill display and their table stays one seat
    short for whoever actually turns up.

    Removes every rotation row for this user at this quiz, not just round 0.
    They were never there, so no round should seat them — and for the same
    reason their ``IndividualScore`` rows go too, or a person the undo
    declares was never present keeps points on the individual leaderboard
    for any question scored inside the undo window.

    Returns:
        dict with ``table_number`` and ``membership_table_number``, or None if
        the user left nothing behind at all. The two differ for a rotator who
        has moved, and each has exactly one correct audience:

        - ``table_number`` is where they are sitting **now**, for the live
          quiz broadcast. None when no current round seats them.
        - ``membership_table_numbers`` are their round-0 tables, for the door
          page — whose table-fill grid is rendered from ``QuizTableMembership``
          (``views_coach.py``) and so counts the seat there whatever the
          rotation has since done. A list because the model's uniqueness is
          only ``(table, user)``: nothing stops the same person holding a
          chair at two tables of one quiz, and the admin's
          ``QuizTableMembershipInline`` will happily create exactly that.
          Empty when they held no membership row.
    """
    from django.db import transaction

    from crush_lu.models.quiz import (
        IndividualScore,
        QuizEvent,
        QuizRotationSchedule,
        QuizTable,
        QuizTableMembership,
    )

    with transaction.atomic():
        # Quiz row first, then the tables — the order dissolve_table,
        # manual_assign_table and generate_rotation_rounds all take. This used
        # to lock the tables first, which deadlocks against a host dissolving
        # or hand-assigning a table at the same moment; and because
        # coach_undo_checkin swallows a failure here so the correction still
        # lands, the undo would be picked as the victim and commit having
        # silently left the seat and the scores behind.
        #
        # Taking the quiz row before any schedule row is deleted is also what
        # the regeneration path needs: generate_rotation_rounds locks the quiz
        # and then deletes rounds >= from_round, and this function goes on to
        # call it while still holding its own deletes' locks — they run inside
        # the caller's transaction, so nothing is released in between.
        #
        # Read *through* the lock, the way generate_rotation_rounds does: if we
        # waited here behind a round advance, the caller's instance still holds
        # the pre-advance current_round, and deriving the table from it would
        # broadcast the departure to the table they just left.
        locked_quiz = (
            QuizEvent.objects.select_for_update().filter(pk=quiz_event.pk).first()
        )
        if locked_quiz is None:
            return None
        quiz_event = locked_quiz

        list(
            QuizTable.objects.filter(quiz=quiz_event)
            .select_for_update()
            .order_by("table_number")
        )

        # Every membership, not the first. `unique_together` is
        # ``(table, user)``, so one user can legally hold chairs at several
        # tables of the same quiz — releasing one and leaving the rest is
        # precisely the half-done cleanup this function exists to prevent.
        memberships = QuizTableMembership.objects.filter(
            table__quiz=quiz_event, user=user
        ).select_related("table")
        schedule = QuizRotationSchedule.objects.filter(quiz=quiz_event, user=user)
        scores = IndividualScore.objects.filter(quiz=quiz_event, user=user)

        # Membership is not the test for "did they leave anything behind".
        # Someone checked in before num_tables was configured never gets one —
        # assign_table_on_checkin returns early — and a later
        # generate_rotation_rounds can still schedule them off their attendance.
        # Keying the whole cleanup on membership would leave those rows seating
        # a confirmed non-attendee for the rest of the quiz.
        if not memberships.exists() and not schedule.exists() and not scores.exists():
            return None

        # Where they are seated now, not where they checked in. A rotator's
        # membership row stays on their round-0 table while their live
        # subscription follows the current QuizRotationSchedule row — the same
        # precedence get_current_assignment applies on the WS connect path.
        # Broadcasting the membership table mid-quiz refreshes a table they
        # left, and the people they are actually sitting with keep seeing them.
        # None when they are scheduled in no current round: nothing to refresh,
        # and _broadcast_quiz_table_update no-ops on it.
        current = get_current_assignment(quiz_event, user.pk)
        table_number = current["table_number"] if current else None
        # Read before the delete, and kept separate from the one above: the
        # door grid counts memberships, so a rotator undone after moving has
        # to decrement the table they checked in at, not the one they had
        # rotated to. Reporting only the current table left both tiles wrong.
        membership_table_numbers = sorted(m.table.table_number for m in memberships)
        scores_removed = scores.exists()

        memberships.delete()
        schedule.delete()
        scores.delete()

    # Mirror of the assign path: a live quiz has to be reseated around the
    # gap, and generate_rotation_rounds preserves the current and already-
    # played rounds so the room does not move mid-question.
    rotation_warnings = []
    if quiz_event.status in ("active", "paused"):
        try:
            regenerated = generate_rotation_rounds(
                quiz_event, preserve_current_round=True
            )
            rotation_warnings = list((regenerated or {}).get("warnings") or [])
        except Exception:
            import logging

            logging.getLogger(__name__).exception(
                "Failed to regenerate rotation rounds after an undo "
                "(quiz=%s user=%s)",
                quiz_event.pk,
                user.pk,
            )

    released = {
        "table_number": table_number,
        "membership_table_numbers": membership_table_numbers,
        # Whether the individual leaderboard just changed. Everyone in the
        # room can see it, not only the people at this table, so the caller
        # has a wider audience to tell than the seat change alone implies.
        "scores_removed": scores_removed,
    }
    if rotation_warnings:
        # Removing a rotator can reshuffle future rounds and newly seat a
        # blocked pair; host-only, sent by the check-in broadcast.
        released["warnings"] = rotation_warnings
    return released


def generate_rotation_rounds(quiz, from_round=1, preserve_current_round=False):
    """
    Generate rotation schedule for rounds >= ``from_round`` using existing
    round-0 check-in assignments.

    Preserves round-0 table assignments and builds rotation rounds on top.
    Used by both "Start Quiz" (auto) and "Regenerate Tables" (manual).

    Args:
        quiz: QuizEvent instance with num_tables set and round-0 data populated.
        from_round: rebuild rounds from this number onwards (inclusive). Must
            be >= 1. Rounds with ``round_number < from_round`` are preserved
            as-is, which lets the caller protect the current and already-
            played rounds from being shuffled mid-game. Default 1, which
            preserves only round 0 (check-in placements).
        preserve_current_round: if True, ``from_round`` is recomputed
            *after* acquiring the quiz row lock as
            ``max(from_round, get_round_number(current_round) + 1)``, so
            the boundary is based on committed state and cannot race
            against a concurrent ``advance_round_and_rotate`` that has
            already moved ``current_round`` forward.

    Returns:
        dict: {"num_tables": int, "warnings": list, "anchors": int, "rotators": int}

    Raises:
        ValidationError: if not enough participants for rotation.
    """
    from collections import defaultdict

    from django.db import transaction
    from django.utils import timezone

    from crush_lu.models.events import EventRegistration
    from crush_lu.models.quiz import QuizEvent, QuizRotationSchedule, QuizTable

    if from_round < 1:
        from_round = 1

    # Serialize concurrent callers (late check-ins, admin "Regenerate
    # Tables", and quiz-start auto-generation) so the delete/rebuild
    # sequence below cannot race on the same quiz and violate the
    # (quiz, round_number, user) unique_together constraint.
    with transaction.atomic():
        # Re-fetch under the row lock so current_round reflects committed
        # state at rebuild time — a concurrent advance_round_and_rotate
        # cannot slip in between this read and the delete below.
        locked_quiz = QuizEvent.objects.select_for_update().filter(pk=quiz.pk).first()
        if locked_quiz is None:
            return {
                "num_tables": 0,
                "warnings": [],
                "anchors": 0,
                "rotators": 0,
            }
        quiz = locked_quiz

        if preserve_current_round:
            current_round_number = 0
            if quiz.current_round_id:
                current_round_number = quiz.get_round_number()
            from_round = max(from_round, current_round_number + 1)

        # Delete existing rounds >= from_round (idempotent). Round 0 and
        # any round < from_round are preserved so in-progress gameplay is
        # not disrupted.
        QuizRotationSchedule.objects.filter(
            quiz=quiz, round_number__gte=from_round
        ).delete()

        # Only people who actually checked in via QR should be rotated.
        # This excludes no-shows (status still "confirmed") from the
        # rotation snapshot without touching their registration row, so
        # late arrivals can still QR-scan in (views_checkin.py requires
        # status="confirmed") and be picked up on the next rotation
        # regeneration.
        registrations = (
            EventRegistration.objects.filter(event=quiz.event, status="attended")
            .select_related("user__crushprofile")
            .order_by("registered_at")
        )
        men_all, women_all = split_participants_by_gender(registrations)

        num_rounds = quiz.rounds.count() or 3
        num_tables = quiz.num_tables

        # Read round-0 assignments
        round_0 = QuizRotationSchedule.objects.filter(
            quiz=quiz, round_number=0
        ).select_related("table")

        anchors_by_table = defaultdict(list)
        rotators_by_table = defaultdict(list)  # keyed by (group, table)
        round_0_users = set()

        for r in round_0:
            round_0_users.add(r.user_id)
            t_idx = r.table.table_number - 1
            if r.role == "anchor":
                anchors_by_table[t_idx].append(r.user)
            else:
                rotators_by_table[(r.rotation_group, t_idx)].append(r.user)

        ordered_men, ordered_women = _order_round0(
            anchors_by_table, rotators_by_table, num_tables
        )
        # Append late arrivals not in round 0
        for m in men_all:
            if m.id not in round_0_users:
                ordered_men.append(m)

        # Rotators were ordered by group (A, B, C), then table index; late
        # arrivals follow.
        for w in women_all:
            if w.id not in round_0_users:
                ordered_women.append(w)

        result = generate_rotation_schedule(
            ordered_men, ordered_women, num_rounds, num_tables=num_tables
        )

        schedule = result["schedule"]
        actual_num_tables = result["num_tables"]

        # Reuse or create tables
        existing_tables = {
            t.table_number: t for t in QuizTable.objects.filter(quiz=quiz)
        }
        tables = {}
        for t in range(1, actual_num_tables + 1):
            if t in existing_tables:
                tables[t] = existing_tables[t]
            else:
                tables[t] = QuizTable.objects.create(quiz=quiz, table_number=t)

        # Remove excess tables only if they have no scores
        for t_num, t_obj in existing_tables.items():
            if t_num > actual_num_tables:
                if not t_obj.round_scores.exists():
                    t_obj.delete()

        # Build rotation entries for rounds >= from_round. Round 0 and
        # rounds < from_round are never (re)inserted here so they stay
        # exactly as they are in the DB.
        rotation_entries = []
        for entry in schedule:
            if entry["round_number"] < from_round:
                continue
            table = tables[entry["table_number"]]
            rotation_entries.append(
                QuizRotationSchedule(
                    quiz=quiz,
                    round_number=entry["round_number"],
                    table=table,
                    user=entry["user"],
                    role=entry["role"],
                    rotation_group=entry["rotation_group"],
                )
            )

        QuizRotationSchedule.objects.bulk_create(rotation_entries)

        quiz.tables_generated_at = timezone.now()
        quiz.save(update_fields=["tables_generated_at"])

        result["warnings"] = _merge_warnings(
            result["warnings"], current_block_warnings(quiz)
        )

    return {
        "num_tables": actual_num_tables,
        "warnings": result["warnings"],
        "anchors": len(ordered_men),
        "rotators": len(ordered_women),
    }


def check_can_rotate(quiz_id):
    """Return ``{}`` if the quiz's current round is complete and fully
    scored, or ``{"error": "..."}`` otherwise.

    Server-side defense-in-depth for the WS ``rotate`` action: even if
    the host UI hides the button until ``round_complete`` is broadcast,
    a second tab or a direct WS payload could still fire the action.
    This guard blocks rotating when:

    - the current round still has unshown questions, or
    - the last shown question has not been scored by every table.

    Only enforced for table-rotation events (``MeetupEvent.TABLE_ROTATION_EVENT_TYPES``) — legacy quizzes do not use
    table-level scoring.
    """
    from crush_lu.models.quiz import (
        QuizEvent,
        QuizRound,
        QuizTable,
        TableRoundScore,
    )

    try:
        quiz = QuizEvent.objects.select_related("event").get(id=quiz_id)
    except QuizEvent.DoesNotExist:
        return {}

    if not quiz.event.uses_table_rotation:
        return {}

    if not quiz.current_round_id:
        return {}

    current_round = QuizRound.objects.get(pk=quiz.current_round_id)
    questions = list(current_round.questions.order_by("sort_order"))
    total_questions = len(questions)
    if total_questions == 0:
        return {}

    # (a) Every question in the round must have been shown. Index is
    # 0-based; -1 means "not started". Round is exhausted only when the
    # last question has been shown.
    if quiz.current_question_index < total_questions - 1:
        remaining = total_questions - 1 - quiz.current_question_index
        return {
            "error": (
                f"Cannot rotate: {remaining} question(s) remain in this "
                f"round. Finish the round first."
            )
        }

    # (b) Every table must have been scored on the last shown question —
    # except on a scoreless evening, where nothing is graded.
    if not quiz.event.uses_quiz_scoring:
        return {}
    last_question = questions[quiz.current_question_index]
    total_tables = QuizTable.objects.filter(quiz=quiz).count()
    if total_tables > 0:
        scored = TableRoundScore.objects.filter(
            quiz=quiz, question=last_question
        ).count()
        if scored < total_tables:
            return {
                "error": (
                    f"Cannot rotate: only {scored}/{total_tables} tables "
                    f"scored for the last question."
                )
            }

    return {}


def get_current_assignment(quiz, user_id):
    """Return ``user_id``'s table assignment for the quiz's *current*
    round, or None if they aren't seated.

    Used by the WS connect-path so reconnecting clients don't display
    the stale table number from before a rotate they missed. Falls
    back to round-0 ``QuizTableMembership`` only when the quiz has
    *no* rotation rows at all for the current round (legacy
    non-rotating events).
    """
    from crush_lu.models.quiz import (
        QuizRotationSchedule,
        QuizTableMembership,
    )

    round_number = quiz.get_round_number()
    rotation = (
        QuizRotationSchedule.objects.filter(
            quiz=quiz, round_number=round_number, user_id=user_id
        )
        .select_related("table")
        .first()
    )
    if rotation:
        return {
            "table_number": rotation.table.table_number,
            "table_id": rotation.table_id,
            "role": rotation.role,
            "round_number": round_number,
        }

    membership = (
        QuizTableMembership.objects.filter(table__quiz=quiz, user_id=user_id)
        .select_related("table")
        .first()
    )
    if membership:
        return {
            "table_number": membership.table.table_number,
            "table_id": membership.table_id,
            "role": "",
            "round_number": round_number,
        }
    return None


def reset_quiz_to_draft(quiz, clear_scores=False):
    """Bring a finished/paused quiz back to draft.

    Resets ``current_round``, ``current_question_index``, and
    ``question_started_at`` so the host can re-run a session (e.g.
    after a test rehearsal). When ``clear_scores=True``, also wipes
    ``TableRoundScore``, ``IndividualScore`` and ``TableAnswer`` rows.

    Returns a status dict suitable for broadcasting to the
    ``quiz.status`` group event.

    Raises:
        ValidationError: if the quiz is not in ``finished`` or
        ``paused`` state. Active quizzes must be paused/ended first.
    """
    from django.db import transaction

    from crush_lu.models.quiz import (
        IndividualScore,
        QuizEvent,
        QuizTable,
        TableAnswer,
        TableRoundScore,
    )

    with transaction.atomic():
        try:
            locked = QuizEvent.objects.select_for_update().get(pk=quiz.pk)
        except QuizEvent.DoesNotExist:
            raise ValidationError("Quiz not found.")

        if locked.status not in ("finished", "paused"):
            raise ValidationError(
                f"Cannot reset a quiz in '{locked.status}' state. "
                f"Only 'finished' or 'paused' quizzes can be reset."
            )

        locked.status = "draft"
        locked.current_round = None
        locked.current_question_index = -1
        locked.question_started_at = None
        locked.answers_shown_question = None
        locked.save(
            update_fields=[
                "status",
                "current_round",
                "current_question_index",
                "question_started_at",
                "answers_shown_question",
            ]
        )

        cleared = 0
        if clear_scores:
            # Last record of the evening's scores: table number and total only,
            # no member data (this line lands in App Insights).
            standings = [
                {"table": t.table_number, "total": t.get_total_score()}
                for t in QuizTable.objects.filter(quiz=locked).order_by("table_number")
            ]
            logger.info(
                "Quiz %s reset with clear_scores; table standings before deletion: %s",
                locked.pk,
                standings,
            )
            cleared = TableRoundScore.objects.filter(quiz=locked).count()
            TableRoundScore.objects.filter(quiz=locked).delete()
            IndividualScore.objects.filter(quiz=locked).delete()
            TableAnswer.objects.filter(quiz=locked).delete()

    return {
        "status": "draft",
        "reset": True,
        "cleared_scores": clear_scores,
        "scores_cleared_count": cleared,
    }


def compute_rotation_warnings(quiz):
    """Stateless re-derivation of the warnings that
    ``generate_rotation_schedule`` would emit for the current quiz
    setup. Lets the coach view surface ongoing capacity issues (empty
    anchor tables, too few rotators, spillover groups) without
    re-running or persisting the algorithm output.

    Returns a list of human-readable strings; empty when everything is
    fine or the quiz has no ``num_tables`` configured yet.
    """
    from crush_lu.models.events import EventRegistration

    if not quiz.num_tables or quiz.num_tables < 2:
        return []

    num_tables = int(quiz.num_tables)
    registrations = (
        EventRegistration.objects.filter(event=quiz.event, status="attended")
        .select_related("user__crushprofile")
        .order_by("registered_at")
    )
    if registrations.count() < 4:
        # Persisted rows from an earlier, larger rotation can still seat a
        # blocked pair after check-in undos, so block warnings still apply.
        return _merge_warnings(
            [
                f"Only {registrations.count()} attended registration(s). "
                f"Need at least 4 to start the quiz."
            ],
            current_block_warnings(quiz),
        )

    men, women = split_participants_by_gender(registrations)
    warnings = []

    empty_anchor_tables = max(0, num_tables - len(men))
    if empty_anchor_tables > 0:
        warnings.append(
            f"{empty_anchor_tables} table(s) have no anchors "
            f"({len(men)} anchors for {num_tables} tables)."
        )

    if len(women) < num_tables:
        warnings.append(
            f"Only {len(women)} rotator(s) for {num_tables} tables. "
            f"Some tables will have no rotators in some rounds."
        )

    spillover = max(0, len(women) - num_tables * 2)
    if spillover > 0:
        warnings.append(
            f"{spillover} extra rotator(s) assigned to spillover group "
            f"(groups A/B hold {len(women) - spillover}, "
            f"spillover distributed round-robin)."
        )

    return _merge_warnings(warnings, current_block_warnings(quiz))


def dissolve_table(quiz, table_number):
    """
    Dissolve (remove) a quiz table from the rotation, decrement
    ``quiz.num_tables``, and reseat any displaced rotators in the
    remaining tables for future rounds.

    Use case: confirmed-but-no-show participants leave a table empty in
    the current round; the host can collapse the configured table count
    so the all-tables-scored gate doesn't block rotation, and so the
    leaderboard isn't polluted by a ghost table.

    Guards:
        - quiz status must be ``draft``, ``active``, or ``paused``.
        - ``num_tables`` must be at least 3 — dissolving below 2 tables
          would invalidate the rotation algorithm's preconditions.
        - The target table must exist on this quiz.
        - The target table must have zero members in the *current* round
          (and no rotation rows for any future round; current-round
          membership is the user-visible signal).
        - The target table is the highest-numbered table on the quiz.
          We only dissolve from the top so rotation indices and
          remaining table numbers stay stable; dissolving an interior
          table would re-number the rest and confuse coaches mid-game.

    Side effects:
        - Deletes ``QuizRotationSchedule`` rows for this table from the
          current round forward (round_number >= current_round_number).
          Earlier rounds are preserved so historical seating is intact.
        - Deletes ``QuizTableMembership`` rows for this table.
        - Deletes the ``QuizTable`` itself **only** if no
          ``TableRoundScore`` rows reference it. Otherwise the table is
          retained as an orphan so leaderboard history (e.g. table 5
          won round 1 before being dissolved) is preserved.
        - Decrements ``quiz.num_tables`` by 1.
        - Calls ``generate_rotation_rounds(preserve_current_round=True)``
          to rebuild future rounds against the new table count.

    Returns:
        dict: {"num_tables": int, "table_deleted": bool}

    Raises:
        ValidationError: if any guard fails.
    """
    from django.db import transaction

    from crush_lu.models.quiz import (
        QuizEvent,
        QuizRotationSchedule,
        QuizTable,
        QuizTableMembership,
    )

    if not isinstance(table_number, int) or table_number < 1:
        raise ValidationError("Invalid table number.")

    with transaction.atomic():
        locked_quiz = QuizEvent.objects.select_for_update().filter(pk=quiz.pk).first()
        if locked_quiz is None:
            raise ValidationError("Quiz not found.")
        quiz = locked_quiz

        if quiz.status not in ("draft", "active", "paused"):
            raise ValidationError(
                f"Cannot dissolve a table while quiz status is '{quiz.status}'."
            )

        current_num_tables = quiz.num_tables or 0
        if current_num_tables < 3:
            raise ValidationError(
                "Need at least 3 tables to dissolve one — rotation requires "
                "a minimum of 2 tables."
            )

        # Only allow dissolving the top-numbered table to keep numbering
        # stable for the coach and the rotation algorithm.
        if table_number != current_num_tables:
            raise ValidationError(
                f"Only the highest-numbered table can be dissolved "
                f"(table {current_num_tables}). Got table {table_number}."
            )

        try:
            table = QuizTable.objects.select_for_update().get(
                quiz=quiz, table_number=table_number
            )
        except QuizTable.DoesNotExist:
            raise ValidationError(f"Table {table_number} does not exist on this quiz.")

        # Compute the boundary: keep rounds < current_round_number, drop
        # this table's rows from the current round forward.
        current_round_number = 0
        if quiz.current_round_id:
            current_round_number = quiz.get_round_number()

        # Block if anyone is currently seated at this table in the
        # current round — dissolving an occupied table would silently
        # boot players mid-game.
        currently_seated = QuizRotationSchedule.objects.filter(
            quiz=quiz, round_number=current_round_number, table=table
        ).exists()
        if currently_seated:
            raise ValidationError(
                f"Cannot dissolve table {table_number}: it has seated "
                f"participants in the current round. Wait until the next "
                f"rotation or move them first."
            )

        QuizRotationSchedule.objects.filter(
            quiz=quiz, table=table, round_number__gte=current_round_number
        ).delete()
        QuizTableMembership.objects.filter(table=table).delete()

        # Preserve the QuizTable row if it carries scoring history; the
        # leaderboard reads TableRoundScore directly and we don't want
        # to lose past rounds' results just because the table is empty
        # going forward.
        table_deleted = False
        if not table.round_scores.exists():
            table.delete()
            table_deleted = True

        quiz.num_tables = current_num_tables - 1
        quiz.save(update_fields=["num_tables"])

        # Rebuild future rounds against the new table count. This will
        # also pick up any newly-displaced rotators who used to be
        # scheduled at the dissolved table in rounds > current.
        if quiz.status in ("active", "paused"):
            generate_rotation_rounds(quiz, preserve_current_round=True)

    return {
        "num_tables": quiz.num_tables,
        "table_deleted": table_deleted,
    }


def get_unassigned_attendees(quiz):
    """Return attended-but-unseated users for this quiz.

    An "unassigned" attendee is one whose ``EventRegistration.status`` is
    ``"attended"`` but who has no ``QuizTableMembership`` on any table of
    this quiz. Typically the result of ``dissolve_table`` (which deletes
    memberships when it removes a table) or out-of-band admin actions.

    Returns:
        list of dicts: ``{user_id, display_name, role}`` where role is
        derived from gender the same way ``assign_table_on_checkin`` does.
        Sorted by display_name.
    """
    from crush_lu.models.events import EventRegistration
    from crush_lu.models.quiz import QuizTableMembership

    seated_user_ids = set(
        QuizTableMembership.objects.filter(table__quiz=quiz).values_list(
            "user_id", flat=True
        )
    )
    attendees = (
        EventRegistration.objects.filter(event=quiz.event, status="attended")
        .exclude(user_id__in=seated_user_ids)
        .select_related("user", "user__crushprofile")
    )
    result = []
    for reg in attendees:
        profile = getattr(reg.user, "crushprofile", None)
        gender = profile.gender if profile else ""
        display_name = (
            profile.display_name
            if profile and profile.display_name
            else reg.user.username
        )
        if gender == "M":
            role = "anchor"
        elif gender == "F":
            role = "rotator"
        else:
            role = ""  # decided at assignment time
        result.append(
            {
                "user_id": reg.user_id,
                "display_name": display_name,
                "role": role,
                "gender": gender,
            }
        )
    result.sort(key=lambda r: r["display_name"].lower())
    return result


def manual_assign_table(quiz, user, table_number):
    """Place an unassigned attendee on a specific quiz table.

    Coach-driven counterpart to ``assign_table_on_checkin`` — the table
    is chosen by the coach rather than picked by the least-filled rule.
    Role is still derived from gender (M → anchor, F → rotator, flexible
    pool fills whichever side is smaller). Refuses if the user already
    has a ``QuizTableMembership`` for this quiz — use the consolidate
    flow or admin to move someone already seated.

    Side effects:
        - Creates ``QuizTableMembership(table=<picked>, user=user)``.
        - Creates a round-0 ``QuizRotationSchedule`` row.
        - If the quiz is ``active`` or ``paused``, calls
          ``generate_rotation_rounds(preserve_current_round=True)`` so
          the new arrival is seated for future rounds.

    Raises:
        ValidationError on invalid table number, missing table, user
        already seated, or quiz in a non-assignable status.
    """
    from django.db import transaction

    from crush_lu.models.quiz import (
        QuizEvent,
        QuizRotationSchedule,
        QuizTable,
        QuizTableMembership,
    )

    if not isinstance(table_number, int) or table_number < 1:
        raise ValidationError("Invalid table number.")
    if quiz.status == "finished":
        raise ValidationError("Cannot reassign once the quiz is finished.")

    profile = getattr(user, "crushprofile", None)
    gender = profile.gender if profile else ""

    with transaction.atomic():
        locked_quiz = QuizEvent.objects.select_for_update().get(pk=quiz.pk)
        if table_number > (locked_quiz.num_tables or 0):
            raise ValidationError(f"Table {table_number} doesn't exist on this quiz.")

        # The target user must be a checked-in attendee for this event.
        # The orphan-list UI already filters to attended, but the endpoint
        # is a public POST — never trust the request to pass a sensible
        # user_id.
        from crush_lu.models.events import EventRegistration

        registration = EventRegistration.objects.filter(
            event=locked_quiz.event, user=user
        ).first()
        if registration is None or registration.status != "attended":
            raise ValidationError("User is not a checked-in attendee for this event.")

        try:
            table = QuizTable.objects.select_for_update().get(
                quiz=locked_quiz, table_number=table_number
            )
        except QuizTable.DoesNotExist:
            raise ValidationError(f"Table {table_number} doesn't exist on this quiz.")

        if QuizTableMembership.objects.filter(
            table__quiz=locked_quiz, user=user
        ).exists():
            raise ValidationError(
                "This user is already seated. Use consolidate to move them."
            )

        # Determine role — same logic as assign_table_on_checkin.
        if gender == "M":
            role = "anchor"
        elif gender == "F":
            role = "rotator"
        else:
            anchor_count = QuizRotationSchedule.objects.filter(
                quiz=locked_quiz, round_number=0, role="anchor"
            ).count()
            rotator_count = QuizRotationSchedule.objects.filter(
                quiz=locked_quiz, round_number=0, role="rotator"
            ).count()
            role = "anchor" if anchor_count <= rotator_count else "rotator"

        # Rotation group for rotators (matches auto-assign distribution).
        rotation_group = ""
        if role == "rotator":
            num_tables = locked_quiz.num_tables or 0
            existing_rotators = QuizRotationSchedule.objects.filter(
                quiz=locked_quiz, round_number=0, role="rotator"
            ).count()
            if num_tables and existing_rotators < num_tables:
                rotation_group = "A"
            elif num_tables and existing_rotators < num_tables * 2:
                rotation_group = "B"
            else:
                rotation_group = "C"

        # Blocks are information for the host, never a gate: this only warns.
        from crush_lu.services.blocking import blocked_user_ids

        counterpart_ids = blocked_user_ids(user)
        move_warnings = []
        if (
            counterpart_ids
            and QuizRotationSchedule.objects.filter(
                quiz=locked_quiz,
                round_number=0,
                table=table,
                user_id__in=counterpart_ids,
            ).exists()
        ):
            move_warnings.append(
                "For your information: this table already seats someone this "
                "member has a block with, so they may not want to be together."
            )

        QuizTableMembership.objects.create(table=table, user=user)
        QuizRotationSchedule.objects.update_or_create(
            quiz=locked_quiz,
            round_number=0,
            user=user,
            defaults={
                "table": table,
                "role": role,
                "rotation_group": rotation_group,
            },
        )

    # Pick up future-round seating for active quizzes. Its warnings (a blocked
    # pair the regenerated rotation seats together later) belong in the reply.
    regeneration_warnings = []
    if quiz.status in ("active", "paused"):
        try:
            regeneration = generate_rotation_rounds(quiz, preserve_current_round=True)
            regeneration_warnings = list(regeneration.get("warnings") or [])
        except Exception:
            import logging

            logging.getLogger(__name__).exception(
                "manual_assign_table: failed to regenerate rounds for "
                "quiz=%s user=%s",
                quiz.pk,
                user.pk,
            )

    result = {"table_number": table_number, "role": role}
    all_warnings = _merge_warnings(move_warnings, regeneration_warnings)
    if all_warnings:
        result["warnings"] = all_warnings
    return result


def split_participants_by_gender(registrations_with_profiles):
    """
    Split confirmed registrations into men and women lists.

    Args:
        registrations_with_profiles: queryset of EventRegistration with
            user__crushprofile prefetched

    Returns:
        (men_users, women_users): two lists of User objects

    Uses GENDER_POOL_MAP logic: M -> men pool, F -> women pool,
    NB/O/P -> whichever pool needs more people.
    """
    men = []
    women = []
    flexible = []  # NB, O, P -- assigned to smaller pool

    for reg in registrations_with_profiles:
        profile = getattr(reg.user, "crushprofile", None)
        gender = profile.gender if profile else ""

        if gender == "M":
            men.append(reg.user)
        elif gender == "F":
            women.append(reg.user)
        else:
            flexible.append(reg.user)

    # Assign flexible participants to whichever pool is smaller
    for user in flexible:
        if len(men) <= len(women):
            men.append(user)
        else:
            women.append(user)

    return men, women


def _simulated_block_conflicts(round_0, moves, new_num_tables, blocked_pairs, quiz):
    """Blocked table-sharing the rotation built from a planned layout would have."""
    from collections import defaultdict

    if not blocked_pairs:
        return 0
    moved_to = {m["user_id"]: m["to_table"] for m in moves}
    anchors_by_table = defaultdict(list)
    rotators_by_table = defaultdict(list)
    layout = defaultdict(set)
    for r in round_0:
        table_no = moved_to.get(r.user_id, r.table.table_number)
        if table_no > new_num_tables:
            continue
        layout[table_no].add(r.user_id)
        if r.role == "anchor":
            anchors_by_table[table_no - 1].append(r.user_id)
        else:
            rotators_by_table[(r.rotation_group, table_no - 1)].append(r.user_id)
    conflicting = {
        pair for members in layout.values() for pair in blocked_pairs if pair <= members
    }
    men, women = _order_round0(anchors_by_table, rotators_by_table, new_num_tables)
    try:
        schedule = generate_rotation_schedule(
            men, women, quiz.rounds.count() or 3, num_tables=new_num_tables
        )["schedule"]
    except ValidationError:
        # Too few people for a rotation; the layout itself is all there is.
        return len(conflicting)
    seated = defaultdict(set)
    for entry in schedule:
        # Round 0 is the persisted check-in layout (counted above); only rounds
        # 1+ come from the regenerated rotation, exactly as on apply.
        if entry["round_number"] < 1:
            continue
        seated[(entry["round_number"], entry["table_number"])].add(entry["user"])
    conflicting |= {
        pair for members in seated.values() for pair in blocked_pairs if pair <= members
    }
    return len(conflicting)


def consolidate_tables(quiz, *, apply=False, moves_override=None):
    """Compact tables to fit the number of people who actually checked in.

    After QR check-ins finish, registrants who never showed up leave their
    seats empty. This function reduces ``quiz.num_tables`` to a count that
    matches the attended anchor/rotator counts, then moves every member
    from a removed table onto a kept table (preferring the keeper with the
    fewest existing members of the same role). Round-0 ``QuizRotationSchedule``
    rows follow the same moves so ``generate_rotation_rounds`` can rebuild
    rounds 1+ from the new layout.

    Only runs while the quiz is still in ``draft`` — moving seats once a
    round is live would invalidate in-flight rotation.

    Args:
        quiz: QuizEvent instance.
        apply: when True, commit the moves and regenerate rounds 1+;
            when False, just return the plan (dry run).
        moves_override: optional list of ``{"user_id": int, "to_table": int}``
            dicts. When provided alongside ``apply=True``, the coach's
            destination choices replace the auto-suggested ones. Every
            excess user must be present exactly once, and each ``to_table``
            must be in ``1..new_num_tables`` — otherwise ValidationError.

    Returns:
        dict: see structure in the planning doc — always includes
        ``changed`` (bool); when changed=True also includes
        ``current_num_tables``, ``new_num_tables``, ``moves``,
        ``tables_removed``, ``table_sizes_after``.

    Raises:
        ValidationError: if the quiz is not in draft state, or has no
            tables configured.
    """
    from collections import defaultdict

    from django.db import transaction

    from crush_lu.models.quiz import (
        QuizEvent,
        QuizRotationSchedule,
        QuizTable,
        QuizTableMembership,
    )

    if quiz.status != "draft":
        raise ValidationError("Consolidation must run before the quiz starts.")
    if not quiz.num_tables or quiz.num_tables < 2:
        raise ValidationError("Quiz has no tables to consolidate.")

    # Snapshot the round-0 schedule — that's the authoritative seating
    # source used by generate_rotation_rounds to rebuild rounds 1+.
    round_0 = list(
        QuizRotationSchedule.objects.filter(quiz=quiz, round_number=0).select_related(
            "table", "user", "user__crushprofile"
        )
    )
    if not round_0:
        raise ValidationError("No attendees to consolidate yet.")

    anchors = [r for r in round_0 if r.role == "anchor"]
    rotators = [r for r in round_0 if r.role == "rotator"]

    # generate_rotation_schedule requires at least 2 tables and at least
    # one anchor per table; we never grow num_tables, only shrink.
    new_num_tables = max(
        2,
        min(
            quiz.num_tables,
            max(
                len(anchors), 2
            ),  # need >= 2 even if anchors short — warning will surface
            max(len(rotators), 2),
        ),
    )
    # If anchors or rotators are shorter than 2, clamp to that count (but
    # never below 2 — generate_rotation_schedule refuses fewer).
    if len(anchors) >= 2:
        new_num_tables = min(new_num_tables, len(anchors))
    if len(rotators) >= 2:
        new_num_tables = min(new_num_tables, len(rotators))

    # Group current sizes by table_number for the dry-run preview.
    sizes_by_table = defaultdict(lambda: {"anchor": 0, "rotator": 0})
    for r in round_0:
        sizes_by_table[r.table.table_number][r.role] += 1

    excess_round0 = [r for r in round_0 if r.table.table_number > new_num_tables]

    no_change = new_num_tables == quiz.num_tables and not excess_round0
    if no_change:
        return {
            "changed": False,
            "current_num_tables": quiz.num_tables,
            "new_num_tables": new_num_tables,
            "moves": [],
            "tables_removed": [],
            "table_sizes_after": {
                n: sizes_by_table[n]["anchor"] + sizes_by_table[n]["rotator"]
                for n in range(1, quiz.num_tables + 1)
            },
            "reason": "Tables are already consolidated.",
        }

    # Plan moves: for each round-0 row on an excess table, target the keeper
    # table with the fewest existing members of the same role. Track running
    # role counts as we plan so the distribution stays balanced.
    keeper_role_counts = defaultdict(lambda: {"anchor": 0, "rotator": 0})
    for r in round_0:
        if r.table.table_number <= new_num_tables:
            keeper_role_counts[r.table.table_number][r.role] += 1

    from crush_lu.services.blocking import blocked_pairs_among

    # Blocks only feed the host warning below; they never steer placement.
    blocked_pairs = blocked_pairs_among(r.user_id for r in round_0)

    moves = []
    # Stable order: process excess by (table_number asc, user_id asc)
    excess_round0.sort(key=lambda r: (r.table.table_number, r.user_id))
    for r in excess_round0:
        target = min(
            range(1, new_num_tables + 1),
            key=lambda n: (keeper_role_counts[n][r.role], n),
        )
        keeper_role_counts[target][r.role] += 1
        profile = getattr(r.user, "crushprofile", None)
        display_name = (
            profile.display_name
            if profile and profile.display_name
            else r.user.username
        )
        moves.append(
            {
                "user_id": r.user_id,
                "display_name": display_name,
                "from_table": r.table.table_number,
                "to_table": target,
                "role": r.role,
                "rotation_group": r.rotation_group,
            }
        )

    tables_removed = list(range(new_num_tables + 1, quiz.num_tables + 1))
    table_sizes_after = {
        n: keeper_role_counts[n]["anchor"] + keeper_role_counts[n]["rotator"]
        for n in range(1, new_num_tables + 1)
    }

    # If the coach supplied an override (per-user destination), validate
    # and substitute it for the auto-balanced suggestion. The override
    # only changes the to_table column; the set of users to move and the
    # tables removed are still derived from the attended/excess snapshot.
    if apply and moves_override is not None:
        if not isinstance(moves_override, list):
            raise ValidationError("Invalid moves override format.")
        excess_user_ids = {m["user_id"] for m in moves}
        override_by_user = {}
        for entry in moves_override:
            try:
                uid = int(entry["user_id"])
                target = int(entry["to_table"])
            except (KeyError, TypeError, ValueError):
                raise ValidationError("Invalid moves override format.")
            if uid not in excess_user_ids:
                raise ValidationError(f"User {uid} is not on a removed table.")
            if not (1 <= target <= new_num_tables):
                raise ValidationError(f"Table {target} is not a valid destination.")
            override_by_user[uid] = target
        missing = excess_user_ids - set(override_by_user)
        if missing:
            raise ValidationError(
                "Every person on a removed table needs a destination."
            )
        # Rewrite moves + recompute table_sizes_after from the override.
        new_keeper_role_counts = defaultdict(lambda: {"anchor": 0, "rotator": 0})
        for r in round_0:
            if r.table.table_number <= new_num_tables:
                new_keeper_role_counts[r.table.table_number][r.role] += 1
        for move in moves:
            move["to_table"] = override_by_user[move["user_id"]]
            new_keeper_role_counts[move["to_table"]][move["role"]] += 1
        table_sizes_after = {
            n: new_keeper_role_counts[n]["anchor"]
            + new_keeper_role_counts[n]["rotator"]
            for n in range(1, new_num_tables + 1)
        }

    result = {
        "changed": True,
        "current_num_tables": quiz.num_tables,
        "new_num_tables": new_num_tables,
        "moves": moves,
        "tables_removed": tables_removed,
        "table_sizes_after": table_sizes_after,
    }

    # Warn (never refuse) about blocked pairs the compacted layout would seat
    # together in ANY round: simulate the rotation that applying would
    # generate from this layout (also covers the coach's own overrides).
    shared = _simulated_block_conflicts(
        round_0, moves, new_num_tables, blocked_pairs, quiz
    )
    if shared:
        result["warnings"] = [_blocked_table_warning(shared)]

    if not apply:
        return result

    # Apply the plan. Single transaction so a partial failure rolls back.
    with transaction.atomic():
        locked_quiz = QuizEvent.objects.select_for_update().get(pk=quiz.pk)
        if locked_quiz.status != "draft":
            raise ValidationError("Quiz has started since the preview was generated.")

        # Build a lookup of destination QuizTable rows we'll move members onto.
        keepers = {
            t.table_number: t
            for t in QuizTable.objects.filter(
                quiz=locked_quiz, table_number__lte=new_num_tables
            )
        }
        if len(keepers) != new_num_tables:
            # Shouldn't happen — assign_table_on_checkin creates rows up to
            # num_tables — but if it does, refuse rather than leave a hole.
            raise ValidationError("Internal: missing destination table rows.")

        # Move each user's QuizTableMembership and round-0 schedule row.
        for move in moves:
            dest_table = keepers[move["to_table"]]
            QuizTableMembership.objects.filter(
                table__quiz=locked_quiz, user_id=move["user_id"]
            ).update(table=dest_table)
            QuizRotationSchedule.objects.filter(
                quiz=locked_quiz, round_number=0, user_id=move["user_id"]
            ).update(table=dest_table)

        # Remove now-empty tables. CASCADE handles membership/schedule rows
        # we missed (defensive — there shouldn't be any).
        QuizTable.objects.filter(
            quiz=locked_quiz, table_number__gt=new_num_tables
        ).delete()

        # Persist the new table count.
        if locked_quiz.num_tables != new_num_tables:
            locked_quiz.num_tables = new_num_tables
            locked_quiz.save(update_fields=["num_tables"])

    # Rebuild rounds 1+ from the freshly compacted round-0 layout. Runs
    # outside the atomic block above so its own select_for_update can take
    # the row lock cleanly.
    try:
        regeneration = generate_rotation_rounds(
            quiz, from_round=1, preserve_current_round=False
        )
        # The regenerated schedule is authoritative: its conflicts replace the
        # preview-time estimate.
        result["warnings"] = list(regeneration.get("warnings") or [])
        if not result["warnings"]:
            result.pop("warnings", None)
    except ValidationError:
        # Not enough anchors/rotators to build a rotation even after
        # consolidation — surface to the caller. Round 0 is still good.
        raise

    return result
