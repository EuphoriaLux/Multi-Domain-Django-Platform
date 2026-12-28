"""What coaches do by hand to bring two members together, as screens of the member app:
the pick for a Premium member and the review of Crush Sparks. See
``api_member_app_coach``."""

from django.utils.timesince import timesince
from django.utils.translation import gettext as _

from .api_member_app_coach import (
    address,
    coach_screen,
    find,
    local,
    person_name,
)
from .api_member_app_connect import _photo_json
from .api_member_app_form import question_json, section_json
from .api_member_app_screens import (
    act,
    buttons,
    chips,
    facts,
    form,
    heading,
    labels,
    notice,
    page,
    panel,
    row,
    rows,
    text,
    to,
)
from .api_member_app_screens_coach_member import (
    badges,
    identity,
    joined,
    old_texts,
    traits,
)

# --------------------------------------------------------------------------
# A candidate for each Premium member
# --------------------------------------------------------------------------


@coach_screen("coach_connect_members")
def curation(request, shown):
    return page(
        _("Crush Connect — curation"),
        heading(_("Crush Connect — curation")),
        text(
            _(
                "Your Premium members. Pick the right candidate for each — your pick becomes their match of the week."
            ),
            quiet=True,
        ),
        rows(*(_to_curate(line) for line in shown["rows"]))
        or notice(_("No Premium members assigned to you yet.")),
    )


def _to_curate(line):
    user, pick = line["member"], line["pick"]
    if not line["onboarded"]:
        return row(person_name(user), _("Not Connect-onboarded yet"))
    state = _("No open pick — choose a candidate")
    if pick:
        name = {"name": pick.candidate.first_name}
        state = (
            _("Pick proposed: %(name)s — awaiting their answer") % name
            if pick.status == "proposed"
            else _("Accepted: %(name)s — arrange their date!") % name
        )
    return row(
        person_name(user),
        state,
        actions=[to(_("Curate"), address("coach_connect_member", user.pk))],
    )


@coach_screen("coach_connect_member")
def candidates(request, shown, user_id):
    user, picks = shown["member"], shown["picks"]
    title = _("Curate a match for %(name)s") % {
        "name": user.first_name or user.username
    }
    return page(
        _("Crush Connect — curation"),
        heading(title),
        text(
            " ".join(
                [
                    _(
                        "Their eligible pool (mutual preferences, identity-verified, opted in). Choose one person personally and add your note."
                    ),
                    _(
                        "Badges show how each person was verified; the gold “Met in person” badge means a coach met them at a Crush.lu event."
                    ),
                ]
            ),
            quiet=True,
        ),
        picks
        and panel(
            _("Pick history"),
            *(
                text(
                    f"{pick.candidate.first_name} — {pick.get_status_display()}"
                    f" ({local(pick.created_at, 'M j')})"
                )
                for pick in picks
            ),
        ),
        *(
            _candidate(request, candidate, shown["already_picked_ids"])
            for candidate in shown["pool"]
        ),
        not shown["pool"]
        and notice(
            _(
                "No eligible candidates right now — the pool requires LuxID-verified, opted-in members matching their preferences."
            )
        ),
    )


def _candidate(request, user, picked_ids):
    """Coaches see the full profile; a tap on the name opens the rest of it."""
    profile, membership = user.crushprofile, user.crush_connect_membership
    questions = "\n".join(
        f"“{asked.question.text}” · {_('Yes') if asked.owner_answer else _('No')}"
        for asked in membership.active_gate_questions
    )
    return panel(
        joined(person_name(user), profile.age),
        labels(*badges(profile)),
        membership.relationship_goal
        and labels((membership.get_relationship_goal_display(), "info")),
        chips(
            [
                getattr(membership, f"get_{part}_display")()
                for part in ("lifestyle_energy", "lifestyle_social", "lifestyle_pace")
                if getattr(membership, part)
            ],
            "muted",
        ),
        text(questions),
        chips(
            [*membership.languages_display, *traits(membership.interests.all())],
            "muted",
        ),
        text(joined(*membership.life_situation_display)),
        text(joined(*membership.family_future_display)),
        chips(traits(profile.sought_qualities.all()), "accent"),
        identity(profile, limit=4),
        old_texts(profile),
        (
            text(_("Already proposed to this member"), quiet=True)
            if user.pk in picked_ids
            else form(
                [
                    section_json(
                        "",
                        "",
                        question_json(
                            "note",
                            "text",
                            _("Why this match? (shown to your member)"),
                            "",
                            max=300,
                        ),
                    )
                ],
                act(request, _("Pick as their match"), candidate_id=str(user.pk)),
            )
        ),
        photo=_photo_json(request, profile, "photo_1"),
        path=address("coach_member_overview", user.pk),
    )


# --------------------------------------------------------------------------
# Crush Sparks
# --------------------------------------------------------------------------


@coach_screen("coach_spark_list")
def sparks(request, shown):
    waiting, recent = shown["pending_sparks"], shown["recent_sparks"]
    return page(
        _("Crush Spark Reviews"),
        heading(_("Crush Spark Reviews")),
        text(_("Review and approve spark requests"), quiet=True),
        heading(f"{len(waiting)} {_('Pending Review')}", small=True),
        *(_waiting(spark) for spark in waiting),
        not waiting and notice(_("No pending spark reviews.")),
        recent and heading(_("Recent Activity"), small=True),
        rows(
            *(
                row(
                    f"{spark.sender_display_name} → {spark.recipient_display_name}",
                    spark.event.title,
                    _state(spark),
                )
                for spark in recent
            )
        ),
    )


def _waiting(spark):
    event = spark.event
    return panel(
        "",
        facts(
            (_("From:"), spark.sender_display_name),
            (_("To:"), spark.recipient and spark.recipient_display_name),
            (_("Event:"), f"{event.title} ({local(event.date_time, 'M d')})"),
            (_("Description:"), spark.sender_description),
        ),
        text(
            f"{_('Submitted')} {timesince(spark.created_at)} {_('ago')}",
            quiet=True,
        ),
        buttons(
            to(
                _("Review") if spark.recipient else _("Assign"),
                address("coach_spark_assign", spark.pk),
            )
        ),
    )


def _state(spark):
    """``_spark_status_badge.html``"""
    return {
        "requested": _("Pending"),
        "pending_review": _("Pending Review"),
        "coach_approved": _("Approved - Create Journey"),
        "coach_assigned": _("Ready to Create"),
        "journey_created": _("Journey Created"),
        "delivered": _("Delivered"),
        "completed": _("Completed"),
        "cancelled": _("Cancelled"),
        "expired": _("Expired"),
    }.get(spark.status, "")


@coach_screen("coach_spark_assign")
def spark_review(request, shown, spark_id):
    spark, is_review = shown["spark"], shown["is_review_mode"]
    return page(
        _("Review Spark") if is_review else _("Assign Recipient"),
        heading(_("Review Spark") if is_review else _("Assign Recipient")),
        facts(
            (_("Sender"), spark.sender_display_name),
            (_("Event"), shown["event"].title),
            (_("Recipient:"), is_review and spark.recipient_display_name),
            (_("Sender's Description:"), spark.sender_description),
        ),
        *(_decision(request) if is_review else _whom(request, shown)),
    )


def _decision(request):
    yield heading(_("Review Decision"), small=True)
    yield form(
        [
            section_json(
                "",
                "",
                {
                    **question_json(
                        "coach_notes", "text", _("Coach Notes (optional)"), ""
                    ),
                    "hint": _("Optional notes about this review..."),
                },
            )
        ],
        act(
            request,
            _("Approve"),
            ask=(
                _("Approve"),
                _(
                    "Approve this spark? The sender will be notified to create their journey."
                ),
                _("Approve"),
            ),
            action="approve",
        ),
        act(
            request,
            _("Reject"),
            "danger",
            (
                _("Reject"),
                _("Reject this spark? This cannot be undone."),
                _("Reject"),
            ),
            action="reject",
        ),
    )


def _whom(request, shown):
    """An old Spark, whose sender only described somebody."""
    yield find(
        request,
        _("Search"),
        question_json("q", "text", _("Search attendees..."), shown["search"]),
    )
    guests = shown["attendees"]
    yield rows(*(_guest(request, seat.user) for seat in guests))
    if not guests:
        yield notice(
            _("No attendees match your search.")
            if shown["search"]
            else _("No other attendees found for this event.")
        )


def _guest(request, user):
    profile = getattr(user, "crushprofile", None)
    photo = profile and _photo_json(request, profile, "photo_1")
    age = profile and profile.show_exact_age and profile.age
    return row(
        profile.display_name if profile else user.first_name,
        f"{age} {_('years')}" if age else "",
        actions=[
            act(
                request,
                _("Assign"),
                "second",
                (_("Assign"), _("Assign this person as the recipient?"), _("Assign")),
                recipient_user_id=str(user.pk),
            )
        ],
        photos=[photo] if photo else [],
    )
