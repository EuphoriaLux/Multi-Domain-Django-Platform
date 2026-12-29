"""The Wonderland journeys as a coach sees them, as screens of the member app: what is in
them and how far the members are. See ``api_member_app_coach``."""

from django.template.defaultfilters import truncatewords
from django.urls import reverse
from django.utils.html import strip_tags
from django.utils.translation import gettext as _

from .api_member_app_coach import address, coach_screen, here, local
from .api_member_app_form import question_json, section_json
from .api_member_app_screens import (
    act,
    buttons,
    card,
    facts,
    fold,
    form,
    heading,
    labels,
    link,
    links,
    notice,
    page,
    panel,
    row,
    rows,
    text,
    tile,
    tiles,
    to,
)
from .api_member_app_screens_coach import numbered
from .api_member_app_screens_coach_member import joined


def _admin(name, *args):
    """A page of the coach panel. It opens in the phone's browser."""
    return reverse(f"crush_admin:crush_lu_{name}", args=args)


# --------------------------------------------------------------------------
# All journeys
# --------------------------------------------------------------------------


@coach_screen("coach_journey_dashboard")
def journeys(request, shown):
    items = shown["journeys_with_progress"]
    return page(
        _("Journey Management Dashboard"),
        heading(_("Journey Management Dashboard")),
        text(
            _(
                "Manage all active Wonderland Journey experiences and monitor user progress."
            ),
            quiet=True,
        ),
        *(_journey(item) for item in items),
        not items
        and notice(
            _(
                "No active journeys found. Create a journey from the Special User Experience admin panel."
            )
        ),
        buttons(
            to(
                _("Create New Journey"),
                _admin("specialuserexperience_changelist"),
                "second",
                browser=True,
            )
        ),
    )


def _whose(journey):
    person = journey.special_experience
    return {"first_name": person.first_name, "last_name": person.last_name}


def _journey(item):
    journey = item["journey"]
    for_whom = _("For: <strong>%(first_name)s %(last_name)s</strong>") % _whose(journey)
    length = _("~%(minutes)s minutes") % {"minutes": journey.estimated_duration_minutes}
    chapters = numbered(
        "%(counter)s Chapter", "%(counter)s Chapters", journey.total_chapters
    )
    return panel(
        journey.journey_name,
        text(strip_tags(for_whom)),
        text(joined(chapters, length), quiet=True),
        tiles(
            tile(item["total_users"], _("Total Users")),
            tile(item["completed_users"], _("Completed")),
            tile(len(journey.chapters.all()), _("Chapters")),
            tile(item["total_challenges"], _("Challenges")),
        ),
        *_recently(item["recent_progress"]),
        buttons(to(_("Edit Journey"), address("coach_edit_journey", journey.pk))),
    )


def _recently(progress):
    if not progress:
        yield text(_("No users have started this journey yet."), quiet=True)
        return
    yield heading(_("Recent User Activity"), small=True)
    yield links(
        *(
            link(
                at.user.username,
                address("coach_view_user_progress", at.pk),
                joined(
                    _("Chapter %(chapter)s") % {"chapter": at.current_chapter},
                    at.is_completed and _("Completed"),
                    _("%(points)s pts") % {"points": at.total_points},
                ),
                "person",
            )
            for at in progress
        )
    )


# --------------------------------------------------------------------------
# What is in a journey
# --------------------------------------------------------------------------


def _is_questionnaire(challenge):
    return not challenge.correct_answer or challenge.challenge_type in (
        "open_text",
        "would_you_rather",
    )


def _mode(challenge):
    return _("Questionnaire Mode") if _is_questionnaire(challenge) else _("Quiz Mode")


@coach_screen("coach_edit_journey")
def journey_page(request, shown, journey_id):
    journey = shown["journey"]
    about = _(
        "For: <strong>%(first_name)s %(last_name)s</strong> | %(chapters)s Chapters | ~%(minutes)s minutes"
    ) % {
        **_whose(journey),
        "chapters": journey.total_chapters,
        "minutes": journey.estimated_duration_minutes,
    }
    return page(
        journey.journey_name,
        heading(journey.journey_name),
        text(strip_tags(about), quiet=True),
        *(_chapter(chapter) for chapter in shown["chapters"]),
        buttons(
            to(
                _("Advanced Settings"),
                _admin("journeyconfiguration_change", journey.pk),
                "second",
                browser=True,
            )
        ),
    )


def _chapter(chapter):
    title = {"chapter": chapter.chapter_number, "title": chapter.title}
    challenges, rewards = chapter.challenges.all(), chapter.rewards.all()
    return panel(
        _("Chapter %(chapter)s: %(title)s") % title,
        text(chapter.theme, quiet=True),
        fold(_("Story Introduction"), text(chapter.story_introduction)),
        challenges
        and heading(
            numbered(
                "Challenges (%(counter)s)", "Challenges (%(counter)s)", len(challenges)
            ),
            small=True,
        ),
        rows(*map(_challenge, challenges))
        or text(_("No challenges in this chapter yet."), quiet=True),
        rewards
        and heading(
            numbered("Rewards (%(counter)s)", "Rewards (%(counter)s)", len(rewards)),
            small=True,
        ),
        rows(
            *(row(reward.title, reward.get_reward_type_display()) for reward in rewards)
        ),
        text(_("Completion Message"), quiet=True),
        text(f'"{chapter.completion_message}"'),
    )


def _challenge(challenge):
    hints = [
        str(number) for number in (1, 2, 3) if getattr(challenge, f"hint_{number}")
    ]
    return row(
        joined(challenge.challenge_order, challenge.get_challenge_type_display()),
        joined(
            truncatewords(challenge.question, 20),
            joined(
                _("%(points)s pts") % {"points": challenge.points_awarded},
                _mode(challenge),
                hints and joined(_("Hints"), " ".join(hints)),
            ),
            by="\n",
        ),
        actions=[to(_("Edit"), address("coach_edit_challenge", challenge.pk))],
    )


# --------------------------------------------------------------------------
# A challenge
# --------------------------------------------------------------------------


@coach_screen("coach_edit_challenge")
def challenge_page(request, shown, challenge_id):
    challenge = shown["challenge"]
    chapter = challenge.chapter
    where = _("<strong>Chapter %(chapter)s:</strong> %(title)s") % {
        "chapter": chapter.chapter_number,
        "title": chapter.title,
    }
    return page(
        _("Edit Challenge"),
        heading(_("Edit Challenge")),
        text(strip_tags(where)),
        facts(
            (_("Type:"), challenge.get_challenge_type_display()),
            (_("Order:"), f"#{challenge.challenge_order}"),
        ),
        _what_the_mode_means(challenge),
        *_choices(challenge),
        form(_everything(challenge), act(request, _("Save Changes"))),
        *_answers(shown),
    )


def _what_the_mode_means(challenge):
    return card(
        _mode(challenge),
        strip_tags(
            _(
                'This challenge accepts <strong>all answers</strong>. Users cannot get it "wrong." All responses are saved and visible below for your review.'
            )
            if _is_questionnaire(challenge)
            else _(
                "This challenge validates answers against the correct answer below. Users can get hints and earn points based on correctness."
            )
        ),
    )


def _choices(challenge):
    if isinstance(challenge.options, dict) and challenge.options:
        yield text(_("Answer Choices:"))
        yield facts(*challenge.options.items())


def _everything(challenge):
    def words(name, label, note="", is_long=False):
        return {
            **question_json(name, "text", label, getattr(challenge, name)),
            "help": note,
            "isLarge": is_long,
        }

    def number(name, label, note=""):
        return {
            **question_json(name, "number", label, str(getattr(challenge, name))),
            "help": note,
        }

    yield section_json(
        _("Challenge Question"),
        "",
        words(
            "question",
            _("Question/Prompt *"),
            _("The main question or prompt shown to the user."),
            is_long=True,
        ),
    )
    yield section_json(
        _("Correct Answer"),
        "",
        words(
            "correct_answer",
            _("Correct Answer"),
            _(
                "Leave blank for questionnaire-style challenges (all answers are saved for review). For riddles/quizzes, enter the correct answer here."
            ),
        ),
    )
    yield section_json(
        _("Hints System"),
        _(
            "Users can unlock hints in exchange for points. Leave blank if no hints available."
        ),
        words("hint_1", _("Hint 1")),
        number("hint_1_cost", _("Cost (points)")),
        words("hint_2", _("Hint 2")),
        number("hint_2_cost", _("Cost (points)")),
        words("hint_3", _("Hint 3")),
        number("hint_3_cost", _("Cost (points)")),
    )
    yield section_json(
        _("Scoring & Feedback"),
        "",
        number(
            "points_awarded",
            _("Points Awarded *"),
            _("Points given for completing this challenge (before hint deductions)."),
        ),
        words(
            "success_message",
            _("Success Message *"),
            _(
                "Personal message shown when user answers correctly or completes the challenge."
            ),
            is_long=True,
        ),
    )


def _answers(shown):
    if not shown["all_attempts"]:
        return
    yield heading(
        numbered(
            "User Responses (%(counter)s)",
            "User Responses (%(counter)s)",
            shown["total_responses"],
        ),
        small=True,
    )
    yield text(_("All user answers to this challenge:"), quiet=True)
    yield rows(*map(_attempt, shown["all_attempts"]))


def _attempt(attempt):
    return row(
        attempt.chapter_progress.journey_progress.user.username,
        joined(
            attempt.user_answer,
            joined(
                local(attempt.attempted_at, "M d, Y H:i"),
                numbered(
                    "%(points)s point",
                    "%(points)s points",
                    attempt.points_earned,
                    "points",
                ),
                attempt.hints_used
                and numbered(
                    "%(counter)s hint used",
                    "%(counter)s hints used",
                    len(attempt.hints_used),
                ),
            ),
            by="\n",
        ),
        _("Correct") if attempt.is_correct else _("Incorrect"),
    )


# --------------------------------------------------------------------------
# How far a member is. Half of the page is in English in every language.
# --------------------------------------------------------------------------


@coach_screen("coach_view_user_progress")
def report(request, shown, progress_id):
    progress, counted = shown["progress"], shown["stats"]
    user, journey = progress.user, progress.journey
    title = _("Journey Report: %(name)s") % {"name": journey.journey_name}
    return page(
        _("Journey Report"),
        heading(title),
        text(joined(user.first_name or user.username, user.email)),
        text(_from_when_to_when(progress, counted), quiet=True),
        labels(
            (_("Completed"), "success")
            if progress.is_completed
            else (_("In Progress"), "warning")
        ),
        tiles(
            tile(
                f"{progress.current_chapter}/{journey.total_chapters}",
                _("Chapters Completed"),
            ),
            tile(progress.total_points, _("Total Points")),
            tile(
                f"{counted['completed_challenges']}/{counted['total_challenges']}",
                _("Challenges Done"),
            ),
            tile(counted["total_attempts"], _("Total Attempts")),
        ),
        progress.final_response
        and card(
            _("Final Response"),
            joined(
                progress.get_final_response_display(),
                progress.final_response_at
                and local(progress.final_response_at, "M d, Y H:i"),
                by="\n",
            ),
            "success" if progress.final_response == "yes" else "info",
        ),
        *_insights(shown["questionnaire_responses"]),
        _most_tries(counted),
        heading(_("Detailed Journey Results"), small=True),
        *map(_chapter_done, shown["chapter_data"]),
        buttons(
            to(_("Print Report"), here(request), "second", browser=True),
            to(
                _("Admin View"),
                _admin("journeyprogress_change", progress.pk),
                "second",
                browser=True,
            ),
        ),
    )


def _from_when_to_when(progress, counted):
    duration = counted["journey_duration"]
    return joined(
        _("Started: %(started)s") % {"started": local(progress.started_at, "M d, Y")},
        _("Last Activity: %(activity)s")
        % {"activity": local(progress.last_activity, "M d, Y H:i")},
        duration
        and numbered(
            "Duration: %(counter)s day", "Duration: %(counter)s days", duration.days
        ),
    )


def _insights(responses):
    if not responses:
        return
    yield heading(_("Key Insights & Personal Responses"), small=True)
    yield facts(
        *(
            (
                f"Chapter {item['chapter'].chapter_number}: "
                f"{truncatewords(item['challenge'].question, 12)}",
                _in_words(item["display_answer"]) or item["answer"],
            )
            for item in responses
        )
    )


def _in_words(answer):
    return "\n".join(map(str, answer)) if isinstance(answer, list) else answer


def _most_tries(counted):
    hardest = counted.get("hardest_challenge_obj")
    if not hardest or counted["hardest_challenge_attempts"] <= 5:
        return None
    question = truncatewords(hardest.question, 10)
    return card(
        "Persistence Award:",
        f'The challenge "{question}" took '
        f"{counted['hardest_challenge_attempts']} attempts to complete!",
        "success",
    )


def _chapter_done(item):
    chapter = item["chapter"]
    return fold(
        f"Chapter {chapter.chapter_number}: {chapter.title}",
        text(chapter.theme, quiet=True),
        labels(
            (f"{item['chapter_points']} pts", "info"),
            (
                ("Complete", "success")
                if item["is_completed"]
                else ("In Progress", "warning")
            ),
        ),
        *(_challenge_done(done) for done in item["challenges"]),
    )


def _challenge_done(item):
    challenge, result = item["challenge"], item["result"]
    title = f"Challenge {challenge.challenge_order}"
    question = (
        joined(challenge.get_challenge_type_display(), title),
        challenge.question,
    )
    if not result:
        return panel(
            "", facts(question), text("Challenge not yet attempted", quiet=True)
        )
    is_wrong = (
        challenge.correct_answer
        and not item["is_questionnaire"]
        and not result.is_correct
    )
    tries = item["attempt_count"]
    return panel(
        "",
        facts(
            question,
            (
                "Response" if item["is_questionnaire"] else "User's Answer",
                _what_they_said(item),
            ),
            is_wrong and ("Expected Answer:", challenge.correct_answer),
        ),
        text(
            joined(
                f"{result.points_earned} pts",
                tries > 1 and f"{tries} attempts",
                result.hints_used and f"{len(result.hints_used)} hint(s) used",
                f"Answered: {local(result.attempted_at, 'M d, Y H:i')}",
            ),
            quiet=True,
        ),
    )


def _what_they_said(item):
    return _in_words(item["display_answer"]) or item["result"].user_answer
