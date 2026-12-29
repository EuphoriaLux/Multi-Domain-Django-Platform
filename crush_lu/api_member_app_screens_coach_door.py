"""The check-in at the door of an event as a screen of the member app, see
``api_member_app_coach``. The website's script works on the page itself; here the
app shows the whole screen again after each arrival, and every few seconds."""

import json
import re
from collections import Counter
from urllib.parse import urlsplit

from django.template.response import TemplateResponse
from django.utils.formats import localize
from django.utils.translation import gettext as _

from .api_member_app import _refused
from .api_member_app_coach import (
    address,
    answer_json,
    ask,
    coach_forms,
    local,
    tell,
    went,
)
from .api_member_app_screens import (
    act,
    facts,
    fold,
    follow,
    heading,
    labels,
    page,
    panel,
    scanner,
    screen,
    search,
    text,
    ticket_printer,
    tools,
)
from .api_member_app_screens_coach_events import face_of, name_of, profile_of, sign
from .api_member_app_screens_coach_member import joined
from .ios_app_utils import is_android_device

# Other coaches check guests in at the same time.
REFRESH_SECONDS = 15
RECENT = 5

_TICKET = re.compile(r"/api/events/checkin/\d+/[^/]+/")

coach_forms("coach_mark_paid_cash", "coach_mark_verified")
coach_forms("coach_reject_verification", "coach_undo_checkin")


@screen("coach_event_checkin")
def door(request, data, event_id):
    if data is not None:
        ticket = _ticket_in(request, data.get("code"))
        if not ticket:
            return _refused("refused", _("This QR code is not a Crush.lu ticket."))
        return _arrived(request, ask(request, {}, ticket))
    shown = ask(request, None)
    if not isinstance(shown, TemplateResponse):
        return follow(request, shown)
    return _door(request, shown.context_data)


def _ticket_in(request, code):
    """The path of the check-in in a QR code, as ``_checkinPathFromScan`` in
    ``coach.js`` finds it: only of this site."""
    try:
        found = urlsplit(str(code or "").strip())
        found_at = (found.hostname, found.port)
    except ValueError:
        return None
    here = urlsplit(request.build_absolute_uri("/"))
    if found.scheme != here.scheme or found_at[1] != here.port:
        return None
    if (found_at[0] or "").removeprefix("www.") != here.hostname.removeprefix("www."):
        return None
    return found.path if _TICKET.fullmatch(found.path) else None


@screen("event_checkin_api", "coach_promote_from_waitlist")
def _check_in(request, data, **kwargs):
    return _arrived(request, ask(request, data or {}))


def _arrived(request, answer):
    """What the door says about a guest, and their ticket for the printer."""
    said = went(request, answer)
    found = answer_json(answer)
    if not found.get("success"):
        return said
    if table := found.get("table_number"):
        said["message"] += f" → {_('Table')} {table}"
    return {**said, "print": _ticket(found, is_asked=False)}


def _ticket(found, is_asked):
    """``is_asked``: the coach wants this ticket now. Otherwise it is printed only
    where the printer is turned on."""
    data = found.get("print_payload_base64")
    return data and {"data": data, "isAsked": is_asked}


@screen("event_reprint_ticket_api", "event_test_ticket_api")
def _print(request, data, **kwargs):
    answer = ask(request, None)
    said = went(request, answer)
    if isinstance(said, dict):
        said["print"] = _ticket(answer_json(answer), is_asked=True)
    return said


# --------------------------------------------------------------------------
# The screen
# --------------------------------------------------------------------------


def _door(request, shown):
    event = shown["event"]
    guests = shown["registrations"]
    tables = json.loads(shown["table_assignments_json"])

    def guest(seat, **more):
        return _guest(request, event, seat, tables.get(str(seat.user_id)), **more)

    arrived = sorted(
        (seat for seat in guests if seat.status == "attended" and seat.checked_in_at),
        key=lambda seat: seat.checked_in_at,
        reverse=True,
    )
    when = joined(
        event.title,
        f"{local(event.date_time, 'D, M j')} {local(event.date_time, 'g:i A')}",
    )
    return page(
        _("Check-In"),
        heading(_("Event Check-In")),
        text(when, quiet=True),
        facts(
            (_("Checked In"), str(shown["attended_count"])),
            (_("Not arrived"), str(shown["outstanding_count"])),
            (_("Expected"), str(shown["confirmed_count"])),
        ),
        text(f"{_('In the room')}: {_in_the_room(shown)}"),
        fold(_("QR Scanner"), scanner(act(request, ""))),
        arrived and heading(_("Recent Check-ins"), small=True),
        arrived and guest(arrived[0], is_new=True),
        text("\n".join(_arrival(seat) for seat in arrived[1:RECENT]), quiet=True),
        shown["is_quiz_night"] and _tables(shown, tables),
        heading(_("Manual Check-In"), small=True),
        (
            search(
                _("Search attendees..."),
                _("Show only who has not arrived"),
                *(
                    (_words_to_find(seat), seat.status != "attended", guest(seat))
                    for seat in guests
                ),
                no=_("No attendees match your search."),
            )
            if guests
            else text(_("No confirmed registrations for this event."), quiet=True)
        ),
        _walk_ups(
            request,
            event,
            shown["waitlisted"],
            _("Waitlist"),
            _("Check in"),
            _(
                "Checking someone in from here takes their seat immediately. Capacity "
                "and gender limits are not re-checked — the counts above are the "
                "guide."
            ),
        ),
        _walk_ups(
            request,
            event,
            shown["not_selected_walk_ups"],
            _("Not selected"),
            _("Admit and check in"),
            _(
                "If one of these members came anyway, admitting them gives them a "
                "place and rebuilds the groups around everyone who holds one. It is "
                "refused when that would leave someone without a date, or once the "
                "groups are locked."
            ),
        ),
        _printer(request, event),
        refresh=REFRESH_SECONDS,
    )


def _in_the_room(shown):
    here, expected = shown["gender_checked_in"], shown["gender_expected"]
    genders = (("♀", "F"), ("♂", "M"), ("⚧", "other"))
    return joined(*(f"{mark} {here[key]} / {expected[key]}" for mark, key in genders))


def _arrival(seat):
    return f"{local(seat.checked_in_at, 'g:i A')} · {name_of(seat)}"


def _tables(shown, tables):
    guests = Counter(tables.values())
    return fold(
        _("Table Assignments"),
        facts(
            *(
                (f"{_('Table')} {number}", str(guests[number]))
                for number in range(1, shown["num_tables"] + 1)
            )
        ),
    )


def _words_to_find(seat):
    """At the door a guest says the name on their ID or the address they booked
    with."""
    user = seat.user
    return joined(name_of(seat), user.first_name, user.last_name, user.email, by=" ")


def _title(seat):
    profile = profile_of(seat)
    if not profile:
        return name_of(seat)
    gender = profile.gender
    return joined(
        joined(
            profile.display_name,
            gender and sign(gender, "⚤" if gender == "NB" else "⚧"),
            by=" ",
        ),
        profile.age_display,
    )


def _guest(request, event, seat, table, is_new=False):
    """``is_new``: the last one who came, with a little more to talk about."""
    profile = profile_of(seat)
    is_here = seat.status == "attended"
    came_at = seat.checked_in_at and local(seat.checked_in_at, "g:i A")
    coach = ""
    if seat.coach_name:
        coach = f"{_('Coach')}: {seat.coach_name}"
    elif is_here:
        coach = _("No coach yet")
    interests = is_new and profile and ", ".join(profile.checkin_interest_labels())
    return panel(
        _title(seat),
        labels(
            is_here and (_("Checked In"), "success"),
            table and (f"{_('Table')} {table}", "info"),
            _approval(profile),
            *_known_as(seat),
        ),
        text(joined(came_at, coach), quiet=True),
        is_new and profile and text(joined(profile.location, interests), quiet=True),
        *_cash(request, event, seat),
        tools(*_what_to_do(request, event, seat, profile)),
        photo=face_of(request, seat),
    )


def _approval(profile):
    if not profile:
        # Not "waiting": there is nothing that a coach could approve.
        return _("No profile"), "danger"
    if profile.is_approved:
        return _("Profile approved"), "success"
    return _("Not approved yet"), "warning"


def _known_as(seat):
    if not profile_of(seat):
        return
    yield seat.met_in_person and (f"🏅 {_('Met in person')}", "warning")
    yield seat.has_luxid and (_("LuxID"), "info")
    yield seat.photo_verified and (_("Photo checked"), "success")


def _cash(request, event, seat):
    if event.registration_fee <= 0 or seat.payment_confirmed or event.is_cancelled:
        return
    yield text(_("Unpaid · €%(amount)s") % {"amount": localize(event.registration_fee)})
    yield tools(
        tell(
            request,
            _("Mark paid (cash)"),
            address("coach_mark_paid_cash", event.id, seat.id),
            next=request.website_path,
        )
    )


def _what_to_do(request, event, seat, profile):
    def at_the_door(button, action, ask=None):
        path = f"/api/events/{event.id}/{action}/{seat.id}/"
        return tell(request, button, path, ask=ask and (button, ask, button))

    if profile and not profile.is_approved:
        yield at_the_door(_("Approve profile"), "verify")
    if seat.status != "attended":
        yield tell(
            request,
            _("Check In"),
            f"/api/events/checkin/{seat.id}/{seat.checkin_token}/",
        )
        return
    if profile and profile.is_approved:
        yield at_the_door(
            _("Photo mismatch"),
            "reject-verification",
            _(
                "Reject verification for this attendee? Their profile will be marked "
                "unverified due to photo mismatch."
            ),
        )
    if seat.checked_in_at:
        if is_android_device(request):
            yield at_the_door(_("Print"), "print-ticket")
        yield at_the_door(
            _("Undo"),
            "undo-checkin",
            _("Undo this check-in? They will be marked as not arrived again."),
        )


def _walk_ups(request, event, seats, title, button, words):
    """Members without a seat who came anyway."""
    if not seats:
        return None
    return fold(
        f"{title} · {len(seats)}",
        text(words, quiet=True),
        *(
            panel(
                _title(seat),
                tools(
                    tell(
                        request,
                        button,
                        f"/api/events/{event.id}/promote/{seat.id}/",
                    )
                ),
                photo=face_of(request, seat),
            )
            for seat in seats
        ),
    )


def _printer(request, event):
    """The app that prints the tickets exists for Android only."""
    if not is_android_device(request):
        return None
    return ticket_printer(
        _("Printer: ON"),
        _("Printer: OFF"),
        tell(request, _("Test Bon"), f"/api/events/{event.id}/test-ticket/"),
    )
