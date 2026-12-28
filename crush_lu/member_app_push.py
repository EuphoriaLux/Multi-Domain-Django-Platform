"""Alerts that only the member app (Flutter, ``mobile/app``) shows.

The website, the App Store app and the Play Store app never alerted anyone
about a Connect chat message or an accepted request, and they stay as they
are. In the member app both open the chat itself.

An alert must never get in the way of the message or answer behind it, so
nothing here raises.
"""

import logging

from django.core.cache import cache
from django.utils.translation import gettext as _

from . import android_push, ios_push
from .push_notifications import get_user_language_url, user_language_context

logger = logging.getLogger(__name__)

PREVIEW_LENGTH = 120
# The app asks for new messages every few seconds while a chat is open.
CHAT_ON_SCREEN_SECONDS = 12


def _chat_on_screen_key(chat, user):
    # A Connect chat and an event match can have the same number.
    kind = chat._meta.model_name
    return f"crush_lu:chat_on_screen:{kind}:{chat.pk}:{user.pk}"


def chat_is_on_screen(chat, user):
    """Called on each of those requests: no alert for what is being read."""
    cache.set(_chat_on_screen_key(chat, user), True, CHAT_ON_SCREEN_SECONDS)


def is_reading(chat, user):
    return bool(cache.get(_chat_on_screen_key(chat, user)))


def _alert(user, title, body, chat, preference_key):
    alert = {
        "title": title,
        "body": body,
        "url": get_user_language_url(
            user, "crush_lu:connect_week_chat_detail", kwargs={"chat_id": chat.pk}
        ),
        "tag": f"connect-chat-{chat.pk}",
        "preference_key": preference_key,
        "member_app_only": True,
    }
    ios_push.send_native_push_notification(user, **alert)
    android_push.send_native_android_push_notification(user, **alert)


def alert_chat_message(message):
    """Tell the partner about a new Connect chat message."""
    try:
        chat = message.chat
        partner = chat.get_other_participant(message.sender)
        if is_reading(chat, partner):
            return
        text = message.message
        if len(text) > PREVIEW_LENGTH:
            text = f"{text[:PREVIEW_LENGTH].rstrip()}…"
        with user_language_context(partner):
            title = _("New message from %(name)s") % {
                "name": message.sender.first_name or _("A member")
            }
        _alert(partner, title, text, chat, "new_messages")
    except Exception:
        logger.exception("Alert for Connect chat message %s failed", message.pk)


def alert_request_accepted(weekly_request):
    """Tell the requester that the answer was yes and the chat is open."""
    try:
        requester = weekly_request.requester
        with user_language_context(requester):
            title = _("It's mutual!")
            body = _("%(name)s said yes. Your chat is open.") % {
                "name": weekly_request.recipient.first_name or _("A member")
            }
        _alert(requester, title, body, weekly_request.chat, "new_connections")
    except Exception:
        logger.exception("Alert for accepted request %s failed", weekly_request.pk)
