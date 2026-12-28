"""How a coach sets up the quiz of an event, as screens of the member app: tables,
rounds and questions. See ``api_member_app_coach``."""

import json

from django.utils.translation import gettext as _

from .api_member_app_coach import address, coach_forms, coach_screen, local, tell
from .api_member_app_form import question_json, section_json
from .api_member_app_screens import (
    act,
    buttons,
    card,
    checks,
    form,
    heading,
    labels,
    media,
    notice,
    page,
    panel,
    picture,
    row,
    rows,
    said,
    text,
    to,
    tools,
)
from .views_quiz_config import LANGUAGES

# What a coach writes in each language without being told.
_CHOICE_HINTS = {
    "en": "Choice text...",
    "de": "Antworttext...",
    "fr": "Texte du choix...",
}
_QUESTION_HINTS = {
    "en": "Enter the question in English...",
    "de": "Frage auf Deutsch eingeben...",
    "fr": "Saisir la question en français...",
}
_ANSWER_HINTS = {
    "en": "Expected answer...",
    "de": "Erwartete Antwort...",
    "fr": "Réponse attendue...",
}
_ROUND_HINTS = {
    "de": "z.B. Runde 1: Allgemeinwissen",
    "fr": "ex. Tour 1 : Culture générale",
}


coach_forms(
    "coach_quiz_create",
    "coach_quiz_update_tables",
    "coach_quiz_round_delete",
    "coach_quiz_question_delete",
)


# --------------------------------------------------------------------------
# The quiz
# --------------------------------------------------------------------------


@coach_screen("coach_quiz_config")
def quiz_setup(request, shown, event_id):
    event, quiz = shown["event"], shown["quiz"]
    return page(
        _("Quiz Configuration"),
        heading(_("Quiz Configuration")),
        text(f"{event.title} — {local(event.date_time, 'D, M j, Y')}", quiet=True),
        *(_quiz(request, shown) if quiz else _no_quiz(request, event)),
    )


def _no_quiz(request, event):
    yield notice(
        _("No quiz configured for this event"),
        _("Create a quiz to add rounds and questions."),
    )
    yield form(
        [section_json("", "", _tables_question())],
        tell(request, _("Create Quiz"), address("coach_quiz_create", event.pk)),
    )


def _quiz(request, shown):
    event, quiz, rounds = shown["event"], shown["quiz"], shown["rounds"]
    state = quiz.get_status_display()
    tones = {"active": "success", "paused": "warning", "finished": "muted"}
    yield labels((state, tones.get(quiz.status, "info")))
    yield buttons(to(_("Quiz Host Panel"), address("quiz_coach", event.pk)))
    if quiz.status in ("active", "finished"):
        yield card(
            f"{_('Quiz is')} {state.lower()}",
            _(
                "Editing content is possible, but deleting rounds or questions is "
                "restricted to avoid score inconsistencies."
            ),
            "warning",
        )
    yield text(
        f"{len(rounds)} {_('Rounds')} · {shown['total_questions']} {_('Questions')}"
    )
    if shown["readiness"]:
        yield heading(_("Readiness Check"), small=True)
        yield text(
            _("Verify your quiz is correctly configured before starting."), quiet=True
        )
        yield checks(shown["readiness"])
    yield form(
        [
            section_json(
                _("Table Setup"),
                _(
                    "Set the number of physical tables at the venue. Attendees are "
                    "assigned a table when they check in."
                ),
                _tables_question(quiz.num_tables),
            )
        ],
        tell(
            request,
            _("Update"),
            address("coach_quiz_update_tables", event.pk),
            "second",
        ),
    )
    for number, quiz_round in enumerate(rounds, 1):
        yield _round(request, event, quiz, quiz_round, number)
    if not rounds:
        yield text(_("No rounds yet. Add your first round to get started."), quiet=True)
    yield buttons(to(_("Add Round"), address("coach_quiz_round_add", event.pk)))


def _tables_question(number=None):
    return question_json(
        "num_tables",
        "number",
        _("Number of tables"),
        str(number or ""),
        hint="3",
        max=2,
        help=f"{number} {_('tables ready')}" if number else "",
    )


def _round(request, event, quiz, quiz_round, number):
    questions = list(quiz_round.questions.all())
    may_delete = quiz.status in ("draft", "paused")
    return panel(
        f"{number}. {quiz_round.title}",
        labels(
            (f"{quiz_round.time_per_question}s {_('per question')}", "info"),
            (f"{len(questions)} {_('questions')}", "muted"),
            quiz_round.is_bonus and (_("Bonus"), "warning"),
        ),
        rows(
            *(
                _question(request, event, question, place, may_delete)
                for place, question in enumerate(questions, 1)
            )
        )
        or text(_("No questions yet"), quiet=True),
        tools(
            to(
                _("Add Question"),
                address("coach_quiz_question_add", event.pk, quiz_round.pk),
            ),
            to(_("Edit"), address("coach_quiz_round_edit", event.pk, quiz_round.pk)),
            may_delete
            and _delete(
                request, address("coach_quiz_round_delete", event.pk, quiz_round.pk)
            ),
        ),
    )


def _question(request, event, question, place, may_delete):
    edit = address("coach_quiz_question_edit", event.pk, question.pk)
    actions = [to(_("Edit"), edit, "second")]
    if may_delete:
        actions.append(
            _delete(
                request, address("coach_quiz_question_delete", event.pk, question.pk)
            )
        )
    about = [question.get_question_type_display()]
    if question.media_kind != "none":
        about.append(question.get_media_kind_display())
    return row(
        f"{place}. {question.text}",
        " · ".join(map(str, about)),
        f"{question.points} {_('pts')}",
        actions,
    )


def _delete(request, path):
    delete = _("Delete")
    return tell(request, delete, path, "danger", ask=(delete, _("Sure?"), _("Yes")))


def _mistake(request):
    """What the page says above the form that it shows again."""
    return said(request) or None if request.method == "POST" else None


# --------------------------------------------------------------------------
# A round
# --------------------------------------------------------------------------


@coach_screen("coach_quiz_round_add", "coach_quiz_round_edit")
def round_form(request, shown, event_id, round_id=None):
    quiz_round = shown.get("quiz_round")
    title = _("Edit Round") if quiz_round else _("Add Round")
    hints = {"en": _("e.g. Round 1: General Knowledge")} | _ROUND_HINTS
    questions = [
        question_json(
            f"title_{language}",
            "text",
            f"{_('Round Title')} ({language.upper()})",
            getattr(quiz_round, f"title_{language}", None) or "",
            hint=hints[language],
            max=200,
        )
        for language in LANGUAGES
    ]
    questions.append(
        question_json(
            "time_per_question",
            "number",
            f"{_('Time per Question')} ({_('seconds')})",
            str(quiz_round.time_per_question if quiz_round else 30),
            max=3,
        )
    )
    if quiz_round:
        questions.append(_place_question(quiz_round))
    questions.append(
        question_json(
            "is_bonus",
            "check",
            _("Bonus Round"),
            bool(quiz_round and quiz_round.is_bonus),
            help=_("Points are doubled for this round"),
        )
    )
    return page(
        title,
        heading(title),
        form(
            [section_json("", "", *questions)],
            act(request, _("Save Changes") if quiz_round else _("Add Round")),
            error=_mistake(request),
        ),
    )


def _place_question(item):
    return question_json(
        "sort_order", "number", _("Sort Order"), str(item.sort_order), max=4
    )


# --------------------------------------------------------------------------
# A question
# --------------------------------------------------------------------------


def _as_the_script_sends_it(answers):
    """The page's script puts the choices together, once for every language."""
    choices = answers.pop("choices", [])
    is_true = answers.pop("correct_answer", "true") == "true"
    if answers.get("question_type") == "true_false":
        choices = [
            {"isCorrect": is_right, "texts": dict.fromkeys(LANGUAGES, words)}
            for words, is_right in (("True", is_true), ("False", not is_true))
        ]
    for language in LANGUAGES:
        answers[f"choices_json_{language}"] = json.dumps(
            [
                {
                    "text": choice["texts"].get(language, ""),
                    "isCorrect": choice["isCorrect"],
                }
                for choice in choices
            ]
        )
    if answers.get("media_clear") is True:
        answers["media_clear"] = "1"
    return answers


@coach_screen(
    "coach_quiz_question_add",
    "coach_quiz_question_edit",
    reads=_as_the_script_sends_it,
)
def question_form(request, shown, event_id, round_id=None, question_id=None):
    question = shown.get("question")
    title = _("Edit Question") if question else _("Add Question")
    return page(
        title,
        heading(title),
        text(shown["quiz_round"].title, quiet=True),
        question and _current_media(request, question),
        form(
            [
                section_json("", "", *_kind_questions(question)),
                section_json(
                    _("Media (optional)"),
                    _("Choose what players should see or hear with this question."),
                    *_media_questions(shown, question),
                ),
                section_json(
                    _("Content by Language"),
                    _(
                        "To hide a word from guests, wrap it in double braces in the "
                        "question text, e.g. {{word}}. Guests see an animated blank "
                        "until the reveal."
                    ),
                    *_text_questions(shown, question),
                ),
            ],
            act(request, _("Save Changes") if question else _("Add Question")),
            error=_mistake(request),
        ),
    )


def _kind_questions(question):
    yield question_json(
        "question_type",
        "choice",
        _("Question Type"),
        question.question_type if question else "multiple_choice",
        options=_options(
            ("multiple_choice", _("Multiple Choice")),
            ("true_false", _("True / False")),
            ("open_ended", _("Open Ended")),
        ),
    )
    yield question_json(
        "points",
        "number",
        _("Points"),
        str(question.points if question else 10),
        max=3,
    )
    if question:
        yield _place_question(question)


def _options(*pairs):
    return [{"value": value, "label": str(label)} for value, label in pairs]


def _current_media(request, question):
    if not question.media_file:
        return None
    url, words = question.media_file.url, question.media_description
    if question.media_kind == "image":
        return picture(request, url, words)
    return media(request, question.media_kind, url, words)


def _media_questions(shown, question):
    has_file = bool(question and question.media_file)
    with_media = {
        "shownWith": "media_kind",
        "shownFor": ["image", "video", "audio"],
    }
    with_file = {"shownWith": "media_source_choice", "shownFor": "upload"}
    yield question_json(
        "media_kind",
        "choice",
        "",
        shown["media_kind_selected"],
        options=_options(
            ("none", _("No media")),
            ("image", _("Image")),
            ("video", _("Video")),
            ("audio", _("Audio")),
        ),
    )
    yield question_json(
        "media_source_choice",
        "choice",
        _("Media source"),
        shown["media_source_selected"],
        options=[
            {
                "value": "upload",
                "label": _("Upload"),
                "text": _("Use a file from this device"),
            },
            {
                "value": "external",
                "label": _("External link"),
                "text": _("YouTube, Vimeo, Spotify, or SoundCloud"),
            },
        ],
        isLarge=True,
        **with_media,
    )
    yield question_json(
        "media_file",
        "file",
        _("Upload file"),
        "",
        help=_("Choose an image or a short video/audio clip up to 25 MB."),
        types=["image", "video", "audio"],
        max=shown["media_file_max_bytes"],
        tooLarge=_("This file is larger than the 25 MB limit."),
        **with_file,
    )
    if has_file:
        yield question_json(
            "media_clear", "check", _("Remove current file"), False, **with_file
        )
    help_text = _(
        "Paste a watch or share link. Supported links are converted to safe embeds "
        "when the question is shown."
    )
    if has_file:
        help_text = "\n".join(
            [
                help_text,
                _("Saving an external link replaces the current uploaded file."),
            ]
        )
    yield question_json(
        "media_url",
        "text",
        _("External media link"),
        question.media_url if question else "",
        hint="https://www.youtube.com/watch?v=...",
        max=500,
        help=help_text,
        shownWith="media_source_choice",
        shownFor="external",
    )
    yield question_json(
        "media_description",
        "text",
        _("Describe what players need to perceive"),
        question.media_description if question else "",
        hint=_("e.g. Aerial photo of a European capital at dusk"),
        max=300,
        help=_(
            "Write a concise equivalent for players using a screen reader, especially "
            "when identifying the media is part of the question."
        ),
        **with_media,
    )


def _text_questions(shown, question):
    for language in LANGUAGES:
        yield question_json(
            f"text_{language}",
            "text",
            f"{_('Question Text')} ({language.upper()})",
            getattr(question, f"text_{language}", None) or "",
            hint=_QUESTION_HINTS[language],
            max=500,
        )
    choices = _choices(shown)
    yield question_json(
        "choices",
        "answers",
        _("Answer Choices"),
        choices,
        options=[
            {
                "value": language,
                "label": language.upper(),
                "text": _CHOICE_HINTS[language],
            }
            for language in LANGUAGES
        ],
        add=_("Add Choice"),
        mark=_("Correct Answer"),
        help=_(
            "Click the circle to mark the correct answer. Add/remove syncs across all "
            "languages."
        ),
        shownWith="question_type",
        shownFor="multiple_choice",
    )
    is_false = any(
        choice["isCorrect"] and choice["texts"]["en"].lower() == "false"
        for choice in choices
    )
    yield question_json(
        "correct_answer",
        "choice",
        _("Correct Answer"),
        "false" if is_false else "true",
        options=_options(
            ("true", _("True")),
            ("false", _("False")),
        ),
        shownWith="question_type",
        shownFor="true_false",
    )
    for language in LANGUAGES:
        yield question_json(
            f"correct_answer_{language}",
            "text",
            f"{_('Reference Answer')} ({language.upper()})",
            getattr(question, f"correct_answer_{language}", None) or "",
            hint=_ANSWER_HINTS[language],
            max=500,
            help=(
                _("Shown to the host for manual grading.") if language == "en" else ""
            ),
            shownWith="question_type",
            shownFor="open_ended",
        )


def _choices(shown):
    """The page keeps a list for every language; here each choice has them all."""
    lists = {
        language: json.loads(shown.get(f"choices_json_{language}") or "[]")
        for language in LANGUAGES
    }
    return [
        {
            "isCorrect": any(
                choices[index]["isCorrect"]
                for choices in lists.values()
                if index < len(choices)
            ),
            "texts": {
                language: choices[index]["text"] if index < len(choices) else ""
                for language, choices in lists.items()
            },
        }
        # The page starts with two empty ones.
        for index in range(max(2, *map(len, lists.values())))
    ]
