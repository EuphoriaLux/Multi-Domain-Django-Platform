"""Members' photos for their coaches, as screens of the member app: which part of
a photo every crop keeps, and the review of new photos, see
``api_member_app_coach``."""

from django.utils.translation import gettext as _

from .api_member_app import _error
from .api_member_app_coach import (
    address,
    answer_json,
    ask,
    coach_forms,
    coach_screen,
    here,
    tell,
    went,
)
from .api_member_app_form import question_json, section_json
from .api_member_app_screens import (
    buttons,
    card,
    chips,
    done,
    facts,
    fold,
    form,
    heading,
    labels,
    link,
    links,
    member,
    notice,
    page,
    panel,
    screen,
    tab,
    tabs,
    text,
    to,
    tools,
)
from .api_member_app_screens_coach_member import (
    as_members_see,
    joined,
    photo_state,
)

# --------------------------------------------------------------------------
# The part of a photo that every crop keeps
# --------------------------------------------------------------------------


@coach_screen("coach_member_photos")
def photos(request, shown, user_id):
    profile, slots = shown["profile"], shown["slots"]
    waiting = shown["pending_slot_count"]
    if shown["from_verify"] or shown["is_unverified"]:
        back = link(_("Back to Verification Workspace"), shown["verify_workspace_url"])
    else:
        back = link(_("Member Overview"), address("coach_member_overview", user_id))
    return page(
        _("Photo framing"),
        heading(profile.display_name),
        shown["is_unverified"]
        and text(
            _("%(name)s won’t receive photo updates until verification is complete.")
            % {"name": profile.display_name},
            quiet=True,
        ),
        *(_photo(request, shown, slot) for slot in slots),
        not slots and text(_("This member has no photos yet.")),
        slots
        and fold(
            _("How %(name)s's profile looks to members")
            % {"name": profile.display_name},
            member(as_members_see(request, profile)),
            text(_("Members see only approved photos."), quiet=True),
        ),
        waiting
        and buttons(
            tell(
                request,
                f"✓ {_('Approve all pending photos')} ({waiting})",
                address("coach_member_photo_approve", user_id),
                mode="all",
                next=here(request),
                **{f"{slot['field']}_key": slot["photo_key"] for slot in slots},
            )
        ),
        links(back),
    )


def _photo(request, shown, slot):
    user_id = shown["profile"].user_id
    this = {
        "photo_field": slot["field"],
        "photo_key": slot["photo_key"],
        "next": here(request),
    }

    def do(button, url_name, look=None, **data):
        path = address(url_name, user_id)
        return tell(request, button, path, look, **this, **data)

    can_approve = not slot["is_approved"] and slot["review_status"] != "flagged_fake"
    tone = "success" if slot["is_approved"] else "warning"
    return panel(
        slot["label"],
        labels((photo_state(slot), tone)),
        slot["is_replacement"]
        and text(
            _(
                "Members still see the earlier approved photo in this slot. This framing applies once a coach approves this photo."
            ),
            quiet=True,
        ),
        _framing(request, slot, do),
        tools(
            can_approve and do(_("Approve"), "coach_member_photo_approve"),
            *(
                do(f"{sign} {words}".strip(), "coach_member_photo_polish", operation=op)
                for sign, words, op in (
                    ("↶", _("Left"), "rotate_left"),
                    ("↷", _("Right"), "rotate_right"),
                    ("", _("Enhance"), "auto_enhance"),
                )
            ),
        ),
        *(_order(shown, slot, do, can_approve) if not slot["is_main"] else []),
    )


def _framing(request, slot, do):
    """The photo with the point that stays visible, and the crops that members
    see. A tap or a drag moves the point; ``save`` gets it as ``focus_x`` and
    ``focus_y``, in per cent."""
    return {
        "kind": "framing",
        "url": request.build_absolute_uri(slot["url"]),
        "text": str(slot["label"]),
        "focus": [slot["focus_x"], slot["focus_y"]],
        "help": _("Drag the marker to the face. Changes save on release."),
        "save": do(_("Save framing"), "coach_member_photo_focus"),
        "reset": (
            do(_("Use the default"), "coach_member_photo_focus", "quiet", reset=True)
            if slot["has_focus"]
            else None
        ),
        "crops": [
            {"label": _("Avatar"), "width": 64, "ratio": 1, "isRound": True},
            {"label": _("Event lobby"), "width": 96, "ratio": 1},
            {"label": _("Connect card, phone"), "width": 112, "ratio": 0.8},
            {"label": _("Connect card, wider screens"), "width": 160, "ratio": 1.25},
        ],
        "presets": [
            {"label": _("Upper Face"), "focus": [50, 20]},
            {"label": _("Portrait Default"), "focus": [50, 25]},
            {"label": _("Center"), "focus": [50, 50]},
            {"label": _("Left ⅓"), "focus": [35, 25]},
            {"label": _("Right ⅓"), "focus": [65, 25]},
        ],
    }


def _order(shown, slot, do, can_approve):
    """Everything but the main photo can move up."""
    to_main = {"target_field": "photo_1", "target_key": shown["main_key"]}
    promote = None
    if slot["can_become_main"]:
        promote = do(_("Make main photo"), "coach_member_photo_swap", **to_main)
    elif can_approve:
        promote = do(
            f"★ {_('Approve & Make main photo')}",
            "coach_member_photo_approve",
            make_main="1",
        )
    previous = slot["previous_field"]
    yield tools(
        promote,
        previous
        and previous != "photo_1"
        and do(
            _("Move up"),
            "coach_member_photo_swap",
            target_field=previous,
            target_key=slot["previous_key"],
        ),
    )
    yield text(
        " ".join(
            filter(
                None,
                [
                    (
                        _(
                            "No email is sent to the member while verification is in progress."
                        )
                        if shown["is_unverified"]
                        else _(
                            "The member is told about every change to the order of their photos."
                        )
                    ),
                    can_approve
                    and _(
                        "Approve this photo first, or use the button above to approve and promote it in one step."
                    ),
                    shown["main_is_verified"]
                    and slot["can_become_main"]
                    and _(
                        "The current main photo was verified in person: the new main photo has no verified-photo badge until a coach verifies it at an event."
                    ),
                ],
            )
        ),
        quiet=True,
    )


def _framing_said(data):
    if data.get("reset"):
        return _("Back to the default framing.")
    return _("Framing saved.")


coach_forms(
    "coach_member_photo_swap",
    "coach_member_photo_approve",
    "coach_member_photo_polish",
)
coach_forms("coach_member_photo_focus", says=_framing_said)


# --------------------------------------------------------------------------
# New photos
# --------------------------------------------------------------------------


@coach_screen("coach_photo_review_deck")
def new_photos(request, shown):
    """One member at a time, with a decision for every new photo."""
    scope, cards = shown["scope"], shown["initial_cards"]
    here = address("coach_photo_review_deck", scope=scope)
    undo = request.GET.get("undo")
    head = [
        heading(_("Photo Review Deck")),
        text(f"{shown['total_waiting']} {_('waiting')}", quiet=True),
        tabs(
            *(
                tab(
                    title,
                    address("coach_photo_review_deck", scope=name),
                    name == scope,
                )
                for name, title in (
                    ("connect", _("Crush Connect")),
                    ("all", _("Crush overall")),
                )
            )
        ),
        tools(
            undo
            and tell(
                request,
                _("Undo"),
                address("coach_photo_review_undo"),
                log_id=int(undo) if undo.isdigit() else 0,
                scope=scope,
            )
        ),
    ]
    if not cards:
        return page(
            _("Photo Review Deck"),
            *head,
            notice(
                _("No more members in this review pass."),
                "",
                to(_("Start a New Review Pass"), here, instead=True),
            ),
        )
    who = cards[0]
    after = address("coach_photo_review_deck", scope=scope, cursor=who["queue_cursor"])
    pending = [photo for photo in who["photos"] if photo["is_pending"]]
    others = [photo for photo in who["photos"] if not photo["is_pending"]]
    return page(
        _("Photo Review Deck"),
        *head,
        heading(who["display_name"], small=True),
        text(joined(who["age"], who["gender"]), quiet=True),
        text(joined(who["location"], who["dob_label"]), quiet=True),
        text(who["member_since_label"], quiet=True),
        who["risk_flags"]
        and card(
            _("Inconsistency / Risk Flags"),
            joined(*who["risk_flags"]),
            "warning",
        ),
        labels(
            who["is_luxid_verified"] and (_("LuxID Verified"), "success"),
            who["has_attended_event"] and (_("Event Attended"), "success"),
            (who["phone_badge"], "muted"),
        ),
        form(
            [
                _decision(request, photo, shown["photo_review_reason_choices"])
                for photo in pending
            ],
            tell(
                request,
                _("Submit Decision"),
                address("coach_photo_review_decide"),
                profile_id=who["id"],
                scope=scope,
                keys={photo["field"]: photo["photo_key"] for photo in pending},
            ),
        ),
        buttons(to(_("Skip"), after, "second", instead=True)),
        *(
            panel(
                "",
                _picture(request, photo),
                text(joined(photo["label"], photo["status_label"])),
            )
            for photo in others
        ),
        links(link(_("Adjust photo framing"), who["framing_url"], icon="photo")),
        _about(who),
        fold(
            _("Flag or Request Revision"),
            text(
                _(
                    "Fake profiles are excluded from Connect, and the flag is sent on its own. Other reasons ask the member to replace this photo."
                )
            ),
            text(
                _(
                    "For photo replacement requests, the selected reason is sent in the member's language. Coach notes stay internal."
                )
            ),
            text(
                _(
                    "Each card is one member. Decide every photo waiting for review; the member gets one message listing the photos to replace. While a card is in your deck, other coaches do not get it. Reviews are shared between both queues."
                )
            ),
        ),
        text(
            _(
                "Online photo review does not verify identity or in-person photo authenticity."
            ),
            quiet=True,
        ),
    )


def _picture(request, photo):
    return {
        "kind": "picture",
        "url": request.build_absolute_uri(photo["url"]),
        "text": str(photo["label"]),
    }


def _decision(request, photo, reasons):
    name = photo["field"]
    flagged = {"shownWith": f"{name}_decision", "shownFor": "flag"}
    return section_json(
        photo["label"],
        (
            _(
                "This photo replaces one a coach already approved. Members keep seeing the approved photo until you approve this one."
            )
            if photo["is_replacement"]
            else ""
        ),
        question_json(
            f"{name}_decision",
            "choice",
            "",
            "",
            options=[
                {"value": "approved", "label": _("Approve")},
                {"value": "flag", "label": _("Flag / Reject")},
            ],
        ),
        question_json(
            f"{name}_reason",
            "select",
            _("Photo review reason"),
            "",
            hint=_("Select a reason..."),
            options=[{"value": code, "label": str(words)} for code, words in reasons],
            **flagged,
        ),
        question_json(
            f"{name}_notes",
            "text",
            _("Internal coach note (optional, 255 characters maximum)"),
            "",
            max=255,
            **flagged,
        ),
        picture=request.build_absolute_uri(photo["url"]),
    )


def _about(who):
    rows = [
        (_("Work"), who["work"]),
        (_("Education"), who["education"]),
        (_("Height"), who["height"]),
        (_("Looking for"), who["relationship_goal"]),
        (_("Languages"), ", ".join(who["languages"])),
        (_("Bio"), who["bio"] or _("No bio written yet.")),
        (who["story_prompt"], who["story_text"]),
        (_("Lifestyle Pace & Energy"), joined(*who["lifestyle_tags"])),
    ]
    interests = who["interests"]
    return panel(
        "",
        facts(*rows),
        interests and text(_("Interests & Hobbies"), quiet=True),
        interests and chips(interests, "muted"),
    )


@screen("coach_photo_review_decide")
def decide(request, data):
    """The answers for each photo as the decisions that the page sends."""
    if data is None:
        return _error("invalid_request", 405)
    decisions = []
    for field, key in (data.get("keys") or {}).items():
        decision, reason = data.get(f"{field}_decision"), data.get(f"{field}_reason")
        if decision == "flag":
            is_fake = reason == "fake_profile"
            decision = "flagged_fake" if is_fake else "needs_revision"
        item = {
            "photo_field": field,
            "photo_key": key,
            "decision": decision or "",
            "reason": reason if decision not in (None, "approved") else "",
            "notes": data.get(f"{field}_notes") or "",
        }
        if decision == "flagged_fake":
            # It takes the whole profile out, so nothing else is decided.
            decisions = [item]
            break
        decisions.append(item)
    answer = ask(
        request, {"profile_id": data.get("profile_id"), "decisions": decisions}
    )
    if answer.status_code != 200:
        return went(request, answer)
    log = answer_json(answer).get("log_id")
    more = {"undo": log} if log else {}
    scope = "connect" if data.get("scope") == "connect" else "all"
    return done(path=address("coach_photo_review_deck", scope=scope, **more))


@screen("coach_photo_review_undo")
def undo(request, data):
    if data is None:
        return _error("invalid_request", 405)
    scope = "connect" if data.pop("scope", "") == "connect" else "all"
    answer = ask(request, data)
    if answer.status_code != 200:
        return went(request, answer)
    skipped = answer_json(answer).get("skipped_picks")
    return done(
        (
            _(
                "Undone. Some Coach's Picks could not be restored because the members' situation changed."
            )
            if skipped
            else ""
        ),
        path=address("coach_photo_review_deck", scope=scope),
    )
