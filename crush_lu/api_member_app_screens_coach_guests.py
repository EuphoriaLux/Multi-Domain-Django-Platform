"""How coaches bring guests to an event, as screens of the member app: invitations
by SMS and by email, and the Connect showcase. See ``api_member_app_coach``."""

from django.core.paginator import Paginator
from django.utils.translation import gettext as _

from .api_member_app_coach import (
    address,
    coach_forms,
    coach_screen,
    find,
    local,
    pager,
    tell,
)
from .api_member_app_connect import _member_json, _photo_json
from .api_member_app_form import (
    choices_json,
    field_json,
    question_json,
    range_json,
    section_json,
)
from .api_member_app_screens import (
    act,
    card,
    chips,
    copy,
    deck,
    facts,
    fold,
    form,
    heading,
    labels,
    notice,
    page,
    panel,
    tab,
    tabs,
    text,
    to,
    tools,
)
from .api_member_app_screens_coach import numbered
from .api_member_app_screens_coach_events import sign

SMS_PER_PAGE = 25

coach_forms("coach_log_event_sms_sent", "coach_log_event_sms_sent_by_profile")


def _when(event):
    """``date:"D, M j, Y \\a\\t g:i A"``"""
    return local(event.date_time, r"D, M j, Y \a\t g:i A")


# --------------------------------------------------------------------------
# Invite members by SMS
# --------------------------------------------------------------------------


@coach_screen("coach_event_sms_invite")
def sms_invites(request, shown, event_id):
    event = shown["event"]
    counts = shown["gender_counts"]
    return page(
        _("SMS Invite"),
        heading(event.title),
        text(_when(event), quiet=True),
        labels(
            (shown["profile_requirement_display"], "info"),
            shown["has_age_filter"]
            and (
                _("Age %(min)s-%(max)s")
                % {"min": shown["min_age"], "max": shown["max_age"]},
                "muted",
            ),
            *(
                (f"{language['flag']} {language['name']}", "muted")
                for language in shown["has_language_filter"]
                and shown["event_languages_display"]
                or ()
            ),
        ),
        facts(
            (_("Total Eligible"), str(shown["total_eligible"])),
            (_("Women"), str(counts["F"])),
            (_("Men"), str(counts["M"])),
            (_("Other"), str(counts["other"])),
            (_("Already Sent"), str(shown["already_sent_count"])),
            (_("Registered"), str(shown["already_registered_count"])),
            (
                _("Cancelled"),
                shown["cancelled_count"] and str(shown["cancelled_count"]),
            ),
        ),
        *(
            _whom_to_write(request, shown)
            if shown["total_eligible"]
            else [notice(_("No eligible profiles with verified phone numbers."))]
        ),
    )


def _whom_to_write(request, shown):
    """The page sorts its rows with a script; here that is part of the address."""
    counts = shown["gender_counts"]
    who = request.GET.get("who", "")
    is_urgent = "urgent" in request.GET

    def at(who, is_urgent):
        query = {"who": who, "urgent": is_urgent and 1}
        return address(
            "coach_event_sms_invite",
            shown["event"].pk,
            **{name: value for name, value in query.items() if value},
        )

    yield tabs(
        *(
            tab(title, at(key, is_urgent), who == key, f"({count})")
            for title, key, count in (
                (_("All"), "", shown["total_eligible"]),
                (f"♀ {_('Women')}", "F", counts["F"]),
                (f"♂ {_('Men')}", "M", counts["M"]),
                (f"⚪ {_('Other')}", "other", counts["other"]),
            )
        )
    )
    yield tools(
        to(
            f"🚨 {_('Last-Minute Mode')}{' ✓' if is_urgent else ''}",
            at(who, not is_urgent),
            instead=True,
        )
    )

    def chosen(rows):
        for row in rows:
            gender = row["gender"] if row["gender"] in ("F", "M") else "other"
            if who in ("", gender):
                yield row

    if is_urgent:
        yield card(
            _("Last-Minute Mode"),
            _(
                "Last-Minute Mode active — SMS buttons use the urgent cancellation "
                "template."
            ),
            "danger",
        )
        if shown["waitlisted_profiles"]:
            yield heading(f"🚨 {_('Priority: Waitlisted')}", small=True)
            yield text(
                _(
                    "These candidates registered but are on the waitlist — contact "
                    "them first when a spot opens."
                ),
                quiet=True,
            )
        for row in chosen(shown["waitlisted_profiles"]):
            yield _to_write(request, shown, row, is_urgent)

    submitted = list(chosen(shown["submitted_profiles"]))
    rows = [*submitted, *chosen(shown["unsubmitted_profiles"])]
    # Hundreds of members are too much for one screen of a phone.
    part = Paginator(rows, SMS_PER_PAGE).get_page(request.GET.get("page"))
    here = part.start_index() - 1
    for number, row in enumerate(part, here):
        if number == here or number == len(submitted):
            yield from (
                _submitted_ones(shown)
                if number < len(submitted)
                else _all_the_others(shown)
            )
        yield _to_write(request, shown, row, is_urgent)
    yield from pager(request, part)


def _submitted_ones(shown):
    yield heading(f"{_('Submitted Profiles')} {shown['submitted_count']}", small=True)
    yield text(
        _("These profiles have been submitted and are pending review."), quiet=True
    )


def _all_the_others(shown):
    words = {
        "approved": _(
            "Approved profiles with verified phone numbers matching event criteria."
        ),
        "coach_assigned": _(
            "Members with an assigned coach (not a paid-Premium check), matching "
            "event criteria."
        ),
        "unverified": _(
            "These users have a verified phone number but have not completed their "
            "profile yet. Sending an SMS invite may encourage them to finish."
        ),
    }
    others = _("Profiles with verified phone numbers matching event criteria.")
    yield heading(f"{shown['pool_label']} {shown['unsubmitted_count']}", small=True)
    yield text(words.get(shown["profile_requirement"], others), quiet=True)


def _to_write(request, shown, row, is_urgent):
    profile = row["profile"]
    event = shown["event"]
    coach = row["assigned_coach"]
    last_active = row.get("last_active")
    sms = to(
        f"{_('Open SMS')} 🚨" if is_urgent else _("Open SMS"),
        row["sms_uri_last_minute" if is_urgent else "sms_uri"],
    )
    submission = row["submission"]
    sent = (
        address("coach_log_event_sms_sent", event.pk, submission.pk)
        if submission
        else address("coach_log_event_sms_sent_by_profile", event.pk, profile.pk)
    )
    is_sent = row["already_sent"]
    return panel(
        f"{row['display_name']} {sign(row['gender']) or '⚪'}",
        text(
            " · ".join(
                filter(
                    None,
                    [
                        str(profile.phone_number),
                        row["language"],
                        row["age"] and f"{row['age']}y",
                    ],
                )
            )
        ),
        labels(
            {
                "pending": (_("Pending"), "warning"),
                "recontact_coach": (_("Recontact"), "warning"),
                "waitlist": (_("Waitlisted"), "warning"),
            }.get(row["status"]),
            row["already_registered"]
            and row["status"] != "waitlist"
            and (_("Registered"), "success"),
            is_sent and (_("Sent"), "success"),
            coach and (coach.user.first_name, "muted"),
        ),
        last_active
        and text(
            f"{_('Last active:')} {local(last_active, 'DATE_FORMAT')}", quiet=True
        ),
        tools(
            (is_urgent or not is_sent) and sms,
            not is_sent and tell(request, _("Log Sent"), sent),
        ),
        photo=_photo_json(request, profile, "photo_1"),
    )


# --------------------------------------------------------------------------
# Invitations to a private event
# --------------------------------------------------------------------------


@coach_screen("coach_manage_invitations")
def invitations(request, shown, event_id):
    event = shown["event"]
    asking = shown["pending_approvals"]
    approved = shown["approved_guests"]
    waiting = shown["pending_invitations"]
    rejected = shown["rejected_guests"]
    return page(
        _("Manage Invitations"),
        heading(_("Manage Private Invitations")),
        text(event.title),
        text(
            f"{local(event.date_time, r'F j, Y \a\t g:i A')} | {event.location}",
            quiet=True,
        ),
        facts(
            (_("Total Invitations"), str(len(shown["invitations"]))),
            (_("Pending Approval"), str(len(asking))),
            (_("Approved"), str(len(approved))),
            (_("Not Accepted"), str(len(waiting))),
        ),
        form(
            [
                section_json(
                    _("Send New Invitation"),
                    "",
                    question_json("first_name", "text", _("First Name *"), "", max=100),
                    question_json("last_name", "text", _("Last Name *"), "", max=100),
                    question_json("email", "email", _("Email Address *"), ""),
                )
            ],
            act(request, _("Send"), action="send_invitation"),
        ),
        *_group(
            asking,
            "Pending Approval (%(counter)s)",
            "Pending Approvals (%(counter)s)",
            lambda guest: _asks_to_come(request, guest),
        ),
        *_group(
            approved,
            "Approved Guests (%(counter)s)",
            "Approved Guests (%(counter)s)",
            _approved,
        ),
        *_group(
            waiting,
            "Sent Invitations (%(counter)s)",
            "Sent Invitations (%(counter)s)",
            lambda guest: _not_accepted(request, guest),
        ),
        *_group(
            rejected, "Rejected (%(counter)s)", "Rejected (%(counter)s)", _rejected
        ),
        not shown["invitations"]
        and notice(
            _("No Invitations Yet"),
            _("Send your first invitation using the form above!"),
        ),
    )


def _group(guests, singular, plural, build):
    if guests:
        yield heading(numbered(singular, plural, len(guests)), small=True)
    for guest in guests:
        yield panel(
            f"{guest.guest_first_name} {guest.guest_last_name}",
            text(guest.guest_email, quiet=True),
            *build(guest),
        )


def _at(moment):
    return moment and local(moment, "M j, Y g:i A")


def _asks_to_come(request, guest):
    names = {"first_name": guest.guest_first_name, "last_name": guest.guest_last_name}
    yield labels((_("Pending"), "warning"))
    yield text(f"{_('Accepted')} {_at(guest.accepted_at)}", quiet=True)
    yield tools(
        act(
            request,
            _("Approve"),
            ask=(_("Approve"), _("Approve this guest?"), _("Approve")),
            action="approve_guest",
            invitation_id=guest.pk,
        )
    )
    sure = _(
        "Are you sure you want to reject <strong>%(first_name)s "
        "%(last_name)s</strong>?"
    )
    yield fold(
        _("Reject"),
        form(
            [
                section_json(
                    "",
                    sure.replace("<strong>", "").replace("</strong>", "") % names,
                    question_json(
                        "rejection_notes",
                        "text",
                        _("Rejection Notes (Optional)"),
                        "",
                        hint=_("Internal notes about this decision..."),
                    ),
                )
            ],
            act(
                request,
                _("Reject Guest"),
                "danger",
                action="reject_guest",
                invitation_id=guest.pk,
            ),
        ),
    )


def _approved(guest):
    yield text(f"{_('Approved')} {_at(guest.approved_at) or ''}", quiet=True)
    yield guest.created_user_id and text(
        f"{_('User ID:')} {guest.created_user_id}", quiet=True
    )


def _not_accepted(request, guest):
    url = request.build_absolute_uri(
        address("invitation_landing", guest.invitation_code)
    )
    yield labels((_("Sent"), "info"))
    yield text(f"{_('Invitation Link:')} {url}")
    yield tools(copy(_("Copy Link"), url))


def _rejected(guest):
    yield labels((_("Rejected"), "danger"))
    yield guest.approval_notes and text(
        f"{_('Notes:')} {guest.approval_notes}", quiet=True
    )


# --------------------------------------------------------------------------
# Connect showcase: a guest swipes on the coach's phone
# --------------------------------------------------------------------------


@coach_screen("coach_connect_showcase")
def showcase(request, shown, event_id):
    head = heading(_("Connect Showcase")), text(shown["event"].title, quiet=True)
    if shown["deck"] is None:
        return page(
            _("Connect Showcase"),
            *head,
            text(
                _(
                    "Set the filters, then hand your phone to the guest. They swipe "
                    "right if someone could fit and left if not. Nothing is saved and "
                    "no member is notified."
                )
            ),
            _whom_to_show(request, shown["form"]),
        )
    filters = f"{request.website_path}?{shown['filters_query']}"
    change = to(_("Change filters"), filters, "second", instead=True)
    if not shown["deck"]:
        return page(
            _("Connect Showcase"),
            *head,
            notice(_("No Crush Connect member matches these filters."), "", change),
        )
    return page(
        _("Connect Showcase"),
        text(
            numbered(
                "%(counter)s member matches",
                "%(counter)s members match",
                shown["pool_size"],
            ),
            quiet=True,
        ),
        deck(
            [_to_swipe(request, user) for user in shown["deck"]],
            yes=_("Could fit"),
            no=_("Not for me"),
            undo=_("Undo"),
            progress=_("Card {current} of {total}"),
            summary=_("{count} of {total} could fit"),
            end=_("Nothing from this round was saved."),
            actions=[to(_("Shuffle again"), f"{filters}&show=1", instead=True), change],
        ),
        tools(change),
    )


def _whom_to_show(request, asked):
    def choices(name, kind, first=(), **more):
        field = asked.fields[name]
        options = [*first, *choices_json(field)]
        return field_json(asked, name, kind, field.label, options=options, **more)

    shown = find(
        request,
        _("Show candidates"),
        choices("genders", "choices", help=_("Leave empty to show everyone.")),
        range_json(asked, "age", _("Age"), 18, 99),
        choices("languages", "choices", help=_("Leave empty for any language.")),
        show=1,
    )
    shown["sections"].append(
        section_json(
            _("About the guest (optional)"),
            _(
                "Shows only members who are open to someone of this gender and age, so "
                "a right swipe can go both ways."
            ),
            choices(
                "guest_gender",
                "choice",
                first=[{"value": "", "label": _("Not specified")}],
            ),
            field_json(
                asked, "guest_age", "number", asked.fields["guest_age"].label, max=2
            ),
        )
    )
    shown["submit"]["look"] = None
    return shown


def _to_swipe(request, user):
    """``crush_connect/_candidate_card.html`` as a guest may see it."""
    profile = user.crushprofile
    membership = user.crush_connect_membership
    who = _member_json(request, user, public_view=True)
    if not who["languages"] and not who["interests"]:
        # Who did not fill in the Connect part has them from the events.
        who["languages"] = [code.upper() for code in profile.event_languages or ()]
        who["interests"] = [item.label for item in profile.event_interest_chips[:3]]
    return who, [
        membership.relationship_goal
        and labels((membership.get_relationship_goal_display(), "info")),
        text(
            "\n".join(
                f"“{asked.question.text}”" for asked in membership.active_gate_questions
            )
        ),
        chips(
            [
                membership.lifestyle_energy
                and membership.get_lifestyle_energy_display(),
                membership.lifestyle_social
                and membership.get_lifestyle_social_display(),
                membership.lifestyle_pace and membership.get_lifestyle_pace_display(),
            ],
            "muted",
        ),
    ]
