"""What belongs to the coaches themselves as screens of the member app: their
settings and profile, the reviews they did and the team. See
``api_member_app_coach``."""

from datetime import timedelta

from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.timesince import timesince
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from .api_member_app import _refused
from .api_member_app_coach import (
    address,
    ask,
    coach_forms,
    coach_screen,
    find,
    local,
    pager,
    person_name,
    tell,
)
from .api_member_app_connect import _photo_json
from .api_member_app_form import choices_json, errors_text, question_json, section_json
from .api_member_app_screens import (
    act,
    bar,
    card,
    done,
    facts,
    fold,
    follow,
    form,
    go_to,
    heading,
    labels,
    notice,
    page,
    panel,
    photo_choice,
    said,
    screen,
    text,
    to,
    tools,
)

# --------------------------------------------------------------------------
# Two older pages. The app has one place for each: the list of members who are
# not verified, and the workspace of a member.
# --------------------------------------------------------------------------


@coach_screen("coach_profiles")
def old_queue(request, shown):
    return go_to(address("coach_unverified_profiles"))


@coach_screen("coach_review_profile")
def old_review(request, shown, submission_id):
    return go_to(address("coach_verify_workspace", shown["profile"].pk))


# --------------------------------------------------------------------------
# Reviews and sessions of the past
# --------------------------------------------------------------------------


def decision(submission):
    return {
        "approved": (_("Approved"), "success"),
        "rejected": (_("Rejected"), "danger"),
        "revision": (_("Revision"), "warning"),
        "recontact_coach": (_("Recontact"), "info"),
    }.get(submission.status)


def choice(name, label, chosen, *options):
    """A question with a list of ``(value, words)``."""
    return question_json(
        name,
        "select",
        label,
        chosen,
        options=[{"value": value, "label": str(words)} for value, words in options],
    )


def _day(name, label, chosen):
    today = timezone.localdate()
    return question_json(
        name,
        "date",
        label,
        chosen,
        first=(today - timedelta(days=5 * 365)).isoformat(),
        last=today.isoformat(),
    )


@coach_screen("coach_verification_history")
def history(request, shown):
    reviews = shown["page_obj"]
    return page(
        _("Verification History"),
        heading(_("Verification History")),
        text(f"{shown['total_count']} {_('total reviews')}", quiet=True),
        fold(
            _("Filter"),
            find(
                request,
                _("Filter"),
                choice(
                    "status",
                    _("Status"),
                    shown["status_filter"],
                    ("all", _("All")),
                    ("approved", _("Approved")),
                    ("rejected", _("Rejected")),
                    ("revision", _("Revision")),
                    ("recontact_coach", _("Recontact")),
                ),
                choice(
                    "gender",
                    _("Gender"),
                    shown["gender_filter"],
                    ("all", _("All")),
                    ("F", _("Female")),
                    ("M", _("Male")),
                    ("other", _("Other")),
                ),
                _day("date_from", _("From"), shown["date_from"]),
                _day("date_to", _("To"), shown["date_to"]),
            ),
        ),
        *(_past_review(request, submission) for submission in reviews),
        *pager(request, reviews),
        not reviews and notice(_("No reviews match your filters."), ""),
    )


def _past_review(request, submission):
    profile = submission.profile
    when = submission.reviewed_at and local(submission.reviewed_at, "M j, Y g:i A")
    return panel(
        profile.display_name,
        labels(decision(submission)),
        text(
            " · ".join(filter(None, [str(profile.get_gender_display()), when])),
            quiet=True,
        ),
        photo=_photo_json(request, profile, "photo_1"),
        path=address("coach_member_overview", profile.user_id),
    )


@coach_screen("coach_sessions")
def sessions(request, shown):
    found = shown["sessions"]
    return page(
        _("Coach Sessions"),
        heading(_("Coach Sessions")),
        *map(_session, found),
        not found and notice(_("No coaching sessions recorded yet."), ""),
    )


def _session(session):
    lines = [
        session.scheduled_at
        and _("Scheduled: %(scheduled_at)s")
        % {"scheduled_at": local(session.scheduled_at, "M j, Y g:i A")},
        session.completed_at
        and _("Completed: %(completed_at)s")
        % {"completed_at": local(session.completed_at, "M j, Y g:i A")},
    ]
    return panel(
        person_name(session.user),
        labels((session.get_session_type_display(), "info")),
        text("\n".join(filter(None, lines)), quiet=True),
        session.notes and facts((_("Notes:").rstrip(" :"), session.notes)),
    )


# --------------------------------------------------------------------------
# The team
# --------------------------------------------------------------------------

coach_forms("api_coach_claim_submission")


def claim(request, submission_id, button=None):
    """A button that makes a waiting member this coach's own."""
    return tell(
        request,
        button or _("Claim"),
        reverse("api_coach_claim_submission"),
        submission_id=submission_id,
    )


@coach_screen("coach_team_stats")
def team(request, shown):
    waiting, moves = shown["unassigned_submissions"], shown["suggestions"]
    count = shown["unassigned_count"]
    return page(
        _("Team Stats"),
        heading(_("Coach Team Stats")),
        text(_("Team performance overview and workload balancing"), quiet=True),
        *map(_colleague, shown["coach_data"]),
        waiting
        and heading(
            ngettext(
                "%(counter)s Unassigned Submission",
                "%(counter)s Unassigned Submissions",
                count,
            )
            % {"counter": count},
            small=True,
        ),
        *(
            panel(
                submission.profile.display_name,
                text(
                    f"{_('Submitted')}: {timesince(submission.submitted_at)} {_('ago')}",
                    quiet=True,
                ),
                (
                    tools(claim(request, submission.pk))
                    if shown["can_claim"]
                    else labels((_("At capacity"), "muted"))
                ),
            )
            for submission in waiting
        ),
        moves and heading(f"{_('Suggested Reassignments')} · {len(moves)}", small=True),
        moves
        and text(
            _(
                "Based on language matching and workload balancing. Claim profiles suggested for you."
            ),
            quiet=True,
        ),
        *(
            panel(
                move["profile_display_name"],
                text(f"{move['current_coach_name']} → {move['suggested_coach_name']}"),
                text(move["reason"], quiet=True),
                move["is_claimable"]
                and shown["can_claim"]
                and tools(claim(request, move["submission_id"])),
            )
            for move in moves
        ),
        not (waiting or moves)
        and notice(
            _("All balanced"),
            _(
                "No unassigned submissions and no redistribution suggestions. The team workload looks good!"
            ),
        ),
    )


def _colleague(numbers):
    languages = [f"{item['flag']} {item['name']}" for item in numbers["languages"]]
    average = numbers["avg_review_time"]
    return panel(
        person_name(numbers["coach"].user),
        labels(
            numbers["is_current"] and (_("You"), "accent"),
            numbers["is_overloaded"] and (_("Overloaded"), "danger"),
        ),
        bar(
            _("Capacity"),
            f"{numbers['pending_count']} / {numbers['max_active_reviews']}",
            numbers["capacity_pct"] / 100,
        ),
        labels(
            (f"{numbers['total_approved']} {_('Approved')}", "success"),
            (f"{numbers['total_rejected']} {_('Rejected')}", "danger"),
            (f"{numbers['total_revision']} {_('Revision')}", "warning"),
            (f"{numbers['total_recontact']} {_('Recontact')}", "info"),
        ),
        text(
            " · ".join(
                [
                    f"{_('Approval rate')}: {numbers['approval_rate']}%",
                    f"{_('Avg time')}: {'N/A' if average is None else average}",
                ]
            )
        ),
        text(" · ".join(languages), quiet=True),
        text(numbers["coach"].specializations, quiet=True),
    )


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------


@coach_screen("coach_settings")
def settings(request, shown):
    return _settings(request, shown)


def _settings(request, shown, *first):
    asked = shown["form"]
    return page(
        _("Coach Settings"),
        heading(_("Coach Settings")),
        text(
            _(
                "How you want the Hybrid Coach Review System to route submissions to you."
            ),
            quiet=True,
        ),
        *first,
        *_hours(request, shown),
        form(
            [
                _working_mode(asked["working_mode"]),
                *_offers(shown),
                _away(asked),
            ],
            tell(
                request,
                _("Save settings"),
                address("coach_settings"),
                coaching_offers_shown="1",
            ),
            error=errors_text(asked.non_field_errors()),
        ),
    )


def _working_mode(field):
    words = {
        "spontaneous": _("No calendar — you reach out on your own cadence."),
        "hybrid": _(
            "You keep calling, but users can also pick a slot from your availability."
        ),
        "booking": _("Users always pick a slot — you review the queue afterwards."),
    }
    options = [
        {**option, "text": words.get(option["value"], "")}
        for option in choices_json(field.field)
    ]
    return section_json(
        field.label,
        _("You can change this any time. It only affects new submissions."),
        question_json(
            "working_mode",
            "choice",
            "",
            field.value() or "",
            errors_text(field.errors),
            options=options,
            isLarge=True,
        ),
    )


def _offers(shown):
    """The one-to-one sessions that this coach gives."""
    offers, coach = shown["coaching_offers"], shown["coach"]
    if not offers:
        return
    words = [
        _(
            "Tick the one-to-one sessions you want to offer. Premium members see you on the Coaching page for each one."
        )
    ]
    if coach.coaching_by_callback:
        words.append(
            _(
                "You work spontaneously, so members don't pick a time with you: they send a request and you call them back to set one."
            )
        )
    elif not shown["coaching_ready"]:
        words.append(
            _("Members can't book you for coaching yet: add your weekly hours above.")
        )
    options = []
    for offer in offers:
        minutes = _("%(minutes)s min") % {"minutes": offer.duration_minutes}
        options.append(
            {
                "value": str(offer.pk),
                "label": offer.title,
                "text": f"{offer.get_format_display()} · {minutes}",
            }
        )
    yield section_json(
        _("Coaching sessions you give"),
        "\n\n".join(words),
        question_json(
            "coaching_offers",
            "choices",
            "",
            [str(pk) for pk in shown["my_coaching_offer_ids"]],
            options=options,
            isLarge=True,
        ),
    )


def _away(asked):
    away, until, most = (
        asked[name] for name in ("is_away", "away_until", "max_active_reviews")
    )
    now = timezone.localtime()
    chosen = until.value()
    if hasattr(chosen, "strftime"):
        chosen = moment(chosen)
    return section_json(
        "",
        "",
        question_json(
            "is_away", "check", away.label, bool(away.value()), help=away.help_text
        ),
        question_json(
            "away_until",
            "datetime",
            until.label,
            chosen or "",
            errors_text(until.errors),
            first=moment(now),
            last=moment(now + timedelta(days=2 * 365)),
        ),
        question_json(
            "max_active_reviews",
            "scale",
            most.label,
            str(most.value() or 10),
            errors_text(most.errors),
            min=5,
            max=30,
            help=most.help_text,
        ),
    )


def moment(value):
    """A time of day in Luxembourg, as the app sends it and reads it."""
    if timezone.is_aware(value):
        value = timezone.localtime(value)
    return value.strftime("%Y-%m-%dT%H:%M")


def _hours(request, shown):
    """``partials/_availability_window_list.html``: the weekly hours."""
    yield heading(_("Your weekly hours"), small=True)
    yield text(
        _(
            "When members can book you: verification calls and coaching sessions. Times in Europe/Luxembourg."
        ),
        quiet=True,
    )
    if shown["has_windows"]:
        for day in shown["week"]:
            yield _hours_of(request, day)
        hours, minutes = shown["total_hours"], shown["total_minutes_rest"]
        total = (
            _("%(hours)s h %(minutes)s min per week")
            % {"hours": hours, "minutes": minutes}
            if minutes
            else _("%(hours)s h per week") % {"hours": hours}
        )
        yield text(f"{total} · {_('Tap a time to edit or remove it.')}", quiet=True)
    else:
        yield text(_("No weekly hours yet."))
    longest = shown["longest_offer"]
    if longest and not shown["has_windows"]:
        yield card(
            "",
            _(
                "Members can't book a coaching session with you yet: add your weekly hours."
            ),
            "warning",
        )
    for item in shown["too_short_windows"]:
        yield card(
            "",
            _(
                "%(day)s %(start)s–%(end)s is shorter than “%(offer)s” (%(minutes)s min), so that session can't be booked then."
            )
            % {
                "day": item["day"],
                "start": item["window"]["start"],
                "end": item["window"]["end"],
                "offer": longest.title,
                "minutes": longest.duration_minutes,
            },
            "warning",
        )
    yield fold(
        _("Add"),
        form(
            [
                section_json(
                    "",
                    _(
                        "Pick one or more days, then the hours, and press Add. Booking-first mode needs at least one window. Spontaneous mode skips them for verification calls only, coaching sessions always use them."
                    ),
                    question_json(
                        "days",
                        "choices",
                        _("Days"),
                        [],
                        options=[
                            {"value": code, "label": str(label)}
                            for code, label in shown["day_choices"]
                        ],
                    ),
                    *_from_to(),
                )
            ],
            tell(request, _("Add"), address("coach_settings_availability_add")),
        ),
        is_open=not shown["has_windows"],
    )


def _from_to(window=None):
    window = window or {}
    label = f"{_('Label')} ({_('optional')})"
    return [
        question_json("start", "time", _("Start"), window.get("start", "")),
        question_json("end", "time", _("End"), window.get("end", "")),
        question_json(
            "label",
            "text",
            label,
            window.get("label") or "",
            max=60,
            hint=_("e.g. Evenings"),
        ),
    ]


def _hours_of(request, day):
    if not day["windows"]:
        return facts((day["label"], _("Not available")))
    return panel(
        day["label"],
        *(
            fold(
                " · ".join(filter(None, [_times(window), window.get("label")])),
                form(
                    [section_json("", "", *_from_to(window))],
                    tell(
                        request,
                        _("Save"),
                        address("coach_settings_availability_update", index),
                        "second",
                    ),
                    tell(
                        request,
                        _("Remove"),
                        address("coach_settings_availability_remove", index),
                        "quiet",
                    ),
                ),
            )
            for index, window in (
                (item["index"], item["window"]) for item in day["windows"]
            )
        ),
    )


def _times(window):
    return f"{window.get('start')}–{window.get('end')}"


def _hours_saved(answers):
    return _("Saved. Your hours save on their own, no need to press Save settings.")


coach_forms(
    "coach_settings_availability_add",
    "coach_settings_availability_update",
    says=_hours_saved,
)


@screen("coach_settings_availability_remove")
def remove_hours(request, data, index):
    """The settings again, with the hours that are gone and a way back."""
    if data is None:
        return go_to(address("coach_settings"))
    path = address("coach_settings")
    before = ask(request, None, path).context_data
    ask(request, {})
    shown = ask(request, None, path).context_data
    gone = next(
        (
            (day["label"], item["window"])
            for day in before["week"]
            for item in day["windows"]
            if item["index"] == index
        ),
        None,
    )
    if not gone:
        return done(show=_settings(request, shown))
    day, window = gone
    undo = {name: window.get(name) or "" for name in ("day", "start", "end", "label")}
    return done(
        show=_settings(
            request,
            shown,
            card(
                "",
                _("Removed %(day)s %(start)s–%(end)s.") % {**window, "day": day},
                "info",
                tell(
                    request,
                    _("Undo"),
                    address("coach_settings_availability_add"),
                    "second",
                    **undo,
                ),
            ),
        )
    )


# --------------------------------------------------------------------------
# What members read about the coach
# --------------------------------------------------------------------------


@screen("coach_edit_profile")
def edit_profile(request, data):
    if data is None:
        page = ask(request, None)
        if not isinstance(page, TemplateResponse):
            return follow(request, page)
        return _edit_profile(request, page.context_data)
    if request.FILES:
        # Only the photo. The page saves everything at once, so it gets the rest
        # as it is.
        now = ask(request, None).context_data["form"]
        data = {name: now[name].value() for name in now.fields if name != "photo"}
    page = ask(request, data)
    if not isinstance(page, TemplateResponse):
        path = None if request.FILES else address("coach_dashboard")
        return done(said(request), path=path)
    said(request)
    if request.FILES:
        return _refused(
            "refused", errors_text(page.context_data["form"].errors["photo"])
        )
    return done(show=_edit_profile(request, page.context_data))


def _edit_profile(request, shown):
    asked, coach = shown["form"], shown["coach"]
    photo = coach.photo and request.build_absolute_uri(coach.photo.url)
    return page(
        _("Edit Coach Profile"),
        heading(_("Edit Coach Profile")),
        text(
            _(
                "Update your coaching bio and specializations that users see when assigned to you."
            ),
            quiet=True,
        ),
        panel(
            _("Coach Photo"),
            text(
                _(
                    "This photo is shown to users when they're assigned to you as their coach."
                ),
                quiet=True,
            ),
            photo_choice(
                photo or None,
                _("Current photo") if photo else _("No photo"),
                act(request, _("Change Photo") if photo else _("Upload Photo")),
            ),
        ),
        form(
            [
                section_json(
                    "",
                    "",
                    question(
                        asked["phone_number"],
                        "phone",
                        help=_(
                            "Your direct phone number for WhatsApp and calls with users. Leave blank to use the site default number."
                        ),
                    ),
                ),
                section_json(
                    _("Coach Bio & Specializations"),
                    _(
                        "Provide your bio and specializations in each language. English is the default."
                    ),
                ),
                *(
                    section_json(
                        "",
                        "",
                        question(
                            asked[f"bio_{code}"], label=f"{_('Coach Bio')} ({language})"
                        ),
                        question(
                            asked[f"specializations_{code}"],
                            label=f"{_('Specializations')} ({language})",
                        ),
                    )
                    for code, language in (
                        ("en", "English"),
                        ("de", "Deutsch"),
                        ("fr", "Français"),
                    )
                ),
                section_json(
                    "",
                    "",
                    question_json(
                        "spoken_languages",
                        "choices",
                        _("Spoken Languages"),
                        list(asked["spoken_languages"].value() or []),
                        errors_text(asked["spoken_languages"].errors),
                        options=choices_json(asked["spoken_languages"].field),
                        help=str(asked["spoken_languages"].help_text),
                    ),
                ),
            ],
            act(request, _("Save Changes")),
        ),
        heading(_("Your Coach Stats"), small=True),
        facts(
            (_("Max Active Reviews"), str(coach.max_active_reviews)),
            (_("Status"), _("Active") if coach.is_active else _("Inactive")),
        ),
        _dating_too(shown["has_dating_profile"]),
    )


def question(field, kind="text", label=None, **more):
    """A field of a Django form as a question with a text for an answer."""
    more.setdefault("help", str(field.help_text))
    longest = getattr(field.field, "max_length", None)
    return question_json(
        field.name,
        kind,
        label or field.label,
        field.value() or "",
        errors_text(field.errors),
        hint=str(field.field.widget.attrs.get("placeholder", "")),
        **({"max": longest} if longest else {}),
        **more,
    )


def _dating_too(has_profile):
    if has_profile:
        words, button = _("You also have a dating profile."), _(
            "Edit your dating profile"
        )
        path = address("edit_profile")
    else:
        words = _("Want to use Crush.lu for dating too?")
        button, path = _("Create a dating profile"), address("create_profile")
    return card("", words, "info", to(button, path, "quiet"))
