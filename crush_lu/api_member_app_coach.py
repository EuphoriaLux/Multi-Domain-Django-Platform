"""The coaches' pages as screens of the member app.

A coach page is asked the way a browser asks it: its view runs with the coach's
request and answers with a ``TemplateResponse``. For the app nobody draws that
template; ``@coach_screen`` gets what the view hands to it and makes blocks of it.
A form is sent to the page's own view too. So the rules, the limits and who may see
whom stay in one place, the views.
"""

import copy
import html
import json
from urllib.parse import urlencode

from django.forms import BaseForm
from django.template.defaultfilters import date as date_words
from django.template.loader import render_to_string
from django.template.response import TemplateResponse
from django.urls import resolve, reverse
from django.utils import timezone
from django.utils.html import strip_tags
from django.utils.translation import get_language
from django.utils.translation import gettext as _

from .api_member_app import _error, _refused
from .api_member_app_form import form_data, section_json
from .api_member_app_screens import (
    act,
    done,
    follow,
    form,
    said,
    screen,
    text,
    to,
    tools,
)


def coach_screen(*url_names, reads=None):
    """Registers the screen of a coach page. The function below it gets
    ``(request, shown, **kwargs)``; ``shown`` is the context of the template.
    ``reads``: turns the answers into what the page's script would send."""

    def register(build):
        def answer(request, data, **kwargs):
            if data and data.pop("filter", False):
                return done(path=_filtered(request, data))
            page = ask(request, reads(data) if reads and data else data)
            if not isinstance(page, TemplateResponse):
                return follow(request, page) if data is None else went(request, page)
            blocks = build(request, page.context_data, **kwargs)
            if data is None or not isinstance(blocks, dict):
                return blocks
            # The page shows itself again: the form was not accepted, or the
            # page does not lead anywhere else.
            return done(said(request), show=blocks)

        screen(*url_names)(answer)
        return build

    return register


def coach_forms(*url_names, ticks=None, says=None, reads=None):
    """Pages that only take a form. ``ticks``: the boxes whose tick the page
    knows by another value than "on". ``says``: gets what was sent and says that
    it worked, where the page leaves that to its script. ``reads``: turns the
    answers into what the page's script would send."""

    def answer(request, data, **kwargs):
        if data is None:
            return _error("invalid_request", 405)
        for name, value in (ticks or {}).items():
            if data.get(name) is True:
                data[name] = value
        page = ask(request, reads(data) if reads else data)
        if isinstance(page, TemplateResponse):
            # The whole page again, with what is wrong.
            return _refused("refused", _what_is_wrong(page.context_data))
        if says and page.status_code == 200:
            return done(says(data))
        return went(request, page)

    screen(*url_names)(answer)


def coach_ways(*url_names):
    """Pages that only lead to another one."""

    def answer(request, data, **kwargs):
        return follow(request, ask(request, None))

    screen(*url_names)(answer)


def ask(request, data, path=None):
    """The answer of the page at this address, or at another ``path``, as if a
    browser had asked."""
    asked = copy.copy(request)
    asked.path = asked.path_info = path = path or request.website_path
    asked.resolver_match = page = resolve(path)
    asked.method = "GET" if data is None else "POST"
    # Without them, a page that looks for a file reads the request again, and then
    # the answers are gone.
    asked._files = request.FILES
    # Most pages read a form, a few read JSON.
    asked.POST = form_data(data or {})
    asked._body = json.dumps(data or {}).encode()
    return page.func(asked, *page.args, **page.kwargs)


def _what_is_wrong(shown):
    words = shown.get("error_messages") or [
        error
        for form in shown.values()
        if isinstance(form, BaseForm)
        for errors in form.errors.values()
        for error in errors
    ]
    return " ".join(map(str, words))


def went(request, page):
    """What the app does after a page has taken a form. A page that names the
    part of it to show (``#schedule``) finds that in ``?part=`` again."""
    if 300 <= page.status_code < 400:
        path, _hash, part = page.url.partition("#")
        if part:
            path += f"{'&' if '?' in path else '?'}part={part}"
        return done(said(request), path=path)
    answer = answer_json(page)
    words = ""
    if page.status_code >= 400 and not answer:
        words = _without_tags(page.content.decode())
    if page.status_code < 400 and answer.get("success") is not False:
        path = answer.get("redirect_url")
        return done(answer.get("message") or said(request), path=path)
    refusal = answer.get("error") or said(request) or words
    if refusal:
        return _refused("refused", refusal)
    return _error("invalid_request", max(page.status_code, 400))


def answer_json(page):
    if page.headers.get("Content-Type", "").startswith("application/json"):
        return json.loads(page.content)
    return {}


# --------------------------------------------------------------------------
# Buttons and texts
# --------------------------------------------------------------------------


def address(url_name, *args, **query):
    path = reverse(f"crush_lu:{url_name}", args=args)
    return f"{path}?{urlencode(query, doseq=True)}" if query else path


def here(request):
    """The address of this page on the website, with what it was asked for."""
    query = request.META.get("QUERY_STRING")
    return f"{request.website_path}?{query}" if query else request.website_path


def tell(request, button, path, look=None, ask=None, **data):
    """A button that sends ``data`` to another coach page, at ``path``."""
    page = path.removeprefix(f"/{get_language()}").lstrip("/")
    return {
        **act(request, button, look, ask, **data),
        "send": reverse("api_app_screens", args=[page]),
    }


def template_words(name, **context):
    """The words of a small template, for the lines that many pages share."""
    return _without_tags(render_to_string(f"crush_lu/{name}", context))


def _without_tags(source):
    return " ".join(html.unescape(strip_tags(source)).split())


def local(moment, shape):
    """A date as a template writes it: in Luxembourg's time. ``shape`` is that of
    Django's ``date`` filter."""
    return date_words(timezone.localtime(moment), shape)


def person_name(user):
    return user.get_full_name() or user.username


# --------------------------------------------------------------------------
# Long lists
# --------------------------------------------------------------------------


def find(request, button, *questions, **kept):
    """A form that only chooses what the page shows. ``kept``: what the page was
    asked for already and the form does not change."""
    return form(
        [section_json("", "", *questions)],
        act(request, button, "second", filter=True, **kept),
    )


def _filtered(request, answers):
    asked = {}
    for name, value in answers.items():
        if isinstance(value, list) and value and isinstance(value[0], int):
            # The two ends of a range.
            asked[f"{name}_min"], asked[f"{name}_max"] = value
        elif value:
            asked[name] = value
    return f"{request.website_path}?{urlencode(asked, doseq=True)}"


def pager(request, page):
    """Where the coach is in a list of several pages, and the way on."""
    if not page.has_other_pages():
        return []

    def at(number):
        query = request.GET.copy()
        query["page"] = number
        return f"{request.website_path}?{query.urlencode()}"

    where = {"current": page.number, "total": page.paginator.num_pages}
    return [
        text(_("Page %(current)s of %(total)s") % where, quiet=True),
        tools(
            page.has_previous()
            and to(_("Previous"), at(page.previous_page_number()), instead=True),
            page.has_next()
            and to(_("Next"), at(page.next_page_number()), instead=True),
        ),
    ]
