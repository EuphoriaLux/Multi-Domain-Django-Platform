"""Journeys, the gifts that start one and the Advent calendar as screens of the
member app, see ``api_member_app_screens``.

A journey belongs to one member. The ``..._state`` functions of the website's
views decide who sees what, and ``api_journey`` rates the answers.
"""

import json
import random
import re

from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.template.defaultfilters import truncatewords
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.html import strip_tags
from django.utils.translation import get_language, ngettext
from django.utils.translation import gettext as _

from . import api_journey, views_advent, views_journey, views_journey_gift
from .api_member_app import _error, _refused
from .api_member_app_form import question_json, section_json
from .api_member_app_screens import (
    act,
    bar,
    buttons,
    card,
    chips,
    done,
    facts,
    follow,
    form,
    go_to,
    heading,
    link,
    links,
    media,
    notice,
    page,
    panel,
    picture,
    puzzle,
    said,
    scanner,
    screen,
    text,
    tile,
    tiles,
    to,
)
from .models import ChallengeAttempt, JourneyGift, RewardProgress


def _elsewhere(request, state, kind="journey"):
    """What to answer when there is nothing to show; None when there is."""
    if state is None:
        return _no_journey(kind)
    if isinstance(state, HttpResponse):
        return follow(request, state)
    return None


def _no_journey(kind):
    """``no_journey.html``"""
    is_advent = kind == "advent"
    return page(
        _("No Advent Calendar yet") if is_advent else _("No journey yet"),
        notice(
            (
                _("You don't have an Advent Calendar yet")
                if is_advent
                else _("You don't have a journey yet")
            ),
            (
                _(
                    "An Advent Calendar is a personal surprise the Crush.lu team prepares for one member. When one is ready for you, it appears in your menu."
                )
                if is_advent
                else _(
                    "A journey is a personal surprise the Crush.lu team prepares for one member. When one is ready for you, it appears in your menu."
                )
            ),
        ),
        text(
            _(
                "Followed a link someone sent you? Check that you're signed in with the account it was meant for."
            ),
            quiet=True,
        ),
    )


def _counted(singular, plural, count):
    return strip_tags(ngettext(singular, plural, count) % {"points": count})


def _points(count):
    return _counted("%(points)s point", "%(points)s points", count)


# --------------------------------------------------------------------------
# The journeys of a member
# --------------------------------------------------------------------------


@screen("journey_map", "journey_selector")
def journeys(request, data):
    if data is not None:
        return _error("invalid_request", 400)
    state = views_journey.selector_state(request)
    return _elsewhere(request, state) or page(
        _("Your Special Journeys"),
        heading(_("Your Special Journeys")),
        text(
            _("Choose your adventure, %(name)s")
            % {"name": state["special_experience"].first_name}
        ),
        *(_journey(**item) for item in state["journeys"]),
    )


def _journey(journey, icon, description, completion_percentage, is_completed, **where):
    if where["journey_id"]:
        path = _chapter_path(
            where["chapter_number"], f"?journey_id={where['journey_id']}"
        )
    else:
        path = reverse(where["url"])
    if is_completed:
        state, button = _("Completed"), _("View Again")
    elif completion_percentage:
        state, button = _("In Progress"), _("Continue")
    else:
        state, button = _("New Adventure"), _("Begin Journey")
    return panel(
        f"{icon} {journey.journey_name}",
        text(description),
        chips([state], "success" if is_completed else "info"),
        _progress(_("Progress"), completion_percentage),
        buttons(to(button, path)),
    )


def _progress(title, percentage):
    return bar(title, f"{percentage}%", percentage / 100)


def _chapter_path(number, query=""):
    return reverse("crush_lu:chapter_view", args=[number]) + query


@screen("journey_map_wonderland")
def wonderland(request, data):
    if data is not None:
        return _error("invalid_request", 400)
    state = views_journey.wonderland_state(request)
    elsewhere = _elsewhere(request, state)
    if elsewhere:
        return elsewhere
    progress, journey = state["journey_progress"], state["journey"]
    return page(
        journey.journey_name,
        heading(journey.journey_name),
        text(f"✨ {_('Your personalized adventure awaits')} ✨"),
        _progress(_("Completion"), state["completion_percentage"]),
        facts(
            (_("Current Chapter"), str(progress.current_chapter)),
            (_("Total Points"), str(progress.total_points)),
        ),
        progress.is_completed
        and card(
            f"🎉 {_('Journey Complete!')}",
            _("You've conquered all %(chapters)s chapters!")
            % {"chapters": journey.total_chapters},
            "success",
            to(_("View Your Certificate"), reverse("crush_lu:certificate_view")),
        ),
        *(_chapter_card(**item) for item in state["chapters"]),
    )


def _chapter_card(chapter, is_completed, is_unlocked, is_current, points_earned):
    path = _chapter_path(chapter.chapter_number)
    if is_completed:
        way_in = to(f"{_('Revisit Chapter')} 💕", path, "second")
    elif not is_unlocked:
        way_in = None
    elif is_current:
        way_in = to(f"{_('Continue Journey')} 💖", path)
    else:
        way_in = to(f"{_('Start Chapter')} ✨", path)
    return panel(
        f"{chapter.chapter_number}. {chapter.title}",
        text(f"💫 {chapter.theme}"),
        chips(
            filter(
                None,
                [
                    chapter.get_difficulty_display(),
                    _("~%(minutes)s min") % {"minutes": chapter.estimated_duration},
                    is_completed
                    and _counted(
                        "%(points)s point earned",
                        "%(points)s points earned",
                        points_earned,
                    ),
                    way_in is None and f"🔒 {_('Locked')}",
                ],
            )
        ),
        buttons(way_in),
    )


# --------------------------------------------------------------------------
# A chapter
# --------------------------------------------------------------------------

_REWARD_ICONS = {
    "photo_reveal": "📷",
    "poem": "📜",
    "voice_message": "🎵",
    "video_message": "🎬",
    "photo_slideshow": "🖼️",
    "future_letter": "💌",
}


@screen("chapter_view")
def chapter(request, data, chapter_number):
    if data is not None:
        answer = json.loads(api_journey.record_final_response(request).content)
        if not answer["success"]:
            return _refused("refused", answer["message"])
        return done(_("Thank you for your response!"))
    state = views_journey.chapter_state(request, chapter_number)
    elsewhere = _elsewhere(request, state)
    if elsewhere:
        return elsewhere
    chapter, progress = state["chapter"], state["journey_progress"]
    is_completed, query = state["is_completed"], state["journey_query"]
    total = progress.journey.total_chapters
    number = chapter.chapter_number
    back = reverse(
        "crush_lu:journey_selector"
        if progress.journey.journey_type == "custom"
        else "crush_lu:journey_map"
    )
    return page(
        chapter.title,
        text(
            _("Chapter %(num)s of %(total)s") % {"num": number, "total": total},
            quiet=True,
        ),
        heading(chapter.title),
        text(chapter.theme),
        panel(_("Story Introduction"), text(chapter.story_introduction)),
        state["challenges"]
        and heading(
            (
                f"{_('Completed Challenges')} ✅"
                if is_completed
                else _("Your Challenges")
            ),
            small=True,
        ),
        *(
            _challenge_card(
                number, challenge, challenge.pk in state["challenge_attempts"]
            )
            for challenge in state["challenges"]
        ),
        *(_completed(request, state) if is_completed else []),
        buttons(
            is_completed
            and number < total
            and to(_("Next Chapter"), _chapter_path(number + 1, query), instead=True),
            number > 1
            and to(
                _("Previous Chapter"),
                _chapter_path(number - 1, query),
                "second",
                instead=True,
            ),
            to(
                (
                    _("Return to Map")
                    if is_completed and number == total
                    else _("Back to Journey Map")
                ),
                back,
                "quiet",
                instead=True,
            ),
        ),
    )


def _challenge_card(chapter_number, challenge, is_solved):
    path = reverse("crush_lu:challenge_view", args=[chapter_number, challenge.pk])
    return panel(
        challenge.get_challenge_type_display(),
        chips(
            filter(
                None, [_points(challenge.points_awarded), is_solved and _("Completed")]
            )
        ),
        text(truncatewords(challenge.question, 30)),
        (
            text(_("You solved this challenge!"), quiet=True)
            if is_solved
            else buttons(to(_("Start Challenge"), path))
        ),
    )


def _completed(request, state):
    chapter, progress = state["chapter"], state["journey_progress"]
    yield card(
        f"🎉 {_('Chapter Complete!')}", chapter.completion_message.strip(), "success"
    )
    yes = f"{_("Yes, let's see where this goes")} 💫"
    thinking = f"{_('I need to think about this')} ✨"
    if chapter.chapter_number == progress.journey.total_chapters:
        if progress.final_response:
            answer = yes if progress.final_response == "yes" else thinking
            when = date_format(
                timezone.localtime(progress.final_response_at), "DATETIME_FORMAT"
            )
            yield panel(
                f"💖 {_('Your Response')}",
                text(f"{_('You chose:')} “{answer}”"),
                text(f"{_('Responded on')} {when}", quiet=True),
            )
        else:
            yield panel(
                f"💫 {_('The Final Question')} 💫",
                text(progress.journey.final_message),
                text(_("Will you give this a chance?")),
                buttons(
                    act(request, yes, response="yes"),
                    act(request, thinking, response="thinking"),
                ),
            )
    if state["rewards"]:
        yield heading(f"✨ {_('Rewards Unlocked')} ✨", small=True)
        yield links(
            *(
                link(
                    f"{_REWARD_ICONS.get(reward.reward_type, '🎁')} {reward.title}",
                    reverse("crush_lu:reward_view", args=[reward.pk]),
                    _("View Reward"),
                )
                for reward in state["rewards"]
            )
        )


# --------------------------------------------------------------------------
# A challenge
# --------------------------------------------------------------------------


@screen("challenge_view")
def challenge(request, data, chapter_number, challenge_id):
    state = views_journey.challenge_state(request, chapter_number, challenge_id)
    elsewhere = _elsewhere(request, state)
    if elsewhere:
        return elsewhere
    if data is None or "shuffle" in data:
        shown = _challenge_page(request, state, is_mixed=data is not None)
        return shown if data is None else done(show=shown)
    if "hint_number" in data:
        hint = {
            "challenge_id": challenge_id,
            "hint_number": data["hint_number"],
        }
        answer = json.loads(api_journey.unlock_hint(request, hint).content)
        if not answer["success"]:
            return _refused("refused", answer["message"])
        return done(show=_challenge_page(request, state))
    if not isinstance(data.get("answer"), (str, list)):
        return _error("invalid_request", 400)
    return _rate(request, data, state)


def _rate(request, data, state):
    """``submit_challenge`` reads the answer as the page sends it."""
    challenge = state["challenge"]
    sent = data["answer"]
    if isinstance(sent, list):
        answer = ",".join(str(number) for number in sent)
    elif _asks_for_a_day(challenge):
        answer = _day_as_asked(sent, challenge.options.get("date_format"))
    else:
        answer = sent.strip()
    error = _unfinished(challenge.challenge_type, answer)
    if error:
        return done(show=_challenge_page(request, state, sent, error))
    ready = {"challenge_id": challenge.pk, "answer": answer}
    result = json.loads(api_journey.submit_challenge(request, ready).content)
    if result.get("is_correct"):
        return done(show=_solved(state, result))
    if result.get("already_completed"):
        return done(result["message"])
    error = (
        _("Not quite right. Try rearranging the events!")
        if result["success"] and challenge.challenge_type == "timeline_sort"
        else result["message"]
    )
    return done(show=_challenge_page(request, state, sent, error))


def _unfinished(kind, answer):
    """Why the page would not let the member send this yet."""
    if kind == "open_text" and len(answer) < 10:
        return _("Write at least 10 characters to submit your response")
    if answer:
        return None
    return {
        "multiple_choice": _("Select an Answer First"),
        "would_you_rather": _("Select Your Choice First"),
    }.get(kind, _("This field is required."))


def _asks_for_a_day(challenge):
    return (
        challenge.challenge_type == "riddle"
        and isinstance(challenge.options, dict)
        and challenge.options.get("input_type") == "date"
    )


def _day_as_asked(day, pattern):
    """2024-02-14 as 14/02/2024, or as the challenge wants it."""
    pattern = (pattern or "DD/MM/YYYY").upper()
    year, _dash, rest = day.partition("-")
    month, _dash, day = rest.partition("-")
    parts = [month, day] if pattern.index("MM") < pattern.index("DD") else [day, month]
    separator = "-" if "-" in pattern else "." if "." in pattern else "/"
    return separator.join([*parts, year])


def _solved(state, result):
    kind = state["challenge"].challenge_type
    number = state["chapter"].chapter_number
    if (
        kind == "open_text"
        or (kind, number) == ("multiple_choice", 2)
        or (kind, number) == ("would_you_rather", 4)
    ):
        title = _("Thank you for sharing!")
    else:
        title = {
            "would_you_rather": _("Great choice!"),
            "timeline_sort": _("Perfect!"),
        }.get(kind, _("Correct!"))
    return page(
        title,
        notice(title, result["success_message"]),
        card(f"🏆 {_('Points Earned:')} {result['points_earned']}", tone="success"),
        buttons(_to_chapter(state, _("Continue"))),
    )


def _to_chapter(state, label, look=None):
    path = _chapter_path(state["chapter"].chapter_number, state["journey_query"])
    return to(label, path, look, instead=True)


def _challenge_page(request, state, answer=None, error=None, is_mixed=False):
    challenge = state["challenge"]
    title, already = _about(challenge.challenge_type)
    solved = state["existing_attempt"]
    used = [] if solved else _hints_used(state)
    points = challenge.points_awarded - sum(
        getattr(challenge, f"hint_{number}_cost") for number in used
    )
    is_scrambled = challenge.challenge_type == "word_scramble"
    return page(
        title,
        chips([title, f"💎 {points} {_('Points')}"]),
        heading(challenge.question.strip(), small=True),
        challenge.challenge_type == "open_text"
        and text(
            f"{_('Share your thoughts freely - there are no wrong answers')} ✨",
            quiet=True,
        ),
        is_scrambled and heading(_letters(challenge, is_mixed)),
        *(
            _already_solved(state, already)
            if solved
            else [
                is_scrambled
                and buttons(act(request, _("Shuffle"), "quiet", shuffle=True)),
                form(
                    [section_json("", "", _question(state, answer, error))],
                    act(request, _submit_label(challenge)),
                ),
                *_hints(request, challenge, used),
            ]
        ),
        buttons(_to_chapter(state, _("Back to Chapter"), "quiet")),
    )


def _about(kind):
    """The name on the page, and what it says to who was here before."""
    return {
        "multiple_choice": (
            _("Multiple Choice"),
            (
                "You already answered this question and earned <strong>%(points)s point</strong>.",
                "You already answered this question and earned <strong>%(points)s points</strong>.",
            ),
        ),
        "open_text": (
            _("Open Response"),
            (
                "You've already shared your response and earned <strong>%(points)s point</strong>.",
                "You've already shared your response and earned <strong>%(points)s points</strong>.",
            ),
        ),
        "riddle": (
            _("Riddle Challenge"),
            (
                "You already solved this riddle and earned <strong>%(points)s point</strong>.",
                "You already solved this riddle and earned <strong>%(points)s points</strong>.",
            ),
        ),
        "timeline_sort": (
            _("Timeline Challenge"),
            (
                "You already sorted this timeline correctly and earned <strong>%(points)s point</strong>.",
                "You already sorted this timeline correctly and earned <strong>%(points)s points</strong>.",
            ),
        ),
        "word_scramble": (
            _("Word Scramble Challenge"),
            (
                "You already unscrambled this word and earned <strong>%(points)s point</strong>.",
                "You already unscrambled this word and earned <strong>%(points)s points</strong>.",
            ),
        ),
        "would_you_rather": (
            _("Would You Rather"),
            (
                "You've already shared your choice and earned <strong>%(points)s point</strong>.",
                "You've already shared your choice and earned <strong>%(points)s points</strong>.",
            ),
        ),
    }[kind]


def _already_solved(state, already):
    challenge, attempt = state["challenge"], state["existing_attempt"]
    is_open = challenge.challenge_type == "open_text"
    yield card(
        _("Already Submitted!") if is_open else _("Already Completed!"),
        _counted(*already, attempt.points_earned),
        "success",
        _to_chapter(state, _("Continue to Next Challenge")),
    )
    if is_open:
        yield text(challenge.success_message)
        yield panel(_("Your Response:"), text(f'"{attempt.user_answer}"'))


def _letters(challenge, is_mixed):
    words = str(challenge.options.get("scrambled", "")).split()
    if is_mixed:
        words = ["".join(random.sample(word, len(word))) for word in words]
    return "  •  ".join(words) if len(words) > 1 else " ".join(words)


def _submit_label(challenge):
    return {
        "open_text": _("Submit Response"),
        "timeline_sort": _("Submit Timeline"),
        "would_you_rather": _("Submit Choice"),
    }.get(challenge.challenge_type, _("Submit Answer"))


def _question(state, answer, error):
    challenge = state["challenge"]
    kind = challenge.challenge_type
    if kind in ("multiple_choice", "would_you_rather"):
        return question_json(
            "answer",
            "choice",
            "",
            answer or "",
            error=error,
            isLarge=True,
            options=[
                {"value": key, "label": str(words), "badges": [key]}
                for key, words in (challenge.options or {}).items()
            ],
        )
    if kind == "timeline_sort":
        events = [
            {"value": str(index), "label": _event_name(event)}
            for index, event in enumerate(state["localized_events"])
        ]
        order = answer or [event["value"] for event in events]
        if answer is None:
            random.shuffle(order)
        return question_json(
            "answer",
            "order",
            _(
                "Touch and drag the events, or use the up and down buttons, to arrange them in chronological order"
            ),
            order,
            error=error,
            options=events,
        )
    if kind == "open_text":
        return question_json(
            "answer",
            "text",
            _("Your response"),
            answer or "",
            error=error,
            max=2000,
            hint=_("Start typing your thoughts here..."),
            help=" · ".join(
                [
                    _("What immediately comes to mind?"),
                    _("How does this question make you feel?"),
                    _("What would you want someone to know about your answer?"),
                ]
            ),
        )
    if _asks_for_a_day(challenge):
        return question_json(
            "answer",
            "date",
            _("Your answer"),
            answer or "",
            error=error,
            first="1900-01-01",
            last="2100-12-31",
        )
    return question_json(
        "answer",
        "text",
        _("Your answer"),
        answer or "",
        error=error,
        max=200,
        hint=(
            _("Type the unscrambled word...")
            if kind == "word_scramble"
            else _("Type your answer here...")
        ),
    )


def _event_name(event):
    """An event of a timeline is a text, or a title in each language."""
    if not isinstance(event, dict):
        return str(event)
    titles = [event.get(f"title_{get_language()}"), event.get("title")]
    titles += [words for key, words in event.items() if key.startswith("title_")]
    return str(next(filter(None, titles), ""))


def _hints_used(state):
    attempt = ChallengeAttempt.objects.filter(
        chapter_progress=state["chapter_progress"], challenge=state["challenge"]
    ).first()
    return attempt.hints_used or [] if attempt else []


def _hints(request, challenge, used):
    """``partials/hint_section.html``, which only these two pages include."""
    hints = [getattr(challenge, f"hint_{number}") for number in (1, 2, 3)]
    if challenge.challenge_type not in ("riddle", "word_scramble") or not any(hints):
        return
    yield heading(_("Need help? Use hints (costs points)"), small=True)
    for number, hint in enumerate(hints, start=1):
        if number in used:
            yield card(f"💡 {_('Hint')} {number}", hint)
    labels = [
        _("Hint 1 (-%(cost)s pts)"),
        _("Hint 2 (-%(cost)s pts)"),
        _("Hint 3 (-%(cost)s pts)"),
    ]
    yield buttons(
        *(
            act(
                request,
                f"💡 {label % {'cost': getattr(challenge, f'hint_{number}_cost')}}",
                "second",
                hint_number=number,
            )
            for number, (label, hint) in enumerate(
                zip(labels, hints, strict=True), start=1
            )
            if hint and number not in used
        )
    )


# --------------------------------------------------------------------------
# A reward
# --------------------------------------------------------------------------

PIECES = 16


@screen("reward_view")
def reward(request, data, reward_id):
    state = views_journey.reward_state(request, reward_id)
    elsewhere = _elsewhere(request, state)
    if elsewhere:
        return elsewhere
    if data is not None:
        piece = {**data, "reward_id": reward_id}
        answer = json.loads(api_journey.unlock_puzzle_piece(request, piece).content)
        if not answer["success"]:
            return _refused("refused", answer["message"])
        return done(answer["message"])
    reward = state["reward"]
    kind = reward.reward_type
    if kind == "certificate":
        return page(
            reward.title,
            notice(
                _("Your Certificate Awaits!"),
                _(
                    "Congratulations on completing your journey! View your personalized completion certificate."
                ),
                to(_("View Certificate"), reverse("crush_lu:certificate_view")),
            ),
        )
    blocks = {
        "future_letter": _letter,
        "photo_reveal": _photo_puzzle,
        "photo_slideshow": _photos,
        "poem": _poem,
        "video_message": _recorded,
        "voice_message": _recorded,
    }[kind]
    return page(
        reward.title,
        *blocks(request, state),
        buttons(
            _to_chapter(state, _("Continue Your Journey")),
            _to_chapter(state, _("Back to Chapter"), "quiet"),
        ),
    )


def _file(request, kind, file):
    return file and media(request, kind, file.url)


def _poem(request, state):
    reward = state["reward"]
    yield panel(
        f"📜 {reward.title}",
        text(reward.message),
        text(f"— {_('With all my heart')} 💜"),
    )
    if reward.audio_file:
        yield text(_("Listen to this special message"))
        yield _file(request, "audio", reward.audio_file)


def _recorded(request, state):
    reward = state["reward"]
    is_film = reward.reward_type == "video_message"
    yield heading(f"{'🎬' if is_film or reward.video_file else '🎙️'} {reward.title}")
    yield text(
        _("Press play to watch something special...")
        if is_film
        else _("A special message, just for you...")
    )
    if reward.video_file:
        yield _file(request, "video", reward.video_file)
    elif reward.audio_file:
        yield _file(request, "audio", reward.audio_file)
    else:
        yield text(f"💌 {_('Read the message below')}")
    yield reward.message and panel("", text(reward.message))


def _letter(request, state):
    reward = state["reward"]
    yield panel(
        f"💌 {reward.title}",
        text(date_format(timezone.localdate(), "DATE_FORMAT"), quiet=True),
        text(reward.message),
        text(f"{_('With love,')} 💜"),
    )
    if reward.photo:
        yield text(
            f"{_('P.S.')} {_("I've included something special for you below...")}"
        )
        yield picture(request, reward.photo.url, _("Special Memory"))
    if reward.audio_file:
        yield text(_("Music for this letter..."))
        yield _file(request, "audio", reward.audio_file)
    if reward.video_file:
        yield text(_("A special video message for you..."))
        yield _file(request, "video", reward.video_file)


def _photos(request, state):
    reward = state["reward"]
    yield heading(f"📸 {reward.title}")
    images = state.get("slideshow_images") or []
    for image in images:
        yield picture(request, image["url"], reward.title)
        yield buttons(
            to(_("Download Photo"), request.build_absolute_uri(image["url"]), "quiet")
        )
    if not images:
        yield text(f"📷 {_('A special memory awaits...')}")
    yield reward.message and panel("", text(reward.message))


def _photo_puzzle(request, state):
    reward, progress = state["reward"], state["journey_progress"]
    yield heading(f"🧩 {reward.title}")
    yield text(reward.message)
    if not reward.photo:
        yield text(f"📷 {_('A special memory awaits...')}")
        return
    opened = (
        RewardProgress.objects.filter(journey_progress=progress, reward=reward)
        .values_list("unlocked_pieces", flat=True)
        .first()
        or []
    )
    is_done = len(opened) >= PIECES
    if not is_done:
        yield text(
            f"{_('Click on pieces to unlock them! Each piece costs')} 50 {_('points')} 💎"
        )
    yield chips([f"{progress.total_points} {_('Points')}"])
    share = len(opened) / PIECES
    yield bar("🧩", f"{round(share * 100)}%", share)
    yield puzzle(
        request,
        reward.photo.url,
        [index in opened for index in range(PIECES)],
        act(request, ""),
        piece=f"{_('Puzzle piece')}: {_('locked, click to unlock for 50 points')}",
        open_piece=f"{_('Puzzle piece')}: {_('unlocked')}",
    )
    if is_done:
        yield card(
            f"🎉 {_('Photo Revealed!')}",
            _("Tip: Download this special memory to keep forever!"),
            "success",
            to(_("Download Photo"), request.build_absolute_uri(reward.photo.url)),
        )


@screen("certificate_view")
def certificate(request, data):
    if data is not None:
        return _error("invalid_request", 400)
    state = views_journey.certificate_state(request)
    elsewhere = _elsewhere(request, state)
    if elsewhere:
        return elsewhere
    profile = getattr(request.user, "crushprofile", None)
    hours, minutes = state["hours_spent"], state["minutes_spent"]
    return page(
        _("CERTIFICATE OF COMPLETION"),
        panel(
            f"🏆 {_('CERTIFICATE OF COMPLETION')}",
            text(_("For extraordinary courage and dedication")),
            text(_("This certifies that")),
            profile and heading(profile.display_name),
            text(_("has successfully completed the journey through")),
            heading(state["journey"].journey_name, small=True),
            text(
                _(
                    "Demonstrating courage, wisdom, and the ability to see magic in the everyday."
                )
            ),
            facts(
                (_("Chapters Completed"), str(state["total_chapters"])),
                (_("Points Earned"), str(state["total_points"])),
                (_("Hearts Captured"), "∞"),
            ),
            hours > 0
            and text(
                strip_tags(
                    _(
                        "Time invested in this journey: <strong>%(hours)sh %(minutes)sm</strong>"
                    )
                    % {"hours": hours, "minutes": minutes}
                )
            ),
            text(
                _(
                    "Not all who wander are lost, but some wander straight into each other's hearts."
                )
            ),
            text(state["journey"].final_message),
            facts(
                (
                    _("Date Completed"),
                    date_format(timezone.localtime(state["completion_date"])),
                ),
                (_("Created with"), _("💖 Hours of thinking about you")),
            ),
        ),
        buttons(
            to(_("View Journey Map"), reverse("crush_lu:journey_map"), instead=True),
            to(_("Print Certificate"), request.path_info, "second", browser=True),
        ),
    )


# --------------------------------------------------------------------------
# A journey as a gift
# --------------------------------------------------------------------------


@screen("gift_landing", "gift_claim")
def gift(request, data, gift_code):
    gift = get_object_or_404(JourneyGift, gift_code=gift_code)
    if not gift.is_claimable:
        return _gift_is_gone(request, gift)
    if data is not None:
        # Both send the member on, with what there is to say.
        view = "gift_report" if data.get("report") else "gift_claim"
        answer = getattr(views_journey_gift, view)(request, gift_code)
        if answer.status_code == 429:
            return _refused("rate_limited", json.loads(answer.content)["error"])
        if answer.status_code != 302:  # Gone since it was read above.
            return done(_("This gift is no longer active."))
        return done(said(request), path=answer.url)
    return page(
        _("Claim Your Journey"),
        heading(_("Claim Your Wonderland Journey")),
        text(
            f"{gift.sender.first_name} {_('created this journey for')} {gift.recipient_name}"
        ),
        views_journey_gift._sender_is_verified(gift.sender)
        and chips([_("verified Crush.lu member")], "success"),
        gift.sender_message
        and panel(_("A message for you:"), text(f'"{gift.sender_message}"')),
        text(
            _(
                "Ready to begin your adventure? Once you claim this gift, your personalized 6-chapter Wonderland journey will be created."
            )
        ),
        buttons(act(request, _("Claim Your Journey"), claim=True)),
        text(
            _(
                "By claiming this gift, you'll unlock 6 chapters of puzzles, secrets, and messages."
            ),
            quiet=True,
        ),
        buttons(
            act(
                request,
                _("This isn't for me / Report"),
                "quiet",
                ask=(
                    _("This isn't for me / Report"),
                    _(
                        "Close this gift and let the Crush.lu team know? The link will stop working."
                    ),
                    _("Close and report"),
                ),
                report=True,
            )
        ),
    )


def _gift_is_gone(request, gift):
    if gift.claimed_by_id == request.user.pk:
        return go_to(reverse("crush_lu:journey_map_wonderland"))
    if gift.status in (JourneyGift.Status.CLAIMED, JourneyGift.Status.COMPLETED):
        return page(
            _("Gift Already Claimed"),
            notice(
                _("This Gift Has Been Claimed"),
                _(
                    "This journey gift has already been claimed by someone. Each gift can only be used once."
                ),
            ),
        )
    return page(
        _("Gift Expired"),
        notice(
            _("This Gift Has Expired"),
            _(
                "Sorry, this journey gift is no longer available. The gift has expired before it could be claimed."
            ),
        ),
    )


# --------------------------------------------------------------------------
# The Advent calendar
# --------------------------------------------------------------------------

_CALENDAR = "crush_lu:advent_calendar"
_SCANNER = "crush_lu:advent_qr_scanner"


def _door_path(number):
    return reverse("crush_lu:advent_door", args=[number])


@screen("advent_calendar")
def advent(request, data):
    if data is not None:
        return _error("invalid_request", 400)
    state = views_advent.calendar_state(request)
    elsewhere = _elsewhere(request, state, "advent")
    if elsewhere:
        return elsewhere
    calendar = state["calendar"]
    if not state["is_december"]:
        return page(
            calendar.calendar_title,
            heading(calendar.calendar_title),
            text(state["message"]),
            notice(
                f"🎄 {_('Your Advent Calendar Awaits!')}",
                strip_tags(
                    _("The magic begins on <strong>December 1st, %(year)s</strong>")
                    % {"year": calendar.year}
                ),
            ),
            tiles(*(tile(day, tone="locked") for day in state["days"])),
            text(_("24 doors filled with surprises, just for you.")),
        )
    opened = state["doors_opened_count"]
    day = state["current_day"]
    count = _("%(opened)s/24 doors opened") % {"opened": opened}
    if day:
        count = f"{count} · {_('Day %(day)s') % {'day': day}}"
    return page(
        calendar.calendar_title,
        heading(calendar.calendar_title),
        text(
            calendar.calendar_description
            or _("December %(year)s") % {"year": calendar.year}
        ),
        bar(count, "", state["completion_percentage"] / 100),
        tiles(*(_door(**door) for door in state["doors"])),
        state["has_qr_locked_doors"]
        and text(
            f"🔒 {_('Doors with a lock open when you scan the QR code on your physical gift.')}"
        ),
        buttons(to(_("Open the QR scanner"), reverse(_SCANNER), "second")),
    )


def _door(
    door_number, is_opened, can_open, is_available, requires_qr, has_qr_scanned, **more
):
    path = _door_path(door_number)
    if is_opened:
        gift = "🎁" if more["has_qr_bonus"] and has_qr_scanned else ""
        return tile(door_number, f"✓{gift}", path, tone="done")
    if can_open:
        return tile(
            door_number,
            more["teaser_text"] or more["door_icon"] or "🎄",
            path,
            tone="open",
            label=_("Door %(num)s, ready to open") % {"num": door_number},
        )
    if is_available and requires_qr and not has_qr_scanned:
        return tile(
            door_number,
            "🔒",
            reverse(_SCANNER),
            tone="locked",
            label=f"{door_number}, {_('Scan QR to unlock')}",
        )
    return tile(door_number, "❄️", tone="locked")


@screen("advent_door")
def advent_door(request, data, door_number):
    if data is not None:
        return _error("invalid_request", 400)
    state = views_advent.door_state(request, door_number)
    elsewhere = _elsewhere(request, state, "advent")
    if elsewhere:
        return elsewhere
    kind, content = state["door"].content_type, state["content"]
    number = {"num": door_number}
    return page(
        state["calendar"].calendar_title,
        chips([_("Day %(num)s") % number]),
        state["was_newly_opened"]
        and card(
            f"✨ {_('Congratulations!')}",
            _("You've opened Door %(num)s!") % number,
            "success",
        ),
        *(
            [*_door_content(request, kind, content), *_bonus(request, kind, state)]
            if content
            else [_nothing_behind(kind)]
        ),
        buttons(
            door_number < 24
            and to(_("Next"), _door_path(door_number + 1), "second", instead=True),
            door_number > 1
            and to(_("Previous"), _door_path(door_number - 1), "second", instead=True),
            to(_("Calendar"), reverse(_CALENDAR), "quiet", instead=True),
        ),
    )


def _nothing_behind(kind):
    if kind == "gift_teaser":
        return notice(f"🎁 {_('Gift Teaser Coming Soon!')}")
    if kind == "photo":
        return notice(f"📷 {_('Photo Coming Soon!')}")
    if kind == "poem":
        return notice(f"📝 {_('Poem Coming Soon!')}")
    return notice(
        f"🎁 {_('Content Coming Soon!')}",
        _("This door's content is being prepared..."),
    )


def _door_content(request, kind, content):
    yield heading(content.title)
    yield text(content.message)
    if kind == "gift_teaser":
        yield content.gift_hint and card(_("Hint"), content.gift_hint)
        yield content.gift_location_clue and card(
            _("Where to find it"), content.gift_location_clue, "success"
        )
    if content.photo:
        yield picture(request, content.photo.url, content.title)
    if kind not in ("gift_teaser", "photo", "poem"):
        yield _file(request, "video", content.video_file)
        yield _file(request, "audio", content.audio_file)


def _bonus(request, kind, state):
    content = state["content"]
    if state["show_bonus"] and content.has_bonus_content:
        yield panel(
            f"🎁 {content.bonus_title or (_('You found it!') if kind == 'gift_teaser' else _('Bonus Unlocked!'))}",
            text(content.bonus_content),
            content.bonus_photo
            and picture(request, content.bonus_photo.url, _("Bonus")),
        )
    elif state["has_qr_bonus"] and not state["show_bonus"]:
        title, words = {
            "gift_teaser": (
                _("Found the gift?"),
                _("Scan the QR code on it to reveal the full message!"),
            ),
            "photo": (_("Bonus photo available!"), ""),
            "poem": (
                _("Bonus content available!"),
                _("Scan the QR code to unlock!"),
            ),
        }.get(
            kind,
            (
                _("Bonus content available!"),
                _("Scan the QR code on your physical gift to unlock!"),
            ),
        )
        yield card(
            f"🎁 {title}",
            words,
            "warning",
            to(_("Scan QR Code"), reverse(_SCANNER)),
        )


@screen("advent_scan_qr")
def advent_code(request, data, token):
    return follow(request, views_advent.scan_qr_code(request, token))


_TOKEN = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)


@screen("advent_qr_scanner")
def advent_scanner(request, data):
    state = views_advent.scanner_state(request)
    elsewhere = _elsewhere(request, state, "advent")
    if elsewhere:
        return elsewhere
    typed, error = "", None
    if data is not None:
        # The code itself, or the address in the QR code that ends with it.
        typed = str(data.get("code") or "").strip()
        token = _TOKEN.search(typed)
        if token:
            return done(path=reverse("crush_lu:advent_scan_qr", args=[token[0]]))
        error = _("Invalid QR code.")
    shown = page(
        _("Scan QR Code"),
        text(
            _(
                "Point your camera at the QR code on your physical gift to unlock bonus content!"
            )
        ),
        scanner(act(request, "")),
        form(
            [
                section_json(
                    "",
                    _("Camera not working? Enter the code manually:"),
                    question_json(
                        "code",
                        "text",
                        _("Enter code from QR"),
                        typed,
                        error=error,
                    ),
                )
            ],
            act(request, _("Continue"), "second"),
        ),
    )
    return shown if data is None else done(show=shown)
