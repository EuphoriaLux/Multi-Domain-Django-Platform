import secrets
import json
import logging
import os

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.response import TemplateResponse
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from crush_lu.models import CrushCoach, CrushProfile
from crush_lu.models.events import EventRegistration
from crush_lu.models.quiz import (
    QuizEvent,
    QuizRotationSchedule,
    QuizTable,
    QuizTableMembership,
)
from crush_lu.decorators import coach_required
from crush_lu.services.quiz_rehearsal import (
    ensure_rehearsal_quiz,
    is_rehearsal_host,
    rehearsal_enabled,
)
from crush_lu.throttling import QuizPinRateThrottle, ratelimit_view

logger = logging.getLogger(__name__)


def _photo_url(profile):
    """Return the quiz photo URL, or None when ``quiz_display_photo`` would 404.

    Mirrors that view's gates (approved profile with a primary photo other
    members may see, see ``photo_publication.get_public_photo_key``).
    Emitting a URL for an unapproved profile made every projector poll
    re-request a photo the endpoint refuses; the initials avatar is the
    intended fallback.
    """
    from .services.photo_publication import get_public_photo_key

    if profile and profile.is_approved and get_public_photo_key(profile, "photo_1"):
        return f"/api/quiz/photo/{profile.user_id}/"
    return None


def _add_photo_focus(entries):
    """Set ``photo_focus`` on ``(entry, user_id)`` pairs: the coach-set
    ``object-position`` of the published main photo ``quiz_display_photo``
    projects, ``""`` for the default. One batched lookup per payload."""
    from .services.photo_framing import primary_photo_positions

    positions = primary_photo_positions(
        None, [user_id for entry, user_id in entries if entry["photo_url"]]
    )
    for entry, user_id in entries:
        entry["photo_focus"] = positions.get(user_id, "") if entry["photo_url"] else ""


_AVATAR_COLORS = [
    "#8B5CF6",
    "#EC4899",
    "#F59E0B",
    "#10B981",
    "#3B82F6",
    "#EF4444",
    "#06B6D4",
    "#F97316",
    "#6366F1",
    "#14B8A6",
    "#E879F9",
    "#84CC16",
    "#F43F5E",
    "#22D3EE",
    "#A78BFA",
]


def _member_initials(name):
    """Extract up to 2 initials from a display name."""
    if not name:
        return "?"
    parts = name.split()
    if len(parts) >= 2:
        return (parts[0][0] + parts[-1][0]).upper()
    return name[:2].upper()


def _member_color(name):
    """Deterministic color from name."""
    h = sum(ord(c) for c in name) if name else 0
    return _AVATAR_COLORS[h % len(_AVATAR_COLORS)]


def _round_has_schedule(quiz, round_number):
    """Whether the rotation schedule seats ``round_number`` at all.

    The single fact the rotation-vs-membership fallback turns on, kept in
    one place because every reader of a seat has to decide it the same
    way. It is a question about the *quiz*, never about one player: a
    player can be missing from a round the rest of the room is in, and
    that is not licence to answer them from the check-in snapshot.
    """
    return QuizRotationSchedule.objects.filter(
        quiz=quiz, round_number=round_number
    ).exists()


def _get_table_members_json(quiz, round_number=0):
    """Build JSON-safe list of tables with their current members.

    Decides rotation-vs-fallback at the *quiz* level: if any rotation
    rows exist for this round, use them exclusively (so an empty table
    shows as empty rather than the stale round-0 check-in snapshot).
    Only fall back to ``QuizTableMembership`` when the quiz has no
    rotation schedule for this round at all (legacy non-rotating
    events). Asked once here rather than per table, which is why this
    renders the whole room in one decision and ``get_table_occupants``
    answers for one table.
    """
    tables = QuizTable.objects.filter(quiz=quiz).order_by("table_number")
    rotation_exists = _round_has_schedule(quiz, round_number)
    result = []
    focus_entries = []
    for table in tables:
        members = []
        if rotation_exists:
            rotations = QuizRotationSchedule.objects.filter(
                quiz=quiz, round_number=round_number, table=table
            ).select_related("user__crushprofile")
            for r in rotations:
                profile = getattr(r.user, "crushprofile", None)
                name = (profile.display_name if profile else None) or "Anonymous"
                member = {
                    "display_name": name,
                    "role": r.role,
                    "initials": _member_initials(name),
                    "color": _member_color(name),
                    "photo_url": _photo_url(profile),
                }
                members.append(member)
                focus_entries.append((member, r.user_id))
        else:
            for m in table.memberships.select_related("user__crushprofile"):
                profile = getattr(m.user, "crushprofile", None)
                name = (profile.display_name if profile else None) or "Anonymous"
                member = {
                    "display_name": name,
                    "role": "",
                    "initials": _member_initials(name),
                    "color": _member_color(name),
                    "photo_url": _photo_url(profile),
                }
                members.append(member)
                focus_entries.append((member, m.user_id))
        result.append(
            {
                "table_id": table.id,
                "table_number": table.table_number,
                "members": members,
                "total_score": table.get_total_score(),
            }
        )
    _add_photo_focus(focus_entries)
    return result


def get_table_occupants(quiz, table, round_number, exclude_user=None):
    """Who is sitting at ``table`` in ``round_number``, as a JSON-safe list
    of ``{display_name, role}``.

    Answers the seat question the same way ``_get_table_members_json``
    answers it for the whole room, and for the same reason: whether the
    round is scheduled is a fact about the *quiz*, not about any one
    player. A player can be missing from a round that everyone else is in
    — someone who checks in mid-quiz gets a membership and a round-0 row
    while ``assign_table_on_checkin`` rebuilds from the *next* round, so as
    not to move the room mid-question — and their neighbours are still
    whoever the current round seats here. Falling back to memberships for
    them would name the check-in roster: the rotators who have since moved
    on, and none of the ones who have moved in.

    ``QuizTableMembership`` answers only when the round has no schedule at
    all, which is a legacy non-rotating quiz or a rebuild that failed.
    Never because *this* table came back empty — an empty table in a
    scheduled round means nobody is sitting there, and saying so is the
    point of deciding at the quiz level.
    """
    rows = list(
        QuizRotationSchedule.objects.filter(
            quiz=quiz, round_number=round_number, table=table
        ).select_related("user__crushprofile")
    )
    # Ask the quiz-level question only when it is the one still open.
    # Rows here prove the round is scheduled, and a table with people at
    # it is the ordinary case, so the common path costs one query instead
    # of two — including the one ``my_assignment`` used to make after
    # already having found the caller's own row for this very round.
    if not rows and not _round_has_schedule(quiz, round_number):
        rows = list(table.memberships.select_related("user__crushprofile"))

    exclude_pk = exclude_user.pk if exclude_user is not None else None
    occupants = []
    for row in rows:
        if row.user_id == exclude_pk:
            continue
        profile = getattr(row.user, "crushprofile", None)
        occupants.append(
            {
                "display_name": (
                    (profile.display_name if profile else None) or "Anonymous"
                ),
                "role": getattr(row, "role", ""),
            }
        )
    return occupants


def quiz_for_guest(user, event_id):
    """The live quiz of an event. Only attended registrants (or staff) can
    access it, everyone else gets a 404."""
    quiz = get_object_or_404(
        QuizEvent.objects.select_related("event", "current_round"),
        event_id=event_id,
    )
    if (
        not user.is_staff
        and not EventRegistration.objects.filter(
            event=quiz.event, user=user, status="attended"
        ).exists()
    ):
        raise Http404
    return quiz


@login_required
def quiz_live_view(request, event_id):
    """Attendee view for the live quiz."""
    quiz = quiz_for_guest(request.user, event_id)
    is_quiz_night = quiz.event.uses_table_rotation

    # Get user's current table assignment
    round_number = quiz.get_round_number()

    rotation = (
        QuizRotationSchedule.objects.filter(
            quiz=quiz,
            round_number=round_number,
            user=request.user,
        )
        .select_related("table")
        .first()
    )

    # Fall back to static membership if no rotation schedule
    user_table_number = None
    user_role = None
    user_table = None
    if rotation:
        user_table_number = rotation.table.table_number
        user_role = rotation.role
        user_table = rotation.table
    elif is_quiz_night:
        membership = (
            QuizTableMembership.objects.filter(table__quiz=quiz, user=request.user)
            .select_related("table")
            .first()
        )
        if membership:
            user_table_number = membership.table.table_number
            user_table = membership.table

    # Build initial tablemates list (so it shows immediately without API
    # call). Same helper as ``my_assignment``, which matters here twice
    # over: that endpoint overwrites this list a moment after the page
    # paints, and the two disagreeing is a visible flicker onto a
    # different set of names.
    tablemates = []
    if user_table:
        tablemates = get_table_occupants(
            quiz, user_table, round_number, exclude_user=request.user
        )

    # For coaches/staff who aren't assigned to a table, provide the full
    # table overview so they can see the setup from the participant view
    is_coach_viewer = not user_table and (
        request.user.is_staff
        or CrushCoach.objects.filter(user=request.user, is_active=True).exists()
    )
    all_tables_json = ""
    if is_coach_viewer and is_quiz_night:
        all_tables_json = json.dumps(_get_table_members_json(quiz, round_number))

    context = {
        "quiz": quiz,
        "event": quiz.event,
        "is_quiz_night": is_quiz_night,
        "is_scoreless": not quiz.event.uses_quiz_scoring,
        "quiz_status": quiz.status,
        "user_table_number": user_table_number,
        "user_role": user_role,
        "tablemates_json": json.dumps(tablemates),
        "is_coach_viewer": is_coach_viewer,
        "all_tables_json": all_tables_json,
    }
    return render(request, "crush_lu/quiz_live.html", context)


@coach_required
def quiz_rehearsal_entry(request):
    """Staging only: open the permanent rehearsal quiz, creating it on first use.

    Any active coach can land here, be seated as a guest, and host. 404 off
    staging so the page looks absent on production.
    """
    if not rehearsal_enabled():
        raise Http404
    event, _quiz = ensure_rehearsal_quiz(request.user, coach_users=[request.user])
    return redirect("crush_lu:quiz_coach", event_id=event.pk)


@login_required
def quiz_coach_view(request, event_id):
    """Host control panel for the live quiz."""
    quiz = get_object_or_404(
        QuizEvent.objects.select_related("event", "current_round"),
        event_id=event_id,
    )
    # Only the quiz creator or a CrushCoach explicitly assigned to this
    # event can access the host view. Blanket is_staff and "any active
    # coach" bypasses removed so unrelated staff/coaches cannot control
    # the live quiz.
    if quiz.created_by_id != request.user.id:
        is_assigned_coach = CrushCoach.objects.filter(
            user=request.user,
            is_active=True,
            assigned_events=quiz.event_id,
        ).exists()
        # Staging rehearsal event only: any active coach may host.
        if not is_assigned_coach and not is_rehearsal_host(quiz, request.user):
            raise Http404

    rounds = quiz.rounds.prefetch_related("questions").order_by("sort_order")
    tables = QuizTable.objects.filter(quiz=quiz).order_by("table_number")
    is_quiz_night = quiz.event.uses_table_rotation

    # Build table members data for the overview panel
    round_number = quiz.get_round_number()
    table_members = _get_table_members_json(quiz, round_number)

    # Surface persistent capacity warnings (empty anchor tables, too few
    # rotators, spillover) so the coach can act on them mid-event
    # instead of relying on the one-shot Django messages flash from the
    # admin generate action.
    rotation_warnings = []
    unassigned_attendees = []
    if is_quiz_night:
        try:
            from crush_lu.services.quiz_rotation import (
                compute_rotation_warnings,
                get_unassigned_attendees,
            )

            rotation_warnings = compute_rotation_warnings(quiz)
            unassigned_attendees = get_unassigned_attendees(quiz)
        except Exception:
            import logging

            logging.getLogger(__name__).exception(
                "rotation warnings / unassigned lookup failed for quiz %s",
                quiz.id,
            )

    context = {
        "quiz": quiz,
        "event": quiz.event,
        "rounds": rounds,
        "tables": tables,
        "is_quiz_night": is_quiz_night,
        "is_scoreless": not quiz.event.uses_quiz_scoring,
        "table_members_json": json.dumps(table_members),
        # Seeds the overview poll's ``?round=``. Without it the poll starts at
        # round 0 and, 5 s after load, swaps the server-rendered current seating
        # for the first round's until the next rotate broadcast arrives.
        "round_number": round_number,
        "rotation_warnings": rotation_warnings,
        "unassigned_attendees": unassigned_attendees,
        "table_numbers": list(range(1, (quiz.num_tables or 0) + 1)),
        # Staging/local only: shows the rehearsal reset + add-guests buttons.
        "rehearsal_enabled": rehearsal_enabled(),
    }
    return TemplateResponse(request, "crush_lu/quiz_coach.html", context)


def quiz_table_display(request, event_id):
    """Full-screen projector view for quiz events. No auth required."""
    quiz = get_object_or_404(
        QuizEvent.objects.select_related("event"), event_id=event_id
    )

    pin_required = bool(quiz.display_token)
    # If PIN provided in query string, validate for initial page load
    display_token = quiz.display_token or ""
    req_token = request.GET.get("token", "")
    try:
        _token_ok = pin_required and secrets.compare_digest(
            str(req_token), str(display_token)
        )
    except (TypeError, UnicodeEncodeError):
        _token_ok = False
    if _token_ok:
        pin_required = False

    confirmed_count = EventRegistration.objects.filter(
        event_id=event_id, status__in=["confirmed", "attended"]
    ).count()

    # The waiting-screen QR is only a shortcut to the existing attendee route.
    # quiz_live_view remains responsible for login and attended-registration
    # checks, so the code grants no additional access.
    join_url = request.build_absolute_uri(
        reverse("crush_lu:quiz_live", args=[event_id])
    )
    join_qr_data_url = None
    try:
        from crush_lu.qr_utils import generate_qr_code_base64

        join_qr_data_url = generate_qr_code_base64(join_url, box_size=6, border=4)
    except Exception:
        # A missing/failed optional QR dependency must never take down the
        # projector. The template simply omits the join panel.
        logger.exception("Quiz join QR generation failed for event %s", event_id)

    context = {
        "quiz": quiz,
        "event": quiz.event,
        "num_tables": quiz.num_tables or 0,
        "confirmed_count": confirmed_count,
        "is_scoreless": not quiz.event.uses_quiz_scoring,
        "pin_required": pin_required,
        "join_url": join_url,
        "join_qr_data_url": join_qr_data_url,
    }
    return render(request, "crush_lu/quiz_display.html", context)


@csrf_exempt
@require_POST
@ratelimit_view([QuizPinRateThrottle])
def quiz_display_verify_pin(request, event_id):
    """Verify a 4-digit PIN for projector display access.

    Rate-limited per IP (5/min) so the short display_token can't be
    brute-forced. Legitimate retries when a coach mistypes still fit
    well under the limit.
    """
    try:
        quiz = QuizEvent.objects.get(event_id=event_id)
    except QuizEvent.DoesNotExist:
        return JsonResponse({"valid": False}, status=404)

    # No PIN configured — always valid
    if not quiz.display_token:
        return JsonResponse({"valid": True})

    try:
        data = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return JsonResponse({"valid": False})

    pin = str(data.get("pin", ""))
    # compare_digest raises TypeError on non-ASCII — normalize to str and
    # return False for any malformed input instead of 500ing (Codex P2).
    try:
        valid = secrets.compare_digest(str(pin), str(quiz.display_token))
    except (TypeError, UnicodeEncodeError):
        valid = False
    return JsonResponse({"valid": valid})


def quiz_table_display_data(request, event_id):
    """JSON endpoint for table assignments, polled by the display page."""
    from crush_lu.models.quiz import TableRoundScore

    try:
        quiz = QuizEvent.objects.select_related("current_round").get(event_id=event_id)
    except QuizEvent.DoesNotExist:
        return JsonResponse({"error": "Quiz not found"}, status=404)

    # Optional token check
    if quiz.display_token and request.GET.get("token") != quiz.display_token:
        return JsonResponse({"error": "Unauthorized"}, status=403)

    round_number = quiz.get_round_number()
    tables = _get_table_members_json(quiz, round_number)
    attended_count = EventRegistration.objects.filter(
        event_id=event_id, status="attended"
    ).count()
    confirmed_count = EventRegistration.objects.filter(
        event_id=event_id, status__in=["confirmed", "attended"]
    ).count()

    data = {
        "tables": tables,
        "attended_count": attended_count,
        "confirmed_count": confirmed_count,
        "quiz_status": quiz.status,
    }

    # Include current question and scoring state for polling-based display
    total_tables = QuizTable.objects.filter(quiz=quiz).count()
    data["total_tables"] = total_tables

    question = quiz.get_current_question()
    if question and quiz.is_active:
        # Reuse the WebSocket payload builder so the polling fallback carries the
        # same per-language keys (text_fr, choices_de, ...). This endpoint is not
        # under i18n_patterns, so the active language here is whatever
        # LocaleMiddleware guessed — the projector picks its own language client
        # side from those keys. include_answers stays False: the display must
        # never receive the answer key.
        from crush_lu.consumers import _build_question_data, _build_round_title_fields

        data["question"] = _build_question_data(question, include_answers=False)

        questions = quiz.current_round.questions.order_by("sort_order")
        data["question_index"] = quiz.current_question_index
        data["question_total"] = questions.count()
        data["is_bonus"] = quiz.current_round.is_bonus if quiz.current_round else False
        if quiz.current_round:
            data.update(_build_round_title_fields(quiz.current_round))
        else:
            data["round_title"] = ""
        data["time_per_question"] = (
            quiz.current_round.time_per_question if quiz.current_round else 30
        )

        # Scoring progress for current question
        scored_count = TableRoundScore.objects.filter(
            quiz=quiz, question=question
        ).count()
        data["scored_count"] = scored_count
        all_scored = scored_count >= total_tables and total_tables > 0

        # If all tables scored, include reveal results
        if all_scored:
            reveal = []
            for s in TableRoundScore.objects.filter(
                quiz=quiz, question=question
            ).select_related("table"):
                reveal.append(
                    {
                        "table_id": s.table_id,
                        "table_number": s.table.table_number,
                        "is_correct": s.is_correct,
                    }
                )
            reveal.sort(key=lambda x: x["table_number"])
            data["reveal_results"] = reveal
            # The hidden word of a ``{{word}}`` question, only once revealed.
            from crush_lu.services.quiz_blanks import revealed_segments_payload

            data.update(revealed_segments_payload(question))

    # Include leaderboard
    leaderboard_tables = []
    for table in QuizTable.objects.filter(quiz=quiz).order_by("table_number"):
        leaderboard_tables.append(
            {
                "table_number": table.table_number,
                "total_score": table.get_total_score(),
            }
        )
    leaderboard_tables.sort(key=lambda x: x["total_score"], reverse=True)
    data["leaderboard_tables"] = leaderboard_tables

    # Individual top scorers
    from crush_lu.models.quiz import IndividualScore
    from django.db.models import Sum

    top_individuals = (
        IndividualScore.objects.filter(quiz=quiz)
        .values("user_id")
        .annotate(total=Sum("points_earned"))
        .order_by("-total")[:10]
    )
    individual_scores = []
    focus_entries = []
    for entry in top_individuals:
        try:
            profile = CrushProfile.objects.get(user_id=entry["user_id"])
            name = profile.display_name or "Anonymous"
            photo_url = _photo_url(profile)
        except CrushProfile.DoesNotExist:
            name = "Anonymous"
            photo_url = None
        score = {
            "display_name": name,
            "total_score": entry["total"],
            "initials": _member_initials(name),
            "color": _member_color(name),
            "photo_url": photo_url,
        }
        individual_scores.append(score)
        focus_entries.append((score, entry["user_id"]))
    _add_photo_focus(focus_entries)
    data["leaderboard_individuals"] = individual_scores

    return JsonResponse(data)


def _can_view_quiz_photo(viewer, owner_id):
    """Whether ``viewer`` may load ``owner_id``'s quiz photo.

    Only the projector (quiz-display.js) renders these URLs, and it shows a
    photo only when the device is signed in as the people running the quiz.
    So: the owner, an active coach, or the quiz's creator / staff — the last
    two only for a member registered for one of those quizzes. Fellow
    players are refused; no player-facing surface renders these photos.
    """
    if viewer.pk == owner_id:
        return True
    if CrushCoach.objects.filter(user=viewer, is_active=True).exists():
        return True
    quizzes = QuizEvent.objects.filter(
        event__eventregistration__user_id=owner_id,
        event__eventregistration__status__in=["confirmed", "attended"],
    )
    if viewer.is_staff or viewer.is_superuser:
        return quizzes.exists()
    return quizzes.filter(created_by=viewer).exists()


@login_required
def quiz_display_photo(request, user_id):
    """Serve photo_1 for quiz display.

    Only serves photos for users who have an approved CrushProfile, and only
    to viewers ``_can_view_quiz_photo`` admits.
    Returns a cache-friendly response suitable for projector displays.
    """
    profile = get_object_or_404(CrushProfile, user_id=user_id)

    if not profile.is_approved:
        raise Http404("Profile not approved")

    # Moderation is decided by photo_for_viewer below: a refused replacement
    # still projects the earlier approved photo, a moderated photo without
    # one projects nothing.
    if not _can_view_quiz_photo(request.user, profile.user_id):
        logger.warning(
            "quiz_display_photo denied: viewer=%s owner=%s",
            request.user.pk,
            profile.user_id,
        )
        raise PermissionDenied("You don't have permission to view this photo")

    from .services.photo_publication import photo_for_viewer

    # Projected to the room, whoever operates the display: the public
    # (coach-approved) photo whenever there is one, so a replacement waiting
    # for review never reaches the room. Only without one does the owner
    # still get their own upload.
    photo = photo_for_viewer(None, profile, "photo_1") or (
        photo_for_viewer(request.user, profile, "photo_1")
        if request.user.pk == profile.user_id
        else None
    )
    if not photo:
        raise Http404("No photo")

    # Azure Blob Storage: redirect with SAS token
    if hasattr(settings, "AZURE_ACCOUNT_NAME") and settings.AZURE_ACCOUNT_NAME:
        from crush_lu.storage import CrushProfilePhotoStorage
        from django.shortcuts import redirect

        storage = CrushProfilePhotoStorage()
        secure_url = storage.url(photo.name, expire=1800)
        response = redirect(secure_url)
        response["Cache-Control"] = "private, max-age=1800"
        return response

    # Local filesystem
    photo_path = photo.path
    if not os.path.exists(photo_path):
        raise Http404("Photo file not found")

    with open(photo_path, "rb") as f:
        content_type = "image/jpeg"
        if photo_path.lower().endswith(".png"):
            content_type = "image/png"
        elif photo_path.lower().endswith(".webp"):
            content_type = "image/webp"
        response = HttpResponse(f.read(), content_type=content_type)
        response["Content-Disposition"] = "inline"
        response["Cache-Control"] = "private, max-age=1800"
        return response
