"""What a coach controls while an event runs, as screens of the member app: the
round of presentations and the hunt. See ``api_member_app_coach``."""

import json

from django.utils.translation import gettext as _
from django.utils.translation import pgettext

from .api_member_app_coach import address, coach_forms, coach_screen, local, tell
from .api_member_app_connect import _photo_json
from .api_member_app_screens import (
    buttons,
    card,
    checks,
    chips,
    clock,
    copy,
    facts,
    fold,
    heading,
    labels,
    notice,
    page,
    panel,
    place_map,
    row,
    rows,
    steps,
    table,
    text,
    to,
    tools,
)
from .api_member_app_screens_coach_events import sign
from .services import cache_rotations

coach_forms(
    "coach_advance_presentation",
    "cache_coach_start",
    "cache_coach_finish",
    "cache_coach_mark_arrived",
    "cache_coach_go_on",
    "cache_coach_auto_teams",
    "cache_rehearsal_arrive",
)


@coach_screen("coach_presentation_control")
def presentations(request, shown, event_id):
    total = shown["total_presentations"]
    completed = shown["completed_presentations"]
    style = shown["winning_style"]
    return page(
        _("Presentation Control"),
        heading(f"🎬 {_('Coach Control Panel')}"),
        text(
            _("%(title)s - Presentation Round") % {"title": shown["event"].title},
            quiet=True,
        ),
        total
        and steps(
            _("%(completed)s / %(total)s Completed")
            % {"completed": completed, "total": total},
            completed,
            total,
        ),
        style
        and card(
            "📋 "
            + (_("Presentation Style: <strong>%(style)s</strong>"))
            .replace("<strong>", "")
            .replace("</strong>", "")
            % {"style": style.display_name},
            style.description,
        ),
        *_on_stage(request, shown),
        *_queue(request, shown["presentations"]),
        # The queue moves on when another coach taps, too.
        refresh=5,
    )


def _on_stage(request, shown):
    event = shown["event"]
    now = shown["current_presentation"]
    first = shown["next_presentation"]
    if now:
        profile = now.user.crushprofile
        yield heading(_("Currently Presenting:"), small=True)
        yield panel(
            f"{profile.display_name} {sign(profile.gender) or ''}".strip(),
            text(_age(profile)),
            *_identity(profile),
            text(
                _("Presentation #%(order)s of %(total)s")
                % {
                    "order": now.presentation_order,
                    "total": shown["total_presentations"],
                },
                quiet=True,
            ),
            buttons(_go_on(request, event, _("Next Presenter →"))),
            photo=_photo_json(request, profile, "photo_1"),
        )
    elif first:
        profile = first.user.crushprofile
        yield heading(_("Ready to Start Presentations"), small=True)
        yield panel(
            profile.display_name,
            text(_("First up"), quiet=True),
            buttons(_go_on(request, event, _("Start Presentations →"))),
            photo=_photo_json(request, profile, "photo_1"),
        )
    elif shown["voting_session"].is_voting_open:
        yield notice(
            f"🗳️ {_('Voting Still in Progress')}",
            _(
                "The presentation queue will be created once voting ends. Waiting for "
                "Phase 1 to complete..."
            ),
            to(
                _("View Voting Progress"),
                address("event_voting_results", event.pk),
            ),
        )
    elif not shown["total_presentations"]:
        yield notice(
            f"⏳ {_('Waiting for Queue Initialization')}",
            _(
                "Voting has ended but the presentation queue has not been created yet. "
                "Visit the voting results page to trigger queue creation."
            ),
            to(
                _("Go to Voting Results"),
                address("event_voting_results", event.pk),
            ),
        )
    else:
        yield notice(
            f"🎉 {_('All Presentations Completed!')}",
            _("Ready to move to Phase 3: Speed Dating"),
        )


def _go_on(request, event, button):
    sure = (button, _("Advance to the next presenter?"), _("Yes"))
    where = address("coach_advance_presentation", event.pk)
    return tell(request, button, where, ask=sure)


def _age(profile):
    if profile.show_exact_age and profile.age:
        return f"{profile.age} {_('years')}"
    return profile.age_range


def _identity(profile):
    """``partials/_event_identity_presentation.html``"""
    starters = profile.ask_me_about_interests
    yield profile.event_vibe and chips([profile.get_event_vibe_display()])
    if starters:
        yield text(_("Ask me about"), quiet=True)
        yield chips([interest.label for interest in starters])
    yield chips([trait.label for trait in profile.qualities.all()[:5]], "muted")


def _queue(request, presentations):
    if not presentations:
        return
    notes = {
        "presenting": f"🔴 {_('PRESENTING')}",
        "completed": f"✓ {_('DONE')}",
    }
    yield heading(_("Presentation Queue"), small=True)
    yield rows(
        *(
            row(
                f"#{item.presentation_order} {item.user.crushprofile.display_name}",
                note=notes.get(item.status, _("Waiting")),
            )
            for item in presentations
        )
    )


# --------------------------------------------------------------------------
# The hunt
# --------------------------------------------------------------------------


@coach_screen("cache_coach_dashboard")
def hunt_control(request, shown, event_id):
    hunt = shown["hunt"]
    now = (
        cache_rotations.coach_snapshot(hunt)
        if hunt.rotation_mode and hunt.is_live
        else None
    )
    return page(
        _("%(game)s Control") % {"game": hunt.game_name},
        heading(hunt.title),
        text(shown["event"].title, quiet=True),
        labels(
            (
                hunt.get_status_display(),
                {"live": "success", "finished": "muted"}.get(hunt.status, "warning"),
            )
        ),
        *_rehearsal(shown),
        *_only_a_look(shown),
        *_who_is_here(shown),
        *_market_rules(shown),
        *_round_now(request, shown, now),
        *_on_the_way(request, shown),
        *_hunt_buttons(request, shown, now),
        *_readiness(shown),
        _hunt_map(shown),
        *_standings(shown),
        *_teams(shown),
        refresh=_hunt_refresh(shown),
    )


def _hunt_refresh(shown):
    """As often as the page asks for its state."""
    hunt = shown["hunt"]
    if shown["cache_read_only"] or hunt.status == "finished":
        return None
    if (hunt.rotation_mode and hunt.is_live) or "rehearsal_count" in shown:
        return 4
    return 10 if hunt.is_live or shown["checked_in_plan"] else 30


def _rehearsal(shown):
    """A private practice on the test server."""
    if "rehearsal_url" not in shown:
        return
    yield panel(
        _("Private Christmas rehearsal · 8 players"),
        text(
            _(
                "Share this link and code privately. Each player signs in with their "
                "own staging account and enters the code. No invitations are sent."
            )
        ),
        facts(
            (_("Player link"), shown["rehearsal_url"]),
            (_("Rehearsal code"), str(shown["event"].invitation_code)),
            (_("Registered players"), f"{shown['rehearsal_count']} / 8"),
        ),
        tools(copy(_("Copy Link"), shown["rehearsal_url"])),
    )


def _only_a_look(shown):
    if not shown["cache_read_only"]:
        return
    event = shown["event"]
    day = local(event.date_time, "j F Y")
    times = f"{local(event.date_time, 'H:i')}–{local(event.end_time, 'H:i')}"
    yield card(
        _("Unpublished beta · registration closed"),
        f"{day} · {times} · {event.location}",
        "warning",
    )
    yield text(
        _(
            "Only the assigned coach can preview this hunt. Publish the event "
            "separately to open registration and enable the game controls."
        ),
        quiet=True,
    )


def _who_is_here(shown):
    plan = shown["checked_in_plan"]
    if not plan or shown["hunt"].status != "draft":
        return
    yield heading(f"{_('Checked in')} {plan['count']} / 8", small=True)
    if plan["can_start"]:
        sizes = " + ".join(map(str, plan["team_sizes"]))
        yield text(f"{_('Teams')} {sizes} · {_('Rounds')} {plan['rounds']}")
    yield fold(
        _("Start with 6 to 8 checked-in players"),
        table(
            [_("Teams"), _("Rounds")],
            ("6", "3 + 3", "5"),
            ("7", "4 + 3", "7"),
            ("8", "4 + 4", "7"),
            no="",
        ),
        is_open=not plan["can_start"],
    )
    yield text(
        "\n".join(
            [
                _("With seven players, everyone gets one solo challenge."),
                _("Women and men have separate waitlists."),
                _(
                    "Teams form automatically at the start. Only checked-in players "
                    "can play. No one can join later."
                ),
            ]
        ),
        quiet=True,
    )


def _market_rules(shown):
    hunt = shown["hunt"]
    if not hunt.rotation_mode:
        return
    if hunt.production_beta and shown["event"].cache_balanced_teams:
        players = shown["active_player_count"]
        if players:
            yield text(f"{_('Checked in')} · {players}")
        if players == 7:
            yield text(_("With seven players, everyone gets one solo challenge."))
    else:
        yield text(_("Eight players, seven rounds."), quiet=True)
    yield text(
        _(
            "A round starts when you or a player taps “Start the round”, and lasts "
            "five minutes. The group walks on when someone taps “Go to the next "
            "market”."
        ),
        quiet=True,
    )


def _round_now(request, shown, now):
    """What the page's script writes, from the same facts."""
    if not now:
        return
    phase = now["phase"]
    where = address("cache_coach_go_on", shown["event"].pk)
    may_tap = not shown["cache_read_only"]
    if "round" not in now:
        words = {
            "blocked": _("The group has changed"),
            "leave": _("That was the last round here"),
            "finale": _("One last riddle for everyone"),
        }.get(phase)
        yield heading(
            words or f"{_('Teams here')} {now['arrived_teams']} / 2", small=True
        )
        if phase == "leave" and may_tap:
            yield buttons(
                tell(
                    request,
                    _("Go to the next market"),
                    where,
                    leave_station=now["station_id"],
                )
            )
        return
    word = pgettext("cache rotations", "Round")
    yield heading(
        f"{word} {now['round']} / {now['total_rounds']} · {now['title']}", small=True
    )
    groups = ["–".join(pair) for pair in now["pairs"]]
    if now["solo"]:
        groups.append(f"{_('Solo challenge')} {now['solo']}")
    yield text(" · ".join(groups))
    if phase == "round":
        yield clock("", round(now["remaining_ms"] / 1000))
    elif may_tap:
        yield buttons(
            tell(request, _("Start the round"), where, start_round=now["round"])
        )


def _on_the_way(request, shown):
    teams = shown["on_the_way"]
    if not teams or shown["cache_read_only"]:
        return
    yield heading(_("On the way"), small=True)
    yield text(
        _(
            "Phones confirm the arrival by GPS. If that fails and you are with the "
            "team, confirm it here."
        ),
        quiet=True,
    )
    for team in teams:
        metres = team["distance_m"]
        names = {"team": team["team_name"], "station": team["station_name"]}
        is_here = _("Mark as arrived")
        yield panel(
            team["team_name"],
            text(
                f"{team['station_name']} · "
                + (
                    _("No GPS signal yet")
                    if metres is None
                    else _("%(n)s m away") % {"n": metres}
                ),
                quiet=True,
            ),
            tools(
                tell(
                    request,
                    is_here,
                    address("cache_coach_mark_arrived", shown["event"].pk),
                    ask=(is_here, _("Is %(team)s at %(station)s?") % names, is_here),
                    team_id=team["team_id"],
                    station_id=team["station_id"],
                )
            ),
        )


def _hunt_buttons(request, shown, now):
    hunt = shown["hunt"]
    event = shown["event"]
    if not shown["cache_read_only"]:
        yield buttons(
            _start(request, shown),
            hunt.status == "live" and _finish(request, event),
        )
        yield tools(
            # Practice on the test server.
            shown.get("private_rehearsal")
            and shown["viewer_is_coach"]
            and now
            and now["phase"] == "navigate"
            and tell(
                request,
                _("Simulate both teams arriving"),
                address("cache_rehearsal_arrive", event.pk),
                station_id=now["station_id"],
            ),
            _form_teams(request, shown),
            not hunt.rotation_mode
            and to(
                f"🖨 {_('QR sheet (PDF)')}",
                address("cache_coach_qr_sheet", event.pk),
                browser=True,
            ),
        )
    yield shown["viewer_is_coach"] and tools(
        to(f"👥 {_('View attendees')}", address("coach_event_detail", event.pk))
    )


def _start(request, shown):
    where = address("cache_coach_start", shown["event"].pk)
    plan = shown["checked_in_plan"]
    if shown["hunt"].status != "draft":
        return None
    if not plan:
        return tell(request, f"▶ {_('Start Hunt')}", where)
    return plan["can_start"] and tell(
        request,
        f"▶ {_('Start with available participants')}",
        where,
        # Only the teams that this screen shows may start.
        attendance_token=plan["token"],
    )


def _finish(request, event):
    finish = _("Finish Hunt")
    return tell(
        request,
        f"■ {finish}",
        address("cache_coach_finish", event.pk),
        "danger",
        ask=(finish, _("Finish the hunt for all teams?"), finish),
    )


def _form_teams(request, shown):
    hunt = shown["hunt"]
    where = address("cache_coach_auto_teams", shown["event"].pk)
    if hunt.production_beta and shown["event"].cache_balanced_teams:
        # Registrations and cancellations take care of the teams here.
        return None
    if hunt.rotation_mode:
        return hunt.status == "draft" and tell(
            request, _("Assign the eight players"), where
        )
    left = shown["unassigned_count"]
    form = _("Auto-form teams")
    return hunt.status != "finished" and tell(
        request,
        f"👥 {form} ({left})" if left else f"👥 {form}",
        where,
        ask=(form, _("Place all unassigned attendees into new teams?"), form),
    )


def _readiness(shown):
    if shown["hunt"].status != "draft":
        return
    yield heading(_("Readiness"), small=True)
    yield checks(shown["readiness"])


def _hunt_map(shown):
    drawn = json.loads(shown["map_data_json"])
    return place_map(
        [
            {**station, "name": f"{station['order']}. {station['name']}"}
            for station in drawn["stations"]
        ],
        drawn["teams"],
    )


def _standings(shown):
    is_race = not shown["hunt"].rotation_mode
    yield heading(_("Leaderboard") if is_race else _("Team progress"), small=True)

    def line(entry):
        place = "🏆" if entry["rank"] == 1 else str(entry["rank"])
        state = ""
        if entry["is_finished"]:
            state = "🏁"
        elif entry["station_order"]:
            state = _("station %(order)s") % {"order": entry["station_order"]}
        return row(
            f"{place} {entry['team_name']}" if is_race else entry["team_name"],
            state,
            note=str(entry["points"]) if is_race else "",
        )

    yield rows(*map(line, shown["leaderboard"])) or text(_("No teams yet."), quiet=True)


def _teams(shown):
    teams = shown["teams"]
    plan = shown["checked_in_plan"]
    yield heading(f"{_('Teams')} ({len(teams)})", small=True)
    for team in teams:
        members = (
            [_player(seat) for seat in team.proposed_players]
            if plan
            else [
                " · ".join(
                    filter(
                        None,
                        [
                            getattr(member, "rotation_seat", None),
                            _player(member.registration),
                        ],
                    )
                )
                for member in team.members.all()
            ]
        )
        yield panel(
            team.name,
            not shown["hunt"].rotation_mode and text(team.join_code, quiet=True),
            chips(members),
        )
    if not teams and not plan:
        yield text(
            _("No teams yet — use auto-form or let attendees create their own."),
            quiet=True,
        )


def _player(registration):
    profile = getattr(registration.user, "crushprofile", None)
    return (profile and profile.display_name) or _("Attendee")
