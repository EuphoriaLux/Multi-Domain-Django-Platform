"""The activity vote and the presentation round in the member app
(``/api/app/v1/events/<id>/voting/`` and ``…/presentations/``)."""

from datetime import timedelta

import pytest
from django.core.cache import cache
from django.core.management import call_command
from django.utils import timezone

from crush_lu.models import (
    CrushProfile,
    EventActivityVote,
    EventRegistration,
    EventVotingSession,
    GlobalActivityOption,
    Interest,
    PresentationQueue,
    PresentationRating,
    Trait,
)
from crush_lu.tests.test_member_app_api import _book, _event, _member
from crush_lu.tests.test_member_app_booking import (
    LANGUAGES,
    _app,
    _assert_page_says,
    _get,
    _post,
)
from crush_lu.tests.test_member_app_evening import _compare_with_the_apps_copy

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]


@pytest.fixture(autouse=True)
def api_on(settings, monkeypatch):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True
    call_command("populate_global_activity_options", verbosity=0)
    # The order of the presentations: first come, first served.
    monkeypatch.setattr("random.shuffle", lambda items: None)


@pytest.fixture
def lea():
    return _member("lea")


@pytest.fixture
def app(lea):
    return _app(lea)


@pytest.fixture
def event():
    return _event(
        event_type="speed_dating",
        date_time=timezone.now() - timedelta(minutes=30),
        enable_activity_voting=True,
    )


def _window(event, start, end, **fields):
    now = timezone.now()
    EventVotingSession.objects.filter(event=event).update(
        voting_start_time=now + timedelta(minutes=start),
        voting_end_time=now + timedelta(minutes=end),
        **fields,
    )


def _option(variant):
    return GlobalActivityOption.objects.get(activity_variant=variant).pk


def _choice(style="music", twist="spicy_questions"):
    return {"options": [_option(style), _option(twist)]}


def _shows_who_they_are(user):
    """The Event Identity: what the room sees of somebody on stage."""
    profile = user.crushprofile
    music, hiking = (
        Interest.objects.create(
            slug=f"app-{label.lower()}",
            label=label,
            label_de=german,
            label_fr=french,
            category="outdoors",
        )
        for label, german, french in (
            ("Concerts", "Konzerte", "Les concerts"),
            ("Hiking", "Wandern", "La randonnée"),
        )
    )
    warm = Trait.objects.create(slug="app-warm", label="Warm", trait_type="quality")
    profile.event_vibe = "dance_floor"
    profile.ask_me_about = [music.pk]
    profile.save()
    profile.interests_new.set([music, hiking])
    profile.qualities.set([warm])


def _choices(answer):
    return [category["choice"] for category in answer["categories"]]


def _winners(answer):
    return [
        option["id"]
        for category in answer["categories"]
        for option in category["options"]
        if option["isWinner"]
    ]


# --------------------------------------------------------------------------
# The vote
# --------------------------------------------------------------------------


def test_the_vote_is_for_guests_of_an_event_that_has_one(app, lea, event, settings):
    assert _get(app, event, "voting").status_code == 404
    registration = _book(lea, event, "waitlist")
    assert _get(app, event, "voting").status_code == 404
    EventRegistration.objects.filter(pk=registration.pk).update(status="confirmed")
    assert _get(app, event, "voting").json()["checkedIn"] is False
    assert _post(app, event, "voting/vote", _choice()).json()["code"] == (
        "not_checked_in"
    )
    assert not EventActivityVote.objects.exists()

    other = _event(title="Mixer")
    _book(lea, other, "attended")
    assert _get(app, other, "voting").status_code == 404
    assert _get(app, other, "presentations").status_code == 404
    settings.MEMBER_APP_API_ENABLED = False
    assert _get(app, event, "voting").status_code == 404


def test_a_vote_needs_both_categories_and_can_be_changed(app, lea, event):
    _book(lea, event, "attended")
    _window(event, -5, 10)

    for options in (
        None,
        "1",
        [],
        [True, False],
        [_option("music")],
        [_option("music"), _option("questions")],
        [_option("music"), _option("questions"), _option("spicy_questions")],
        [_option("music"), 0],
    ):
        assert _post(app, event, "voting/vote", {"options": options}).status_code == 400
    assert not EventActivityVote.objects.exists()

    first = _post(app, event, "voting/vote", _choice()).json()
    assert (first["kind"], first["voters"]) == ("open", 1)
    assert _choices(first) == _choice()["options"]
    changed = _choice("questions", "spicy_questions")
    second = _post(app, event, "voting/vote", changed).json()
    assert second["voters"] == 1
    assert _choices(second) == changed["options"]
    assert _choices(_get(app, event, "voting").json()) == changed["options"]
    assert EventActivityVote.objects.filter(user=lea).count() == 2
    assert _winners(second) == []


def test_no_vote_before_or_after_the_window(app, lea, event):
    _book(lea, event, "attended")
    for window, kind in (((5, 20), "waiting"), ((-20, -5), "closed")):
        _window(event, *window)
        assert _get(app, event, "voting").json()["kind"] == kind
        answer = _post(app, event, "voting/vote", _choice())
        assert (answer.status_code, answer.json()["code"]) == (409, "voting_closed")
        assert "not currently open" in answer.json()["message"]
    assert not EventActivityVote.objects.exists()


def test_a_vote_the_coach_has_not_opened_yet_is_only_late(app, lea, event):
    _book(lea, event, "attended")
    _window(event, -5, 10, is_active=False)
    answer = _get(app, event, "voting").json()
    assert (answer["kind"], answer["secondsLeft"]) == ("waiting", 0)


def test_whoever_looks_first_after_the_end_draws_the_order(app, lea, event):
    _book(lea, event, "attended")
    paul = _member("paul")
    _book(paul, event, "attended")
    _book(_member("late"), event)
    _window(event, -5, 10)
    _post(app, event, "voting/vote", _choice())
    _window(event, -20, -5)

    answer = _get(app, event, "voting").json()

    assert answer["kind"] == "closed"
    assert _winners(answer) == _choice()["options"]
    assert answer["presentationsPath"] == f"/en/events/{event.pk}/presentations/"
    queue = list(PresentationQueue.objects.filter(event=event).values_list("user"))
    assert queue == [(lea.pk,), (paul.pk,)]
    # The next one to look finds the same.
    assert _get(_app(paul), event, "voting").json()["presentationsPath"]
    assert queue == list(
        PresentationQueue.objects.filter(event=event).values_list("user")
    )


def test_a_coach_can_end_the_vote_early_also_when_nobody_voted(app, lea, event):
    _book(lea, event, "attended")
    _window(event, -5, 10)
    EventVotingSession.objects.get(event=event).end_voting()
    answer = _get(app, event, "voting").json()
    assert (answer["kind"], _winners(answer)) == ("closed", [])
    assert answer["presentationsPath"]


def test_only_checked_in_guests_see_how_the_room_votes(app, lea, event):
    _book(lea, event)
    paul = _member("paul")
    _book(paul, event, "attended")
    _window(event, -5, 10)
    _post(_app(paul), event, "voting/vote", _choice())

    def votes(guest):
        return {
            option["votes"]
            for category in _get(guest, event, "voting").json()["categories"]
            for option in category["options"]
        }

    assert votes(app) == {None}
    assert votes(_app(paul)) == {0, 1}


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_app_says_the_same_as_the_pages(app, lea, event, language):
    _book(lea, event, "attended")
    _window(event, -5, 10)
    page = f"/{language}/events/{event.pk}/voting"
    answer = _get(app, event, "voting", language).json()
    options = [
        {"name": option["name"], "text": option["text"]}
        for category in answer["categories"]
        for option in category["options"]
    ]
    assert len(options) == 8
    _assert_page_says(lea, f"{page}/", [answer["title"], options])
    _assert_page_says(lea, f"{page}/lobby/", [option["name"] for option in options])


def test_voting_on_the_page_and_in_the_app_is_one_vote(client, app, lea, event):
    _book(lea, event, "attended")
    _window(event, -5, 10)
    client.force_login(lea)
    style, twist = _choice("questions", "open_conversation")["options"]
    _post(app, event, "voting/vote", _choice())

    response = client.post(
        f"/en/events/{event.pk}/voting/",
        {"presentation_option_id": style, "twist_option_id": twist},
    )

    assert response.status_code == 302
    answer = _get(app, event, "voting").json()
    assert (_choices(answer), answer["voters"]) == ([style, twist], 1)


# --------------------------------------------------------------------------
# The presentation round
# --------------------------------------------------------------------------


@pytest.fixture
def round_of(event):
    """``(guests, present)``: the vote is over, ``present(name)`` calls one up."""
    guests = {name: _member(name) for name in ("lea", "paul", "marie")}
    for user in guests.values():
        _book(user, event, "attended")
    _window(event, -20, -5)
    session = EventVotingSession.objects.get(event=event)
    session.winning_presentation_style_id = _option("music")
    session.winning_speed_dating_twist_id = _option("spicy_questions")
    session.save()
    session.initialize_presentation_queue()

    def present(name):
        queue = PresentationQueue.objects.filter(event=event)
        queue.filter(status="presenting").update(status="completed")
        if name:
            queue.filter(user=guests[name]).update(
                status="presenting", started_at=timezone.now() - timedelta(seconds=20)
            )

    return guests, present


def test_presentations_are_for_checked_in_guests(event, round_of):
    booked = _member("booked")
    _book(booked, event)
    answer = _get(_app(booked), event, "presentations")
    assert (answer.status_code, answer.json()["code"]) == (409, "not_checked_in")
    assert _get(_app(_member("stranger")), event, "presentations").status_code == 404


def test_the_round_as_a_guest_sees_it(event, round_of):
    guests, present = round_of
    app = _app(guests["lea"])

    waiting = _get(app, event, "presentations").json()
    assert (waiting["kind"], waiting["done"], waiting["total"]) == ("waiting", 0, 3)
    assert waiting["style"]["name"] == "With Favorite Music"

    present("lea")
    mine = _get(app, event, "presentations").json()
    assert mine["presenter"]["isMe"] is True
    assert mine["next"] == "Paul"

    present("paul")
    answer = _get(app, event, "presentations").json()
    assert (answer["kind"], answer["done"]) == ("presenting", 1)
    assert answer["presenter"]["name"] == "Paul"
    assert answer["presenter"]["liked"] is None
    assert 60 < answer["presenter"]["secondsLeft"] <= 70

    present("marie")
    assert _get(app, event, "presentations").json()["next"] is None
    present(None)
    finished = _get(app, event, "presentations").json()
    assert (finished["kind"], finished["done"]) == ("finished", 3)
    assert finished["presenter"] is None


@pytest.mark.parametrize("language", LANGUAGES)
def test_somebody_on_stage_as_on_the_page(event, round_of, language):
    guests, present = round_of
    _shows_who_they_are(guests["paul"])
    present("paul")

    answer = _get(_app(guests["lea"]), event, "presentations", language).json()

    presenter = answer["presenter"]
    shown = [
        answer["title"],
        presenter["name"],
        presenter["vibe"],
        *presenter["askMeAbout"],
        *presenter["qualities"],
        answer["next"],
    ]
    assert len(shown) == 6
    page = f"/{language}/events/{event.pk}/presentations/"
    _assert_page_says(guests["lea"], page, shown)


def test_a_first_impression_is_kept_and_can_be_changed(event, round_of):
    guests, present = round_of
    app = _app(guests["lea"])
    present("paul")
    paul = guests["paul"].pk

    for data in ({}, {"presenter": paul}, {"presenter": str(paul), "liked": True}):
        answer = _post(app, event, "presentations/impression", data)
        assert answer.status_code == 400

    for liked in (True, False):
        answer = _post(
            app, event, "presentations/impression", {"presenter": paul, "liked": liked}
        ).json()
        assert answer["presenter"]["liked"] is liked
    rating = PresentationRating.objects.get()
    assert (rating.rater, rating.presenter, rating.is_positive) == (
        guests["lea"],
        guests["paul"],
        False,
    )
    # The presenter learns nothing of it.
    mine = _get(_app(guests["paul"]), event, "presentations").json()
    assert mine["presenter"]["liked"] is None


def test_an_impression_is_of_somebody_who_was_on_stage(event, round_of):
    guests, present = round_of
    app = _app(guests["lea"])

    def like(user):
        return _post(
            app,
            event,
            "presentations/impression",
            {"presenter": user.pk, "liked": True},
        ).status_code

    present("lea")
    assert like(guests["lea"]) == 404
    assert like(guests["paul"]) == 404
    assert like(_member("stranger")) == 404
    present("paul")
    present("marie")
    # The tap came a second too late.
    assert like(guests["paul"]) == 200
    assert PresentationRating.objects.count() == 1


def test_the_round_the_room_voted_away(app, lea, event):
    _book(lea, event, "attended")
    _window(event, -5, 10)
    _post(app, event, "voting/vote", _choice("skip_presentations"))
    _window(event, -20, -5)

    answer = _get(app, event, "voting").json()

    assert answer["skipsPresentations"] is True
    assert answer["presentationsPath"] is None
    assert _get(app, event, "presentations").json()["kind"] == "skipped"
    assert not PresentationQueue.objects.exists()


def test_a_guest_without_a_profile_can_present(event):
    user = _member("ana")
    CrushProfile.objects.filter(user=user).delete()
    _book(user, event, "attended")
    _window(event, -20, -5)
    app = _app(user)
    _get(app, event, "voting")
    PresentationQueue.objects.update(status="presenting", started_at=None)

    presenter = _get(app, event, "presentations").json()["presenter"]

    assert presenter["name"] == "Ana"
    assert (presenter["secondsLeft"], presenter["vibe"]) == (90, None)


def test_the_evening_the_app_is_tested_with_looks_like_a_real_one(event):
    """The app's own tests play this evening. ``WRITE_APP_FIXTURES=1`` rewrites
    the file."""
    guests = {name: _member(name) for name in ("lea", "paul", "marie")}
    _shows_who_they_are(guests["paul"])
    app = _app(guests["lea"])
    voter = _app(guests["marie"])
    evening = []

    def step(name, page):
        evening.append(
            {"name": name, "page": page, "answer": _get(app, event, page).json()}
        )

    def present(name):
        queue = PresentationQueue.objects.filter(event=event)
        queue.filter(status="presenting").update(status="completed")
        queue.filter(user=guests.get(name)).update(
            status="presenting", started_at=timezone.now()
        )

    _book(guests["paul"], event, "attended")
    _book(guests["marie"], event, "attended")
    registration = _book(guests["lea"], event)
    _window(event, 2, 17)
    step("not checked in", "voting")
    EventRegistration.objects.filter(pk=registration.pk).update(status="attended")
    step("checked in", "voting")
    _window(event, 0, 15)
    _post(voter, event, "voting/vote", _choice("questions", "forbidden_word"))
    step("open", "voting")
    _post(app, event, "voting/vote", _choice())
    step("voted", "voting")
    _post(voter, event, "voting/vote", _choice("music", "forbidden_word"))
    _post(_app(guests["paul"]), event, "voting/vote", _choice())
    _window(event, -15, 0)
    step("closed", "voting")
    step("before the first", "presentations")
    for name, page in (("paul", "somebody"), ("lea", "oneself"), ("marie", "last")):
        present(name)
        step(page, "presentations")
        if name == "paul":
            _post(
                app,
                event,
                "presentations/impression",
                {"presenter": guests["paul"].pk, "liked": True},
            )
            step("liked", "presentations")
    present(None)
    step("finished", "presentations")

    _compare_with_the_apps_copy("voting", evening)
