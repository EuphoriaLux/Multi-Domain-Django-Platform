"""Where coaches practise hosting a quiz and walking a hunt, as screens of the member
app. Only the test server has these pages. See ``api_member_app_coach``."""

from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from .api_member_app_coach import address, ask, coach_forms, coach_screen, tell
from .api_member_app_form import question_json, section_json
from .api_member_app_screens import (
    act,
    buttons,
    card,
    follow,
    form,
    heading,
    labels,
    page,
    panel,
    screen,
    text,
    to,
    tools,
)

coach_forms(
    "cache_rehearsal_christmas",
    "cache_rehearsal_play",
    "cache_rehearsal_lobby",
    "cache_rehearsal_reset",
)


@screen("quiz_rehearsal")
def quiz(request, data):
    """Makes the quiz if there is none, and goes there."""
    return follow(request, ask(request, None))


@coach_screen("cache_rehearsal")
def hunts(request, shown):
    is_coach = shown["rehearsal_is_coach"]
    can_play = shown["cache_flag_enabled"] and not shown["ios_suppressed"]

    def cards(items):
        return (_hunt(request, item, can_play, is_coach) for item in items)

    return page(
        _("Crush Cache field-test"),
        heading(_("Crush Cache field-test")),
        text(
            _(
                "Always-live Crush Cache courses on Safari. Your personal run "
                "auto-resets at midnight, or reset any time before walking a route."
            )
        ),
        _why_not(shown),
        not is_coach
        and text(
            _("Practising as your practice member — coach controls stay hidden."),
            quiet=True,
        ),
        heading(_("Standard courses"), small=True),
        *cards(shown["preset_cards"]),
        shown["existing_cards"] and heading(_("Existing staging hunts"), small=True),
        *cards(shown["existing_cards"]),
        buttons(to(_("Open Coach Playground"), address("coach_playground"), "text")),
    )


def _why_not(shown):
    if shown["ios_suppressed"]:
        return card(
            "",
            _(
                "Open test.crush.lu in Safari on your phone — Crush Cache is "
                "intentionally suppressed inside the native iOS app shell."
            ),
            "warning",
        )
    if not shown["cache_flag_enabled"]:
        return card(
            "",
            _(
                "CRUSH_CACHE_ENABLED is currently off on this server. Set "
                "CRUSH_CACHE_ENABLED=true on staging to open gameplay pages."
            ),
            "warning",
        )
    return None


def _hunt(request, item, can_play, is_coach):
    hunt, team = item["hunt"], item["team"]
    count = item["station_count"]
    event = item["event"].pk
    stations = ngettext("%(count)s station", "%(count)s stations", count)

    def button(words, url_name, look=None):
        return tell(request, words, address(url_name, event), look)

    return panel(
        hunt.title,
        text(item["subtitle"], quiet=True),
        labels(
            (item["unlock_label"], "info"),
            (stations % {"count": count}, "muted"),
            (hunt.get_status_display(), "muted"),
        ),
        *(_my_run(item) if team else []),
        can_play
        and buttons(
            button(_("Play solo"), "cache_rehearsal_play"),
            button(_("Team Lobby"), "cache_rehearsal_lobby", "second"),
        ),
        can_play
        and tools(
            team and button(_("Reset my run"), "cache_rehearsal_reset"),
            is_coach
            and to(_("Coach Control"), address("cache_coach_dashboard", event)),
            is_coach and item["has_qr"]
            # To print.
            and to(
                _("QR sheet (PDF)"),
                address("cache_coach_qr_sheet", event),
                browser=True,
            ),
        ),
    )


def _my_run(item):
    team, progress = item["team"], item["progress"]
    yield text(f"{team.name} · {_('Join code:')} {team.join_code}")
    if not progress:
        return
    station = progress.current_station
    where = ""
    if progress.is_finished:
        where = _("Finished")
    elif station:
        where = _("Station %(order)s") % {"order": station.order}
    points = f"{progress.total_points} {_('pts')}"
    yield text(" · ".join(filter(None, [where, points])))
    if item["is_stale_day"]:
        yield text(_("New day auto-reset ready"), quiet=True)


@coach_screen("cache_rehearsal_join")
def join(request, shown, event_id):
    title = _("Private Christmas rehearsal · 8 players")
    if shown["registered"]:
        return page(
            title,
            heading(title),
            text(_("You're registered for this event!")),
            buttons(to(_("Open the lobby"), address("cache_lobby", event_id))),
        )
    return page(
        title,
        heading(title),
        text(
            _(
                "Use your own staging account. Enter the 10-character code from your "
                "coach."
            )
        ),
        form(
            [
                section_json(
                    "", "", question_json("code", "text", _("Rehearsal code"), "")
                )
            ],
            act(request, _("Join the rehearsal")),
            error=(
                _("Unable to join. Check the code with your coach and try again.")
                if shown["join_error"]
                else None
            ),
        ),
    )
