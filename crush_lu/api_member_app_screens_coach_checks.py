"""The verification channel and the video and voice checks of the coaches as
screens of the member app, see ``api_member_app_coach``."""

import json
from datetime import timedelta

from django.utils import timezone
from django.utils.timesince import timesince, timeuntil
from django.utils.translation import gettext as _

from .api_member_app_coach import (
    address,
    coach_forms,
    coach_screen,
    find,
    here,
    local,
    pager,
    tell,
    template_words,
)
from .api_member_app_connect import _photo_json
from .api_member_app_form import question_json, section_json
from .api_member_app_screens import (
    card,
    facts,
    fold,
    form,
    go_to,
    heading,
    labels,
    notice,
    page,
    panel,
    picture,
    points,
    screen,
    tab,
    tabs,
    text,
    to,
    tools,
)
from .api_member_app_screens_coach import invite_words, workspace_link
from .api_member_app_screens_coach_desk import choice, claim, moment, question
from .api_member_app_screens_coach_member import identity, old_texts


def kind_of_work(kind):
    return template_words("partials/_verification_task_label.html", kind=kind)


# --------------------------------------------------------------------------
# Requests of members, and members who may like a badge
# --------------------------------------------------------------------------

coach_forms("coach_video_claim", "coach_real_person_claim", "coach_real_person_release")


@screen("coach_real_person_queue")
def old_badge_list(request, data):
    return go_to(address("coach_verification_channel", work="badges"))


@coach_screen("coach_verification_channel")
def channel(request, shown):
    mine, is_badges = shown["assigned"], shown["work_tab"] == "badges"
    at_work = f"{_('In your queue')} ({shown['my_pending']})"
    path = address("coach_verification_channel")
    return page(
        _("Verification Channel"),
        heading(_("Verification Channel")),
        text(
            _(
                "Claim a waiting member request to open the unified verification workspace, or handle Connect Week video checks and optional badges."
            ),
            quiet=True,
        ),
        facts((_("Requests waiting"), str(shown["channel_count"]))),
        shown["at_capacity"]
        and labels(
            (_("At capacity — finish one before claiming another"), "warning"),
        ),
        heading(at_work, small=True),
        *map(_assigned, mine),
        not mine
        and text(
            _("You have no assigned verification work. Claim a request below to start.")
        ),
        tabs(
            tab(_("Member requests"), path, not is_badges),
            shown["badges_enabled"]
            and tab(
                _("Optional badges"),
                address("coach_verification_channel", work="badges"),
                is_badges,
            ),
        ),
        *(_badges(request, shown) if is_badges else _requests(request, shown)),
    )


def _assigned(item):
    ends = item.lease_expires_at
    lines = [
        invite_words(item.invite),
        kind_of_work(item.kind),
        ends and _("Your claim ends in %(d)s") % {"d": timeuntil(ends)},
    ]
    if item.kind == "submission":
        go_on = workspace_link(item.profile, item.action)
    else:
        go_on = to(_("Continue"), item.continue_url)
    return panel(
        item.profile.display_name,
        text("\n".join(filter(None, lines)), quiet=True),
        tools(go_on),
    )


def _requests(request, shown):
    asked = (_("Language"), _("Region"), _("Age"), _("Sort"))
    yield fold(" · ".join(asked), _filter(request, shown))
    if shown["playground_channel"]:
        yield tools(
            to(
                _("Hide other coaches' practice members"),
                address("coach_verification_channel"),
                instead=True,
            )
            if shown["playground_show_all_practice"]
            else to(
                _("Show other coaches' practice members (pair practice)"),
                address("coach_verification_channel", practice="all"),
                instead=True,
            )
        )
    for item in shown["channel"]:
        yield _request(request, shown, item)
    if not shown["channel"]:
        yield notice(
            _("Channel is empty"),
            _(
                "No unclaimed requests match these filters. Your assigned work is shown above."
            ),
        )


def _filter(request, shown):
    def age(end, label):
        value = shown[f"filter_age_{end}"]
        return question_json(
            f"age_{end}", "text", f"{_('Age')} · {label}", str(value or ""), max=2
        )

    return find(
        request,
        _("Apply"),
        choice(
            "lang",
            _("Language"),
            shown["filter_lang"],
            ("", _("Any")),
            *(
                (code, f"{info['flag']} {info['name']}")
                for code, info in shown["language_options"]
            ),
        ),
        question_json(
            "region",
            "text",
            _("Region"),
            shown["filter_region"],
            hint=_("e.g. Luxembourg"),
        ),
        age("min", _("Min")),
        age("max", _("Max")),
        choice(
            "sort",
            _("Sort"),
            shown["sort_mode"],
            ("urgency", _("Urgency (oldest first)")),
            ("name", _("Name (A→Z)")),
            ("match", _("Best match for me")),
        ),
    )


def _request(request, shown, item):
    profile, is_video = item.profile, item.kind == "video"
    owner = getattr(item, "practice_owner_name", "")
    what = [kind_of_work(item.kind)]
    if is_video:
        what += ["LuxID ✓", _("Photo approved")]
    where = [
        str(profile.age_display or ""),
        str(profile.get_gender_display() or ""),
        profile.location,
        (profile.preferred_age_min or profile.preferred_age_max)
        and _("Looking for %(lo)s–%(hi)s")
        % {
            "lo": profile.preferred_age_min or "18",
            "hi": profile.preferred_age_max or "99",
        },
    ]
    if item.is_urgent or item.is_warning:
        waits = _("Waiting %(hours)sh") % {"hours": round(item.hours_waiting)}
    else:
        waits = _("%(delta)s ago") % {"delta": timesince(item.submitted_at)}
    if item.at_capacity:
        take = labels((_("At capacity"), "muted"))
    elif is_video:
        take = tools(tell(request, _("Claim video request"), item.claim_url))
    else:
        take = tools(claim(request, item.id, _("Claim & open workspace")))
    vibe = identity(profile, limit=6)
    return panel(
        profile.display_name,
        text(" · ".join(what), quiet=True),
        labels(
            owner and (_("Practice · %(name)s") % {"name": owner}, "muted"),
            item.is_recommended and (_("Recommended"), "success"),
            shown["sort_mode"] == "match" and (f"{item.match_score}%", "info"),
            item.language_match and (_("Matches your languages"), "success"),
        ),
        text(" · ".join(filter(None, where))),
        vibe or text(_("No event identity yet"), quiet=True),
        old_texts(profile),
        labels(
            (
                waits,
                (
                    "danger"
                    if item.is_urgent
                    else "warning" if item.is_warning else "muted"
                ),
            ),
            *((code.upper(), "muted") for code in profile.event_languages or []),
        ),
        take,
        photo=_photo_json(request, profile, "photo_1"),
        path=address("coach_member_overview", profile.user_id),
    )


def _badges(request, shown):
    listed, total = shown["page"], shown["total_waiting"]
    yield text(
        _(
            "These members have not requested verification. You may offer a video or voice call for an optional badge; it does not grant Connect Week access."
        ),
        quiet=True,
    )
    yield heading(_("Optional badge outreach"), small=True)
    if total:
        yield text(
            _("Showing %(first)s–%(last)s of %(total)s")
            % {
                "first": listed.start_index(),
                "last": listed.end_index(),
                "total": total,
            },
            quiet=True,
        )
    is_full = shown["badge_at_capacity"]
    if is_full:
        yield card(
            "",
            _(
                "You hold %(max)s open checks. Release or finish one before claiming another."
            )
            % {"max": shown["max_open"]},
            "warning",
        )
    for who in listed.object_list:
        profile = who.crushprofile
        seen = (
            _("last login %(d)s ago") % {"d": timesince(who.last_login)}
            if who.last_login
            else _("never logged in")
        )
        yield panel(
            who.first_name or who.username,
            text(
                " · ".join(
                    [
                        str(profile.age_range),
                        str(profile.get_preferred_language_display()),
                        seen,
                    ]
                ),
                quiet=True,
            ),
            not is_full
            and tools(
                tell(request, _("Claim"), address("coach_real_person_claim", who.pk))
            ),
            photo=_photo_json(request, profile, "photo_1"),
        )
    yield from pager(request, listed)
    if not listed.object_list:
        yield notice(
            _("No eligible members"),
            _("No members are eligible for optional badge outreach right now."),
        )


# --------------------------------------------------------------------------
# One check
# --------------------------------------------------------------------------


def _checklist(answers):
    """The ticks as the page's script sends them."""
    ticked = {
        name.removeprefix("tick_"): True
        for name, value in answers.items()
        if name.startswith("tick_") and value is True
    }
    others = {
        name: value for name, value in answers.items() if not name.startswith("tick_")
    }
    return {**others, "checklist": json.dumps(ticked)}


coach_forms("coach_real_person_decide", reads=_checklist)
coach_forms("coach_real_person_log", "coach_video_appointment")


@coach_screen("coach_real_person_check")
def check(request, shown, check_id):
    who, profile, is_live = shown["member"], shown["profile"], shown["is_live"]
    kind = "video" if shown["is_admission"] else "badge"
    age = _("%(age)s years old") % {"age": profile.age} if profile.age else ""
    language = str(profile.get_preferred_language_display())
    purpose = template_words(
        "partials/_verification_task_purpose.html", kind=kind, embedded=True
    )
    what = kind_of_work(kind)
    return page(
        _("Real-person check"),
        heading(who.get_full_name() or who.username),
        text(" · ".join(filter(None, [age, language])), quiet=True),
        card(what, purpose.removeprefix(what).strip()),
        *([] if is_live else _closed(shown["check"])),
        *_reach_out(request, shown),
        *_appointment(request, shown),
        *_faces(request, shown),
        *_video_call(request, shown),
        *(_decision(request, shown) if is_live else _notes(shown["check"])),
    )


def _closed(check):
    if check.status == "open":
        yield card(
            "",
            _(
                "Your claim on this member has lapsed. Claim them again from the list to continue."
            ),
            "warning",
        )
        return
    when = check.decided_at and local(check.decided_at, "M d, Y g:i A")
    how = check.medium and str(check.get_medium_display())
    yield card(
        "",
        "\n".join(
            filter(
                None,
                [
                    _("This check is closed: %(status)s.")
                    % {"status": check.get_status_display()},
                    how and " · ".join(filter(None, [how, when])),
                ],
            )
        ),
    )


def _notes(check):
    if check.notes:
        yield heading(_("Your notes"), small=True)
        yield text(check.notes)


def _reach_out(request, shown):
    is_live, is_blocked = shown["is_live"], shown["links_blocked"]
    yield heading(_("Reach out"), small=True)
    if is_live:
        left = timeuntil(shown["check"].lease_expires_at, shown["now"])
        yield text(
            _("Your claim ends in %(d)s. Logging a contact attempt renews it.")
            % {"d": left},
            quiet=True,
        )
        if shown["contact"] and not is_blocked:
            yield _wishes(shown)
    if is_blocked:
        yield card("", _("Contact links are switched off for this member."), "warning")
        yield points(*shown["guard_messages"])
    elif not is_live:
        yield text(_("This check is closed, so the contact links are switched off."))
    elif not shown["tel_href"]:
        yield text(
            _(
                "This member has no verified phone number, so there is nothing to call or text."
            )
        )
    else:
        whatsapp = shown["whatsapp_url"]
        yield text(shown["phone_display"])
        yield tools(
            to(_("Open SMS app"), shown["sms_href"]),
            whatsapp and to(_("Open WhatsApp"), whatsapp),
            to(_("Call"), shown["tel_href"]),
        )
        yield text(
            _(
                "The message is written in the member's language. Open it on your own phone, then log it below."
            ),
            quiet=True,
        )
    if is_live and not is_blocked:
        yield from _log(request, shown)
    yield heading(_("Contact attempts"), small=True)
    for attempt in shown["attempts"]:
        yield text(_attempt(attempt), quiet=True)
    if not shown["attempts"]:
        yield text(_("No contact attempts yet."), quiet=True)


def _wishes(shown):
    """What the member said about being called."""
    contact, now = shown["contact"], shown["now"]
    name = {"name": shown["member_label"]}
    if contact["answered_at"]:
        return card(
            _("%(name)s prefers: %(method)s")
            % {**name, "method": contact["preference_label"]},
            "\n".join(
                [
                    (
                        f"{_('Usually free:')} {', '.join(map(str, contact['windows']))}"
                        if contact["windows"]
                        else _("No usual times given.")
                    ),
                    _("Answered %(d)s ago.")
                    % {"d": timesince(contact["answered_at"], now)},
                ]
            ),
        )
    if contact["notice"] == "email":
        asked = timesince(contact["requested_at"], now)
        return card(
            _("%(name)s was asked by email %(d)s ago how to be reached.")
            % {**name, "d": asked},
            _("No answer yet. If nothing arrives within 48 hours, send the SMS below."),
        )
    return card(
        _("No email reached %(name)s.") % name,
        _(
            "They only have an in-app notice, so contact them directly with the SMS below."
        ),
    )


def _log(request, shown):
    path = address("coach_real_person_log", shown["check"].pk)
    yield text(_("Log a contact attempt"))
    yield tools(
        tell(request, _("I sent an SMS"), path, result="sms_sent"),
        shown["whatsapp_url"]
        and tell(request, _("I sent a WhatsApp message"), path, result="whatsapp_sent"),
    )
    yield fold(
        _("I could not reach them"),
        form(
            [
                section_json(
                    "",
                    "",
                    {
                        **choice(
                            "failure_reason",
                            _("What happened?"),
                            "",
                            *shown["failure_reasons"],
                        ),
                        "hint": _("Choose a reason"),
                    },
                    question_json(
                        "notes",
                        "text",
                        _("Notes (optional)"),
                        "",
                        max=shown["notes_max"],
                    ),
                )
            ],
            tell(request, _("Log failed attempt"), path, "second", result="failed"),
        ),
    )


def _attempt(attempt):
    what = {
        "failed": f"{_('Failed:')} {attempt.get_failure_reason_display()}",
        "sms_sent": _("SMS template sent"),
        "whatsapp_sent": _("WhatsApp template sent"),
    }.get(attempt.result, _("Call completed successfully"))
    when = local(attempt.attempt_date, "M d, Y g:i A")
    return "\n".join(filter(None, [f"{when} · {what}", attempt.notes]))


def _appointment(request, shown):
    when = shown["appointment"]
    if not shown["is_admission"] or not (when or shown["is_live"]):
        return
    path = address("coach_video_appointment", shown["check"].pk)
    yield heading(_("Appointment"), small=True)
    if when:
        yield panel(
            local(when.start_at, "l j F, H:i"),
            tools(tell(request, _("Cancel appointment"), path, action="cancel")),
        )
        return
    asked, now = shown["appointment_form"], timezone.localtime()
    yield form(
        [
            section_json(
                "",
                "",
                question(
                    asked["start_at"],
                    "datetime",
                    first=moment(now),
                    last=moment(now + timedelta(days=30)),
                ),
                question_json(
                    "minutes",
                    "scale",
                    asked["minutes"].label,
                    str(asked["minutes"].value() or 15),
                    min=10,
                    max=60,
                ),
            )
        ],
        tell(request, _("Save agreed appointment"), path, "second"),
    )


def _faces(request, shown):
    """The new photo and the one that other members see."""
    from .templatetags.crush_media import profile_photo

    profile, context = shown["profile"], {"request": request}
    yield heading(_("Photo 1"), small=True)
    for words, is_public in (
        (_("Current upload (what you see)"), False),
        (_("What other members see"), True),
    ):
        found = profile_photo(context, profile, "photo_1", public_view=is_public)
        if found["photo_url"]:
            yield picture(request, found["photo_url"], words)
        yield text(words, quiet=True)
    if shown["public_photo_missing"]:
        yield card(
            "",
            _(
                "No coach has approved this photo yet, so other members see no photo. Only a voice check is possible until it is approved."
            ),
            "warning",
        )
    elif shown["photo_key"] and not shown["photo_is_public"]:
        yield card(
            "",
            _(
                "Other members still see an earlier photo. Only a voice check is possible until the new one is approved."
            ),
            "warning",
        )


def _video_call(request, shown):
    """The call itself is a page in the phone's browser."""
    is_admission = shown["is_admission"]
    if shown.get("video_call"):
        yield heading(_("Video call in Crush.lu"), small=True)
        if is_admission:
            yield text(
                _(
                    "Join at the agreed time. Nothing is recorded. If video fails, arrange another attempt; a voice conversation does not approve Connect Week access."
                )
            )
        yield tools(to(_("Video call"), here(request), browser=True))
        yield _questions(shown["profile"])
    elif is_admission and shown["is_live"] and not shown["links_blocked"]:
        yield heading(_("Video call"), small=True)
        yield text(
            _(
                "The video call opens on this page 15 minutes before the saved appointment."
            )
        )


def _questions(profile):
    """``partials/_video_review_questions.html``"""

    def script(name):
        words = template_words(
            "partials/_screening_question_script.html", question=name, profile=profile
        )
        return text(words)

    return fold(
        _("Screening questions"),
        text(
            _(
                "Use the screening questions during the video call. Keep your observations in the coach-only notes below."
            ),
            quiet=True,
        ),
        *(
            block
            for number, (title, name) in enumerate(
                (
                    (_("Introduction"), "introduction"),
                    (_("Language Clarification"), "languages"),
                    (_("Residence Check"), "residence"),
                    (_("Crush Definition"), "crush"),
                    (_("Open Questions"), "questions"),
                ),
                1,
            )
            for block in (heading(f"{number}. {title}", small=True), script(name))
        ),
    )


# --------------------------------------------------------------------------
# The decision
# --------------------------------------------------------------------------


def _decision(request, shown):
    is_admission, can_video = shown["is_admission"], shown["video_available"]
    medium = request.GET.get("medium", "video" if is_admission else "")
    if medium not in ("video", "voice") or (medium == "video" and not can_video):
        medium = ""
    path = request.website_path
    yield heading(_("Decision"), small=True)
    yield text(_("How did you speak with them?"))
    yield tabs(
        can_video and tab(_("Video call"), f"{path}?medium=video", medium == "video"),
        not is_admission
        and tab(_("Voice call"), f"{path}?medium=voice", medium == "voice"),
    )
    if not can_video:
        yield text(
            _(
                "Video is unavailable until a coach approves the member's current main photo."
            ),
            quiet=True,
        )
    yield text(
        (
            _(
                "Select Video call, then complete the checklist after speaking with the member."
            )
            if is_admission
            else _(
                "Choose video or voice to open the checklist. The badge says which one you used."
            )
        ),
        quiet=True,
    )
    if medium:
        yield _pass(request, shown, medium)
    yield from _no_pass(request, shown)


def _pass(request, shown, medium):
    is_admission = shown["is_admission"]
    items = [*shown["checklist_common"]]
    if medium == "video":
        items += shown["checklist_video_only"]
    if is_admission:
        button = _("Approve Connect Week video verification")
    elif medium == "video":
        button = _("Grant the video badge")
    else:
        button = _("Grant the voice badge")
    return form(
        [
            section_json(
                _("Checklist"),
                "",
                *(
                    question_json(f"tick_{key}", "check", label, False)
                    for key, label in items
                ),
            ),
            section_json("", "", _coach_notes(shown)),
        ],
        _decide(request, shown, button, f"pass_{medium}", ask=_sure(shown, button)),
    )


def _coach_notes(shown):
    return question_json(
        "notes",
        "text",
        _("Notes (only coaches see them)"),
        shown.get("notes_value") or "",
        max=shown["notes_max"],
    )


def _sure(shown, button):
    from .services.real_person_check import real_person_badge_visible

    name = {"name": shown["member_label"]}
    if shown["is_admission"]:
        words = _(
            "Confirm your live video decision. This grants human verification for Connect Week; the member must still complete their other requirements."
        )
    elif real_person_badge_visible():
        words = (
            _(
                "Confirm that you spoke with %(name)s live and ticked every item truthfully. Other members will see the badge."
            )
            % name
        )
    else:
        words = (
            _(
                "Confirm that you spoke with %(name)s live and ticked every item truthfully. The badge is saved now, and other members will see it once badges are switched on."
            )
            % name
        )
    return button, words, _("Yes, confirm")


def _decide(request, shown, button, action, look=None, ask=None):
    return tell(
        request,
        button,
        address("coach_real_person_decide", shown["check"].pk),
        look,
        ask,
        action=action,
        confirm="yes" if ask else "",
        photo_key=shown["photo_key"],
    )


def _no_pass(request, shown):
    name = {"name": shown["member_label"]}
    fake = _("Looks fake")
    yield fold(
        _("Not a pass?"),
        text(
            _(
                "Unreachable keeps them on the list. Declined leaves them alone for a while. Looks fake opens a report for an administrator; you exclude nobody yourself."
            ),
            quiet=True,
        ),
        form(
            [
                section_json(
                    "",
                    "",
                    choice(
                        "failure_reason",
                        _("If you could not reach them, why?"),
                        shown["failure_reasons"][0][0],
                        *shown["failure_reasons"],
                    ),
                    _coach_notes(shown),
                )
            ],
            _decide(request, shown, _("Could not reach them"), "unreachable", "second"),
            _decide(request, shown, _("They declined"), "declined", "second"),
            _decide(
                request,
                shown,
                fake,
                "suspected_fake",
                "danger",
                ask=(
                    fake,
                    _(
                        "Report %(name)s as a suspected fake? An administrator reviews it, and %(name)s is left alone until then."
                    )
                    % name,
                    _("Yes, confirm"),
                ),
            ),
        ),
    )
    yield card(
        "",
        _("They go back on the list for any coach to claim."),
        "info",
        tell(
            request,
            _("Release this member"),
            address("coach_real_person_release", shown["check"].pk),
            "quiet",
        ),
    )
