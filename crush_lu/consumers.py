import asyncio
import logging

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.db.models import Sum
from django.utils import timezone

from crush_lu.models.quiz import parse_choices as _parse_choices
from crush_lu.services.quiz_blanks import mask_blanks, revealed_segments_payload

logger = logging.getLogger(__name__)

_QUIZ_LANGUAGES = ("en", "de", "fr")


def _build_question_data(question, include_answers=False):
    """Build multilingual question data dict for WebSocket broadcast.

    Includes ``text_<lang>`` and ``choices_<lang>`` for each configured language
    so the JS client can pick the correct translation at display time.
    The default ``text`` and ``choices`` fields use the current active language
    (fallback for backwards compatibility).
    """
    q_data = {
        "id": question.id,
        # ``{{word}}`` markers are masked here, for every viewer: this payload
        # is broadcast to the whole group (the host's extra answer keys are
        # stripped per connection), so the word must never be in it. The word
        # comes back only with the all-tables-scored reveal.
        "text": mask_blanks(question.text),
        "question_type": question.question_type,
        "points": question.points,
        # Media stimulus (image/video/audio) is language-neutral and safe for
        # all viewers — it is NOT stripped for non-hosts (only the answer keys
        # choices_with_answers* / correct_answer* are). See quiz_question handler.
        "media": question.get_media_payload(),
    }

    # Add per-language text
    for lang in _QUIZ_LANGUAGES:
        val = getattr(question, f"text_{lang}", None)
        if val:
            q_data[f"text_{lang}"] = mask_blanks(val)

    if question.question_type in ("multiple_choice", "true_false"):
        # Default choices (active language)
        choices = _parse_choices(question.choices)
        q_data["choices"] = [
            {"text": c["text"]} for c in choices if isinstance(c, dict)
        ]
        if include_answers:
            q_data["choices_with_answers"] = choices

        # Per-language choices
        for lang in _QUIZ_LANGUAGES:
            lang_choices = getattr(question, f"choices_{lang}", None)
            if lang_choices:
                parsed = _parse_choices(lang_choices)
                q_data[f"choices_{lang}"] = [
                    {"text": c["text"]} for c in parsed if isinstance(c, dict)
                ]
                if include_answers:
                    q_data[f"choices_with_answers_{lang}"] = parsed

    elif question.question_type == "open_ended":
        if include_answers:
            q_data["correct_answer"] = question.correct_answer
            for lang in _QUIZ_LANGUAGES:
                val = getattr(question, f"correct_answer_{lang}", None)
                if val:
                    q_data[f"correct_answer_{lang}"] = val

    return q_data


def _build_round_data(round_obj):
    """Build multilingual round data dict for WebSocket broadcast."""
    data = {
        "id": round_obj.id,
        "title": round_obj.title,
        "time_per_question": round_obj.time_per_question,
        "is_bonus": round_obj.is_bonus,
    }
    for lang in _QUIZ_LANGUAGES:
        val = getattr(round_obj, f"title_{lang}", None)
        if val:
            data[f"title_{lang}"] = val
    return data


def _build_round_title_fields(round_obj):
    """Build the flat ``round_title`` / ``round_title_<lang>`` keys.

    Payloads that carry a round title inline rather than a nested
    ``current_round`` object (the rotate broadcast, the display polling API)
    use this so the client can localize them the same way. Without the
    per-language keys those clients fall back to whichever single language
    the server happened to render.
    """
    fields = {"round_title": round_obj.title}
    for lang in _QUIZ_LANGUAGES:
        val = getattr(round_obj, f"title_{lang}", None)
        if val:
            fields[f"round_title_{lang}"] = val
    return fields


class BaseCrushWebsocketConsumer(AsyncJsonWebsocketConsumer):
    """Base WebSocket consumer with defensive channel group join/discard."""

    GROUP_OP_TIMEOUT_SECONDS: float = 2.0

    async def _safe_group_discard(
        self, group_name: str | None, timeout: float = GROUP_OP_TIMEOUT_SECONDS
    ) -> None:
        """Discard single group membership safely without crashing disconnect on Redis hiccup."""
        if not group_name or not getattr(self, "channel_layer", None):
            return
        try:
            await asyncio.wait_for(
                self.channel_layer.group_discard(group_name, self.channel_name),
                timeout=timeout,
            )
        except Exception as exc:
            logger.warning(
                "Failed to discard group %s for channel %s during teardown: %s",
                group_name,
                getattr(self, "channel_name", "unknown"),
                exc,
            )

    async def _safe_group_discards(
        self, *group_names: str | None, timeout: float = GROUP_OP_TIMEOUT_SECONDS
    ) -> None:
        """Concurrently discard multiple groups bounded by a single timeout window.

        Running discards concurrently ensures all active groups are attempted even if one
        fails or times out, while capping total teardown latency to a single timeout window (~2s)
        so ASGI server shutdown thresholds are never exceeded.
        """
        valid_groups = [g for g in group_names if g]
        if not valid_groups or not getattr(self, "channel_layer", None):
            return
        await asyncio.gather(
            *(
                self._safe_group_discard(group, timeout=timeout)
                for group in valid_groups
            ),
            return_exceptions=True,
        )

    async def _safe_group_add(
        self, group_name: str | None, timeout: float = GROUP_OP_TIMEOUT_SECONDS
    ) -> bool:
        """Join a single channel group; return False (never raise) on a Redis hiccup.

        Used during connect() so a dropped/reset Redis connection produces a
        clean reject-and-reconnect instead of an unhandled exception that
        Channels surfaces to the ASGI server as a 500 (prod incident: a
        connection reset mid group_add crashed CheckinConsumer.connect,
        logged as "Exception in ASGI application" / "connection rejected
        (500 Internal Server Error)"). The client's WS reconnect loop already
        backs off and retries on any close, so failing closed here is safe.
        """
        if not group_name or not getattr(self, "channel_layer", None):
            return False
        try:
            await asyncio.wait_for(
                self.channel_layer.group_add(group_name, self.channel_name),
                timeout=timeout,
            )
            return True
        except Exception as exc:
            logger.warning(
                "Failed to add group %s for channel %s during connect: %s",
                group_name,
                getattr(self, "channel_name", "unknown"),
                exc,
            )
            return False

    async def _safe_group_adds(
        self, *group_names: str | None, timeout: float = GROUP_OP_TIMEOUT_SECONDS
    ) -> bool:
        """Join every listed group, or none.

        Groups are joined sequentially (not concurrently, unlike the discard
        helper) so a failure can stop early instead of racing more doomed
        calls on an already-broken connection. If a later group fails,
        whatever this call already joined is unwound via
        ``_safe_group_discards`` — a socket must never end up subscribed to
        only some of its groups, since that would silently drop a subset of
        its broadcasts instead of visibly failing to connect.

        Returns True (vacuously) when there are no groups to join, so
        callers can uniformly gate ``accept()`` on the result.
        """
        valid_groups = [g for g in group_names if g]
        if not valid_groups or not getattr(self, "channel_layer", None):
            return True
        joined: list[str] = []
        for group in valid_groups:
            if await self._safe_group_add(group, timeout=timeout):
                joined.append(group)
            else:
                await self._safe_group_discards(*joined, timeout=timeout)
                return False
        return True


class QuizConsumer(BaseCrushWebsocketConsumer):
    """WebSocket consumer for live quiz during Crush.lu events."""

    async def connect(self):
        # AUTH-01: Reject unauthenticated connections before accepting
        user = self.scope.get("user")
        self.is_display = False

        if not user or not user.is_authenticated:
            # Check for display token auth (projector display page)
            query_string = self.scope.get("query_string", b"").decode()
            params = dict(p.split("=", 1) for p in query_string.split("&") if "=" in p)
            display_token = params.get("display_token", "")
            is_display_request = params.get("display", "") == "true"
            quiz_id = self.scope["url_route"]["kwargs"]["quiz_id"]

            # Allow display connection if: valid token provided, OR display
            # mode requested and quiz has no token set (open access)
            display_auth = False
            if display_token:
                display_auth = await self._verify_display_token(quiz_id, display_token)
            elif is_display_request:
                display_auth = await self._quiz_has_no_display_token(quiz_id)

            if display_auth:
                self.is_display = True
                self.quiz_id = quiz_id
                self.quiz_group = f"quiz_{quiz_id}"
                self.display_group = f"quiz_{quiz_id}_display"
                self.table_group = None

                if not await self._safe_group_adds(self.quiz_group, self.display_group):
                    await self.close()
                    return
                await self.accept()

                try:
                    self._total_tables = await self._get_total_tables()
                except Exception:
                    self._total_tables = 0

                # Send initial state (without answer data)
                try:
                    state = await self.get_quiz_state()
                except Exception:
                    state = None
                if state:
                    if state.get("status") in ("active", "paused", "finished"):
                        try:
                            state["leaderboard"] = await self.get_leaderboard()
                        except Exception:
                            pass
                    q = state.get("question")
                    if q and isinstance(q, dict):
                        state["question"] = {
                            k: v
                            for k, v in q.items()
                            if not k.startswith("choices_with_answers")
                            and not k.startswith("correct_answer")
                        }
                    try:
                        state.update(await self.get_answer_state())
                    except Exception:
                        logger.exception(
                            "Failed to get answer state for quiz %s", self.quiz_id
                        )
                    # Enrich with table roster data (display-only)
                    try:
                        table_data = await self.get_table_display_data()
                        if table_data:
                            state.update(table_data)
                    except Exception:
                        logger.exception(
                            "Failed to get table display data for quiz %s",
                            self.quiz_id,
                        )
                    await self.send_json({"type": "quiz.state", "data": state})
                return

            await self.close()
            return

        self.quiz_id = self.scope["url_route"]["kwargs"]["quiz_id"]
        self.quiz_group = f"quiz_{self.quiz_id}"
        self.table_group = None

        # AUTHZ (finding H3): subscription is scoped to participation — the
        # host (or an event-assigned coach), a staff viewer, or a member with
        # a confirmed/attended registration for the quiz's event. Previously
        # any authenticated user could join any quiz's live feed (roster,
        # standings) because quiz_id is a sequential int. Staff are included
        # to match quiz_live_view's is_staff allowance (crush_lu/views_quiz.py)
        # so the staff live page keeps receiving updates; answer data stays
        # stripped for non-hosts, so staff get a read-only feed.
        if (
            not await self.is_host(user)
            and not await self._is_staff_viewer(user)
            and not await self._has_event_registration(user)
        ):
            logger.info(
                "Quiz WS connect rejected: user %s has no host/staff/"
                "registration rights for quiz %s",
                user.id,
                self.quiz_id,
            )
            await self.close()
            return

        # A group for whoever is running the room. The host panel's table
        # overview has to refresh on a door action, and none of the existing
        # groups can carry that: `quiz_<id>_table_<pk>` reaches the players at
        # one table, `quiz_<id>_display` reaches the projector, and
        # `quiz_<id>` reaches *everyone* — including every player, whose
        # `quiz.table_update` branch refetches their own assignment. Sending a
        # seat change there would have the whole room refetch on every door
        # scan, and would reach the projector twice, since a display
        # connection joins `quiz_<id>` as well as `quiz_<id>_display`.
        #
        # `is_host` is cached per connection (it was just called above), so
        # this costs no extra query. It covers the quiz creator and coaches
        # explicitly assigned to the event — the two who can open the panel.
        self.host_group = None
        if await self.is_host(user):
            self.host_group = f"quiz_{self.quiz_id}_host"

        # Resolve the table-specific group before joining anything below, so
        # a failed lookup can't leave connect() half-subscribed.
        if user.is_authenticated:
            try:
                table_id = await self.get_user_table_id(user.id)
            except Exception:
                logger.exception(
                    "Failed to get table_id for user %s in quiz %s",
                    user.id,
                    self.quiz_id,
                )
                table_id = None
            if table_id:
                self.table_group = f"quiz_{self.quiz_id}_table_{table_id}"

        # Join the quiz group plus whichever of host_group/table_group apply,
        # all-or-nothing: a Redis hiccup here must not leave the socket
        # subscribed to only some of its groups (it would silently miss a
        # subset of broadcasts instead of visibly failing to connect).
        if not await self._safe_group_adds(
            self.quiz_group, self.host_group, self.table_group
        ):
            await self.close()
            return

        await self.accept()

        # Cache total tables count (doesn't change during a quiz)
        try:
            self._total_tables = await self._get_total_tables()
        except Exception:
            logger.exception("Failed to get total tables for quiz %s", self.quiz_id)
            self._total_tables = 0

        # Send current quiz state on connect
        try:
            state = await self.get_quiz_state()
        except Exception:
            logger.exception("Failed to get quiz state for quiz %s", self.quiz_id)
            state = None
        if state:
            # Include leaderboard so attendees/coaches always see current standings
            if state.get("status") in ("active", "paused", "finished"):
                try:
                    state["leaderboard"] = await self.get_leaderboard()
                except Exception:
                    logger.exception(
                        "Failed to get leaderboard for quiz %s",
                        self.quiz_id,
                    )
            try:
                state.update(
                    await self.get_answer_state(user.id, host=await self.is_host(user))
                )
            except Exception:
                logger.exception("Failed to get answer state for quiz %s", self.quiz_id)
            # CLIENT-02: Strip answer data from quiz state for non-host users
            if not await self.is_host(user):
                q = state.get("question")
                if q and isinstance(q, dict):
                    state["question"] = {
                        k: v
                        for k, v in q.items()
                        if not k.startswith("choices_with_answers")
                        and not k.startswith("correct_answer")
                    }
            await self.send_json({"type": "quiz.state", "data": state})

        # Send the user's current-round table assignment so a client
        # that reconnects after a rotate sees the correct table
        # immediately. Without this, the participant is stuck on the
        # last assignment they received until they manually refresh or
        # poll /api/quiz/<id>/my-assignment/.
        if user and user.is_authenticated and not self.is_display:
            try:
                assignment = await self.get_user_assignment_for_current_round(user.id)
            except Exception:
                logger.exception(
                    "Failed to fetch my_assignment for user %s on quiz %s",
                    user.id,
                    self.quiz_id,
                )
                assignment = None
            if assignment:
                await self.send_json({"type": "quiz.my_assignment", "data": assignment})

    async def disconnect(self, close_code):
        await self._safe_group_discards(
            getattr(self, "quiz_group", None),
            getattr(self, "display_group", None),
            getattr(self, "table_group", None),
            getattr(self, "host_group", None),
        )

    async def receive_json(self, content):
        # Display connections are read-only (projector view)
        if self.is_display:
            return

        action = content.get("action")
        user = self.scope.get("user")

        # Host-only actions
        host_actions = {
            "start_quiz",
            "resume_quiz",
            "next_question",
            "set_round",
            "pause_quiz",
            "end_quiz",
            "score_table",
            "hold_score",
            "cancel_hold",
            "rotate",
            "show_leaderboard",
            "dissolve_table",
            "reset_quiz",
            "reopen_quiz",
            "show_answers",
            "hide_answers",
        }

        if action in host_actions:
            if not await self.is_host(user):
                await self.send_error(
                    "Not authorized. Only the host can perform this action."
                )
                return

        if action == "start_quiz":
            await self.handle_start_quiz()

        elif action == "resume_quiz":
            await self.handle_resume_quiz()

        elif action == "next_question":
            await self.handle_next_question()

        elif action == "set_round":
            await self.handle_set_round(content)

        elif action == "pause_quiz":
            await self.handle_pause_quiz()

        elif action == "end_quiz":
            await self.handle_end_quiz()

        elif action == "table_answer":
            # Legacy: individual answer submission (non-quiz-night events)
            if not user or not user.is_authenticated:
                await self.send_error("You must be logged in to submit answers.")
                return
            is_quiz_night = await self.is_quiz_night_event()
            if is_quiz_night:
                await self.send_error(
                    "Individual answers are not used in quiz night events."
                )
                return
            await self.handle_table_answer(user, content)

        elif action == "score_table":
            await self.handle_score_table(content)

        elif action == "hold_score":
            await self.handle_score_hold(content, active=True)

        elif action == "cancel_hold":
            await self.handle_score_hold(content, active=False)

        elif action == "rotate":
            await self.handle_rotate()

        elif action == "show_leaderboard":
            await self.handle_leaderboard()

        elif action == "dissolve_table":
            await self.handle_dissolve_table(content)

        elif action == "reset_quiz":
            await self.handle_reset_quiz(content)

        elif action == "reopen_quiz":
            await self.handle_reopen_quiz()

        elif action == "submit_table_answer":
            if not user or not user.is_authenticated:
                await self.send_error("You must be logged in to submit answers.")
                return
            await self.handle_submit_table_answer(user, content)

        elif action == "show_answers":
            await self.handle_answers_shown(True)

        elif action == "hide_answers":
            await self.handle_answers_shown(False)

    async def send_error(self, message):
        """Send an error message back to the client."""
        await self.send_json({"type": "quiz.error", "data": {"message": message}})

    # --- Host actions ---

    async def handle_start_quiz(self):
        """Start quiz: auto-select first round and send first question."""
        result = await self.start_quiz_from_first_round()
        if result is None:
            await self.send_error("No rounds available to start.")
            return
        if result.get("error"):
            await self.send_error(result["error"])
            return
        # Enrich with table count for scoring grid initialization
        result["round_info"]["total_tables"] = self._total_tables
        if result["question_data"]:
            result["question_data"]["total_tables"] = self._total_tables
            result["question_data"]["scored_count"] = 0
            result["question_data"]["scored_tables"] = {}
        # Broadcast round info, then the first question
        await self.channel_layer.group_send(
            self.quiz_group,
            {"type": "quiz.status", "data": result["round_info"]},
        )
        if result["question_data"]:
            await self.channel_layer.group_send(
                self.quiz_group,
                {"type": "quiz.question", "data": result["question_data"]},
            )
        # Rotation warnings go to the host's own socket only; players never see
        # who blocked whom (or that a block exists).
        # One message: the host UI keeps only the last error it is shown.
        if result.get("host_warnings"):
            await self.send_error(" ".join(result["host_warnings"]))

    async def handle_resume_quiz(self):
        """Resume a paused quiz without resetting progress."""
        result = await self.set_quiz_status("active")
        if not result:
            return
        if result.get("error"):
            await self.send_error(result["error"])
            return
        # A block created while the quiz was paused still applies to the
        # current and upcoming rounds. Host socket only, never broadcast.
        block_warnings = await self.get_block_warnings()
        if block_warnings:
            await self.send_error(" ".join(block_warnings))
        # Re-send current question state so all clients sync up
        state = await self.get_quiz_state()
        if state:
            # Include leaderboard for reconnecting clients
            try:
                state["leaderboard"] = await self.get_leaderboard()
            except Exception:
                pass
            await self.channel_layer.group_send(
                self.quiz_group,
                {"type": "quiz.status", "data": result},
            )
            # If there's an active question, re-broadcast it
            if state.get("question"):
                q_data = state["question"]
                q_data["time"] = state.get("time", 30)
                q_data["index"] = state.get("index", 0)
                q_data["total"] = state.get("total", 0)
                q_data["is_bonus"] = state.get("is_bonus", False)
                q_data["time_remaining"] = state.get("time_remaining")
                q_data["total_tables"] = state.get("total_tables", 0)
                q_data["scored_count"] = state.get("scored_count", 0)
                q_data["scored_tables"] = state.get("scored_tables", {})
                # Between two rounds, players stay on the break screen.
                q_data["round_complete"] = state.get("round_complete", False)
                await self.channel_layer.group_send(
                    self.quiz_group,
                    {"type": "quiz.question", "data": q_data},
                )

    async def handle_next_question(self):
        # Status and all-tables-scored checks run inside advance_question's row
        # lock. A refusal goes to the host's own socket and broadcasts nothing.
        outcome = await self.advance_question()
        if outcome is None:
            return
        if outcome.get("error"):
            await self.send_error(outcome["error"])
            return

        question_data = outcome.get("question")
        if question_data:
            # Enrich with table count for scoring grid reset
            question_data["total_tables"] = self._total_tables
            question_data["scored_count"] = 0
            question_data["scored_tables"] = {}
            await self.channel_layer.group_send(
                self.quiz_group,
                {"type": "quiz.question", "data": question_data},
            )
        else:
            # Round complete — check if this was the last round
            next_exists = await self.has_next_round()
            if not next_exists:
                # Last round done — auto-finish the quiz
                result = await self.set_quiz_status("finished")
                if result and not result.get("error"):
                    leaderboard = await self.get_leaderboard()
                    result["leaderboard"] = leaderboard
                    await self.channel_layer.group_send(
                        self.quiz_group,
                        {"type": "quiz.status", "data": result},
                    )
                elif result:
                    # Lost a race (another host socket already finished or
                    # paused it): tell this host, broadcast nothing.
                    await self.send_error(result["error"])
            else:
                await self.channel_layer.group_send(
                    self.quiz_group,
                    {"type": "quiz.status", "data": {"status": "round_complete"}},
                )

    async def handle_set_round(self, content):
        """Host selects a round to play — sets current_round and resets question index."""
        round_id = content.get("round_id")
        if round_id is None or not isinstance(round_id, int):
            return

        result = await self.set_current_round(round_id)
        if result and result.get("error"):
            await self.send_error(result["error"])
            return
        if result:
            await self.channel_layer.group_send(
                self.quiz_group,
                {"type": "quiz.status", "data": result},
            )

    async def handle_pause_quiz(self):
        result = await self.set_quiz_status("paused")
        if not result:
            return
        if result.get("error"):
            await self.send_error(result["error"])
            return
        await self.channel_layer.group_send(
            self.quiz_group,
            {"type": "quiz.status", "data": result},
        )

    async def handle_end_quiz(self):
        result = await self.set_quiz_status("finished")
        if not result:
            return
        if result.get("error"):
            await self.send_error(result["error"])
            return
        # Include final leaderboard so attendees see results on the finished screen
        leaderboard = await self.get_leaderboard()
        result["leaderboard"] = leaderboard
        await self.channel_layer.group_send(
            self.quiz_group,
            {"type": "quiz.status", "data": result},
        )

    async def handle_score_table(self, content):
        """Host marks a table correct/incorrect for a question."""
        table_id = content.get("table_id")
        question_id = content.get("question_id")
        is_correct = bool(content.get("is_correct", False))

        if table_id is None or question_id is None:
            return
        # INPUT-03: Validate ID types
        if not isinstance(table_id, int) or not isinstance(question_id, int):
            return

        result = await self.score_table_for_question(table_id, question_id, is_correct)
        if result is None:
            return

        # Already scored — silently ignore re-scores
        if result.get("already_scored"):
            return

        # Broadcast table scored event (no correctness info — deferred until all scored)
        await self.channel_layer.group_send(
            self.quiz_group,
            {
                "type": "quiz.table_scored",
                "data": {
                    "table_id": table_id,
                    "table_number": result["table_number"],
                    "question_id": question_id,
                    "scored_count": result["scored_count"],
                    "total_tables": result["total_tables"],
                },
            },
        )

        # When all tables scored, reveal results to everyone
        if result.get("all_scored"):
            await self.channel_layer.group_send(
                self.quiz_group,
                {
                    "type": "quiz.reveal_scores",
                    "data": {
                        "question_id": question_id,
                        "results": result["reveal_results"],
                        **result.get("revealed_segments", {}),
                    },
                },
            )

            # Auto-broadcast updated leaderboard
            leaderboard = await self.get_leaderboard()
            await self.channel_layer.group_send(
                self.quiz_group,
                {"type": "quiz.leaderboard", "data": leaderboard},
            )

    async def handle_score_hold(self, content, active):
        """Tell the other host screens that a last score is being held.

        The host who scores the last table waits a few seconds before the
        reveal, with an Undo. That wait lives in their browser, so the other
        hosts would see nothing, and could score the same table meanwhile.
        This relays the hold (or its Undo) to the host group only. Nothing is
        stored and nothing is scored here.
        """
        table_id = content.get("table_id")
        question_id = content.get("question_id")
        if not isinstance(table_id, int) or not isinstance(question_id, int):
            return
        if isinstance(table_id, bool) or isinstance(question_id, bool):
            return
        host_group = getattr(self, "host_group", None)
        if not host_group:
            return
        data = {"table_id": table_id, "question_id": question_id, "active": active}
        if active:
            seconds = content.get("seconds")
            if not isinstance(seconds, int) or isinstance(seconds, bool):
                seconds = 3
            data["seconds"] = max(1, min(seconds, 10))
            data["is_correct"] = bool(content.get("is_correct", False))
        await self.channel_layer.group_send(
            host_group,
            {"type": "quiz.score_hold", "data": data, "sender": self.channel_name},
        )

    async def handle_rotate(self):
        # Server-side defense-in-depth: even though the UI only exposes
        # the rotate button after round_complete, a host with stale JS
        # state or an extra tab can still fire the action. Reject the
        # rotate unless (a) every question in the current round has been
        # shown and (b) every table has been scored on the last shown
        # question. Without this guard, rotating mid-round would skip
        # unasked questions and orphan any partial scoring.
        guard = await self.check_can_rotate()
        if guard.get("error"):
            await self.send_error(guard["error"])
            return

        rotation_data = await self.advance_round_and_rotate()
        # A rebuild that could not produce seating for the new round comes
        # back as an error, and it has to reach the host the way the guard
        # above does. Falling through to the broadcast below sent the error
        # dict itself as `quiz.rotate`: every screen in the room switched to
        # the rotate splash and refetched an assignment that had not moved,
        # while the one person who could act on it — the host — was told
        # nothing. A room that visibly rotates but seats nobody anywhere new
        # is exactly how a broken schedule reads as "the rotators stay put".
        if rotation_data.get("error"):
            await self.send_error(rotation_data["error"])
            return

        # A block created mid-quiz (or a schedule the advance just self-healed)
        # can put a pair at one table from the round now starting. Warn the
        # host's own socket AFTER the advance, so the self-heal is covered, and
        # BEFORE the broadcast. Warn-only: the room still moves.
        for warning in await self.get_block_warnings():
            await self.send_error(warning)

        if rotation_data.get("finished"):
            # No more rounds — broadcast finished status with leaderboard
            leaderboard = await self.get_leaderboard()
            rotation_data["leaderboard"] = leaderboard
            await self.channel_layer.group_send(
                self.quiz_group,
                {"type": "quiz.status", "data": rotation_data},
            )
        else:
            await self.channel_layer.group_send(
                self.quiz_group,
                {"type": "quiz.rotate", "data": rotation_data},
            )

    async def handle_leaderboard(self):
        leaderboard = await self.get_leaderboard()
        leaderboard["spotlight"] = True
        await self.channel_layer.group_send(
            self.quiz_group,
            {"type": "quiz.leaderboard", "data": leaderboard},
        )

    async def handle_reset_quiz(self, content):
        """Bring a finished/paused quiz back to draft so the host can
        re-run a test session or recover from an early end. Optionally
        clears scoring state when ``clear_scores=True``."""
        clear_scores = bool(content.get("clear_scores", False))
        result = await self.reset_quiz_to_draft(clear_scores=clear_scores)
        if result is None:
            return
        if result.get("error"):
            await self.send_error(result["error"])
            return
        await self.channel_layer.group_send(
            self.quiz_group,
            {"type": "quiz.status", "data": result},
        )

    async def handle_reopen_quiz(self):
        """Bring a finished quiz back to paused, keeping scores and position."""
        result = await self.reopen_quiz()
        if result is None:
            return
        if result.get("error"):
            await self.send_error(result["error"])
            return
        await self.channel_layer.group_send(
            self.quiz_group,
            {"type": "quiz.status", "data": result},
        )

    async def handle_dissolve_table(self, content):
        """Host removes the highest-numbered table when no-shows have
        left it empty. See ``services.quiz_rotation.dissolve_table`` for
        the guards and side effects."""
        table_number = content.get("table_number")
        if not isinstance(table_number, int):
            await self.send_error("Invalid table number.")
            return

        result = await self.dissolve_table_for_quiz(table_number)
        if result is None:
            return
        if result.get("error"):
            await self.send_error(result["error"])
            return

        # Refresh the cached total_tables count for the scoring grid.
        self._total_tables = result["num_tables"]

        await self.channel_layer.group_send(
            self.quiz_group,
            {
                "type": "quiz.table_dissolved",
                "data": {
                    "table_number": table_number,
                    "num_tables": result["num_tables"],
                    "table_deleted": result["table_deleted"],
                },
            },
        )

    # --- Legacy attendee actions ---

    async def handle_table_answer(self, user, content):
        question_id = content.get("question_id")
        answer = content.get("answer")
        if question_id is None or answer is None:
            return
        # INPUT-02: Validate answer type and length
        if not isinstance(answer, str) or len(answer) > 1000:
            await self.send_error("Invalid answer format.")
            return
        # INPUT-03: Validate question_id type
        if not isinstance(question_id, int):
            return

        result = await self.score_answer(user.id, question_id, answer)
        if result is None:
            return

        if result.get("already_answered"):
            await self.send_error("You have already answered this question.")
            return

        await self.send_json({"type": "quiz.answer_result", "data": result})

        if self.table_group:
            table_score = await self.get_table_score_for_user(user.id)
            await self.channel_layer.group_send(
                self.table_group,
                {"type": "quiz.table_score", "data": table_score},
            )

    # --- Scoreless evenings: shared table answers ---

    async def handle_submit_table_answer(self, user, content):
        question_id = content.get("question_id")
        text = content.get("text")
        if not isinstance(question_id, int) or not isinstance(text, str):
            await self.send_error("Invalid answer.")
            return
        result = await self.save_table_answer(user.id, question_id, text)
        if "error" in result:
            await self.send_error(result["error"])
            return

        data = {
            "question_id": result["question_id"],
            "table_id": result["table_id"],
            "table_number": result["table_number"],
            "text": result["text"],
        }
        # Before the reveal an answer reaches the hosts and the table that
        # wrote it, never the other tables or the projector.
        await self.channel_layer.group_send(
            f"quiz_{self.quiz_id}_host", {"type": "quiz.table_answer", "data": data}
        )
        table_group = f"quiz_{self.quiz_id}_table_{result['table_id']}"
        await self.channel_layer.group_send(
            table_group, {"type": "quiz.table_answer", "data": data}
        )
        if self.table_group != table_group:
            # Seated after this socket connected: confirm to the writer anyway.
            await self.send_json({"type": "quiz.table_answer", "data": data})
        # Already on the screen: refresh it so a late edit shows up too.
        if result["shown"]:
            shown = await self.set_answers_visibility(True)
            if "error" not in shown:
                await self.channel_layer.group_send(
                    self.quiz_group, {"type": "quiz.answers_shown", "data": shown}
                )

    async def handle_answers_shown(self, show):
        result = await self.set_answers_visibility(show)
        if "error" in result:
            await self.send_error(result["error"])
            return
        await self.channel_layer.group_send(
            self.quiz_group, {"type": "quiz.answers_shown", "data": result}
        )

    # --- Group message handlers ---

    async def quiz_table_answer(self, event):
        await self.send_json({"type": "quiz.table_answer", "data": event["data"]})

    async def quiz_answers_shown(self, event):
        await self.send_json({"type": "quiz.answers_shown", "data": event["data"]})

    async def quiz_question(self, event):
        """Send question to client — strip correct answers for non-host users.

        CLIENT-02: The broadcast includes ``choices_with_answers`` and
        ``correct_answer_*`` so the host can display the reference answer.
        Attendees and display connections must NOT see this data.
        """
        data = event["data"]
        user = self.scope.get("user")
        if self.is_display or not await self.is_host(user):
            # Build a sanitized copy without answer keys
            data = {
                k: v
                for k, v in data.items()
                if not k.startswith("choices_with_answers")
                and not k.startswith("correct_answer")
            }
        await self.send_json({"type": "quiz.question", "data": data})

    async def quiz_rotate(self, event):
        data = event["data"]
        # Update table group membership based on rotation assignments
        user = self.scope.get("user")
        if user and user.is_authenticated and data.get("assignments"):
            user_key = str(user.id)
            assignment = data["assignments"].get(user_key)
            if assignment and assignment.get("table_id"):
                new_table_id = assignment["table_id"]
                new_group = f"quiz_{self.quiz_id}_table_{new_table_id}"
                if new_group != self.table_group:
                    if self.table_group:
                        # Deliberately call channel_layer.group_discard directly rather than
                        # _safe_group_discard: during active rotation, leaving the old table
                        # MUST succeed before joining the new one; failing loud prevents
                        # a split-brain state where the member remains subscribed to both tables.
                        await self.channel_layer.group_discard(
                            self.table_group, self.channel_name
                        )
                    self.table_group = new_group
                    await self.channel_layer.group_add(
                        self.table_group, self.channel_name
                    )
            elif assignment:
                logger.warning(
                    "Rotation assignment for user %s missing table_id in quiz %s",
                    user.id,
                    self.quiz_id,
                )
        await self.send_json({"type": "quiz.rotate", "data": data})

    async def quiz_leaderboard(self, event):
        await self.send_json({"type": "quiz.leaderboard", "data": event["data"]})

    async def quiz_status(self, event):
        await self.send_json({"type": "quiz.status", "data": event["data"]})

    async def quiz_table_score(self, event):
        await self.send_json({"type": "quiz.table_score", "data": event["data"]})

    async def quiz_table_scored(self, event):
        await self.send_json({"type": "quiz.table_scored", "data": event["data"]})

    async def quiz_score_hold(self, event):
        # The host who holds the score already shows it.
        if event.get("sender") == self.channel_name:
            return
        await self.send_json({"type": "quiz.score_hold", "data": event["data"]})

    async def quiz_reveal_scores(self, event):
        await self.send_json({"type": "quiz.reveal_scores", "data": event["data"]})

    async def quiz_answer_result(self, event):
        await self.send_json({"type": "quiz.answer_result", "data": event["data"]})

    async def quiz_error(self, event):
        await self.send_json({"type": "quiz.error", "data": event["data"]})

    async def quiz_table_update(self, event):
        # Authorisation is otherwise decided once, at connect. An undone
        # promotion puts a walk-up back on the `waitlist`, which a fresh
        # connection refuses — but theirs was already accepted, so it would go
        # on receiving questions and standings for an event they are no longer
        # attending. This is the one broadcast that reaches them (they keep
        # their table group until they reconnect), so it is where the re-check
        # belongs. Only the named user pays for it; everyone else at the table
        # falls straight through.
        affected_user_id = event.get("affected_user_id")
        user = self.scope.get("user")
        revoke = False
        if (
            affected_user_id
            and not self.is_display
            and getattr(user, "is_authenticated", False)
            and user.id == affected_user_id
        ):
            revoke = not (
                await self.is_host(user)
                or await self._is_staff_viewer(user)
                or await self._has_event_registration(user)
            )

        # Send *before* closing, even when revoking. This is the message that
        # makes quiz-live.js call fetchAssignment(), which is the only thing
        # that clears the table, role, tablemates and score from their screen.
        # Closing first strands all of it: the client reconnects, the same
        # check rejects it, and its refetch is wired to a successful `onopen`
        # that never comes — so it would sit on a stale table until it gave up
        # and asked for a reload.
        #
        # `affected_user_id` is deliberately not forwarded — the payload goes
        # to everyone at the table, and internal ids do not belong there
        # (AUTHZ-02).
        await self.send_json({"type": "quiz.table_update", "data": event["data"]})

        if revoke:
            logger.info(
                "Quiz WS closed: user %s lost their rights to quiz %s",
                user.id,
                self.quiz_id,
            )
            await self.close()

    async def quiz_table_dissolved(self, event):
        await self.send_json({"type": "quiz.table_dissolved", "data": event["data"]})

    async def quiz_tables_consolidated(self, event):
        await self.send_json(
            {"type": "quiz.tables_consolidated", "data": event["data"]}
        )

    # --- Database helpers ---

    @database_sync_to_async
    def save_table_answer(self, user_id, question_id, text):
        from crush_lu.services.quiz_answers import submit_table_answer

        return submit_table_answer(self.quiz_id, user_id, question_id, text)

    @database_sync_to_async
    def set_answers_visibility(self, show):
        from crush_lu.services.quiz_answers import set_answers_shown

        return set_answers_shown(self.quiz_id, show)

    @database_sync_to_async
    def get_answer_state(self, user_id=None, host=False):
        """Table-answer fields to merge into ``quiz.state`` on connect
        (scoreless evenings only; empty for every other event)."""
        from crush_lu.models.quiz import QuizEvent
        from crush_lu.services.quiz_answers import answer_state
        from crush_lu.services.quiz_rotation import get_current_assignment

        try:
            quiz = QuizEvent.objects.select_related("event", "current_round").get(
                id=self.quiz_id
            )
        except QuizEvent.DoesNotExist:
            return {}
        if quiz.event.uses_quiz_scoring or not quiz.is_active:
            return {}
        table_id = None
        # A coach can also be seated (staff joining a table), so look the
        # table up for hosts too: their phone must get its table's answer back
        # after a reload.
        if user_id:
            assignment = get_current_assignment(quiz, user_id)
            table_id = assignment["table_id"] if assignment else None
        return answer_state(
            quiz, quiz.get_current_question(), table_id=table_id, host=host
        )

    @database_sync_to_async
    def get_table_display_data(self):
        """Return table roster and attendance counts (display-only)."""
        from crush_lu.views_quiz import _get_table_members_json
        from crush_lu.models.events import EventRegistration
        from crush_lu.models.quiz import QuizEvent

        try:
            quiz = QuizEvent.objects.get(id=self.quiz_id)
        except QuizEvent.DoesNotExist:
            return None
        round_number = quiz.get_round_number()
        return {
            "tables": _get_table_members_json(quiz, round_number),
            "attended_count": EventRegistration.objects.filter(
                event_id=quiz.event_id, status="attended"
            ).count(),
            "confirmed_count": EventRegistration.objects.filter(
                event_id=quiz.event_id, status__in=["confirmed", "attended"]
            ).count(),
        }

    @database_sync_to_async
    def _verify_display_token(self, quiz_id, token):
        """Verify a display_token for projector display WebSocket auth."""
        from crush_lu.models.quiz import QuizEvent

        return QuizEvent.objects.filter(id=quiz_id, display_token=token).exists()

    @database_sync_to_async
    def _quiz_has_no_display_token(self, quiz_id):
        """Allow display connections when no PIN is configured."""
        from crush_lu.models.quiz import QuizEvent

        return QuizEvent.objects.filter(id=quiz_id, display_token="").exists()

    @database_sync_to_async
    def _get_total_tables(self):
        """Get number of tables for this quiz (cached on consumer instance)."""
        from crush_lu.models.quiz import QuizTable

        return QuizTable.objects.filter(quiz_id=self.quiz_id).count()

    @database_sync_to_async
    def get_user_table_id(self, user_id):
        """Get user's table for the current round (rotation-aware)."""
        from crush_lu.models.quiz import (
            QuizEvent,
            QuizRotationSchedule,
            QuizTableMembership,
        )

        # Try rotation schedule first (quiz night events)
        try:
            quiz = QuizEvent.objects.select_related("current_round").get(
                id=self.quiz_id
            )
            round_number = quiz.get_round_number()

            rotation = (
                QuizRotationSchedule.objects.filter(
                    quiz_id=self.quiz_id,
                    round_number=round_number,
                    user_id=user_id,
                )
                .select_related("table")
                .first()
            )
            if rotation:
                return rotation.table_id
        except QuizEvent.DoesNotExist:
            pass

        # Fall back to static membership
        membership = (
            QuizTableMembership.objects.filter(
                table__quiz_id=self.quiz_id, user_id=user_id
            )
            .select_related("table")
            .first()
        )
        return membership.table_id if membership else None

    @database_sync_to_async
    def get_user_assignment_for_current_round(self, user_id):
        """Sync-to-async wrapper for
        ``services.quiz_rotation.get_current_assignment``."""
        from crush_lu.models.quiz import QuizEvent
        from crush_lu.services.quiz_rotation import get_current_assignment

        try:
            quiz = QuizEvent.objects.select_related("current_round").get(
                id=self.quiz_id
            )
        except QuizEvent.DoesNotExist:
            return None
        return get_current_assignment(quiz, user_id)

    @database_sync_to_async
    def is_host(self, user):
        # AUTHZ-03: Cache host check per connection to avoid repeated DB queries
        if hasattr(self, "_is_host_cache"):
            return self._is_host_cache
        if not user or not user.is_authenticated:
            self._is_host_cache = False
            return False
        from crush_lu.models.quiz import QuizEvent

        try:
            quiz = QuizEvent.objects.select_related("event").get(id=self.quiz_id)
        except QuizEvent.DoesNotExist:
            self._is_host_cache = False
            return False

        if quiz.created_by_id == user.id:
            self._is_host_cache = True
            return True
        # Staging rehearsal event only: any active coach may host.
        from crush_lu.services.quiz_rehearsal import is_rehearsal_host

        if is_rehearsal_host(quiz, user):
            self._is_host_cache = True
            return True
        # Only coaches explicitly assigned to this event can host —
        # blanket is_staff and "any active coach" bypasses removed.
        from crush_lu.models import CrushCoach

        result = CrushCoach.objects.filter(
            user=user, is_active=True, assigned_events=quiz.event_id
        ).exists()
        self._is_host_cache = result
        return result

    # Backward compat alias
    is_coach = is_host

    @database_sync_to_async
    def _is_staff_viewer(self, user) -> bool:
        """True for staff users. Mirrors quiz_live_view's is_staff allowance
        (crush_lu/views_quiz.py) so a staff member's live page keeps its WS
        feed. This grants read-only subscription only — host privileges still
        require is_host, and answer data stays stripped for non-hosts."""
        return bool(user and user.is_authenticated and user.is_staff)

    @database_sync_to_async
    def _has_event_registration(self, user) -> bool:
        """True iff the user holds a confirmed/attended EventRegistration
        for the quiz's event (finding H3 participation check)."""
        from crush_lu.models.events import EventRegistration
        from crush_lu.models.quiz import QuizEvent

        try:
            quiz = QuizEvent.objects.only("event_id").get(id=self.quiz_id)
        except QuizEvent.DoesNotExist:
            return False
        return EventRegistration.objects.filter(
            event_id=quiz.event_id,
            user=user,
            status__in=["confirmed", "attended"],
        ).exists()

    @database_sync_to_async
    def is_quiz_night_event(self):
        from crush_lu.models.quiz import QuizEvent

        try:
            quiz = QuizEvent.objects.select_related("event").get(id=self.quiz_id)
            return quiz.event.uses_table_rotation
        except QuizEvent.DoesNotExist:
            return False

    @database_sync_to_async
    def get_quiz_state(self):
        from crush_lu.models.quiz import QuizEvent

        try:
            quiz = QuizEvent.objects.select_related("current_round", "event").get(
                id=self.quiz_id
            )
        except QuizEvent.DoesNotExist:
            return None

        question = quiz.get_current_question()
        current_sort = quiz.current_round.sort_order if quiz.current_round else -1
        current_pk = quiz.current_round.pk if quiz.current_round else -1
        data = {
            "status": quiz.status,
            "event_type": quiz.event.event_type,
            "table_rotation": quiz.event.uses_table_rotation,
            "scoring": quiz.event.uses_quiz_scoring,
            "current_round": (
                _build_round_data(quiz.current_round) if quiz.current_round else None
            ),
            "question_index": quiz.current_question_index,
            # Round list with status for guided flow
            "rounds": [],
        }
        for r in quiz.rounds.order_by("sort_order", "pk"):
            r_data = _build_round_data(r)
            r_data["sort_order"] = r.sort_order
            r_data["question_count"] = r.questions.count()
            r_data["status"] = (
                "current"
                if quiz.current_round_id == r.id
                else (
                    "done"
                    if (
                        r.sort_order < current_sort
                        or (r.sort_order == current_sort and r.pk < current_pk)
                    )
                    else "upcoming"
                )
            )
            data["rounds"].append(r_data)

        if question and quiz.is_active:
            from crush_lu.models.quiz import QuizTable, TableRoundScore

            questions = quiz.current_round.questions.order_by("sort_order")
            total = questions.count()

            q_data = _build_question_data(question, include_answers=True)
            data["question"] = q_data

            # Include fields that showQuestion() expects at top level
            data["time"] = quiz.current_round.time_per_question
            data["index"] = quiz.current_question_index
            data["total"] = total
            data["question_count"] = total
            data["is_bonus"] = quiz.current_round.is_bonus

            # Calculate remaining time so refreshing doesn't reset the timer
            if quiz.question_started_at:
                elapsed = (timezone.now() - quiz.question_started_at).total_seconds()
                remaining = max(0, quiz.current_round.time_per_question - elapsed)
                data["time_remaining"] = int(remaining)
            else:
                data["time_remaining"] = quiz.current_round.time_per_question

            # Include scoring state so coach can resume after reconnect
            total_tables = QuizTable.objects.filter(quiz=quiz).count()
            scored_qs = TableRoundScore.objects.filter(
                quiz=quiz, question=question
            ).select_related("table")
            scored_count = scored_qs.count()
            all_scored = scored_count >= total_tables and total_tables > 0

            data["total_tables"] = total_tables
            data["scored_count"] = scored_count

            # Build scored_tables map: {table_id: is_correct} if revealed,
            # otherwise {table_id: "scored"}
            scored_tables = {}
            if all_scored:
                for s in scored_qs:
                    scored_tables[str(s.table_id)] = s.is_correct
            else:
                for s in scored_qs:
                    scored_tables[str(s.table_id)] = "scored"
            data["scored_tables"] = scored_tables

            # Nothing stores "round complete": the index stays on the round's
            # last question. Derive it, so a player who reloads between two
            # rounds sees where they sit next, not that question again.
            data["round_complete"] = (
                quiz.event.uses_table_rotation
                and (all_scored or not quiz.event.uses_quiz_scoring)
                and quiz.current_question_index >= total - 1
                and any(r["status"] == "upcoming" for r in data["rounds"])
            )

        return data

    @database_sync_to_async
    def start_quiz_from_first_round(self):
        """Set quiz to active, select first round by sort_order, advance to first question."""
        from crush_lu.models.quiz import QuizEvent, QuizRotationSchedule

        try:
            quiz = QuizEvent.objects.get(id=self.quiz_id)
        except QuizEvent.DoesNotExist:
            return None

        # CONC-02: Only allow starting from draft — use resume_quiz for paused
        if quiz.status != "draft":
            return {
                "error": f"Cannot start quiz in '{quiz.status}' state. Use resume for paused quizzes."
            }

        first_round = quiz.rounds.order_by("sort_order").first()
        if not first_round:
            return None

        # Warnings from rotation generation (e.g. a blocked pair that still
        # shares a table in a later round). Host-only: never broadcast.
        rotation_warnings = []

        # Auto-generate rotation schedule (rounds 1+) if not yet created.
        # Surface failures to the host instead of silently activating a
        # quiz with no future-round seating — that's what produces the
        # "rotate does nothing" bug because rotate then broadcasts an
        # empty assignments dict and the API falls back to the round-0
        # snapshot.
        if (
            quiz.num_tables
            and not QuizRotationSchedule.objects.filter(
                quiz=quiz, round_number=1
            ).exists()
        ):
            from django.core.exceptions import ValidationError

            from crush_lu.services.quiz_rotation import generate_rotation_rounds

            try:
                rotation = generate_rotation_rounds(quiz)
                rotation_warnings = list(rotation.get("warnings") or [])
            except ValidationError as exc:
                msg = exc.messages[0] if exc.messages else str(exc)
                return {
                    "error": (
                        f"Cannot start quiz: rotation schedule could not be "
                        f"generated ({msg}). Make sure enough participants "
                        f"have checked in."
                    )
                }
            except Exception:
                logger.exception("Auto-rotation generation failed for quiz %s", quiz.pk)
                return {
                    "error": (
                        "Cannot start quiz: rotation schedule could not be "
                        "generated. Check the server logs for details."
                    )
                }

        elif quiz.num_tables:
            # Rounds already exist (generated earlier). A block created since
            # then still matters, so re-derive the current warnings instead of
            # starting silently.
            from crush_lu.services.quiz_rotation import compute_rotation_warnings

            rotation_warnings = list(compute_rotation_warnings(quiz))

        quiz.current_round = first_round
        quiz.current_question_index = 0
        quiz.status = "active"
        quiz.question_started_at = timezone.now()
        quiz.save(
            update_fields=[
                "current_round",
                "current_question_index",
                "status",
                "question_started_at",
            ]
        )

        round_info = {
            "status": "active",
            "current_round": _build_round_data(first_round),
            "message": f"Quiz started: {first_round.title}",
        }

        # Get first question
        questions = first_round.questions.order_by("sort_order")
        total = questions.count()
        question_data = None
        if total > 0:
            question = questions[0]
            question_data = _build_question_data(question, include_answers=True)
            question_data["time"] = first_round.time_per_question
            question_data["index"] = 0
            question_data["total"] = total
            question_data["is_bonus"] = first_round.is_bonus

        return {
            "round_info": round_info,
            "question_data": question_data,
            "host_warnings": rotation_warnings,
        }

    @database_sync_to_async
    def set_current_round(self, round_id):
        """Set the quiz to a specific round, reset question index to -1."""
        from crush_lu.models.quiz import QuizEvent, QuizRound

        try:
            quiz = QuizEvent.objects.get(id=self.quiz_id)
            round_obj = QuizRound.objects.get(id=round_id, quiz=quiz)
        except (QuizEvent.DoesNotExist, QuizRound.DoesNotExist):
            return None

        # Round changes via this action are disallowed. Rounds advance through
        # the rotate_tables flow (which enforces "all tables scored"). Only
        # no-op re-selection of the already-current round is accepted.
        if quiz.current_round_id != round_obj.id:
            return {
                "error": "Rounds advance automatically — direct selection is disabled."
            }

        # Block round changes during active play with a current question
        if (
            quiz.status == "active"
            and quiz.current_question_index >= 0
            and quiz.current_round_id != round_obj.id
        ):
            return {"error": "Cannot change rounds while a question is active."}

        quiz.current_round = round_obj
        # Set to -1 so the first next_question lands on index 0 (Issue #2)
        quiz.current_question_index = -1
        quiz.save(update_fields=["current_round", "current_question_index"])

        return {
            "status": quiz.status,
            "current_round": _build_round_data(round_obj),
            "message": f"Round set: {round_obj.title}",
        }

    # STATE-01: Valid state transitions for quiz lifecycle
    VALID_STATUS_TRANSITIONS = {
        "draft": {"active"},
        "active": {"paused", "finished"},
        "paused": {"active", "finished"},
        "finished": set(),  # Terminal state — no transitions allowed
    }

    @database_sync_to_async
    def set_quiz_status(self, status):
        """Set quiz status with state transition validation (STATE-01)."""
        from crush_lu.models.quiz import QuizEvent

        try:
            quiz = QuizEvent.objects.get(id=self.quiz_id)
        except QuizEvent.DoesNotExist:
            return None

        allowed = self.VALID_STATUS_TRANSITIONS.get(quiz.status, set())
        if status not in allowed:
            return {"error": f"Cannot transition from '{quiz.status}' to '{status}'."}

        quiz.status = status
        if status == "active" and quiz.current_question_index >= 0:
            # Resuming: reset timer so clients get a fresh countdown
            quiz.question_started_at = timezone.now()
        else:
            quiz.question_started_at = None
        quiz.save(update_fields=["status", "question_started_at"])
        return {"status": status}

    @database_sync_to_async
    def check_all_tables_scored(self):
        """Return True if all tables scored for current question, False if not.

        Returns None for non-quiz-night events or if no active question.
        """
        from crush_lu.models.quiz import QuizEvent, QuizTable, TableRoundScore

        try:
            quiz = QuizEvent.objects.select_related("current_round", "event").get(
                id=self.quiz_id
            )
        except QuizEvent.DoesNotExist:
            return None

        if not quiz.event.uses_table_rotation:
            return None  # No table scoring outside table-rotation events

        question = quiz.get_current_question()
        if not question:
            return None

        total_tables = QuizTable.objects.filter(quiz=quiz).count()
        if total_tables == 0:
            return None

        scored_count = TableRoundScore.objects.filter(
            quiz=quiz, question=question
        ).count()
        return scored_count >= total_tables

    @database_sync_to_async
    def has_next_round(self):
        """Check whether there's another round after the current one."""
        from crush_lu.models.quiz import QuizEvent

        try:
            quiz = QuizEvent.objects.select_related("current_round").get(
                id=self.quiz_id
            )
        except QuizEvent.DoesNotExist:
            return False

        if not quiz.current_round:
            return False

        current_sort = quiz.current_round.sort_order
        current_pk = quiz.current_round.pk

        # Check for round with higher sort_order
        if quiz.rounds.filter(sort_order__gt=current_sort).exists():
            return True
        # Check for round with same sort_order but higher pk
        if quiz.rounds.filter(sort_order=current_sort, pk__gt=current_pk).exists():
            return True
        return False

    @database_sync_to_async
    def advance_question(self):
        """Advance to the next question in the current round.

        Uses current_question_index as the last-shown index.
        Index starts at -1 (no question shown yet), so first +1 lands on 0.

        CONC-01: Uses select_for_update to prevent race conditions when
        multiple host tabs send next_question simultaneously.
        STATE-02 / M4: the status check and the all-tables-scored check both
        run inside the lock, and the result tells the outcomes apart:

        - ``{"question": q_data}``: advanced.
        - ``{"round_complete": True}``: quiz is active and the round is truly
          exhausted (and, for quiz night, its last question is fully scored).
        - ``{"error": reason}``: refused; nothing changed, nothing to broadcast.
        - ``None``: the quiz no longer exists.
        """
        from django.db import transaction

        from crush_lu.models.quiz import (
            QuizEvent,
            QuizRound,
            QuizTable,
            TableRoundScore,
        )

        with transaction.atomic():
            try:
                # Lock QuizEvent row without select_related on nullable FK
                # (current_round is nullable -> LEFT OUTER JOIN -> incompatible
                # with FOR UPDATE on PostgreSQL). Quiz row first, as everywhere.
                quiz = QuizEvent.objects.select_for_update().get(id=self.quiz_id)
            except QuizEvent.DoesNotExist:
                return None

            # STATE-02: Only advance questions on an active quiz
            if quiz.status != "active":
                return {
                    "error": (
                        f"Cannot go to the next question while the quiz is "
                        f"{quiz.status}."
                    )
                }

            if not quiz.current_round_id:
                return {"error": "No round is selected."}

            # Quiz night: the question on screen must be scored by every table.
            # Nothing is shown yet when the index is -1.
            current_round = QuizRound.objects.get(pk=quiz.current_round_id)
            questions = list(current_round.questions.order_by("sort_order"))
            total = len(questions)
            if (
                quiz.event.uses_table_rotation
                and quiz.event.uses_quiz_scoring
                and 0 <= quiz.current_question_index < total
            ):
                total_tables = QuizTable.objects.filter(quiz=quiz).count()
                if total_tables > 0:
                    scored = TableRoundScore.objects.filter(
                        quiz=quiz, question=questions[quiz.current_question_index]
                    ).count()
                    if scored < total_tables:
                        return {"error": "All tables must be scored before advancing."}

            next_index = quiz.current_question_index + 1

            if next_index >= total:
                return {"round_complete": True}

            quiz.current_question_index = next_index
            quiz.question_started_at = timezone.now()
            quiz.save(update_fields=["current_question_index", "question_started_at"])

        question = questions[next_index]
        q_data = _build_question_data(question, include_answers=True)
        q_data["time"] = current_round.time_per_question
        q_data["index"] = next_index
        q_data["total"] = total
        q_data["is_bonus"] = current_round.is_bonus

        return {"question": q_data}

    @database_sync_to_async
    def reopen_quiz(self):
        """Finished -> paused, keeping scores, round and question position."""
        from django.db import transaction

        from crush_lu.models.quiz import QuizEvent

        with transaction.atomic():
            try:
                quiz = QuizEvent.objects.select_for_update().get(id=self.quiz_id)
            except QuizEvent.DoesNotExist:
                return None
            if quiz.status != "finished":
                return {
                    "error": (
                        f"Only a finished quiz can be reopened (it is "
                        f"'{quiz.status}')."
                    )
                }
            quiz.status = "paused"
            quiz.question_started_at = None
            quiz.save(update_fields=["status", "question_started_at"])
        return {"status": "paused", "reopened": True}

    @database_sync_to_async
    def reset_quiz_to_draft(self, clear_scores=False):
        """Sync-to-async wrapper for
        ``services.quiz_rotation.reset_quiz_to_draft``.

        Returns ``{"error": str}`` on guard failure, or the status dict
        from the service on success.
        """
        from django.core.exceptions import ValidationError

        from crush_lu.models.quiz import QuizEvent
        from crush_lu.services.quiz_rotation import reset_quiz_to_draft

        try:
            quiz = QuizEvent.objects.get(id=self.quiz_id)
        except QuizEvent.DoesNotExist:
            return {"error": "Quiz not found."}

        try:
            return reset_quiz_to_draft(quiz, clear_scores=clear_scores)
        except ValidationError as e:
            msg = e.messages[0] if getattr(e, "messages", None) else str(e)
            return {"error": msg}

    @database_sync_to_async
    def dissolve_table_for_quiz(self, table_number):
        """Sync-to-async wrapper for ``services.quiz_rotation.dissolve_table``.

        Returns ``{"error": str}`` on guard failure (mirroring the
        consumer's other guard helpers), or the dict from
        ``dissolve_table`` on success.
        """
        from django.core.exceptions import ValidationError

        from crush_lu.models.quiz import QuizEvent
        from crush_lu.services.quiz_rotation import dissolve_table

        try:
            quiz = QuizEvent.objects.get(id=self.quiz_id)
        except QuizEvent.DoesNotExist:
            return {"error": "Quiz not found."}

        try:
            return dissolve_table(quiz, table_number)
        except ValidationError as e:
            # ValidationError.messages is a list; surface the first one.
            msg = e.messages[0] if getattr(e, "messages", None) else str(e)
            return {"error": msg}

    @database_sync_to_async
    def score_table_for_question(self, table_id, question_id, is_correct):
        """Host scores a table. Creates IndividualScores for all table members.

        Returns None on error, {"already_scored": True} if table was already
        scored for this question, or a dict with scoring results including
        whether all tables have now been scored.
        """
        from crush_lu.models.quiz import (
            IndividualScore,
            QuizEvent,
            QuizQuestion,
            QuizRotationSchedule,
            QuizTable,
            QuizTableMembership,
            TableRoundScore,
        )

        from django.db import transaction

        try:
            quiz = QuizEvent.objects.select_related("current_round").get(
                id=self.quiz_id
            )
            table = QuizTable.objects.get(id=table_id, quiz=quiz)
            question = QuizQuestion.objects.select_related("round").get(
                id=question_id, round__quiz=quiz
            )
        except (
            QuizEvent.DoesNotExist,
            QuizTable.DoesNotExist,
            QuizQuestion.DoesNotExist,
        ):
            return None

        # Allow re-scoring a table while the round is still in flight,
        # i.e. before all tables have been scored on this question.
        # Once the last table is scored the reveal fires (clients see
        # correctness) so flipping a score after that would cause
        # confusing UI churn. The "no re-score after reveal" lock is
        # the all-tables-scored gate, not a pure write-once rule.
        #
        # The seat read and the IndividualScore writes are inside this atomic
        # too, not after it. Read-before-delete / write-after-delete is what
        # credited people who had already left the table: `rotation_users` was
        # read once, and anything rewriting QuizRotationSchedule in between —
        # a late arrival regenerating future rounds, a rotation, a
        # consolidation, an undone check-in — landed between the two.
        with transaction.atomic():
            # Quiz row, then the tables — the order every seat operation
            # takes. Scoring touches no registration, so it enters the door
            # path's registration -> tables -> quiz order here.
            #
            # Taking the quiz row is not optional even though nothing below
            # reads it: on PostgreSQL the first TableRoundScore or
            # IndividualScore insert takes a FOR KEY SHARE lock on the
            # referenced QuizEvent row for the foreign key check, and that
            # conflicts with the FOR UPDATE the rotation helpers hold. Locking
            # only the tables therefore still ends up tables -> quiz, just
            # implicitly, and deadlocks against exactly the paths the explicit
            # ordering was meant to make safe.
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
                # First score for this table — create it.
                TableRoundScore.objects.create(
                    quiz=quiz,
                    table=table,
                    question=question,
                    is_correct=is_correct,
                )
                created = True
            else:
                # Re-score is only allowed before reveal.
                total_tables = QuizTable.objects.filter(quiz=quiz).count()
                already_scored_count = TableRoundScore.objects.filter(
                    quiz=quiz, question=question
                ).count()
                if already_scored_count >= total_tables:
                    # All tables already scored → reveal has fired →
                    # scores are locked.
                    return {"already_scored": True}

                if existing.is_correct == is_correct:
                    # No-op re-score (e.g. accidental double-tap).
                    return {"already_scored": True}

                existing.is_correct = is_correct
                existing.save(update_fields=["is_correct"])
                created = False

            # Issue #4: Read bonus from question's own round, not
            # quiz.current_round
            points = question.points if is_correct else 0
            if is_correct and question.round.is_bonus:
                points *= 2

            # Attribute scores to the round this question belongs to, not the
            # quiz's current round. Prevents a rotate between "question asked"
            # and "late score arrives" from crediting the new round's seatmates.
            round_number = quiz.get_round_number(question.round)

            # Decide rotation-vs-fallback at the *quiz* level, not per-table.
            # A rotation-aware quiz with an empty seat at the scored table
            # must not fall back to round-0 memberships (the fossil bug
            # described in §4I) — that would credit ghosts for the
            # current question.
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
                # Legacy non-rotating quiz path.
                rotation_users = list(
                    QuizTableMembership.objects.filter(table=table).values_list(
                        "user_id", flat=True
                    )
                )

            # On a re-score, refresh existing IndividualScore rows so
            # leaderboards and per-user scores reflect the corrected state.
            # On the first scoring, get_or_create avoids overwriting
            # concurrent scores for other tables that share members (rare,
            # but possible across rotations).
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

        # Check if all tables have been scored for this question
        total_tables = QuizTable.objects.filter(quiz=quiz).count()
        scored_count = TableRoundScore.objects.filter(
            quiz=quiz, question=question
        ).count()
        all_scored = scored_count >= total_tables

        result = {
            "table_number": table.table_number,
            "points_awarded": points,
            "members_scored": len(rotation_users),
            "scored_count": scored_count,
            "total_tables": total_tables,
            "all_scored": all_scored,
        }

        # When all tables scored, include full results for the reveal
        if all_scored:
            result["reveal_results"] = build_reveal_results(quiz, question)
            # The hidden word of a ``{{word}}`` question, sent only now.
            result["revealed_segments"] = revealed_segments_payload(question)

        return result

    @database_sync_to_async
    def check_can_rotate(self):
        """Async wrapper for ``check_can_rotate`` used by the consumer.

        Delegates to the sync helper in services.quiz_rotation so tests
        can exercise the same logic synchronously without a channel
        layer or thread-scoped DB connection.
        """
        from crush_lu.services.quiz_rotation import check_can_rotate

        return check_can_rotate(self.quiz_id)

    @database_sync_to_async
    def get_block_warnings(self):
        """Host-only warnings about blocked pairs sharing a table from the current round on."""
        from crush_lu.models.quiz import QuizEvent
        from crush_lu.services.quiz_rotation import current_block_warnings

        quiz = QuizEvent.objects.filter(id=self.quiz_id).first()
        if quiz is None:
            return []
        return current_block_warnings(quiz)

    @database_sync_to_async
    def advance_round_and_rotate(self):
        """Advance to the next round and return rotation assignments.

        CONC-05: Uses select_for_update to prevent race conditions when
        multiple host tabs send rotate simultaneously.
        """
        from django.db import transaction

        from crush_lu.models.quiz import QuizEvent, QuizRotationSchedule

        with transaction.atomic():
            try:
                # Lock QuizEvent row (same pattern as advance_question CONC-01)
                quiz = QuizEvent.objects.select_for_update().get(id=self.quiz_id)
            except QuizEvent.DoesNotExist:
                return {}

            # M4: re-check under the lock. The handler's guard ran before it,
            # so a stray Rotate while paused/finished, or a second host tab,
            # could otherwise slip through.
            if quiz.status != "active":
                return {
                    "error": (
                        f"Cannot rotate while the quiz is {quiz.status}. "
                        f"Resume it first."
                    )
                }
            from crush_lu.services.quiz_rotation import check_can_rotate

            guard = check_can_rotate(quiz.id)
            if guard.get("error"):
                return guard

            # Fetch current_round separately (nullable FK, outside lock scope)
            from crush_lu.models.quiz import QuizRound

            current_round = None
            if quiz.current_round_id:
                current_round = QuizRound.objects.get(pk=quiz.current_round_id)

            # Find next round by (sort_order, pk) — handles duplicate sort_orders
            current_sort = current_round.sort_order if current_round else -1
            current_pk = current_round.pk if current_round else -1
            next_round = (
                quiz.rounds.filter(sort_order__gt=current_sort)
                .order_by("sort_order", "pk")
                .first()
            )
            # Same sort_order: advance by pk within that group
            if not next_round and current_round:
                next_round = (
                    quiz.rounds.filter(sort_order=current_sort, pk__gt=current_pk)
                    .order_by("pk")
                    .first()
                )

            if not next_round:
                # Issue #5: Set status to finished when no more rounds
                quiz.status = "finished"
                quiz.save(update_fields=["status"])
                return {"finished": True, "status": "finished"}

            # Get the round_number for rotation lookup. Derived from
            # next_round explicitly, so it does not depend on
            # current_round having been written yet.
            round_number = quiz.get_round_number(next_round)

            # Self-heal: a quiz_night quiz that reached this point with no
            # rotation rows for the new round (e.g. started before the
            # generation-error fix landed, or the schedule was wiped) would
            # otherwise broadcast empty assignments and leave the coach
            # staring at a wiped Table Overview. Try to (re)generate the
            # missing rounds — passing ``preserve_current_round=False``
            # because we want to fill in ``round_number``, which is the
            # round we are about to advance ``current_round`` to. (The
            # default preserve flag would bump from_round past it.) If
            # regen also fails, surface the error instead of pretending
            # success.
            #
            # Seat the room *before* the round moves, not after. Advancing
            # first and rebuilding second commits a round that nothing is
            # scheduled for: current_question_index is back at -1, so a
            # second Rotate is refused by check_can_rotate ("questions
            # remain in this round") and the host is left with a round they
            # cannot re-enter and a room that never moved. Ordering it this
            # way makes a failed rebuild a no-op — generate_rotation_rounds
            # does all its work inside its own atomic block, so its
            # savepoint unwinds and this transaction commits nothing.
            if (
                quiz.event.uses_table_rotation
                and quiz.num_tables
                and not QuizRotationSchedule.objects.filter(
                    quiz=quiz, round_number=round_number
                ).exists()
            ):
                from django.core.exceptions import ValidationError

                from crush_lu.services.quiz_rotation import (
                    generate_rotation_rounds,
                )

                try:
                    generate_rotation_rounds(
                        quiz,
                        from_round=round_number,
                        preserve_current_round=False,
                    )
                except ValidationError as exc:
                    msg = exc.messages[0] if exc.messages else str(exc)
                    return {"error": f"Cannot rotate: {msg}"}
                except Exception:
                    logger.exception(
                        "Rotation regeneration failed for quiz %s round %d",
                        quiz.id,
                        round_number,
                    )
                    return {
                        "error": (
                            "Cannot rotate: rotation schedule could not be "
                            "regenerated. Check the server logs for details."
                        )
                    }

            quiz.current_round = next_round
            # Set to -1 so first next_question lands on Q0 (Issue #2)
            quiz.current_question_index = -1
            quiz.status = "active"
            quiz.save(
                update_fields=["current_round", "current_question_index", "status"]
            )

        # Build per-user assignment map from rotation schedule
        assignments = {}
        rotations = QuizRotationSchedule.objects.filter(
            quiz=quiz, round_number=round_number
        ).select_related("table", "user__crushprofile")

        for r in rotations:
            profile = getattr(r.user, "crushprofile", None)
            # Use string keys — msgpack (channel layer) forbids integer map keys
            assignments[str(r.user_id)] = {
                "table_number": r.table.table_number,
                "table_id": r.table_id,
                "role": r.role,
                "display_name": (profile.display_name if profile else "Anonymous"),
            }

        if not assignments:
            logger.warning(
                "No rotation assignments for quiz %s round_number %d. "
                "Rotation schedule may need regeneration.",
                quiz.id,
                round_number,
            )

        rotation_payload = {
            "round_number": round_number,
            "is_bonus": next_round.is_bonus,
            "assignments": assignments,
        }
        # Per-language titles, so a /fr/ or /de/ screen shows the new round's
        # title in its own language instead of keeping the previous round's.
        rotation_payload.update(_build_round_title_fields(next_round))
        return rotation_payload

    @database_sync_to_async
    def score_answer(self, user_id, question_id, answer):
        """Legacy: individual answer scoring for non-quiz-night events."""
        from crush_lu.models.quiz import IndividualScore, QuizQuestion

        try:
            question = QuizQuestion.objects.get(
                id=question_id, round__quiz_id=self.quiz_id
            )
        except QuizQuestion.DoesNotExist:
            return None

        is_correct = False
        # Check answer against all language variants of choices
        for lang in _QUIZ_LANGUAGES:
            lang_choices = getattr(question, f"choices_{lang}", None) or []
            for choice in lang_choices:
                if (
                    isinstance(choice, dict)
                    and choice.get("text") == answer
                    and choice.get("is_correct")
                ):
                    is_correct = True
                    break
            if is_correct:
                break
        # Fallback: check the default choices field too
        if not is_correct:
            for choice in question.choices or []:
                if (
                    isinstance(choice, dict)
                    and choice.get("text") == answer
                    and choice.get("is_correct")
                ):
                    is_correct = True
                    break

        points = question.points if is_correct else 0

        # Atomic get_or_create to prevent race conditions on duplicate submissions
        _obj, created = IndividualScore.objects.get_or_create(
            quiz_id=self.quiz_id,
            user_id=user_id,
            question_id=question_id,
            defaults={
                "answer": answer,
                "is_correct": is_correct,
                "points_earned": points,
            },
        )
        if not created:
            return {"already_answered": True}

        # Return correct answer in default language
        correct_text = next(
            (
                c["text"]
                for c in (question.choices or [])
                if isinstance(c, dict) and c.get("is_correct")
            ),
            None,
        )

        return {
            "is_correct": is_correct,
            "points_earned": points,
            "correct_answer": correct_text,
        }

    @database_sync_to_async
    def get_table_score_for_user(self, user_id):
        """Get total score for a user's current table (legacy path)."""
        from crush_lu.models.quiz import IndividualScore, QuizTableMembership

        membership = (
            QuizTableMembership.objects.filter(
                table__quiz_id=self.quiz_id, user_id=user_id
            )
            .select_related("table")
            .first()
        )
        if not membership:
            return {"table_number": 0, "total_score": 0}

        table = membership.table
        # Issue #7: Sum scores for all members of this table via membership
        member_ids = list(
            QuizTableMembership.objects.filter(table=table).values_list(
                "user_id", flat=True
            )
        )
        total = (
            IndividualScore.objects.filter(
                quiz_id=self.quiz_id, user_id__in=member_ids
            ).aggregate(total=Sum("points_earned"))["total"]
            or 0
        )
        return {"table_number": table.table_number, "total_score": total}

    @database_sync_to_async
    def get_leaderboard(self):
        return build_leaderboard(self.quiz_id)


def build_reveal_results(quiz, question):
    """Every table's score for ``question``, as sent in ``quiz.reveal_scores``.

    Module level so the HTTP score endpoint (the host's fallback when its
    socket is down) reveals exactly what a tap over the socket would.
    """
    from crush_lu.models.quiz import TableRoundScore

    all_scores = TableRoundScore.objects.filter(
        quiz=quiz, question=question
    ).select_related("table", "question", "question__round")
    reveal_results = []
    for score in all_scores:
        pts = score.question.points if score.is_correct else 0
        if score.is_correct and score.question.round.is_bonus:
            pts *= 2
        reveal_results.append(
            {
                "table_id": score.table_id,
                "table_number": score.table.table_number,
                "is_correct": score.is_correct,
                "points_awarded": pts,
            }
        )
    return reveal_results


def build_leaderboard(quiz_id):
    """The quiz's table and individual standings.

    Module level so a plain HTTP view can build the same payload the consumer
    broadcasts — an undo that removes someone's IndividualScore rows changes
    what everyone in the room is looking at, not just the people at their
    table, and `views_checkin` has no consumer to ask.
    """
    from django.db.models import Sum

    from crush_lu.models.quiz import IndividualScore, QuizTable

    tables = QuizTable.objects.filter(quiz_id=quiz_id).order_by("table_number")
    leaderboard = []
    for table in tables:
        score = table.get_total_score()
        leaderboard.append(
            {
                "table_number": table.table_number,
                "total_score": score,
            }
        )
    leaderboard.sort(key=lambda x: x["total_score"], reverse=True)

    # Individual top scorers (using display_name for privacy)
    from crush_lu.models import CrushProfile
    from crush_lu.views_quiz import _add_photo_focus, _photo_url

    top_individuals = (
        IndividualScore.objects.filter(quiz_id=quiz_id)
        .values("user_id")
        .annotate(total=Sum("points_earned"))
        .order_by("-total")[:10]
    )

    individual_scores = []
    focus_entries = []
    for entry in top_individuals:
        try:
            profile = CrushProfile.objects.get(user_id=entry["user_id"])
            name = profile.display_name
            photo_url = _photo_url(profile)
        except CrushProfile.DoesNotExist:
            name = "Anonymous"
            photo_url = None
        from crush_lu.views_quiz import _member_color, _member_initials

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

    return {
        "tables": leaderboard,
        "individuals": individual_scores,
    }


class CheckinConsumer(BaseCrushWebsocketConsumer):
    """WebSocket consumer for live check-in updates during events.

    Read-only consumer: coaches receive broadcasts when attendees are checked in.
    All check-in data flows from the HTTP API via channel layer group_send.
    """

    async def connect(self):
        user = self.scope.get("user")
        if not user or not user.is_authenticated:
            await self.close()
            return

        if not await self._is_coach(user):
            await self.close()
            return

        self.event_id = self.scope["url_route"]["kwargs"]["event_id"]
        self.checkin_group = f"checkin_{self.event_id}"

        if not await self._safe_group_adds(self.checkin_group):
            await self.close()
            return
        await self.accept()

    async def disconnect(self, close_code):
        await self._safe_group_discards(getattr(self, "checkin_group", None))

    async def receive_json(self, content):
        pass

    async def checkin_update(self, event):
        """Forward check-in update to connected coaches."""
        await self.send_json({"type": "checkin.update", "data": event["data"]})

    @database_sync_to_async
    def _is_coach(self, user):
        from crush_lu.models import CrushCoach

        return CrushCoach.objects.filter(user=user, is_active=True).exists()


class CacheHuntConsumer(BaseCrushWebsocketConsumer):
    """WebSocket consumer for live Crush Cache hunt updates.

    Read-mostly relay (like CheckinConsumer): all mutations flow through
    the HTTP views in views_crush_cache.py, which broadcast via the
    channel layer. Every hunt member gets status/progress/leaderboard;
    team positions are broadcast to the coach group only, so teams never
    see each other's location.
    """

    _clock_task = None

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            # A broken channel layer can close ASGI without a disconnect event.
            self._stop_clock()

    def _stop_clock(self):
        if self._clock_task is not None:
            self._clock_task.cancel()
            self._clock_task = None

    def _follow_clock(self, deadlines):
        # Redis fans out the same absolute timetable to every worker. There
        # is no per-worker game state, leader election or per-second broadcast.
        if deadlines:
            self._stop_clock()
            self._clock_task = asyncio.create_task(self._wake_at_boundaries(deadlines))

    async def _wake_at_boundaries(self, deadlines):
        try:
            for deadline in deadlines:
                await asyncio.sleep(max(0, deadline - timezone.now().timestamp()))
                await self.send_json(
                    {"type": "rotation", "data": {"reason": "boundary"}}
                )
        except (OSError, RuntimeError):
            # A peer may leave just as the countdown expires.
            logger.debug(
                "Crush Cache socket closed during a timer update", exc_info=True
            )

    async def connect(self):
        user = self.scope.get("user")
        if not user or not user.is_authenticated:
            await self.close()
            return

        self.hunt_id = self.scope["url_route"]["kwargs"]["hunt_id"]

        allowed = await self._can_join(user)
        if not allowed:
            await self.close()
            return

        self.cache_group = f"cache_{self.hunt_id}"
        self.cache_coach_group = (
            f"cache_{self.hunt_id}_coach" if await self._cache_is_host(user) else None
        )

        if not await self._safe_group_adds(self.cache_group, self.cache_coach_group):
            await self.close()
            return

        await self.accept()

        state, deadlines = await self._initial_state()
        if state:
            await self.send_json({"type": "state", "data": state})
            self._follow_clock(deadlines)

    async def disconnect(self, close_code):
        self._stop_clock()
        await self._safe_group_discards(
            getattr(self, "cache_group", None),
            getattr(self, "cache_coach_group", None),
        )

    async def receive_json(self, content):
        pass

    # --- Channel layer handlers (types sent by _broadcast_cache) ---

    async def cache_status(self, event):
        if event["data"].get("status") == "finished":
            self._stop_clock()
        await self.send_json({"type": "status", "data": event["data"]})

    async def cache_rotation(self, event):
        # Only send an invalidation. Even an old socket never receives another
        # player's partner, assignment, answer, deadline or GPS coordinates.
        reason = event["data"]["reason"]
        if reason == "arrival":
            self._follow_clock(event["data"].get("deadlines"))
        elif reason != "market":
            return
        await self.send_json({"type": "rotation", "data": {"reason": reason}})

    async def cache_progress(self, event):
        await self.send_json({"type": "progress", "data": event["data"]})

    async def cache_leaderboard(self, event):
        await self.send_json({"type": "leaderboard", "data": event["data"]})

    async def cache_position(self, event):
        from crush_lu.services.cache_access import production_scope

        # A long-lived socket can outlast the event's publication or the
        # coach's assignment. Recheck before disclosing each GPS update.
        if production_scope() and not await self._cache_is_host(self.scope["user"]):
            await self.close()
            return
        await self.send_json({"type": "position", "data": event["data"]})

    def _is_hunt_host(self, user):
        """Only an authorized host may receive live team GPS positions."""
        from crush_lu.models.crush_cache import CacheHunt
        from crush_lu.services.cache_access import can_manage, enabled

        hunt = CacheHunt.objects.select_related("event").filter(pk=self.hunt_id).first()
        return hunt is not None and enabled(hunt) and can_manage(user, hunt)

    @database_sync_to_async
    def _can_join(self, user):
        """Hunt hosts and members with an active registration may connect."""
        from crush_lu.ios_app_utils import ios_cache_suppressed_scope
        from crush_lu.models.crush_cache import CacheHunt, CacheTeamMember
        from crush_lu.models.events import SEAT_HOLDING_STATUSES
        from crush_lu.services import cache_access

        if ios_cache_suppressed_scope(self.scope):
            return False
        hunt = CacheHunt.objects.select_related("event").filter(pk=self.hunt_id).first()
        if hunt is None or not cache_access.enabled(hunt):
            return False
        if cache_access.can_manage(user, hunt):
            return True
        if cache_access.production_scope():
            return CacheTeamMember.objects.filter(
                hunt=hunt,
                team__hunt=hunt,
                registration__in=cache_access.eligible_registrations(hunt, user),
            ).exists()
        return CacheTeamMember.objects.filter(
            hunt_id=self.hunt_id,
            registration__user=user,
            registration__status__in=SEAT_HOLDING_STATUSES,
        ).exists()

    @database_sync_to_async
    def _cache_is_host(self, user):
        return self._is_hunt_host(user)

    @database_sync_to_async
    def _initial_state(self):
        from crush_lu.models.crush_cache import CacheHunt
        from crush_lu.services.cache_rotations import notification_deadlines

        hunt = CacheHunt.objects.filter(pk=self.hunt_id).first()
        if not hunt:
            return None, []
        return {
            "status": hunt.status,
            "leaderboard": hunt.get_serialized_leaderboard(),
        }, notification_deadlines(hunt)
