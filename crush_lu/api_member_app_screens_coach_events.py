"""The coaches' list of events and the page of each event as screens of the member
app, see ``api_member_app_coach``."""

from django.template.defaultfilters import floatformat
from django.utils.formats import localize
from django.utils.translation import gettext as _

from .api_member_app_coach import (
    address,
    coach_forms,
    coach_screen,
    local,
    tell,
    template_words,
)
from .api_member_app_connect import _photo_json
from .api_member_app_screens import (
    card,
    facts,
    fold,
    heading,
    labels,
    link,
    links,
    page,
    panel,
    points,
    tab,
    table,
    tabs,
    text,
    to,
    tools,
)
from .api_member_app_screens_coach import numbered
from .api_member_app_screens_coach_member import joined

SIGNS = {"M": "♂", "F": "♀"}

TONES = {
    "red": "danger",
    "green": "success",
    "emerald": "success",
    "amber": "warning",
    "yellow": "warning",
    "gray": "muted",
}

coach_forms("coach_mark_event_no_shows", "coach_cache_christmas_setup")


def sign(gender, other="⚪"):
    """The sign of a gender beside a name; none for somebody who told none."""
    return gender and SIGNS.get(gender, other)


def _day(event):
    return local(event.date_time, "D, M j, Y")


def _time(event):
    return local(event.date_time, "g:i A")


# --------------------------------------------------------------------------
# All events
# --------------------------------------------------------------------------


@coach_screen("coach_event_list")
def events(request, shown):
    return page(
        _("Event Management"),
        heading(_("Event Management")),
        text(_("View events and track registrations"), quiet=True),
        heading(_("Upcoming Events"), small=True),
        *(
            [_upcoming(event) for event in shown["upcoming_events"]]
            or [text(_("No upcoming events."), quiet=True)]
        ),
        heading(_("Past Events"), small=True),
        *(
            [_past(event) for event in shown["past_events"]]
            or [text(_("No past events yet."), quiet=True)]
        ),
    )


def _conflicts(count):
    return count and labels(
        (
            numbered(
                "%(count)s potential conflict — review details",
                "%(count)s potential conflicts — review details",
                count,
                "count",
            ),
            "warning",
        )
    )


def _average(age):
    return age and f"({_('avg')} {localize(age)})"


def _upcoming(event):
    return panel(
        event.title,
        _conflicts(event.coach_conflict_count),
        text(f"{_day(event)} · {_time(event)}"),
        text(event.location, quiet=True),
        labels(
            (_(event.get_event_type_display()), "info"),
            event.is_private_invitation and (_("Private"), "muted"),
        ),
        *(
            _curated_overview(event)
            if event.uses_curated_registration
            else _places_held(event)
        ),
        path=address("coach_event_detail", event.id),
    )


def _curated_overview(event):
    is_paid = event.registration_fee > 0
    yield facts(
        (_("Applications"), str(event.applied_count_annotated)),
        (_("Payment due"), is_paid and str(event.coach_payment_due_count)),
        (_("Payment complete"), is_paid and str(event.coach_payment_complete_count)),
        (_("Places held"), not is_paid and str(event.coach_holding_count)),
        (_("Expected"), str(event.coach_expected_count)),
        (_("Checked in"), str(event.attended_count_annotated)),
    )
    yield text(event.coach_group_stage_label)
    yield text(event.coach_next_step, quiet=True)


def _places_held(event):
    held = f"{event.confirmed_count_annotated} / {event.max_participants}"
    waiting = event.waitlist_count_annotated
    yield text(
        joined(
            f"{held} {_('Places held')}",
            waiting and f"+{waiting} {_('waitlist')}",
        )
    )
    count = event.gender_stats
    yield text(
        joined(
            joined(f"♂ {count['M']}", _average(event.avg_age_m), by=" "),
            joined(f"♀ {count['F']}", _average(event.avg_age_f), by=" "),
            count["other"]
            and joined(
                f"{_('Other')} {count['other']}", _average(event.avg_age_other), by=" "
            ),
        ),
        quiet=True,
    )


def _past(event):
    count = event.gender_stats
    return panel(
        event.title,
        _conflicts(event.coach_conflict_count),
        text(local(event.date_time, "M j, Y"), quiet=True),
        facts(
            (_("Attended"), str(event.attended_count_annotated)),
            (
                _("Gender"),
                joined(
                    f"{count['M']}♂",
                    f"{count['F']}♀",
                    count["other"] and str(count["other"]),
                    by=" / ",
                ),
            ),
            (f"{_('Avg age')} ♂", localize(event.avg_age_m or "—")),
            (f"{_('Avg age')} ♀", localize(event.avg_age_f or "—")),
        ),
        path=address("coach_event_detail", event.id),
    )


# --------------------------------------------------------------------------
# One event
# --------------------------------------------------------------------------


@coach_screen("coach_event_detail")
def event_page(request, shown, event_id):
    event = shown["event"]
    return page(
        event.title,
        heading(event.title),
        text(
            "\n".join(
                [
                    # Translators: the page itself has this English "at".
                    local(event.date_time, r"D, M j, Y \a\t g:i A"),
                    event.location,
                ]
            )
        ),
        labels(
            (_(event.get_event_type_display()), "info"),
            event.is_private_invitation and (_("Private"), "muted"),
        ),
        _ways_on(request, shown),
        *_pairs_to_mind(shown["event_conflicts"]),
        *_places(shown),
        _group_state(request, shown),
        heading(_("Event Control"), small=True),
        _control(shown),
        _no_shows(request, shown),
        *_afterwards(shown),
        _my_members(shown),
        *_feedback(shown),
        *_attendees(request, shown),
    )


def _ways_on(request, shown):
    event = shown["event"]
    has_quiz = shown["has_quiz"]
    return tools(
        to(_("SMS Invite"), address("coach_event_sms_invite", event.id)),
        event.is_private_invitation
        and to(_("Manage Invitations"), address("coach_manage_invitations", event.id)),
        (shown["is_quiz_night"] or has_quiz)
        and to(
            _("Configure Quiz") if has_quiz else _("Create Quiz"),
            address("coach_quiz_config", event.id),
        ),
        has_quiz and to(_("Quiz Host Panel"), address("quiz_coach", event.id)),
        has_quiz and to(_("Quiz Live View"), address("quiz_live", event.id)),
        shown["can_setup_christmas_walk"]
        and not shown["can_manage_cache_hunt"]
        and tell(
            request,
            _("Set up the Christmas market walk"),
            address("coach_cache_christmas_setup", event.id),
        ),
    )


def _pairs_to_mind(conflicts):
    if not conflicts:
        return
    yield card(
        _("Potential participant conflicts"),
        _(
            "A personal block exists between each pair below. This is a prompt for "
            "coach review, not a moderation decision. Registration, groups and "
            "seating remain unchanged."
        ),
        "warning",
    )
    yield text("\n".join(f"{first} ↔ {second}" for first, second in conflicts))
    yield text(
        _(
            "Includes applicants, pending payments, confirmed participants, the "
            "waitlist and checked-in participants. Cancelled registrations and "
            "no-shows are excluded. Keep this information private; members are not "
            "notified."
        ),
        quiet=True,
    )


def _places(shown):
    event = shown["event"]
    held = _("%(held)s of %(max)s held") % {
        "held": shown["seat_holding_count"],
        "max": event.max_participants,
    }
    yield facts((_("Free seats"), f"{shown['spots_remaining']} · {held}"))
    yield labels(
        *(
            (
                joined(
                    f"{pool['symbol']} {pool['held']}/{pool['limit']} {pool['label']}",
                    pool["waitlist"] and _("%(n)s waiting") % {"n": pool["waitlist"]},
                ),
                "danger" if pool["held"] >= pool["limit"] else "muted",
            )
            for pool in shown["gender_pool_stats"] or ()
        )
    )
    yield labels(
        *(
            (f"🍷 {count} {name} ({floatformat(total, -2)} €)", "info")
            for name, count, total in shown["menu_summary"]
        )
    )


def _group_state(request, shown):
    groups = shown["curated_groups_panel"]
    if not groups:
        return None
    return card(
        f"{_('Group status')}: {shown['curated_stage_label']}",
        f"{_('Next step:')} {groups['next_action_label']}",
        "info",
        to(
            _("View group details"), f"{request.website_path}?status=groups", None, True
        ),
    )


def _control(shown):
    event = shown["event"]
    hunt = shown["can_manage_cache_hunt"] and event.cache_hunt
    return links(
        link(
            _("Check-In Scanner"),
            address("coach_event_checkin", event.id),
            _("Scan attendee QR codes"),
            "verified",
        ),
        link(
            _("Connect Showcase"),
            address("coach_connect_showcase", event.id),
            _("Swipe Crush Connect members with a guest"),
            "heart",
        ),
        link(
            _("TV Room Display"),
            address("speed_dating_tv_display", event.id),
            _("Open on the screen in the room"),
        ),
        shown["event_lobby_enabled"]
        and link(
            _("Event Lobby Preview"),
            address("event_lobby", event.id),
            _("See the lobby as members do"),
            "people",
        ),
        event.enable_activity_voting
        and link(
            _("Live Voting Dashboard"),
            address("event_voting_results", event.id),
            _("Monitor votes & attendance"),
            "chart",
        ),
        event.enable_activity_voting
        and link(
            _("Presentation Control"),
            address("coach_presentation_control", event.id),
            _("Manage presenter queue"),
            "person",
        ),
        hunt
        and link(
            _("%(game)s Control") % {"game": hunt.game_name},
            address("cache_coach_dashboard", event.id),
            _("Run the scavenger hunt & follow teams live"),
            "star",
        ),
    )


def _no_shows(request, shown):
    count = shown["no_show_candidate_count"]
    if not count:
        return None
    waiting = numbered(
        "%(counter)s member held a place but was never checked in.",
        "%(counter)s members held a place but were never checked in.",
        count,
    )
    return panel(
        _("Attendance"),
        text(waiting),
        text(
            _(
                "Recording them as no-shows keeps attendance reports accurate. "
                "Nobody moves up from the waitlist."
            ),
            quiet=True,
        ),
        tools(
            tell(
                request,
                _("Mark as no-show"),
                address("coach_mark_event_no_shows", shown["event"].id),
                ask=(
                    _("Mark as no-show"),
                    waiting,
                    numbered(
                        "Yes, mark %(counter)s member as no-show",
                        "Yes, mark %(counter)s members as no-show",
                        count,
                    ),
                ),
                candidates=shown["no_show_candidates"],
            )
        ),
    )


def _afterwards(shown):
    matches = address("coach_matches", event=shown["event"].id)
    if not (shown["connection_count"] or shown["spark_count"]):
        return
    waiting = shown["sparks_pending"]
    yield heading(_("Post-Event Activity"), small=True)
    yield links(
        link(
            f"{shown['connection_count']} {_('Connections')}",
            matches,
            f"{shown['mutual_connections']} {_('mutual')} · {_('See matches')}",
            "people",
        ),
        waiting
        and link(
            f"{shown['spark_count']} {_('Sparks')}",
            address("coach_spark_list"),
            f"{waiting} {_('pending review')}",
            "star",
        ),
    )
    if not waiting:
        yield text(
            f"{shown['spark_count']} {_('Sparks')} · {_('none pending')}", quiet=True
        )


def _my_members(shown):
    recap = shown["coach_recap"]
    if not (recap and recap["onboarded_count"]):
        return None
    return panel(
        _("Members you coached at this event"),
        facts(
            (_("Applied or registered"), str(recap["onboarded_count"])),
            (_("Attended"), str(recap["attended_count"])),
            (_("Sent ≥1 request"), str(recap["senders_count"])),
            (_("Mutual match"), str(recap["mutual_count"])),
        ),
        tools(to(_("See matches"), address("coach_matches", event=shown["event"].id))),
    )


def _feedback(shown):
    summary = shown["feedback_summary"]
    if not summary:
        return
    answers = shown["feedback_responses"]
    yield panel(
        _("Attendee feedback"),
        facts(
            (_("Responses"), str(summary["total"])),
            (_("Avg score"), f"{localize(summary['avg_score'])}/10"),
            (_("NPS"), str(summary["nps"])),
            (_("Would recommend"), f"{summary['recommend_pct']}%"),
        ),
        answers
        and fold(
            numbered(
                "Show %(counter)s response", "Show %(counter)s responses", len(answers)
            ),
            *map(_opinion, answers),
        ),
    )


def _opinion(answer):
    tone = "warning"
    if answer.is_promoter:
        tone = "success"
    elif answer.is_detractor:
        tone = "danger"
    return panel(
        answer.user.get_full_name() or answer.user.username,
        labels((f"{answer.nps_score}/10", tone)),
        answer.what_worked and text(f"{_('Worked:')} {answer.what_worked}"),
        answer.what_to_improve and text(f"{_('Improve:')} {answer.what_to_improve}"),
    )


# --------------------------------------------------------------------------
# Who comes
# --------------------------------------------------------------------------


def _attendees(request, shown):
    chosen = shown["status_filter"]
    groups = shown["curated_groups_panel"]
    yield heading(_("Attendees"), small=True)
    yield tabs(
        *(
            tab(
                status["label"],
                f"{request.website_path}?status={status['key']}",
                status["key"] == chosen,
                status["count"],
            )
            for status in shown["status_tiles"]
        ),
        groups
        and tab(
            _("Groups"),
            f"{request.website_path}?status=groups",
            chosen == "groups",
            len(groups["groups"]),
        ),
    )
    yield from _not_reached(shown)
    if chosen == "groups":
        yield from _groups(shown["event"], groups)
        return
    yield text(
        next(
            status["hint"]
            for status in shown["status_tiles"]
            if status["key"] == chosen
        ),
        quiet=True,
    )
    lines = shown["roster_rows"]
    for line in lines:
        if line.get("group_start"):
            yield text(f"{line['group_label']} · {line['group_count']}")
        yield _attendee(request, shown["event"], line)
    if not lines:
        yield text(
            (
                _("No registrations yet.")
                if chosen == "all"
                else _("Nobody in this group.")
            ),
            quiet=True,
        )


def _not_reached(shown):
    """Members whom no message reached."""

    def member(registration, words):
        return link(
            name_of(registration),
            address("coach_member_overview", registration.user_id),
            words,
            "person",
        )

    if promoted := shown["unnotified_promotions"]:
        yield card(
            numbered(
                "%(count)s member got a seat from the waitlist and was not notified",
                "%(count)s members got a seat from the waitlist and were not notified",
                len(promoted),
                "count",
            ),
            _(
                "No email or push reached them. Contact them before the event, or "
                "free the seat for the next person."
            ),
            "warning",
        )
        yield links(
            *(
                member(seat, local(seat.waitlist_promoted_at, "M j, g:i A"))
                for seat in promoted
            )
        )
    if failed := shown["booking_email_failed"]:
        yield card(
            numbered(
                "%(count)s member did not get their booking email",
                "%(count)s members did not get their booking email",
                len(failed),
                "count",
            ),
            _(
                "We tried several times. Please contact them and tell them where "
                "their booking stands."
            ),
            "warning",
        )
        yield links(*(member(seat, seat.get_status_display()) for seat in failed))


def profile_of(registration):
    return getattr(registration.user, "crushprofile", None)


def name_of(registration):
    profile = profile_of(registration)
    if profile:
        return profile.display_name
    return registration.user.first_name or registration.user.username


def face_of(request, registration):
    profile = profile_of(registration)
    return profile and _photo_json(request, profile, "photo_1")


def _attendee(request, event, line):
    seat = line["registration"]
    profile = profile_of(seat)
    age = profile and profile.show_exact_age and profile.age
    place = ""
    if (
        seat.status == "waitlist"
        and event.gender_limits_active
        and seat.waitlist_position_in_pool
    ):
        pool = {"m": "♂", "f": "♀", "nb": "⚬"}.get(seat.waitlist_pool, "")
        place = f"{pool} #{seat.waitlist_position_in_pool}"
    arrival = line["arrival"]
    if seat.checked_in_at:
        arrival = _("In at %(time)s") % {"time": local(seat.checked_in_at, "H:i")}
    return panel(
        joined(
            f"{name_of(seat)} {sign(profile and profile.gender) or ''}".strip(),
            age and str(age),
        ),
        labels(
            (line["status_label"], TONES.get(line["status_tone"], "info")),
            (place, "muted"),
            profile and not profile.is_approved and (_("Not Verified"), "warning"),
        ),
        facts(
            (
                _("Payment"),
                joined(
                    line["payment"],
                    line["attendance_check"] and f"({line['attendance_check']})",
                    by=" ",
                ),
            ),
            (_("Attendance"), arrival),
        ),
        text("\n".join(map(str, line["payment_notes"])), quiet=True),
        text(_seat_facts(event, seat), quiet=True),
        text(template_words("components/coach_promotion_notice.html", reg=seat)),
        text(
            template_words("components/registration_preference_chips.html", reg=seat),
            quiet=True,
        ),
        photo=face_of(request, seat),
        path=address("coach_member_overview", seat.user_id),
    )


def _seat_facts(event, seat):
    return joined(
        f"{_('Registered')} {local(seat.registered_at, 'M j, H:i')}",
        seat.menu_option_name
        and joined(
            f"🍷 {seat.menu_option_name}",
            seat.menu_option_price is not None
            and f"{floatformat(seat.menu_option_price, -2)} €",
            by=" — ",
        ),
        event.allow_plus_ones
        and seat.bringing_guest
        and f"+1 {seat.guest_name or _('Guest')}",
        event.has_food_component and seat.dietary_restrictions,
    )


# --------------------------------------------------------------------------
# The groups of a curated evening
# --------------------------------------------------------------------------


def _groups(event, groups):
    number = {"generation": groups["generation"]}
    state = {
        "degraded": _("Generation %(generation)s is degraded and needs repair"),
        "started": _("Round one has started"),
        "locked": _("Generation %(generation)s is locked: final evening roster"),
        "provisional": _(
            "Generation %(generation)s is provisional: selected and payable"
        ),
        "draft": _("Generation %(generation)s is a draft"),
    }.get(groups["stage"], _("No groups generated yet"))
    deadline = {
        "deadline": local(event.registration_deadline, "DATETIME_FORMAT"),
    }
    closing = (
        _("Applications closed %(deadline)s")
        if groups["deadline_passed"]
        else _("Applications close %(deadline)s")
    )
    yield heading(_("Curated groups"), small=True)
    yield card(
        state % number,
        "\n".join(
            filter(
                None,
                [
                    closing % deadline,
                    groups["rounds_started"]
                    and groups["stage"] == "degraded"
                    and _("Round one was already marked as started."),
                    f"{_('Next step:')} {groups['next_action_label']}",
                ],
            )
        ),
        "danger" if groups["stage"] == "degraded" else "info",
        to(_("Open the coach panel"), groups["admin_url"], browser=True),
    )
    if blocked := groups["blocked_pairs_in_groups"]:
        yield text(
            numbered(
                "For your information: %(counter)s blocked pair shares a group. A "
                "block usually just means they are not interested, so they may not "
                "want to be together.",
                "For your information: %(counter)s blocked pairs share a group. A "
                "block usually just means they are not interested, so they may not "
                "want to be together.",
                blocked,
            )
        )
    yield _projector(groups["preflight"])
    for group in groups["groups"]:
        yield _group(event, group)
    if groups["preview_groups"]:
        yield text(
            _(
                "Preview: the groups the projector would form if you generated them "
                "now. Nothing is saved until “Generate fair curated groups” runs."
            ),
            quiet=True,
        )
    for group in groups["preview_groups"]:
        yield _group(event, group)
    yield _left_out(groups["left_out"])


def _projector(now):
    if not now:
        return None
    title = _("What the projector would do with the pool right now")
    stale = labels(now["stale"] and (_("Draft is stale"), "warning"))
    if now["error"]:
        refused = _("The projector refused this pool: %(error)s")
        return panel(title, stale, text(refused % {"error": now["error"]}))
    return panel(
        title,
        stale,
        facts(
            (_("Applications"), str(now["applications"])),
            (_("Eligible"), str(now["eligible"])),
            (_("Viable groups"), str(now["viable_groups"])),
            (_("Would be left out"), str(now["left_out"])),
        ),
    )


def _group(event, group):
    is_preview = group["status"] == "preview"
    state, tone = {
        "preview": (_("Preview"), "muted"),
        "locked": (_("Locked"), "success"),
        "provisional": (_("Provisional"), "info"),
        "degraded": (_("Degraded"), "danger"),
    }.get(group["status"], (_("Draft"), "muted"))
    if group["status"] == "degraded" and group["degraded_from"]:
        before = (
            _("was locked")
            if group["degraded_from"] == "locked"
            else _("was provisional")
        )
        state = f"{state} · {before}"
    return panel(
        _("Group %(number)s") % {"number": group["number"]},
        labels((state, tone)),
        text(joined(*_how_fair(group)), quiet=True),
        not is_preview and text(joined(*_how_ready(event, group)), quiet=True),
        links(*(_place(event, member, is_preview) for member in group["members"])),
        group["why"] and text(_("Why this group")),
        group["why"] and points(*group["why"]),
        group["schedule"]
        and fold(_("Show pairing schedule"), _schedule(group["schedule"])),
    )


def _how_fair(group):
    target = group["target_dates"]
    yield numbered("%(counter)s round", "%(counter)s rounds", group["rounds"])
    if group["target_achieved"]:
        yield _("everyone meets the %(target)s-date target") % {"target": target}
    elif group["members_meeting_target"] is not None:
        yield _("%(meeting)s of %(members)s meet the %(target)s-date target") % {
            "meeting": group["members_meeting_target"],
            "members": group["projected_size"],
            "target": target,
        }
    if group["minimum_dates"]:
        least = {"minimum": group["minimum_dates"]}
        yield _("at least %(minimum)s dates each") % least
    # Not there in a preview.
    if accepted := group.get("coach_accepted_min_dates"):
        yield _("coach accepted fewer dates (at least %(minimum)s)") % {
            "minimum": accepted
        }
    if group["one_drop_resilient"]:
        yield _("survives one drop-out")
    elif group["one_drop_resilient"] is False:
        yield _("does not survive a drop-out")


def _how_ready(event, group):
    if event.registration_fee > 0:
        yield f"{_('Payment complete')}: {group['payment_complete_count']}"
        yield f"{_('Payment due')}: {group['payment_due_count']}"
    arrived = f"{group['checked_in_count']} / {group['active_count']}"
    yield f"{_('Checked in')}: {arrived}"


def _with_sign(person):
    return joined(
        f"{person['name']} {sign(person['gender'])}".strip(),
        person["age"] and f"{person['age']} {_('years')}",
    )


def _place(event, member, is_preview):
    paid = ""
    if event.registration_fee > 0 and not is_preview:
        if member["payment_confirmed"]:
            paid = _("Payment complete")
        elif member["status"] == "pending":
            paid = _("Payment due")
        else:
            paid = _("Payment not recorded")
    return link(
        _with_sign(member),
        address("coach_member_overview", member["user_id"]),
        joined(
            _("Verified") if member["verified"] else _("Not Verified"),
            member["status_display"],
            paid,
            numbered(
                "%(counter)s mini-date", "%(counter)s mini-dates", member["dates"] or 0
            ),
            member["released"] and _("Released"),
        ),
        "person",
    )


def _schedule(rounds):
    return table(
        [
            *(
                _("Table %(table)s") % {"table": pair["table"]}
                for pair in rounds[0]["tables"]
            ),
            _("Sitting out"),
        ],
        *(
            (
                f"{_('Round')} {line['round']}",
                *(f"{pair['a']} ↔ {pair['b']}" for pair in line["tables"]),
                ", ".join(line["sitting_out"]) or "—",
            )
            for line in rounds
        ),
        no="—",
    )


def _left_out(left):
    def without_place(title, members, **more):
        if not members:
            return
        yield text(title)
        yield links(
            *(
                link(
                    _with_sign(person),
                    address("coach_member_overview", person["user_id"]),
                    joined(
                        more.get("status", True) and person["status_display"],
                        ", ".join(map(str, person["reasons"])),
                    ),
                    "person",
                )
                for person in members
            )
        )

    lists = [
        *without_place(_("Cannot be placed"), left["blocked"]),
        *without_place(_("Eligible but not placed"), left["eligible"]),
        *without_place(
            _("Not selected (selection closed)"), left["not_selected"], status=False
        ),
    ]
    return panel(
        _("Would be left out") if left["preview"] else _("Left out"),
        *lists or [text(_("Nobody is left out."), quiet=True)],
    )
