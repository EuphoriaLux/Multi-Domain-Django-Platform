"""Polls, feedback after an event and other small pages as screens of the member
app, see ``api_member_app_screens``."""

import json

from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.templatetags.static import static
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.text import Truncator
from django.utils.translation import gettext as _
from django.utils.translation import ngettext, pgettext

from .api_member_app import _error, _refused
from .api_member_app_form import (
    errors_text,
    field_json,
    form_data,
    question_json,
    section_json,
)
from .api_member_app_screens import (
    act,
    bar,
    buttons,
    chips,
    done,
    follow,
    form,
    go_to,
    heading,
    notice,
    page,
    panel,
    picture,
    screen,
    text,
    to,
)
from .forms import EventFeedbackForm
from .models import EventFeedback, MeetupEvent
from .models.event_polls import EventPoll


def _numbered(singular, plural, count):
    return ngettext(singular, plural, count) % {"counter": count}


def _votes(count):
    return _numbered("%(counter)s vote", "%(counter)s votes", count)


# --------------------------------------------------------------------------
# Polls
# --------------------------------------------------------------------------


@screen("poll_list")
def polls(request, data):
    from .views_event_polls import _member_gate, poll_list_context, polls_for

    if data is not None:
        return _error("invalid_request", 400)
    found = polls_for(request.user)
    if not found.exists():
        denied = _member_gate(request)
        if denied:
            return follow(request, denied)
    state = poll_list_context(request.user, found)
    active, closed = state["active_polls"], state["closed_polls"]
    if not active and not closed:
        return page(
            _("Event Polls"),
            notice(
                _("No polls yet"),
                _(
                    "There's nothing to vote on right now. Check back soon — we'll ask for your take on upcoming events."
                ),
                _browse_events(),
            ),
        )

    def entry(poll, state, button):
        return panel(
            poll.title,
            _poll_picture(request, poll),
            text(Truncator(poll.description).words(30)) if poll.is_active else None,
            chips([_votes(poll.total_votes), state]),
            buttons(to(button, reverse("crush_lu:poll_detail", args=[poll.pk]))),
        )

    voted = state["user_voted_poll_ids"]
    return page(
        _("Event Polls"),
        heading(_("Event Polls")),
        text(_("Help us plan the next events by sharing your preferences!")),
        active and heading(_("Active Polls"), small=True),
        *(
            (
                entry(poll, _("Voted"), _("See results"))
                if poll.pk in voted
                else entry(poll, "", _("Vote now"))
            )
            for poll in active
        ),
        closed and heading(_("Recently Closed"), small=True),
        *(entry(poll, _("Closed"), _("See results")) for poll in closed),
    )


def _browse_events():
    return to(_("Browse Events"), reverse("crush_lu:event_list"))


def _poll_picture(request, poll):
    return poll.image and picture(request, poll.image.url, poll.title)


@screen("poll_detail")
def poll(request, data, poll_id):
    from .views_event_polls import poll_denied

    found = get_object_or_404(EventPoll, pk=poll_id, is_published=True)
    denied = poll_denied(request, found)
    if denied:
        return follow(request, denied)
    return _poll(request, data, found)


@screen("theme_board")
def themes(request, data):
    from .views_event_polls import current_theme_poll

    found = current_theme_poll()
    if found:
        return _poll(request, data, found)
    return page(
        _("Theme nights"),
        notice(
            _("No theme vote right now"),
            _("We're preparing the next ballot of theme nights. Check back soon."),
            _browse_events(),
        ),
    )


def _poll(request, data, found):
    if data is None:
        return _poll_page(request, found)
    if "idea" in data:
        return _suggest(request, data, found)
    return _vote(request, data, found)


def _vote(request, data, found):
    from .views_event_polls import _rate_limited_poll_vote

    chosen = data.get("option_ids") or []
    if not isinstance(chosen, list):
        chosen = [chosen]
    try:
        ballot = {
            "option_ids": [int(option) for option in chosen],
            "gender": data.get("gender"),
        }
    except (TypeError, ValueError):
        return _error("invalid_request", 400)
    answer = _rate_limited_poll_vote(request, found.pk, True, ballot)
    if answer.status_code == 200:
        return done(_("Thanks, your vote is in!"))
    error = json.loads(answer.content)["error"]
    if answer.status_code == 429:
        return _refused("rate_limited", error)
    return done(show=_poll_page(request, found, vote_error=error))


def _suggest(request, data, found):
    from .views_event_polls import take_suggestion

    if not (found.is_active and found.is_public):
        return _refused("closed", _("This poll is closed."))
    taken = take_suggestion(request, found, form_data({"text": data["idea"]}))
    if isinstance(taken, HttpResponse):
        return _refused("rate_limited", json.loads(taken.content)["error"])
    if taken.is_valid():
        return done(_("Thanks for your idea! A coach will review it soon."))
    return done(show=_poll_page(request, found, idea=data["idea"]))


def _poll_page(request, found, vote_error=None, idea=None):
    """``event_polls/poll_detail.html``. ``idea``: one that can't be taken."""
    from .views_event_polls import poll_context

    state = poll_context(request, found)
    status = (
        _("Active")
        if found.is_active
        else _("Closed") if found.is_closed else _("Upcoming")
    )
    return page(
        _("Theme nights") if found.is_public else _("Event Polls"),
        _poll_picture(request, found),
        heading(found.title),
        text(found.description),
        chips(
            filter(
                None,
                [
                    _votes(state["total_votes"]),
                    status,
                    found.allow_multiple_choices and _("Multiple choices allowed"),
                ],
            )
        ),
        *_ballot(request, found, state, vote_error),
        *(
            _poll_results(request, found, state)
            if state["show_results"] or found.show_results_before_close
            else []
        ),
        found.is_public
        and found.is_active
        and text(
            _(
                "When a theme gets enough votes, we plan it. If you voted for it, you'll hear first."
            ),
            quiet=True,
        ),
        state["can_suggest"] and _suggestion(request, state["suggestion_form"], idea),
    )


def _option_picture(option):
    if option.static_image:
        return static(f"crush_lu/images/event-polls/{option.static_image}")
    return option.image.url if option.image else None


def _named(option):
    return " ".join(filter(None, [option.icon, str(option.name)]))


def _ballot(request, found, state, error):
    if found.is_upcoming:
        yield text(
            _("Voting opens %(date)s")
            % {
                "date": date_format(
                    timezone.localtime(found.start_date), "DATETIME_FORMAT"
                )
            }
        )
        for option in state["options"]:
            yield panel(
                _named(option),
                picture(request, _option_picture(option)),
                text(option.description),
            )
    if not state["can_vote"]:
        return
    questions = [
        question_json(
            "option_ids",
            "choices" if found.allow_multiple_choices else "choice",
            "",
            [] if found.allow_multiple_choices else "",
            error=error,
            isLarge=True,
            options=[
                {
                    "value": str(option.pk),
                    "label": _named(option),
                    "text": str(option.description),
                    "image": _absolute(request, _option_picture(option)),
                }
                for option in state["options"]
            ],
        )
    ]
    if state["ask_gender"]:
        questions.append(
            question_json(
                "gender",
                "choice",
                _("I am… (optional, only used for the anonymous women/men split)"),
                "",
                options=[
                    {"value": value, "label": str(label)}
                    for value, label in state["voter_gender_choices"]
                ],
            )
        )
    yield form([section_json("", "", *questions)], act(request, _("Submit Vote")))


def _absolute(request, url):
    return request.build_absolute_uri(url) if url else None


def _poll_results(request, found, state):
    """``event_polls/_poll_results_partial.html``"""
    total = state["total_votes"]
    if state["can_vote"] or found.is_upcoming:
        yield heading(_("Current Results"), small=True)
    for option in state["options"]:
        share = option.vote_count / total if total else 0
        yield panel(
            _named(option),
            picture(request, _option_picture(option)),
            option.pk in state["user_votes"]
            and chips([pgettext("poll result", "Your vote")], "success"),
            text(option.description, quiet=True),
            bar(_votes(option.vote_count), f"{round(share * 100)}%", share),
            found.is_public
            and option.show_gender_split
            and text(
                _("Women %(women)s%% · Men %(men)s%%")
                % {"women": option.women_pct, "men": option.men_pct},
                quiet=True,
            ),
        )
    if found.is_public:
        yield text(
            _(
                "Women/men shares are the percentage of all women and of all men voting who picked a theme. They appear once a theme has %(min)s votes from women and %(min)s from men."
            )
            % {"min": state["gender_split_min"]},
            quiet=True,
        )
    if state["has_voted"]:
        yield text(_("Your vote has been recorded. Thank you!"))


def _suggestion(request, blank, idea):
    field = blank["text"]
    return panel(
        _("Missing your kind of night?"),
        text(
            _(
                "Suggest a theme. A coach reviews every idea before it goes on the ballot."
            )
        ),
        form(
            [
                section_json(
                    "",
                    "",
                    question_json(
                        "idea",
                        "text",
                        field.label,
                        idea or "",
                        error=(
                            None
                            if idea is None
                            else _(
                                "Please describe your idea in 200 characters or fewer."
                            )
                        ),
                        max=200,
                        hint=str(field.field.widget.attrs["placeholder"]),
                    ),
                )
            ],
            act(request, _("Send my idea"), "second"),
        ),
    )


# --------------------------------------------------------------------------
# After and before an event
# --------------------------------------------------------------------------


@screen("event_feedback")
def feedback(request, data, event_id):
    from .views_events import feedback_denied, save_feedback

    event = get_object_or_404(MeetupEvent, id=event_id, is_published=True)
    denied = feedback_denied(request, event)
    if denied:
        return follow(request, denied)
    given = EventFeedback.objects.filter(event=event, user=request.user).first()
    if data is not None:
        filled = EventFeedbackForm(form_data(data), instance=given)
        if filled.is_valid():
            save_feedback(filled, event, request.user)
            return done(_("Thanks for the feedback!"))
        return done(show=_feedback_page(request, event, filled))
    if given:
        return page(
            _("Event feedback"),
            notice(
                _("Thanks for your feedback!"),
                _(
                    "You scored this event %(score)s/10. We'll share your thoughts with the coaches."
                )
                % {"score": given.nps_score},
                to(_("Back to my events"), reverse("crush_lu:my_events")),
            ),
        )
    return _feedback_page(request, event, EventFeedbackForm())


def _feedback_page(request, event, blank):
    start = timezone.localtime(event.date_time)
    score = field_json(
        blank, "nps_score", "scale", blank["nps_score"].label, min=0, max=10
    )
    # Where the slider of the page stands before it is moved.
    score["value"] = score["value"] or "5"
    return page(
        _("Event feedback"),
        heading(_("How was it?")),
        text(
            f"{event.title} · {date_format(start, 'D')}, {date_format(start, 'DATE_FORMAT')}"
        ),
        form(
            [
                section_json(
                    "",
                    "",
                    score,
                    *(
                        field_json(blank, name, "text", blank[name].label, max=1000)
                        for name in ("what_worked", "what_to_improve")
                    ),
                )
            ],
            act(request, _("Submit feedback")),
            error=errors_text(blank.non_field_errors()),
        ),
    )


@screen("event_attendance_confirm")
def attendance(request, data, event_id):
    """The button of an email. The question is on the screen of the event."""
    return go_to(reverse("crush_lu:event_detail", args=[event_id]))


@screen("alert_action")
def event_alerts(request, data, action, token):
    from .views_event_alerts import take_action

    message, button, _is_valid = take_action(action, token, is_sure=data is not None)
    shown = page(
        _("Event alerts"),
        notice(
            _("Event alerts"),
            message,
            button and act(request, button),
            not button and _browse_events(),
        ),
    )
    return shown if data is None else done(show=shown)


# --------------------------------------------------------------------------
# A welcome for one member
# --------------------------------------------------------------------------


@screen("special_welcome")
def special_welcome(request, data):
    from .views_pwa import special_welcome_state

    state = special_welcome_state(request)
    if isinstance(state, HttpResponse):
        return follow(request, state)
    experience = state["special_experience"]
    return page(
        experience.custom_welcome_title,
        experience.vip_badge and chips([_("VIP EXPERIENCE")]),
        notice(
            experience.custom_welcome_title,
            experience.custom_welcome_message,
            to(_("Begin Your Journey"), reverse("crush_lu:journey_map")),
        ),
    )
