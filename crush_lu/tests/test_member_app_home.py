"""The start page of the member app, its bell and "My events"
(``crush_lu/api_member_app_home.py``).

What the dashboard says and when is tested with the website's pages; this checks
that the app says the same, and that its buttons do what the website's do.
"""

from datetime import timedelta
from unittest.mock import patch

import pytest
from django.core import mail
from django.core.cache import cache
from django.test import Client
from django.urls import resolve
from django.utils import timezone

from crush_lu.models import (
    CoachChangeRequest,
    CrushProfile,
    EventConnection,
    Notification,
    ProfileSubmission,
    ReferralCode,
    ScreeningSlot,
    SwipeCampaign,
    VerificationCallInvite,
)
from crush_lu.models.crush_connect import CrushConnectMembership
from crush_lu.tests.test_crush_connect import _set_gate_questions
from crush_lu.tests.test_event_lobby import (
    _attend,
    _end_event,
    _make_event,
)
from crush_lu.tests.test_member_app_api import _book, _event
from crush_lu.tests.test_member_app_booking import (
    LANGUAGES,
    UA,
    _assert_page_says,
)
from crush_lu.tests.test_member_app_evening import _compare_with_the_apps_copy
from crush_lu.tests.test_member_app_matches import _person
from crush_lu.tests.test_profile_edit_connect_card import _make_coach

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

API = "/api/app/v1"
DASHBOARD = "/{}/dashboard/"


@pytest.fixture(autouse=True)
def api_on(settings):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    settings.CRUSH_CONNECT_LAUNCHED = False


@pytest.fixture
def lea():
    user = _person("lea", "F")
    _change(user, phone_verified=True, phone_number="+352621000001")
    return user


@pytest.fixture
def coach():
    return _make_coach("coco", "+352621999999")


def _app(user, platform="android"):
    client = Client(HTTP_USER_AGENT=UA[platform])
    client.force_login(user)
    return client


def _get(app, path, language="en"):
    response = app.get(f"{API}/{path}/", headers={"Accept-Language": language})
    assert response.status_code == 200, response.content
    return response.json()


def _home(user, platform="android", language="en"):
    return _get(_app(user, platform), "home", language)


def _post(app, path, data=None):
    path = path if path.startswith("/") else f"{API}/{path}/"
    return app.post(path, data or {}, content_type="application/json")


def _words(card):
    """What a member reads on a card."""
    return [
        card["title"],
        card["text"],
        *(action["button"] for action in card["actions"]),
    ]


def _cards(home):
    return {card["key"]: card for card in home["cards"]}


def _change(user, **fields):
    CrushProfile.objects.filter(user=user).update(**fields)


def _membership(user, **fields):
    return CrushConnectMembership.objects.create(
        user=user,
        **{"onboarded_at": timezone.now(), "photo_share_consent": True, **fields},
    )


# --------------------------------------------------------------------------
# The cards
# --------------------------------------------------------------------------


def test_a_quiet_day_has_no_cards(lea):
    home = _home(lea)
    assert home["cards"] == []
    assert home["stats"] == []
    assert home["coach"] is None


def test_without_a_profile_there_is_nothing_to_say(lea):
    CrushProfile.objects.filter(user=lea).delete()
    home = _home(lea)
    assert (home["cards"], home["connect"], home["stats"]) == ([], None, [])
    assert (home["coach"], home["membership"]) == (None, None)


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_cards_say_what_the_dashboard_says(lea, language):
    marc = _person("marc")
    _change(lea, phone_verified=False)
    now = timezone.now()
    SwipeCampaign.objects.create(
        name="Winter",
        starts_at=now - timedelta(days=1),
        ends_at=now + timedelta(days=5),
        is_active=True,
    )
    past = _end_event(_make_event(), hours_ago=24 * 30)
    _attend(lea, past)
    _attend(marc, past)
    EventConnection.objects.create(requester=marc, recipient=lea, event=past)
    _book(lea, _event(title="Tasting", registration_fee=15), "pending")

    home = _home(lea, language=language)

    cards = _cards(home)
    assert list(cards) == ["swipes", "phone", "requests", "payment"]
    for key in ("swipes", "phone"):
        _assert_page_says(lea, DASHBOARD.format(language), _words(cards[key]))
    # The page shows the requests themselves in place of the button.
    _assert_page_says(lea, DASHBOARD.format(language), cards["requests"]["title"])
    _assert_page_says(lea, DASHBOARD.format(language), cards["payment"]["text"])


def test_every_button_leads_somewhere(lea, coach):
    """A path the website knows, or an address of this API."""
    _change(lea, on_break_at=timezone.now(), phone_verified=False, assigned_coach=coach)
    _change(lea, approved_at=timezone.now())
    _book(lea, _event(registration_fee=15), "pending")
    home = _home(lea)
    actions = [
        action
        for card in [*home["cards"], home["connect"]]
        for action in card["actions"]
    ]
    assert len(actions) >= 7
    for action in actions:
        assert len(action) == 2
        assert action["button"]
        if "send" in action:
            assert action["send"].startswith(f"{API}/")
            resolve(action["send"])
        else:
            resolve(action["path"].split("?")[0])


def test_ending_a_break(lea):
    _change(lea, on_break_at=timezone.now())
    app = _app(lea)
    for language in LANGUAGES:
        card = _cards(_get(app, "home", language))["break"]
        _assert_page_says(lea, DASHBOARD.format(language), _words(card))
    action = _cards(_get(app, "home"))["break"]["actions"][0]
    answer = _post(app, action["send"]).json()
    assert answer["message"] == "Welcome back! Your profile is visible again."
    assert not CrushProfile.objects.get(user=lea).is_on_break
    assert _post(app, action["send"]).json() == {"message": None}


def test_the_welcome_after_being_verified_goes_away(lea):
    _change(lea, approved_at=timezone.now())
    app = _app(lea)
    card = _cards(_get(app, "home"))["welcome"]
    _assert_page_says(lea, DASHBOARD.format("en"), [card["title"], card["text"]])
    assert _post(app, card["actions"][-1]["send"]).status_code == 200
    assert "welcome" not in _cards(_get(app, "home"))


def test_a_member_who_waits_sees_the_next_step_of_crush_id(lea):
    _change(lea, verification_status="pending", is_approved=False)
    card = _cards(_home(lea))["verify"]
    assert card["actions"][0]["path"] == "/en/id/verify/"
    _assert_page_says(lea, "/en/id/", _words(card))


def test_linked_luxid_verifies_a_waiting_member(lea):
    _change(lea, verification_status="pending", is_approved=False)
    with patch(
        "crush_lu.views._verify_pending_luxid_member", return_value=False
    ) as verify:
        _home(lea)
    assert verify.call_args.args[1].user == lea


def test_coming_or_not_is_answered_on_the_card(lea):
    event = _event(registration_fee=15)
    registration = _book(lea, event, "pending", attendance_check_sent_at=timezone.now())
    app = _app(lea)
    yes, no = _cards(_get(app, "home"))["payment"]["actions"]
    assert no["path"] == f"/en/events/{event.pk}/cancel/"
    assert _post(app, yes["send"]).status_code == 200
    registration.refresh_from_db()
    assert registration.attendance_confirmed_at


def test_no_reminder_to_pay_while_a_payment_is_checked(lea):
    from crush_lu.services import booking_status

    registration = _book(lea, _event(registration_fee=15), "pending")
    status = booking_status.BookingStatus(state=booking_status.REVIEW)
    with patch(
        "crush_lu.services.booking_status.statuses_for",
        return_value={registration.pk: status},
    ):
        assert "payment" not in _cards(_home(lea))


def test_a_payment_that_was_not_applied(lea):
    from crush_lu.services.premium_recovery import member_notice

    class Case:
        class payment:
            amount, currency, transaction_reference = 10, "EUR", "REC-1"

    with patch("crush_lu.views_premium.open_recovery_case", return_value=Case):
        card = _cards(_home(lea))["payment_recovery"]
    assert card["text"] == member_notice(Case.payment)
    assert "REC-1" in card["text"]


# --------------------------------------------------------------------------
# Crush Connect
# --------------------------------------------------------------------------


def _connect_states():
    def nothing_yet(user):
        pass

    def luxid(user):
        from allauth.socialaccount.models import SocialAccount

        SocialAccount.objects.create(user=user, provider="luxid", uid=f"l{user.pk}")

    def met(user):
        registration = _attend(user, _end_event(_make_event(), hours_ago=24 * 40))
        registration.checkin_scanned_by_coach = _make_coach("door", "+352621999998")
        registration.save()

    def mix(user):
        luxid(user)
        _membership(user)

    def no_photo(user):
        luxid(user)
        _membership(user, photo_share_consent=False)

    def paused(user):
        luxid(user)
        _membership(user, paused_at=timezone.now())

    def week_no_questions(user):
        met(user)
        _membership(user)

    def week(user):
        met(user)
        _membership(user)
        _set_gate_questions(user)

    return {
        "Get verified to join Crush Connect": nothing_yet,
        "You're not in Crush Connect yet": luxid,
        "Your Connect Week is waiting": met,
        "You're in the Mix": mix,
        "Almost in Crush Connect": no_photo,
        "Crush Connect is paused": paused,
        "Your three Connect questions": week_no_questions,
        "Your Connect Week is open": week,
    }


@pytest.mark.parametrize("title", sorted(_connect_states()))
def test_where_a_member_stands_in_connect(lea, title):
    _connect_states()[title](lea)
    card = _home(lea)["connect"]
    assert card["title"] == title
    for language in LANGUAGES:
        card = _home(lea, language=language)["connect"]
        _assert_page_says(lea, DASHBOARD.format(language), _words(card))


def test_excluded_members_are_not_told(lea):
    _membership(lea, excluded_by_coach=True)
    assert _home(lea)["connect"] is None


# --------------------------------------------------------------------------
# Numbers, coach, card
# --------------------------------------------------------------------------


def test_the_numbers_are_those_of_the_dashboard(lea):
    marc = _person("marc")
    past = _end_event(_make_event(), hours_ago=24 * 30)
    _attend(lea, past)
    _attend(marc, past)
    EventConnection.objects.create(
        requester=marc, recipient=lea, event=past, status="shared"
    )
    _book(lea, _event())
    assert _home(lea)["stats"] == [
        {"count": 1, "label": "Upcoming", "path": "/en/my-events/"},
        {"count": 1, "label": "Attended", "path": "/en/my-events/"},
        {"count": 1, "label": "Matches", "path": "/en/connections/"},
    ]


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_coach_is_the_one_on_the_dashboard(lea, coach, language):
    coach.spoken_languages = ["en", "fr"]
    coach.save()
    _change(lea, assigned_coach=coach)
    answer = _home(lea, language=language)["coach"]
    assert answer["name"] == "Coco"
    assert answer["email"] == coach.user.email
    assert answer["change"]["path"] == f"/{language}/my-coach/change/"
    _assert_page_says(lea, DASHBOARD.format(language), answer)


def test_a_coach_who_left_is_nobodys_contact(lea, coach):
    coach.is_active = False
    coach.save()
    _change(lea, assigned_coach=coach)
    assert _home(lea)["coach"] is None


def test_the_iphone_app_does_not_name_premium(lea, coach):
    _change(lea, assigned_coach=coach)
    assert "Premium" in _home(lea)["coach"]["text"]
    assert "Premium" not in str(_home(lea, "ios"))


def test_a_supporter_has_the_badge(lea):
    assert _home(lea)["membership"]["badge"] is None
    _change(lea, is_community_supporter=True)
    badge = _home(lea)["membership"]["badge"]
    _assert_page_says(lea, DASHBOARD.format("en"), badge)


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_pages_beside_the_tabs(lea, language):
    premium, rewards = _home(lea, language=language)["links"]
    assert premium["path"] == f"/{language}/premium/"
    assert rewards["path"] == f"/{language}/membership/"
    _assert_page_says(lea, DASHBOARD.format(language), [premium["text"]])


def test_the_membership_card(lea, settings):
    card = _home(lea)["membership"]
    code = ReferralCode.objects.get(referrer=lea.crushprofile).code
    assert card["referral"]["url"].endswith(f"/r/{code}/")
    _assert_page_says(
        lea,
        DASHBOARD.format("en"),
        [card["title"], card["text"], card["referral"]["button"]],
    )
    assert card["wallet"] is None

    with patch("crush_lu.views_wallet._is_google_wallet_configured", return_value=True):
        send = _home(lea)["membership"]["wallet"]["send"]
        # Apple's phones have a wallet of their own.
        assert _home(lea, "ios")["membership"]["wallet"] is None
        with patch("crush_lu.wallet.build_google_wallet_jwt", return_value="a.b.c"):
            answer = _post(_app(lea), send)
        assert answer.json() == {"url": "https://pay.google.com/gp/v/save/a.b.c"}
        with patch(
            "crush_lu.wallet.build_google_wallet_jwt", side_effect=ValueError("key")
        ):
            assert _post(_app(lea), send).status_code == 409


# --------------------------------------------------------------------------
# The bell
# --------------------------------------------------------------------------


def _notify(user, title, link="", **fields):
    return Notification.objects.create(
        user=user, notification_type="system", title=title, link_url=link, **fields
    )


def test_the_notifications_page(lea):
    marc = _person("marc")
    _notify(marc, "Not yours")
    _notify(lea, "Old", "/en/events/1/", read_at=timezone.now())
    _notify(lea, "Match", "http://testserver/en/connections/3/?new=1", body="Hello")
    outside = _notify(lea, "Outside", "https://example.com/x/")
    app = _app(lea)

    answer = _get(app, "notifications")
    assert answer["unread"] == 2
    assert [(i["title"], i["path"], i["isUnread"]) for i in answer["items"]] == [
        ("Outside", None, True),
        ("Match", "/en/connections/3/?new=1", True),
        ("Old", "/en/events/1/", False),
    ]
    _compare_with_the_apps_copy("notifications", answer)

    assert _post(app, f"notifications/{outside.pk}/read").json() == {"unread": 1}
    assert _post(app, "notifications/read").json() == {"unread": 0}
    assert _get(app, "home")["unreadNotifications"] == 0
    assert Notification.objects.get(user=marc).read_at is None


def test_only_the_own_notifications_can_be_read(lea):
    other = _notify(_person("marc"), "Not yours")
    assert _post(_app(lea), f"notifications/{other.pk}/read").status_code == 404


# --------------------------------------------------------------------------
# My events
# --------------------------------------------------------------------------


def test_my_events_says_how_it_went(lea):
    marc = _person("marc")
    past = _end_event(_make_event(), hours_ago=24 * 30)
    _attend(lea, past)
    _attend(marc, past)
    for requester, recipient in ((lea, marc), (marc, lea)):
        EventConnection.objects.create(
            requester=requester, recipient=recipient, event=past, status="shared"
        )
    for number, status in enumerate(("no_show", "waitlist", "confirmed"), 2):
        _book(
            lea,
            _event(
                title=status, date_time=timezone.now() - timedelta(days=30 * number)
            ),
            status,
        )
    booked = _event(title="Soon")
    _book(lea, booked)

    answer = _get(_app(lea), "bookings")

    assert [
        (entry["event"]["booking"]["label"], entry["matches"], entry["actions"])
        for entry in answer["past"]
    ] == [
        (
            "Attended",
            "1 mutual match",
            [
                {
                    "label": "My connections",
                    "path": f"/en/events/{past.pk}/attendees/",
                }
            ],
        ),
        ("Missed", None, []),
        ("No spot", None, []),
        ("Past", None, []),
    ]
    assert [e["cancel"] for e in answer["upcoming"]] == ["Cancel Registration"]
    assert answer["matchesPath"] == "/en/connections/"
    for language in LANGUAGES:
        for entry in _get(_app(lea), "bookings", language)["past"]:
            _assert_page_says(
                lea,
                f"/{language}/my-events/",
                [entry["event"]["booking"]["label"], entry["matches"]],
            )


# --------------------------------------------------------------------------
# A request to connect
# --------------------------------------------------------------------------


@pytest.fixture
def request_from_marc(lea):
    marc = _person("marc")
    event = _end_event(_make_event())
    _attend(lea, event)
    _attend(marc, event)
    return EventConnection.objects.create(
        requester=marc, recipient=lea, event=event, requester_note="The red scarf!"
    )


@pytest.mark.parametrize(
    "accept, status, text",
    [
        (True, ("accepted", "coach_reviewing"), "A coach will help"),
        (False, ("declined",), "declined"),
    ],
)
def test_answering_a_request(lea, request_from_marc, accept, status, text):
    app = _app(lea)
    (row,) = _get(app, "matches")["received"]
    assert row["note"] == "The red scarf!"
    path = f"matches/{row['id']}/answer"
    with patch("crush_lu.views_connections.notify_connection_accepted") as notify:
        answer = _post(app, path, {"accept": accept})
    assert text in answer.json()["message"]
    request_from_marc.refresh_from_db()
    assert request_from_marc.status in status
    assert notify.called is accept
    # Answered is answered.
    again = _post(app, path, {"accept": not accept})
    assert again.status_code == 409
    assert again.json()["message"] == "This connection is no longer available."


def test_a_request_is_only_for_whom_it_was_sent_to(lea, request_from_marc):
    path = f"matches/{request_from_marc.pk}/answer"
    marc = _app(request_from_marc.requester)
    assert _post(marc, path, {"accept": True}).status_code == 404
    assert _post(_app(lea), path, {"accept": "yes"}).status_code == 400
    EventConnection.objects.update(flow=EventConnection.FLOW_CRUSH)
    assert _post(_app(lea), path, {"accept": True}).status_code == 409
    request_from_marc.refresh_from_db()
    assert request_from_marc.status == "pending"


# --------------------------------------------------------------------------
# The verification call
# --------------------------------------------------------------------------


@pytest.fixture
def invite(lea, coach):
    _change(
        lea,
        verification_status="pending",
        is_approved=False,
        phone_verified=True,
        phone_number="+352621111111",
        assigned_coach=coach,
    )
    submission = ProfileSubmission.objects.create(
        profile=CrushProfile.objects.get(user=lea), coach=coach, status="pending"
    )
    start = (timezone.now() + timedelta(days=2)).replace(second=0, microsecond=0)
    return VerificationCallInvite.objects.create(
        submission=submission,
        coach=coach,
        status="offered",
        first=start,
        second=start + timedelta(hours=1),
    )


@pytest.fixture
def mine():
    """The coach has claimed this member (``services.verification_claim``)."""
    with patch("crush_lu.services.call_invites.claim_state") as state:
        state.return_value.mine = True
        yield


def test_booking_the_call(lea, invite, mine):
    app = _app(lea)
    assert _cards(_get(app, "home"))["call"]["actions"] == [
        {"button": "Choose a time", "path": "/en/verification/call/"}
    ]
    offered = _get(app, "call")
    assert len(offered["choices"]) == 2
    _compare_with_the_apps_copy("call", offered)
    for language in LANGUAGES:
        _assert_page_says(
            lea,
            f"/{language}/verification/call/",
            {**_get(app, "call", language), "revision": None},
        )

    choice = {"action": "book", "choice": "1", "revision": offered["revision"]}
    answer = _post(app, "call", choice)
    assert answer.json() == {"message": "Verification call confirmed"}
    slot = ScreeningSlot.objects.get()
    assert slot.start_at == invite.second

    booked = _get(app, "call")
    assert booked["isBooked"]
    assert booked["otherTimes"] == "Cancel this call and request new times"
    _compare_with_the_apps_copy("call_booked", booked)
    _assert_page_says(
        lea,
        "/en/verification/call/",
        {**booked, "revision": None, "confirm": None},
    )
    # The first answer again: it was for an invitation that has changed.
    assert _post(app, "call", choice).status_code == 409

    ask = {"action": "request", "revision": booked["revision"]}
    assert _post(app, "call", ask).status_code == 200
    card = _cards(_get(app, "home"))["call"]
    assert (card["title"], card["actions"]) == ("New times requested", [])


def test_without_an_invitation_there_is_no_call(lea):
    app = _app(lea)
    assert _get(app, "call")["text"] == "There is no current invitation."
    assert _post(app, "call", {"action": "book"}).status_code == 409


# --------------------------------------------------------------------------
# Another coach
# --------------------------------------------------------------------------


def test_asking_for_another_coach(lea, coach):
    app = _app(lea)
    assert app.get(f"{API}/coach-change/").json()["code"] == "no_coach"
    assert _post(app, "coach-change", {"reason": "other"}).status_code == 409

    _change(lea, assigned_coach=coach)
    form = _get(app, "coach-change")
    _compare_with_the_apps_copy("coach_change", form)
    for language in LANGUAGES:
        _assert_page_says(
            lea, f"/{language}/my-coach/change/", _get(app, "coach-change", language)
        )

    assert _post(app, "coach-change", {"reason": "nope"}).status_code == 409
    assert _post(app, "coach-change", {"reason": ["other"]}).status_code == 400
    answer = _post(app, "coach-change", {"reason": "language", "note": " FR "})
    assert answer.json()["message"].startswith("Thanks, we got your request.")
    change = CoachChangeRequest.objects.get()
    assert (change.user, change.current_coach, change.note) == (lea, coach, "FR")
    assert len(mail.outbox) == 1

    waiting = _get(app, "coach-change")["waiting"]
    _assert_page_says(lea, "/en/my-coach/change/", waiting)
    assert _post(app, "coach-change", {"reason": "other"}).status_code == 409
    assert CoachChangeRequest.objects.count() == 1


# --------------------------------------------------------------------------
# What the app is tested with
# --------------------------------------------------------------------------


def test_the_apps_copy_of_a_full_start_page(lea, coach):
    marc = _person("marc")
    past = _end_event(_make_event(), hours_ago=24 * 30)
    _attend(lea, past)
    _attend(marc, past)
    EventConnection.objects.create(requester=marc, recipient=lea, event=past)
    _change(lea, on_break_at=timezone.now(), assigned_coach=coach)
    _membership(lea)
    _book(lea, _event(registration_fee=15), "pending")
    with patch("crush_lu.views_wallet._is_google_wallet_configured", return_value=True):
        home = _home(lea)
    assert list(_cards(home)) == ["break", "requests", "payment"]
    _compare_with_the_apps_copy("home_full", home)
