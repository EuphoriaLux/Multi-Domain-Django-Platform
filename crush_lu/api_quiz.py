import json
import logging

from django.contrib.auth.decorators import login_required
from django.db.models import Sum
from django.http import JsonResponse
from django.utils.translation import gettext as _
from rest_framework.authentication import SessionAuthentication
from rest_framework.decorators import (
    api_view,
    authentication_classes,
    permission_classes,
)
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from crush_lu.models.quiz import (
    parse_choices as _parse_choices,
    IndividualScore,
    QuizEvent,
    QuizRotationSchedule,
    QuizTable,
    QuizTableMembership,
    TableRoundScore,
)
from crush_lu.services.quiz_blanks import mask_blanks
from crush_lu.views_quiz import get_table_occupants

logger = logging.getLogger(__name__)


def _is_quiz_host(quiz, user):
    """Check if user can host/score this quiz.

    Authorized: (a) the quiz creator, or (b) an active CrushCoach explicitly
    assigned to this event via ``MeetupEvent.coaches``. The blanket
    ``is_staff`` and "any active coach" bypasses were removed so that
    random staff or unrelated coaches cannot mutate quiz state.
    """
    if not user or not user.is_authenticated:
        return False
    if quiz.created_by_id == user.id:
        return True
    from crush_lu.models import CrushCoach
    from crush_lu.services.quiz_rehearsal import is_rehearsal_host

    # Staging rehearsal event only: any active coach may host.
    if is_rehearsal_host(quiz, user):
        return True
    return CrushCoach.objects.filter(
        user=user, is_active=True, assigned_events=quiz.event_id
    ).exists()


def _can_view_quiz(quiz, user):
    """Check if user may read this quiz's roster and live state over REST.

    Mirrors the WebSocket gate in ``QuizConsumer.connect`` (finding H3):
    the host (creator or event-assigned coach), a staff viewer, or a member
    with a confirmed/attended registration for the quiz's event. Additionally
    anyone already seated in this quiz (table membership or rotation row) is
    a participant, which keeps walk-ins the host seated without a
    registration working. ``quiz_id`` is a sequential int, so without this
    gate any logged-in account could enumerate every quiz's roster.
    """
    if not user or not user.is_authenticated:
        return False
    if user.is_staff or _is_quiz_host(quiz, user):
        return True

    from crush_lu.models.events import EventRegistration

    if EventRegistration.objects.filter(
        event_id=quiz.event_id,
        user=user,
        status__in=["confirmed", "attended"],
    ).exists():
        return True
    return (
        QuizTableMembership.objects.filter(table__quiz=quiz, user=user).exists()
        or QuizRotationSchedule.objects.filter(quiz=quiz, user=user).exists()
    )


@api_view(["GET"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
def quiz_state(request, quiz_id):
    """Return current quiz state for initial page load."""
    try:
        quiz = QuizEvent.objects.select_related("event", "current_round").get(
            id=quiz_id
        )
    except QuizEvent.DoesNotExist:
        return Response({"error": "Quiz not found"}, status=404)

    if not _can_view_quiz(quiz, request.user):
        return Response({"error": "Forbidden"}, status=403)

    question = quiz.get_current_question()
    data = {
        "id": quiz.id,
        "event_title": str(quiz.event),
        "event_type": quiz.event.event_type,
        "table_rotation": quiz.event.uses_table_rotation,
        "scoring": quiz.event.uses_quiz_scoring,
        "status": quiz.status,
        "current_round": None,
        "question": None,
        "question_index": quiz.current_question_index,
    }

    if quiz.current_round:
        data["current_round"] = {
            "id": quiz.current_round.id,
            "title": quiz.current_round.title,
            "time_per_question": quiz.current_round.time_per_question,
            "is_bonus": quiz.current_round.is_bonus,
        }

    if question and quiz.is_active:
        q_data = {
            "id": question.id,
            "text": mask_blanks(question.text),
            "question_type": question.question_type,
            "points": question.points,
            "media": question.get_media_payload(),
        }
        if question.question_type in ("multiple_choice", "true_false"):
            choices = _parse_choices(question.choices)
            q_data["choices"] = [
                {"text": c["text"]} for c in choices if isinstance(c, dict)
            ]
        data["question"] = q_data

    return Response(data)


@api_view(["GET"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
def quiz_tables(request, quiz_id):
    """Return table assignments for a quiz, optionally filtered by round.

    When ``round`` is omitted, default to the quiz's *current* round
    number rather than reading the round-0 ``QuizTableMembership``
    snapshot. Otherwise the coach panel keeps showing check-in
    seating after the first rotate.
    """
    round_num = request.query_params.get("round")

    quiz = QuizEvent.objects.filter(id=quiz_id).select_related("current_round").first()
    if quiz is None:
        return Response({"error": "Quiz not found"}, status=404)

    if not _can_view_quiz(quiz, request.user):
        return Response({"error": "Forbidden"}, status=403)

    if round_num is None:
        round_num_int = quiz.get_round_number()
    else:
        try:
            round_num_int = int(round_num)
        except (ValueError, TypeError):
            return Response({"error": "Invalid round number"}, status=400)

    tables = QuizTable.objects.filter(quiz_id=quiz_id).order_by("table_number")

    # Decide rotation-vs-fallback at the *quiz* level, not per-table.
    # A rotation-aware quiz with an empty current-round table for one
    # seat must not silently fall back to the round-0 membership
    # snapshot — that's the live-state inconsistency §4I describes.
    rotation_exists = QuizRotationSchedule.objects.filter(
        quiz_id=quiz_id, round_number=round_num_int
    ).exists()

    data = []
    for table in tables:
        members = []

        if rotation_exists:
            rotations = QuizRotationSchedule.objects.filter(
                quiz_id=quiz_id,
                round_number=round_num_int,
                table=table,
            ).select_related("user__crushprofile")
            for rotation in rotations:
                profile = getattr(rotation.user, "crushprofile", None)
                # AUTHZ-02: Removed user_id to avoid exposing internal IDs
                members.append(
                    {
                        "display_name": (
                            profile.display_name if profile else "Anonymous"
                        ),
                        "role": rotation.role,
                        "rotation_group": rotation.rotation_group,
                    }
                )
        else:
            # Legacy non-rotating quiz: no rotation rows for this round
            # anywhere in the quiz. Round-0 ``QuizTableMembership`` is
            # the only signal we have.
            for membership in table.memberships.select_related("user__crushprofile"):
                profile = getattr(membership.user, "crushprofile", None)
                members.append(
                    {
                        "display_name": (
                            profile.display_name if profile else "Anonymous"
                        ),
                    }
                )

        data.append(
            {
                "table_number": table.table_number,
                "members": members,
                "total_score": table.get_total_score(),
            }
        )
    return Response(data)


@api_view(["GET"])
@authentication_classes([SessionAuthentication])
@permission_classes([IsAuthenticated])
def my_assignment(request, quiz_id):
    """Return current user's table assignment, role, tablemates, and score.

    Answers 200 with ``seated: false`` when the user holds no seat, rather
    than the 404 it used to. A 404 is indistinguishable from a transient
    failure — the client retries it every 2s and then gives up with "please
    reload" — and until #708 there was no such thing as losing a seat, so the
    distinction never came up. Every other seat operation *adds* a player or
    *moves* one, and both still answer with a table.

    The 404 is kept for a quiz that does not exist, which is a missing
    resource rather than an answer about one.
    """
    try:
        quiz = QuizEvent.objects.select_related("event", "current_round").get(
            id=quiz_id
        )
    except QuizEvent.DoesNotExist:
        return Response({"error": "Quiz not found"}, status=404)

    user = request.user
    round_number = quiz.get_round_number()

    # Look up rotation schedule
    rotation = (
        QuizRotationSchedule.objects.filter(
            quiz=quiz,
            round_number=round_number,
            user=user,
        )
        .select_related("table")
        .first()
    )

    if not rotation:
        # Fall back to static membership
        membership = (
            QuizTableMembership.objects.filter(table__quiz=quiz, user=user)
            .select_related("table")
            .first()
        )
        if not membership:
            # Every field spelled out, not omitted: the client assigns them
            # all, so a missing key would read as "leave what you had" — which
            # is the bug (#723). `personal_score` still reports whatever the
            # user holds; an un-seating clears their scores too (#708), so
            # this is 0 in that case rather than assumed to be.
            return Response(
                {
                    "seated": False,
                    "table_number": None,
                    "role": "",
                    "rotation_group": "",
                    "tablemates": [],
                    "personal_score": _get_personal_score(quiz, user),
                    "next_table": None,
                }
            )

        # Name this table's other occupants. An empty list here is not "no
        # tablemates", it is the client's instruction to clear the ones the
        # server just drew: ``fetchAssignment`` assigns every field it is
        # handed (#723), and it runs on init, on reconnect and on every
        # rotate. So a player on this fallback watched their tablemates
        # appear with the page and then vanish a moment later, which is the
        # whole of what "it loads and then goes blank" looks like.
        #
        # Landing on this branch does not mean the room is unscheduled —
        # only that *this* player is not in the round — so the helper, not
        # the memberships, decides which rows answer. It is the one the
        # page itself renders from, and the two must agree or the refetch
        # flickers onto a different set of names.
        return Response(
            {
                "seated": True,
                "table_number": membership.table.table_number,
                "role": "unknown",
                "rotation_group": "",
                "tablemates": get_table_occupants(
                    quiz, membership.table, round_number, exclude_user=user
                ),
                "personal_score": _get_personal_score(quiz, user),
                "next_table": None,
            }
        )

    # Get tablemates for current round
    tablemates = get_table_occupants(
        quiz, rotation.table, round_number, exclude_user=user
    )

    # Peek at next round table
    next_table_number = None
    next_rotation = (
        QuizRotationSchedule.objects.filter(
            quiz=quiz,
            round_number=round_number + 1,
            user=user,
        )
        .select_related("table")
        .first()
    )
    if next_rotation:
        next_table_number = next_rotation.table.table_number

    return Response(
        {
            "seated": True,
            "table_number": rotation.table.table_number,
            "role": rotation.role,
            "rotation_group": rotation.rotation_group,
            "tablemates": tablemates,
            "personal_score": _get_personal_score(quiz, user),
            "next_table": next_table_number,
        }
    )


def _get_personal_score(quiz, user):
    return (
        IndividualScore.objects.filter(quiz=quiz, user=user).aggregate(
            total=Sum("points_earned")
        )["total"]
        or 0
    )


def _broadcast_table_scored(quiz, table, question, scored_count, total_tables):
    """Tell the room about a score that came in over HTTP.

    The host page falls back to this endpoint when its socket is down (a coach
    on patchy venue wifi). The score was saved, but nobody else heard about it:
    the other hosts' table grids did not move, and if it was the last table the
    reveal and the new standings never went out, so the room sat on the
    question. Send the same three messages ``QuizConsumer.handle_score_table``
    sends, in the same order, to the same group. A failed broadcast must not
    undo or fail the saved score, so it is logged and swallowed.
    """
    try:
        from asgiref.sync import async_to_sync
        from channels.layers import get_channel_layer
        from django.conf import settings
        from django.utils import translation

        from crush_lu.consumers import build_leaderboard, build_reveal_results
        from crush_lu.services.quiz_blanks import revealed_segments_payload

        channel_layer = get_channel_layer()
        if not channel_layer:
            return
        group = f"quiz_{quiz.id}"
        send = async_to_sync(channel_layer.group_send)

        # No correctness here, as over the socket: it waits for the reveal.
        send(
            group,
            {
                "type": "quiz.table_scored",
                "data": {
                    "table_id": table.id,
                    "table_number": table.table_number,
                    "question_id": question.id,
                    "scored_count": scored_count,
                    "total_tables": total_tables,
                },
            },
        )

        if scored_count >= total_tables:
            # The socket builds these with no language active, i.e. in the
            # default language. The base ``revealed_segments`` key is the
            # fallback for a guest whose language has no text, so it has to
            # match the question text that guest was shown, not the language
            # of the host's browser.
            with translation.override(settings.LANGUAGE_CODE):
                reveal = {
                    "question_id": question.id,
                    "results": build_reveal_results(quiz, question),
                    **revealed_segments_payload(question),
                }
                leaderboard = build_leaderboard(quiz.id)
            send(group, {"type": "quiz.reveal_scores", "data": reveal})
            send(group, {"type": "quiz.leaderboard", "data": leaderboard})
    except Exception:
        logger.exception(
            "score_table: WS broadcast failed for quiz %s question %s",
            quiz.id,
            question.id,
        )


@login_required
def score_table(request, quiz_id):
    """Host-only REST endpoint to score a table for a question."""
    if request.method != "POST":
        return JsonResponse({"error": "POST required"}, status=405)

    try:
        quiz = QuizEvent.objects.select_related("event", "current_round").get(
            id=quiz_id
        )
    except QuizEvent.DoesNotExist:
        return JsonResponse({"error": "Quiz not found"}, status=404)

    # Issue #6: Allow coaches, not just creator/staff
    if not _is_quiz_host(quiz, request.user):
        return JsonResponse({"error": "Not authorized"}, status=403)

    try:
        body = json.loads(request.body)
    except (json.JSONDecodeError, TypeError):
        return JsonResponse({"error": "Invalid JSON"}, status=400)

    table_id = body.get("table_id")
    question_id = body.get("question_id")
    is_correct = body.get("is_correct", False)

    if table_id is None or question_id is None:
        return JsonResponse({"error": "table_id and question_id required"}, status=400)

    from crush_lu.models.quiz import QuizQuestion

    try:
        table = QuizTable.objects.get(id=table_id, quiz=quiz)
        question = QuizQuestion.objects.select_related("round").get(
            id=question_id, round__quiz=quiz
        )
    except (QuizTable.DoesNotExist, QuizQuestion.DoesNotExist):
        return JsonResponse({"error": "Table or question not found"}, status=404)

    # CONC-04: Wrap scoring in atomic transaction to ensure all-or-nothing.
    # Re-scoring policy: allowed while the round is still in flight (i.e.
    # before the all-tables-scored reveal fires). Once locked, returns 409.
    from django.db import transaction

    with transaction.atomic():
        # Same lock, same order as the consumer's twin and the rotation
        # helpers (#721). This path already had its seat read and its
        # IndividualScore writes inside the transaction, which is what keeps
        # a failure from leaving a table scored with nobody credited — but
        # under READ COMMITTED that alone does not stop a concurrent
        # check-in, rotation or undo from committing between the read and the
        # write. Only holding what the rotation writers hold does.
        #
        # The quiz row first, and not only for symmetry: PostgreSQL takes a
        # FOR KEY SHARE lock on the referenced QuizEvent row when the score
        # inserts below check their foreign key, so locking the tables alone
        # would still be tables -> quiz and would deadlock against the
        # quiz-first seat operations.
        QuizEvent.objects.select_for_update().filter(pk=quiz.pk).first()
        list(
            QuizTable.objects.filter(quiz=quiz)
            .select_for_update()
            .order_by("table_number")
        )

        existing = (
            TableRoundScore.objects.select_for_update()
            .filter(quiz=quiz, table=table, question=question)
            .first()
        )

        if existing is None:
            TableRoundScore.objects.create(
                quiz=quiz,
                table=table,
                question=question,
                is_correct=is_correct,
            )
            created = True
        else:
            total_tables_lock = QuizTable.objects.filter(quiz=quiz).count()
            already_scored_lock = TableRoundScore.objects.filter(
                quiz=quiz, question=question
            ).count()
            if already_scored_lock >= total_tables_lock:
                return JsonResponse(
                    {
                        "table_number": table.table_number,
                        "already_scored": True,
                    },
                    status=409,
                )
            if existing.is_correct == is_correct:
                return JsonResponse(
                    {
                        "table_number": table.table_number,
                        "already_scored": True,
                    },
                    status=409,
                )
            existing.is_correct = is_correct
            existing.save(update_fields=["is_correct"])
            created = False

        # Issue #4: Read bonus from question's own round, not quiz.current_round
        points = question.points if is_correct else 0
        if is_correct and question.round.is_bonus:
            points *= 2

        # Attribute scores to the round this question belongs to, not the
        # quiz's current round. Prevents a rotate between "question asked"
        # and "late score arrives" from crediting the new round's seatmates.
        round_number = quiz.get_round_number(question.round)

        # Quiz-level gate, not per-table — see §4I. An empty seat in a
        # rotation-aware quiz must not fall back to round-0 ghosts.
        round_has_rotation = QuizRotationSchedule.objects.filter(
            quiz=quiz, round_number=round_number
        ).exists()
        if round_has_rotation:
            rotation_users = list(
                QuizRotationSchedule.objects.filter(
                    quiz=quiz,
                    round_number=round_number,
                    table=table,
                ).values_list("user_id", flat=True)
            )
        else:
            rotation_users = list(
                QuizTableMembership.objects.filter(table=table).values_list(
                    "user_id", flat=True
                )
            )

        # On first score, get_or_create. On re-score, update existing
        # IndividualScore rows so leaderboards reflect the corrected
        # state.
        if created:
            for user_id in rotation_users:
                IndividualScore.objects.get_or_create(
                    quiz=quiz,
                    user_id=user_id,
                    question=question,
                    defaults={
                        "is_correct": is_correct,
                        "points_earned": points,
                        "answer": f"table_scored:{table.table_number}",
                    },
                )
        else:
            for user_id in rotation_users:
                IndividualScore.objects.update_or_create(
                    quiz=quiz,
                    user_id=user_id,
                    question=question,
                    defaults={
                        "is_correct": is_correct,
                        "points_earned": points,
                        "answer": f"table_scored:{table.table_number}",
                    },
                )

    total_tables = QuizTable.objects.filter(quiz=quiz).count()
    scored_count = TableRoundScore.objects.filter(quiz=quiz, question=question).count()

    _broadcast_table_scored(quiz, table, question, scored_count, total_tables)

    return JsonResponse(
        {
            "table_number": table.table_number,
            "is_correct": is_correct,
            "points_awarded": points,
            "members_scored": len(rotation_users),
            "scored_count": scored_count,
            "total_tables": total_tables,
        }
    )


@login_required
def mark_attended(request, quiz_id):
    """Host-only endpoint to manually mark a registration as attended.

    Backstop for cases where the QR scan flow didn't run (registration
    was accidentally flipped to ``no_show``, the QR code is unreadable,
    a participant arrives without a phone). Mirrors the side effects of
    ``views_checkin.event_checkin_api`` minus the signed-token check:
    flips status to ``attended``, sets ``checked_in_at``, and triggers
    ``assign_table_on_checkin`` so the participant joins round 0 and
    gets picked up by future-round regeneration.

    Auth: only the quiz creator or an active CrushCoach assigned to the
    underlying ``MeetupEvent``.
    """
    if request.method != "POST":
        return JsonResponse({"error": "POST required"}, status=405)

    try:
        quiz = QuizEvent.objects.select_related("event").get(id=quiz_id)
    except QuizEvent.DoesNotExist:
        return JsonResponse({"error": "Quiz not found"}, status=404)

    if not _is_quiz_host(quiz, request.user):
        return JsonResponse({"error": "Not authorized"}, status=403)

    try:
        body = json.loads(request.body)
    except (json.JSONDecodeError, TypeError):
        return JsonResponse({"error": "Invalid JSON"}, status=400)

    registration_id = body.get("registration_id")
    if not isinstance(registration_id, int):
        return JsonResponse({"error": "registration_id (int) required"}, status=400)

    from django.db import transaction
    from django.utils import timezone

    from crush_lu.models.events import EventRegistration

    with transaction.atomic():
        try:
            registration = (
                EventRegistration.objects.select_for_update()
                .select_related("user", "event")
                .get(id=registration_id, event=quiz.event)
            )
        except EventRegistration.DoesNotExist:
            return JsonResponse(
                {"error": "Registration not found for this event"},
                status=404,
            )

        # Idempotent: already attended → return current state.
        if registration.status == "attended":
            return JsonResponse(
                {
                    "success": True,
                    "already_attended": True,
                    "registration_id": registration.id,
                }
            )

        # Only allow flipping confirmed/no_show → attended. Cancelled or
        # waitlisted registrations need an explicit re-confirmation
        # flow, which is out of scope for the live coach panel.
        if registration.status not in ("confirmed", "no_show"):
            return JsonResponse(
                {
                    "error": (
                        f"Cannot mark a '{registration.status}' "
                        f"registration as attended."
                    )
                },
                status=400,
            )

        # Same provenance as a door scan: the host coach becomes the member's
        # coach when they have none (instead of the admin fallback to the
        # event's first coach), the prior status is kept for undo, and the
        # coach's look at the member is recorded below. Without this a coach
        # check-in from the host panel left no trace that a coach saw the
        # member, so Crush ID never counted it as "seen at an event".
        from crush_lu.views_checkin import (
            _CHECKIN_UPDATE_FIELDS,
            _auto_verify_on_attendance,
            _blocked_account_refusal,
            _record_checkin_provenance,
            _run_post_verification_side_effects,
            _vouching_coach,
            _within_checkin_window,
        )

        # Same refusal as the door scan: a ban keeps the seat in place.
        refusal = _blocked_account_refusal(registration.user)
        if refusal is not None:
            return refusal

        now = timezone.now()
        # Outside the door window (a host fixing attendance days later) the
        # mark still records attendance, but a coach did not stand in front of
        # the member just now: no coach grant, no scanning coach, no photo
        # attestation and no verification, the same limit the door scan
        # enforces for old tickets.
        in_window = _within_checkin_window(registration.event, now)
        registration._checkin_coach = (
            _vouching_coach(request, registration) if in_window else None
        )
        _record_checkin_provenance(registration, registration._checkin_coach)
        registration.status = "attended"
        registration.checked_in_at = now
        registration.save(update_fields=_CHECKIN_UPDATE_FIELDS)

        verified_profile = (
            _auto_verify_on_attendance(request, registration, now)
            if in_window
            else None
        )
        if verified_profile is not None:
            transaction.on_commit(
                lambda: _run_post_verification_side_effects(
                    registration.user, verified_profile, request, registration.id
                )
            )

        # Reuse the QR-path table assignment so manual mark-attended is
        # indistinguishable from a scan downstream.
        table_assignment = None
        if quiz.num_tables:
            try:
                from crush_lu.services.quiz_rotation import (
                    assign_table_on_checkin,
                )

                table_assignment = assign_table_on_checkin(quiz, registration.user)
            except Exception:
                logger.exception(
                    "Manual mark-attended: table assignment failed for "
                    "registration %s",
                    registration.id,
                )

    # Crush Connect Event Lobby: manual mark-attended mirrors the QR path's
    # lobby side effect too, so a Connect member checked in by the host still
    # gets their participation frozen for the 48-hour recap (spec §10.1).
    # Best-effort after the attendance commit — a lobby failure must never
    # break the host's manual check-in (§19).
    try:
        from crush_lu.services.event_lobby import (
            handle_checkin as lobby_handle_checkin,
        )

        _lobby_participation, lobby_created = lobby_handle_checkin(registration)
        if lobby_created:
            from crush_lu.views_event_lobby import broadcast_participant_joined

            broadcast_participant_joined(registration.event_id)
    except Exception:
        logger.exception(
            "Event lobby participation evaluation failed for registration %s",
            registration.id,
        )

    response = {
        "success": True,
        "registration_id": registration.id,
        "user_id": registration.user_id,
    }
    if table_assignment:
        response["table_number"] = table_assignment.get("table_number")
        response["role"] = table_assignment.get("role")

    # Mirror the QR path's WebSocket broadcasts so live UIs update:
    # the coach panel's table overview, the affected table's
    # participants, and the projector display all listen on these
    # groups. Without these, the manual flip is invisible until refresh.
    try:
        from crush_lu.views_checkin import (
            _broadcast_checkin,
            _broadcast_quiz_table_update,
            _get_display_name,
            _get_profile_data,
            _row_state,
            _TABLE_ASSIGNMENT_UNSET,
        )

        broadcast_payload = {
            "success": True,
            "registration_id": registration.id,
            "attendee_name": _get_display_name(registration, coach_authenticated=True),
            "checked_in_at": (
                registration.checked_in_at.isoformat()
                if registration.checked_in_at
                else None
            ),
            "profile": _get_profile_data(registration),
            # Same input every other door broadcast feeds the shared
            # row-state applier with (#710). Without it `_applyRowState`
            # bails: the toast fires and the counters converge (summary
            # refetch), but the row itself never flips — no tick, and the
            # Check In button stays enabled (#845).
            #
            # The assignment `assign_table_on_checkin` just computed is handed
            # over rather than re-derived, like every other call site — leaving
            # it out would have this path repeat the quiz/membership/rotation
            # lookup the rest of the commit exists to remove.
            #
            # include_search because this can recover a `no_show`, for which
            # the page has no row at all (`coach_event_checkin` renders only
            # SEAT_HOLDING_STATUSES) — the applier builds one from scratch, and
            # without the haystack a coach cannot then find that attendee by
            # the name on their ID or the address they booked with. Coach-only
            # endpoint, same as the other search-carrying payload.
            "row": _row_state(
                registration,
                include_search=True,
                table_assignment=table_assignment or _TABLE_ASSIGNMENT_UNSET,
                coach_authenticated=True,
            ),
        }
        if table_assignment:
            broadcast_payload["table_number"] = table_assignment.get("table_number")
            broadcast_payload["role"] = table_assignment.get("role")
        _broadcast_checkin(quiz.event_id, broadcast_payload)
        if table_assignment:
            _broadcast_quiz_table_update(quiz.event, table_assignment)
    except Exception:
        logger.exception(
            "mark_attended: WS broadcast failed for registration %s",
            registration.id,
        )

    return JsonResponse(response)


@login_required
def assign_table_view(request, quiz_id):
    """Host-only endpoint to seat an unassigned attendee on a chosen table.

    Body: ``{"user_id": int, "table_number": int}``. Refuses if the user
    is already seated for this quiz.
    """
    if request.method != "POST":
        return JsonResponse({"error": "POST required"}, status=405)

    try:
        quiz = QuizEvent.objects.select_related("event").get(id=quiz_id)
    except QuizEvent.DoesNotExist:
        return JsonResponse({"error": "Quiz not found"}, status=404)

    if not _is_quiz_host(quiz, request.user):
        return JsonResponse({"error": "Not authorized"}, status=403)

    try:
        body = json.loads(request.body) if request.body else {}
    except (json.JSONDecodeError, TypeError):
        return JsonResponse({"error": "Invalid JSON"}, status=400)

    try:
        user_id = int(body["user_id"])
        table_number = int(body["table_number"])
    except (KeyError, TypeError, ValueError):
        return JsonResponse(
            {"error": "user_id and table_number (int) required"}, status=400
        )

    from django.contrib.auth import get_user_model
    from django.core.exceptions import ValidationError

    from crush_lu.services.quiz_rotation import manual_assign_table

    User = get_user_model()
    try:
        user = User.objects.select_related("crushprofile").get(id=user_id)
    except User.DoesNotExist:
        return JsonResponse({"error": "User not found"}, status=404)

    try:
        result = manual_assign_table(quiz, user, table_number)
    except ValidationError as exc:
        logger.warning(
            "manual_assign_table validation failed for quiz %s user %s",
            quiz.id,
            user_id,
            exc_info=exc,
        )
        return JsonResponse(
            {"error": _("Request could not be validated.")},
            status=400,
        )
    except Exception:
        logger.exception(
            "manual_assign_table failed for quiz %s user %s", quiz.id, user_id
        )
        return JsonResponse({"error": "Assignment failed."}, status=500)

    return JsonResponse({"success": True, **result})


def _rehearsal_quiz_or_error(request, quiz_id):
    """Shared guard for the staging-only rehearsal endpoints.

    Returns ``(quiz, None)`` or ``(None, JsonResponse)``. 404 off staging so the
    route looks absent on production.
    """
    from crush_lu.services.quiz_rehearsal import rehearsal_enabled

    if not rehearsal_enabled():
        return None, JsonResponse({"error": "Not found"}, status=404)
    if request.method != "POST":
        return None, JsonResponse({"error": "POST required"}, status=405)
    try:
        quiz = QuizEvent.objects.select_related("event").get(id=quiz_id)
    except QuizEvent.DoesNotExist:
        return None, JsonResponse({"error": "Quiz not found"}, status=404)
    if not _is_quiz_host(quiz, request.user):
        return None, JsonResponse({"error": "Not authorized"}, status=403)
    return quiz, None


@login_required
def rehearsal_reset_view(request, quiz_id):
    """Staging only: reset the quiz from any state and re-seat the guests."""
    quiz, error = _rehearsal_quiz_or_error(request, quiz_id)
    if error:
        return error

    from crush_lu.services.quiz_rehearsal import (
        broadcast_reset,
        reset_quiz_for_rehearsal,
    )

    data = reset_quiz_for_rehearsal(quiz, reseed=True)
    broadcast_reset(quiz, data)
    return JsonResponse({"success": True, **data})


@login_required
def rehearsal_add_guests_view(request, quiz_id):
    """Staging only: add synthetic attended guests (seated at tables)."""
    quiz, error = _rehearsal_quiz_or_error(request, quiz_id)
    if error:
        return error

    try:
        body = json.loads(request.body) if request.body else {}
        count = int(body.get("count", 8))
    except (json.JSONDecodeError, TypeError, ValueError):
        return JsonResponse({"error": "Invalid request"}, status=400)
    count = max(1, min(count, 60))

    from crush_lu.services.quiz_rehearsal import add_rehearsal_guests

    seated = add_rehearsal_guests(quiz, count)
    return JsonResponse({"success": True, "guests": seated})


@login_required
def consolidate_tables_view(request, quiz_id):
    """Host-only endpoint to compact tables after no-shows.

    POST body ``{"apply": false}`` returns a preview of the proposed moves
    without mutating anything. POST body ``{"apply": true}`` commits the
    moves, shrinks ``quiz.num_tables`` to fit, and regenerates rounds 1+.
    """
    if request.method != "POST":
        return JsonResponse({"error": "POST required"}, status=405)

    try:
        quiz = QuizEvent.objects.select_related("event").get(id=quiz_id)
    except QuizEvent.DoesNotExist:
        return JsonResponse({"error": "Quiz not found"}, status=404)

    if not _is_quiz_host(quiz, request.user):
        return JsonResponse({"error": "Not authorized"}, status=403)

    try:
        body = json.loads(request.body) if request.body else {}
    except (json.JSONDecodeError, TypeError):
        return JsonResponse({"error": "Invalid JSON"}, status=400)

    apply = bool(body.get("apply", False))
    moves_override = body.get("moves") if apply else None

    from django.core.exceptions import ValidationError

    from crush_lu.services.quiz_rotation import consolidate_tables

    try:
        result = consolidate_tables(quiz, apply=apply, moves_override=moves_override)
    except ValidationError as exc:
        logger.warning(
            "consolidate_tables validation failed for quiz %s",
            quiz.id,
            exc_info=exc,
        )
        return JsonResponse(
            {"error": _("Request could not be validated.")},
            status=400,
        )
    except Exception:
        logger.exception("consolidate_tables failed for quiz %s", quiz.id)
        return JsonResponse({"error": "Consolidation failed."}, status=500)

    if apply and result.get("changed"):
        # Notify connected coach/projector clients to refresh their table view.
        try:
            from asgiref.sync import async_to_sync
            from channels.layers import get_channel_layer

            channel_layer = get_channel_layer()
            if channel_layer:
                async_to_sync(channel_layer.group_send)(
                    f"quiz_{quiz.id}",
                    {
                        "type": "quiz.tables_consolidated",
                        "data": {
                            "new_num_tables": result["new_num_tables"],
                            "tables_removed": result["tables_removed"],
                        },
                    },
                )
        except Exception:
            logger.exception(
                "consolidate_tables: WS broadcast failed for quiz %s", quiz.id
            )

    return JsonResponse(result)
