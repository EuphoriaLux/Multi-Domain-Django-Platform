"""Joining as screens of the member app, see ``api_member_app_screens``: the
welcome, the phone number, the coaches, the profile and getting verified.

The order of the steps and who may skip one is decided by ``onboarding`` and the
views of the website's pages. An SMS code is the only thing that needs the page
itself: Firebase sends it, and only to a browser.
"""

import json
from urllib.parse import quote, urlencode

from allauth.account.models import EmailAddress
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.html import strip_tags
from django.utils.timesince import timesince
from django.utils.translation import get_language, ngettext
from django.utils.translation import gettext as _

from . import onboarding
from .api_member_app import _error, _refused
from .api_member_app_form import (
    errors_text,
    field_json,
    form_data,
    question_json,
    section_json,
)
from .api_member_app_home import call_card, coach_facts
from .api_member_app_id import identity_json, own_photo_json
from .api_member_app_screens import (
    act,
    after,
    buttons,
    card,
    chips,
    coach,
    coaches,
    done,
    facts,
    fold,
    follow,
    form,
    go_to,
    heading,
    link,
    links,
    own_photos,
    page,
    panel,
    points,
    row,
    rows,
    said,
    screen,
    stage,
    stages,
    steps,
    text,
    to,
)
from .context_processors import site_config_context
from .ios_app_utils import premium_hidden
from .models import CrushProfile, PhoneOTP
from .services import whatsapp
from .views_account import account_settings_url

SUPPORT_MAIL = "mailto:support@crush.lu"


def _own_profile(request):
    profile, _created = CrushProfile.objects.get_or_create(user=request.user)
    return profile


def _answer(response):
    """What one of the website's JSON routes says."""
    return json.loads(response.content)


def _continue(label=None):
    return to(label or _("Continue"), reverse("crush_lu:onboarding_entry"))


def _events_button(label, look=None):
    return to(label, reverse("crush_lu:event_list"), look)


def _where_we_are(request, step):
    """``includes/journey_stepper.html``"""
    chapter = onboarding.active_chapter(step)
    if not EmailAddress.objects.filter(user=request.user, verified=True).exists():
        yield card(
            "",
            strip_tags(
                _(
                    "Verify <strong>%(email)s</strong> to keep your account secure and submit your profile."
                )
                % {"email": request.user.email}
            ),
            "warning",
            to(_("Verify"), account_settings_url("settings")),
        )
    yield steps(
        f"{chapter.label} · {chapter.name}", step, len(onboarding.JOURNEY_STEPS)
    )


# --------------------------------------------------------------------------
# Addresses that only lead on
# --------------------------------------------------------------------------


def _leads_on(url_name, module, view_name):
    @screen(url_name)
    def lead_on(request, data):
        from importlib import import_module

        if data is not None:
            return _error("invalid_request", 400)
        view = getattr(import_module(f"crush_lu.{module}"), view_name)
        return follow(request, view(request))


_leads_on("onboarding_entry", "views_profile", "onboarding_entry")
_leads_on("onboarding_screening_call", "views_profile", "screening_call_step")
_leads_on("crush_preferences", "views", "crush_preferences")


# --------------------------------------------------------------------------
# 1. Welcome
# --------------------------------------------------------------------------


@screen("welcome")
def welcome(request, data):
    from .views_profile import save_intent, welcome_context

    if data is not None:
        if not save_intent(request.user, str(data.get("intent"))):
            return _error("invalid_request", 400)
        return done()

    state = welcome_context(request)
    chosen = state["current_intent"]
    return page(
        _("Welcome"),
        *_where_we_are(request, 1),
        heading(
            (
                _("Hi %(name)s,<br>welcome to Crush.lu.")
                % {"name": state["first_name"]}
            ).replace("<br>", "\n")
        ),
        text(_("Before we start, one quick question to help us guide you.")),
        panel(
            _("What brings you here?"),
            buttons(
                *(
                    act(
                        request,
                        label,
                        "main" if value == chosen else "second",
                        intent=value,
                    )
                    for value, label in state["intent_options"]
                )
            ),
            *_about_the_intent(chosen),
        ),
        heading(
            _("The road ahead · ≈ %(minutes)s min to get started")
            % {"minutes": state["journey_total_min"]},
            small=True,
        ),
        stages(*(_chapter(**chapter) for chapter in state["chapters"])),
        panel(
            _("What makes us different"),
            facts(
                (_("Events first"), _("Mixers, hikes, speed dating — real rooms.")),
                (
                    _("Verified, real people"),
                    _(
                        "We check every member: on a call with a coach, with LuxID or at an event."
                    ),
                ),
                (
                    _("Privacy-first"),
                    _("No public browsing. No swiping feed. Ever."),
                ),
            ),
        ),
        buttons(
            _continue(),
            to(_("I'll finish later"), reverse("crush_lu:dashboard"), "quiet"),
        ),
    )


def _about_the_intent(intent):
    """``partials/welcome_intent_response.html``. Its question who the friend was
    is left out: the page does not keep the answer."""
    if intent == "events":
        yield text(
            _(
                "Perfect — that's exactly what we're built for. Let's get you to your first event."
            )
        )
    elif intent == "curious":
        yield text(_("Great, we'll walk you through it. You can decide step by step."))
    elif intent == "online":
        yield text(
            _(
                "Honest heads-up: we're all about meeting in real life. Crush Connect, our online side, opens once you're verified. Still want to continue?"
            )
        )
        yield buttons(
            _continue(_("Yes, I'm in")),
            to(_("Learn more"), reverse("crush_lu:how_it_works"), "quiet"),
        )


def _chapter(chapter, steps, total_min):
    words = chapter.hint
    if not words and [step.title for step in steps] != [chapter.name]:
        words = " · ".join(str(step.title) for step in steps)
    minutes = f"{total_min}m" if total_min else ""
    return stage(chapter.name, " · ".join(filter(None, [str(words), minutes])))


# --------------------------------------------------------------------------
# 2. Phone number
# --------------------------------------------------------------------------


@screen("onboarding_phone")
def phone(request, data):
    from .views_phone_verification import send_whatsapp_otp, verify_whatsapp_otp

    profile = _own_profile(request)
    # A verified member who has no confirmed number only comes for that.
    if not profile.welcome_seen_at and not profile.is_approved:
        return go_to(reverse("crush_lu:welcome"))
    if data is None:
        # The app may have been closed while the member looked up the code.
        code = _code_on_its_way(profile)
        return (
            _code_page(request, code.phone_number)
            if code
            else _number_page(request, profile)
        )
    if data.get("change"):
        return done(show=_number_page(request, profile))

    number = data.get("phone_number")
    if not isinstance(number, str) or not isinstance(data.get("code", ""), str):
        return _error("invalid_request", 400)
    if "code" in data:
        answer = _answer(verify_whatsapp_otp(request))
        if answer.get("success"):
            return done(answer["message"], path=reverse("crush_lu:onboarding_entry"))
        return done(show=_code_page(request, number, answer))
    answer = _answer(send_whatsapp_otp(request))
    if answer.get("already_verified"):
        return done(answer["message"])
    if answer.get("success"):
        code = _code_on_its_way(profile)
        return done(answer["message"], show=_code_page(request, code.phone_number))
    return done(show=_number_page(request, profile, number, answer))


def _code_on_its_way(profile):
    if profile.phone_verified:
        return None
    return (
        PhoneOTP.objects.filter(
            user_id=profile.user_id,
            channel=PhoneOTP.Channel.WHATSAPP,
            consumed=False,
            expires_at__gt=timezone.now(),
        )
        .order_by("-created_at")
        .first()
    )


def _number_page(request, profile, number=None, answer=None):
    """``onboarding/phone.html``. ``answer``: why no code was sent."""
    from .views_profile import phone_step_context

    return page(
        _("Verify number"),
        *([] if profile.is_approved else _where_we_are(request, 2)),
        heading(_("Let's verify your phone number.")),
        text(
            _(
                "This keeps Crush.lu real and spam-free, and it's the number a Crush Coach calls to welcome you. We never show it to other members."
            )
        ),
        *(
            _confirmed_number(profile)
            if profile.phone_verified
            else _ways_to_confirm(request, phone_step_context(profile), number, answer)
        ),
    )


def _confirmed_number(profile):
    yield card(profile.phone_number, _("Your phone number is verified."), "success")
    yield buttons(_continue())


def _ways_to_confirm(request, state, number, answer):
    if state["luxid_linked_without_phone"]:
        yield card(
            "",
            _(
                "Your LuxID is connected. We still need to confirm your mobile number. Choose a code option below."
            ),
        )
    else:
        yield panel(
            _("Verify with LuxID"),
            chips([_("Recommended")]),
            text(
                _(
                    "Connect LuxID to confirm your identity. If it confirms your mobile number too, you can skip the code."
                )
            ),
            buttons(to(_("Verify with LuxID"), state["luxid_connect_url"])),
            text(
                _(
                    "Free via POST. LuxID verifies you through your mobile number — Luxembourg or abroad, no Luxembourg ID required."
                ),
                quiet=True,
            ),
        )
    yield text(_("Supported calling codes"), quiet=True)
    for option in state["phone_code_options"]:
        yield text(option, quiet=True)
    # A verified member adds the number on the page of their profile.
    sms_page = (
        reverse("crush_lu:edit_profile") + "?section=contact"
        if state["profile"].is_approved
        else reverse("crush_lu:onboarding_phone")
    )
    if not whatsapp.is_configured():
        yield buttons(to(_("Get my code by SMS"), sms_page, browser=True))
        return
    answer = answer or {}
    yield form(
        [
            section_json(
                "",
                "",
                question_json(
                    "phone_number",
                    "phone",
                    _("Phone Number"),
                    # Without the country's code the number would be another one.
                    number or state["profile"].phone_number or "+352 ",
                    error=answer.get("error"),
                    help=_(
                        "We'll send a 6-digit code to your WhatsApp. It takes a few seconds."
                    ),
                    hint="+352 XX XX XX XX",
                ),
            )
        ],
        act(request, _("Get my code on WhatsApp")),
    )
    yield _help_with_the_phone(request, answer)
    yield panel(
        _("No WhatsApp?"),
        buttons(to(_("Get the code by SMS"), sms_page, "second", browser=True)),
    )


def _code_page(request, number, answer=None):
    """``includes/phone_otp_modal.html``. ``answer``: why the code did not count."""
    answer = answer or {}
    return page(
        _("Verify Your Phone"),
        text(f"{_('We sent a 6-digit code to')} {number}\n{_('via WhatsApp')}"),
        form(
            [
                section_json(
                    "",
                    "",
                    question_json(
                        "code",
                        "code",
                        _("Verification code"),
                        "",
                        error=answer.get("error"),
                        max=6,
                    ),
                )
            ],
            act(request, _("Verify Code"), phone_number=number),
        ),
        _help_with_the_phone(request, answer),
        buttons(
            act(request, _("Resend Code"), "second", phone_number=number),
            act(request, _("Change phone number"), "quiet", change=True),
        ),
    )


def _help_with_the_phone(request, answer):
    if not answer:
        return None
    if answer.get("error_code") == "phone_already_in_use":
        words = _(
            "This phone number is already linked to another account. If this is your number, please contact our support team for help."
        )
        message = _(
            "Hi! I need help with phone verification on Crush.lu. My phone number seems to be linked to another account."
        )
    else:
        words = _(
            "Having trouble verifying your phone? Our team can help you directly."
        )
        message = _("Hi! I need help with phone verification on Crush.lu.")
    contact = site_config_context(request)
    if not contact["whatsapp_enabled"] or not contact["whatsapp_number"]:
        return card("", words, "info", to("support@crush.lu", SUPPORT_MAIL, "second"))
    return card(
        "",
        words,
        "info",
        to(
            _("Contact us on WhatsApp"),
            f"https://wa.me/{contact['whatsapp_number']}?text={quote(message)}",
            "second",
        ),
    )


# --------------------------------------------------------------------------
# 3. The coaches
# --------------------------------------------------------------------------


@screen("onboarding_coach_intro")
def coach_intro(request, data):
    """``onboarding/coach_intro.html``"""
    from .views_profile import coach_intro_context

    if data is not None:
        return _error("invalid_request", 400)
    profile = _own_profile(request)
    if not profile.phone_verified:
        return go_to(reverse("crush_lu:onboarding_phone"))
    state = coach_intro_context(request, profile)
    expected = state["coach_call_expected"]
    faces = coaches(coach_facts(request, who) for who in state["coaches"])
    return page(
        _("Meet the Coaches"),
        *_where_we_are(request, 3),
        *(_the_call(profile) if expected else _what_coaches_do(state)),
        faces
        and panel(
            _("It could be one of them") if expected else _("A few of our coaches"),
            faces,
            not expected and text(_("Meet them in person at your first event.")),
        ),
        expected
        and state["luxid_connect_url"]
        and panel(
            _("In a hurry?"),
            text(
                _(
                    "With LuxID you're verified as soon as your profile is done. No call needed."
                )
            ),
            buttons(to(_("Use LuxID instead"), state["luxid_connect_url"], "second")),
        ),
        buttons(
            to(
                _("Got it — let's build my profile"),
                reverse("crush_lu:create_profile"),
            )
        ),
    )


def _the_call(profile):
    yield heading(_("A coach will call you."))
    yield text(
        strip_tags(
            _(
                "One of our coaches calls you on <strong>%(phone)s</strong> to say hello and verify your profile. It's a friendly chat of about 15 minutes, not an interview."
            )
            % {"phone": profile.phone_number}
        )
    )
    yield text(_("The call can come from a number you don't know, so please pick up."))
    yield heading(_("What happens on the call"), small=True)
    yield stages(
        stage(_("The coach checks that it's really you")),
        stage(_("You tell them who you'd like to meet")),
        stage(_("You're verified, and you can join our events and Crush Connect")),
    )


def _what_coaches_do(state):
    linked = state["luxid_connected"]
    yield heading(_("Real coaches, real events."))
    yield text(
        _(
            "Crush.lu is about real people meeting in person — no bots, no algorithms deciding who belongs. Our coaches host the events and meet new members face to face when they come along."
        )
    )
    if linked:
        yield card(
            "",
            _(
                "Your LuxID is connected: you're verified as soon as you submit your profile. A coach may still call you to say hello."
            ),
            "success",
        )
    yield heading(_("What a coach does"), small=True)
    yield points(
        _("Hosts our events and welcomes you in person"),
        not linked
        and _("Verifies you face-to-face when you arrive — that's all it takes"),
        _("Is your point of contact if anything feels off"),
    )


# --------------------------------------------------------------------------
# 4. The profile
# --------------------------------------------------------------------------


@screen("create_profile")
def build_profile(request, data):
    """``create_profile.html``: its four sections are a screen each."""
    from .views import create_profile_context

    state = create_profile_context(request)
    if not isinstance(state, dict):
        return follow(request, state)
    if state["profile"] is None:
        return go_to(reverse("crush_lu:onboarding_entry"))
    if data is None:
        return _section(request, state, _section_number(request, state))
    save = {
        1: _save_basics,
        2: _save_identity,
        3: _save_privacy,
        4: _submit,
    }.get(data.get("section"))
    return save(request, state, data) if save else _error("invalid_request", 400)


def _section_number(request, state):
    profile = state["profile"]
    # Without these nothing after them can be saved.
    if profile.wizard_step == 1 or not profile.event_languages:
        return 1
    asked = request.GET.get("section")
    if asked in ("1", "2", "3", "4"):
        return int(asked)
    step = state["current_step"]
    return 1 if step == "step1" else step


def _section_path(state, number):
    query = {"section": number}
    if state.get("is_editing"):
        query["edit"] = 1
    return f"{reverse('crush_lu:create_profile')}?{urlencode(query)}"


def _section(request, state, number, sent=None, answer=None):
    """``answer``: what is wrong with what the member ``sent``."""
    editing = state.get("is_editing")
    names = (_("Basic Info"), _("Event Identity"), _("Photos"), _("Review"))
    feedback = getattr(state.get("submission"), "feedback_to_user", "")
    blocks = {1: _basics, 2: _identity, 3: _photos, 4: _review}[number]
    return page(
        _("Edit Your Profile") if editing else _("Build your profile"),
        *(
            []
            if editing
            else _where_we_are(request, onboarding.get_current_step(state["profile"]))
        ),
        feedback and card(_("Coach Feedback:"), feedback, "warning"),
        steps(
            f"{_('Section ')}{number}{_(' of ')}{len(names)}{_(' — ')}{names[number - 1]}",
            number,
            len(names),
        ),
        *blocks(request, state, sent, answer or {}),
        number > 1
        and buttons(
            to(_("Back"), _section_path(state, number - 1), "quiet", instead=True)
        ),
    )


def _saved(request, state, number, sent, response):
    """On to the next section, or the same one with what is wrong."""
    answer = _answer(response)
    if answer.get("success"):
        return done(path=_section_path(state, number + 1))
    return done(show=_section(request, state, number, sent, answer))


def _problem(answer, name):
    errors = answer.get("errors", {}).get(name)
    return errors_text([errors] if isinstance(errors, str) else errors or [])


def _general_problem(answer):
    return None if answer.get("errors") else answer.get("error")


def _basics(request, state, sent, answer):
    from .models import CrushProfile

    profile, form_ = state["profile"], state["form"]
    born = form_.fields["date_of_birth"].widget.attrs
    languages = dict(CrushProfile.EVENT_LANGUAGE_CHOICES)
    flags = {"en": "🇬🇧", "de": "🇩🇪", "fr": "🇫🇷", "lu": "🇱🇺"}
    now = sent or {
        "date_of_birth": (
            profile.date_of_birth.isoformat() if profile.date_of_birth else ""
        ),
        "gender": profile.gender or "",
        "location": profile.location or "",
        "event_languages": profile.event_languages
        or [code for code in languages if code == get_language()],
    }
    yield form(
        [
            section_json(
                _("Basic Information"),
                _("Let's start with the essentials"),
                question_json(
                    "date_of_birth",
                    "date",
                    _("Date of Birth"),
                    now.get("date_of_birth") or "",
                    help=form_.fields["date_of_birth"].help_text,
                    first=born["min"],
                    last=born["max"],
                ),
                question_json(
                    "gender",
                    "choice",
                    _("Gender"),
                    now.get("gender") or "",
                    error=_problem(answer, "gender"),
                    help=_("How do you identify?"),
                    options=[
                        {"value": value, "label": f"{icon} {label}"}
                        for value, icon, label in (
                            ("M", "👨", _("Male")),
                            ("F", "👩", _("Female")),
                            ("NB", "🧑", _("Non-binary")),
                            ("O", "✨", _("Other")),
                        )
                    ],
                ),
                question_json(
                    "location",
                    "select",
                    _("Location in Luxembourg"),
                    now.get("location") or "",
                    error=_problem(answer, "location"),
                    hint=_("Select your region..."),
                    options=[
                        {"value": value, "label": str(label)}
                        for value, label in form_.LOCATION_CHOICES
                        if value
                    ],
                ),
                question_json(
                    "event_languages",
                    "choices",
                    _("Languages for Events"),
                    now.get("event_languages") or [],
                    error=_problem(answer, "event_languages"),
                    help=" ".join(
                        [
                            _("Which languages can you speak at in-person events?"),
                            _(
                                "You will only be able to sign up for events in your selected languages. Open Format events are available to everyone regardless of language selection."
                            ),
                        ]
                    ),
                    options=[
                        {"value": code, "label": f"{flags[code]} {label}"}
                        for code, label in languages.items()
                    ],
                ),
            )
        ],
        act(request, _("Continue"), section=1),
        error=_general_problem(answer),
    )


def _save_basics(request, state, data):
    from .views_profile import save_profile_step1

    sent = {
        name: data.get(name) or ""
        for name in ("date_of_birth", "gender", "location")
        if isinstance(data.get(name) or "", str)
    }
    sent["event_languages"] = data.get("event_languages") or []
    return _saved(request, state, 1, sent, save_profile_step1(request, sent))


def _choices(groups, chosen):
    return {
        "value": [str(value) for value in chosen],
        "options": [
            {
                "value": str(option["value"]),
                "label": option["label"],
                "group": group["label"],
            }
            for group in groups
            for option in group["options"]
        ],
    }


def _identity(request, state, sent, answer):
    identity = identity_json(state["profile"])
    choices, limits = identity["choices"], identity["limits"]
    now = sent or {
        "qualities_ids": identity["qualities"],
        "defects_ids": identity["defects"],
        "interests_new": identity["interests"],
        "ask_me_about": identity["askMeAbout"],
        "event_vibe": identity["vibe"],
    }

    def question(name, label, groups, limit, **more):
        return question_json(
            name,
            "choices",
            label,
            error=_problem(answer, name),
            max=limits[limit],
            **_choices(choices[groups], now[name]),
            **more,
        )

    yield form(
        [
            section_json(
                _("Your Event Identity"),
                _(
                    "This is what people will discover about you at our events — no long bio needed. (All optional.)"
                ),
                question("qualities_ids", _("My Qualities"), "qualities", "traits"),
                question("defects_ids", _("My Defects"), "defects", "traits"),
            ),
            section_json(
                "",
                "",
                question(
                    "interests_new",
                    _("Your interests"),
                    "interests",
                    "interests",
                    help=_("Pick up to 8 — these appear as chips at events."),
                ),
                question(
                    "ask_me_about",
                    _("Ask me about…"),
                    "interests",
                    "askMeAbout",
                    help=_(
                        "Highlight up to 3 of your interests as conversation starters."
                    ),
                    hint=_("Select some interests above first."),
                    within="interests_new",
                ),
            ),
            section_json(
                "",
                "",
                question_json(
                    "event_vibe",
                    "choice",
                    _("My event vibe"),
                    now["event_vibe"] or "",
                    error=_problem(answer, "event_vibe"),
                    options=[
                        *choices["vibes"],
                        {"value": "", "label": _("Skip for now")},
                    ],
                ),
            ),
        ],
        act(request, _("Continue"), section=2),
        error=_general_problem(answer),
    )


def _save_identity(request, state, data):
    from .views_profile import save_profile_step2

    def chosen(name):
        ids = data.get(name)
        return [str(item) for item in ids] if isinstance(ids, list) else []

    names = ("qualities_ids", "defects_ids", "interests_new", "ask_me_about")
    sent = {name: chosen(name) for name in names}
    sent["event_vibe"] = str(data.get("event_vibe") or "")
    # The page sends the traits as "1,2,3".
    traits = {name: ",".join(sent[name]) for name in ("qualities_ids", "defects_ids")}
    return _saved(
        request, state, 2, sent, save_profile_step2(request, {**sent, **traits})
    )


def _photos(request, state, sent, answer):
    profile, form_ = state["profile"], state["form"]
    yield heading(_("Add Photos"), small=True)
    yield text(_("Add 1–3 photos. Optional, but recommended."))
    # Coaches look at the photos later, so there is nothing about that yet.
    yield own_photos(
        {**own_photo_json(request, profile, slot), "review": None} for slot in (1, 2, 3)
    )
    yield text(
        f"{_('Tip:')} {_('Use clear photos where your face is visible. Avoid group photos!')}",
        quiet=True,
    )
    yield form(
        [
            section_json(
                _("Privacy Settings"),
                "",
                field_json(
                    form_,
                    "show_full_name",
                    "check",
                    _("Show my full name"),
                    help=_("Otherwise only your first name will be shown"),
                ),
                field_json(
                    form_,
                    "show_exact_age",
                    "check",
                    _("Show my exact age"),
                    help=_("Otherwise show age range (e.g., 25-29)"),
                ),
            )
        ],
        act(request, _("Continue"), section=3),
        error=_general_problem(answer),
    )


def _save_privacy(request, state, data):
    from .views_profile import save_profile_step3

    return _saved(request, state, 3, data, save_profile_step3(request, form_data(data)))


def _review(request, state, sent, answer):
    profile = state["profile"]
    identity = identity_json(profile)
    regions = dict(state["form"].LOCATION_CHOICES)
    languages = dict(CrushProfile.EVENT_LANGUAGE_CHOICES)
    vibes = {vibe["value"]: vibe["label"] for vibe in identity["choices"]["vibes"]}
    chosen = [
        vibes.get(identity["vibe"]),
        *(
            option["label"]
            for group in identity["choices"]["interests"]
            for option in group["options"]
            if str(option["value"]) in map(str, identity["interests"])
        ),
    ]
    photos = [own_photo_json(request, profile, slot)["photo"] for slot in (1, 2, 3)]

    def line(title, words, section):
        edit = section and to(
            _("Edit"), _section_path(state, section), "quiet", instead=True
        )
        return row(title, words, actions=[edit] if edit else ())

    yield heading(_("Review & Submit"), small=True)
    yield text(_("Almost done! Review your information"))
    yield rows(
        {
            **line(
                _("Photos"),
                (
                    ""
                    if photos[0]
                    else _("Members recognise you at events by your photo — add one.")
                ),
                3,
            ),
            "photos": [photo for photo in photos if photo],
        },
        line(
            _("Your Event Identity"),
            " · ".join(filter(None, chosen)) or _("Nothing selected yet (optional)"),
            2,
        ),
        line(
            _("Languages for Events"),
            " · ".join(
                str(languages.get(code, code)) for code in profile.event_languages or []
            )
            or _("None selected yet"),
            1,
        ),
        # A confirmed number stays.
        line(_("Phone Number"), profile.phone_number or _("Not provided"), None),
        line(
            _("Date of Birth"),
            (
                date_format(profile.date_of_birth, "j M Y")
                if profile.date_of_birth
                else _("Not provided")
            ),
            1,
        ),
        line(
            _("Gender"),
            profile.get_gender_display() if profile.gender else _("Not selected"),
            1,
        ),
        line(
            _("Location"),
            regions.get(profile.location) if profile.location else _("Not selected"),
            1,
        ),
    )
    yield panel(
        _("What Happens Next?"),
        stages(
            stage(
                _("Profile Complete"),
                _("Your profile is ready — you're almost there!"),
            ),
            stage(_("Get Verified"), _how_to_get_verified(profile)),
            stage(
                _("Start Connecting"),
                _("Join events and start meeting real people!"),
            ),
        ),
    )
    yield text(
        f"{_('Privacy First:')} "
        + _(
            "We use your phone number to verify it's really you, and a Crush Coach may call you on it. It won't be shared with other members without your consent."
        ),
        quiet=True,
    )
    yield buttons(act(request, _("Submit Profile"), section=4))


def _how_to_get_verified(profile):
    from .services.coach_call_expectation import coach_call_expected

    if coach_call_expected(profile):
        return _(
            "A coach calls you to verify your profile. Don't want to wait? Connect your LuxID or meet a coach at an event."
        )
    return _(
        "Come to an event and a coach verifies you in person, or connect your LuxID in seconds — no waiting."
    )


def _submit(request, state, data):
    from .views_profile import complete_profile_submission

    response = complete_profile_submission(request)
    path = response.url
    if path == reverse("account_email"):
        # crush.lu has no page for the addresses; the account is in its place.
        path = account_settings_url("settings")
    return done(said(request), path=path)


# --------------------------------------------------------------------------
# 5. Getting verified
# --------------------------------------------------------------------------


@screen("crush_id_verify")
def get_verified(request, data):
    from .services.verification_funnel import funnel_visible

    if funnel_visible(request.user):
        return _connect_verification(request, data)
    return _verification(request, data)


def _verification(request, data):
    """``profile_submitted.html``"""
    from .views import (
        api_submission_note,
        profile_submitted_context,
        request_verification_call,
    )

    note = None
    if data is not None:
        if data.get("call"):
            return after(
                request, request_verification_call(request), "crush_lu:crush_id_verify"
            )
        if "note" not in data:
            return _error("invalid_request", 400)
        note = data["note"]
        if not isinstance(note, str):
            return _error("invalid_request", 400)
        answer = _answer(api_submission_note(request))
        if answer.get("success"):
            return done(_("Note sent to your coach"))
        note = note, answer["error"]

    state = profile_submitted_context(request)
    if not isinstance(state, dict):
        return follow(request, state)
    is_own_way = not state["submission"] or state["claim_lapsed"]
    shown = page(
        _("Get verified"),
        *_where_we_are(request, 5),
        *(_own_way(state) if is_own_way else _coach_path(request, state, note)),
        *_ways_to_get_verified(request, state),
        is_own_way
        and buttons(
            to(
                _("Edit Profile Details"),
                f"{reverse('crush_lu:create_profile')}?edit=1",
                "quiet",
            )
        ),
    )
    return shown if data is None else done(show=shown)


def _own_way(state):
    expected = state["coach_call_expected"]
    if state["path_locked"] and state["premium_path_recovery_case"]:
        title = _("Payment received")
    elif state["path_locked"]:
        title = _("Your profile is ready. Next: complete your Premium membership.")
    elif expected:
        title = _("Your profile is ready. A coach will call you.")
    elif state["luxid_unavailable"]:
        title = _("Your profile is ready. Next: get verified at an event.")
    else:
        title = _(
            "Your profile is ready. Next: get verified at an event or with LuxID."
        )
    yield heading(title)
    if expected and not state["path_locked"]:
        yield text(_("You don't have to do anything. Just keep your phone close."))
    if state["has_luxid_account"]:
        yield card(
            _("LuxID connected"),
            _("Your profile verification is processing."),
            "success",
        )


def _coach_path(request, state, note):
    """A coach has taken this member, or looks at the profile again."""
    submission = state["submission"]
    status = submission.status
    paused = submission.is_paused
    if status in ("pending", "under_review", "recontact_coach") or paused:
        yield _coach_news(state)
    if status in ("pending", "under_review"):
        if not paused:
            yield from _waiting_for_the_coach(request, state, note)
        return
    if status == "revision":
        yield heading(_("Almost There! A Few Tweaks Needed"))
        yield text(
            _("Your coach has reviewed your profile and suggested a few improvements.")
        )
        if submission.feedback_to_user:
            yield card(_("Coach Feedback:"), submission.feedback_to_user, "warning")
        yield buttons(
            to(_("Update Your Profile"), reverse("crush_lu:edit_profile")),
            _events_button(_("Browse Events (while you wait)")),
        )
    elif status == "approved":
        yield heading(_("Profile Approved!"))
        yield text(
            _("Your identity was verified with LuxID.")
            if state["has_luxid_account"]
            else _("Congratulations! Your profile has been approved by our coaches.")
        )
        yield text(_("You can now register for events and start making connections!"))
        yield buttons(
            to(_("Go to Dashboard"), reverse("crush_lu:dashboard")),
            _events_button(_("Browse Events")),
        )
    elif status == "recontact_coach":
        yield heading(_("Coach Needs to Speak With You"))
        yield text(
            _(
                "Your coach tried to reach you but couldn't connect. Please contact them to complete your screening call."
            )
        )
        yield heading(_("Next Steps:"), small=True)
        yield stages(
            stage(_("Contact your coach using the information below")),
            stage(_("Schedule a time for your screening call")),
            stage(_("Complete the call to get your profile approved")),
        )
        if submission.coach:
            yield _coach_to_reach(
                request,
                state,
                _("Hi! I would like to schedule my screening call for Crush.lu."),
                (_("WhatsApp Coach"), _("Call Coach"), _("Email Coach")),
            )
        yield buttons(_events_button(_("Browse Events (while you wait)"), "second"))
    else:
        yield heading(_("Profile Submitted Successfully!"))
        yield text(
            _("Your profile has been submitted for review by our Crush Coaches.")
        )


def _coach_news(state):
    """The banner on top: a call to arrange, or what became of the review."""
    submission, news = state["submission"], state["hybrid_user_state"]
    if invite := call_card(state["call_invite"]):
        return {"kind": "card", **invite}
    if news == "fallback_offered":
        return card(
            _("Book your screening call"),
            _(
                "We've sent you an email with a direct booking link — or pick a slot right now from here."
            ),
            "info",
            state["has_booking_token"]
            and to(
                _("Pick a time"),
                reverse("crush_lu:book_screening", args=[submission.booking_token]),
                browser=True,
            ),
        )
    if news == "escalated":
        return card(
            _("Reassigned for a faster review"),
            _(
                "Your profile is now with a different coach who can get back to you sooner. Thanks for your patience."
            ),
        )
    if news == "in_recontact":
        days = state["recontact_days_remaining"]
        return card(
            _("Your coach is waiting to hear from you"),
            (
                ngettext(
                    "You have %(days)s day left to get in touch before your profile is paused.",
                    "You have %(days)s days left to get in touch before your profile is paused.",
                    days,
                )
                % {"days": days}
                if days
                else _(
                    "Reply to the email from your coach or book a new slot to continue."
                )
            ),
            "warning",
        )
    if news == "paused":
        return card(
            _("Profile paused"),
            _(
                "Your review is on hold. Check your inbox for a reactivation link — you can resume any time."
            ),
            "warning",
        )
    return None


def _waiting_for_the_coach(request, state, note):
    submission, claimed = state["submission"], state["call_claim_coach"]
    if state["path_locked"]:
        yield chips([_("Coach Verification · Premium")])
    if claimed:
        name = state["call_claim_name"]
        yield heading(
            _("%(coach)s will call you to verify your profile") % {"coach": name}
            if name
            else _("A Crush coach will call you to verify your profile")
        )
        yield text(
            _(
                "Your Crush coach will get in touch by phone or message to arrange a short call."
            )
        )
    elif state["luxid_connect_url"]:
        yield heading(_("Verify your identity"))
        yield text(_("One last step to complete your profile approval."))
        yield panel(
            _("Verify instantly with LuxID"),
            text(
                _(
                    "Connect your LuxID account and get approved in seconds, without waiting."
                )
            ),
            buttons(to(_("Connect LuxID & get verified"), state["luxid_connect_url"])),
            text(
                _(
                    "LuxID is Luxembourg's official login service, operated by POST Luxembourg."
                ),
                quiet=True,
            ),
        )
        yield card(
            _("Wait for coach review"),
            f"{_('Your profile is also in our review queue.')}\n"
            f"{state['estimated_review_display']} · {_('estimated wait')}",
        )
    else:
        yield from _review_progress(state)

    if submission.coach:
        yield heading(_("Your Crush Coach"), small=True)
        yield (
            _claiming_coach(request, state)
            if claimed
            else _coach_to_reach(
                request,
                state,
                _(
                    "Hi! I recently submitted my Crush.lu profile and wanted to check in. Is there anything I should prepare for the screening call?"
                ),
                (_("WhatsApp"), _("Call"), _("Email")),
                _("Have a question? Reach out:"),
            )
        )
    else:
        yield card(
            _("Coach Assignment in Progress"),
            _(
                "We're matching you with the best available coach. You'll be notified once assigned."
            ),
        )
    if state["pre_screening_visible"]:
        yield _pre_screening_link(state)
    yield _note_to_the_coach(request, submission, note)
    yield fold(
        _("Prepare for your screening call"),
        points(
            _("Have your phone nearby and charged"),
            _("Think about what you're looking for in a partner"),
            _("Review your profile photos - make sure they represent you well"),
            _("The call usually takes 5-10 minutes"),
            _("It's a friendly chat to verify your identity - not an interview!"),
        ),
    )


def _review_progress(state):
    submission, queue = state["submission"], state["queue_position"]
    if submission.coach and queue:
        place = _("Position #%(pos)s of %(total)s in your coach's queue") % {
            "pos": queue,
            "total": state["total_coach_pending"],
        }
    elif submission.coach:
        place = _("Next in queue")
    elif state["total_channel"]:
        place = _("Position #%(pos)s of %(total)s in the verification channel") % {
            "pos": queue + 1,
            "total": state["total_channel"],
        }
    else:
        place = _("Waiting for a coach to pick up your profile")
    yield heading(_("Profile Under Review"))
    yield text(
        _("Submitted %(time)s ago") % {"time": timesince(submission.submitted_at)},
        quiet=True,
    )
    yield card(
        (
            _("Your coach's avg. review time")
            if state["is_coach_specific_estimate"]
            else _("Estimated review time")
        ),
        f"{state['estimated_review_display']}\n"
        + _("Based on recent review data. Actual time may vary."),
    )
    yield panel(
        _("Review Progress"),
        stages(
            stage(
                _("Profile Submitted"),
                date_format(
                    timezone.localtime(submission.submitted_at), "DATETIME_FORMAT"
                ),
                is_done=True,
            ),
            stage(
                _("Coach Assigned"),
                (
                    submission.coach.user.get_full_name()
                    if submission.coach
                    else _("Finding the best coach for you...")
                ),
                is_done=bool(submission.coach),
            ),
            stage(_("Under Review"), place),
            stage(_("Feedback & Approval"), _("You'll be notified when complete")),
        ),
    )


def _full_name(request, who):
    """This page names the coach in full."""
    known_as = coach_facts(request, who)
    return {**known_as, "name": who.user.get_full_name() or known_as["name"]}


def _claiming_coach(request, state):
    """Only a Crush number, never the coach's own."""
    chat = state["call_claim_whatsapp"]
    return coach(
        _full_name(request, state["submission"].coach),
        _("Have a question? Reach out:") if chat else "",
        *([to(_("WhatsApp"), chat.url, "second")] if chat else []),
    )


def _coach_to_reach(request, state, message, labels, words=""):
    who, number = state["submission"].coach, state["coach_contact_phone"]
    chat, call, mail = labels
    ways = [to(mail, f"mailto:{who.user.email}", "second")]
    if state["coach_phone_available"]:
        ways = [
            to(chat, f"https://wa.me/{number}?text={quote(message)}", "second"),
            to(call, f"tel:+{number}", "second"),
            *ways,
        ]
    return coach(_full_name(request, who), words, *ways)


def _pre_screening_link(state):
    path = reverse("crush_lu:pre_screening")
    if state["pre_screening_submitted"]:
        return links(
            link(
                _("Pre-screening submitted ✓"),
                path,
                _("Your Coach has your answers. Tap to view or edit until the call."),
                "verified",
            )
        )
    return links(
        link(
            _("Help your Coach prepare"),
            path,
            _(
                "Answer a few quick questions (3 min) so the call is about you, not paperwork."
            ),
            "question",
        )
    )


def _note_to_the_coach(request, submission, note):
    """``note``: one that was not sent, and why."""
    if submission.candidate_note:
        return panel(
            _("Note sent to your coach"),
            text(f"{_('Your note:')}\n{submission.candidate_note}"),
        )
    if submission.status != "pending":
        return None
    words, error = note or ("", None)
    title = _("Send a note to your coach")
    questions = form(
        [
            section_json(
                "",
                _(
                    "Let your coach know anything relevant - availability for the screening call, special circumstances, or questions."
                ),
                question_json(
                    "note",
                    "text",
                    "",
                    words,
                    error=error,
                    hint=_("e.g., I am available for a call weekdays after 6 PM..."),
                    max=500,
                ),
            )
        ],
        act(request, _("Send Note"), "second"),
    )
    # Folded away, what is wrong could not be seen.
    return (panel if error else fold)(title, questions)


def _ways_to_get_verified(request, state):
    """``partials/_verification_options.html``"""
    if state["path_locked"]:
        yield _premium_first(state)
        return
    expected, claimed = state["coach_call_expected"], state["call_claim_coach"]
    no_luxid = state["luxid_unavailable"]
    if expected:
        yield panel(
            _("Your coach call"),
            text(
                strip_tags(
                    _(
                        "One of our coaches calls you on <strong>%(phone)s</strong> to say hello and verify your profile. It takes about 15 minutes."
                    )
                    % {"phone": state["profile"].phone_number}
                )
            ),
            text(
                _("The call can come from a number you don't know, so please pick up.")
            ),
        )
    if expected or claimed:
        yield heading(_("Don't want to wait?"), small=True)
        yield text(
            _("You can also get verified at an event.")
            if no_luxid
            else _("You can also get verified with LuxID or at an event.")
        )
    elif no_luxid:
        yield heading(_("How verification works"), small=True)
    else:
        yield heading(
            (
                _("Three ways to get verified")
                if state["coach_call_available"]
                else _("Two ways to get verified")
            ),
            small=True,
        )
        yield text(_("Pick whichever suits you — you only need one."))
    if not no_luxid:
        yield _verify_with_luxid(state)
    yield _verify_at_an_event(state["next_entry_events"])
    if state["coach_call_available"]:
        yield panel(
            _("Talk to a Coach"),
            text(
                _(
                    "No LuxID and no event coming up? Ask for a short call. A Crush Coach contacts you, you talk for a few minutes by video or phone, and your profile is verified."
                )
            ),
            buttons(
                act(request, _("Request a call with a Coach"), "second", call=True)
            ),
        )
    if no_luxid:
        yield card(
            _("Verify with LuxID"),
            _("Not available right now — come to an event to get verified instead."),
        )
    if not expected and not claimed and not premium_hidden(request):
        yield panel(
            _("A hand-picked match every week — one month free"),
            text(
                _(
                    "Thanks to LuxID, join Crush Connect in a few clicks. A Crush Coach will propose a potential match with a member of our Premium list — go Premium to be part of it. Every week, your Coach suggests a hand-picked match based on your profile. One month is on the house!"
                )
            ),
            buttons(
                to(_("Discover Premium"), reverse("crush_lu:premium_overview"), "quiet")
            ),
        )


def _premium_first(state):
    from .services.premium_recovery import member_notice

    if case := state["premium_path_recovery_case"]:
        return card("", member_notice(case.payment), "warning")
    chosen = state["premium_pending"].coach
    return panel(
        _("You're on the Premium path"),
        text(
            _("No need to pick another option — just complete your premium membership.")
        ),
        text(
            _("%(coach)s is reserved for you") % {"coach": chosen.user.first_name}
            if chosen
            else _("Your premium coach is reserved")
        ),
        text(
            _(
                "Payment pending — we'll be in touch. You can change your coach or cancel from here."
            )
        ),
        buttons(to(_("Manage your choice"), reverse("crush_lu:premium_choose_coach"))),
    )


def _verify_with_luxid(state):
    url = state["luxid_connect_url"]
    return panel(
        _("Verify with LuxID"),
        chips([_("Recommended")]),
        text(
            _(
                "With LuxID (Luxembourg's official login app), a few clicks are all it takes to verify it's you. Once that's done, your profile shows “Verified with LuxID” and Crush Connect unlocks automatically."
            )
        ),
        (
            buttons(to(_("Connect LuxID"), url))
            if url
            else chips([_("LuxID connected")], "success")
        ),
    )


def _verify_at_an_event(events):
    def when_and_where(event):
        moment = date_format(timezone.localtime(event.date_time), "D j M, H:i")
        return " · ".join(filter(None, [moment, event.location]))

    every = reverse("crush_lu:event_list")
    return panel(
        _("Come to an event"),
        text(
            _(
                "Prefer real life? No problem — come to an event and a Coach will verify you face to face. On your marks, get set, go: you can then start meeting the person who'll become your Crush."
            )
        ),
        events
        and links(
            *(
                link(
                    event.title,
                    reverse("crush_lu:event_detail", args=[event.pk]),
                    when_and_where(event),
                    "events",
                )
                for event in events
            )
        ),
        buttons(
            to(_("See all entry events"), f"{every}?entry=1", "second")
            if events
            else to(_("Browse Events"), every, "second")
        ),
    )


def _connect_verification(request, data):
    """``crush_connect/verification.html``: the way to Connect Week by video."""
    from .models import ProfileSubmission
    from .views import _verify_pending_luxid_member
    from .views_verification_funnel import (
        connect_verification_cancel,
        connect_verification_request,
        funnel_state,
    )

    if data is not None:
        if data.get("cancel"):
            connect_verification_cancel(request)
            return done()
        if not data.get("video"):
            return _error("invalid_request", 400)
        response = connect_verification_request(request)
        if response.status_code == 429:
            return _refused("rate_limited", _answer(response)["error"])
        if response.status_code == 409:
            return _refused(
                "not_saved",
                _(
                    "Your request could not be saved. Check your current next step below."
                ),
            )
        return done()

    profile = CrushProfile.objects.filter(user=request.user).first()
    submission = ProfileSubmission.latest_for_profile(profile) if profile else None
    if profile and _verify_pending_luxid_member(request, profile, submission):
        return go_to(reverse("crush_lu:crush_id_verify"), said(request))

    funnel = funnel_state(request)
    return page(
        _("Your Connect verification"),
        text(_("Your path to Connect Week"), quiet=True),
        heading(funnel["title"]),
        text(funnel["body"]),
        *_the_appointment(funnel),
        buttons(
            (
                act(request, _("Request a video verification"), video=True)
                if funnel["can_request"]
                else funnel["action_url"]
                and to(funnel["action_label"], funnel["action_url"])
            ),
            funnel["can_cancel"]
            and act(request, _("Cancel my video request"), "quiet", cancel=True),
        ),
        *(
            _two_routes(request, funnel["method"])
            if funnel["state"] != "restricted"
            else []
        ),
    )


def _the_appointment(funnel):
    if name := funnel.get("coach_name"):
        yield text(_("Your verification coach: %(name)s") % {"name": name})
    if slot := funnel.get("appointment"):
        yield text(date_format(timezone.localtime(slot.start_at), "l j F, H:i T"))


def _two_routes(request, method):
    yield heading(_("Two routes, the same Connect Week"), small=True)
    yield stages(
        stage(
            _(
                "Digital: submit your profile, link LuxID, then complete a live video verification with a coach."
            )
        ),
        stage(
            _(
                "At an event: have your participation confirmed in person by a Crush coach."
            )
        ),
    )
    yield text(
        _(
            "A video verification is not an in-person meeting: only a coach check-in at an event earns the gold “Met in person” badge."
        )
    )
    yield text(
        _(
            "Your first photo needs coach approval before discovery. You can complete your Connect preferences, questions and consent alongside verification."
        )
        if premium_hidden(request)
        else _(
            "Your first photo needs coach approval before discovery. You can complete your Connect preferences, questions and consent alongside verification. Premium is a separate service."
        )
    )
    events = {
        "video": _("Earn the gold badge at an event"),
        "": _("Browse upcoming events"),
    }.get(method or "")
    yield buttons(
        events and _events_button(events, "second"),
        to(_("My verification details"), reverse("crush_lu:crush_id"), "quiet"),
    )


# --------------------------------------------------------------------------
# Not approved
# --------------------------------------------------------------------------


@screen("profile_rejected")
def rejected(request, data):
    """``profile_rejected.html``"""
    from .views import profile_rejected_context

    if data is not None:
        return _error("invalid_request", 400)
    state = profile_rejected_context(request)
    if state is None:
        return go_to(reverse("crush_lu:dashboard"))
    feedback = getattr(state["submission"], "feedback_to_user", "")
    return page(
        _("Profile Not Approved"),
        heading(_("Profile Not Approved")),
        text(
            _(
                "Your profile does not comply with our Terms of Service and has not been approved. It cannot be resubmitted."
            )
        ),
        feedback and panel(_("Feedback from our team"), text(feedback)),
        text(
            _(
                "If you have questions about this decision, you can contact our support team."
            )
        ),
        buttons(
            to("support@crush.lu", SUPPORT_MAIL, "second"),
            to(
                _("Review our Terms of Service"),
                reverse("crush_lu:terms_of_service"),
                "quiet",
            ),
            to(
                _("Delete my profile and data"),
                reverse("crush_lu:delete_crushlu_profile"),
                "danger",
            ),
        ),
        text(
            _(
                "Removes your dating profile, photos, and event history. Your PowerUp account remains active for other platforms."
            ),
            quiet=True,
        ),
    )
