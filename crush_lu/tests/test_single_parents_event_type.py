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
