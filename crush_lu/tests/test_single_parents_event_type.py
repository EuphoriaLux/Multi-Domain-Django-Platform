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
