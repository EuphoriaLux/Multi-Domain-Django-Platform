"""Verify Graph mailbox routing without token acquisition or network calls."""

import base64
from email import message_from_bytes
from unittest.mock import Mock

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.core.mail import EmailMessage

from azureproject.graph_email_backend import GraphEmailBackend

OBJECT_ID = "b9c9ad0e-2963-45ed-951a-e77280987aba"


@pytest.fixture
def graph(monkeypatch):
    monkeypatch.delenv("MAXLOOKING_DEFAULT_FROM_EMAIL", raising=False)
    monkeypatch.delenv("MAXLOOKING_GRAPH_MAILBOX_ID", raising=False)
    backend = GraphEmailBackend(
        tenant_id="test", client_id="test", client_secret="test"
    )
    monkeypatch.setattr(backend, "get_access_token", lambda: "mock")
    post = Mock(return_value=Mock(status_code=202))
    monkeypatch.setattr("requests.post", post)
    return backend, post


def message(sender):
    return EmailMessage("Test", "Test", sender, ["recipient@example.invalid"])


def test_shared_mailbox_preserves_mime_from_and_other_senders(graph, monkeypatch):
    backend, post = graph
    monkeypatch.setenv("MAXLOOKING_GRAPH_MAILBOX_ID", OBJECT_ID.upper())
    sender = "MaxLooking <NoReply@maxlooking.lu>"
    messages = [
        message(sender),
        message("noreply@crush.lu"),
        message("info@powerup.lu"),
    ]
    assert backend.send_messages(messages) == 3
    prefix = "https://graph.microsoft.com/v1.0/users/"
    assert [call.args[0] for call in post.call_args_list] == [
        f"{prefix}{OBJECT_ID}/sendMail",
        f"{prefix}noreply%40crush.lu/sendMail",
        f"{prefix}info%40powerup.lu/sendMail",
    ]
    mime = message_from_bytes(base64.b64decode(post.call_args_list[0].kwargs["data"]))
    assert mime["From"] == sender


def test_only_configured_maxlooking_sender_uses_override(graph, monkeypatch):
    backend, post = graph
    default = message("noreply@maxlooking.lu")
    backend.send_messages([default])
    assert post.call_args.args[0].endswith("/noreply%40maxlooking.lu/sendMail")
    monkeypatch.setenv("MAXLOOKING_DEFAULT_FROM_EMAIL", "alerts@maxlooking.lu")
    monkeypatch.setenv("MAXLOOKING_GRAPH_MAILBOX_ID", OBJECT_ID)
    backend.send_messages([default])
    assert post.call_args.args[0].endswith("/noreply%40maxlooking.lu/sendMail")
    backend.send_messages([message("alerts@maxlooking.lu")])
    assert post.call_args.args[0].endswith(f"/{OBJECT_ID}/sendMail")
    monkeypatch.setenv("MAXLOOKING_DEFAULT_FROM_EMAIL", "info@powerup.lu")
    backend.send_messages([message("info@powerup.lu")])
    assert post.call_args.args[0].endswith("/info%40powerup.lu/sendMail")


@pytest.mark.parametrize(
    "value",
    [
        "not-an-id",
        OBJECT_ID + "/messages",
        OBJECT_ID.replace("-", ""),
        "00000000-0000-0000-0000-000000000000",
    ],
)
def test_invalid_override_rejects_only_maxlooking(graph, monkeypatch, value):
    backend, post = graph
    monkeypatch.setenv("MAXLOOKING_GRAPH_MAILBOX_ID", value)
    with pytest.raises(ImproperlyConfigured, match="MAXLOOKING_GRAPH_MAILBOX_ID"):
        backend.send_messages([message("noreply@maxlooking.lu")])
    post.assert_not_called()
    assert backend.send_messages([message("noreply@crush.lu")]) == 1


def test_empty_override_keeps_address_lookup(graph, monkeypatch):
    backend, post = graph
    monkeypatch.setenv("MAXLOOKING_GRAPH_MAILBOX_ID", "")
    assert backend.send_messages([message("noreply@maxlooking.lu")]) == 1
    assert post.call_args.args[0].endswith("/noreply%40maxlooking.lu/sendMail")


def test_silent_batch_continues_after_invalid_maxlooking_id(graph, monkeypatch):
    backend, post = graph
    backend.fail_silently = True
    monkeypatch.setenv("MAXLOOKING_GRAPH_MAILBOX_ID", "bad-id")
    messages = [message("noreply@maxlooking.lu"), message("info@powerup.lu")]
    assert backend.send_messages(messages) == 1
    post.assert_called_once()
    assert post.call_args.args[0].endswith("/info%40powerup.lu/sendMail")
