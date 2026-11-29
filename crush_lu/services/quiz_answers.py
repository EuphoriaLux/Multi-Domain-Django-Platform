"""Shared table answers for scoreless evenings (Single Parents Night).

Each table agrees on one answer per question and types it on a phone. The
host sees the answers come in and can put them on the projector, where the
coach reads them out to the room. Nothing is graded.

Quiz Night never reaches this module: every entry point refuses an event
that keeps quiz scoring (``MeetupEvent.uses_quiz_scoring``).
"""

from django.db import transaction

from crush_lu.models.quiz import QuizEvent, TableAnswer


def _quiz(quiz_id):
    return QuizEvent.objects.select_related("event", "current_round").get(id=quiz_id)


def answers_for_question(quiz, question):
    """Every table's answer to ``question``, by table number."""
    if question is None:
        return []
    return [
        {
            "table_id": a.table_id,
            "table_number": a.table.table_number,
            "text": a.text,
        }
        for a in TableAnswer.objects.filter(quiz=quiz, question=question)
        .select_related("table")
        .order_by("table__table_number")
    ]


def answers_are_shown(quiz, question):
    return question is not None and quiz.answers_shown_question_id == question.id


def submit_table_answer(quiz_id, user_id, question_id, text):
    """Save the answer of ``user_id``'s current table to the live question.

    Returns ``{"error": str}`` when refused, otherwise the saved answer plus
    ``shown`` (whether the projector currently shows this question's answers,
    so the caller can refresh it).
    """
    from crush_lu.services.quiz_rotation import get_current_assignment

    try:
        quiz = _quiz(quiz_id)
    except QuizEvent.DoesNotExist:
        return {"error": "Quiz not found."}

    if quiz.event.uses_quiz_scoring:
        return {"error": "Table answers are not used in this event."}
    if not quiz.is_active:
        return {"error": "The evening is not running."}

    question = quiz.get_current_question()
    if question is None or question.id != question_id:
        return {"error": "This question is no longer open."}

    if not isinstance(text, str):
        return {"error": "Invalid answer."}
    text = " ".join(text.split())
    if not text:
        return {"error": "Write an answer first."}
    if len(text) > TableAnswer.MAX_LENGTH:
        return {"error": "That answer is too long."}

    assignment = get_current_assignment(quiz, user_id)
    if not assignment:
        return {"error": "You are not seated at a table."}

    with transaction.atomic():
        answer, _created = TableAnswer.objects.update_or_create(
            table_id=assignment["table_id"],
            question=question,
            defaults={"quiz": quiz, "text": text, "submitted_by_id": user_id},
        )

    return {
        "question_id": question.id,
        "table_id": answer.table_id,
        "table_number": assignment["table_number"],
        "text": answer.text,
        "shown": answers_are_shown(quiz, question),
    }


def set_answers_shown(quiz_id, show):
    """Put the live question's table answers on the projector, or take them off.

    Returns ``{"error": str}`` when refused, otherwise the broadcast payload:
    ``{"question_id", "shown", "answers"}``.
    """
    try:
        quiz = _quiz(quiz_id)
    except QuizEvent.DoesNotExist:
        return {"error": "Quiz not found."}

    if quiz.event.uses_quiz_scoring:
        return {"error": "Table answers are not used in this event."}
    if not quiz.is_active:
        return {"error": "The evening is not running."}

    question = quiz.get_current_question()
    if question is None:
        return {"error": "No question is open."}

    quiz.answers_shown_question = question if show else None
    quiz.save(update_fields=["answers_shown_question"])

    return {
        "question_id": question.id,
        "shown": bool(show),
        "answers": answers_for_question(quiz, question) if show else [],
    }


def answer_state(quiz, question, table_id=None, host=False):
    """Answer fields for the ``quiz.state`` payload of one connection.

    Everyone learns whether the answers are on the screen (and sees them when
    they are). Before that, the host sees every table's answer and a player
    sees only their own table's.
    """
    if question is None or quiz.event.uses_quiz_scoring:
        return {}
    shown = answers_are_shown(quiz, question)
    answers = answers_for_question(quiz, question)
    data = {"answers_shown": shown}
    if shown or host:
        data["answers"] = answers
    if table_id:
        mine = next((a for a in answers if a["table_id"] == table_id), None)
        data["my_table_answer"] = mine["text"] if mine else ""
    return data
