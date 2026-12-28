"""The WhatsApp chats of the coaches in the member app
(``crush_lu/api_member_app_screens_coach_whatsapp.py``)."""

import json
import os
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.core.cache import cache
from django.utils import timezone

from crush_lu.services import coach_whatsapp
from crush_lu.tests.test_coach_whatsapp_inbox import (
    COACH_NUMBER_ID,
    MAIN_NUMBER_ID,
    MEMBER_WA,
    OTHER_COACH_NUMBER_ID,
    _inbound,
    _make_member,
    graph_response,
    meta_settings,
)
from crush_lu.tests.test_member_app_api import APP_FIXTURES, _shape
from crush_lu.tests.test_member_app_booking import LANGUAGES
from crush_lu.tests.test_member_app_screens import (
    _app,
    _get,
    _kind,
    _post,
    _words,
)
from crush_lu.tests.test_member_app_screens_coach import coach_page, make_team
from hub.models import WhatsAppInboundMessage, WhatsAppMessage

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

INBOX = "/en/coach/whatsapp/"
SUPPORT = "/en/coach/whatsapp/support/"
STRANGER = "352621000099"


@pytest.fixture(autouse=True)
def app_on(settings):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True
    with meta_settings:
        yield


@pytest.fixture
def team():
    """A coach with a number of their own, and one without."""
    team = make_team()
    _number(team.coach, COACH_NUMBER_ID)
    team.app = _app(team.coach_user)
    team.bea = _make_member()
    return team


def _number(coach, number):
    coach.whatsapp_phone_number_id = number
    coach.save(update_fields=["whatsapp_phone_number_id"])


def _wrote(kind, about, **more):
    """A photo, a recording or a file from the member."""
    return _inbound(
        message_type=kind, text="", payload={kind: {"id": "M1", **about}}, **more
    )


def _replied(team, words, number=COACH_NUMBER_ID, status="delivered", **more):
    return WhatsAppMessage.objects.create(
        user=team.coach_user,
        recipient=MEMBER_WA,
        text=words,
        business_phone_number_id=number,
        status=status,
        **more,
    )


@pytest.fixture
def chats(team):
    """A chat with everything in it, and one that is too old to answer."""
    long_ago = timezone.now() - timedelta(days=3)
    team.first = _inbound(text="Hi coach, when is the call?")
    _replied(team, "Tomorrow at six.", status="read")
    _wrote("image", {"mime_type": "image/jpeg", "caption": "My new photo"})
    _wrote("audio", {"mime_type": "audio/ogg", "voice": True})
    _wrote("document", {"mime_type": "application/pdf", "filename": "cv.pdf"})
    _replied(team, "Thank you!", status="failed")
    team.old = _inbound(
        frm=STRANGER, contact_name="Sam", received_at=long_ago, is_read=True
    )
    return team


@pytest.fixture
def support(team):
    """The chats on the main number, and on one that nobody has any more."""
    team.first = _inbound(MAIN_NUMBER_ID, text="Is there a waiting list?")
    _replied(team, "Yes, there is.", number="")
    team.old = _inbound("4000", frm=STRANGER, contact_name="Sam")
    return team


def _chat(row, base=INBOX):
    return f"{base}{row.pk}/"


def _text(screen):
    return " ".join(_words(screen["blocks"]))


# --------------------------------------------------------------------------
# All chats
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_inbox_says_what_the_page_says(chats, language):
    # The app writes the number of new messages behind the name.
    coach_page(chats, INBOX, language, signs=r" \(\d\)")


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_support_inbox_says_what_the_page_says(support, language):
    coach_page(support, SUPPORT, language, signs=r" \(\d\)")


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("path", [INBOX, SUPPORT])
def test_nobody_has_written_yet(team, language, path):
    screen = coach_page(team, path, language)
    assert _kind(screen, "notice")


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("path", [INBOX, SUPPORT])
def test_a_coach_without_a_number(team, settings, language, path):
    _number(team.coach, "")
    settings.META_WHATSAPP_ACCESS_TOKEN = ""
    screen = coach_page(team, path, language)
    assert _kind(screen, "notice")


def test_a_chat_with_something_new_stands_out(chats):
    inbox = _get(chats.app, INBOX)
    bea, sam = _kind(inbox, "links")[-1]["items"]
    assert (bea["title"], bea["icon"]) == ("Bea Muller (4)", "unread")
    assert bea["path"] == _chat(chats.first)
    assert bea["text"].startswith("You: Thank you!\n")
    assert (sam["title"], sam["icon"]) == ("Sam", "chat")
    assert sam["text"].endswith(" · Not a member · Reply window closed")


# --------------------------------------------------------------------------
# One chat
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
def test_a_chat_says_what_the_page_says(chats, language):
    for row in (chats.first, chats.old):
        coach_page(chats, _chat(row), language)


@pytest.mark.parametrize("language", LANGUAGES)
def test_a_support_chat_says_what_the_page_says(support, language):
    for row in (support.first, support.old):
        coach_page(support, _chat(row, SUPPORT), language)


def test_opening_a_chat_reads_it(chats):
    new = WhatsAppInboundMessage.objects.filter(is_read=False)
    assert new.count() == 4
    _get(chats.app, _chat(chats.first))
    assert new.count() == 0


def test_what_a_member_sends(chats):
    (block,) = _kind(_get(chats.app, _chat(chats.first)), "bubbles")
    question, answer, photo, voice, file, thanks = block["items"]
    assert not question["isMine"]
    assert (answer["isMine"], answer["hasFailed"]) == (True, False)
    assert answer["note"].endswith(" · Read")
    assert thanks["hasFailed"]
    picture, words = photo["blocks"]
    assert picture["kind"] == "picture"
    assert picture["url"].endswith("/en/coach/whatsapp/media/2/")
    assert words["text"] == "Photo: My new photo"
    assert (voice["blocks"][0]["kind"], voice["blocks"][0]["type"]) == (
        "media",
        "audio",
    )
    ((download,),) = [
        part["actions"] for part in file["blocks"] if part["kind"] == "buttons"
    ]
    assert (download["button"], download["browser"]) == ("cv.pdf", True)


def test_a_file_the_app_can_not_show_is_a_download(team):
    row = _wrote("image", {"mime_type": "image/svg+xml"})
    (block,) = _kind(_get(team.app, _chat(row)), "bubbles")
    (message,) = block["items"]
    assert [part["kind"] for part in message["blocks"]] == ["buttons", "text"]


def _reply(team, row, words, base=INBOX):
    return _post(team.app, _chat(row, base), {"message": words})


@pytest.mark.parametrize("base, number", [(INBOX, COACH_NUMBER_ID), (SUPPORT, "")])
def test_answering(team, base, number):
    row = _inbound(number or MAIN_NUMBER_ID)
    sent = graph_response(body={"messages": [{"id": "wamid.OUT"}]})
    with patch("hub.whatsapp_service.requests.post", return_value=sent):
        answer = _reply(team, row, "See you there!", base)
    assert answer.status_code == 200
    assert answer.json()["path"] is None
    message = WhatsAppMessage.objects.get()
    assert (message.text, message.recipient) == ("See you there!", MEMBER_WA)
    assert message.business_phone_number_id == number


def test_a_reply_that_does_not_go_out_stays_in_the_field(team):
    row = _inbound()
    refused = graph_response(
        ok=False, status_code=400, body={"error": {"code": 1, "message": "No"}}
    )
    with patch("hub.whatsapp_service.requests.post", return_value=refused):
        answer = _reply(team, row, "Hello?")
    assert answer.status_code == 409
    assert answer.json()["message"] == (
        "WhatsApp didn't accept the message. Please try again."
    )
    assert _reply(team, row, " ").json()["message"] == "Write a message first."


def test_too_late_to_answer(chats):
    screen = _get(chats.app, _chat(chats.old))
    assert not _kind(screen, "form")
    assert _reply(chats, chats.old, "Hi").status_code == 409


# --------------------------------------------------------------------------
# Whose chats they are
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
def test_an_administrator_reads_the_chats_of_another_coach(chats, language):
    _number(chats.other_coach, OTHER_COACH_NUMBER_ID)
    row = _inbound(OTHER_COACH_NUMBER_ID, text="For the other coach")
    # Another coach's chat is as good as none.
    path = _chat(row).replace("/en/", f"/{language}/")
    assert chats.app.get(f"/api/app/v1/screens{path[3:]}").status_code == 404

    chats.coach_user.is_superuser = True
    chats.coach_user.save(update_fields=["is_superuser"])
    inbox = coach_page(
        chats, f"{INBOX}?coach={chats.other_coach.pk}", language, signs=r" \(\d\)"
    )
    assert "For the other coach" in _text(inbox)
    screen = coach_page(chats, _chat(row), language)
    assert not _kind(screen, "form")
    assert coach_whatsapp.unread_count(chats.other_coach) == 1


# --------------------------------------------------------------------------
# The app's own tests
# --------------------------------------------------------------------------


def test_the_screens_the_app_is_tested_with_look_like_real_ones(chats):
    """``WRITE_APP_FIXTURES=1`` writes them again."""
    paths = {
        "whatsappInbox": INBOX,
        "whatsappChat": _chat(chats.first),
        "whatsappChatClosed": _chat(chats.old),
    }
    current = {
        name: {"path": path, "screen": _get(chats.app, path)}
        for name, path in paths.items()
    }
    fixture = APP_FIXTURES / "coach_whatsapp.json"
    if os.environ.get("WRITE_APP_FIXTURES"):
        fixture.write_text(
            json.dumps(current, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    stored = json.loads(fixture.read_text(encoding="utf-8"))
    assert _shape(stored) == _shape(current)
