"""Which members go together, as screens of the member app: the matches after an event,
the introductions of a coach and what the scores say. See ``api_member_app_coach``."""

from django.template.defaultfilters import date as date_words
from django.template.defaultfilters import truncatechars
from django.utils import timezone
from django.utils.timesince import timesince
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from .api_member_app_coach import (
    address,
    coach_screen,
    coach_ways,
    find,
    local,
    pager,
)
from .api_member_app_connect import _photo_json
from .api_member_app_form import question_json, section_json
from .api_member_app_screens import (
    act,
    buttons,
    card,
    facts,
    fold,
    form,
    heading,
    labels,
    notice,
    page,
    panel,
    people,
    person,
    row,
    rows,
    tab,
    tabs,
    text,
    tile,
    tiles,
    to,
    tools,
)
from .api_member_app_screens_coach_events import sign

# Their old addresses.
coach_ways("coach_connections", "coach_event_matches")


def _somebody(request, profile, *about, name=None, path=True):
    """A row about a member. A tap opens what a coach knows about them."""
    return person(
        {
            "id": profile.user_id,
            "name": " ".join(
                filter(None, [name or profile.display_name, sign(profile.gender)])
            ),
            "photos": list(filter(None, [_photo_json(request, profile, "photo_1")])),
        },
        " · ".join(str(words) for words in about if words),
        address("coach_member_overview", profile.user_id) if path else None,
    )


def _years(profile):
    return profile.age and f"{profile.age} {_('years')}"


def _moment(moment):
    return local(moment, "M j, g:i A")


def _day_and_time(moment):
    return date_words(timezone.localtime(moment), "DATETIME_FORMAT")


# --------------------------------------------------------------------------
# After an event
# --------------------------------------------------------------------------


@coach_screen("coach_matches")
def matches(request, shown):
    event, query = shown["event"], shown["query"]
    chat = shown["chat_filter"]
    counted = shown["counters"]
    kept = {"event": shown["event_id"], "q": query}
    kept = {name: value for name, value in kept.items() if value}
    found = shown["page_obj"]
    chats = {
        "all": _("All"),
        "chatting": _("Chatting"),
        "silent": _("No messages yet"),
        "date": _("Date planned"),
    }
    stats = shown["event_stats"]
    return page(
        _("Matches"),
        heading(f"{_('Matches')} · {event.title}" if event else _("Matches")),
        text(
            _(
                "Members who matched after an event, for all coaches. Read-only: you "
                "see who matched and how the conversation is going, never the messages."
            ),
            quiet=True,
        ),
        tiles(
            tile(counted["matches"], _("Matches")),
            tile(counted["chatting"], _("Chatting")),
            tile(counted["silent"], _("No messages yet")),
            tile(counted["dates"], _("Date planned")),
        ),
        stats
        and text(
            _(
                "At this event: %(swipers)s members swiped, %(swipes)s swipes, "
                "%(likes)s likes."
            )
            % {name: stats[name] for name in ("swipers", "swipes", "likes")}
        ),
        tabs(
            *(
                tab(words, address("coach_matches", chat=name, **kept), name == chat)
                for name, words in chats.items()
            )
        ),
        find(
            request,
            _("Filter"),
            question_json("q", "text", _("Search a name"), query),
            question_json(
                "event",
                "select",
                "",
                shown["event_id"],
                options=[
                    {
                        "value": str(item.pk),
                        "label": f"{truncatechars(item.title, 30)} "
                        f"({local(item.date_time, 'M j')})",
                    }
                    for item in shown["events_with_matches"]
                ],
                hint=_("All events"),
            ),
            chat=chat,
        ),
        *(_match(request, match) for match in found),
        not found.object_list
        and text(
            _("No matches for these filters.")
            if query or event or chat != "all"
            else _("No matches yet.")
        ),
        *pager(request, found),
    )


def _match(request, match):
    def side(user, name, onboarded):
        return _somebody(
            request,
            user.crushprofile,
            onboarded and onboarded.user.first_name,
            name=truncatechars(name, 20),
            path=False,
        )

    count = match.message_count
    if count:
        last = _("Last message %(when)s ago") % {
            "when": timesince(match.last_message_at)
        }
        written = ngettext("%(count)s message", "%(count)s messages", count)
        written = f"{written % {'count': count}} · {last}"
    else:
        written = _("No messages yet")
    event = match.event
    return panel(
        "",
        people(
            [
                side(
                    match.requester,
                    match.requester_display_name,
                    match.requester_onboarding_coach,
                ),
                side(
                    match.recipient,
                    match.recipient_display_name,
                    match.recipient_onboarding_coach,
                ),
            ]
        ),
        text(_("Matched %(when)s ago") % {"when": timesince(match.matched_at)}),
        labels(
            match.flow != "swipe" and (_("Coach introduction"), "info"),
            match.date_planned and (_("Date planned"), "success"),
            match.chat_closed
            and not match.date_planned
            and (_("Chat closed"), "muted"),
        ),
        text(written, quiet=True),
        text(
            (
                _("Crush Connect chat")
                if match.chat_place == "connect"
                else _("Connection chat")
            ),
            quiet=True,
        ),
        tools(
            to(
                f"{truncatechars(event.title, 30)} · {local(event.date_time, 'M j')}",
                address("coach_matches", event=event.pk),
                instead=True,
            )
        ),
    )


# --------------------------------------------------------------------------
# An introduction
# --------------------------------------------------------------------------


@coach_screen("coach_connection_review")
def connection(request, shown, connection_id):
    pair = shown["connection"]
    return page(
        _("Review Connection"),
        heading(_("Review Connection")),
        *_the_two(request, shown, pair),
        panel(
            _("%(name)s's Note") % {"name": pair.requester.first_name},
            text(_note(shown, pair)),
        ),
        panel(
            _("Consent Status"),
            facts(
                *(
                    (
                        f"{user.first_name} {_('consents')}",
                        _("Yes") if agrees else _("Not yet"),
                    )
                    for user, agrees in (
                        (pair.requester, pair.requester_consents_to_share),
                        (pair.recipient, pair.recipient_consents_to_share),
                    )
                )
            ),
        ),
        *_start(request, pair),
        *(_lead(request, shown, pair) if shown["is_crush_lead"] else []),
        shown["show_facilitation"] and _introduction(request, shown, pair),
        *(_conversation(request, shown, pair) if shown["show_conversation"] else []),
        panel(
            _("Timeline"),
            facts(
                *(
                    (words, moment and _moment(moment))
                    for words, moment in (
                        (_("Connection requested"), pair.requested_at),
                        (_("Response received"), pair.responded_at),
                        (_("Coach approved"), pair.coach_approved_at),
                        (_("Introduction made"), pair.shared_at),
                    )
                )
            ),
        ),
    )


def _the_two(request, shown, pair):
    states = {
        "accepted": (_("Needs Review"), "warning"),
        "coach_reviewing": (_("Reviewing"), "info"),
        "coach_approved": (_("Approved"), "success"),
        "shared": (_("Introduction made"), "success"),
    }
    is_mutual = shown["is_mutual"] and not shown["is_crush_lead"]
    yield people(
        _somebody(request, profile, _years(profile))
        for profile in (shown["requester_profile"], shown["recipient_profile"])
        if profile
    )
    if shown["is_mutual_crush"]:
        yield card(
            _("Mutual crush!"),
            _("They declared too — coordinate with their coach before introducing."),
        )
    yield labels(
        not shown["is_mutual_crush"]
        and ((_("Mutual"), "success") if is_mutual else (_("One-way"), "muted")),
        states.get(pair.status),
    )
    event = pair.event
    yield text(
        " · ".join(
            filter(
                None,
                [
                    f"{_('Connection requested')} {timesince(pair.requested_at)} {_('ago')}",
                    pair.assigned_coach
                    and f"{_('Assigned to')} {pair.assigned_coach.user.first_name}",
                ],
            )
        ),
        quiet=True,
    )
    yield tools(
        to(
            f"{event.title} · {local(event.date_time, 'D, M j, Y')}",
            address("coach_event_detail", event.pk),
        )
    )


def _note(shown, pair):
    if not shown["show_requester_note"]:
        return _("Claim this lead to read the note.")
    return f'"{pair.requester_note}"' if pair.requester_note else _("No note provided.")


def _start(request, pair):
    if pair.status != "accepted":
        return
    if pair.assigned_coach:
        yield card(
            _("Ready to start reviewing"),
            _(
                "Begin the review process to write an introduction and facilitate this "
                "connection."
            ),
            "info",
            act(request, _("Start Review"), action="start_review"),
        )
    else:
        yield card(
            _("This connection is unassigned"),
            _("Claim this connection to start the review and facilitation process."),
            "warning",
            act(request, _("Claim Connection"), action="claim"),
        )


def _lead(request, shown, pair):
    """A "My Crush!" that a coach works on by phone."""
    must_claim = shown["lead_needs_claim"]
    yield heading(_("My Crush! lead"), small=True)
    yield text(_("Call by %(d)s.") % {"d": _day_and_time(pair.call_by)}, quiet=True)
    if must_claim:
        yield card(
            _("This lead has no active coach"),
            _(
                "Claim it to take ownership — the member is still waiting for their call."
            ),
            "warning",
            act(request, _("Claim this lead"), action="claim"),
        )
    if not shown["lead_open"]:
        yield text(_("This lead is closed — no further action is possible."))
        return
    if must_claim:
        yield text(_("Claim this lead to start working it."))
        return
    if pair.status == "pending":
        yield buttons(act(request, _("Start review"), action="crush_start_review"))
    yield from _the_call(request, shown, pair)
    yield from _their_answers(request, shown, pair)


def _the_call(request, shown, pair):
    yield heading(_("The call"), small=True)
    if pair.coach_call_completed_at:
        done = _day_and_time(pair.coach_call_completed_at)
        yield text(_("Completed %(d)s.") % {"d": done})
    else:
        if pair.coach_call_scheduled_at:
            planned = _day_and_time(pair.coach_call_scheduled_at)
            yield text(_("Scheduled for %(d)s.") % {"d": planned})
        yield form(
            [
                section_json(
                    "",
                    "",
                    question_json(
                        "scheduled_at", "datetime", _("Schedule the call"), ""
                    ),
                )
            ],
            act(request, _("Save"), "second", action="crush_schedule_call"),
        )
    choices = shown["call_outcome_choices"]
    yield form(
        [
            section_json(
                "",
                _(
                    "Only “Call completed” closes the 48h SLA — anything else keeps "
                    "the lead in your queue and re-arms the reminder."
                ),
                question_json(
                    "call_outcome",
                    "select",
                    _("Log the outcome"),
                    pair.call_outcome or choices[0][0],
                    options=[
                        {"value": value, "label": str(label)}
                        for value, label in choices
                    ],
                ),
            )
        ],
        act(request, _("Record"), "second", action="crush_complete_call"),
    )


def _their_answers(request, shown, pair):
    is_mine = shown["records_recipient_answer"]
    known = {True: _("Yes"), False: _("Not recorded")}
    yield heading(_("Consent"), small=True)
    yield facts(
        (_("Requester (your call)"), known[pair.requester_consents_to_share]),
        (
            _("Recipient (your call too)") if is_mine else _("Recipient (their coach)"),
            known[pair.recipient_consents_to_share],
        ),
    )

    def answer(words, action, consent):
        look = "second" if consent == "yes" else "danger"
        return act(request, words, look, action=action, consent=consent)

    if not pair.requester_consents_to_share:
        yield buttons(
            answer(_("They consented on the call"), "crush_record_consent", "yes"),
            answer(_("They declined — close the lead"), "crush_record_consent", "no"),
        )
    if is_mine and shown["recipient_answer"]:
        yield text(_("Recipient's answer is recorded and final."), quiet=True)
    elif is_mine:
        yield text(
            _(
                "No separate coach covers the recipient, so you reach out to them and "
                "record their answer here."
            )
        )
        yield buttons(
            answer(_("They said yes"), "crush_record_recipient_consent", "yes"),
            answer(_("They said no"), "crush_record_recipient_consent", "no"),
        )
    if pair.status == "shared":
        yield text(_("Introduction made"))
    elif shown["can_share_now"]:
        yield buttons(act(request, _("Make the introduction"), action="crush_share"))
    else:
        yield text(_("Needs both consents and an approved lead."), quiet=True)


def _introduction(request, shown, pair):
    notes = question_json(
        "coach_notes",
        "text",
        f"{_('Internal Notes')} ({_('only visible to coaches')})",
        pair.coach_notes,
        hint=_("Notes about this connection, observations from the event, etc."),
    )
    words = question_json(
        "coach_introduction",
        "text",
        f"{_('Introduction Message')} ({_('visible to both users')})",
        pair.coach_introduction,
        hint=_(
            "Write a personalized introduction to help break the ice between these two "
            "members..."
        ),
        # A tap writes it into the field.
        options=[
            {
                "value": item["body"],
                "label": f"{item['category_label']} ({item['language'].upper()})",
            }
            for item in shown["intro_templates"]
        ],
    )
    approve = act(
        request,
        _("Approve Connection"),
        ask=(
            _("Approve Connection"),
            _(
                "Approve this connection? Both users will be able to consent to share "
                "contact information."
            ),
            _("Confirm"),
        ),
        action="approve",
    )
    is_open = pair.status not in ("coach_approved", "shared")
    return form(
        [section_json(_("Coach Facilitation"), "", notes, words)],
        act(request, _("Save Notes"), "second", action="save_notes"),
        *([approve] if is_open else []),
    )


def _conversation(request, shown, pair):
    said = [
        row(
            _("Coach") if item.is_coach_message else item.sender.first_name,
            item.message,
            _moment(item.sent_at),
        )
        for item in shown["connection_messages"]
    ]
    yield panel(
        _("Conversation"), rows(*said) or text(_("No messages yet."), quiet=True)
    )
    if pair.status in ("accepted", "coach_reviewing", "coach_approved"):
        yield form(
            [
                section_json(
                    "",
                    "",
                    question_json(
                        "message",
                        "text",
                        _("Send a coach message to help facilitate..."),
                        "",
                        max=500,
                    ),
                )
            ],
            act(request, _("Send"), "second", action="send_message"),
        )


# --------------------------------------------------------------------------
# The other half of a "My Crush!"
# --------------------------------------------------------------------------


@coach_screen("coach_crush_outreach_task")
def outreach(request, shown, connection_id):
    """Like the page, this never says who has the crush."""
    lead, member = shown["connection"], shown["recipient"]
    asking = lead.assigned_coach and lead.assigned_coach.user
    return page(
        _("Recipient outreach"),
        heading(_("Recipient outreach")),
        text(
            _(
                "Your member was named in a My Crush! declaration. Reach out to them "
                "and record their answer here."
            )
        ),
        panel(
            _("Your member"),
            facts(
                (_("Member"), member.get_full_name() or member.username),
                (_("Event"), shown["event"].title),
                (
                    _("Requesting coach"),
                    (
                        (asking.get_full_name() or asking.username)
                        if asking
                        else _("Unassigned")
                    ),
                ),
            ),
            tools(to(_("View Profile"), address("coach_member_overview", member.pk))),
        ),
        card(
            "",
            _(
                "You will learn who declared once both coaches agree the introduction "
                'is going ahead. Speak about "someone from this event" until then.'
            ),
        ),
        heading(_("Record your outreach"), small=True),
        *_outreach_steps(request, shown, lead),
    )


def _outreach_steps(request, shown, lead):
    if not shown["lead_open"]:
        yield text(_("This lead is closed — nothing further is needed from you."))
        return
    is_done = shown["outreach_done"]
    yield panel(
        _("Reached out to member"),
        text(
            (
                _day_and_time(lead.recipient_outreach_at)
                if is_done
                else _("Not recorded yet")
            ),
            quiet=True,
        ),
        not is_done and buttons(act(request, _("Mark done"), action="record_outreach")),
    )
    answers = {
        "consented": _(
            "Consented on %(d)s — the requesting coach has been notified and will "
            "handle the introduction."
        ),
        "declined": _(
            "Declined on %(d)s. Nothing further happens, and the other member is "
            "never told they were refused."
        ),
    }
    if answer := answers.get(shown["response"]):
        when = _day_and_time(lead.recipient_response_at)
        yield panel(_("Their answer"), text(answer % {"d": when}))
        return
    yield panel(
        _("Their answer"),
        text(
            _("Recording an answer is final — it closes your half of this lead."),
            quiet=True,
        ),
        buttons(
            act(request, _("They said yes"), "second", action="record_consent"),
            act(request, _("They said no"), "danger", action="record_decline"),
        ),
    )


# --------------------------------------------------------------------------
# What the scores say
# --------------------------------------------------------------------------


@coach_screen("coach_member_matches")
def member_matches(request, shown, user_id):
    profile, found = shown["profile"], shown["matches"]
    return page(
        profile.display_name,
        people([_somebody(request, profile, _years(profile))]),
        heading(_("Top Matches"), small=True),
        not shown["has_traits"]
        and notice(
            _("No personality traits set"),
            _(
                "This member has not yet set their personality preferences. Matches "
                "will appear once they configure their sought qualities."
            ),
        ),
        shown["has_traits"]
        and not found
        and notice(
            _("No matches yet"),
            _("No compatible matches found for this member at this time."),
        ),
        people(
            _somebody(
                request,
                match["profile"],
                _years(match["profile"]),
                match["display"]["label"],
                f"{match['score_percent']}%",
            )
            for match in found
        ),
        *pager(request, shown["page_obj"]),
    )


@coach_screen("coach_match_pairs")
def match_pairs(request, shown):
    pairs = shown["pairs"]
    return page(
        _("Match Pairs"),
        heading(_("Match Pairs")),
        pairs and labels((shown["total_pairs"], "info")),
        not pairs
        and notice(
            _("No match pairs yet"),
            _(
                "Strong match pairs will appear here once members complete their "
                "personality preferences."
            ),
        ),
        *(_pair(request, pair) for pair in pairs),
        *pager(request, shown["page_obj"]),
    )


def _pair(request, pair):
    def side(profile, coach):
        return _somebody(
            request, profile, profile.age, coach and f"♦ {coach.user.first_name}"
        )

    factors = {
        _("Qualities"): pair["score_qualities"],
        _("Zodiac"): pair["score_zodiac_west"],
        _("Chinese Zodiac"): pair["score_zodiac_cn"],
        _("Language"): pair["score_language"],
        _("Age Fit"): pair["score_age_fit"],
    }
    return panel(
        "",
        people(
            [
                side(pair["profile_a"], pair["coach_a"]),
                side(pair["profile_b"], pair["coach_b"]),
            ]
        ),
        labels(
            (f"{pair['score_percent']}%", "success"), (pair["display"]["label"], "info")
        ),
        fold(
            _("Match factors"),
            facts(*((words, f"{share}%") for words, share in factors.items())),
        ),
    )
