"""Crush Connect and its chats in the member app: ``/api/app/v1/connect/``.

The rules themselves are tested with the website's pages; this checks that the
app gets the same answers, sees no more than a page shows, and that only the
member app is alerted about messages.
"""

import json
import os
import uuid
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from crush_lu import android_push, ios_push
from crush_lu.models import (
    AndroidAppDevice,
    CrushProfile,
    IOSAppDevice,
    Notification,
    UserBlock,
    UserReport,
)
from crush_lu.models.crush_connect_cycle import (
    ConnectChatMessage,
    ConnectCycleCard,
    ConnectCycleFeedback,
    ConnectPairExclusion,
    ConnectReport,
    ConnectTemporaryChat,
    ConnectWeeklyRequest,
    ConnectWeekSession,
)
from crush_lu.services.connect_chat import send_message
from crush_lu.services.connect_cycle import (
    respond_to_weekly_request,
    send_weekly_request,
)
from crush_lu.tests.test_connect_chat_flows import _make_location, _make_open_chat
from crush_lu.tests.test_connect_week_experience import (
    _make_cycle_user,
    _reviewable_session_with_card,
)
from crush_lu.tests.test_crush_connect import (
    _login_eligible,
    _make_user,
    _set_gate_questions,
)
from crush_lu.tests.test_member_app_api import APP_FIXTURES, _shape

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

API = "/api/app/v1"
CONNECT = f"{API}/connect"
UA = {
    "ios": "CrushLUApp/2.0 CrushMember/2.0",
    "android": "CrushLUAndroid/2.0 CrushMember/2.0",
}


@pytest.fixture(autouse=True)
def connect_open(settings):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True


def _app(user, platform="android"):
    client = Client(HTTP_USER_AGENT=UA[platform])
    _login_eligible(client, user)
    return client


def _post(app, path, data=None):
    return app.post(path, data or {}, content_type="application/json")


@pytest.fixture
def lea():
    return _make_cycle_user("lea", gender="F", preferred_genders=["M"])


@pytest.fixture
def marc():
    user = _make_cycle_user("marc", gender="M", preferred_genders=["F"])
    _set_gate_questions(user)
    return user


@pytest.fixture
def app(lea):
    return _app(lea)


@pytest.fixture
def chat(lea, marc):
    return _make_open_chat(marc, lea)[2]


# --------------------------------------------------------------------------
# Who gets in
# --------------------------------------------------------------------------


GET_ROUTES = ("", "week/", "review/", "requests/", "chats/", "chats/1/")


@pytest.mark.parametrize("route", GET_ROUTES)
def test_nothing_without_a_session_or_with_the_api_switched_off(app, settings, route):
    assert Client().get(f"{CONNECT}/{route}").status_code == 401
    settings.MEMBER_APP_API_ENABLED = False
    assert app.get(f"{CONNECT}/{route}").status_code == 404


def test_answers_are_never_cached(app):
    assert "no-store" in app.get(f"{CONNECT}/")["Cache-Control"]


def test_a_member_still_preparing_gets_the_website_page():
    app = _app(_make_user(username="new", onboarded=False, premium=False))
    answer = app.get(f"{CONNECT}/")
    assert answer.status_code == 409
    assert answer.json()["code"] == "open_page"
    assert answer.json()["path"] == "/en/id/#unlock-connect"
    assert app.get(f"{CONNECT}/week/").json()["code"] == "open_page"
    assert app.get(f"{CONNECT}/requests/").json()["code"] == "open_page"
    assert not ConnectWeekSession.objects.exists()


def test_a_member_excluded_by_a_coach_gets_no_connect(marc):
    membership = marc.crush_connect_membership
    membership.excluded_by_coach = True
    membership.save(update_fields=["excluded_by_coach"])
    app = _app(marc)
    for route in ("", "week/", "requests/"):
        assert app.get(f"{CONNECT}/{route}").json()["code"] == "open_page", route


def test_without_a_coach_check_only_requests_and_chats_open():
    app = _app(_make_user(username="online", premium=False))  # LuxID only
    home = app.get(f"{CONNECT}/").json()
    assert home["week"] is None
    assert home["visible"] is True
    assert app.get(f"{CONNECT}/week/").json()["code"] == "open_page"
    assert app.get(f"{CONNECT}/requests/").json() == {"items": []}


def test_a_photo_a_coach_sent_back_is_asked_for_first(app, lea):
    CrushProfile.objects.filter(user=lea).update(photo_review_status="needs_revision")
    answer = app.get(f"{CONNECT}/week/").json()
    assert answer["path"].startswith("/en/id/")
    assert "section=photos" in answer["path"]
    assert "updated profile photo" in answer["message"]
    assert not ConnectWeekSession.objects.exists()


def test_a_pause_hides_the_week_and_can_be_ended(app, lea):
    lea.crush_connect_membership.pause()
    home = app.get(f"{CONNECT}/").json()
    assert (home["paused"], home["week"]) == (True, None)
    assert app.get(f"{CONNECT}/requests/").json()["code"] == "open_page"

    assert _post(app, f"{CONNECT}/reactivate/").status_code == 200
    home = app.get(f"{CONNECT}/").json()
    assert (home["paused"], home["week"]["days"]) == (False, 5)


def test_reactivating_never_lifts_a_coach_exclusion(app, lea):
    membership = lea.crush_connect_membership
    membership.pause()
    membership.excluded_by_coach = True
    membership.save(update_fields=["excluded_by_coach"])
    assert _post(app, f"{CONNECT}/reactivate/").json()["code"] == "open_page"
    membership.refresh_from_db()
    assert membership.is_paused


@pytest.mark.parametrize("platform, seen", [("android", True), ("ios", False)])
def test_the_iphone_app_has_no_coachs_pick(platform, seen):
    """It belongs to Premium, which does not exist there (``premium_hidden``)."""
    from crush_lu.models.crush_connect import ConnectCoachPick
    from crush_lu.tests.test_crush_connect import _coach_for

    member = _make_user(username="member", preferred_genders=["F"])
    candidate = _make_user(username="candidate", gender="F", premium=False)
    ConnectCoachPick.objects.create(
        member=member, candidate=candidate, coach=_coach_for(member)
    )
    home = _app(member, platform).get(f"{CONNECT}/").json()
    assert (home["coachPick"] is not None) is seen
    assert "premium" not in json.dumps(home).lower()


# --------------------------------------------------------------------------
# Connect Week
# --------------------------------------------------------------------------


def test_todays_card_shows_the_member_and_never_their_answers(app, marc):
    week = app.get(f"{CONNECT}/week/").json()
    (card,) = week["cards"]
    assert card["member"]["name"] == "Marc"
    assert card["member"]["ageRange"] == marc.crushprofile.age_range
    photo = card["member"]["photos"][0]["url"]
    assert photo.endswith(f"/media/profile/{marc.pk}/photo_1/")
    # The address carries no secret: only the session leads on to the file.
    assert app.get(photo)["Location"].startswith("https://teststorageaccount.")
    assert "/login/" in Client().get(photo)["Location"]
    assert len(card["questions"]) == 3
    assert all(set(question) == {"id", "text"} for question in card["questions"])
    # Neither the exact age, nor the surname or the address.
    text = json.dumps(week)
    for secret in (marc.email, "date_of_birth", "owner_answer", "Luxembourg City"):
        assert secret not in text


def test_guesses_are_saved_once_and_only_when_complete(app, marc):
    card = app.get(f"{CONNECT}/week/").json()["cards"][0]
    url = f"{CONNECT}/week/cards/{card['id']}/answer/"
    ids = [question["id"] for question in card["questions"]]

    for bad in ({}, {str(ids[0]): True}, {str(pk): "yes" for pk in ids}):
        assert _post(app, url, {"answers": bad}).status_code == 409, bad
    assert _post(app, url, {"answers": [True]}).status_code == 400
    assert not ConnectCycleCard.objects.get(pk=card["id"]).is_completed

    guesses = {str(ids[0]): True, str(ids[1]): False, str(ids[2]): True}
    assert _post(app, url, {"answers": guesses}).status_code == 200
    stored = ConnectCycleCard.objects.get(pk=card["id"])
    assert stored.answers_json["guesses"] == guesses
    assert _post(app, url, {"answers": guesses}).status_code == 409

    (card,) = app.get(f"{CONNECT}/week/").json()["cards"]
    assert (card["done"], card["questions"]) == (True, [])


def test_nobody_answers_someone_elses_card(app, marc):
    card = app.get(f"{CONNECT}/week/").json()["cards"][0]
    other = _app(_make_cycle_user("other", gender="F"))
    answer = _post(other, f"{CONNECT}/week/cards/{card['id']}/answer/", {"answers": {}})
    assert (answer.status_code, answer.json()["code"]) == (404, "not_found")


def test_a_photo_without_consent_stays_away(app, marc):
    app.get(f"{CONNECT}/week/")
    marc.crush_connect_membership.photo_share_consent = False
    marc.crush_connect_membership.save(update_fields=["photo_share_consent"])
    assert app.get(f"{CONNECT}/week/").json()["cards"] == []


def test_the_review_offers_one_request(app, lea, marc):
    _session, card = _reviewable_session_with_card(lea, marc)
    assert app.get(f"{CONNECT}/week/").json() == {"reviewOpen": True}
    review = app.get(f"{CONNECT}/review/").json()
    assert (review["open"], review["sent"]) == (True, None)
    assert review["cards"][0]["suggested"] is True

    url = f"{CONNECT}/review/{card.pk}/request/"
    assert _post(app, url).status_code == 200
    again = _post(app, url)
    assert (again.status_code, again.json()["code"]) == (409, "already_sent")
    assert ConnectWeeklyRequest.objects.get().recipient == marc

    sent = app.get(f"{CONNECT}/review/").json()["sent"]
    assert (sent["name"], sent["status"], sent["chatId"]) == ("Marc", "pending", None)


def test_no_review_while_the_week_runs(app):
    app.get(f"{CONNECT}/week/")
    answer = app.get(f"{CONNECT}/review/")
    assert (answer.status_code, answer.json()["code"]) == (409, "not_open")


def test_the_verdict_on_last_week(app, lea):
    ConnectWeekSession.objects.create(
        user=lea,
        status=ConnectWeekSession.Status.COMPLETED,
        completed_at=timezone.now(),
    )
    feedback = app.get(f"{CONNECT}/week/").json()["feedback"]
    sentiment = feedback["sentiments"][0]["value"]
    url = f"{CONNECT}/week/feedback/"
    assert _post(app, url, {"sentiment": "junk"}).json()["code"] == "incomplete"
    assert _post(app, url, {"sentiment": sentiment}).status_code == 200
    assert ConnectCycleFeedback.objects.get().sentiment == sentiment
    assert app.get(f"{CONNECT}/week/").json()["feedback"] is None


# --------------------------------------------------------------------------
# Requests
# --------------------------------------------------------------------------


@pytest.fixture
def request_from_marc(lea, marc):
    session, _card = _reviewable_session_with_card(marc, lea)
    return send_weekly_request(session, marc, lea)


def test_accepting_opens_a_chat(app, request_from_marc):
    assert app.get(f"{CONNECT}/").json()["requests"] == 1
    assert app.get(f"{API}/home/").json()["connectBadge"] == 1
    (item,) = app.get(f"{CONNECT}/requests/").json()["items"]
    assert item["member"]["name"] == "Marc"

    url = f"{CONNECT}/requests/{item['id']}/answer/"
    assert _post(app, url, {"accept": "yes"}).status_code == 400
    answer = _post(app, url, {"accept": True}).json()
    chat = ConnectTemporaryChat.objects.get()
    assert answer["chatId"] == chat.pk
    assert app.get(f"{CONNECT}/chats/{chat.pk}/").json()["partner"]["name"] == "Marc"


def test_declining_is_final_and_silent(app, marc, request_from_marc):
    url = f"{CONNECT}/requests/{request_from_marc.pk}/answer/"
    answer = _post(app, url, {"accept": False}).json()
    assert answer["chatId"] is None
    assert ConnectPairExclusion.objects.exists()
    assert not Notification.objects.filter(user=marc).exists()
    assert _post(app, url, {"accept": True}).json()["code"] == "gone"


def test_only_the_recipient_answers(marc, request_from_marc):
    url = f"{CONNECT}/requests/{request_from_marc.pk}/answer/"
    assert _post(_app(marc), url, {"accept": True}).status_code == 404


# --------------------------------------------------------------------------
# Chat
# --------------------------------------------------------------------------


def test_a_conversation(app, marc, chat):
    url = f"{CONNECT}/chats/{chat.pk}"
    send_message(chat, marc, "Hello Lea!")
    (item,) = app.get(f"{CONNECT}/chats/").json()["items"]
    assert (item["unread"], item["lastMessage"]["text"]) == (1, "Hello Lea!")

    # Opening the chat reads it.
    opened = app.get(f"{url}/").json()
    assert [message["text"] for message in opened["messages"]] == ["Hello Lea!"]
    assert app.get(f"{CONNECT}/chats/").json()["items"][0]["unread"] == 0

    # Sending twice after a lost answer posts once.
    data = {"text": "Hi Marc!", "submissionId": str(uuid.uuid4())}
    sent = _post(app, f"{url}/send/", data).json()
    assert _post(app, f"{url}/send/", data).json()["message"] == sent["message"]
    assert sent["message"]["mine"] is True
    assert sent["closes_label"]
    assert ConnectChatMessage.objects.count() == 2

    # Live: only what is new, and reading it.
    send_message(chat, marc, "Coffee?")
    new = app.get(f"{url}/messages/", {"after": sent["message"]["id"]}).json()
    (message,) = new["messages"]
    assert (message["text"], message["mine"]) == ("Coffee?", False)
    assert set(message) == {"id", "text", "mine", "sent_at"}
    assert _post(app, f"{url}/read/", {"messageIds": [message["id"]]}).json()["ok"]
    assert ConnectChatMessage.objects.get(pk=message["id"]).read_at


@pytest.mark.parametrize(
    "path, data, status",
    [
        ("send/", {"text": "   "}, 409),
        ("send/", {"text": "Hi", "submissionId": "no-uuid"}, 409),
        ("send/", {"text": 5}, 409),
        ("read/", {"messageIds": "1"}, 400),
        ("read/", {"messageIds": [0]}, 400),
        ("read/", {"messageIds": [None]}, 400),
        ("plan/", {"date": "2027-01-05"}, 409),
        ("plan/", {"place": "Café", "date": "soon"}, 409),
        ("plan/answer/", {"action": "accept"}, 400),
    ],
)
def test_bad_input_changes_nothing(app, chat, path, data, status):
    answer = _post(app, f"{CONNECT}/chats/{chat.pk}/{path}", data)
    assert answer.status_code == status
    assert not ConnectChatMessage.objects.exists()


def test_a_bad_cursor(app, chat):
    url = f"{CONNECT}/chats/{chat.pk}/messages/"
    for query in ({"after": "x"}, {"after": 1, "before": 2}, {"before": -1}):
        assert app.get(url, query).status_code == 400


def test_a_stranger_finds_no_chat(chat):
    stranger = _app(_make_cycle_user("stranger"))
    url = f"{CONNECT}/chats/{chat.pk}"
    assert stranger.get(f"{url}/").status_code == 404
    assert stranger.get(f"{url}/messages/").status_code == 404
    for path in ("send/", "read/", "plan/", "plan/answer/", "block/"):
        assert _post(stranger, f"{url}/{path}").status_code == 404, path


def test_the_chat_goes_when_the_partner_is_no_longer_verified(app, marc, chat):
    CrushProfile.objects.filter(user=marc).update(verification_status="rejected")
    assert app.get(f"{CONNECT}/chats/").json()["items"] == []
    assert app.get(f"{CONNECT}/chats/{chat.pk}/").status_code == 404


def test_without_photo_consent_neither_photo_nor_badge(app, marc, chat):
    marc.crush_connect_membership.photo_share_consent = False
    marc.crush_connect_membership.save(update_fields=["photo_share_consent"])
    partner = app.get(f"{CONNECT}/chats/{chat.pk}/").json()["partner"]
    assert (partner["name"], partner["photos"], partner["badge"]) == ("Marc", [], None)
    assert app.get(f"{CONNECT}/chats/").json()["items"][0]["photo"] is None


def test_planning_a_coffee(app, lea, marc, chat):
    cafe = _make_location(commercial_terms="secret terms")
    his, url = _app(marc), f"{CONNECT}/chats/{chat.pk}"
    opened = app.get(f"{url}/")
    assert opened.json()["venues"][0]["name"] == "Café de Paris"
    assert "secret terms" not in opened.content.decode()

    day = (timezone.localdate() + timedelta(days=3)).isoformat()
    plan = _post(
        app, f"{url}/plan/", {"venueId": cafe.pk, "date": day, "time": "18:30"}
    ).json()["plan"]
    assert (plan["place"], plan["date"], plan["mine"]) == ("Café de Paris", day, True)
    # Agreeing is the other person's step.
    own = _post(app, f"{url}/plan/answer/", {"action": "accept"})
    assert own.json()["code"] == "cannot_self_accept"

    plan = _post(his, f"{url}/plan/answer/", {"action": "accept"}).json()["plan"]
    assert (plan["status"], plan["mine"]) == ("accepted", False)
    _post(app, f"{url}/plan/answer/", {"action": "met"})
    assert app.get(f"{url}/").json()["plan"]["confirmedByMe"] is True
    done = _post(his, f"{url}/plan/answer/", {"action": "met"}).json()
    assert (done["plan"]["status"], done["status"]) == (
        "confirmed_by_both",
        "meeting_confirmed",
    )


# --------------------------------------------------------------------------
# Block and report
# --------------------------------------------------------------------------


def test_a_block_ends_the_chat_and_reads_as_closed(app, lea, marc, chat):
    answer = _post(app, f"{CONNECT}/chats/{chat.pk}/block/", {"tellCoach": True})
    assert answer.status_code == 200
    assert UserBlock.objects.filter(blocker=lea, blocked=marc).exists()
    assert ConnectReport.objects.get().reported_user == marc

    # The other side is not told why.
    his = _app(marc)
    assert his.get(f"{CONNECT}/chats/").json()["items"][0]["status"] == "closed"
    opened = his.get(f"{CONNECT}/chats/{chat.pk}/").json()
    assert (opened["status"], opened["is_open"]) == ("closed", False)
    refused = _post(his, f"{CONNECT}/chats/{chat.pk}/send/", {"text": "Hey?"}).json()
    assert refused["message"] == "This conversation has ended."
    assert "block" not in json.dumps([opened, refused]).lower()


def test_reporting_from_a_chat_can_also_block(app, lea, marc, chat):
    reasons = app.get(f"{API}/report-reasons/").json()["items"]
    assert "harassment" in [reason["value"] for reason in reasons]
    data = {
        "reason": "harassment",
        "details": "Rude.",
        "source": "connect_chat",
        "sourceId": chat.pk,
        "alsoBlock": True,
    }
    assert _post(app, f"{API}/members/{marc.pk}/report/", data).status_code == 200
    report = UserReport.objects.get()
    assert (report.reporter, report.reason, report.details) == (
        lea,
        "harassment",
        "Rude.",
    )
    chat.refresh_from_db()
    assert chat.status == ConnectTemporaryChat.Status.BLOCKED


def test_blocking_from_a_card_takes_the_card_away(app, lea, marc):
    app.get(f"{CONNECT}/week/")
    assert _post(app, f"{API}/members/{marc.pk}/block/").status_code == 200
    assert app.get(f"{CONNECT}/week/").json()["cards"] == []
    assert _post(app, f"{API}/members/{lea.pk}/block/").status_code == 400


# --------------------------------------------------------------------------
# Alerts: the member app only
# --------------------------------------------------------------------------


def _phone(user, model, token, agent, **fields):
    address = {
        IOSAppDevice: "device_token",
        AndroidAppDevice: "registration_token",
    }[model]
    return model.objects.create(
        user=user, user_agent=agent, **{address: token}, **fields
    )


@pytest.fixture
def alerts(settings):
    """What Apple and Google would get: ``[(device token, request body)]``."""
    sent = []

    class Accepted:
        status_code, text = 200, ""

    class Apple:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def post(self, url, headers, json):
            sent.append((url.rsplit("/", 1)[1], {**json, "headers": headers}))
            return Accepted()

    def google(_url, json, **_kwargs):
        sent.append((json["message"]["token"], json["message"]))
        return Accepted()

    config = {"bundle_id": "lu.crush.app", "host": "https://apple.test"}
    with (
        patch.object(ios_push, "_get_apns_config", return_value=config),
        patch.object(ios_push, "_build_apns_jwt", return_value="jwt"),
        patch.object(ios_push.httpx, "Client", Apple),
        patch.object(
            android_push, "_get_fcm_access_token", return_value=("token", "project")
        ),
        patch.object(android_push.requests, "post", google),
    ):
        yield sent


def test_only_the_member_app_is_alerted_about_a_message(
    lea, marc, chat, alerts, django_capture_on_commit_callbacks
):
    """The App Store and Play Store apps stay as they are."""
    _phone(lea, IOSAppDevice, "shell-1", "Mozilla CrushLUApp/1.0.2")
    _phone(lea, AndroidAppDevice, "shell-2", "Mozilla CrushLUAndroid/1.4")
    with django_capture_on_commit_callbacks(execute=True):
        send_message(chat, marc, "Hello Lea!")
    assert alerts == []

    _phone(lea, IOSAppDevice, "iphone", UA["ios"])
    _phone(lea, AndroidAppDevice, "android", UA["android"])
    _phone(marc, AndroidAppDevice, "his", UA["android"])
    _phone(lea, AndroidAppDevice, "muted", UA["android"], notify_new_messages=False)
    with django_capture_on_commit_callbacks(execute=True):
        send_message(chat, marc, "x" * 200)

    (iphone, apple), (android, google) = alerts
    assert (iphone, android) == ("iphone", "android")
    assert apple["aps"]["alert"]["title"] == "New message from Marc"
    assert google["notification"]["body"] == "x" * 120 + "…"
    path = f"/en/crush-connect/week/chats/{chat.pk}/"
    assert (apple["url"], google["data"]["url"]) == (path, path)
    # The newest message replaces the last alert of the same chat.
    tag = f"connect-chat-{chat.pk}"
    assert apple["headers"]["apns-collapse-id"] == tag
    assert google["android"]["notification"]["tag"] == tag


def test_no_alert_for_a_chat_on_the_screen(
    lea, marc, chat, alerts, django_capture_on_commit_callbacks
):
    _phone(lea, AndroidAppDevice, "android", UA["android"])
    _app(lea).get(f"{CONNECT}/chats/{chat.pk}/messages/")
    with django_capture_on_commit_callbacks(execute=True):
        send_message(chat, marc, "You are reading this")
    assert alerts == []


def test_a_message_is_sent_even_if_the_alert_fails(
    lea, marc, chat, django_capture_on_commit_callbacks
):
    with (
        patch.object(
            ios_push, "send_native_push_notification", side_effect=RuntimeError
        ),
        django_capture_on_commit_callbacks(execute=True),
    ):
        assert send_message(chat, marc, "Still here").pk


def test_a_yes_is_told_to_the_member_who_asked(
    marc, request_from_marc, alerts, django_capture_on_commit_callbacks
):
    CrushProfile.objects.filter(user=marc).update(preferred_language="fr")
    _phone(marc, AndroidAppDevice, "his", UA["android"])
    with django_capture_on_commit_callbacks(execute=True):
        respond_to_weekly_request(request_from_marc, accept=True)
    ((_token, message),) = alerts
    chat = ConnectTemporaryChat.objects.get()
    assert message["data"]["url"] == f"/fr/crush-connect/week/chats/{chat.pk}/"
    assert message["notification"]["body"] == (
        "Lea a dit oui. Votre conversation est ouverte."
    )


def test_a_no_is_not(
    marc, request_from_marc, alerts, django_capture_on_commit_callbacks
):
    _phone(marc, AndroidAppDevice, "his", UA["android"])
    with django_capture_on_commit_callbacks(execute=True):
        respond_to_weekly_request(request_from_marc, accept=False)
    assert alerts == []


# --------------------------------------------------------------------------
# The data the app's own tests run on
# --------------------------------------------------------------------------


def test_the_apps_test_data_matches_real_answers(app, lea, marc, chat):
    """``WRITE_APP_FIXTURES=1`` rewrites the files."""
    from crush_lu.models.crush_connect import Interest

    membership = marc.crush_connect_membership
    membership.languages = ["en", "fr"]
    membership.save(update_fields=["languages"])
    membership.interests.set(Interest.objects.order_by("pk")[:3])

    paul = _make_cycle_user("paul", gender="M", preferred_genders=["F"])
    _set_gate_questions(paul)
    ben = _make_cycle_user("ben", gender="M", preferred_genders=["F"])
    session, _card = _reviewable_session_with_card(ben, lea)
    send_weekly_request(session, ben, lea)

    cafe = _make_location()
    send_message(chat, lea, "Hello Marc!")
    send_message(chat, marc, "Hi Lea, coffee this week?")
    day = (timezone.localdate() + timedelta(days=3)).isoformat()
    _post(
        _app(marc),
        f"{CONNECT}/chats/{chat.pk}/plan/",
        {"venueId": cafe.pk, "date": day, "time": "18:30"},
    )

    def compare(name, path):
        answer = app.get(path)
        assert answer.status_code == 200, (name, answer.content)
        answer = answer.json()
        file = APP_FIXTURES / f"{name}.json"
        if os.getenv("WRITE_APP_FIXTURES"):
            file.write_text(json.dumps(answer, indent=2, ensure_ascii=False) + "\n")
        assert _shape(json.loads(file.read_text())) == _shape(answer), name
        return answer

    compare("connect_chats", f"{CONNECT}/chats/")
    ConnectWeekSession.objects.create(
        user=lea,
        status=ConnectWeekSession.Status.COMPLETED,
        completed_at=timezone.now(),
        started_at=timezone.now() - timedelta(days=9),
    )
    week = compare("connect_week", f"{CONNECT}/week/")
    compare("connect", f"{CONNECT}/")
    compare("connect_requests", f"{CONNECT}/requests/")
    compare("connect_chat", f"{CONNECT}/chats/{chat.pk}/")
    compare("connect_messages", f"{CONNECT}/chats/{chat.pk}/messages/")
    compare("report_reasons", f"{API}/report-reasons/")

    (card,) = week["cards"]
    answers = {str(question["id"]): True for question in card["questions"]}
    _post(app, f"{CONNECT}/week/cards/{card['id']}/answer/", {"answers": answers})
    ConnectWeekSession.objects.filter(user=lea).exclude(
        status="completed"
    ).get().open_weekly_review()
    compare("connect_review", f"{CONNECT}/review/")
