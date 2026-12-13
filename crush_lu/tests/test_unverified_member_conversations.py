"""Conversations of a member who is no longer verified.

Verification review of 2026-12-13, finding M12. A coach who rejects a member
at the door (photo mismatch) closes that member's profile for new matches.
The conversations the member already had stayed open in both directions:
Connect chats (messages, proposing a date venue) and the chat and contact
exchange of every event connection. Only new swipes and responses were
closed (``EventRegistration.can_make_connections``).

A conversation now needs both members verified for as long as it is used,
and comes back if the member is verified again.
"""

import pytest
from django.utils import timezone

from crush_lu.models import CrushProfile, EventConnection, EventRegistration
from crush_lu.services.connect_summary import _open_chats
from crush_lu.services.event_swipes import live_connect_chat, open_connect_chat
from crush_lu.services.member_context import MemberContextData
from crush_lu.tests.test_connect_chat_flows import CHATS_URL, _make_open_chat
from crush_lu.tests.test_connect_week_experience import _make_cycle_user
from crush_lu.tests.test_crush_connect import _login_eligible
from crush_lu.tests.test_dashboard_event_status import _make_event
from crush_lu.tests.test_profile_edit_connect_card import _make_member
from crush_lu.views_media import _are_connect_paired

CONNECTIONS_URL = "/en/connections/"


def _reject(user):
    """What a door rejection leaves behind on the profile."""
    CrushProfile.objects.filter(user=user).update(
        verification_status="rejected", is_approved=False, approved_at=None
    )
    user.refresh_from_db()


def _verify_again(user):
    CrushProfile.objects.filter(user=user).update(
        verification_status="verified",
        is_approved=True,
        approved_at=timezone.now(),
    )
    user.refresh_from_db()


def _detail_url(connection):
    return f"{CONNECTIONS_URL}{connection.pk}/"


# ---------------------------------------------------------------------------
# Connect chats
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_a_rejected_member_loses_the_connect_chat(client):
    me, target, chat = _make_open_chat()
    _reject(me)

    _login_eligible(client, me)
    assert client.get(f"{CHATS_URL}{chat.pk}/").status_code == 404
    sent = client.post(f"{CHATS_URL}{chat.pk}/send/", {"message": "Still here"})
    assert sent.status_code == 404
    assert chat.messages.count() == 0
    assert list(client.get(CHATS_URL).context["chats"]) == []


@pytest.mark.django_db
def test_the_partner_of_a_rejected_member_no_longer_sees_the_chat(client):
    me, target, chat = _make_open_chat()
    _reject(me)

    _login_eligible(client, target)
    assert client.get(f"{CHATS_URL}{chat.pk}/").status_code == 404
    assert list(client.get(CHATS_URL).context["chats"]) == []
    # The navigation badge counts the same chats as the list.
    assert not _open_chats(target).exists()


@pytest.mark.django_db
def test_the_chat_no_longer_opens_the_rejected_member_s_photo():
    me, target, chat = _make_open_chat()
    assert _are_connect_paired(target, me)
    _reject(me)
    assert not _are_connect_paired(target, me)


@pytest.mark.django_db
def test_the_chat_comes_back_when_the_member_is_verified_again(client):
    me, target, chat = _make_open_chat()
    _reject(me)
    _verify_again(me)

    _login_eligible(client, target)
    assert client.get(f"{CHATS_URL}{chat.pk}/").status_code == 200
    assert _open_chats(target).exists()


@pytest.mark.django_db
def test_a_withdrawn_approval_closes_the_chat_like_a_rejection(client):
    """Not only "rejected": an approval taken back for a revision counts too."""
    me, target, chat = _make_open_chat()
    CrushProfile.objects.filter(user=me).update(
        verification_status="pending", is_approved=False
    )

    _login_eligible(client, target)
    assert client.get(f"{CHATS_URL}{chat.pk}/").status_code == 404


# ---------------------------------------------------------------------------
# Event connections
# ---------------------------------------------------------------------------


def _connected_pair(status="shared", **extra):
    me = _make_member("me-conn@example.com")
    other = _make_member("other-conn@example.com")
    event = _make_event("Mixer", days_from_now=-3)
    for user in (me, other):
        EventRegistration.objects.create(event=event, user=user, status="attended")
    connection = EventConnection.objects.create(
        event=event, requester=me, recipient=other, status=status, **extra
    )
    return me, other, connection


@pytest.mark.django_db
def test_a_rejected_member_loses_the_connection_page_and_its_chat(client):
    me, other, connection = _connected_pair()
    _reject(me)

    client.force_login(me)
    page = client.get(_detail_url(connection))
    assert page.status_code == 302
    assert page["Location"].endswith(CONNECTIONS_URL)
    client.post(_detail_url(connection), {"message": "Still here"})
    assert connection.messages.count() == 0
    assert client.get(f"{_detail_url(connection)}messages/").status_code == 286

    listing = client.get(CONNECTIONS_URL)
    assert list(listing.context["active_connections"]) == []
    assert list(listing.context["sent_requests"]) == []


@pytest.mark.django_db
def test_the_other_member_no_longer_sees_a_rejected_member_s_connection(client):
    me, other, connection = _connected_pair()
    _reject(me)

    client.force_login(other)
    page = client.get(_detail_url(connection))
    assert page.status_code == 302
    client.post(_detail_url(connection), {"message": "Hello?"})
    assert connection.messages.count() == 0
    assert client.get(f"{_detail_url(connection)}messages/").status_code == 286
    assert list(client.get(CONNECTIONS_URL).context["active_connections"]) == []
    # The navigation badge counts the same connections as the list.
    assert MemberContextData(other).connection_count == 0


@pytest.mark.django_db
def test_two_verified_members_keep_their_connection(client):
    me, other, connection = _connected_pair()

    client.force_login(other)
    assert client.get(_detail_url(connection)).status_code == 200
    client.post(_detail_url(connection), {"message": "Hello!"})
    assert connection.messages.count() == 1
    assert client.get(f"{_detail_url(connection)}messages/").status_code == 200
    assert list(client.get(CONNECTIONS_URL).context["active_connections"]) == [
        connection
    ]
    assert MemberContextData(other).connection_count == 1


@pytest.mark.django_db
def test_the_connection_comes_back_when_the_member_is_verified_again(client):
    me, other, connection = _connected_pair()
    _reject(me)
    _verify_again(me)

    client.force_login(other)
    assert client.get(_detail_url(connection)).status_code == 200


@pytest.mark.django_db
def test_a_request_from_a_rejected_member_cannot_be_accepted(client):
    me, other, connection = _connected_pair(status="pending")
    _reject(me)

    client.force_login(other)
    assert list(client.get(CONNECTIONS_URL).context["received_requests"]) == []
    client.post(f"{CONNECTIONS_URL}{connection.pk}/accept/")
    connection.refresh_from_db()
    assert connection.status == "pending"


@pytest.mark.django_db
def test_a_private_crush_lead_does_not_reveal_what_became_of_the_other(client):
    """The crusher's lead exchanges nothing, so it stays as it was."""
    me, other, connection = _connected_pair(
        status="pending", flow=EventConnection.FLOW_CRUSH
    )
    _reject(other)

    client.force_login(me)
    assert client.get(_detail_url(connection)).status_code == 200
    assert list(client.get(CONNECTIONS_URL).context["sent_requests"]) == [connection]


@pytest.mark.django_db
def test_a_swipe_match_chat_is_not_offered_once_a_member_is_rejected(client):
    """No redirect into a Connect chat that would answer 404."""
    me = _make_cycle_user("swipe-me")
    target = _make_cycle_user("swipe-target")
    event = _make_event("Swipe night", days_from_now=-3)
    for user in (me, target):
        EventRegistration.objects.get_or_create(
            event=event, user=user, defaults={"status": "attended"}
        )
    connection = EventConnection.objects.create(
        event=event,
        requester=me,
        recipient=target,
        status="shared",
        flow=EventConnection.FLOW_SWIPE,
    )
    assert open_connect_chat(connection) is not None
    connection = EventConnection.objects.get(pk=connection.pk)
    assert live_connect_chat(connection) is not None

    _reject(me)
    connection = EventConnection.objects.get(pk=connection.pk)
    assert live_connect_chat(connection) is None
    _login_eligible(client, target)
    page = client.get(_detail_url(connection))
    assert page.status_code == 302
    assert page["Location"].endswith(CONNECTIONS_URL)
