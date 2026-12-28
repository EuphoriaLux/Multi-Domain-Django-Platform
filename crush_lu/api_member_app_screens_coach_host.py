"""The host panel of a quiz night as a screen of the member app.

The page and the guests' phones talk through a WebSocket (``consumers.QuizConsumer``).
The app listens to it too, but only to know when to ask for this screen again; what
the host taps comes by HTTP, and the consumer's own code runs it. So a quiz can be
hosted from the page and from the app at the same time.
"""

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.core.cache import cache
from django.urls import reverse
from django.utils.translation import gettext as _

from .api_member_app import _refused
from .api_member_app_coach import answer_json, ask, here
from .api_member_app_form import question_json, section_json
from .api_member_app_screens import (
    act,
    buttons,
    card,
    done,
    fold,
    follow,
    form,
    heading,
    labels,
    page,
    panel,
    quiz_media,
    row,
    rows,
    scores,
    screen,
    text,
    to,
    tools,
)
from .consumers import QuizConsumer


class _Host(QuizConsumer):
    """What a host's WebSocket does, for one request."""

    def __init__(self, user, quiz):
        super().__init__()
        self.scope = {"user": user}
        self.quiz_id = quiz.pk
        self.quiz_group = f"quiz_{quiz.pk}"
        self.host_group = f"quiz_{quiz.pk}_host"
        self.table_group = None
        self.is_display = False
        self.channel_layer = get_channel_layer()
        self.channel_name = ""
        self.has_ended_round = False
        self._said = []

    async def send_json(self, content, close=False):
        self._said.append(content)

    async def advance_question(self):
        outcome = await super().advance_question()
        self.has_ended_round = bool(outcome and outcome.get("round_complete"))
        return outcome

    async def do(self, action):
        """Returns what the page would show the host."""
        self._total_tables = await self._get_total_tables()
        await self.receive_json(action)
        return " ".join(
            answer["data"]["message"]
            for answer in self._said
            if answer["type"] == "quiz.error"
        )

    async def now(self):
        """What a page gets when it connects."""
        state = await self.get_quiz_state()
        state["leaderboard"] = (await self.get_leaderboard())["tables"]
        state.update(await self.get_answer_state(host=True))
        return state


# --------------------------------------------------------------------------
# What the host taps
# --------------------------------------------------------------------------


@screen("quiz_coach")
def host_panel(request, data, event_id):
    # The page decides who may host.
    shown = ask(request, None)
    if not hasattr(shown, "context_data"):
        return follow(request, shown)
    shown = shown.context_data
    quiz = shown["quiz"]
    if data is None:
        return _panel(request, shown)
    action = data.pop("action", None)
    if action == "seat":
        return _by_api(request, "api_quiz_assign_table", quiz, data)
    if action == "fewer_tables":
        return _fewer_tables(request, shown, data)
    if action == "rehearsal_reset":
        return _by_api(request, "api_quiz_rehearsal_reset", quiz, {})
    if action == "rehearsal_guests":
        return _by_api(request, "api_quiz_rehearsal_add_guests", quiz, {"count": 8})

    host = _Host(request.user, quiz)
    words = async_to_sync(host.do)({"action": action, **data})
    _remember_the_break(quiz, action, host)
    return done(words)


def _by_api(request, url_name, quiz, data):
    answer = ask(request, data, path=reverse(url_name, args=[quiz.pk]))
    said = answer_json(answer)
    if answer.status_code >= 400:
        return _refused("refused", said.get("error"))
    return done(" ".join(said.get("warnings") or []))


def _break_key(quiz):
    return f"member_app_quiz_break_{quiz.pk}"


def _remember_the_break(quiz, action, host):
    """After the last question of a round the guests see a break as soon as the host
    goes on, and only then can the tables rotate. Nothing in the database says that
    the host has gone on: a page knows it from the broadcast, this screen from
    here."""
    if action == "start_quiz":
        cache.delete(_break_key(quiz))
    elif host.has_ended_round:
        cache.set(_break_key(quiz), quiz.current_round_id, 6 * 60 * 60)


# --------------------------------------------------------------------------
# The panel
# --------------------------------------------------------------------------


def _panel(request, shown, *plan):
    quiz = shown["quiz"]
    state = async_to_sync(_Host(request.user, quiz).now)()
    scoreless = shown["is_scoreless"]
    is_draft = state["status"] == "draft"
    is_break = _is_break(quiz, state)
    question = None if is_break else state.get("question")
    title = _("Evening Host Panel") if scoreless else _("Quiz Host Panel")
    return page(
        title,
        heading(title),
        text(shown["event"].title, quiet=True),
        _state(state),
        shown["rotation_warnings"]
        and card(
            _("Rotation capacity warnings"),
            "\n".join(map(str, shown["rotation_warnings"])),
            "warning",
        ),
        *_what_is_over(state, is_break, scoreless),
        question and _question(state, question, scoreless),
        question and scoreless and _answers(request, state),
        question
        and shown["is_quiz_night"]
        and not scoreless
        and _scoring(request, shown, state, question),
        *_controls(request, shown, state, is_break),
        *plan,
        _standings(state),
        _rounds(state, is_break, scoreless, is_draft),
        shown["is_quiz_night"] and _tables(request, shown, is_draft),
        refresh=10,
        socket=f"/ws/quiz/{quiz.pk}/",
    )


def _is_break(quiz, state):
    if "question" in state:
        return bool(
            state["round_complete"]
            and cache.get(_break_key(quiz)) == state["current_round"]["id"]
        )
    # Not before the first question of a round.
    return state["status"] == "active" and state["question_index"] > 0


def _state(state):
    words = {
        "draft": (_("Draft"), "muted"),
        "active": (_("Active"), "success"),
        "paused": (_("Paused"), "warning"),
        "finished": (_("Finished"), "muted"),
    }
    now = state["current_round"]
    return labels(
        words[state["status"]], now and now["is_bonus"] and ("BONUS x2", "info")
    )


def _what_is_over(state, is_break, scoreless):
    if state["status"] == "finished":
        yield card(
            _("Evening complete!") if scoreless else _("Quiz Complete!"),
            (
                _(
                    "The last round is done. Thank the guests and invite them to "
                    "connect afterwards."
                )
                if scoreless
                else _("This quiz has ended. Final results are shown below.")
            ),
            "success",
        )
    if is_break:
        yield card(
            _("Round Complete!"),
            (
                _("Rotate the tables, then start the next theme.")
                if scoreless
                else _(
                    "Score any remaining tables, then rotate or select the next round."
                )
            ),
        )


def _question(state, question, scoreless):
    correct = question.get("correct_answer") or ", ".join(
        choice["text"]
        for choice in question.get("choices_with_answers", [])
        if choice.get("is_correct")
    )
    if scoreless:
        correct = ""
    return panel(
        "",
        text(
            f"Q{state['index'] + 1} / {state['total']} · "
            f"{state['current_round']['title']}",
            quiet=True,
        ),
        heading(question["text"], small=True),
        quiz_media(question["media"]),
        correct and text(_("Correct Answer"), quiet=True),
        text(correct),
    )


def _answers(request, state):
    answers = state["answers"]
    is_shown = state["answers_shown"]
    return panel(
        f"{_('Table answers')} · {len(answers)} / {state['total_tables']}",
        rows(
            *(
                row(f"{_('Table')} {answer['table_number']}", answer["text"])
                for answer in answers
            )
        )
        or text(
            _(
                "Each table sends one answer from a phone. They appear here as they "
                "come in."
            ),
            quiet=True,
        ),
        buttons(
            act(
                request,
                (
                    _("Back to the question on the screen")
                    if is_shown
                    else _("Show answers on the screen")
                ),
                "second",
                action="hide_answers" if is_shown else "show_answers",
            )
        ),
    )


def _scoring(request, shown, state, question):
    states = state["scored_tables"]
    return scores(
        f"{_('Score Tables')} · {state['scored_count']} / {state['total_tables']}",
        _(
            "Mark each table correct or wrong. Results reveal when all tables are "
            "scored."
        ),
        [
            {
                "id": table.pk,
                "title": f"T{table.table_number}",
                "isScored": str(table.pk) in states,
                # Nobody is told before all tables have a score.
                "isCorrect": (
                    None
                    if state["scored_count"] < state["total_tables"]
                    else states.get(str(table.pk))
                ),
                "yes": _("Mark Table %(table_number)s correct")
                % {"table_number": table.table_number},
                "no": _("Mark Table %(table_number)s wrong")
                % {"table_number": table.table_number},
            }
            for table in shown["tables"]
        ],
        act(request, "", action="score_table", question_id=question["id"]),
        held=_("Revealing in {n}s"),
        undo=_("Undo"),
    )


def _controls(request, shown, state, is_break):
    status = state["status"]
    scoreless = shown["is_scoreless"]
    has_next = any(item["status"] == "upcoming" for item in state["rounds"])
    is_scored = (
        scoreless
        or not shown["is_quiz_night"]
        or "question" not in state
        or 0 < state["total_tables"] <= state["scored_count"]
    )

    def button(words, action, look=None, ask=None, **more):
        return act(request, words, look, ask, action=action, **more)

    def sure(words, question):
        return (words, question, words)

    yield buttons(
        status == "active"
        and not is_break
        and is_scored
        and button(_("Next Question"), "next_question"),
        status == "draft"
        and button(
            _("Start the evening") if scoreless else _("Start Quiz"), "start_quiz"
        ),
        status == "paused"
        and button(
            _("Resume the evening") if scoreless else _("Resume Quiz"), "resume_quiz"
        ),
        is_break
        and shown["is_quiz_night"]
        and has_next
        and button(_("Rotate Tables"), "rotate"),
    )
    yield tools(
        button(_("Leaderboard"), "show_leaderboard"),
        status == "active" and button(_("Pause"), "pause_quiz"),
    )
    end = _("End the evening") if scoreless else _("End Quiz")
    reopen = _("Reopen the evening") if scoreless else _("Reopen Quiz")
    reset = _("Reset the evening") if scoreless else _("Reset Quiz (clears scores)")
    yield buttons(
        status in ("active", "paused")
        and button(end, "end_quiz", "danger", sure(end, _("Confirm End?"))),
        status == "finished"
        and button(reopen, "reopen_quiz", "second", sure(reopen, _("Confirm reopen?"))),
        status == "finished"
        and button(
            reset,
            "reset_quiz",
            "danger",
            sure(reset, _("Confirm — wipe scores and reset?")),
            clear_scores=True,
        ),
    )
    if shown["rehearsal_enabled"]:
        # Only on the test server, and there only in English.
        again = "Rehearsal: reset and re-seat"
        yield tools(
            button(
                again,
                "rehearsal_reset",
                ask=sure(again, "Confirm — wipe everything?"),
            ),
            button("Rehearsal: add 8 test guests", "rehearsal_guests"),
        )


def _standings(state):
    tables = state["leaderboard"]
    return fold(
        _("Current Standings"),
        rows(
            *(
                row(
                    f"#{place} {_('Table')} {table['table_number']}",
                    note=f"{table['total_score']} {_('pts')}",
                )
                for place, table in enumerate(tables, 1)
            )
        )
        or text(
            _("Standings will appear after the first question is scored."), quiet=True
        ),
        is_open=state["status"] == "finished",
    )


def _rounds(state, is_break, scoreless, is_draft):
    notes = {"current": f"▶ {_('NOW')}", "done": f"✓ {_('DONE')}"}
    items, over = [], 0
    for number, item in enumerate(state["rounds"], 1):
        status = item["status"]
        if status == "current" and (is_break or state["status"] == "finished"):
            status = "done"
        over += status == "done"
        about = f"{item['question_count']} {_('questions')}"
        if not scoreless:
            about += f" · {item['time_per_question']}s"
        if item["is_bonus"]:
            about += " · BONUS x2"
        items.append(row(f"{number}. {item['title']}", about, notes.get(status, "")))
    return fold(
        f"{_('Rounds')} · {over} / {len(items)} {_('complete')}",
        rows(*items),
        is_open=is_draft,
    )


# --------------------------------------------------------------------------
# Who sits where
# --------------------------------------------------------------------------


def _roles():
    return {"anchor": f"📌 {_('Anchor')}", "rotator": f"🔄 {_('Rotator')}"}


def _tables(request, shown, is_draft):
    from .views_quiz import _get_table_members_json

    tables = _get_table_members_json(shown["quiz"], shown["round_number"])
    return fold(
        _("Table Setup"),
        *_without_a_table(request, shown),
        is_draft
        and tools(
            act(
                request,
                _("Consolidate Tables (after no-shows)"),
                action="fewer_tables",
            )
        ),
        rows(*(_table(request, table, tables) for table in tables)),
        is_open=is_draft,
    )


def _table(request, table, tables):
    number, members = table["table_number"], table["members"]
    roles = _roles()
    # As on the page: only the last one, and only when nobody sits there.
    may_go = table is tables[-1] and not members and len(tables) > 2
    dissolve = _("Dissolve table")
    return row(
        f"{_('Table')} {number}",
        "\n".join(
            " · ".join(
                filter(None, [member["display_name"], roles.get(member["role"])])
            )
            for member in members
        )
        or _("No members assigned"),
        f"{table['total_score']} {_('pts')}",
        (
            [
                act(
                    request,
                    dissolve,
                    "danger",
                    (dissolve, _("Confirm — dissolve?"), dissolve),
                    action="dissolve_table",
                    table_number=number,
                )
            ]
            if may_go
            else []
        ),
    )


def _table_options(count):
    return [
        {"value": str(number), "label": f"{_('Table')} {number}"}
        for number in range(1, count + 1)
    ]


def _without_a_table(request, shown):
    guests = shown["unassigned_attendees"]
    if not guests:
        return
    roles = _roles()
    yield form(
        [
            section_json(
                _("Unassigned attendees"),
                _(
                    "These people are checked in but have no table. Pick a destination "
                    "for each."
                ),
                question_json(
                    "user_id",
                    "choice",
                    "",
                    str(guests[0]["user_id"]),
                    options=[
                        {
                            "value": str(guest["user_id"]),
                            "label": " · ".join(
                                filter(
                                    None,
                                    [guest["display_name"], roles.get(guest["role"])],
                                )
                            ),
                        }
                        for guest in guests
                    ],
                ),
                question_json(
                    "table_number",
                    "select",
                    "",
                    "1",
                    options=_table_options(len(shown["table_numbers"])),
                ),
            )
        ],
        act(request, _("Assign"), "second", action="seat"),
    )


def _fewer_tables(request, shown, data):
    """First shows the moves, then makes them."""
    quiz = shown["quiz"]
    moves = {
        name.removeprefix("move_"): table
        for name, table in data.items()
        if name.startswith("move_")
    }
    if data.get("apply"):
        return _by_api(
            request,
            "api_quiz_consolidate_tables",
            quiz,
            {
                "apply": True,
                "moves": [
                    {"user_id": int(user), "to_table": int(table)}
                    for user, table in moves.items()
                ],
            },
        )
    answer = ask(
        request,
        {"apply": False},
        path=reverse("api_quiz_consolidate_tables", args=[quiz.pk]),
    )
    plan = answer_json(answer)
    if answer.status_code >= 400:
        return _refused("refused", plan.get("error"))
    return done(show=_panel(request, shown, *_plan(request, plan)))


def _plan(request, plan):
    stay = to(_("Cancel"), here(request), "text", instead=True)
    if not plan["changed"]:
        yield card(
            _("Tables are already consolidated."),
            plan.get("reason") or "",
            "info",
            stay,
        )
        return
    count = plan["new_num_tables"]
    words = _("Reduce {from} → {to} tables. The moves below will run on confirm.")
    words = words.replace("{from}", str(plan["current_num_tables"]))
    yield form(
        [
            section_json(
                words.replace("{to}", str(count)),
                "\n".join(
                    filter(None, [plan.get("reason"), *plan.get("warnings", [])])
                ),
                *(
                    question_json(
                        f"move_{move['user_id']}",
                        "select",
                        f"{move['display_name']}: {_('Table')} {move['from_table']} → "
                        f"({move['role']})",
                        str(move["to_table"]),
                        options=_table_options(count),
                    )
                    for move in plan["moves"]
                ),
            )
        ],
        act(request, _("Confirm and apply"), action="fewer_tables", apply=True),
    )
    yield buttons(stay)
