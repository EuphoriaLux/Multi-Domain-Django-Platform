"""The screens of Crush Connect that the server describes for the member app.

Connect home, Connect Week, the requests and the chats are screens of their own
in the app (``api_member_app_connect``). These are the pages around them:
joining, the Connect profile, the Mix, Coach's Pick, pausing, the people met at
events and the matches that a coach still arranges.
"""

from django.http import Http404
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import formats, timezone
from django.utils.translation import gettext as _
from django.utils.translation import ngettext, pgettext

from .api_crush_connect import join_waitlist
from .api_member_app import _error, _refused
from .api_member_app_connect import _member_json, _photos_json, _text
from .api_member_app_form import (
    choices_json,
    errors_text,
    field_json,
    form_data,
    range_json,
    section_json,
)
from .api_member_app_matches import partner_json
from .api_member_app_screens import (
    act,
    bar,
    buttons,
    card,
    chips,
    done,
    fold,
    follow,
    form,
    go_to,
    heading,
    link,
    links,
    member,
    notice,
    page,
    panel,
    people,
    person,
    points,
    screen,
    stage,
    stages,
    steps,
    text,
    to,
)
from .decorators import ratelimit
from .ios_app_utils import premium_hidden
from .onboarding_connect import (
    TOTAL_STEPS,
    clamp_step,
    step_for,
    step_for_key,
)

HUB = "crush_lu:crush_connect_hub"

# --------------------------------------------------------------------------
# The questions of a step, when joining and in the profile editor
# --------------------------------------------------------------------------

# As in onboarding_steps/*.html. Those of the life section are in
# crush_connect_tags.CHOICE_EMOJI.
_EMOJI = {
    "relationship_goal": {"serious": "💍", "open": "🌊", "curious": "🔍"},
    "lifestyle_energy": {"homebody": "🏠", "mix": "⚖️", "adventurer": "🧗"},
    "lifestyle_social": {"intimate": "💬", "flexible": "🎭", "social": "🎉"},
    "lifestyle_pace": {"structured": "📅", "balanced": "☯️", "spontaneous": "🌪️"},
    "preferred_genders": {"M": "👨", "F": "👩", "NB": "🧑", "O": "✨"},
}


def _choice(form_, name, label="", kind="choice", **more):
    from .templatetags.crush_connect_tags import CHOICE_EMOJI

    options = choices_json(form_.fields[name])
    if kind != "select":
        emoji = _EMOJI.get(name) or CHOICE_EMOJI.get(name, {})
        for option in options:
            before = emoji.get(option["value"], "")
            option["label"] = f"{before} {option['label']}".strip()
    return field_json(form_, name, kind, label, options=options, **more)


def _picks(form_, name, limit, note="", group=None):
    """Up to ``limit`` of the rows that the field offers."""
    field = form_.fields[name]
    options = [
        {
            "value": str(item.pk),
            "label": str(item.label),
            "group": str(group(item)) if group else None,
        }
        for item in field.queryset
    ]
    return field_json(
        form_,
        name,
        "choices",
        field.label,
        options=options,
        max=limit,
        help=str(note),
    )


def _intention(form_, profile):
    yield section_json("", "", _choice(form_, "relationship_goal"))


def _lifestyle(form_, profile):
    yield section_json(
        "",
        "",
        _choice(form_, "lifestyle_energy", _("Your energy")),
        _choice(form_, "lifestyle_social", _("Your social style")),
        _choice(form_, "lifestyle_pace", _("Your rhythm")),
    )
    yield section_json(
        "",
        "",
        _picks(form_, "qualities", 5, _("Choose 1–5")),
        _picks(form_, "defects", 5, _("Choose 1–5")),
    )


def _languages(form_, profile):
    yield section_json(
        "", "", _choice(form_, "languages", _("Languages you speak"), "choices")
    )
    yield section_json(
        "",
        "",
        _picks(
            form_,
            "interests",
            8,
            _("Pick 1–8."),
            group=lambda interest: interest.get_category_display(),
        ),
    )


def _life(form_, profile):
    not_said = {"value": "", "label": _("Prefer not to say")}
    heights = [{"value": str(cm), "label": f"{cm} cm"} for cm in range(120, 231)]
    yield section_json(
        "",
        "",
        field_json(
            form_,
            "height_cm",
            "select",
            _("Height (optional)"),
            options=[not_said, *heights],
        ),
        *(
            _choice(form_, name, label, "select", hint=_("Not set yet"))
            for name, label in (
                ("work_field", _("What field do you work in?")),
                ("education_level", _("Highest education")),
            )
        ),
        _choice(form_, "smoking", _("Smoking")),
        _choice(form_, "drinking", _("Drinking")),
    )


def _family(form_, profile):
    yield section_json(
        "",
        "",
        _choice(form_, "has_children", _("Do you have children?")),
        _choice(form_, "wants_children", _("Do you want children?")),
        _choice(form_, "relationship_timeline", _("Your timeline for a relationship")),
    )


def _ideal_match(form_, profile):
    from .templatetags.matching_tags import western_zodiac_info

    genders = _choice(
        form_,
        "preferred_genders",
        _("Interested in"),
        "choices",
        help=_("Select all that apply. Leave empty if you're open to everyone."),
    )
    # "Prefer not to say" is an answer about oneself, not about others.
    genders["options"] = [o for o in genders["options"] if o["value"] != "P"]
    yield section_json(
        _("Firm filters"),
        "",
        range_json(form_, "preferred_age", _("Preferred age range"), 18, 99),
        genders,
    )
    zodiac = western_zodiac_info(profile)
    yield section_json(
        _("Preferences"),
        _("These help decide who appears first."),
        _picks(form_, "sought_qualities", 5, _("pick up to 5")),
        _choice(
            form_,
            "first_step_preference",
            form_.fields["first_step_preference"].label,
        ),
        field_json(
            form_,
            "astro_enabled",
            "check",
            form_.fields["astro_enabled"].label,
            help=(
                f"{zodiac['emoji']} {zodiac['label']} · "
                + _("Auto-detected from your birthdate on file")
                if zodiac
                else ""
            ),
        ),
    )


def _questions(form_, profile):
    from .services.crush_connect import GATE_QUESTION_COUNT

    answers = [
        {"value": value, "label": label}
        for value, label in (("", _("Skip")), ("yes", _("Yes")), ("no", _("No")))
    ]
    yield section_json(
        _("This week's questions"),
        _("Choose exactly 3 questions. Tap Skip to remove one."),
        *(
            field_json(
                form_,
                f"q_{row['question'].pk}",
                "choice",
                row["question"].text,
                options=answers,
            )
            for row in form_.question_rows()
        ),
        count=GATE_QUESTION_COUNT,
    )
    yield section_json(
        _("Photo sharing"),
        "",
        *(
            field_json(form_, name, "check", form_.fields[name].label)
            for name in ("photo_share_consent", "confirm_terms")
            if not form_[name].is_hidden
        ),
    )


_SECTIONS = {
    "intention": _intention,
    "lifestyle": _lifestyle,
    "languages": _languages,
    "life": _life,
    "family": _family,
    "ideal_match": _ideal_match,
    "questions": _questions,
}


def _form_block(request, cfg, form_, submit):
    profile = getattr(request.user, "crushprofile", None)
    return form(
        _SECTIONS[cfg.key](form_, profile),
        submit,
        error=errors_text(form_.non_field_errors()),
    )


def _posted(data):
    return form_data(data, ranges=("preferred_age",))


# --------------------------------------------------------------------------
# Joining Crush Connect
# --------------------------------------------------------------------------


@screen("crush_connect_onboarding")
def onboarding(request, data):
    from .views_crush_connect import crush_connect_onboarding

    return follow(request, crush_connect_onboarding(request))


def _step_heading(key):
    """What the step asks, and why."""
    return {
        "intention": (
            _("What brings you here?"),
            _("No wrong answers — we just need a starting point."),
        ),
        "lifestyle": (
            _("How do you live?"),
            _("These help us find someone whose rhythm matches yours."),
        ),
        "languages": (
            _("Languages & interests"),
            _("What you speak, and what lights you up."),
        ),
        "life": (
            _("A bit about your life"),
            _(
                "Share what you're comfortable with — every question has a prefer-not-to-say option."
            ),
        ),
        "family": (
            _("Family & future"),
            _("The big-picture stuff. Always your call what to share."),
        ),
        "ideal_match": (
            _("Who are you looking for?"),
            _(
                "Gender and age are the only firm filters — everything else just guides who you see first."
            ),
        ),
        "questions": (
            _("Your 3 questions"),
            _(
                "Choose three questions for your card and answer honestly. Other members can guess but cannot see your answers. Coaches can see your answers to curate introductions."
            ),
        ),
    }[key]


@screen("crush_connect_onboarding_step")
def onboarding_step(request, data, step):
    from .views_crush_connect import (
        _onboarding_gate,
        onboarding_form,
        save_onboarding_step,
    )

    blocker, membership, _done = _onboarding_gate(request)
    if blocker is not None:
        return follow(request, blocker)
    step = clamp_step(step)
    reached = clamp_step(membership.onboarding_step)
    if step > reached:
        return go_to(_step_path(reached))

    profile = getattr(request.user, "crushprofile", None)
    posted = None if data is None else _posted(data)
    form_ = onboarding_form(membership, profile, step, posted)
    if posted is not None and form_.is_valid():
        response, said = save_onboarding_step(request, membership, step, form_)
        return done(said or "", path=response.url)

    cfg = step_for(step)
    is_last = step == TOTAL_STEPS
    title, why = _step_heading(cfg.key)
    label = _("Step %(step)s of %(total_steps)s") % {
        "step": step,
        "total_steps": TOTAL_STEPS,
    }
    shown = page(
        _("Crush Connect"),
        steps(f"{label} · {cfg.title}", step, TOTAL_STEPS),
        heading(title),
        text(why),
        _form_block(
            request,
            cfg,
            form_,
            act(
                request,
                _("Finish & join Crush Connect") if is_last else _("Continue"),
            ),
        ),
        step > 1
        and buttons(to(_("Back"), _step_path(step - 1), "second", instead=True)),
        text(
            _(
                "Your full name and exact age are never shown to other members. Your card appears only in eligible Connect Week rounds and private coach curation — never a public feed."
            ),
            quiet=True,
        ),
    )
    return shown if data is None else done(show=shown)


def _step_path(step):
    return reverse("crush_lu:crush_connect_onboarding_step", args=[step])


# --------------------------------------------------------------------------
# The Connect profile
# --------------------------------------------------------------------------


@screen("crush_connect_profile_edit")
def connect_profile(request, data):
    from .views_crush_connect import _profile_edit_blocker, reactivate_connect

    blocker = _profile_edit_blocker(request.user)
    if blocker is not None:
        return follow(request, blocker)
    cfg = step_for_key(request.GET.get("section"))
    if cfg is not None:
        return _profile_section(request, data, cfg)
    if data is not None:
        return done(reactivate_connect(request.user.crush_connect_membership))
    return _profile_index(request)


def _profile_section(request, data, cfg):
    from .views_crush_connect import save_section, section_form

    membership = request.user.crush_connect_membership
    posted = None if data is None else _posted(data)
    form_ = section_form(membership, cfg, posted)
    if posted is not None and form_.is_valid():
        return done(save_section(request.user, cfg, form_), back=True)
    hidden = _(
        "Hidden from other members. Coaches can use your answers for introductions."
    )
    who_sees_it = {
        "intention": _("Your relationship goal appears in Coach's Pick."),
        "lifestyle": _("Coach’s Pick shows your energy, social style and rhythm."),
        "languages": _(
            "Members can see your languages and up to three interests. Coaches can see all your picks."
        ),
        "life": hidden,
        "family": hidden,
        "ideal_match": _("Your preferences are hidden from other members."),
        "questions": _(
            "Members can guess your answers. Only you and the coaches can see them."
        ),
    }
    shown = page(
        cfg.title,
        text(who_sees_it[cfg.key]),
        _form_block(request, cfg, form_, act(request, _("Save"))),
    )
    return shown if data is None else done(show=shown)


def _profile_index(request):
    from .views_crush_connect import _profile_summary_rows

    user, membership = request.user, request.user.crush_connect_membership
    questions = [prompt.question.text for prompt in membership.active_gate_questions]
    rows = _profile_summary_rows(membership)
    if membership.is_paused:
        status = chips([_("Connect is paused")], "warning")
    elif not membership.photo_share_consent:
        status = chips([_("Photo sharing off")], "warning")
    else:
        status = chips([_("Active in Connect")], "success")

    def row(key, words):
        path = f"{reverse('crush_lu:crush_connect_profile_edit')}?section={key}"
        return link(step_for_key(key).title, path, words or _("Not set yet"), "edit")

    def rows_of(group):
        return links(*(row(item["cfg"].key, item["summary"]) for item in rows[group]))

    mine = _member_json(request, user)
    return page(
        _("Your Connect profile"),
        status,
        fold(
            _("Preview your discovery card"),
            member(mine),
            text(_("Your discovery card never shows your full name or exact age.")),
            text(
                _(
                    "Your three questions are visible to other members; your answers are not."
                )
            ),
            text(_("Coaches can see your answers, life details and family plans.")),
            questions and points(*questions),
        ),
        heading(_("On your discovery card"), small=True),
        links(
            row("languages", " · ".join([*mine["languages"], *mine["interests"]])),
            row(
                "questions",
                (
                    "\n".join([_("Answers hidden from members"), *questions])
                    if questions
                    else ""
                ),
            ),
        ),
        heading(_("Also visible in Coach's Pick"), small=True),
        rows_of("coach_rows"),
        heading(_("Hidden from members"), small=True),
        rows_of("private_rows"),
        *(
            (
                text(_("Your profile is hidden from new Connect activity.")),
                buttons(act(request, _("Reactivate"))),
            )
            if membership.is_paused
            else (
                buttons(
                    to(
                        _("Pause profile"),
                        reverse("crush_lu:crush_connect_pause"),
                        "quiet",
                    )
                ),
            )
        ),
    )


@screen("crush_connect_pause")
def pause(request, data):
    from .services.connect_chat import user_has_non_closed_chat
    from .views_crush_connect import _pause_blocker, pause_connect

    blocker = _pause_blocker(request.user)
    if blocker is not None:
        return follow(request, blocker)
    membership = request.user.crush_connect_membership
    if data is not None:
        return done(pause_connect(membership), back=True)
    if membership.is_paused:
        return go_to(reverse(HUB))
    return page(
        _("Pause Crush Connect"),
        heading(_("Pause your Connect profile?")),
        text(
            _(
                "Take a break without deleting your Crush.lu account or repeating Connect onboarding later."
            )
        ),
        points(
            _(
                "Your card is removed from new Connect Weeks, requests, and Event Lobbies."
            ),
            (
                _("Your answers, preferences and event access stay unchanged.")
                if premium_hidden(request)
                else _(
                    "Your answers, preferences, Premium membership, and event access stay unchanged."
                )
            ),
            _("You can reactivate instantly whenever you are ready."),
            user_has_non_closed_chat(request.user)
            and _(
                "Your existing temporary chats remain available until their normal expiry."
            ),
        ),
        buttons(act(request, _("Pause Crush Connect"))),
    )


# --------------------------------------------------------------------------
# The Mix and the first look at Connect
# --------------------------------------------------------------------------


def _how_connect_works(request):
    return fold(
        _("How Connect works"),
        text(
            _(
                "Make your card visible, discover eligible daily cards, send one weekly request, open a mutual chat, then plan a coffee."
            )
        ),
        not premium_hidden(request)
        and text(
            _(
                "Connect participation is free. During the beta, event verification unlocks daily discovery. Premium adds personal introductions chosen by your coach."
            )
        ),
    )


def _waitlist(request, state):
    """``_waitlist_join.html``."""
    if not state["on_waitlist"]:
        return [
            text(_("Not on the waitlist yet")),
            buttons(act(request, _("Join the Waitlist"), join=True)),
        ]
    total = state["total_waitlist"]
    return [
        text(
            _("You're #%(pos)s on the waitlist") % {"pos": state["waitlist_position"]}
        ),
        total
        and text(
            ngettext(
                "%(total)s person already on the waitlist",
                "%(total)s people already on the waitlist",
                total,
            )
            % {"total": total},
            quiet=True,
        ),
    ]


def _checks(profile):
    """``verification_badges.html``: for the member themselves."""
    from .templatetags.verification_tags import verification_checks_for

    checks = verification_checks_for(profile) or {}
    labels = {
        "met": _("Met in person"),
        "luxid": _("Identity verified"),
        "voice": pgettext("profile call badge", "Coach verified"),
        "video": _("Video verified"),
    }
    return [label for key, label in labels.items() if checks.get(key)]


def _guesses(rows):
    """How others answered this member's own three questions."""
    if not rows:
        return [text(_("You haven't picked your 3 questions yet."))]
    return [
        bar(
            row["question"].text,
            (
                _("%(yes)s of %(total)s said Yes") % row
                if row["total"]
                else _("No guesses yet — you'll see how people read you here.")
            ),
            row["yes"] / row["total"] if row["total"] else None,
        )
        for row in rows
    ]


def _in_the_mix(profile):
    if profile.has_luxid_connected:
        return _(
            "Your LuxID is verified and your card is visible to eligible members. You can receive requests and be considered for private coach curation."
        )
    if profile.is_coach_call_verified and not profile.has_attended_event:
        return _(
            "A coach verified you on a call and your card is visible to eligible members. You can receive requests and be considered for private coach curation."
        )
    return _(
        "Your profile is verified and your card is visible to eligible members. Open Today for daily discovery."
    )


@screen("crush_connect_catalogue_status")
def mix(request, data):
    from .services.connect_summary import get_connect_summary
    from .views_crush_connect import _mix_blocker, mix_state

    blocker = _mix_blocker(request)
    if blocker is not None:
        return follow(request, blocker)
    if data is not None:
        join_waitlist(request)
        return done()

    state = mix_state(request)
    profile, membership = state["profile"], state["membership"]
    if state["is_visible"]:
        top = [
            chips([_("You're in")], "success"),
            heading(_("You're in the mix.")),
            text(_in_the_mix(profile)),
        ]
    else:
        step = state["blocking_step"]
        why = (
            step["description"]
            if step
            else _("Your Connect home shows what is still missing.")
        )
        top = [
            chips([_("Action needed")], "warning"),
            heading(_("You're almost in the mix.")),
            text(f"{_("You're not shown to anyone yet.")} {why}"),
            buttons(
                step and to(step["cta_label"], step["cta_url"]),
                to(_("See all steps"), reverse(HUB), "second"),
            ),
        ]
    has_week = get_connect_summary(request.user)["cycle_access"]
    ready = profile and profile.is_connect_identity_verified
    card_json = _member_json(request, request.user)
    return page(
        _("Crush Connect"),
        *top,
        _how_connect_works(request),
        not has_week
        and buttons(
            to(_("View requests"), reverse("crush_lu:connect_week_inbox")),
            to(_("Find an event"), reverse("crush_lu:event_list"), "second"),
        ),
        chips(
            [
                *([_("Ready for Crush Connect")] if ready else []),
                *_checks(profile),
                *([_("Questions live")] if membership.has_gate_questions else []),
            ],
            "success",
        ),
        panel(_("How people read you"), *_guesses(state["gate_stat_rows"])),
        chips([*card_json["languages"], *card_json["interests"]]),
        *_mix_premium(request, state),
        links(
            link(
                _("My verification details"),
                reverse("crush_lu:crush_id"),
                icon="verified",
            ),
            link(
                _("Edit your Connect profile"),
                reverse("crush_lu:crush_connect_profile_edit"),
                icon="edit",
            ),
            link(
                _("Pause Crush Connect anytime."),
                reverse("crush_lu:crush_connect_pause"),
                icon="pause",
            ),
        ),
        text(_("Your full name and exact age are never shown."), quiet=True),
    )


def _mix_premium(request, state):
    coach = state["premium_coach"]
    if state["has_premium"]:
        if coach is None:
            words = pgettext(
                "connect catalogue", "No coach is assigned to you right now."
            )
            return [card(_("Premium member"), words)]
        name = coach.user.get_full_name() or coach.user.first_name
        yours = pgettext("connect catalogue", "Your coach")
        return [
            links(
                link(
                    f"{yours}: {name}" if name else yours,
                    reverse("crush_lu:crush_connect_coach_pick"),
                    _("Premium member · See your Coach's Pick"),
                    "coach",
                )
            )
        ]
    if premium_hidden(request):
        return []
    if state["connect_launched"]:
        words = _(
            "Right now, coaches can match others with you. With Premium, a personal coach studies your profile and picks one thoughtful match for you every week."
        )
        more = to(_("Discover Premium"), reverse("crush_lu:premium_choose_coach"))
        return [panel(_("Want your own Coach Pick?"), text(words), buttons(more))]
    words = _(
        "Coaches can already match others with you. Premium — your own coach picking one thoughtful match a week — is opening to a small group first."
    )
    return [
        panel(_("Premium is in closed beta."), text(words), *_waitlist(request, state))
    ]


@screen("crush_connect_teaser")
def teaser(request, data):
    from .templatetags.social_tags import luxid_available
    from .views_crush_connect import CONNECT_EXPERIENCES
    from .views_static import _past_the_teaser, teaser_state

    onward = _past_the_teaser(request)
    if onward is not None:
        return follow(request, onward)
    if data is not None:
        join_waitlist(request)
        return done()

    state = teaser_state(request)
    in_beta = {
        "in-the-mix": {
            "name": _("In the Mix — open beta"),
            "tagline": _("Verified and discoverable during the open beta."),
        }
    }
    hidden, with_luxid = premium_hidden(request), luxid_available({"request": request})
    return page(
        _("Crush Connect"),
        chips([_("Verified members · Luxembourg")]),
        heading(_("Thoughtful connections, one step at a time.")),
        text(
            _(
                "Meet a small set of verified people over five days, then choose one deliberate request."
            )
            if hidden
            else _(
                "Meet a small set of verified people during Connect Week, then make one deliberate request. Premium adds one introduction a week hand-picked by your coach. Curated, never swiped."
            )
        ),
        panel(
            _("Your Crush Connect status"),
            *_teaser_status(state, with_luxid),
            *_waitlist(request, state),
        ),
        _how_connect_works(request),
        heading(_("From verified to first date"), small=True),
        stages(
            stage(
                _("Verify"),
                (
                    _(
                        "Connect your LuxID or attend an in-person event — free, real people only."
                    )
                    if with_luxid
                    else _("Attend an in-person event — real people only.")
                ),
            ),
            stage(
                _("Answer your 3 questions"),
                _(
                    "Your private truths become their guessing game — that's how people read you."
                ),
            ),
            stage(
                _("Complete Connect Week"),
                _(
                    "Meet a small set of verified people over five days, then choose one deliberate request."
                ),
            ),
            stage(
                _("Say yes"),
                (
                    _(
                        "When it's mutual, a private chat opens so you can plan a coffee together."
                    )
                    if hidden
                    else _(
                        "When it's mutual, a private chat opens so you can plan a coffee together. Premium members also get their coach's weekly pick."
                    )
                ),
            ),
        ),
        heading(
            _("The two experiences") if hidden else _("The three experiences"),
            small=True,
        ),
        _experience_links(
            {"slug": slug, **experience, **in_beta.get(slug, {})}
            for slug, experience in CONNECT_EXPERIENCES.items()
            if slug != "coach-pick" or not hidden
        ),
    )


def _teaser_status(state, with_luxid):
    if state["is_identity_verified"]:
        if state["has_luxid_connected"]:
            words = _("Verified with LuxID — you can join Crush Connect")
        elif state["has_attended_event"]:
            words = _("Verified by event attendance — you can join Crush Connect")
        else:
            words = _("Identity verified — you can join Crush Connect")
        return [points(words)]
    words = text(_("Verify your identity to join Crush Connect"))
    if not state["profile_approved"]:
        return [words]
    luxid_url = state["luxid_connect_url"] if with_luxid else None
    return [
        words,
        text(
            _(
                "Crush Connect requires verified identity to keep matching safe and authentic. You can verify in two easy ways:"
            )
            if with_luxid
            else _(
                "Crush Connect requires verified identity to keep matching safe and authentic. Attend an event to get verified in person."
            )
        ),
        buttons(
            luxid_url and to(_("Connect LuxID"), luxid_url),
            to(_("Attend an Event"), reverse("crush_lu:event_list"), "second"),
        ),
    ]


def _experience_links(experiences):
    return links(
        *(
            link(
                experience["name"],
                reverse("crush_lu:crush_connect_experience", args=[experience["slug"]]),
                experience["tagline"],
                _EXPERIENCE_ICONS[experience["slug"]],
            )
            for experience in experiences
        )
    )


_EXPERIENCE_ICONS = {
    "coach-pick": "coach",
    "read-the-photo": "question",
    "in-the-mix": "heart",
}


@screen("crush_connect_experience")
def experience(request, data, slug):
    from .views_crush_connect import experience_state

    state = experience_state(request, slug)
    if state is None:
        return go_to(reverse("crush_lu:crush_connect_teaser"))
    about, how, last = _EXPERIENCES[slug]()
    return page(
        state["experience"]["name"],
        text(state["experience"]["tagline"], quiet=True),
        text(about),
        panel(_("How it works"), stages(*(stage(line) for line in how))),
        buttons(_experience_button(slug, state)),
        text(last, quiet=True),
        heading(_("More Crush Connect experiences"), small=True),
        _experience_links(state["other_experiences"]),
    )


def _experience_button(slug, state):
    if slug == "coach-pick":
        if state["has_premium"]:
            return to(
                _("See this week's pick"), reverse("crush_lu:crush_connect_coach_pick")
            )
        return to(
            _("Get your own coach — one month free"),
            reverse("crush_lu:premium_choose_coach"),
        )
    if slug == "read-the-photo":
        if state["is_onboarded"]:
            profile_path = reverse("crush_lu:crush_connect_profile_edit")
            return to(_("Pick your 3 questions"), f"{profile_path}?section=questions")
        return to(_("Join Crush Connect"), reverse(HUB))
    if state["has_premium"]:
        return to(_("Open Crush Connect"), reverse(HUB))
    if state["is_onboarded"]:
        return to(
            _("See your status"), reverse("crush_lu:crush_connect_catalogue_status")
        )
    return to(_("Join the mix — free"), reverse(HUB))


# What it is, how it works, and the last line of the page.
_EXPERIENCES = {
    "coach-pick": lambda: (
        _(
            "Every week, your Crush Coach looks through the people you could actually meet — and picks one. Not a stack of profiles: one person, chosen for you, with a personal note that tells you why. If you both say yes, your coach contacts you both and arranges the date personally."
        ),
        [
            _(
                "Your coach studies your Connect profile — your intention, your lifestyle, what you're looking for."
            ),
            _(
                "Once a week, their pick appears with a note explaining why this person may suit you."
            ),
            _(
                "Say yes and your coach contacts you both to arrange the date. Decline and it stays between you and your coach."
            ),
        ],
        _(
            "Your card is only ever shown to a match your coach chose — no public browsing, ever."
        ),
    ),
    "read-the-photo": lambda: (
        _(
            "Everyone in Crush Connect picks 3 yes/no questions and answers them privately. During Connect Week, you look at a member's card and guess their answers. The guesses become anonymous totals on their profile; they never trigger a match and never reveal who voted."
        ),
        [
            _(
                "Choose three questions for your card and answer honestly. Other members can guess but cannot see your answers. Coaches can see your answers to curate introductions."
            ),
            _(
                "On someone's card, guess their 3 answers from the photo alone. Trust what you see."
            ),
            _(
                "After you finish the card, only anonymous totals are added — for example, 3 of 5 people answered Yes."
            ),
        ],
        _(
            'Only anonymous totals are ever shown — like "8 of 12 read you as a morning person". Never who guessed what.'
        ),
    ),
    "in-the-mix": lambda: (
        _(
            "In the Mix is Crush Connect's free track. Verify once with LuxID or in-person event attendance, answer your 3 questions, and you're discoverable in Connect Week and the coach-curated catalogue. No subscription — identity verification keeps Crush Connect for real people only."
        ),
        [
            _(
                "Verify your identity with LuxID or in-person event attendance — free, confirms you're a real person."
            ),
            _(
                "Complete the short Connect onboarding and pick your 3 questions — that's your card done."
            ),
            _(
                "You're in the mix. Connect Week members can see your card, and you see only anonymous totals for your questions."
            ),
        ],
        _("First name and age range only — and you can leave anytime from settings."),
    ),
}


# --------------------------------------------------------------------------
# Coach's Pick
# --------------------------------------------------------------------------


@screen("crush_connect_coach_pick")
def coach_pick(request, data):
    from .models import ConnectCoachPick
    from .services.crush_connect import get_active_coach_pick
    from .services.premium_coach_contact import premium_coach_whatsapp
    from .views_crush_connect import _coach_pick_blocker, answer_coach_pick

    blocker = _coach_pick_blocker(request)
    if blocker is not None:
        return follow(request, blocker)
    if data is not None:
        accept = data.get("accept")
        if type(accept) is not bool or type(data.get("pick")) is not int:
            return _error("invalid_request", 400)
        answered = get_object_or_404(
            ConnectCoachPick.objects.select_related("coach__user", "member"),
            pk=data["pick"],
            member=request.user,
        )
        return done(answer_coach_pick(answered, accept)[1])

    pick = get_active_coach_pick(request.user, include_accepted=True)
    contact = premium_coach_whatsapp(request.user)
    return page(
        _("Your Coach's Pick"),
        chips([_("Premium · Human-curated")]),
        text(
            _("One person chosen personally by your coach, with a note explaining why.")
        ),
        *(
            _pick_blocks(request, pick)
            if pick
            else [
                notice(
                    _("Your coach is choosing carefully."),
                    _(
                        "There is no open pick right now. Your coach will place one here when a suitable person is ready."
                    ),
                )
            ]
        ),
        contact
        and panel(
            _("Questions about your pick? Write to your coach."),
            buttons(
                to(
                    _("Message %(name)s on WhatsApp") % {"name": contact.coach_name},
                    contact.url,
                    "second",
                )
            ),
            text(
                (
                    _("Goes to the Crush.lu team, who pass it on to %(name)s.")
                    % {"name": contact.coach_name}
                    if contact.via_team
                    else _("Your coach answers from Crush.lu, usually within a day.")
                ),
                quiet=True,
            ),
        ),
    )


def _pick_blocks(request, pick):
    is_accepted = pick.status == "accepted"
    candidate = pick.candidate
    membership = candidate.crush_connect_membership
    goal = membership.relationship_goal and membership.get_relationship_goal_display()
    lifestyle = " · ".join(
        str(getattr(membership, f"get_{name}_display")())
        for name in ("lifestyle_energy", "lifestyle_social", "lifestyle_pace")
        if getattr(membership, name)
    )
    questions = [gate.question.text for gate in membership.active_gate_questions]
    who = [
        member(
            _member_json(request, candidate),
            "coach_pick",
            rows=[(_("Looking for"), goal), (_("Lifestyle"), lifestyle)],
        ),
        questions and points(*(f"“{question}”" for question in questions)),
    ]
    note = pick.note and panel(
        _("Why %(name)s picked them for you") % {"name": pick.coach.user.first_name},
        text(f"“{pick.note}”"),
    )
    if is_accepted:
        return [
            card(
                _("Your interest is saved"),
                _(
                    "Your coach is confirming their interest. A date can be arranged only after you both agree."
                ),
                "success",
            ),
            note,
            fold(_("View profile details"), *who),
        ]
    return [
        note,
        *who,
        buttons(
            act(request, _("I'm interested"), pick=pick.pk, accept=True),
            act(request, _("Not for me"), "second", pick=pick.pk, accept=False),
        ),
        text(
            _(
                "Your coach will check their interest. A date is arranged only if you both agree."
            ),
            quiet=True,
        ),
    ]


# --------------------------------------------------------------------------
# How a coach reaches the member for a video verification
# --------------------------------------------------------------------------


@screen("crush_connect_real_person_contact")
def coach_contact(request, data, check_id):
    from .real_person_check_rules import CONTACT_PREFERENCES, CONTACT_WINDOWS
    from .services.real_person_check import RealPersonCheckError
    from .services.real_person_contact import (
        CONTACT_PREFERENCE_LABELS,
        CONTACT_WINDOW_LABELS,
        contact_request_enabled,
        member_contact_check,
        save_contact_details,
    )
    from .views_real_person_call import _MAX_CHECK_ID, _not_open

    def not_open():
        _not_open(request, check_id)  # 404 for everyone but the check's member
        return page(
            _("Your coach"),
            notice(
                _("This video call is not open right now"),
                _(
                    "Your coach may have finished, or the link may have expired. Joining was optional, so nothing changes for you. If your coach would like to try again, they will get in touch."
                ),
                to(_("Back to Crush Connect"), reverse(HUB)),
            ),
        )

    if check_id > _MAX_CHECK_ID or not contact_request_enabled():
        raise Http404
    check = member_contact_check(request.user, check_id)
    if check is None:
        return not_open()
    preference = check.contact_preference or ""
    windows = list(check.contact_availability or [])
    error = None
    if data is not None:
        preference = _text(data, "preference")
        sent = data.get("windows")
        windows = [w for w in sent if isinstance(w, str)] if sent else []
        try:
            save_contact_details(
                request.user, check.pk, preference=preference, windows=windows
            )
        except RealPersonCheckError as exc:
            if exc.code != "invalid_contact_preference":
                return done(show=not_open())
            error = _("Choose how you would like to be contacted first.")
        else:
            return done(_("Saved"))

    name = {"name": check.coach.user.first_name}
    answered = bool(check.contact_answered_at) and not error

    def question(key, kind, label, value, options, labels, **more):
        return {
            "name": key,
            "kind": kind,
            "label": label,
            "value": value,
            "options": [
                {"value": option, "label": str(labels[option])} for option in options
            ],
            **more,
        }

    shown = page(
        _("Your coach"),
        heading(_("How can %(name)s reach you?") % name),
        text(
            _(
                "%(name)s is the Crush coach for your video verification. Tell them how to contact you and when you are usually free, and they will agree a time with you."
            )
            % name
            if check.purpose == "connect_week"
            else _(
                "%(name)s, a Crush coach, would like a short call to confirm that you are a real person. It is optional. If you would like it, tell them how to contact you and when you are usually free."
            )
            % name
        ),
        answered
        and card(
            _("Saved. %(name)s can see your answer. You can change it below.") % name,
            tone="success",
        ),
        form(
            [
                section_json(
                    "",
                    "",
                    question(
                        "preference",
                        "choice",
                        _("Contact me first by"),
                        preference,
                        CONTACT_PREFERENCES,
                        CONTACT_PREFERENCE_LABELS,
                        error=error,
                    ),
                    question(
                        "windows",
                        "choices",
                        _("I am usually free"),
                        windows,
                        CONTACT_WINDOWS,
                        CONTACT_WINDOW_LABELS,
                        help=_(
                            "Tick any that fit. This is a rough guide, not a booking."
                        ),
                    ),
                )
            ],
            act(request, _("Update my answer") if answered else _("Send to my coach")),
        ),
        text(
            _(
                "Your coach contacts you on the phone number in your profile. Only your coach sees this answer."
            ),
            quiet=True,
        ),
    )
    return shown if data is None else done(show=shown)


# --------------------------------------------------------------------------
# A coach shows matches live during a call
# --------------------------------------------------------------------------


@screen("member_live")
@ratelimit(key="user", rate="20/m", method="POST")
def live(request, data):
    from .services import coach_presentation as svc
    from .views_coach_presentation import _card_context, join_live

    presentation = svc.live_presentation_for(request.user)
    title = _("Live with your coach")
    if data is not None:
        error = join_live(presentation, _text(data, "code").strip())
        return _refused("wrong_code", error) if error else done()
    if presentation is None:
        hidden = premium_hidden(request)
        return page(
            title,
            notice(
                _("Nothing live right now"),
                _(
                    "When a coach calls you, they can show you here who you could meet on Crush Connect."
                ),
            ),
            not hidden
            and panel(
                "",
                text(
                    _(
                        "Would you like your coach to keep presenting people to you? That's part of Crush Premium."
                    )
                ),
                buttons(
                    to(
                        _("Discover Crush Premium"),
                        reverse("crush_lu:premium_overview"),
                        "second",
                    )
                ),
            ),
            refresh=_LIVE_SECONDS,
        )
    if presentation.joined_at is None:
        code = {"name": "code", "kind": "code", "label": "", "value": "", "max": 4}
        return page(
            title,
            heading(_("Your coach wants to show you who you could meet")),
            form(
                [
                    section_json(
                        "", _("Enter the 4-digit code your coach reads out."), code
                    )
                ],
                act(request, _("Join")),
            ),
        )
    shown = _card_context(presentation)
    candidate = shown["candidate"]
    return page(
        title,
        text(
            _(
                "Live with %(coach)s. Your coach picks who you see; talk it through together."
            )
            % {"coach": shown["coach_name"]}
        ),
        (
            member(_live_json(request, candidate))
            if candidate
            else notice(
                _("This person can't be shown right now. Your coach will move on.")
            )
        ),
        text(
            _("%(position)s of %(total)s · Nothing stays on your phone after the call")
            % shown,
            quiet=True,
        ),
        refresh=_LIVE_SECONDS,
    )


_LIVE_SECONDS = 3


def _live_json(request, candidate):
    """``_live_presentation_card.html``: with the age, unlike other cards."""
    profile = candidate.crushprofile
    languages = (
        candidate.crush_connect_membership.languages or profile.event_languages or []
    )
    return {
        "id": candidate.pk,
        "name": candidate.first_name,
        "ageRange": str(profile.age) if profile.age else None,
        "photos": _photos_json(request, profile)[:1],
        "languages": [code.upper() for code in languages],
    }


# --------------------------------------------------------------------------
# People I've Met
# --------------------------------------------------------------------------


def _met_photo(request, url, focus):
    return {
        "url": request.build_absolute_uri(url),
        "focus": [float(part.rstrip("%")) for part in (focus or "").split()] or None,
    }


@screen("event_lobby_people")
def people_met(request, data):
    from .services.event_lobby import get_people_ive_met, lobby_feature_enabled

    if not lobby_feature_enabled():
        raise Http404
    met = get_people_ive_met(request.user)
    rows = people(
        person(
            {
                "id": entry["user_id"],
                "name": entry["first_name"],
                "photos": (
                    [_met_photo(request, entry["photo_url"], entry["photo_focus"])]
                    if entry["photo_url"]
                    else []
                ),
            },
            path=entry["profile_url"],
        )
        for entry in met
    )
    return page(
        _("People I've Met"),
        rows
        or notice(
            _("No one here yet"),
            _(
                "When you and someone you met at an event both confirm it, they'll appear here."
            ),
        ),
    )


@screen("event_lobby_person")
@ratelimit(key="user", rate="10/h", method="POST")
def person_met(request, data, user_id):
    from .models import ConfirmedEncounterRemovalRequest
    from .services.event_lobby import (
        LobbyAccessError,
        encounter_counterpart,
        lobby_feature_enabled,
        submit_encounter_removal_request,
    )
    from .services.photo_framing import primary_photo_positions

    if not lobby_feature_enabled():
        raise Http404
    if data is not None:
        try:
            submit_encounter_removal_request(
                request.user,
                str(user_id),
                _text(data, "reason"),
                _text(data, "details"),
            )
        except LobbyAccessError as exc:
            if exc.code == "invalid_reason":
                return _refused(exc.code, _("Please select a valid reason."))
            raise Http404 from None
        return done(
            _("This person is now hidden. Support will review your private request."),
            back=True,
        )

    other = encounter_counterpart(request.user, user_id)
    if other is None:
        raise Http404
    membership = other.crush_connect_membership
    focus = primary_photo_positions(request.user, [other.pk]).get(other.pk, "")
    photo_url = reverse("crush_lu:event_lobby_person_photo", args=[other.pk])
    prompt = membership.story_prompt
    return page(
        other.first_name,
        member(
            {
                "id": other.pk,
                "name": other.first_name,
                "photos": [_met_photo(request, photo_url, focus)],
                "languages": [str(label) for label in membership.languages_display],
            },
            "event_lobby",
            rows=[
                (prompt.text if prompt else "", membership.story_answer),
                (_("Looking for"), membership.get_relationship_goal_display()),
                *((_("About"), item) for item in membership.life_situation_display),
            ],
        ),
        text(_("You met at a Crush.lu event.")),
        fold(
            _("Hide or remove this person"),
            text(
                _(
                    "They will disappear from People I've Met immediately. Your reason and details are private and reviewed only by Support."
                )
            ),
            form(
                [
                    section_json(
                        "",
                        "",
                        {
                            "name": "reason",
                            "kind": "select",
                            "label": _("Reason"),
                            "value": "",
                            "hint": _("Select a reason"),
                            "options": [
                                {"value": value, "label": str(label)}
                                for value, label in (
                                    ConfirmedEncounterRemovalRequest.REASON_CHOICES
                                )
                            ],
                        },
                        {
                            "name": "details",
                            "kind": "text",
                            "label": _("Private details (optional)"),
                            "value": "",
                            "hint": _("Tell Support anything they should know."),
                            "max": 500,
                        },
                    )
                ],
                act(request, _("Hide person and request review"), "danger"),
            ),
        ),
        text(
            _(
                "A permanent record of a real-world meeting. Say hi next time you see them."
            ),
            quiet=True,
        ),
    )


# --------------------------------------------------------------------------
# Past events, once more
# --------------------------------------------------------------------------


@screen("past_event_swipes")
def past_events(request, data):
    from .views_connections import past_event_swipes_state, show_in_past_decks

    if data is not None:
        if type(data.get("visible")) is not bool:
            return _error("invalid_request", 400)
        return done(show_in_past_decks(request.user, data["visible"]))

    state = past_event_swipes_state(request.user)
    if state["hidden"]:
        visibility = [
            text(_("You are hidden from past-event decks.")),
            buttons(act(request, _("Show me again"), visible=True)),
        ]
    else:
        visibility = [
            text(
                _(
                    "Don't want people from past events to see you here? Hide yourself from every past-event deck. Your normal swiping right after an event is not affected."
                )
            ),
            buttons(
                act(
                    request,
                    _("Hide me from past-event decks"),
                    "second",
                    visible=False,
                )
            ),
        ]
    return page(
        _("My Crush: your past events"),
        *_past_decks(state),
        panel(_("Visibility"), *visibility),
    )


def _past_decks(state):
    if state["campaign"] is None:
        return [
            text(
                _(
                    "Past events are closed right now. Your matches stay available in your connections."
                )
            ),
            buttons(to(_("My connections"), reverse("crush_lu:my_connections"))),
        ]
    if state["on_break"]:
        return [
            text(
                _(
                    "You are taking a break, so past-event decks are closed for you. Resume from your dashboard to take part."
                )
            )
        ]
    if state["hidden"]:
        return [
            text(
                _(
                    "You chose not to appear in past-event decks. Nobody sees you there, and you can't answer them either."
                )
            )
        ]
    end = timezone.localtime(state["campaign"].ends_at)
    intro = text(
        _(
            "Until %(end)s you can say yes or no to the people from your Crush.lu events once more. If you both like each other, your chat opens straight away. Nobody ever sees a one-sided like."
        )
        % {"end": formats.date_format(end, "MONTH_DAY_FORMAT")}
    )
    if not state["rows"]:
        nobody = _(
            "You haven't attended an event yet, so there is nobody to answer yet."
        )
        return [intro, text(nobody)]
    return [intro, *map(_past_deck, state["rows"])]


def _past_deck(row):
    event, left, matches = row["event"], row["remaining"], row["matches"]
    held = formats.date_format(timezone.localtime(event.date_time), "DATE_FORMAT")
    answered = (
        ngettext("%(counter)s profile left", "%(counter)s profiles left", left)
        % {"counter": left}
        if left
        else _("All answered")
    )
    found = matches and ngettext(
        "%(counter)s match", "%(counter)s matches", matches
    ) % {"counter": matches}
    button = _("Open") if left else _("Matches")
    return card(
        event.title,
        "\n".join(
            " · ".join(str(part) for part in line if part)
            for line in ((held, event.location), (answered, found))
        ),
        "info" if left else "muted",
        (left or matches)
        and to(button, reverse("crush_lu:event_attendees", args=[event.pk])),
    )


# --------------------------------------------------------------------------
# A match that is not shared yet: with a coach, or waiting for an answer
# --------------------------------------------------------------------------


@screen("connection_detail")
@ratelimit(key="user", rate="20/h", method="POST")
def connection(request, data, connection_id):
    from .models import EventConnection
    from .services.event_swipes import live_connect_chat
    from .views_connections import (
        CAN_MESSAGE,
        close_quietly,
        connection_partner,
        give_consent,
        is_private_lead,
        needs_consent,
    )

    found, other = connection_partner(request.user, connection_id)
    if other is None:
        gone = _("This connection is no longer available.")
        return go_to(reverse("crush_lu:my_connections"), gone)
    if found.flow == EventConnection.FLOW_SWIPE:
        chat = live_connect_chat(found)
        if chat is not None:
            return go_to(reverse("crush_lu:connect_week_chat_detail", args=[chat.pk]))
    here = reverse("crush_lu:connection_detail", args=[found.pk])
    if found.status == "shared":
        # The chat, a screen of its own in the app.
        return go_to(here) if data is None else done(path=here)
    is_lead = is_private_lead(found)
    if data is not None:
        if is_lead or found.status != "coach_approved":
            return done(_moved_on_text())
        if data.get("consent") is not True:
            return done(close_quietly(found)[1])
        if data.get("agree") is not True:
            return _refused("not_agreed", _consent_text(other))
        _level, said = give_consent(
            found,
            request.user,
            consents=True,
            share_email=data.get("share_email") is True,
            share_phone=data.get("share_phone") is True,
        )
        found.refresh_from_db()
        return done(said, path=here if found.status == "shared" else None)

    profile = other.crushprofile
    top = [
        chips([_connection_status(found, is_lead)]),
        text(found.event.title, quiet=True),
        member(partner_json(request, found, other), "connection", found.pk),
        text(_("Photo visible after contact is shared"), quiet=True),
    ]
    if is_lead:
        return page(profile.display_name, *top, *_lead_blocks(found, profile))
    if needs_consent(found, request.user):
        consent = _consent_blocks(request, other)
    elif found.status == "coach_approved":
        waiting = _(
            "You've given consent! Waiting for %(name)s to consent as well..."
        ) % {"name": profile.display_name}
        consent = [card(waiting, tone="success")]
    else:
        consent = []
    return page(
        profile.display_name,
        *top,
        *consent,
        found.status in CAN_MESSAGE
        and links(
            link(
                _("Messages"),
                reverse("crush_lu:connection_messages", args=[found.pk]),
                icon="chat",
            )
        ),
        found.coach_introduction
        and panel(
            _("Message from Coach %(name)s")
            % {
                "name": (
                    found.assigned_coach.user.first_name if found.assigned_coach else ""
                )
            },
            text(found.coach_introduction),
        ),
        panel(_("Connection Progress"), _progress(found, request.user, profile)),
    )


def _moved_on_text():
    from .views_connections import _moved_on

    return _moved_on()


def _connection_status(found, is_lead):
    if is_lead:
        return _("My Crush! — with your coach")
    return {
        "pending": _("Pending"),
        "accepted": _("Accepted"),
        "coach_reviewing": _("Coach Reviewing"),
        "coach_approved": _("Coach Approved"),
        "declined": _("Declined"),
    }[found.status]


def _lead_blocks(found, profile):
    """The same words whether the lead is new, with the coach or declined."""
    return [
        panel(
            _("My Crush! declared"),
            text(
                _(
                    "It's completely private — %(name)s has not been notified and never will be unless your coach makes the introduction."
                )
                % {"name": profile.display_name}
            ),
            text(
                _(
                    "Your Crush Coach will call you within 48 hours to hear the story and plan the introduction."
                )
            ),
            text(
                _(
                    "Want your coach working for you every week? Ask about Crush Connect during your call."
                )
            ),
            found.requester_note
            and text(
                f"{_('What you told your coach:')} “{found.requester_note}”",
                quiet=True,
            ),
        )
    ]


def _consent_text(other):
    return _("I consent to share my profile details and photos with %(name)s") % {
        "name": other.crushprofile.display_name
    }


def _consent_blocks(request, other):
    name = {"name": other.crushprofile.display_name}

    def check(key, label):
        return {"name": key, "kind": "check", "label": label, "value": False}

    has_phone = bool(request.user.crushprofile.phone_number)
    return [
        heading(_("Consent Required"), small=True),
        text(
            _(
                "Your Crush Coach has approved this connection! Before your profile details and photos are shared with %(name)s, we need your explicit consent."
            )
            % name
        ),
        points(
            _("Profile details and photos"),
            _(
                "Your email address and phone number are only shared if you tick them below."
            ),
            _("Nothing is shared until you both consent."),
        ),
        form(
            [
                section_json(
                    "",
                    "",
                    check("agree", _consent_text(other)),
                    check(
                        "share_email",
                        _("Also share my email address with %(name)s") % name,
                    ),
                    *(
                        [
                            check(
                                "share_phone",
                                _("Also share my phone number with %(name)s") % name,
                            )
                        ]
                        if has_phone
                        else []
                    ),
                )
            ],
            act(request, _("Give Consent"), consent=True),
        ),
        buttons(act(request, _("Not now"), "second", consent=False)),
        text(
            _('"Not now" closes this quietly — the other person is not notified.'),
            quiet=True,
        ),
    ]


def _progress(found, user, profile):
    def moment(when):
        return formats.date_format(timezone.localtime(when), "DATETIME_FORMAT")

    def consented(is_given):
        return f"✅ {_('Accepted')}" if is_given else f"⏳ {_('Pending')}"

    status, coach = found.status, found.assigned_coach
    is_accepted = status not in ("pending", "declined")
    if status == "pending":
        answered = _("Waiting for response...")
    elif found.responded_at:
        answered = moment(found.responded_at)
    else:
        answered = _("Accepted")
    mine, theirs = (
        found.requester_consents_to_share,
        found.recipient_consents_to_share,
    )
    if found.requester_id != user.pk:
        mine, theirs = theirs, mine
    note = found.requester_note and found.flow != "crush"
    return stages(
        stage(
            _("Connection Requested"),
            moment(found.requested_at)
            + (f'\n"{found.requester_note}"' if note else ""),
            is_done=status != "pending",
        ),
        stage(_("Mutual Interest Confirmed"), answered, is_done=is_accepted),
        stage(
            _("Coach Facilitation"),
            (
                _("Coach %(name)s is helping facilitate")
                % {"name": coach.user.first_name}
                if coach
                else _("Pending coach assignment...")
            ),
            is_done=status in ("coach_reviewing", "coach_approved"),
        ),
        stage(
            _("Consent to Share Contacts"),
            f"{_('You:')} {consented(mine)}\n"
            f"{profile.display_name}: {consented(theirs)}",
            is_done=status == "coach_approved",
        ),
        stage(_("Profiles Shared!"), _("Waiting for consents...")),
    )
