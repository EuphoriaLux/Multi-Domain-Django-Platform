"""The WhatsApp chats of the coaches as screens of the member app: those on a coach's own
number, and those on the main number that all coaches answer. See
``api_member_app_coach``."""

from django.template.response import TemplateResponse
from django.utils.translation import gettext as _
from django.utils.translation import pgettext

from .api_member_app import _refused
from .api_member_app_coach import address, ask, coach_screen, find, local, went
from .api_member_app_form import question_json, section_json
from .api_member_app_screens import (
    act,
    bubble,
    bubbles,
    buttons,
    done,
    follow,
    form,
    heading,
    link,
    links,
    media,
    notice,
    page,
    picture,
    said,
    screen,
    text,
    to,
    tools,
)


def _moment(moment):
    return local(moment, "SHORT_DATETIME_FORMAT")


def _title(shown):
    return _("WhatsApp support") if shown.get("support") else _("WhatsApp")


# --------------------------------------------------------------------------
# All chats
# --------------------------------------------------------------------------


@coach_screen("coach_whatsapp_inbox", "support_whatsapp_inbox")
def inbox(request, shown):
    return page(
        _title(shown),
        heading(_title(shown)),
        text(_what_it_is(shown), quiet=True),
        *_other_inboxes(request, shown),
        _nothing(shown)
        or links(*(_chat(request, shown, chat) for chat in shown["conversations"])),
        # Somebody may write at any time.
        refresh=30,
    )


def _what_it_is(shown):
    if shown.get("support"):
        return _(
            "Messages people sent to the Crush.lu WhatsApp number. Every coach can read and answer them; replies go out from the Crush.lu number. You can reply for 24 hours after someone's last message."
        )
    if shown["read_only"]:
        return _(
            "Messages members sent to %(name)s's WhatsApp number. You can read them here; only the coach can reply."
        ) % {"name": shown["inbox_coach"].user.get_full_name()}
    return _(
        "Messages members sent to your WhatsApp number. You can reply for 24 hours after a member's last message."
    )


def _other_inboxes(request, shown):
    if not shown.get("support") and shown.get("support_whatsapp_enabled"):
        unread = shown["support_whatsapp_unread"]
        yield links(
            link(
                _("WhatsApp support"),
                address("support_whatsapp_inbox"),
                unread or "",
                "chat",
            )
        )
    if coaches := shown.get("coaches_with_numbers"):
        yield find(
            request,
            pgettext("coach whatsapp inbox", "Show"),
            question_json(
                "coach",
                "select",
                _("Coach"),
                str(shown["inbox_coach"].pk),
                options=[
                    {
                        "value": str(coach.pk),
                        "label": coach.user.get_full_name() or coach.user.username,
                    }
                    for coach in coaches
                ],
            ),
        )


def _nothing(shown):
    if not shown["has_inbox"]:
        if shown.get("support"):
            return notice(_("WhatsApp isn't configured on the server."))
        return notice(
            _("Your WhatsApp number isn't connected to crush.lu yet."),
            _(
                "Members' messages keep arriving in the WhatsApp app on your phone until an administrator connects your number."
            ),
        )
    return not shown["conversations"] and notice(_("No WhatsApp messages yet."))


def _chat(request, shown, chat):
    writer = ""
    if chat.last_is_outbound and shown.get("support"):
        writer = f"{chat.last_sender or 'Crush.lu'}: "
    elif chat.last_is_outbound:
        writer = f"{_('You:')} "
    about = [
        _moment(chat.last_at),
        chat.premium and _("Premium member"),
        not chat.profile and _("Not a member"),
        not chat.window_open and _("Reply window closed"),
    ]
    return link(
        f"{chat.display_name} ({chat.unread})" if chat.unread else chat.display_name,
        address(shown["wa_urls"]["thread"].partition(":")[2], chat.id),
        f"{writer}{chat.last_text}\n{' · '.join(filter(None, about))}",
        "unread" if chat.unread else "chat",
    )


# --------------------------------------------------------------------------
# One chat
# --------------------------------------------------------------------------


@screen("coach_whatsapp_thread", "support_whatsapp_thread")
def thread(request, data, conversation_id):
    answer = ask(request, data)
    if data is None:
        if not isinstance(answer, TemplateResponse):
            return follow(request, answer)
        return _thread(request, answer.context_data)
    # The page only says something when the reply did not go out. Then the coach
    # keeps what they wrote.
    if refusal := said(request):
        return _refused("refused", refusal)
    went_out = went(request, answer)
    return done() if isinstance(went_out, dict) else went_out


def _thread(request, shown):
    chat = shown["conv"]
    member = chat.profile and shown["can_open_member"]
    return page(
        chat.display_name,
        heading(chat.display_name),
        text(
            " · ".join(
                filter(
                    None,
                    [
                        f"+{chat.from_number}",
                        chat.premium and _("Premium member"),
                        not chat.profile and _("Not a member"),
                    ],
                )
            ),
            quiet=True,
        ),
        member
        and tools(
            to(
                _("View profile"),
                address("coach_member_overview", chat.profile.user_id),
            )
        ),
        text(shown.get("wrote_to_label"), quiet=True),
        bubbles(
            *(_message(request, shown, item) for item in shown["items"]),
            no=_("No WhatsApp messages yet."),
        ),
        _composer(request, shown),
        refresh=20,
    )


def _composer(request, shown):
    if shown["read_only"]:
        return text(_("Read-only: only the coach can reply from this number."))
    if not shown["conv"].window_open:
        return text(
            _(
                "More than 24 hours have passed since this member's last message, so WhatsApp doesn't allow a free reply. You can answer as soon as they write again."
            )
        )
    sender = (
        _(
            "Sent from the Crush.lu WhatsApp number, with your first name shown to other coaches."
        )
        if shown.get("support")
        else _("Sent from your Crush WhatsApp number.")
    )
    return form(
        [
            section_json(
                "",
                sender,
                question_json(
                    "message",
                    "text",
                    _("Reply on WhatsApp"),
                    "",
                    max=shown["message_max_length"],
                ),
            )
        ],
        act(request, _("Send")),
    )


def _message(request, shown, item):
    note = [item.sender_name, _moment(item.at)]
    if item.outbound:
        note.append(_delivery(item.status))
    return bubble(
        " · ".join(filter(None, note)),
        *(_media(request, shown, item) if item.media else ()),
        text(item.text),
        is_mine=item.outbound,
        has_failed=item.status == "failed",
    )


def _delivery(status):
    if status == "read":
        return pgettext("whatsapp status", "Read")
    if status == "delivered":
        return pgettext("whatsapp status", "Delivered")
    if status == "failed":
        return pgettext("whatsapp status", "Not delivered")
    return pgettext("whatsapp status", "Sent")


def _media(request, shown, item):
    kind = item.media["kind"]
    path = address(shown["wa_urls"]["media"].partition(":")[2], item.inbound_id)
    if item.media["inline"] and kind in ("image", "sticker"):
        yield picture(request, path, _("Photo from the member"))
    elif item.media["inline"] and kind in ("audio", "video"):
        yield media(request, kind, path, item.text)
    if not item.media["inline"] or kind == "document":
        # The phone's browser keeps the file.
        name = item.media["filename"] or _("Download file")
        yield buttons(to(name, path, "second", browser=True))
