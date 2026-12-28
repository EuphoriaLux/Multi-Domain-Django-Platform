"""Polls, feedback after an event, event alerts and the special welcome in the
member app (``crush_lu/api_member_app_screens_extras.py``)."""

import json
import os
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.utils import timezone

from crush_lu.models import (
    CrushProfile,
    EventAlertSubscription,
    EventFeedback,
    SpecialUserExperience,
)
from crush_lu.models.event_polls import (
    EventPoll,
    EventPollOption,
    EventPollSuggestion,
    EventPollVote,
)
from crush_lu.services.event_alerts import environment, subscriptions
from crush_lu.tests.test_crush_connect import _make_user
from crush_lu.tests.test_event_lobby import _attend, _make_event
from crush_lu.tests.test_member_app_api import APP_FIXTURES, _book, _event, _shape
from crush_lu.tests.test_member_app_booking import LANGUAGES
from crush_lu.tests.test_member_app_screens import (
    _app,
    _assert_page_says,
    _buttons,
    _get,
    _kind,
    _post,
    _send,
    _tap,
    _words,
)

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

POLLS = "/en/polls/"
THEMES = "/en/themes/"
DASHBOARD = "/en/dashboard/"
# Of questions. Nobody reads them.
NAMES = ("idea",)


@pytest.fixture(autouse=True)
def app_on(settings):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True


@pytest.fixture
def lea():
    return _make_user(username="lea", gender="F", preferred_genders=["M"])


def _poll(starts=-1, ends=5, options=("Karaoke", "Wine tasting"), **more):
    now = timezone.now()
    poll = EventPoll.objects.create(
        **{
            "title": "Which night next?",
            "description": "We plan what most of you want.",
            "is_published": True,
            "start_date": now + timedelta(days=starts),
            "end_date": now + timedelta(days=ends),
            **more,
        }
    )
    for order, name in enumerate(options):
        EventPollOption.objects.create(
            poll=poll,
            name=name,
            description=f"{name} with everybody.",
            icon="🎤",
            static_image="speeddating.png" if order else "",
            sort_order=order,
        )
    return poll


def _path(poll):
    return f"{POLLS}{poll.pk}/"


def _ids(poll):
    return [str(pk) for pk in poll.options.values_list("pk", flat=True)]


def _fields(screen):
    return {
        field["name"]: field
        for form in _kind(screen, "form")
        for section in form["sections"]
        for field in section["fields"]
    }


def _text(screen):
    return " ".join(_words(screen["blocks"]))


# --------------------------------------------------------------------------
# Polls
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_polls_say_what_the_page_says(lea, language):
    _poll()
    _poll(title="Which day?", starts=-9, ends=-2)
    voted = _poll(title="Where?")
    EventPollVote.objects.create(poll=voted, option=voted.options.first(), user=lea)
    screen = _get(_app(lea), POLLS, language)
    # The page is one large link, without a button for the results.
    results = {"en": "See results", "de": "Ergebnisse ansehen"}
    results["fr"] = "Voir les résultats"
    _assert_page_says(lea, POLLS, screen, language, but=(results[language],))
    assert len(_kind(screen, "panel")) == 3


@pytest.mark.parametrize("language", LANGUAGES)
def test_no_polls(lea, language):
    screen = _get(_app(lea), POLLS, language)
    _assert_page_says(lea, POLLS, screen, language)


def test_polls_are_for_verified_members_unless_they_are_public(lea):
    CrushProfile.objects.filter(user=lea).update(is_approved=False)
    poll, app = _poll(), _app(lea)
    for path in (POLLS, _path(poll)):
        answer = _get(app, path)
        assert answer["path"] == DASHBOARD
        assert "must be approved" in answer["message"]
    public = _poll(title="Themes", is_public=True)
    assert [p["title"] for p in _kind(_get(app, POLLS), "panel")] == ["Themes"]
    assert _get(app, _path(public))["blocks"]


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize(
    "poll",
    [
        {},
        {"allow_multiple_choices": True, "show_results_before_close": True},
        {"starts": 1},
        {"starts": -9, "ends": -1},
        {"is_public": True},
    ],
    ids=["one choice", "many", "soon", "closed", "public"],
)
def test_a_poll_says_what_the_page_says(lea, poll, language):
    path = _path(_poll(**poll))
    screen = _get(_app(lea), path, language)
    _assert_page_says(lea, path, screen, language, but=NAMES)


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_themes(lea, language):
    _assert_page_says(lea, THEMES, _get(_app(lea), THEMES, language), language)
    _poll(is_public=True)
    screen = _get(_app(lea), THEMES, language)
    _assert_page_says(lea, THEMES, screen, language, but=NAMES)
    assert "option_ids" in _fields(screen)


def test_voting(lea):
    poll, app = _poll(), _app(lea)
    screen = _get(app, _path(poll))
    field = _fields(screen)["option_ids"]
    assert (field["kind"], field["value"]) == ("choice", "")
    assert field["options"][0]["image"] is None
    assert field["options"][1]["image"].startswith("http://testserver/static/")

    _first, second = _ids(poll)
    action = _buttons(screen)["Submit Vote"]
    nothing = _send(app, action["send"], {"option_ids": ""})
    assert _fields(nothing["screen"])["option_ids"]["error"] == "No options selected"
    assert not EventPollVote.objects.exists()

    assert _send(app, action["send"], {"option_ids": second})["message"]
    vote = EventPollVote.objects.get()
    assert (str(vote.option_id), vote.user, vote.voter_gender) == (second, lea, "F")
    after = _get(app, _path(poll))
    assert "option_ids" not in _fields(after)
    assert "Your vote has been recorded. Thank you!" in _text(after)
    assert [bar["text"] for bar in _kind(after, "bar")] == ["0%", "100%"]


def test_voting_for_more_than_one(lea):
    poll, app = _poll(allow_multiple_choices=True), _app(lea)
    assert _fields(_get(app, _path(poll)))["option_ids"]["kind"] == "choices"
    _send(app, _path(poll), {"option_ids": _ids(poll)})
    assert EventPollVote.objects.filter(user=lea).count() == 2


@pytest.mark.parametrize("sent", [["x"], [None], {"a": 1}])
def test_a_vote_that_makes_no_sense(lea, sent):
    answer = _post(_app(lea), _path(_poll()), {"option_ids": sent})
    assert answer.status_code == 400


def test_who_has_no_gender_in_the_profile_may_say_it(lea):
    CrushProfile.objects.filter(user=lea).update(gender="")
    poll, app = _poll(is_public=True), _app(lea)
    assert _fields(_get(app, _path(poll)))["gender"]["value"] == ""
    _send(app, _path(poll), {"option_ids": _ids(poll)[0], "gender": "O"})
    assert EventPollVote.objects.get().voter_gender == "O"


def test_too_many_votes(lea):
    poll, app = _poll(), _app(lea)
    answers = [_post(app, _path(poll), {"option_ids": ""}) for _ in range(11)]
    assert [answer.status_code for answer in answers[-2:]] == [200, 409]
    assert "Too many attempts" in answers[-1].json()["message"]


def test_an_idea_for_a_theme(lea):
    poll, app = _poll(is_public=True), _app(lea)
    screen = _get(app, _path(poll))
    action = _buttons(screen)["Send my idea"]
    wrong = _send(app, action["send"], {"idea": " "})["screen"]
    assert "200 characters" in _fields(wrong)["idea"]["error"]
    assert "Thanks" in _send(app, action["send"], {"idea": " Salsa  night "})["message"]
    assert EventPollSuggestion.objects.get().text == "Salsa night"
    for _ in range(3):
        assert _post(app, action["send"], {"idea": "x"}).status_code == 200
    assert _post(app, action["send"], {"idea": "x"}).status_code == 409


def test_no_ideas_for_other_polls(lea):
    app = _app(lea)
    for poll in (_poll(), _poll(is_public=True, starts=-9, ends=-1)):
        assert "idea" not in _fields(_get(app, _path(poll)))
        assert _post(app, _path(poll), {"idea": "Salsa"}).status_code == 409
    assert not EventPollSuggestion.objects.exists()


# --------------------------------------------------------------------------
# After and before an event
# --------------------------------------------------------------------------


def _feedback(event):
    return f"/en/events/{event.pk}/feedback/"


@pytest.mark.parametrize("language", LANGUAGES)
def test_feedback_says_what_the_page_says(lea, language):
    event = _make_event(starts_in_minutes=-300)
    _attend(lea, event)
    path, app = _feedback(event), _app(lea)
    _assert_page_says(lea, path, _get(app, path, language), language)
    EventFeedback.objects.create(event=event, user=lea, nps_score=9)
    _assert_page_says(lea, path, _get(app, path, language), language)


def test_giving_feedback(lea):
    event = _make_event(starts_in_minutes=-300)
    _attend(lea, event)
    app = _app(lea)
    screen = _get(app, _feedback(event))
    score = _fields(screen)["nps_score"]
    assert (score["kind"], score["value"], score["max"]) == ("scale", "5", 10)
    wrong = _send(app, _feedback(event), {"nps_score": "11", "what_worked": "All"})
    fields = _fields(wrong["screen"])
    assert fields["nps_score"]["error"] and fields["what_worked"]["value"] == "All"
    _send(app, _feedback(event), {"nps_score": "9", "what_worked": "The quiz"})
    given = EventFeedback.objects.get()
    assert (given.nps_score, given.what_worked, given.user) == (9, "The quiz", lea)
    assert "9/10" in _text(_get(app, _feedback(event)))


def test_feedback_is_for_who_was_there_and_after_the_event(lea):
    running, over = _make_event(), _make_event(starts_in_minutes=-300)
    _attend(lea, running)
    app = _app(lea)
    answer = _get(app, _feedback(running))
    assert answer["path"] == f"/en/events/{running.pk}/"
    assert "once the event has ended" in answer["message"]
    assert "Only attendees" in _get(app, _feedback(over))["message"]
    answer = _send(app, _feedback(over), {"nps_score": "9"})
    assert "Only attendees" in answer["message"]
    assert not EventFeedback.objects.exists()


def test_the_button_of_the_email_before_an_event(lea):
    path = "/en/events/7/attending/"
    assert _get(_app(lea), path)["path"] == "/en/events/7/"


# --------------------------------------------------------------------------
# Event alerts
# --------------------------------------------------------------------------


def _subscription(**more):
    return EventAlertSubscription.objects.create(
        email="lea@example.com",
        environment=environment(),
        language="en",
        requested_at=timezone.now(),
        **more,
    )


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("action", ["confirm", "stop"])
def test_event_alerts_say_what_the_page_says(lea, action, language):
    path = f"/en/event-alerts/{action}/{_subscription().token}/"
    screen = _get(_app(lea), path, language)
    _assert_page_says(lea, path, screen, language)


def test_event_alerts(lea):
    app, subscription = _app(lea), _subscription()
    confirm, stop = (
        f"/en/event-alerts/{action}/{subscription.token}/"
        for action in ("confirm", "stop")
    )
    answer = _tap(app, _get(app, confirm), "Confirm event alerts")
    assert "Event alerts are on" in _text(answer["screen"])
    subscription.refresh_from_db()
    assert subscription.confirmed_at
    answer = _tap(app, _get(app, stop), "Stop event alerts")
    assert "have been stopped" in _text(answer["screen"])
    assert not subscriptions().exists()
    assert "no longer valid" in _text(_get(app, stop))


# --------------------------------------------------------------------------
# A welcome for one member
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_special_welcome(lea, language):
    path = "/en/special-welcome/"
    assert "not available" in _get(_app(lea), path)["message"]
    experience = SpecialUserExperience.objects.create(
        first_name="Lea",
        last_name="Test",
        linked_user=lea,
        is_active=True,
        custom_welcome_title="Hello Lea",
        custom_welcome_message="Something waits for you.",
        vip_badge=True,
    )
    app = _app(lea)
    session = app.session
    session["special_experience_active"] = True
    session["special_experience_id"] = experience.pk
    session.save()
    screen = _get(app, path, language)
    assert (screen["title"], "waits for you" in _text(screen)) == ("Hello Lea", True)
    page = app.get(path.replace("/en/", f"/{language}/", 1)).content.decode()
    assert all(words in page for words in _words(screen["blocks"]))


# --------------------------------------------------------------------------
# For the app's own tests
# --------------------------------------------------------------------------


def test_the_screens_the_app_is_tested_with_look_like_real_ones(lea):
    screens, app = {}, _app(lea)

    def keep(name, path, *sent):
        screens[name] = {
            "path": path,
            "screen": _get(app, path),
            "answers": [_post(app, path, data).json() for data in sent],
        }

    poll = _poll(is_public=True)
    many = _poll(title="Which days?", allow_multiple_choices=True)
    closed = _poll(title="Where?", starts=-9, ends=-2)
    EventPollVote.objects.create(poll=closed, option=closed.options.first(), user=lea)
    keep("polls", POLLS)
    keep("poll", _path(poll), {"option_ids": ""}, {"option_ids": _ids(poll)[1]})
    keep("manyChoices", _path(many))
    keep("results", _path(closed))
    event = _make_event(starts_in_minutes=-300)
    _attend(lea, event)
    keep("feedback", _feedback(event), {"nps_score": "9"})
    tasting = _event(title="Wine tasting", event_type="wine_tasting")
    tasting.menu_options.create(name="Big", description="7 wines", price="16.50")
    _book(lea, tasting)
    keep("event", f"/en/events/{tasting.pk}/")

    file = APP_FIXTURES / "extras.json"
    if os.getenv("WRITE_APP_FIXTURES"):
        file.write_text(json.dumps(screens, indent=1, ensure_ascii=False) + "\n")
    assert _shape(json.loads(file.read_text())) == _shape(screens)
