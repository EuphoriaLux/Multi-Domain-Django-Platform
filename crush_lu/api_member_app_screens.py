"""Screens that the server describes and the member app draws.

``/api/app/v1/screens/<address of the page on the website>`` answers with a
title and a list of blocks (a heading, a text, a card, links, a form ...). The
app shows them with its own widgets (``mobile/app/lib/src/screens/server_page.dart``),
so a page can become a screen, or change, without a new version of the app.
What needs more than these blocks, such as a chat or a map, stays a screen
written in Dart.

``@screen("url_name")`` registers the function that builds the screen of a page.
It gets the request, ``data`` (what a button or a form sent, None when the screen
is only shown) and the arguments of the page's address. It returns

* ``page(title, *blocks)``: the screen,
* ``done(...)``: after an answer, what happens next,
* ``go_to(path)``: this page is somewhere else for this member,
* or a response of its own, such as ``_refused``.

The rules and the texts are those of the website's pages: the functions here use
the ones behind the pages.
"""

import json
from mimetypes import guess_type

from django.contrib.messages import get_messages
from django.http import HttpResponse, JsonResponse
from django.urls import Resolver404, resolve, reverse
from django.utils.translation import get_language
from django.utils.translation import gettext as _
from django.views.decorators.http import require_http_methods
from django.views.generic import RedirectView

from .api_member_app import (
    _error,
    _json_object,
    _refused,
    member_app_api,
    signed_in,
)
from .middleware import PracticeModeGuardMiddleware

_SCREENS = {}


def screen(*url_names):
    def register(view):
        for name in url_names:
            _SCREENS[name] = view
        return view

    return register


@member_app_api
@signed_in
@require_http_methods(["GET", "POST"])
def screens(request, page):
    # Registers the screens. Not at the top: they need this module.
    from . import (  # noqa: F401
        api_member_app_screens_account,
        api_member_app_screens_coach,
        api_member_app_screens_coach_checks,
        api_member_app_screens_coach_desk,
        api_member_app_screens_coach_door,
        api_member_app_screens_coach_events,
        api_member_app_screens_coach_guests,
        api_member_app_screens_coach_host,
        api_member_app_screens_coach_journeys,
        api_member_app_screens_coach_matches,
        api_member_app_screens_coach_member,
        api_member_app_screens_coach_photos,
        api_member_app_screens_coach_picks,
        api_member_app_screens_coach_playground,
        api_member_app_screens_coach_quiz,
        api_member_app_screens_coach_rehearsal,
        api_member_app_screens_coach_stage,
        api_member_app_screens_coach_whatsapp,
        api_member_app_screens_connect,
        api_member_app_screens_event,
        api_member_app_screens_extras,
        api_member_app_screens_joining,
        api_member_app_screens_journey,
        api_member_app_screens_premium,
    )

    data = None
    if request.content_type == "multipart/form-data":
        data = _answers_beside_a_file(request) if request.FILES else None
    elif request.method == "POST":
        data = _json_object(request)
    if data is None and request.method == "POST":
        return _error("invalid_request", 400)
    # The page of the website that this screen stands for.
    request.website_path = f"/{get_language()}/{page}"
    match = _page_at(request.website_path)
    if not match:
        request.website_path = f"/{page}"
        match = _page_at(request.website_path)
    build = match and _SCREENS.get(match.url_name)
    if not build:
        if match and data is None and (moved := _new_address(request, match)):
            return JsonResponse(go_to(moved))
        # The app then opens the page in the phone's browser.
        return _error("no_screen", 404)
    if page_is_off := PracticeModeGuardMiddleware.refusal(request, match):
        if data is None:
            return JsonResponse(follow(request, page_is_off))
        return _refused("refused", said(request))
    answer = build(request, data, **match.kwargs)
    return answer if isinstance(answer, HttpResponse) else JsonResponse(answer)


def _new_address(request, match):
    """Where an old link leads: the website keeps some addresses only to send their
    visitors on."""
    from . import urls, views_account, views_crush_connect, views_crush_id
    from .views_women_1y import women_1y_go

    is_old = getattr(match.func, "view_class", None) is RedirectView or match.route in (
        "accounts/",
        "accounts/email/",
    )
    if not is_old and match.func not in (
        urls._spark_to_crush_connect,
        urls._spark_to_crush_connect_hub,
        urls._legacy_account_delete,
        views_account.legacy_account_settings,
        views_crush_connect.crush_connect_home,
        views_crush_connect.crush_connect_legacy_spark_redirect,
        views_crush_id.legacy_verify_redirect,
        women_1y_go,
    ):
        return None
    return match.func(request, *match.args, **match.kwargs).url


def _answers_beside_a_file(request):
    """The other answers come as JSON, in ``data``. The app leaves it to the name
    of the file what is in it; the views look at that."""
    for file in request.FILES.values():
        if file.content_type == "application/octet-stream":
            file.content_type = guess_type(file.name)[0] or file.content_type
    try:
        data = json.loads(request.POST.get("data", "{}"))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _page_at(path):
    try:
        return resolve(path)
    except Resolver404:
        return None


# --------------------------------------------------------------------------
# What a screen function returns
# --------------------------------------------------------------------------


def page(title, *blocks, refresh=None, socket=None):
    """``refresh``: the app asks for the screen again after so many seconds.
    ``socket``: the WebSocket that says when to ask sooner."""
    screen = {
        "title": str(title),
        "blocks": [block for block in blocks if block],
        "refresh": refresh,
    }
    return {**screen, "socket": socket} if socket else screen


def done(message="", *, path=None, back=False, show=None):
    """After an answer: say ``message``, then go on at ``path``, go ``back``,
    ``show`` another screen, or (none of them) load this one again."""
    return {
        "message": str(message) or None,
        "path": path,
        "back": back,
        "screen": show,
    }


def signed_out(message=""):
    """After an answer that ended the member's session."""
    return {**done(message), "signedOut": True}


def somebody_else():
    """After an answer that signed another account in: a coach plays a member."""
    return {**done(), "otherMember": True}


def go_to(path, message=""):
    return {"path": path, "message": str(message) or None}


def follow(request, response):
    """The redirect of a page's gate, with what the page wanted to say."""
    return go_to(response.url, said(request))


def after(request, response, here, *args):
    """What a page would do after an answer. The app stays on this screen when the
    page comes back to it: ``here`` is the name of its address."""
    if response.status_code == 429:
        return _refused("rate_limited", json.loads(response.content)["error"])
    path = None if response.url == reverse(here, args=args) else response.url
    return done(said(request), path=path)


def said(request):
    """What a page wanted to say. The message is taken out of the session: the
    app says it now."""
    return " ".join(str(message) for message in get_messages(request))


# --------------------------------------------------------------------------
# Buttons
# --------------------------------------------------------------------------


def to(button, path, look=None, instead=False, browser=False):
    """A button that opens a page of crush.lu, or another app. ``instead``: in
    the place of this screen, so that Back does not lead here again. ``browser``:
    always the page itself, in the phone's browser, with the member signed in."""
    return {
        "button": str(button),
        "path": path,
        "look": look,
        "instead": instead,
        "browser": browser,
    }


def copy(button, words, look=None):
    """A button that puts ``words`` on the phone's clipboard."""
    return {"button": str(button), "copy": str(words), "look": look}


def act(request, button, look=None, ask=None, **data):
    """A button that sends ``data`` to the function of this screen. ``ask`` is a
    question before that: ``(title, text, yes)``."""
    return {
        "button": str(button),
        "send": request.get_full_path(),
        "data": data,
        "look": look,
        "question": ask
        and {"title": str(ask[0]), "text": str(ask[1]), "yes": str(ask[2])},
    }


# --------------------------------------------------------------------------
# Blocks. The names of the icons are in server_page.dart.
# --------------------------------------------------------------------------


def heading(text, small=False):
    return {"kind": "heading", "text": str(text), "isSmall": small}


def text(words, quiet=False):
    return words and {"kind": "text", "text": str(words), "isQuiet": quiet}


def points(*items):
    return {"kind": "points", "items": [str(item) for item in items if item]}


def chips(items, tone="info"):
    items = [words for item in items if (words := str(item))]
    return items and {"kind": "chips", "items": items, "tone": tone}


def labels(*items):
    """Chips in more than one colour: each is ``(words, tone)`` or left out."""
    items = [(str(words), tone) for words, tone in filter(None, items) if words]
    return items and {
        "kind": "chips",
        "items": [words for words, _tone in items],
        "tones": [tone for _words, tone in items],
        "tone": "info",
    }


def steps(label, step, of):
    return {"kind": "steps", "label": str(label), "step": step, "of": of}


def card(title, words="", tone="info", *actions):
    return {
        "kind": "card",
        "title": str(title),
        "text": str(words),
        "tone": tone,
        "actions": [action for action in actions if action],
    }


# The card is about something else than a member.
NOBODY = object()


def panel(title, *blocks, photo=NOBODY, path=None):
    """Blocks on a card. ``photo`` stands beside the title, as from
    ``api_member_app_connect._photo_json``, or an outline when that is None; a tap
    on both opens ``path``."""
    return {
        "kind": "panel",
        "title": str(title),
        "blocks": [block for block in blocks if block],
        "photo": None if photo is NOBODY else photo,
        "isPerson": photo is not NOBODY,
        "path": path,
    }


def fold(title, *blocks, is_open=False):
    """Blocks that the member opens with a tap on the title."""
    return {**panel(title, *blocks), "kind": "fold", "isOpen": is_open}


def stages(*items):
    """What happens one after the other, from ``stage(...)``."""
    return {"kind": "stages", "items": list(items)}


def stage(title, words="", is_done=False):
    return {"title": str(title), "text": str(words), "isDone": is_done}


def links(*items):
    items = [item for item in items if item]
    return items and {"kind": "links", "items": items}


def link(title, path, words="", icon=None):
    return {
        "title": str(title),
        "path": path,
        "text": str(words) or None,
        "icon": icon,
    }


def people(items):
    """Rows of ``person(...)``."""
    items = list(items)
    return items and {"kind": "people", "items": items}


def person(member, words="", path=None, *actions):
    return {
        "member": member,
        "text": str(words),
        "path": path,
        "actions": list(actions),
    }


def member(who, source=None, source_id=None, rows=()):
    """Photos and facts of a member. ``source`` is for a report about them
    (``UserReport.SOURCE_CHOICES``); without one there is no safety menu."""
    return {
        "kind": "member",
        "member": who,
        "source": source,
        "sourceId": source_id,
        "rows": [
            {"label": str(label), "text": str(words)} for label, words in rows if words
        ],
    }


def coaches(items):
    """A few faces, each from ``api_member_app_home.coach_facts``."""
    items = list(items)
    return items and {"kind": "coaches", "items": items}


def own_photos(items):
    """The member's three photos, to add, change and remove, from
    ``api_member_app_id.own_photo_json``."""
    return {"kind": "ownPhotos", "items": list(items)}


def photo_choice(url, words, action):
    """A picture and a button that takes another one, from the phone's camera or
    its photos. ``action`` gets it as the file ``photo``. ``url`` may be None."""
    return {"kind": "photoChoice", "url": url, "text": str(words), "action": action}


def coach(who, words="", *actions, note=""):
    """``who`` from ``api_member_app_home.coach_facts``."""
    return {
        "kind": "coach",
        "coach": who,
        "text": str(words),
        "note": str(note),
        "actions": list(actions),
    }


def membership_card(membership):
    """The card for the phone's wallet and the link to invite friends, from
    ``api_member_app_home.membership_json``."""
    return {"kind": "membership", "membership": membership}


def picture(request, url, words=""):
    """``words``: what the picture shows, for who can't see it."""
    return url and {
        "kind": "picture",
        "url": request.build_absolute_uri(url),
        "text": str(words),
    }


def media(request, kind, url, words=""):
    """A film ("video") or a recording ("audio"), with the buttons to play it."""
    return url and {
        "kind": "media",
        "type": kind,
        "url": request.build_absolute_uri(url),
        "text": str(words),
    }


def bubbles(*items, no):
    """A conversation, from ``bubble(...)``, the newest last. The app opens such a
    screen at its end. ``no``: nobody has written yet."""
    return {"kind": "bubbles", "items": list(items), "no": str(no)}


def bubble(note, *blocks, is_mine, has_failed=False):
    """A message. ``note`` stands below it: when it was written, and by whom."""
    return {
        "note": str(note),
        "blocks": [block for block in blocks if block],
        "isMine": is_mine,
        "hasFailed": has_failed,
    }


def quiz_media(media):
    """The picture, film or music of a quiz question, from its
    ``get_media_payload``."""
    return media["kind"] != "none" and {"kind": "quizMedia", "media": media}


def scores(title, words, tables, action, *, held, undo):
    """The tables of a quiz, each with a button for a right and one for a wrong
    answer. ``action`` gets ``table_id`` and ``is_correct``. Before the last table
    the app waits a few seconds, says ``held`` with the seconds in ``{n}`` and offers
    ``undo``: that score shows the whole room how everybody did."""
    return {
        "kind": "scores",
        "title": str(title),
        "text": str(words),
        "tables": tables,
        "action": action,
        "held": str(held),
        "undo": str(undo),
    }


def puzzle(request, url, pieces, action, *, piece, open_piece):
    """A picture below a grid of pieces, four in a row. ``pieces`` says of each
    whether it is open; a tap on another sends ``action`` with its number as
    ``piece_index``. ``piece`` and ``open_piece``: such a piece in words, for who
    can't see it."""
    return {
        "kind": "puzzle",
        "url": request.build_absolute_uri(url),
        "pieces": list(pieces),
        "action": action,
        "piece": str(piece),
        "openPiece": str(open_piece),
    }


def tiles(*items):
    """A grid of ``tile(...)``, such as the doors of an Advent calendar."""
    return {"kind": "tiles", "items": list(items)}


def tile(title, words="", path=None, *, tone=None, label=""):
    """``label``: the tile in words, for who can't see it."""
    return {
        "title": str(title),
        "text": str(words),
        "path": path,
        "tone": tone,
        "label": str(label),
    }


def scanner(action):
    """The camera. A QR code in front of it is sent with ``action`` as ``code``."""
    return {"kind": "scanner", "action": action}


def search(hint, only, *items, no):
    """A field above a long list; the app looks through it by itself. Each of
    ``items`` is ``(words, is_open, block)``: the words it is found by, and whether
    it is left when the coach ticks ``only``. ``no``: nothing was found."""
    return {
        "kind": "search",
        "hint": str(hint),
        "only": str(only),
        "items": [
            {"words": str(words), "isOpen": is_open, "block": block}
            for words, is_open, block in items
        ],
        "no": str(no),
    }


def deck(cards, *, yes, no, undo, progress, summary, end, actions):
    """Cards to swipe, right for ``yes``. The answers stay on the phone: when the
    last card is gone it says ``summary`` and ``end``, and offers ``actions``. Each
    of ``cards`` is ``(member, blocks)``. In ``progress`` the app fills in
    ``{current}`` and ``{total}``, in ``summary`` ``{count}`` and ``{total}``."""
    return {
        "kind": "deck",
        "cards": [
            {"member": who, "blocks": [block for block in blocks if block]}
            for who, blocks in cards
        ],
        "yes": str(yes),
        "no": str(no),
        "undo": str(undo),
        "progress": str(progress),
        "summary": str(summary),
        "end": str(end),
        "actions": list(actions),
    }


def place_map(places, people=()):
    """A map. ``places`` are ``{"name", "lat", "lng", "radius"}`` (in metres),
    ``people`` move about: ``{"name", "color", "lat", "lng"}``. Who has no
    position is left out."""

    def known(items):
        return [item for item in items if None not in (item["lat"], item["lng"])]

    return {"kind": "map", "places": known(places), "people": known(people)}


def clock(words, seconds):
    """Counts down from ``seconds``, behind ``words``."""
    return {"kind": "clock", "text": str(words), "seconds": seconds}


def ticket_printer(on, off, test):
    """Whether this phone prints the tickets at the door (``"print"`` in an
    answer), with a button to try it. ``on`` and ``off`` say how it stands."""
    return {"kind": "ticketPrinter", "on": str(on), "off": str(off), "test": test}


def bar(title, words, share=None):
    return {
        "kind": "bar",
        "title": str(title),
        "text": str(words),
        "share": share,
    }


def facts(*rows):
    """Pairs ``(label, words)``; one without words is left out."""
    return {
        "kind": "facts",
        "rows": [
            {"label": str(label), "text": str(words)}
            for label, words in filter(None, rows)
            if words
        ],
    }


def table(columns, *lines, no):
    """Each of ``lines`` is a label and what stands below every column: words,
    or True and False for a tick and none. ``no``: the missing tick in words, for
    who can't see it."""
    return {
        "kind": "table",
        "columns": [str(column) for column in columns],
        "rows": [
            {
                "label": str(label),
                "cells": [
                    cell if isinstance(cell, bool) else str(cell) for cell in cells
                ],
            }
            for label, *cells in lines
        ],
        "no": str(no),
    }


def rows(*items):
    """Things in a list, from ``row(...)``."""
    return items and {"kind": "rows", "items": list(items)}


def row(title, words="", note="", actions=(), photos=()):
    """``note`` stands at the end of the row, where its state belongs."""
    return {
        "title": str(title),
        "text": str(words),
        "note": str(note),
        "actions": list(actions),
        "photos": list(photos),
    }


def checks(items):
    """What must be right before an event can start, from a ``readiness_check``."""
    return rows(
        *(
            row(
                f"{'✅' if item['ok'] else '❌'} {item['label']}",
                item["detail"],
                note=(
                    _("blocks start") if item.get("blocking") and not item["ok"] else ""
                ),
            )
            for item in items
        )
    )


def switches(*items):
    return {"kind": "switches", "items": list(items)}


def switch(request, title, is_on, words="", **data):
    """A tap sends ``data`` and the new ``value`` to the function of this screen."""
    return {
        "title": str(title),
        "text": str(words),
        "isOn": is_on,
        "send": request.get_full_path(),
        "data": data,
    }


def phone_alerts():
    """Whether this phone lets the app show alerts, and the way to change it.
    Only the app knows that."""
    return {"kind": "phoneAlerts"}


def buttons(*actions):
    actions = [action for action in actions if action]
    return actions and {"kind": "buttons", "actions": actions}


def tools(*actions):
    """Small buttons side by side, for what somebody does again and again."""
    actions = [action for action in actions if action]
    return actions and {"kind": "tools", "actions": actions}


def tabs(*items):
    """The parts of a page to choose from, from ``tab(...)``."""
    return {"kind": "tabs", "items": [item for item in items if item]}


def tab(title, path, is_on, count=None):
    return {
        "title": str(title) if count is None else f"{title} {count}",
        "path": path,
        "isOn": is_on,
    }


def form(sections, submit, *others, error=None):
    """``sections`` from ``api_member_app_form``; ``submit`` from ``act``, and
    ``others`` too: more buttons that send the same answers."""
    return {
        "kind": "form",
        "sections": list(sections),
        "error": error,
        "submit": submit,
        "actions": list(others),
    }


def notice(title, words="", *actions):
    """A page with nothing on it yet."""
    return {
        "kind": "notice",
        "title": str(title),
        "text": str(words),
        "actions": [action for action in actions if action],
    }
