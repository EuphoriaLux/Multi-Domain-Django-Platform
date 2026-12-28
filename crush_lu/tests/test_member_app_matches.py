"""After an event in the member app: the deck and the matches
(``/api/app/v1/events/<id>/deck/`` and ``/api/app/v1/matches/``)."""

from datetime import timedelta
from uuid import uuid4

import pytest
from django.core.cache import cache
from django.utils import timezone

from crush_lu.models import (
    ConnectionMessage,
    CrushProfile,
    EventConnection,
    EventRegistration,
    EventSwipe,
    Interest,
    PastEventDeckOptOut,
    SwipeCampaign,
    UserBlock,
    UserDataConsent,
    UserReport,
)
from crush_lu.services.event_swipes import record_swipe
from crush_lu.tests.test_event_lobby import (
    _attend,
    _end_event,
    _make_event,
    _make_member,
)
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

MATCHES = "/api/app/v1/matches/"


@pytest.fixture(autouse=True)
def api_on(settings):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True


def _person(name, gender="M", **kwargs):
    user = _make_member(
        name, gender=gender, **{"membership": False, "luxid": False, **kwargs}
    )
    UserDataConsent.objects.update_or_create(
        user=user, defaults={"crushlu_consent_given": True}
    )
    return user


@pytest.fixture
def event():
    return _end_event(_make_event())


def _guest(event, name, gender="M", **kwargs):
    user = _person(name, gender, **kwargs)
    _attend(user, event)
    return user


@pytest.fixture
def lea(event):
    return _guest(event, "lea", "F")


@pytest.fixture
def marc(event):
    return _guest(event, "marc")


@pytest.fixture
def app(lea):
    return _app(lea)


def _swipe(app, event, user, liked=True):
    return _post(app, event, "deck/swipe", {"member": user.pk, "liked": liked})


@pytest.fixture
def match(lea, marc, event):
    record_swipe(marc, event, lea, liked=True)
    return record_swipe(lea, event, marc, liked=True)["connection"]


def _open(app, connection, action="", language="en"):
    path = f"{MATCHES}{connection.pk}/" + (f"{action}/" if action else "")
    return app.get(path, headers={"Accept-Language": language})


def _send(app, connection, action, data):
    return app.post(
        f"{MATCHES}{connection.pk}/{action}/", data, content_type="application/json"
    )


def _write(app, connection, text, submission=None):
    submission = submission or str(uuid4())
    return _send(app, connection, "send", {"text": text, "submissionId": submission})


# --------------------------------------------------------------------------
# The deck
# --------------------------------------------------------------------------


def test_the_deck_shows_what_the_page_shows(app, lea, marc, event):
    interests = [
        Interest.objects.create(slug=f"after-{n}", label=f"After {n}", sort_order=n)
        for n in range(5)
    ]
    profile = marc.crushprofile
    profile.interests_new.set(interests)
    profile.ask_me_about = [interests[4].pk]
    profile.save(update_fields=["ask_me_about"])

    deck = _get(app, event, "deck").json()

    (card,) = deck["cards"]
    assert (card["id"], card["name"], card["city"]) == (
        marc.pk,
        "Marc",
        "Luxembourg City",
    )
    assert card["interests"] == ["After 4", "After 0", "After 1", "After 2"]
    assert card["askMeAbout"] == ["After 4"]
    assert card["photos"][0]["url"].endswith(f"/media/profile/{marc.pk}/photo_1/")
    assert (deck["done"], deck["total"], deck["matches"]) == (0, 1, [])
    assert deck["closesAt"] == (
        timezone.localtime(event.connection_window_deadline).isoformat()
    )
    _assert_page_says(
        lea,
        f"/en/events/{event.pk}/attendees/",
        [
            deck["title"],
            card["name"],
            card["ageRange"],
            card["city"],
            card["interests"],
        ],
    )


def test_a_photo_nobody_approved_is_not_shown_and_neither_is_the_badge(app, event):
    _guest(event, "paul", photo=False)
    (card,) = _get(app, event, "deck").json()["cards"]
    assert (card["photos"], card["badge"]) == ([], None)


def test_a_hidden_age_stays_hidden(app, marc, event):
    CrushProfile.objects.filter(user=marc).update(show_exact_age=False)
    (card,) = _get(app, event, "deck").json()["cards"]
    assert "-" in card["ageRange"]


def test_yes_and_no_are_final_and_nobody_learns_of_a_no(app, lea, marc, event):
    record_swipe(marc, event, lea, liked=True)

    assert _swipe(app, event, marc, liked=False).json() == {"match": None}
    # Changing one's mind does not work, as on the website.
    assert _swipe(app, event, marc, liked=True).json() == {"match": None}

    assert EventSwipe.objects.get(swiper=lea).liked is False
    assert not EventConnection.objects.exists()
    deck = _get(_app(marc), event, "deck").json()
    assert (deck["done"], deck["total"], deck["matches"]) == (1, 1, [])


def test_two_times_yes_is_a_match_with_an_open_chat(app, lea, marc, event):
    record_swipe(marc, event, lea, liked=True)

    match = _swipe(app, event, marc).json()["match"]

    connection = EventConnection.objects.get()
    assert match["member"]["name"] == "Marc"
    assert match["path"] == f"/en/connections/{connection.pk}/"
    # Sent again after a lost answer: the same answer.
    assert _swipe(app, event, marc).json()["match"] == match
    assert _get(app, event, "deck").json()["matches"] == [match]


def test_members_of_connect_get_a_connect_chat(event):
    lea = _guest(event, "lea", "F", membership=True)
    marc = _guest(event, "marc", membership=True)
    app = _app(lea)
    record_swipe(marc, event, lea, liked=True)

    match = _swipe(app, event, marc).json()["match"]

    connection = EventConnection.objects.get()
    path = f"/en/crush-connect/week/chats/{connection.connect_chat.pk}/"
    assert match["path"] == path
    assert app.get(MATCHES).json()["active"][0]["path"] == path
    # That chat is the only one of the pair.
    answer = _open(app, connection)
    assert (answer.status_code, answer.json()["path"]) == (409, path)


@pytest.mark.parametrize("language", LANGUAGES)
def test_why_a_deck_stays_shut(app, lea, event, language):
    def refusal():
        answer = _get(app, event, "deck", language)
        assert answer.status_code == 409
        return answer.json()

    CrushProfile.objects.filter(user=lea).update(verification_status="pending")
    assert refusal()["code"] == "not_verified"
    CrushProfile.objects.filter(user=lea).update(verification_status="verified")

    event.date_time = timezone.now()
    event.save(update_fields=["date_time"])
    assert refusal()["code"] == "not_ended"

    _end_event(event, hours_ago=event.connection_window_hours + 1)
    closed = refusal()
    assert closed["code"] == "closed"
    if language != "en":
        assert "Swiping" not in closed["message"].split()


def test_only_who_was_there_gets_a_deck(event):
    stranger = _person("paul")
    assert _get(_app(stranger), event, "deck").status_code == 404
    EventRegistration.objects.create(event=event, user=stranger, status="confirmed")
    assert _get(_app(stranger), event, "deck").status_code == 404


def test_hidden_from_past_events_leads_to_the_page_that_changes_it(app, lea, event):
    _end_event(event, hours_ago=24 * 30)
    now = timezone.now()
    SwipeCampaign.objects.create(
        name="Winter",
        starts_at=now - timedelta(days=1),
        ends_at=now + timedelta(days=1),
        is_active=True,
    )
    assert _get(app, event, "deck").status_code == 200

    PastEventDeckOptOut.objects.create(user=lea)

    answer = _get(app, event, "deck")
    assert (answer.status_code, answer.json()["path"]) == (
        409,
        "/en/events/swipe-past/",
    )


def test_swiping_on_someone_who_is_not_in_the_deck(app, lea, marc, event):
    blocked = _guest(event, "paul")
    UserBlock.objects.create(blocker=blocked, blocked=lea)
    woman = _guest(event, "anna", "F")
    answers = [
        _swipe(app, event, user) for user in (blocked, woman, _person("noah"), lea)
    ]
    assert {answer.status_code for answer in answers} == {409}
    # Blocked, not a match for each other and not there: all the same answer.
    assert len({answer.content for answer in answers[:3]}) == 1
    assert not EventSwipe.objects.exists()


@pytest.mark.parametrize(
    "data",
    [
        {},
        {"member": "1", "liked": True},
        {"member": True, "liked": True},
        {"member": 1},
    ],
)
def test_a_swipe_without_a_clear_answer(app, event, data):
    assert _post(app, event, "deck/swipe", data).status_code == 400


# --------------------------------------------------------------------------
# My matches
# --------------------------------------------------------------------------


def _older(event, requester, recipient, status, flow="request", **fields):
    """From before swiping, when a coach arranged it."""
    return EventConnection.objects.create(
        event=event,
        requester=requester,
        recipient=recipient,
        status=status,
        flow=flow,
        **fields,
    )


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_list_says_what_the_page_says(app, lea, marc, event, match, language):
    paul, noah, luc, tim = (
        _guest(event, name) for name in ("paul", "noah", "luc", "tim")
    )
    _older(event, paul, lea, "pending")
    _older(event, noah, lea, "coach_reviewing")
    _older(event, lea, luc, "pending")
    _older(event, lea, tim, "pending", flow=EventConnection.FLOW_CRUSH)

    listed = app.get(MATCHES, headers={"Accept-Language": language}).json()

    assert [row["member"]["name"] for row in listed["received"]] == ["Paul"]
    assert {row["member"]["name"] for row in listed["active"]} == {"Marc", "Noah"}
    assert {row["member"]["name"] for row in listed["sent"]} == {"Luc", "Tim"}
    assert listed["received"][0]["path"] == f"/{language}/connections/#received"
    assert listed["peopleMet"] is None
    statuses = [row["status"] for key in ("active", "sent") for row in listed[key]]
    assert statuses.count(None) == 1, "only the match with Marc is open"
    _assert_page_says(
        lea,
        f"/{language}/connections/",
        [event.title, *filter(None, statuses)],
    )


def test_the_start_page_leads_to_the_matches_there_are(app, lea, marc, event):
    assert app.get("/api/app/v1/home/").json()["matchesPath"] is None
    # A crush of somebody else is their secret.
    _older(event, marc, lea, "pending", flow="crush")
    assert app.get("/api/app/v1/home/").json()["matchesPath"] is None
    _older(event, _guest(event, "Paul"), lea, "coach_reviewing")
    assert app.get("/api/app/v1/home/").json()["matchesPath"] == "/en/connections/"


def test_the_list_shows_the_last_message(app, lea, marc, match):
    assert app.get(MATCHES).json()["active"][0]["lastMessage"] is None
    _write(_app(marc), match, "Hi Lea!")
    last = app.get(MATCHES).json()["active"][0]["lastMessage"]
    assert (last["text"], last["mine"]) == ("Hi Lea!", False)


def test_a_private_crush_never_shows_to_the_other(app, lea, marc, event):
    lead = _older(event, marc, lea, "pending", flow=EventConnection.FLOW_CRUSH)
    listed = app.get(MATCHES).json()
    assert (listed["received"], listed["active"], listed["sent"]) == ([], [], [])
    assert _open(app, lead).status_code == 404
    assert _open(app, lead, "messages").status_code == 404
    assert _write(app, lead, "Hi").status_code == 404


# --------------------------------------------------------------------------
# One match
# --------------------------------------------------------------------------


def test_a_match_that_is_still_with_the_coach_says_where_it_stands(
    app, lea, marc, event
):
    connection = _older(event, lea, marc, "pending")
    path = f"/en/connections/{connection.pk}/"

    def refused(*answers):
        assert [(a.status_code, a.json()["path"]) for a in answers] == [
            (409, path) for _answer in answers
        ]

    share = {"email": True, "phone": False}
    refused(
        _open(app, connection),
        _open(app, connection, "messages"),
        _write(app, connection, "Hi"),
        _send(app, connection, "contact", share),
    )
    assert not ConnectionMessage.objects.exists()
    # Now they may write, but nothing is shared yet.
    EventConnection.objects.filter(pk=connection.pk).update(status="coach_approved")
    refused(_open(app, connection), _send(app, connection, "contact", share))
    connection.refresh_from_db()
    assert not connection.requester_shares_email


def test_strangers_see_nothing(match):
    app = _app(_person("paul"))
    assert _open(app, match).status_code == 404
    assert _write(app, match, "Hi").status_code == 404


@pytest.mark.parametrize("reason", ["blocked", "blocks", "unverified"])
def test_a_match_that_is_over(app, lea, marc, match, reason):
    if reason == "blocked":
        UserBlock.objects.create(blocker=marc, blocked=lea)
    elif reason == "blocks":
        UserBlock.objects.create(blocker=lea, blocked=marc)
    else:
        CrushProfile.objects.filter(user=marc).update(verification_status="rejected")

    assert app.get(MATCHES).json()["active"] == []
    for answer in (
        _open(app, match),
        _open(app, match, "messages"),
        _write(app, match, "Hi"),
        _send(app, match, "contact", {"email": True, "phone": True}),
    ):
        assert (answer.status_code, answer.json()["code"]) == (409, "gone")
    assert not ConnectionMessage.objects.exists()


def test_a_conversation(app, lea, marc, match, mocker):
    notify = mocker.patch("crush_lu.views_connections.notify_new_message")
    his = _app(marc)

    first = _write(his, match, "  Hi Lea!  ").json()["message"]
    assert (first["text"], first["mine"], first["coach"]) == ("Hi Lea!", True, None)
    assert notify.call_args.kwargs["recipient"] == lea

    opened = _open(app, match).json()
    assert [(m["text"], m["mine"]) for m in opened["messages"]] == [("Hi Lea!", False)]
    notify.reset_mock()
    # Lea has the chat on the screen now.
    _write(his, match, "How was your evening?")
    notify.assert_not_called()

    new = app.get(f"{MATCHES}{match.pk}/messages/?after={first['id']}").json()
    assert [m["text"] for m in new["messages"]] == ["How was your evening?"]
    assert (new["has_older"], new["has_more"]) == (True, False)


def test_a_message_sent_again_is_posted_once(app, match, marc):
    submission = str(uuid4())
    first = _write(app, match, "Hi", submission).json()
    assert _write(app, match, "Hi", submission).json() == first
    assert _write(app, match, "Hi").json() != first
    assert ConnectionMessage.objects.count() == 2
    # The other one's number for a message is their own business.
    _write(_app(marc), match, "Hi", submission)
    assert ConnectionMessage.objects.count() == 3


def test_a_message_sent_again_while_the_alert_is_still_going_out(app, match, mocker):
    submission = str(uuid4())
    answers = []

    def slow_alert(**_kwargs):
        # The app gave up waiting and sends the same message again.
        answers.append(_write(app, match, "Hi", submission).json())

    notify = mocker.patch(
        "crush_lu.views_connections.notify_new_message", side_effect=slow_alert
    )
    first = _write(app, match, "Hi", submission).json()
    assert answers == [first]
    assert notify.call_count == ConnectionMessage.objects.count() == 1


def test_a_message_a_coach_took_out_stays_out(app, marc, match):
    _write(_app(marc), match, "Rude")
    ConnectionMessage.objects.update(coach_approved=False)
    assert _open(app, match).json()["messages"] == []
    assert app.get(MATCHES).json()["active"][0]["lastMessage"] is None


@pytest.mark.parametrize(
    ("data", "status"),
    [
        ({"text": "Hi"}, 400),
        ({"text": "Hi", "submissionId": "1"}, 400),
        ({"text": "  ", "submissionId": str(uuid4())}, 409),
        ({"text": "x" * 501, "submissionId": str(uuid4())}, 409),
    ],
)
def test_messages_that_are_none(app, match, data, status):
    assert _send(app, match, "send", data).status_code == status
    assert not ConnectionMessage.objects.exists()


def test_a_bad_cursor(app, match):
    for query in ("after=x", "after=1&before=1", "before=-1"):
        path = f"{MATCHES}{match.pk}/messages/?{query}"
        assert app.get(path).status_code == 400


@pytest.mark.parametrize("language", LANGUAGES)
def test_contact_details_are_shared_one_by_one(app, lea, marc, match, language):
    CrushProfile.objects.filter(user=marc).update(phone_number="+352 621 123 456")
    his = _app(marc)

    def contact():
        answer = _open(app, match, language=language).json()["contact"]
        notes = [answer["emailNote"], answer["phoneNote"]]
        _assert_page_says(
            lea,
            f"/{language}/connections/{match.pk}/",
            list(filter(None, notes)) or [match.event.title],
        )
        return answer

    before = contact()
    assert (before["email"], before["phone"], before["whatsapp"]) == (None, None, None)
    assert before["emailNote"] and before["phoneNote"]
    # Lea has no number to share.
    assert before["sharesPhone"] is None

    _send(his, match, "contact", {"email": False, "phone": True})
    after = contact()
    assert (after["email"], after["phone"]) == (None, "+352 621 123 456")
    assert after["whatsapp"] == "+352621123456"
    assert after["phoneNote"] is None
    assert after["emailNote"] != before["emailNote"], "chose not to, not: not yet"

    mine = _send(app, match, "contact", {"email": True, "phone": True}).json()
    assert (mine["sharesEmail"], mine["sharesPhone"]) == (True, None)
    assert _open(his, match).json()["contact"]["email"] == lea.email


def test_contact_choices_must_be_clear(app, match):
    assert _send(app, match, "contact", {"email": True}).status_code == 400
    assert _send(app, match, "contact", {"email": 1, "phone": 0}).status_code == 400


def test_who_is_not_in_connect_is_asked_to_join(app, lea, marc, event, match):
    path = _open(app, match).json()["joinConnectPath"]
    assert path == "/en/id/connect/onboarding/"
    older = _older(event, lea, _guest(event, "paul"), "shared")
    assert _open(app, older).json()["joinConnectPath"] is None


def test_reporting_a_match(app, lea, marc, match):
    answer = app.post(
        f"/api/app/v1/members/{marc.pk}/report/",
        {
            "reason": "spam",
            "source": "connection",
            "sourceId": match.pk,
            "alsoBlock": True,
        },
        content_type="application/json",
    )
    assert answer.status_code == 200
    report = UserReport.objects.get()
    assert (report.source, report.source_id) == ("connection", match.pk)
    assert _open(app, match).json()["code"] == "gone"


@pytest.mark.parametrize("path", ["events/1/deck/", "matches/", "matches/1/"])
def test_nothing_without_a_session_or_with_the_api_switched_off(
    client, app, settings, path
):
    assert client.get(f"/api/app/v1/{path}").status_code == 401
    settings.MEMBER_APP_API_ENABLED = False
    assert app.get(f"/api/app/v1/{path}").json()["code"] == "not_available"


# --------------------------------------------------------------------------
# What the app's own tests are fed with
# --------------------------------------------------------------------------


def test_the_answers_the_app_is_tested_with_look_like_real_ones(
    app, lea, marc, event, mocker
):
    """``WRITE_APP_FIXTURES=1`` rewrites the file. Old versions of the app keep
    reading the old answers: add fields rather than rename them."""
    mocker.patch("crush_lu.views_connections.notify_new_message")
    concerts, hiking = (
        Interest.objects.create(slug=f"app-{label}", label=label, sort_order=900)
        for label in ("Concerts", "Hiking")
    )
    CrushProfile.objects.filter(user=marc).update(
        phone_number="+352 621 123 456",
        event_languages=["en", "lu"],
        event_vibe=CrushProfile._meta.get_field("event_vibe").choices[0][0],
        ask_me_about=[hiking.pk],
    )
    marc.crushprofile.interests_new.set([concerts, hiking])
    paul, noah = _guest(event, "paul"), _guest(event, "noah")
    _older(event, noah, lea, "pending")
    record_swipe(marc, event, lea, liked=True)

    deck = _get(app, event, "deck").json()
    deck["cards"].sort(key=lambda card: card["name"])  # else in a random order
    swiped = _swipe(app, event, marc).json()
    connection = EventConnection.objects.get(flow=EventConnection.FLOW_SWIPE)
    his = _app(marc)
    _write(his, connection, "Hi Lea! That last quiz round was close.")
    _send(his, connection, "contact", {"email": False, "phone": True})
    _older(
        event,
        lea,
        paul,
        "coach_reviewing",
    )
    EventConnection.objects.filter(pk=connection.pk).update(
        coach_introduction="You two laughed at the same table."
    )
    _compare_with_the_apps_copy(
        "matches",
        {
            "deck": deck,
            "swiped": swiped,
            "matches": app.get(MATCHES).json(),
            "match": _open(app, connection).json(),
            "sent": _write(app, connection, "It was!").json(),
            "contact": _send(
                app, connection, "contact", {"email": True, "phone": False}
            ).json(),
        },
    )
