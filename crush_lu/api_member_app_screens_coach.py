"""The coaches' start page, their inbox and the lists of members as screens of the
member app, see ``api_member_app_coach``."""

from django.utils.formats import localize
from django.utils.timesince import timesince, timeuntil
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from .api_member_app_coach import (
    address,
    coach_forms,
    coach_screen,
    find,
    local,
    pager,
    person_name,
    tell,
    template_words,
)
from .api_member_app_connect import _photo_json
from .api_member_app_form import question_json
from .api_member_app_screens import (
    bar,
    buttons,
    card,
    chips,
    facts,
    fold,
    heading,
    labels,
    link,
    links,
    notice,
    page,
    panel,
    tab,
    table,
    tabs,
    text,
    tile,
    tiles,
    to,
    tools,
)
from .context_processors import crush_user_context


def numbered(singular, plural, count, name="counter"):
    return ngettext(singular, plural, count) % {name: count}


def urgency(state):
    """How much time is left for something, as a label."""
    return {
        "escalated": (_("Escalated"), "danger"),
        "breach": (_("Breached"), "danger"),
        "urgent": (_("Urgent"), "warning"),
        "warning": (_("Soon"), "warning"),
    }.get(state, (_("On track"), "success"))


def event_label(event):
    return f"{event.title} · {local(event.date_time, 'j M')}"


# --------------------------------------------------------------------------
# Start page
# --------------------------------------------------------------------------


@coach_screen("coach_dashboard")
def dashboard(request, shown):
    menu = crush_user_context(request)
    welcome = _("Welcome, Coach %(name)s!") % {
        "name": shown["coach"].user.get_full_name()
    }
    return page(
        _("Coach Dashboard"),
        heading(_("Coach Dashboard")),
        text(welcome, quiet=True),
        *_practice(request, shown, menu),
        tiles(
            tile(
                shown["awaiting_verification_count"],
                _("Awaiting Verification"),
                address("coach_unverified_profiles", status="pending"),
                tone="open",
            ),
            tile(shown["total_approved"], _("Approved Profiles")),
            tile(shown["your_total_reviews"], _("Your Total Reviews")),
            tile(shown["pending_connections_count"], _("Connections Pending")),
        ),
        *_menu(shown, menu),
        *_calls_ahead(shown["upcoming_screening_slots"]),
        *_reviews_waiting(shown),
        heading(_("Team Stats"), small=True),
        *_statistics(shown),
    )


def _practice(request, shown, menu):
    """The test server only."""
    if not shown["rehearsal_enabled"]:
        return
    has_hunts = menu["crush_cache_enabled"]
    yield links(
        link(
            _("Coach playground"),
            address("coach_playground"),
            _(
                "play the member side yourself with a practice member (test server only)."
            ),
        ),
        link("Quiz Night rehearsal", address("quiz_rehearsal")),
        has_hunts and link(_("Crush Cache field-test"), address("cache_rehearsal")),
    )
    yield has_hunts and tools(
        tell(
            request,
            _("Private Christmas rehearsal · 8 players"),
            address("cache_rehearsal_christmas"),
        )
    )


def _menu(shown, menu):
    def entry(title, url_name, icon, words="", count=None):
        words = " · ".join(filter(None, [str(count or ""), str(words)]))
        return link(title, address(url_name), words, icon)

    yield heading(_("Review"), small=True)
    yield links(
        entry(_("Inbox"), "coach_action_queue", "mail"),
        menu.get("coach_whatsapp_enabled")
        and entry(
            "WhatsApp",
            "coach_whatsapp_inbox",
            "chat",
            count=menu["coach_whatsapp_unread"],
        ),
        menu.get("support_whatsapp_enabled")
        and entry(
            _("WhatsApp support"),
            "support_whatsapp_inbox",
            "chat",
            count=menu["support_whatsapp_unread"],
        ),
        entry(
            _("Verification"),
            "coach_verify_hub",
            "verified",
            _("Calls, photos, badges, door check-in, history"),
            menu.get("verification_assignment_count"),
        ),
        entry(_("Matches"), "coach_matches", "heart"),
        entry(
            _("Sparks"), "coach_spark_list", "star", count=shown["pending_sparks_count"]
        ),
    )
    yield heading(_("People"), small=True)
    yield links(
        entry(
            _("Members"),
            "coach_members",
            "people",
            count=shown["approved_members_count"],
        ),
        entry(
            _("Match Pairs"),
            "coach_match_pairs",
            "heart",
            count=shown["match_pairs_count"],
        ),
        entry(_("Coach Picks"), "coach_connect_members", "star"),
        entry(_("Team Stats"), "coach_team_stats", "chart"),
        entry(_("Settings"), "coach_settings", "settings"),
        entry(_("Edit Coach Profile"), "coach_edit_profile", "edit"),
    )
    yield heading(_("Activities"), small=True)
    yield links(
        entry(_("Events"), "coach_event_list", "calendar"),
        entry(_("Journeys"), "coach_journey_dashboard", "gift"),
        entry(_("Coach Sessions"), "coach_sessions", "coach"),
    )


def _calls_ahead(slots):
    if not slots:
        return
    yield heading(_("Upcoming screening calls"), small=True)
    for slot in slots:
        times = " · ".join(
            [
                local(slot.start_at, "D j M"),
                f"{local(slot.start_at, 'H:i')}–{local(slot.end_at, 'H:i')}",
            ]
        )
        submission = slot.submission
        yield panel(
            person_name(submission.profile.user) if submission else times,
            submission and text(times),
            text(f"{timeuntil(slot.start_at)} {_('from now')}", quiet=True),
            path=submission
            and address("coach_verify_workspace", submission.profile_id),
        )


def _reviews_waiting(shown):
    waiting = shown["pending_submissions"]
    if not waiting:
        return
    yield heading(_("Pending reviews — by SLA"), small=True)
    breached = shown["pending_sla_breach_count"]
    yield breached and labels(
        (
            numbered("%(counter)s breached", "%(counter)s breached", breached),
            "danger",
        )
    )
    for item in waiting:
        submission, state = item["submission"], item["sla_state"]
        hours = item["hours_remaining"]
        if state == "escalated":
            left = _("Escalated for fallback handling")
        elif state == "breach":
            left = _("SLA breached %(d)s ago") % {
                "d": timesince(submission.sla_deadline)
            }
        elif hours is not None:
            left = numbered("%(counter)sh remaining", "%(counter)sh remaining", hours)
        else:
            left = _("No SLA deadline set")
        when = _("submitted %(t)s ago") % {"t": timesince(submission.submitted_at)}
        nudged = _("nudge sent") if submission.nudge_sent_at else ""
        path = address("coach_verify_workspace", submission.profile_id)
        yield panel(
            person_name(submission.profile.user),
            labels(urgency(state)),
            text(" · ".join(filter(None, [left, when, nudged])), quiet=True),
            tools(to(_("Review"), path)),
            path=path,
        )


def _share(item):
    return bar(
        item["label"], f"{item['count']} ({localize(item['pct'])}%)", item["pct"] / 100
    )


def _statistics(shown):
    nothing = text(_("No data yet"), quiet=True)
    yield fold(
        _("Gender Breakdown"),
        *(_share(item) for item in shown["gender_bars"] if item["pct"] > 0),
    )
    ages = shown["age_buckets"]
    has_other = any(item["count_other"] for item in ages)
    yield fold(
        _("Age Distribution"),
        table(
            [_("Women"), _("Men"), *([_("Other")] if has_other else []), _("Total")],
            *(
                [
                    item["label"],
                    item["count_f"],
                    item["count_m"],
                    *([item["count_other"]] if has_other else []),
                    item["count"],
                ]
                for item in ages
            ),
            no="",
        ),
    )
    yield fold(
        _("Event Languages"),
        *(_share(item) for item in shown["language_stats"]),
        not shown["language_stats"] and nothing,
    )
    for title, rows, totals in (
        (
            _("Gender x Event Language"),
            shown["gender_lang_matrix"],
            shown["gender_lang_col_totals"],
        ),
        (
            _("Age x Event Language"),
            shown["age_lang_matrix"],
            shown["age_lang_col_totals"],
        ),
    ):
        yield fold(
            title,
            table(
                [*shown["lang_labels"], _("Total")],
                *(
                    [item["label"], *item["cells"], item["total"]]
                    for item in rows
                    if item["total"]
                ),
                [_("Total"), *totals, ""],
                no="",
            ),
        )
    yield from _wishes(shown["pref_stats"], nothing)
    yield fold(
        _("Reward Levels"),
        facts(*((item["label"], str(item["count"])) for item in shown["tier_cards"])),
    )
    mine = shown["coach_stats"]
    yield fold(
        _("Your Coach Stats"),
        facts(
            (_("Approved"), str(mine["total_approved"])),
            (_("Rejected"), str(mine["total_rejected"])),
            (_("Revision Requested"), str(mine["total_revision"])),
            (_("Recontact"), str(mine["total_recontact"])),
        ),
    )


def _wishes(stats, nothing):
    """Whom the members look for."""
    without = stats["unconfigured_profiles"]
    yield fold(
        _("Ideal Crush Preferences"),
        bar(
            f"{localize(stats['adoption_rate'])}%",
            _("%(configured)s of %(total)s profiles")
            % {
                "configured": stats["configured_count"],
                "total": stats["total_approved"],
            },
            stats["adoption_rate"] / 100,
        ),
        without
        and fold(
            _("Profiles without preferences (%(count)s)") % {"count": len(without)},
            text("\n".join(profile["display_name"] for profile in without)),
        ),
    )
    genders, first_steps = stats["gender_pref_stats"], stats["first_step_stats"]
    average = (
        _("Avg: %(min)s – %(max)s")
        % {"min": stats["avg_age_min"], "max": stats["avg_age_max"]}
        if stats["avg_age_min"] and stats["avg_age_max"]
        else ""
    )
    yield fold(
        _("Preference Breakdown"),
        heading(_("Gender Preferences"), small=True),
        *(_share(item) for item in genders or ()),
        not genders and nothing,
        heading(_("Age Range Preferences"), small=True),
        text(average),
        facts(
            *((item["label"], str(item["count"])) for item in stats["age_distribution"])
        ),
        heading(_("First Step Preference"), small=True),
        *(_share(item) for item in first_steps or ()),
        not first_steps and nothing,
    )


# --------------------------------------------------------------------------
# Inbox
# --------------------------------------------------------------------------


@coach_screen("coach_action_queue")
def inbox(request, shown):
    counts, items = shown["counts"], shown["items"]
    soon = counts["urgent_or_worse"]
    more = [
        counts["real_person_check"]
        and f"{_('Real-person checks')}: {counts['real_person_check']}",
        counts["mutual_crush"]
        and numbered(
            "%(counter)s mutual", "%(counter)s mutual", counts["mutual_crush"]
        ),
        counts["crush_pool"]
        and numbered(
            "%(counter)s unclaimed", "%(counter)s unclaimed", counts["crush_pool"]
        ),
    ]
    return page(
        _("Coach Inbox"),
        heading(_("Coach Inbox")),
        text(
            _(
                "Profile reviews, screening calls, and connections needing your action — sorted by urgency."
            ),
            quiet=True,
        ),
        tools(to(_("Photo Review Deck"), address("coach_photo_review_deck"))),
        tiles(
            tile(counts["total"], _("Total")),
            tile(counts["profile"], _("Profiles")),
            tile(counts["screening"], _("Calls")),
            tile(counts["connection"], _("Connections")),
            tile(counts["crush_lead"], _("Crush calls")),
            tile(counts["crush_outreach"], _("Outreach")),
        ),
        text(" · ".join(filter(None, more)), quiet=True),
        soon
        and card(
            "",
            numbered(
                "%(counter)s item needs your attention soon.",
                "%(counter)s items need your attention soon.",
                soon,
            ),
            "warning",
        ),
        *map(_waiting, items),
        not items
        and notice(_("Inbox zero!"), _("Nothing waiting on your action right now.")),
    )


def _waiting(item):
    path = address(
        item["url_name"].removeprefix("crush_lu:"), *item["url_kwargs"].values()
    )
    words = {"d": None}
    late = item["sla_state"] in ("breach", "escalated")
    due = None
    if item["deadline"]:
        words = {
            "d": (timesince if late else timeuntil)(item["deadline"]),
        }
        if item["kind"] == "screening":
            due = _("in %(d)s") % {"d": timeuntil(item["deadline"])}
        elif item["kind"] == "real_person_check":
            due = _("claim ends in %(d)s") % {"d": timeuntil(item["deadline"])}
        elif late:
            due = _("%(d)s overdue") % words
        else:
            due = _("due in %(d)s") % words
    return panel(
        item["title"],
        labels(
            urgency(item["sla_state"]),
            item.get("is_mutual_crush") and (_("Mutual"), "success"),
            item["kind"] == "crush_pool" and (_("Unclaimed"), "warning"),
        ),
        text(" · ".join(filter(None, [str(item["subtitle"]), due])), quiet=True),
        tools(to(_("Open"), path)),
        path=path,
    )


# --------------------------------------------------------------------------
# Verification: which kind
# --------------------------------------------------------------------------

coach_forms("coach_verify_workspace_claim", "coach_unverified_log_call")
coach_forms("coach_luxid_log_contact")


def invite_words(invite):
    return invite and template_words("partials/_call_invite_status.html", invite=invite)


def contact_words(contact):
    return template_words("partials/_last_contact.html", contact=contact)


def workspace_link(profile, action=None, **query):
    """``partials/_coach_verification_link.html``"""
    if action and action.step:
        query["part"] = action.step
    return to(
        action.label if action else _("Open workspace"),
        address("coach_verify_workspace", profile.pk, **query),
    )


@coach_screen("coach_verify_hub")
def verification(request, shown):
    return page(
        _("Verification"),
        heading(_("Verification")),
        find_member(request),
        buttons(
            to(
                _("Verification History"),
                address("coach_verification_history"),
                "quiet",
            )
        ),
        *_in_my_hands(shown["assigned"]),
        *_kinds_of_work(shown),
        text(_("Members can also verify themselves with LuxID."), quiet=True),
    )


def find_member(request):
    """Looks for somebody in the list of members who are not verified."""
    asked = find(
        request,
        _("Search"),
        question_json(
            "q",
            "text",
            _("Jump to member"),
            "",
            hint=_("Jump to member (name or email)…"),
        ),
    )
    asked["submit"] = tell(
        request,
        _("Search"),
        address("coach_unverified_profiles"),
        "second",
        filter=True,
    )
    return asked


def _in_my_hands(assigned):
    if not assigned:
        return
    yield heading(f"{_('In your hands')} ({len(assigned)})", small=True)
    for item in assigned:
        lines = [invite_words(item.invite)]
        if item.kind == "submission":
            go_on = workspace_link(item.profile, item.action)
        else:
            what = template_words(
                "partials/_verification_task_label.html", kind=item.kind
            )
            ends = item.lease_expires_at
            lines.append(
                " · ".join(
                    filter(
                        None,
                        [
                            what,
                            ends
                            and _("your claim ends in %(d)s") % {"d": timeuntil(ends)},
                        ],
                    )
                )
            )
            go_on = to(_("Continue"), item.continue_url)
        yield panel(
            item.profile.display_name,
            *(text(line, quiet=True) for line in lines if line),
            tools(go_on),
        )


def _kinds_of_work(shown):
    def work(title, count, words, go_on, *notes):
        title = f"{title} · {count}" if count is not None else title
        return panel(
            title,
            text(words),
            labels(*notes),
            buttons(go_on),
        )

    late, deadline = shown["new_signup_overdue"], shown["next_new_signup_deadline"]
    yield work(
        _("New signups: call within 72 h"),
        shown["new_signup_count"],
        _(
            "Members who signed up in the last 7 days, with a verified phone, that no coach has called yet. Call each one within 72 hours of signing up: least time left first."
        ),
        to(
            _("Call new signups"),
            address("coach_unverified_profiles", signal="new_signups", sort="deadline"),
        ),
        (
            numbered(
                "%(n)s still in time",
                "%(n)s still in time",
                shown["new_signup_in_time"],
                "n",
            ),
            "success",
        ),
        late and (numbered("%(n)s past 72 h", "%(n)s past 72 h", late, "n"), "danger"),
        deadline and (_("Next deadline in %(d)s") % {"d": timeuntil(deadline)}, "info"),
    )
    oldest = shown["oldest_call"]
    yield work(
        _("Call members who are waiting"),
        shown["call_count"],
        _("Review photos, arrange a call, then record the outcome."),
        to(
            _("Open call queue"),
            address("coach_unverified_profiles", signal="not_called", sort="call"),
        ),
        oldest and (_("Oldest waiting %(d)s") % {"d": timesince(oldest)}, "info"),
    )
    late = shown["requests_overdue"]
    yield work(
        _("Member requests"),
        shown["request_count"],
        _(
            "Members who asked for a coach call or Connect Week video check. Claiming a request opens the unified verification workspace directly."
        ),
        to(_("Open requests"), address("coach_verification_channel")),
        (_("Can open Connect Week"), "success"),
        late
        and (
            numbered("%(n)s waiting over 48 h", "%(n)s waiting over 48 h", late, "n"),
            "danger",
        ),
    )
    yield _at_the_door(shown, work)
    yield work(
        _("Photo review"),
        shown["photo_count"],
        _(
            "Fast swipe deck for members with new or changed photos waiting for approval. Full profile checks open in the unified verification workspace."
        ),
        to(_("Review photos"), address("coach_photo_review_deck")),
        (_("Needed for Crush Connect"), "info"),
    )
    new = shown["luxid_unmet_new"]
    yield work(
        _("LuxID members not met yet"),
        shown["luxid_unmet_count"],
        _(
            "Verified with LuxID, but never at an event and not reached on a call yet. Say hello and invite them to an event."
        ),
        to(_("Open list"), address("coach_luxid_unmet")),
        (_("Already verified"), "success"),
        new
        and (
            numbered(
                "%(n)s new in the last 30 days",
                "%(n)s new in the last 30 days",
                new,
                "n",
            ),
            "info",
        ),
    )
    if shown["badges_enabled"]:
        yield work(
            _("Optional badges"),
            shown["badge_count"],
            _(
                "Verified Crush Connect members no coach has met in person yet. Opens the optional video badge queue."
            ),
            to(
                _("Open badges"),
                address("coach_verification_channel", work="badges"),
            ),
            (_("Badge only, no access"), "info"),
            not shown["badge_visible"]
            and (_("Members can't see the badge yet"), "warning"),
        )


def _at_the_door(shown, work):
    event = shown["next_event"]
    if event:
        words = _(
            "Unverified members booked on %(title)s (%(date)s). Scan at the door for instant check-in, or use the unified verification workspace beforehand."
        ) % {
            "title": event.title,
            "date": local(event.date_time, "D j M, H:i"),
        }
        go_on = to(_("Open check-in"), address("coach_event_checkin", event.pk))
    else:
        words = _(
            "No upcoming event right now. Open past or future events for door check-in, or verify members in the unified verification workspace."
        )
        go_on = to(_("All events"), address("coach_event_list"))
    return work(
        _("At an event"),
        shown["door_count"] if event else None,
        words,
        go_on,
        (_("Seen in person"), "success"),
        (_("Opens Connect Week"), "success"),
        (_("Scan their QR code at the door"), "info"),
    )


# --------------------------------------------------------------------------
# Members who are not verified
# --------------------------------------------------------------------------


@coach_screen("coach_unverified_profiles")
def unverified(request, shown):
    kept = {
        "q": shown["query"],
        "status": shown["status_filter"],
        "signal": shown["signal_filter"],
        "sort": shown["sort_mode"],
    }
    profiles = shown["profiles"]
    return page(
        _("Unverified Profiles"),
        heading(_("Unverified Profiles")),
        text(_("Review photos, arrange a call, then record the outcome."), quiet=True),
        fold(
            " · ".join([_("Filter"), *_chosen(shown)]),
            find(
                request,
                _("Apply"),
                question_json(
                    "q", "text", _("Search"), kept["q"], hint=_("Name or email")
                ),
                question_json(
                    "signal",
                    "select",
                    _("Signal"),
                    kept["signal"] or "",
                    options=shown["signal_chips"],
                    hint=_("Any"),
                ),
                question_json(
                    "sort",
                    "select",
                    _("Sort"),
                    kept["sort"],
                    options=[
                        {"value": value, "label": str(label)}
                        for value, label in shown["sort_choices"].items()
                    ],
                ),
                status=kept["status"],
            ),
        ),
        tabs(
            *(
                tab(
                    chip["label"],
                    address(
                        "coach_unverified_profiles",
                        **{k: v for k, v in kept.items() if v and k != "status"},
                        status=chip["value"],
                    ),
                    chip["value"] == kept["status"],
                    chip["count"],
                )
                for chip in shown["status_chips"]
            )
        ),
        text(
            numbered(
                "%(counter)s profile waiting",
                "%(counter)s profiles waiting",
                shown["total_count"],
            )
        ),
        *(_unverified_member(request, shown, profile) for profile in profiles),
        *pager(request, shown["page_obj"]),
        not profiles
        and notice(
            _("Nothing waiting here"),
            (
                _("No unverified profile matches these filters.")
                if shown["has_filters"]
                else _("Every active profile is verified.")
            ),
            shown["has_filters"]
            and to(_("Clear"), address("coach_unverified_profiles"), instead=True),
        ),
    )


def _chosen(shown):
    """The filters that are on, for the title of the closed form."""
    for chip in shown["signal_chips"]:
        if chip["value"] == shown["signal_filter"]:
            yield str(chip["label"])
    yield str(shown["sort_choices"].get(shown["sort_mode"], ""))


def _unverified_member(request, shown, profile):
    user = profile.user
    can_call = (
        profile.phone_verified
        and profile.phone_number
        and profile.verification_status != "rejected"
    )
    action = getattr(profile, "workspace_action", None)
    submission = profile.latest_submission
    lines = [
        contact_words(profile.last_contact),
        submission
        and _("Latest submission: %(status)s")
        % {"status": submission.get_status_display()},
        _("Updated %(age)s ago") % {"age": timesince(profile.updated_at)},
    ]
    return panel(
        profile.display_name or user.email,
        text(" · ".join(filter(None, [str(profile.age_display or ""), user.email]))),
        labels(*_why_unverified(profile)),
        profile.upcoming_events
        and tools(
            *(
                to(
                    event_label(seat.event),
                    address("coach_event_checkin", seat.event_id),
                )
                for seat in profile.upcoming_events
            )
        ),
        text("\n".join(filter(None, lines)), quiet=True),
        can_call and _who_is_on_it(profile),
        buttons(
            can_call
            and profile.claim.claimable
            and tell(
                request,
                _("Take & review") if profile.photo_1 else _("Take this member"),
                address("coach_verify_workspace_claim", profile.pk),
            ),
            {**workspace_link(profile, action), "look": "second"},
        ),
        can_call
        and (profile.claim.mine or profile.claim.claimable)
        and getattr(action, "step", None) != "outcome-box"
        and fold(
            _("Log call outcome"),
            _log_call(request, profile, next=shown["current_url"]),
        ),
        photo=_photo_json(request, profile, "photo_1"),
        path=address("coach_member_overview", profile.user_id),
    )


def _log_call(request, profile, **data):
    where = address("coach_unverified_log_call", profile.pk)
    return tools(
        tell(request, _("Reached"), where, outcome="reached", **data),
        tell(request, _("No answer"), where, outcome="no_answer", **data),
    )


def _why_unverified(profile):
    yield {
        "pending": (_("Pending"), "warning"),
        "incomplete": (_("Incomplete"), "muted"),
        "rejected": (_("Rejected"), "danger"),
    }.get(profile.verification_status)
    if profile.new_signup_deadline:
        age = timesince(profile.user.date_joined)
        if profile.new_signup_overdue:
            words = _("Signed up %(age)s ago · past 72 h") % {"age": age}
        else:
            words = _("Signed up %(age)s ago · %(left)s left to call") % {
                "age": age,
                "left": timeuntil(profile.new_signup_deadline),
            }
        yield words, "danger" if profile.new_signup_overdue else "success"
    if profile.attended_count:
        yield (
            numbered(
                "%(counter)s event attended",
                "%(counter)s events attended",
                profile.attended_count,
            ),
            "warning",
        )
    if not profile.photo_1:
        yield _("No photo"), "danger"
    if profile.has_luxid:
        yield _("LuxID linked"), "info"
    if profile.sig_premium:
        yield _("Premium"), "info"
    if not profile.sig_owned:
        yield _("No coach owns it"), "muted"
    if profile.assigned_coach:
        yield coach_words(profile.assigned_coach), "muted"


def coach_words(coach):
    return f"{_('Coach')}: {coach.user.first_name or coach.user.username}"


def _who_is_on_it(profile):
    claim = profile.claim
    if claim.kind == "premium_other":
        name = {"name": claim.coach.user.first_name}
        return chips([_("Premium · %(name)s") % name])
    if claim.kind == "taken":
        name = {"name": claim.coach.user.first_name}
        return chips([_("%(name)s is on it") % name])
    if claim.kind == "mine":
        return labels(
            (_("Yours"), "success"), (invite_words(profile.invite) or "", "info")
        )
    return None


# --------------------------------------------------------------------------
# Members with LuxID whom no coach has met
# --------------------------------------------------------------------------


@coach_screen("coach_luxid_unmet")
def luxid_members(request, shown):
    query, show, profiles = shown["query"], shown["show"], shown["profiles"]
    return page(
        _("LuxID members not met yet"),
        heading(_("LuxID members not met yet")),
        text(
            _(
                "They are already verified, so this is a welcome call, not a check. A member leaves this list once a coach reaches them or they check in at an event."
            ),
            quiet=True,
        ),
        find(
            request,
            _("Search"),
            question_json("q", "text", _("Search"), query, hint=_("Name or email")),
            show=show if show != "all" else "",
        ),
        tabs(
            *(
                tab(
                    chip["label"],
                    address(
                        "coach_luxid_unmet",
                        show=chip["value"],
                        **({"q": query} if query else {}),
                    ),
                    chip["value"] == show,
                    chip["count"],
                )
                for chip in shown["chips"]
            )
        ),
        profiles
        and text(
            numbered(
                "%(counter)s member, most recently verified first",
                "%(counter)s members, most recently verified first",
                shown["total_count"],
            )
        ),
        *(_luxid_member(request, shown, profile) for profile in profiles),
        *pager(request, shown["page_obj"]),
        not profiles
        and notice(
            _("LuxID members not met yet"),
            (
                _("No member matches this view.")
                if query or show != "all"
                else _("A coach has met or called every LuxID member.")
            ),
        ),
    )


def _luxid_member(request, shown, profile):
    where = address("coach_luxid_log_contact", profile.pk)

    def log(button, outcome):
        return tell(request, button, where, outcome=outcome, next=shown["current_url"])

    lines = [
        ", ".join(map(str, profile.language_labels)),
        profile.location,
        profile.tel_href and str(profile.phone_number),
    ]
    contact = (
        [
            tools(
                to(_("Call"), profile.tel_href),
                to(_("SMS"), profile.sms_href),
                profile.whatsapp_url and to("WhatsApp", profile.whatsapp_url),
            ),
            fold(
                _("Log what happened"),
                tools(
                    log(_("Reached"), "reached"),
                    log(_("No answer"), "no_answer"),
                    log(_("SMS sent"), "sms_sent"),
                    profile.whatsapp_url and log(_("WhatsApp sent"), "whatsapp_sent"),
                ),
            ),
        ]
        if profile.tel_href
        else [text(_("No verified phone number"), quiet=True)]
    )
    return panel(
        " · ".join(
            filter(None, [profile.display_name, str(profile.age_display or "")])
        ),
        text(" · ".join(filter(None, lines))),
        labels(
            profile.approved_at
            and (
                _("Verified %(age)s ago") % {"age": timesince(profile.approved_at)},
                "success",
            ),
            profile.in_connect and (_("In Crush Connect"), "info"),
            profile.assigned_coach and (coach_words(profile.assigned_coach), "muted"),
        ),
        profile.upcoming_events
        and tools(
            *(
                to(
                    event_label(seat.event),
                    address("coach_event_checkin", seat.event_id),
                )
                for seat in profile.upcoming_events
            )
        ),
        text(contact_words(profile.last_contact), quiet=True),
        *contact,
        photo=_photo_json(request, profile, "photo_1"),
        path=address("coach_member_overview", profile.user_id),
    )


# --------------------------------------------------------------------------
# My members
# --------------------------------------------------------------------------


@coach_screen("coach_members")
def members(request, shown):
    found = shown["members"]
    if not found:
        return page(
            _("My Members"),
            notice(
                _("No approved members yet"),
                _("Members will appear here once you approve their profiles."),
            ),
        )
    return page(
        _("My Members"),
        heading(f"{_('My Members')} · {shown['total_members']}"),
        *(_my_member(request, profile) for profile in found),
        *pager(request, shown["page_obj"]),
    )


def _my_member(request, profile):
    path = address("coach_member_overview", profile.user_id)
    missing = ", ".join(map(str, profile.missing_fields))
    age = f"{profile.age} {_('years')}" if profile.age else ""
    return panel(
        profile.display_name,
        text(age),
        labels(
            (profile.get_membership_tier_display(), "info"),
            (
                (_("Match ready"), "success")
                if profile.match_ready
                else (_("Incomplete"), "warning")
            ),
        ),
        not profile.match_ready and text(f"{_('Missing:')} {missing}", quiet=True),
        tools(
            to(_("Matches"), address("coach_member_matches", profile.user_id)),
            to(_("Profile"), path),
        ),
        photo=_photo_json(request, profile, "photo_1"),
        path=path,
    )
