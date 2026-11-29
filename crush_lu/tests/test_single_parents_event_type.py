# ruff: noqa: F811
"""Single Parents Night: a new event type played on the quiz-table machinery.

The format (tables of 2 men + 2 women, women rotating each round, questions
on the projector) is exactly what the quiz night already runs, so the type
opts into it through ``MeetupEvent.uses_table_rotation`` instead of copying
the ``event_type == "quiz_night"`` checks.
"""

import pytest
from asgiref.sync import async_to_sync
from django.utils import timezone

from crush_lu.models import MeetupEvent
from crush_lu.services.quiz_rotation import check_can_rotate
from crush_lu.tests.test_quiz import (  # noqa: F401
    _grant_consent,
    coach_user,
    quiz_event,
)
from crush_lu.tests.test_quiz_host_safety import (  # noqa: F401
    _consumer,
    _keep_test_connection_open,
    _score_all,
    running,
)
from hub.models import OFFER_EVENT_TYPE_CHOICES


def _set_type(quiz, event_type):
    quiz.event.event_type = event_type
    quiz.event.save(update_fields=["event_type"])


class TestEventTypeChoice:
    def test_single_parents_is_a_choice(self):
        assert ("single_parents", "Single Parents Night") in (
            MeetupEvent.EVENT_TYPE_CHOICES
        )

    def test_hub_offer_choices_stay_in_sync(self):
        assert OFFER_EVENT_TYPE_CHOICES == MeetupEvent.EVENT_TYPE_CHOICES

    @pytest.mark.parametrize(
        "event_type,expected",
        [
            ("quiz_night", True),
            ("single_parents", True),
            ("speed_dating", False),
            ("mixer", False),
            ("wine_tasting", False),
        ],
    )
    def test_uses_table_rotation(self, event_type, expected):
        assert MeetupEvent(event_type=event_type).uses_table_rotation is expected


@pytest.mark.django_db
class TestQuizMachineryForSingleParents:
    def test_quiz_join_available_during_event(self, running):
        quiz, *_ = running
        _set_type(quiz, "single_parents")
        event = quiz.event
        event.date_time = timezone.now() - timezone.timedelta(minutes=30)
        event.save(update_fields=["date_time"])
        assert event.quiz_join_available is True

    def test_state_reports_table_rotation(self, running):
        quiz, *_ = running
        _set_type(quiz, "single_parents")
        state = async_to_sync(_consumer(quiz).get_quiz_state)()
        assert state["table_rotation"] is True
        assert state["event_type"] == "single_parents"

    def test_round_complete_derived_like_quiz_night(self, running):
        quiz, _rounds, questions, tables = running
        _set_type(quiz, "single_parents")
        quiz.current_question_index = 1
        quiz.save()
        _score_all(quiz, questions[1], tables)

        state = async_to_sync(_consumer(quiz).get_quiz_state)()
        assert state["round_complete"] is True

    def test_round_gate_applies(self, running):
        quiz, _rounds, questions, tables = running
        _set_type(quiz, "single_parents")
        # Nothing scored yet: the gate reports the round as not complete
        # instead of skipping it as it does for non-rotation events.
        assert check_can_rotate(quiz.id) != {}

    def test_round_gate_skipped_for_other_types(self, running):
        quiz, *_ = running
        _set_type(quiz, "mixer")
        assert check_can_rotate(quiz.id) == {}


# ---------------------------------------------------------------------------
# Scoreless evening: Single Parents Night drops grading, points and the
# leaderboard. Every assertion is paired with the quiz night behaviour, which
# must stay exactly as it was.
# ---------------------------------------------------------------------------


class TestUsesQuizScoring:
    @pytest.mark.parametrize(
        "event_type,expected",
        [
            ("quiz_night", True),
            ("single_parents", False),
            ("speed_dating", True),
            ("mixer", True),
            ("crush_cache", True),
        ],
    )
    def test_only_single_parents_is_scoreless(self, event_type, expected):
        assert MeetupEvent(event_type=event_type).uses_quiz_scoring is expected


@pytest.mark.django_db
class TestScorelessServerGates:
    def test_next_advances_without_scoring_on_single_parents(self, running):
        quiz, *_ = running
        _set_type(quiz, "single_parents")

        outcome = async_to_sync(_consumer(quiz).advance_question)()

        assert outcome["question"]["index"] == 1
        quiz.refresh_from_db()
        assert quiz.current_question_index == 1

    def test_next_still_refused_unscored_on_quiz_night(self, running):
        quiz, *_ = running
        _set_type(quiz, "quiz_night")

        outcome = async_to_sync(_consumer(quiz).advance_question)()

        assert "scored" in outcome["error"]
        quiz.refresh_from_db()
        assert quiz.current_question_index == 0

    def test_round_completes_without_scoring_on_single_parents(self, running):
        quiz, *_ = running
        _set_type(quiz, "single_parents")
        quiz.current_question_index = 1
        quiz.save()

        consumer = _consumer(quiz)
        assert async_to_sync(consumer.advance_question)() == {"round_complete": True}
        assert async_to_sync(consumer.get_quiz_state)()["round_complete"] is True
        assert check_can_rotate(quiz.id) == {}

    def test_quiz_night_round_still_needs_last_question_scored(self, running):
        quiz, _rounds, questions, tables = running
        _set_type(quiz, "quiz_night")
        quiz.current_question_index = 1
        quiz.save()

        consumer = _consumer(quiz)
        assert "error" in async_to_sync(consumer.advance_question)()
        assert async_to_sync(consumer.get_quiz_state)()["round_complete"] is False
        assert "error" in check_can_rotate(quiz.id)

        _score_all(quiz, questions[1], tables)
        assert async_to_sync(consumer.advance_question)() == {"round_complete": True}
        assert check_can_rotate(quiz.id) == {}

    @pytest.mark.parametrize(
        "event_type,expected", [("quiz_night", True), ("single_parents", False)]
    )
    def test_state_reports_scoring(self, running, event_type, expected):
        quiz, *_ = running
        _set_type(quiz, event_type)
        state = async_to_sync(_consumer(quiz).get_quiz_state)()
        assert state["scoring"] is expected


@pytest.mark.django_db
class TestScorelessPages:
    """The host, phone and screen pages hide score pieces only when scoreless."""

    def _pages(self, client, quiz, coach_user):
        from crush_lu.models import EventRegistration

        EventRegistration.objects.get_or_create(
            event=quiz.event, user=coach_user, defaults={"status": "attended"}
        )
        client.force_login(coach_user)
        eid = quiz.event_id
        return {
            "host": client.get(f"/en/events/{eid}/quiz/coach/"),
            "phone": client.get(f"/en/events/{eid}/quiz/"),
            "screen": client.get(f"/en/quiz/{eid}/display/"),
        }

    def test_quiz_night_pages_unchanged(self, client, quiz_event, coach_user):
        _set_type(quiz_event, "quiz_night")
        pages = self._pages(client, quiz_event, coach_user)
        for name, resp in pages.items():
            assert resp.status_code == 200, name
            html = resp.content.decode()
            assert "quiz-scoreless-hide" not in html, name
        assert 'data-scoring="true"' in pages["host"].content.decode()
        assert "Quiz Host Panel" in pages["host"].content.decode()
        assert "Start Quiz" in pages["host"].content.decode()
        assert "Live Quiz" in pages["phone"].content.decode()
        assert "Crush Quiz Night" in pages["screen"].content.decode()

    def test_single_parents_pages_hide_scoring(self, client, quiz_event, coach_user):
        _set_type(quiz_event, "single_parents")
        pages = self._pages(client, quiz_event, coach_user)
        for name, resp in pages.items():
            assert resp.status_code == 200, name
            assert "quiz-scoreless-hide" in resp.content.decode(), name
        host = pages["host"].content.decode()
        assert 'data-scoring="false"' in host
        assert "Evening Host Panel" in host
        assert "Start the evening" in host
        assert "Quiz Host Panel" not in host
        assert "Live evening" in pages["phone"].content.decode()
        assert 'data-scoring="false"' in pages["screen"].content.decode()


# ---------------------------------------------------------------------------
# Shared table answers: on a Single Parents Night each table sends one answer
# per question, the host sees them come in and can put them on the screen.
# Quiz Night refuses all of it.
# ---------------------------------------------------------------------------


def _seat(table, username):
    from django.contrib.auth import get_user_model

    from crush_lu.models import QuizTableMembership

    user = get_user_model().objects.create_user(
        username=username, email=f"{username}@example.com", password="x"
    )
    QuizTableMembership.objects.create(table=table, user=user)
    return user


def _player(quiz, user, table):
    from unittest.mock import AsyncMock

    consumer = _consumer(quiz)
    consumer.send_json = AsyncMock()
    consumer.table_group = f"quiz_{quiz.id}_table_{table.id}"
    return consumer


@pytest.mark.django_db
class TestTableAnswers:
    def test_table_answer_saved_and_sent_to_host_and_table(self, running):
        from crush_lu.models import TableAnswer

        quiz, _rounds, questions, tables = running
        _set_type(quiz, "single_parents")
        user = _seat(tables[0], "solo_a")
        consumer = _player(quiz, user, tables[0])

        async_to_sync(consumer.handle_submit_table_answer)(
            user, {"question_id": questions[0].id, "text": "  Un pique-nique  "}
        )

        answer = TableAnswer.objects.get(table=tables[0], question=questions[0])
        assert answer.text == "Un pique-nique"
        assert answer.submitted_by == user
        groups = [c.args[0] for c in consumer.channel_layer.group_send.await_args_list]
        assert groups == [
            f"quiz_{quiz.id}_host",
            f"quiz_{quiz.id}_table_{tables[0].id}",
        ]
        # Never to the whole room (or the projector) before the reveal
        assert f"quiz_{quiz.id}" not in groups
        consumer.send_error.assert_not_awaited()

    def test_tablemate_edit_replaces_the_answer(self, running):
        from crush_lu.models import TableAnswer

        quiz, _rounds, questions, tables = running
        _set_type(quiz, "single_parents")
        a = _seat(tables[0], "solo_a")
        b = _seat(tables[0], "solo_b")
        for user, text in ((a, "Cinéma"), (b, "Karaoké")):
            async_to_sync(_player(quiz, user, tables[0]).handle_submit_table_answer)(
                user, {"question_id": questions[0].id, "text": text}
            )

        answers = TableAnswer.objects.filter(question=questions[0])
        assert [x.text for x in answers] == ["Karaoké"]

    def test_quiz_night_refuses_table_answers(self, running):
        from crush_lu.models import TableAnswer

        quiz, _rounds, questions, tables = running
        _set_type(quiz, "quiz_night")
        user = _seat(tables[0], "quizzer")
        consumer = _player(quiz, user, tables[0])

        async_to_sync(consumer.handle_submit_table_answer)(
            user, {"question_id": questions[0].id, "text": "A"}
        )

        consumer.send_error.assert_awaited_once()
        consumer.channel_layer.group_send.assert_not_awaited()
        assert not TableAnswer.objects.exists()

    @pytest.mark.parametrize(
        "payload",
        [
            {"text": "x"},  # no question
            {"question_id": "1", "text": "x"},  # wrong type
            {"text": "   "},  # blank
            {"text": "x" * 281},  # too long
            {"question_index": 1, "text": "x"},  # not the live question
        ],
    )
    def test_invalid_answers_are_refused(self, running, payload):
        from crush_lu.models import TableAnswer

        quiz, _rounds, questions, tables = running
        _set_type(quiz, "single_parents")
        user = _seat(tables[0], "solo_a")
        payload = dict(payload)
        if "question_index" in payload:
            payload["question_id"] = questions[payload.pop("question_index")].id
        elif "question_id" not in payload and payload["text"] != "x":
            payload["question_id"] = questions[0].id
        consumer = _player(quiz, user, tables[0])

        async_to_sync(consumer.handle_submit_table_answer)(user, payload)

        consumer.send_error.assert_awaited_once()
        assert not TableAnswer.objects.exists()

    def test_unseated_user_cannot_answer(self, running):
        from django.contrib.auth import get_user_model

        quiz, _rounds, questions, tables = running
        _set_type(quiz, "single_parents")
        user = get_user_model().objects.create_user(username="walkin", password="x")
        consumer = _player(quiz, user, tables[0])

        async_to_sync(consumer.handle_submit_table_answer)(
            user, {"question_id": questions[0].id, "text": "hello"}
        )

        consumer.send_error.assert_awaited_once()

    def test_show_answers_broadcasts_to_the_room(self, running):
        from crush_lu.models import TableAnswer

        quiz, _rounds, questions, tables = running
        _set_type(quiz, "single_parents")
        TableAnswer.objects.create(
            quiz=quiz, table=tables[1], question=questions[0], text="Titanic"
        )
        TableAnswer.objects.create(
            quiz=quiz, table=tables[0], question=questions[0], text="Grease"
        )
        consumer = _consumer(quiz)

        async_to_sync(consumer.handle_answers_shown)(True)

        group, message = consumer.channel_layer.group_send.await_args.args
        assert group == f"quiz_{quiz.id}"
        assert message["type"] == "quiz.answers_shown"
        data = message["data"]
        assert data["shown"] is True
        assert data["question_id"] == questions[0].id
        assert [(a["table_number"], a["text"]) for a in data["answers"]] == [
            (1, "Grease"),
            (2, "Titanic"),
        ]
        quiz.refresh_from_db()
        assert quiz.answers_shown_question_id == questions[0].id

        async_to_sync(consumer.handle_answers_shown)(False)
        quiz.refresh_from_db()
        assert quiz.answers_shown_question_id is None

    def test_quiz_night_cannot_show_answers(self, running):
        quiz, *_ = running
        _set_type(quiz, "quiz_night")
        consumer = _consumer(quiz)

        async_to_sync(consumer.handle_answers_shown)(True)

        consumer.send_error.assert_awaited_once()
        consumer.channel_layer.group_send.assert_not_awaited()

    def test_edit_while_shown_refreshes_the_screen(self, running):
        quiz, _rounds, questions, tables = running
        _set_type(quiz, "single_parents")
        quiz.answers_shown_question = questions[0]
        quiz.save(update_fields=["answers_shown_question"])
        user = _seat(tables[0], "solo_a")
        consumer = _player(quiz, user, tables[0])

        async_to_sync(consumer.handle_submit_table_answer)(
            user, {"question_id": questions[0].id, "text": "Late idea"}
        )

        group, message = consumer.channel_layer.group_send.await_args.args
        assert group == f"quiz_{quiz.id}"
        assert message["data"]["answers"][0]["text"] == "Late idea"

    def test_answer_state_per_viewer(self, running):
        from crush_lu.models import TableAnswer

        quiz, _rounds, questions, tables = running
        _set_type(quiz, "single_parents")
        player = _seat(tables[0], "solo_a")
        TableAnswer.objects.create(
            quiz=quiz, table=tables[0], question=questions[0], text="Ours"
        )
        TableAnswer.objects.create(
            quiz=quiz, table=tables[1], question=questions[0], text="Theirs"
        )
        consumer = _consumer(quiz)

        host = async_to_sync(consumer.get_answer_state)(None, host=True)
        assert host["answers_shown"] is False
        assert len(host["answers"]) == 2

        mine = async_to_sync(consumer.get_answer_state)(player.id)
        assert mine["my_table_answer"] == "Ours"
        assert "answers" not in mine  # other tables stay hidden

        screen = async_to_sync(consumer.get_answer_state)()
        assert screen == {"answers_shown": False}

        quiz.answers_shown_question = questions[0]
        quiz.save(update_fields=["answers_shown_question"])
        screen = async_to_sync(consumer.get_answer_state)()
        assert screen["answers_shown"] is True
        assert len(screen["answers"]) == 2

        # Next question: the earlier reveal no longer applies
        quiz.current_question_index = 1
        quiz.save(update_fields=["current_question_index"])
        assert async_to_sync(consumer.get_answer_state)() == {"answers_shown": False}

    def test_seated_coach_gets_their_table_answer_back(self, running):
        from crush_lu.models import TableAnswer

        quiz, _rounds, questions, tables = running
        _set_type(quiz, "single_parents")
        coach = _seat(tables[1], "seated_coach")
        TableAnswer.objects.create(
            quiz=quiz, table=tables[1], question=questions[0], text="Ours"
        )
        consumer = _consumer(quiz)

        state = async_to_sync(consumer.get_answer_state)(coach.id, host=True)
        assert state["my_table_answer"] == "Ours"
        assert len(state["answers"]) == 1

    def test_answer_state_empty_on_quiz_night(self, running):
        quiz, *_ = running
        _set_type(quiz, "quiz_night")
        consumer = _consumer(quiz)
        assert async_to_sync(consumer.get_answer_state)(None, host=True) == {}

    def test_reset_with_clear_scores_drops_answers(self, running):
        from crush_lu.models import TableAnswer
        from crush_lu.services.quiz_rotation import reset_quiz_to_draft

        quiz, _rounds, questions, tables = running
        _set_type(quiz, "single_parents")
        TableAnswer.objects.create(
            quiz=quiz, table=tables[0], question=questions[0], text="x"
        )
        quiz.answers_shown_question = questions[0]
        quiz.status = "paused"
        quiz.save()

        reset_quiz_to_draft(quiz, clear_scores=True)

        quiz.refresh_from_db()
        assert quiz.answers_shown_question is None
        assert not TableAnswer.objects.exists()


@pytest.mark.django_db
class TestTableAnswerPages:
    def test_answer_ui_only_on_single_parents(self, client, quiz_event, coach_user):
        pages = TestScorelessPages()._pages(client, quiz_event, coach_user)
        for resp in pages.values():
            html = resp.content.decode()
            assert "submitGroupAnswer" not in html
            assert "showAnswers" not in html
            assert "isAnswers" not in html

    def test_answer_ui_on_single_parents(self, client, quiz_event, coach_user):
        _set_type(quiz_event, "single_parents")
        pages = TestScorelessPages()._pages(client, quiz_event, coach_user)
        assert "submitGroupAnswer" in pages["phone"].content.decode()
        assert "showAnswers" in pages["host"].content.decode()
        assert "isAnswers" in pages["screen"].content.decode()


@pytest.mark.django_db
class TestJoinButtonWording:
    """The live 'Join' button on the event page names the evening, not a quiz."""

    def _event_page(self, client, quiz, coach_user, event_type):
        from crush_lu.models import EventRegistration

        _set_type(quiz, event_type)
        event = quiz.event
        event.date_time = timezone.now() - timezone.timedelta(minutes=30)
        event.save(update_fields=["date_time"])
        EventRegistration.objects.update_or_create(
            event=event, user=coach_user, defaults={"status": "attended"}
        )
        client.force_login(coach_user)
        resp = client.get(f"/en/events/{event.id}/")
        assert resp.status_code == 200
        return resp.content.decode()

    def test_quiz_night_keeps_join_quiz(self, client, quiz_event, coach_user):
        html = self._event_page(client, quiz_event, coach_user, "quiz_night")
        assert "Join Quiz" in html
        assert "Join the evening" not in html

    def test_single_parents_says_join_the_evening(self, client, quiz_event, coach_user):
        html = self._event_page(client, quiz_event, coach_user, "single_parents")
        assert "Join the evening" in html
        assert "Join Quiz" not in html
