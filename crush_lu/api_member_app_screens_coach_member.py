"""One member for their coach, as screens of the member app: the verification
workspace, the member overview and the call page, see ``api_member_app_coach``.
"""

from django.utils import timezone
from django.utils.formats import date_format
from django.utils.html import strip_tags
from django.utils.timesince import timesince, timeuntil
from django.utils.translation import gettext as _
from django.utils.translation import pgettext

from .api_member_app_coach import (
    address,
    coach_forms,
    coach_screen,
    find,
    local,
    person_name,
    tell,
    template_words,
)
from .api_member_app_connect import _badge_json, _photo_json
from .api_member_app_form import question_json, section_json
from .api_member_app_screens import (
    buttons,
    card,
    chips,
    facts,
    fold,
    form,
    heading,
    labels,
    link,
    links,
    member,
    page,
    panel,
    points,
    row,
    rows,
    stage,
    stages,
    tab,
    tabs,
    text,
    to,
    tools,
)
from .templatetags.crush_media import split_interests
from .templatetags.verification_tags import verification_checks_for

LANGUAGE_NAMES = {
    "en": "🇬🇧 English",
    "de": "🇩🇪 Deutsch",
    "fr": "🇫🇷 Français",
    "lu": "🇱🇺 Lëtzebuergesch",
}

# --------------------------------------------------------------------------
# What more than one of these pages says about a member
# --------------------------------------------------------------------------


def joined(*words, by=" · "):
    return by.join(str(word) for word in words if word)


def spoken_language(profile):
    return profile.get_preferred_language_display() or profile.preferred_language


def with_age(name, profile):
    return joined(name, profile and profile.age, by=", ")


def genders(codes):
    names = {
        "M": _("Male"),
        "F": _("Female"),
        "NB": _("Non-binary"),
        "O": _("Other"),
    }
    return ", ".join(str(names.get(code, code)) for code in codes or [])


def age_wish(profile):
    if profile.preferred_age_min and profile.preferred_age_max:
        return f"{profile.preferred_age_min} – {profile.preferred_age_max}"
    return ""


def checks_done(details, profile):
    """``components/verification_overview.html``"""
    lines = []
    for check in details:
        words = pgettext("Crush ID check", "Not completed")
        if check["complete"]:
            words = joined(
                pgettext("Crush ID check", "Completed"),
                check["detail"],
                check["date"] and date_format(check["date"], "SHORT_DATE_FORMAT"),
                check["coach"] and _("by %(coach)s") % {"coach": check["coach"]},
                check.get("event"),
            )
        lines.append(stage(check["label"], words, check["complete"]))
    is_checked = profile.is_photo_verified
    lines.append(
        stage(
            (
                _("Current main photo checked in person")
                if is_checked
                else _("Current main photo not checked in person")
            ),
            f"{_('Photo review')}: {profile.get_photo_review_status_display()}",
            is_checked,
        )
    )
    return stages(*lines)


def badges(profile):
    """``components/verification_badges.html``, for ``labels(...)``."""
    checks = verification_checks_for(profile) or {}
    return [
        checks.get("met") and (_("Met in person"), "accent"),
        checks.get("luxid") and (_("Identity verified"), "info"),
        checks.get("voice")
        and (pgettext("profile call badge", "Coach verified"), "success"),
        checks.get("video") and (_("Video verified"), "success"),
    ]


def identity(profile, limit=None):
    """``partials/_event_identity.html``: the vibe, then the interests."""
    starters = profile.ask_me_about or []
    return labels(
        (profile.event_vibe and profile.get_event_vibe_display(), "info"),
        *(
            (chip.label, "accent" if chip.pk in starters else "muted")
            for chip in profile.event_interest_chips[:limit]
        ),
    )


def old_texts(profile):
    """``partials/_legacy_bio_interests.html``"""
    if not (profile.bio or profile.interests):
        return None
    return fold(
        _("Legacy bio & interests (pre-2026 redesign)"),
        profile.bio and facts((_("Bio"), profile.bio)),
        profile.interests and text(_("Interests"), quiet=True),
        profile.interests and chips(split_interests(profile.interests), "muted"),
    )


def traits(items):
    return [trait.label for trait in items]


def contact_line(call):
    failed = call.result == "failed" and call.failure_reason
    line = joined(
        local(call.attempt_date, "j M, H:i"),
        call.get_failure_reason_display() if failed else call.get_result_display(),
        call.coach and (call.coach.user.first_name or call.coach.user.username),
    )
    return f"{line} — {call.notes}" if call.notes else line


def signed_up_with(account):
    if account is None:
        return _("Email")
    return {
        "linkedin_oauth2": _("LinkedIn"),
        "facebook": _("Facebook"),
        "google": _("Google"),
        "microsoft": _("Microsoft"),
        "apple": _("Apple"),
        "luxid": "LuxID",
    }.get(account.provider, account.provider)


def as_members_see(request, profile, interests=(), badge=True):
    """A card like those on Connect, with every photo of the member."""
    fields = ("photo_1", "photo_2", "photo_3")
    photos = (_photo_json(request, profile, field) for field in fields)
    return {
        "id": profile.user_id,
        "name": profile.user.first_name or _("A Crush Connect member"),
        "ageRange": profile.age_range if profile.age else None,
        "photos": [photo for photo in photos if photo],
        "badge": _badge_json(profile) if badge else None,
        "languages": [
            LANGUAGE_NAMES.get(code, code) for code in profile.event_languages or []
        ],
        "interests": list(interests),
    }


# --------------------------------------------------------------------------
# The verification workspace
# --------------------------------------------------------------------------


@coach_screen("coach_verify_workspace")
def workspace(request, shown, profile_id):
    profile, claim = shown["profile"], shown["claim"]
    part = request.GET.get("part")
    steps = {
        "photos": _photos_step,
        "schedule": _schedule_step,
        "outcome-box": _outcome_step,
    }
    step = {"appointment": "schedule"}.get(part, part)
    if step not in steps:
        step = shown["verification_step"]
    here = _workspace_part(request)
    return page(
        _("Verification Workspace"),
        heading(with_age(profile.display_name, profile)),
        text(joined(spoken_language(profile), profile.location), quiet=True),
        *_who_has_them(request, claim, profile),
        tabs(
            tab(f"1. {_('Photos')}", here("photos"), step == "photos"),
            tab(
                f"2. {pgettext('coach call step', 'Schedule')}",
                here("schedule"),
                step == "schedule",
            ),
            tab(f"3. {_('Outcome')}", here("outcome-box"), step == "outcome-box"),
        ),
        *_earlier_words(shown["submission"] or shown["latest_submission"]),
        *steps[step](request, shown),
        _member_facts(shown),
        _call_guide(shown),
        fold(
            _("Who they could meet"),
            *presentation(request, shown, guided_verification="1"),
            is_open=part == "presentation" or bool(shown["presentation"]),
        ),
        fold(
            _("How members see it"),
            member(as_members_see(request, profile)),
            text(_("Members see only approved photos."), quiet=True),
        ),
        refresh=_until_joined(shown),
    )


def _workspace_part(request):
    source = request.GET.get("from")
    kept = {"from": source} if source else {}

    def at(part, **more):
        return f"{request.website_path}?" + "&".join(
            f"{name}={value}" for name, value in {"part": part, **kept, **more}.items()
        )

    return at


def _until_joined(shown):
    """The coach waits for the member to type the code."""
    live = shown["presentation"]
    return 5 if live and live.status == "live" and not live.joined_at else None


def _who_has_them(request, claim, profile):
    if claim.mine:
        return [labels((_("In your hands"), "success"))]
    if claim.unclaimed:
        take = address("coach_verify_workspace_claim", profile.pk)
        return [buttons(tell(request, _("Take & review"), take))]
    name = claim.coach.user.first_name
    if claim.premium_other:
        return [
            card(
                _("Premium member of %(name)s") % {"name": name or _("their coach")},
                _(
                    "Premium members choose their own coach, so only their coach contacts and verifies them. This workspace is read-only for you."
                ),
            )
        ]
    return [
        card(
            _("%(name)s is on this member") % {"name": name or _("Another coach")},
            _(
                "This workspace is read-only while another coach is handling this member. You can take over after a week without contact or three weeks after they claimed."
            ),
            "warning",
        )
    ]


def _earlier_words(submission):
    if submission is None:
        return
    if submission.revision_round and submission.feedback_to_user:
        yield card(
            _("Resubmission — revision round %(n)s") % {"n": submission.revision_round},
            f"{_('Previous feedback sent to this member:')}\n"
            f"{submission.feedback_to_user}",
            "warning",
        )
    if submission.candidate_note:
        at = submission.candidate_note_at
        yield card(
            joined(_("Note from Candidate"), at and f"{timesince(at)} {_('ago')}"),
            submission.candidate_note,
        )


# --- 1. Photos ---


def _photos_step(request, shown):
    """``partials/_guided_photo_review.html``"""
    slots, profile = shown["workspace_photos"], shown["profile"]
    can_review = shown["can_review_photos"]
    can_invite = shown["can_invite"] and not shown["call_invite"]
    if not slots:
        yield text(
            _(
                "This member has not uploaded a profile photo yet. A main photo is required before you can verify them."
            )
        )
        return
    yield heading(_("Review photos"), small=True)
    count = f"{shown['reviewed_photo_count']} / {len(slots)}"
    yield text(f"{count} {_('reviewed')}", quiet=True)
    waiting = [slot for slot in slots if can_review and slot["is_pending"]]
    for slot in slots:
        if slot not in waiting:
            yield panel(
                "",
                _slot_photo(request, slot),
                text(joined(slot["label"], photo_state(slot))),
            )
    if waiting:
        yield text(
            _("Flagged uploads stay hidden. The member gets one replacement request."),
            quiet=True,
        )
        save = _("Save & suggest call times") if can_invite else _("Save changes")
        yield form(
            [
                _photo_decision(request, slot, shown["photo_reasons"])
                for slot in waiting
            ],
            tell(
                request,
                save,
                address("coach_verify_photos", profile.pk),
                **{f"{slot['field']}_key": slot["photo_key"] for slot in waiting},
            ),
        )
    elif can_review and shown["needs_photo_review"]:
        yield text(_("Choose an approved main photo or wait for a replacement."))
    elif can_review:
        yield buttons(
            to(
                _("Suggest call times") if can_invite else _("Continue"),
                _workspace_part(request)("schedule"),
                instead=True,
            )
        )
    if can_review and not waiting:
        yield tools(*_new_main_photo(request, shown))
    if shown["claim"].mine:
        studio = address("coach_member_photos", profile.user_id, **{"from": "verify"})
        yield links(link(_("Frame & Crop Studio"), studio, icon="photo"))


def photo_state(slot):
    if slot["is_approved"]:
        return _("Approved")
    if slot["review_status"] == "needs_revision":
        return _("Needs replacement")
    return _("Pending") if slot["is_pending"] else _("Flagged")


def _slot_photo(request, slot):
    return {
        "kind": "picture",
        "url": request.build_absolute_uri(slot["url"]),
        "text": str(slot["label"]),
    }


def _photo_decision(request, slot, reasons):
    name = slot["field"]
    return section_json(
        slot["label"],
        "",
        question_json(
            f"{name}_decision",
            "choice",
            "",
            "",
            options=[
                {"value": "approved", "label": _("Approve photo")},
                {"value": "needs_revision", "label": _("Flag photo")},
            ],
        ),
        question_json(
            f"{name}_reason",
            "select",
            _("Why does this photo need replacing?"),
            "",
            hint=_("Select a reason..."),
            options=[
                {"value": code, "label": str(words)}
                for code, (words, _feedback) in reasons.items()
            ],
            shownWith=f"{name}_decision",
            shownFor="needs_revision",
        ),
        picture=request.build_absolute_uri(slot["url"]),
    )


def _new_main_photo(request, shown):
    user_id = shown["profile"].user_id
    for slot in shown["workspace_photos"]:
        if not slot["is_main"] and slot["can_become_main"]:
            yield tell(
                request,
                joined(slot["label"], _("Make main photo")),
                address("coach_member_photo_swap", user_id),
                photo_field=slot["field"],
                photo_key=slot["photo_key"],
                target_field="photo_1",
                target_key=shown["photo_key"],
                next=request.website_path,
            )


# --- 2. Schedule ---


def _schedule_step(request, shown):
    profile, claim = shown["profile"], shown["claim"]
    if not claim.mine:
        yield text(
            _(
                "Take this member in the header above to unlock Call, SMS, WhatsApp, and call-time scheduling."
            )
            if claim.unclaimed
            else _(
                "Outreach tools are only available to the coach handling this member."
            )
        )
    else:
        if shown["needs_photo_review"]:
            yield photos_first(_workspace_part(request)("photos"))
        elif shown["can_invite"]:
            yield from call_times(request, shown, guided_verification="1")
        elif not profile.phone_verified or not profile.phone_number:
            yield text(
                _("A verified phone number is required to send a call invitation.")
            )
        else:
            yield text(_("Scheduling is unavailable for this review."))
        yield from _reach_out(request, shown)
    if shown["last_calls"]:
        yield heading(_("Recent contact attempts"), small=True)
        yield points_of(shown["last_calls"])
    if claim.mine:
        log = _workspace_part(request)("outcome-box", outcome="log")
        yield buttons(to(_("Log call outcome"), log, "second", instead=True))


def points_of(calls):
    return text("\n".join(contact_line(call) for call in calls), quiet=True)


def photos_first(path):
    return card(
        _("Review photos"),
        _("Review all photos and approve the main photo before suggesting call times."),
        "warning",
        to(_("Review photos"), path, instead=True),
    )


def call_state(invite):
    """``partials/_call_invite_status.html``"""
    if invite.state == "booked":
        start = invite.slot.start_at
        return joined(_("Confirmed"), local(start, "D j M, H:i")), "success"
    return {
        "offered": (_("Waiting for a reply"), "info"),
        "requested": (_("New times requested"), "warning"),
        "expired": (_("All proposed times have passed"), "warning"),
        "past": (_("Call time has passed"), "warning"),
    }.get(invite.state, (_("Verification call cancelled"), "muted"))


def call_times(request, shown, **kept):
    """``partials/_coach_call_invite.html``: propose times, change or cancel."""
    invite, profile = shown["call_invite"], shown["profile"]
    state = invite.state if invite else None
    kept["revision"] = str(invite.revision) if invite else ""
    path = address("coach_call_invite", profile.pk)
    earliest = shown["earliest"]
    yield heading(_("Schedule the verification call"), small=True)
    if invite:
        yield labels(call_state(invite))
    yield text(joined("15 min", _("Luxembourg time")), quiet=True)
    if shown.get("invite_error"):
        yield card(shown["invite_error"], tone="danger")
    if shown.get("welcome_receipt"):
        yield text(shown["welcome_receipt"], quiet=True)
    if state == "offered":
        yield points(
            *(local(start, "D j M, H:i") for start in invite.starts if start > earliest)
        )
    if state == "booked":
        yield text(_("Call the member at the confirmed time. Allow 15 minutes."))
    else:
        offer = _offer(request, shown, path, kept)
        if state == "offered":
            is_open = bool(shown.get("invite_draft"))
            yield fold(_("Replace proposed times"), *offer, is_open=is_open)
        else:
            yield from offer
    if state == "offered" or state == "booked" and invite.slot.start_at > earliest:
        title = (
            _("Cancel appointment") if state == "booked" else _("Withdraw invitation")
        )
        sure = _("Confirm cancellation and notify member")
        yield buttons(
            tell(
                request,
                title,
                path,
                "danger",
                (title, sure, title),
                action="cancel",
                **kept,
            )
        )


def _offer(request, shown, path, kept):
    draft = shown.get("invite_draft") or {}
    starts = [*(shown.get("invite_starts") or []), "", "", ""]
    with timezone.override("Europe/Luxembourg"):
        times = [
            {
                "value": f"{timezone.localtime(start):%Y-%m-%dT%H:%M}",
                "label": local(start, "D j M, H:i"),
            }
            for start in shown.get("suggested_times", [])
        ]
        limits = {
            "first": f"{timezone.localtime(shown['earliest']):%Y-%m-%dT%H:%M}",
            "last": f"{timezone.localtime(shown['latest']):%Y-%m-%dT%H:%M}",
        }
    yield text(
        _(
            "Suggest up to three times in the next 30 days. The member can confirm one or ask for other times on Crush.lu."
        ),
        quiet=True,
    )
    sections = [
        section_json(
            "",
            _(
                "The invitation appears on Crush.lu. Members who allow email updates also receive it by email."
            ),
            *(
                question_json(
                    f"start_{n}",
                    "datetime",
                    joined(f"{_('Option')} {n}", n > 1 and _("Optional")),
                    starts[n - 1],
                    options=times,
                    **limits,
                )
                for n in (1, 2, 3)
            ),
        )
    ]
    whatsapp = shown.get("wa_invite") or {}
    if whatsapp.get("enabled") and whatsapp["ready"]:
        sections.append(_by_whatsapp(shown["profile"], whatsapp, draft))
    elif whatsapp.get("enabled"):
        yield text(whatsapp["reason"], quiet=True)
    yield form(
        sections, tell(request, _("Send invitation"), path, action="offer", **kept)
    )


def _by_whatsapp(profile, whatsapp, draft):
    language = draft.get("language") or whatsapp["language"]
    previews = "\n\n".join(
        "\n".join(
            [
                joined(_("WhatsApp preview"), variant["label"]),
                variant["body"],
                *variant["buttons"],
            ]
        )
        for variant in whatsapp["variants"]
        if variant["code"] == language
    )
    return section_json(
        "",
        "",
        question_json(
            "send_whatsapp",
            "check",
            _("Also send via Crush WhatsApp"),
            draft.get("send_whatsapp", True),
        ),
        question_json(
            "whatsapp_language",
            "choice",
            _("WhatsApp language"),
            language,
            shownWith="send_whatsapp",
            options=[
                {"value": variant["code"], "label": variant["label"]}
                for variant in whatsapp["variants"]
            ],
            help="\n".join(
                [
                    joined(_("Preferred language"), spoken_language(profile)),
                    _("This choice applies to this invitation only."),
                    "",
                    previews,
                ]
            ),
        ),
    )


def _reach_out(request, shown):
    """Call or message the member oneself."""
    profile = shown["profile"]
    phone, invite = profile.phone_number, shown["call_invite"]
    crush_number = shown.get("crush_number_followup")
    sms = shown.get("sms_url") or (
        shown.get("sms_template_encoded")
        and phone
        and f"sms:{phone}?body={shown['sms_template_encoded']}"
    )
    is_open = not shown["can_invite"] or invite and invite.state == "booked"
    yield fold(
        _("Call or message directly"),
        tools(
            phone and to(f"{_('Call')} {phone}", f"tel:{phone}"),
            sms and to(_("SMS"), sms),
            shown.get("whatsapp_url") and to(_("WhatsApp"), shown["whatsapp_url"]),
            crush_number
            and crush_number.ready
            and tell(
                request,
                _("Send from Crush WhatsApp"),
                address("coach_call_whatsapp", profile.pk),
                guided_verification="1",
            ),
        ),
        crush_number
        and not crush_number.ready
        and text(crush_number.reason, quiet=True),
        *(
            self_booking(request, shown)
            if shown["booking_offer_enabled"] and not shown["needs_photo_review"]
            else []
        ),
        is_open=bool(is_open),
    )


def self_booking(request, shown):
    """``_self_booking_offer.html``"""
    submission = shown["submission"]
    if submission is None:
        return
    invite = getattr(submission, "call_invite", None)
    if invite and invite.status != "cancelled":
        if not shown.get("can_invite"):
            yield links(
                link(
                    _("View call details"),
                    address("coach_call", submission.profile_id),
                )
            )
        return
    offered = submission.fallback_offered_at
    if offered:
        expires = submission.booking_token_expires_at
        yield card(
            joined(_("Self-booking offered"), f"{timesince(offered)} {_('ago')}"),
            (
                _("Booking link valid for another %(expires)s.")
                % {"expires": timeuntil(expires)}
                if expires
                else _("Booking link sent by email.")
            ),
        )
        return
    offer = _("Offer self-booking now")
    yield card(
        _("Offer self-booking"),
        _(
            "Skip the 48-hour wait — email the candidate a link to book a screening slot themselves."
        ),
        "info",
        tell(
            request,
            offer,
            address("coach_offer_self_booking", submission.pk),
            "second",
            (offer, _("Send the self-booking link to this candidate now?"), offer),
        ),
    )


# --- 3. Outcome ---


def _outcome_step(request, shown):
    invite = shown["call_invite"]
    called = invite and invite.state == "past" and not shown["verify_via_call"]
    chosen = request.GET.get("outcome")
    parts = {
        "verify": (_("Verify"), _verify),
        "log": (_("Log call"), _log_contact),
        "revision": (_("Request changes"), _ask_for_changes),
        "reject": (_("Reject"), _reject),
    }
    if chosen not in parts:
        chosen = "log" if called or not shown["can_verify"] else "verify"
    here = _workspace_part(request)
    yield heading(_("Verification outcome"), small=True)
    yield text(
        _(
            "Verify the member, log a call attempt, request profile changes, or reject from one place."
        ),
        quiet=True,
    )
    yield tabs(
        *(
            tab(title, here("outcome-box", outcome=name), name == chosen)
            for name, (title, _build) in parts.items()
        )
    )
    path = address("coach_verify_workspace_outcome", shown["profile"].pk)
    yield from parts[chosen][1](request, shown, path)


def _note(name, label, hint):
    return question_json(name, "text", label, "", hint=hint)


def _verify(request, shown, path):
    if not shown["has_photo"]:
        yield card(
            _(
                "This member has no photo yet — ask them to upload one during the call (or use Request changes)."
            ),
            tone="warning",
        )
        return
    if not shown["can_verify"]:
        yield card(shown["verify_block_reason"], tone="warning")
        return
    title = _("Verify member")
    yield form(
        [
            section_json(
                "",
                "",
                question_json(
                    "how",
                    "choice",
                    _("How did you verify them?"),
                    "call" if shown["verify_via_call"] else "",
                    options=[
                        {"value": "call", "label": _("On a call")},
                        {"value": "other", "label": _("Another way")},
                    ],
                ),
                _note(
                    "reason",
                    _("Internal note (optional)"),
                    _("Optional note for the coach team..."),
                ),
            )
        ],
        tell(
            request,
            title,
            path,
            # The page asks for a tick; here it is a question.
            ask=(title, _("I checked this member's identity and photo"), title),
            action="verify",
            photo_key=shown["photo_key"],
            confirm="yes",
        ),
    )
    yield text(_("Verifying identity leaves photo decisions unchanged."), quiet=True)
    yield text(
        _(
            "Records coach verification, assigns you as their coach, and sends the welcome notification."
        ),
        quiet=True,
    )


def _log_contact(request, shown, path):
    claim = shown["claim"]
    if claim.taken or claim.premium_other:
        yield text(_("Call logging is disabled while another coach owns this member."))
        return

    def log(button, outcome, look=None):
        return tell(
            request, button, path, look, action="log_call", call_outcome=outcome
        )

    yield form(
        [
            section_json(
                "",
                "",
                _note(
                    "call_notes",
                    _("Call note (optional)"),
                    _("e.g. Left voicemail, asked to call back after 18:00..."),
                ),
            )
        ],
        log(_("Reached (follow-up needed)"), "reached"),
        log(_("No answer"), "no_answer", "second"),
        log(_("SMS sent"), "sms_sent", "second"),
        log(_("WhatsApp sent"), "whatsapp_sent", "second"),
    )


def _is_kept_out(request, claim):
    return (claim.taken or claim.premium_other) and not request.user.is_superuser


def _for_coaches():
    return _note(
        "coach_notes",
        _("Internal coach note (optional)"),
        _("Visible to coaches only..."),
    )


def _ask_for_changes(request, shown, path):
    if _is_kept_out(request, shown["claim"]):
        yield text(
            _("Requesting changes is disabled while another coach owns this member.")
        )
        return
    yield form(
        [
            section_json(
                "",
                "",
                question_json(
                    "feedback_to_user",
                    "text",
                    _("Feedback to member"),
                    "",
                    hint=_(
                        "Explain clearly what the member needs to update so we can verify their profile..."
                    ),
                    # A tap adds the words to the answer.
                    help=_("Quick feedback templates"),
                    options=[
                        {"value": item["body"], "label": f"+ {item['label']}"}
                        for item in shown["revision_templates"]
                    ],
                ),
                _for_coaches(),
            )
        ],
        tell(request, _("Request changes & notify member"), path, action="revision"),
    )


def _reject(request, shown, path):
    if _is_kept_out(request, shown["claim"]):
        yield text(_("Rejecting is disabled while another coach owns this member."))
        return
    title = _("Reject profile")
    yield form(
        [
            section_json(
                "",
                "",
                question_json(
                    "reject_reason",
                    "select",
                    _("Rejection reason"),
                    "",
                    hint=_("Select a reason..."),
                    options=[
                        {"value": code, "label": words}
                        for code, words in shown["reject_reasons"]
                    ],
                ),
                _note(
                    "feedback_to_user",
                    _("Message to member (required if no reason selected)"),
                    _("Explain the decision clearly and respectfully..."),
                ),
                _for_coaches(),
            )
        ],
        tell(
            request,
            title,
            path,
            "danger",
            (
                title,
                _("I confirm I want to reject this profile and notify the member"),
                title,
            ),
            action="reject",
            confirm_reject="yes",
        ),
    )


# --- Below the steps ---


def _member_facts(shown):
    profile, user = shown["profile"], shown["member"]
    not_set = _("Not set")
    submission = shown["submission"] or shown["latest_submission"]
    phone = profile.phone_number or not_set
    if profile.phone_verified:
        phone = joined(phone, f"✓ {_('verified')}")
    return fold(
        _("Member Overview"),
        labels(
            (profile.get_verification_status_display(), "info"),
            (profile.get_membership_tier_display(), "muted"),
            submission
            and submission.revision_round
            and (
                _("Resubmission · round %(n)s") % {"n": submission.revision_round},
                "warning",
            ),
        ),
        links(
            link(
                _("Member Overview"),
                address("coach_member_overview", user.pk),
                icon="person",
            )
        ),
        text(_("Verification overview"), quiet=True),
        checks_done(shown["verification_rows"], profile),
        heading(_("About & Event Identity"), small=True),
        facts(
            (_("Name"), user.get_full_name() or profile.display_name),
            (
                _("Age & Gender"),
                joined(
                    profile.age or not_set,
                    profile.gender and profile.get_gender_display(),
                ),
            ),
            (_("Location"), profile.location or not_set),
            (_("Phone"), phone),
            (_("Email"), user.email),
        ),
        identity(profile),
        old_texts(profile),
        *(
            chips(traits(shown[kind]), tone)
            for kind, tone in (
                ("qualities", "success"),
                ("defects", "warning"),
                ("sought_qualities", "info"),
            )
        ),
        heading(_("Preferences"), small=True),
        facts(
            (_("Preferred language"), spoken_language(profile)),
            (
                _("Event languages"),
                "\n".join(
                    LANGUAGE_NAMES.get(code, code)
                    for code in profile.event_languages or []
                )
                or not_set,
            ),
            (_("Age range"), age_wish(profile) or not_set),
            (_("Interested in"), genders(profile.preferred_genders) or not_set),
            (
                _("First step"),
                profile.first_step_preference
                and profile.get_first_step_preference_display(),
            ),
        ),
        heading(_("Account & Privacy"), small=True),
        facts(
            (_("Signup"), signed_up_with(shown["social_account"])),
            (_("Joined"), local(profile.created_at, "M j, Y")),
            (
                _("Last active"),
                user.last_login and f"{timesince(user.last_login)} {_('ago')}",
            ),
            (
                _("Events"),
                "\n".join(
                    joined(seat.event.title, local(seat.event.date_time, "j M"))
                    for seat in shown["event_registrations"]
                ),
            ),
        ),
        labels(
            shown_or_not(profile.show_full_name, _("Full name")),
            shown_or_not(profile.show_exact_age, _("Exact age")),
        ),
    )


def shown_or_not(is_shown, words):
    words = words.rstrip(" :")
    return (f"✓ {words}", "success") if is_shown else (f"✕ {words}", "muted")


def _call_guide(shown):
    profile, user = shown["profile"], shown["member"]
    greeting = _(
        "“Hi %(name)s, it's %(coach_name)s from Crush.lu. Do you have fifteen minutes?”"
    ) % {
        "name": user.first_name or profile.display_name,
        "coach_name": shown["coach"].user.first_name or _("your coach"),
    }
    needed = profile.verification_status == "incomplete" or not shown["has_photo"]
    return fold(
        _("Conversation guide"),
        stages(
            stage(_("Greeting & 15-min check"), greeting),
            stage(
                _("Languages & residence"),
                _(
                    "Which languages are they comfortable with at events? Profile says %(place)s — confirm Luxembourg or Greater Region."
                )
                % {"place": profile.location or "?"},
            ),
            stage(
                _("Who they are looking for"),
                _(
                    "Confirm gender and age range — update the filters in the live preview."
                ),
            ),
            stage(
                _("Help finish profile"),
                joined(
                    needed and _("Needed"),
                    _(
                        "Check if a clear main photo or bio is missing and offer to stay on while they finish it."
                    ),
                    by="\n",
                ),
            ),
            stage(
                _("Show who they could meet"),
                _(
                    "Ask them to open the Crush.lu app, then go live with the presentation."
                ),
            ),
            stage(
                _("What a crush means to them & next event"),
                _(
                    "“What does a crush mean to you?” Listen, explain how Crush.lu works, and invite them to an upcoming event."
                ),
            ),
        ),
    )


# --------------------------------------------------------------------------
# People from Connect, shown to the member during the call
# --------------------------------------------------------------------------


def presentation(request, shown, **kept):
    """``partials/_coach_presentation_live.html`` and the list to choose from.
    ``kept`` says which page the coach is on."""
    if shown["presentation"] and not shown["shortlist"]:
        yield from _presenting(request, shown, kept)
        return
    most, chosen = shown["max_candidates"], shown["filters"]
    yield text(
        _(
            "The ten best fits on Crush Connect. Pick up to %(max)s to present during the call. They are shown as members see them, and only while you present."
        )
        % {"max": most},
        quiet=True,
    )
    yield find(
        request,
        _("Update list"),
        question_json(
            "genders",
            "choices",
            _("Looking for"),
            list(chosen["genders"]),
            options=[
                {"value": code, "label": str(words)}
                for code, words in shown["gender_choices"]
            ],
        ),
        *(
            question_json(f"age_{end}", "scale", label, str(chosen[f"age_{end}"]))
            | {"min": 18, "max": 99}
            for end, label in (("min", _("Age from")), ("max", _("Age to")))
        ),
        part="presentation",
        **({"change": "1"} if shown["presentation"] else {}),
    )
    if not shown["shortlist"]:
        yield text(_("Nobody on Crush Connect fits these filters right now."))
        return
    yield form(
        [
            section_json(
                "",
                "",
                question_json(
                    "candidates",
                    "choices",
                    "",
                    [],
                    max=most,
                    isLarge=True,
                    options=[
                        _candidate(request, user, fit)
                        for user, fit in shown["shortlist"]
                    ],
                ),
            )
        ],
        tell(
            request,
            _("Prepare these (up to %(max)s)") % {"max": most},
            address("coach_call_prepare", shown["profile"].pk),
            genders=list(chosen["genders"]),
            age_min=str(chosen["age_min"]),
            age_max=str(chosen["age_max"]),
            **kept,
        ),
    )


def _candidate(request, user, fit):
    profile = user.crushprofile
    photo = _photo_json(request, profile, "photo_1")
    badge = _badge_json(profile)
    return {
        "value": str(user.pk),
        "label": with_age(user.first_name, profile),
        "text": f"{round(fit * 100)}%",
        "image": photo and photo["url"],
        "badges": (
            [badge["label"]]
            if badge and profile.public_verification.kind == "met"
            else []
        ),
    }


def _presenting(request, shown, kept):
    live, cards = shown["presentation"], shown["cards"]
    path = address("coach_presentation_action", live.pk)

    def do(button, action, look=None):
        return tell(request, button, path, look, action=action, **kept)

    if live.status == "prepared":
        yield text(
            _(
                "Ready. Ask them to open the Crush.lu app, then go live. You'll get a code to read out."
            )
        )
        yield rows(
            *(
                row(
                    user.first_name,
                    photos=filter(
                        None, [_photo_json(request, user.crushprofile, "photo_1")]
                    ),
                )
                for user in cards
            )
        )
        change = f"{request.website_path}?change=1&part=presentation"
        yield buttons(
            do(_("Go live"), "live"),
            to(_("Change"), change, "second", instead=True),
        )
        return
    yield card(
        strip_tags(_("Code to read out: <b>%(code)s</b>") % {"code": live.code}),
        template_words("partials/_coach_presentation_joined.html", presentation=live),
        "success" if live.joined_at else "warning",
    )
    yield text(
        _(
            "%(name)s opens crush.lu/id/live in the app and types the code. They see the person you're on."
        )
        % {"name": shown["member"].first_name},
        quiet=True,
    )
    for number, user in enumerate(cards):
        if number == live.current_index:
            photo = _photo_json(request, user.crushprofile, "photo_1")
            yield panel(
                "",
                photo
                and {
                    "kind": "picture",
                    "url": photo["url"],
                    "text": user.first_name,
                },
                heading(with_age(user.first_name, user.crushprofile), small=True),
                text(f"{number + 1} / {len(cards)}", quiet=True),
            )
    yield tools(
        do(f"← {_('Previous')}", "prev"),
        do(f"{_('Next')} →", "next"),
    )
    yield buttons(do(_("End presentation"), "end", "danger"))


# --------------------------------------------------------------------------
# The page for the call
# --------------------------------------------------------------------------


@coach_screen("coach_call")
def call_page(request, shown, profile_id):
    from .services.public_verification import verification_details

    profile, user, claim = shown["profile"], shown["member"], shown["claim"]
    calls = shown["last_calls"]
    state = (
        _("Waiting for the verification call")
        if profile.verification_status == "pending"
        else _("Profile not finished yet")
    )
    overview = address("coach_member_overview", user.pk)
    part = request.GET.get("part")
    log = address("coach_unverified_log_call", profile.pk)
    return page(
        _("Verification call"),
        panel(
            with_age(profile.display_name, profile),
            text(joined(state, spoken_language(profile)), quiet=True),
            *(
                text(
                    _("Last contact: %(result)s, %(age)s ago")
                    % {
                        "result": call.get_result_display(),
                        "age": timesince(call.attempt_date),
                    },
                    quiet=True,
                )
                for call in calls[:1]
            ),
            photo=_photo_json(request, profile, "photo_1"),
            path=overview,
        ),
        buttons(
            claim.mine
            and to(
                f"{_('Call')} {profile.phone_number}", f"tel:{profile.phone_number}"
            ),
            to(_("Open profile"), overview, "second"),
        ),
        *(
            [photos_first(address("coach_verify_workspace", profile.pk, part="photos"))]
            if shown.get("needs_photo_review")
            else call_times(request, shown) if shown.get("can_invite") else []
        ),
        *_arrange(request, shown),
        fold(
            _("Verification overview"),
            checks_done(verification_details(profile), profile),
        ),
        fold(_("Conversation guide"), _long_guide(request, profile)),
        heading(_("Outcome"), small=True),
        buttons(to(_("Verify on their profile"), f"{overview}?via=call")),
        (claim.kind == "mine" or claim.claimable)
        and tools(
            tell(request, _("Reached"), log, outcome="reached", back="call"),
            tell(request, _("No answer"), log, outcome="no_answer", back="call"),
        ),
        fold(
            _("Who they could meet"),
            *presentation(request, shown),
            is_open=part == "presentation" or bool(shown["presentation"]),
        ),
        refresh=_until_joined(shown),
    )


def _arrange(request, shown):
    """``partials/_call_claim_panel.html``"""
    profile, claim = shown["profile"], shown["claim"]
    if claim.kind == "premium_other":
        yield card(
            _("Premium member of %(name)s") % {"name": claim.coach.user.first_name},
            _(
                "Premium members choose their own coach, so only their coach contacts and verifies them."
            ),
        )
    elif claim.kind == "taken":
        yield card(
            _("%(name)s is on this member") % {"name": claim.coach.user.first_name},
            _(
                "Pick someone else from the call queue. You can take this member over after a week without contact, or three weeks after their coach took them, unless a call time is proposed or booked."
            ),
            "warning",
        )
    elif claim.kind == "free":
        yield card(
            _("Take this member"),
            _(
                "They become yours for up to three weeks: other coaches see you are on it, and you get the contact tools to arrange the call. If you verify them, you become their coach."
            ),
            "info",
            tell(
                request,
                _("Take this member"),
                address("coach_call_claim", profile.pk),
            ),
        )
    else:
        yield from _contact_tools(request, shown)
    if shown["last_calls"]:
        yield heading(_("Contact attempts"), small=True)
        yield points_of(shown["last_calls"])


def _contact_tools(request, shown):
    profile = shown["profile"]
    phone, sms = profile.phone_number, shown.get("sms_template_encoded")
    whatsapp = shown.get("whatsapp_url")
    crush_number = shown.get("crush_number_followup")
    log = address("coach_unverified_log_call", profile.pk)
    yield panel(
        _("Reach out and arrange the call"),
        text(
            _(
                "Messages are written in the member's language. Open them on your own phone, then log what you sent."
            ),
            quiet=True,
        ),
        tools(
            to(_("Call"), f"tel:{phone}"),
            sms and to(_("SMS template"), f"sms:{phone}?body={sms}"),
            whatsapp and to(_("WhatsApp"), whatsapp),
            crush_number
            and crush_number.ready
            and tell(
                request,
                _("Send from your Crush WhatsApp"),
                address("coach_call_whatsapp", profile.pk),
            ),
        ),
        crush_number
        and not crush_number.ready
        and text(crush_number.reason, quiet=True),
        text(_("Log")),
        tools(
            *(
                tell(request, button, log, outcome=outcome, back="call")
                for button, outcome, is_offered in (
                    (_("I sent an SMS"), "sms_sent", sms),
                    (_("I sent a WhatsApp message"), "whatsapp_sent", whatsapp),
                    (_("No answer"), "no_answer", True),
                    (_("Reached"), "reached", True),
                )
                if is_offered
            )
        ),
        *(self_booking(request, shown) if shown["booking_offer_enabled"] else []),
    )


def _long_guide(request, profile):
    hello = _(
        "“Hi %(name)s, it's %(coach)s from Crush.lu. Do you have ten minutes?”"
    ) % {"name": profile.user.first_name, "coach": request.user.first_name}
    place = _("Profile says: %(place)s. Luxembourg or a neighbouring country?") % {
        "place": profile.location or "?"
    }
    lines = [
        (_("Hello and time to talk"), hello),
        (_("Language"), _("Which languages are they comfortable with at events?")),
        (_("Where they live"), place),
        (
            _("Who they are looking for"),
            _("Gender and age range. Set them in the presentation on the right."),
        ),
        profile.verification_status == "incomplete"
        and (
            _("Help them finish their profile"),
            _(
                "What stopped them? Photo, a question, time? Offer to stay on while they finish it."
            ),
        ),
        (
            _("Show who they could meet"),
            _("Ask them to open the Crush.lu app, then go live with the presentation."),
        ),
        (
            _("What a crush means to them"),
            _(
                "“What does a crush mean to you?” A relationship, someone to go out with, new friends? Listen, and tell them how Crush.lu can help."
            ),
        ),
        (
            _("Their questions and next event"),
            _("Invite them to an upcoming event, where they meet a coach in person."),
        ),
    ]
    return stages(*(stage(*line) for line in lines if line))


coach_forms(
    "coach_verify_photos",
    "coach_verify_workspace_outcome",
    "coach_verify_member",
    "coach_reassign_submission",
    "coach_offer_self_booking",
    "coach_call_claim",
    "coach_call_whatsapp",
    "coach_call_prepare",
    "coach_presentation_action",
)
coach_forms("coach_call_invite", ticks={"send_whatsapp": "1"})


# --------------------------------------------------------------------------
# Everything about a member
# --------------------------------------------------------------------------

_REVIEW = {
    "approved": "success",
    "pending": "warning",
    "rejected": "danger",
    "revision": "warning",
}


@coach_screen("coach_member_overview")
def overview(request, shown, user_id):
    profile, user = shown["profile"], shown["member"]
    if profile is None:
        return page(
            _("Member Overview"),
            heading(f"{user.first_name} {user.last_name}".strip() or user.username),
            text(user.email, quiet=True),
            labels((_("No Crush Profile"), "muted")),
            *_history(shown),
        )
    via_call = request.GET.get("via") == "call"
    more = {"from": "member", **({"via": "call"} if via_call else {})}
    has_photo = profile.photo_1 or profile.photo_2 or profile.photo_3
    return page(
        _("Member Overview"),
        _seen(shown["user_activity"]),
        member(
            {
                **as_members_see(request, profile),
                "name": profile.display_name,
                "ageRange": None,
                "languages": [],
            },
            rows=_who_they_are(shown),
        ),
        _states(profile),
        has_photo
        and links(
            link(
                _("Adjust photo framing"),
                address("coach_member_photos", user.pk),
                icon="photo",
            )
        ),
        profile.is_approved
        and links(
            link(
                _("View Top Matches"),
                address("coach_member_matches", user.pk),
                icon="heart",
            )
        ),
        profile.verification_status != "verified"
        and card(
            _("Verification Workspace"),
            _("Review photos, arrange a call, then record the outcome."),
            "warning",
            to(
                _("Open Verification Workspace"),
                address("coach_verify_workspace", profile.pk, **more),
            ),
        ),
        fold(
            _("Verification overview"),
            checks_done(_details(profile), profile),
        ),
        *_personality(shown),
        *_wishes(profile),
        _real_person(shown["real_person_card"]),
        *_review(request, shown),
        *_history(shown),
    )


def _details(profile):
    from .services.public_verification import verification_details

    return verification_details(profile)


def _seen(activity):
    if activity is None:
        return None
    seen = f"{_('Last seen')} {timesince(activity.last_seen)} {_('ago')}"
    days, visits = activity.days_inactive, activity.total_visits
    return labels(
        (_("Online now"), "success") if activity.is_online else (seen, "muted"),
        days > 0 and (f"{days} {_('days inactive')}", "muted"),
        visits and (f"{visits} {_('visits')}", "muted"),
        activity.uses_pwa and (_("PWA user"), "info"),
        activity.needs_reengagement and (_("Needs re-engagement"), "warning"),
    )


def _who_they_are(shown):
    profile, user = shown["profile"], shown["member"]
    age = profile.age and (
        f"{profile.age} {_('years old')}"
        if profile.show_exact_age
        else profile.age_range
    )
    phone = profile.phone_number
    if phone and profile.phone_verified:
        phone = f"{phone} ✓"
    completion = profile.completion_status
    signup = {
        "linkedin_oauth2": _("LinkedIn signup"),
        "facebook": _("Facebook signup"),
        "google": _("Google signup"),
        "microsoft": _("Microsoft signup"),
        "apple": _("Apple signup"),
    }
    account = shown["social_account"]
    zodiac = shown["zodiac_info"]
    return [
        (_("Age & Gender"), joined(age, profile.get_gender_display())),
        (_("Location"), profile.location),
        (_("Phone"), phone),
        (_("Email"), user.email),
        (_("Joined"), local(profile.created_at, "M j, Y")),
        (
            _("Signup"),
            joined(
                (
                    signup.get(account.provider, _("Social signup"))
                    if account
                    else _("Email signup")
                ),
                completion
                and (
                    _("Submitted")
                    if completion == "submitted"
                    else profile.get_completion_status_display()
                ),
            ),
        ),
        (
            _("Last active"),
            user.last_login and f"{timesince(user.last_login)} {_('ago')}",
        ),
        (
            _("Zodiac"),
            zodiac
            and joined(
                f"{zodiac['western_emoji']} {zodiac['western_sign']}"
                f" ({zodiac['western_element']})",
                f"{zodiac['chinese_emoji']} {zodiac['chinese_animal']}",
            ),
        ),
    ]


def _states(profile):
    points = profile.referral_points
    return labels(
        *badges(profile),
        (
            (_("Approved"), "success")
            if profile.is_approved
            else (_("Not Approved"), "warning")
        ),
        (profile.get_membership_tier_display(), "muted"),
        shown_or_not(profile.show_full_name, _("Full Name")),
        shown_or_not(profile.show_exact_age, _("Exact Age")),
        points > 0 and (f"⭐ {points} {_('referral pts')}", "muted"),
    )


def _personality(shown):
    profile = shown["profile"]
    chosen = identity(profile)
    if chosen:
        yield panel(_("Event Identity"), chosen)
    yield old_texts(profile)
    kinds = [
        (_("My Qualities"), shown["qualities"], "success"),
        (_("My Defects"), shown["defects"], "warning"),
        (_("Seeking"), shown["sought_qualities"], "info"),
    ]
    if any(items for _title, items, _tone in kinds):
        blocks = []
        for title, items, tone in kinds:
            if items:
                blocks += [text(title, quiet=True), chips(traits(items), tone)]
        yield panel(_("Personality"), *blocks)


def _wishes(profile):
    known = [code for code in profile.event_languages or [] if code in LANGUAGE_NAMES]
    lines = [
        (_("Event languages"), "\n".join(LANGUAGE_NAMES[code] for code in known)),
        (_("Age range"), age_wish(profile)),
        (_("Interested in"), genders(profile.preferred_genders)),
        (
            _("First step"),
            profile.first_step_preference
            and profile.get_first_step_preference_display(),
        ),
    ]
    if any(words for _label, words in lines):
        yield panel(_("Languages & Preferences"), facts(*lines))


def _real_person(shown):
    if not shown:
        return None
    check = shown["check"]
    badge = {
        "video": _("Badge: video-verified by a coach"),
        "voice": _("Badge: spoke with a coach"),
    }.get(shown["badge_medium"], _("No badge from a real-person check"))
    if shown["badge_medium"] and not shown["badge_visible"]:
        badge = f"{badge} ({_('not shown to members yet')})"
    if not check:
        return panel(_("Real-person check"), text(_("No check yet.")), text(badge))
    open_id = check["open_id"]
    return panel(
        _("Real-person check"),
        check["purpose"] == "connect_week"
        and text(_("Connect Week video verification"), quiet=True),
        text(
            joined(
                check["status_label"],
                check["medium_label"],
                local(check["at"], "M d, Y"),
            )
        ),
        text(badge, quiet=True),
        buttons(
            open_id
            and to(
                _("Continue the check"),
                address("coach_real_person_check", open_id),
                "second",
            )
        ),
    )


def _review(request, shown):
    review, coach = shown["latest_submission"], shown["coach"]
    if review is None:
        return
    words = {
        "approved": _("Approved"),
        "pending": _("Pending"),
        "rejected": _("Rejected"),
        "revision": _("Revision Requested"),
        "recontact_coach": _("Recontact Coach"),
    }.get(review.status, "")
    assigned = _("Unassigned")
    if review.coach:
        assigned = person_name(review.coach.user)
        if review.coach == coach:
            assigned = f"{assigned} {_('You')}"
    called = review.review_call_date
    yield panel(
        _("Profile Review"),
        labels(
            (words, _REVIEW.get(review.status, "info")),
            review.review_call_completed and (_("Call Completed"), "success"),
        ),
        facts(
            (_("Reviewed"), review.reviewed_at and local(review.reviewed_at, "M j, Y")),
            (_("Assigned Coach"), assigned),
            (_("Coach Notes"), review.coach_notes),
            (
                _("Review Call Details"),
                called
                and joined(
                    local(called, "M j, Y g:i A"),
                    review.review_call_notes,
                    *(
                        f"{'✓' if is_done else '✕'} {name}"
                        for name, is_done in (
                            review.review_call_checklist or {}
                        ).items()
                    ),
                    by="\n",
                ),
            ),
            (_("Feedback Sent to User"), review.feedback_to_user),
        ),
        *_who_reviews(request, shown, review),
        *_earlier_reviews(shown["all_submissions"]),
    )


def _who_reviews(request, shown, review):
    coach = shown["coach"]
    path = address("coach_reassign_submission", review.pk)
    is_mine = review.coach == coach
    if review.status == "pending" and not is_mine:
        yield text(
            (
                _(
                    "Assigned to %(name)s. Claim the review or reassign to yourself to review this profile."
                )
                % {"name": person_name(review.coach.user)}
                if review.coach
                else _("No coach assigned. Claim this review to start.")
            ),
            quiet=True,
        )
    if not shown["review_open"]:
        return
    if not is_mine:
        yield buttons(tell(request, _("Claim Review"), path, action="claim"))
    others = [other for other in shown["all_coaches"] if other != review.coach]
    yield form(
        [
            section_json(
                "",
                "",
                question_json(
                    "target_coach_id",
                    "select",
                    _("Reassign to..."),
                    "",
                    hint=_("Reassign to..."),
                    options=[
                        {
                            "value": str(other.pk),
                            "label": person_name(other.user)
                            + ("" if other.can_accept_reviews() else f" ({_('full')})"),
                        }
                        for other in others
                    ],
                ),
            )
        ],
        tell(request, _("Reassign"), path, "second", action="reassign"),
    )


def _earlier_reviews(reviews):
    if len(reviews) < 2:
        return
    words = {
        "approved": _("Approved"),
        "pending": _("Pending"),
        "rejected": _("Rejected"),
        "revision": _("Revision"),
        "recontact_coach": _("Recontact"),
    }
    yield fold(
        _("Submission History"),
        text(
            "\n".join(
                joined(
                    local(review.submitted_at, "M j, Y"),
                    words.get(review.status),
                    review.coach and person_name(review.coach.user),
                )
                for review in reviews
            )
        ),
    )


# --- What happened so far ---


def _history(shown):
    calls, sessions = shown["call_attempts"], shown["coach_sessions"]
    if calls or sessions:
        yield fold(
            _("Coach Interactions"),
            calls and heading(_("Call Attempts"), small=True),
            rows(*map(_contact, calls)),
            sessions and heading(_("Coach Sessions"), small=True),
            rows(*map(_session, sessions)),
        )
    seats = shown["event_registrations"]
    yield fold(
        f"{_('Event History')} {len(seats)}",
        rows(*map(_seat, seats)) or text(_("No event registrations yet.")),
        is_open=True,
    )
    user = shown["member"]
    connections, sparks = shown["connections"], shown["crush_sparks"]
    if connections:
        yield fold(
            f"{_('Connections')} {len(connections)}",
            rows(*(_connection(user, item) for item in connections)),
        )
    if sparks:
        yield fold(
            f"{_('Crush Sparks')} {len(sparks)}",
            rows(*(_spark(user, spark) for spark in sparks)),
        )


def _contact(attempt):
    title = {
        "success": _("Call Completed"),
        "failed": _("Call Failed"),
        "sms_sent": _("SMS Sent"),
        "whatsapp_sent": _("WhatsApp Sent"),
        "event_invite_sms": _("Event Invite SMS"),
        "custom_sms": _("Custom SMS"),
    }.get(attempt.result, "")
    if attempt.failure_reason:
        title = f"{title} ({attempt.get_failure_reason_display()})"
    who = attempt.coach.user if attempt.coach else attempt.logged_by
    return row(
        title,
        joined(
            attempt.notes,
            joined(local(attempt.attempt_date, "M j, Y"), who and person_name(who)),
            by="\n",
        ),
    )


def _session(session):
    state = ""
    if session.completed_at:
        state = _("Completed")
    elif session.scheduled_at:
        state = f"{_('Scheduled')} {local(session.scheduled_at, 'M j')}"
    return row(
        session.get_session_type_display(),
        joined(
            session.notes,
            joined(
                local(session.created_at, "M j, Y"), person_name(session.coach.user)
            ),
            by="\n",
        ),
        state,
    )


def _seat(seat):
    event = seat.event
    state = {
        "confirmed": _("Confirmed"),
        "attended": _("Attended"),
        "waitlist": _("Waitlist"),
        "applied": _("Applied"),
        "not_selected": _("Not selected"),
        "pending": _("Pending"),
        "cancelled": _("Cancelled"),
        "no_show": _("No Show"),
    }.get(seat.status, "")
    missed = seat.missed_out and (
        _("Was on the waitlist")
        if seat.status in ("waitlist", "waitlist_closed")
        else _("Applied, never selected")
    )
    checked_in, paid = seat.checked_in_at, seat.payment_date
    guest = seat.bringing_guest and f"+1: {seat.guest_name or _('Guest')}"
    return row(
        event.title,
        joined(
            joined(local(event.date_time, "D, M j, Y \\a\\t g:i A"), event.location),
            missed,
            seat.dietary_restrictions,
            guest,
            checked_in and f"{_('Checked in')} {local(checked_in, 'g:i A')}",
            seat.payment_confirmed
            and f"✓ {_('Paid')} {local(paid, 'M j') if paid else ''}".strip(),
            seat.accessibility_needs,
            seat.special_requests,
            by="\n",
        ),
        _("No spot") if seat.missed_out else state,
        actions=[to(_("View"), address("coach_event_detail", event.pk), "quiet")],
    )


def _connection(user, item):
    if item.requester == user:
        other = item.recipient
        title = f"{_('Requested')} → {other.first_name or other.username}"
    else:
        other = item.requester
        title = f"{other.first_name or other.username} → {_('Received')}"
    state = {
        "accepted": _("Accepted"),
        "pending": _("Pending"),
        "declined": _("Declined"),
        "coach_reviewing": _("Coach Reviewing"),
        "coach_approved": _("Coach Approved"),
        "shared": _("Shared"),
    }.get(item.status, "")
    return row(
        title, joined(item.event.title, local(item.requested_at, "M j, Y")), state
    )


def _spark(user, spark):
    is_sender = spark.sender == user
    if is_sender:
        other = spark.recipient
        name = other.first_name if other else f"({_('unidentified')})"
        title = f"{_('Sent')} → {name}"
    else:
        title = f"{spark.sender.first_name} → {_('Received')}"
    state = {
        "requested": _("Requested"),
        "pending_review": _("Pending Review"),
        "coach_approved": _("Coach Approved"),
        "coach_assigned": _("Coach Assigned"),
        "journey_created": _("Journey Created"),
        "delivered": _("Delivered"),
        "completed": _("Completed"),
        "cancelled": _("Cancelled"),
        "expired": _("Expired"),
    }.get(spark.status, "")
    coach = spark.assigned_coach
    return row(
        title,
        joined(
            joined(spark.event.title, local(spark.created_at, "M j, Y")),
            is_sender and spark.sender_description and f'"{spark.sender_description}"',
            coach and person_name(coach.user),
            by="\n",
        ),
        state,
    )
