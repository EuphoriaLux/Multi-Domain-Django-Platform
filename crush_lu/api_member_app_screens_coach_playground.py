"""The playground, where a coach plays the member side with a practice member, as screens
of the member app. Only the test server has it. See ``api_member_app_coach``."""

from django.contrib.auth import logout
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils.translation import gettext as _

from .api_member_app_coach import (
    address,
    ask,
    coach_forms,
    local,
    tell,
    went,
)
from .api_member_app_form import question_json, section_json
from .api_member_app_home import _own_path
from .api_member_app_screens import (
    act,
    buttons,
    card,
    fold,
    follow,
    form,
    heading,
    link,
    links,
    notice,
    page,
    panel,
    said,
    screen,
    signed_out,
    somebody_else,
    stage,
    stages,
    text,
    to,
    tools,
)
from .context_processors import crush_user_context

coach_forms(
    "coach_playground_scenario",
    "coach_playground_connect",
    "coach_playground_mixer",
)


@screen("coach_playground")
def playground(request, data):
    if data is not None:
        # The only button that asks this page itself: "sign in again".
        logout(request)
        return signed_out()
    answer = ask(request, None)
    if isinstance(answer, TemplateResponse):
        return _playground(request, answer.context_data)
    if answer.url.startswith(reverse("coach_playground_sso_start")):
        # That sign-in is only for a browser. Signing in to the app is as good.
        return page(
            _("Coach playground"),
            notice(
                _("Coach playground"),
                said(request),
                act(request, _("Sign in with crush.lu")),
            ),
        )
    return follow(request, answer)


@screen("coach_playground_switch", "playground_back_to_coach")
def switch(request, data):
    before = request.session.get("_auth_user_id")
    answer = ask(request, data or {})
    if request.session.get("_auth_user_id") != before:
        return somebody_else()
    return went(request, answer)


def _playground(request, shown):
    member = shown["practice_user"]
    return page(
        _("Coach playground"),
        text("test.crush.lu", quiet=True),
        heading(_("Coach playground")),
        text(
            _(
                "Play the member side yourself. Nothing here reaches real members: this is the test server."
            )
        ),
        fold(
            _("How it works"),
            _in_order(
                _(
                    "Pick a starting scenario below. It creates your practice member, an ordinary member account that belongs to you."
                ),
                _(
                    'On your phone, open test.crush.lu, sign in as yourself, open this page and press "Switch to my practice member".'
                ),
                _(
                    "Keep this laptop as the coach. Play both sides, then start again whenever you like."
                ),
            ),
            is_open=not member,
        ),
        heading(_("Your practice member"), small=True),
        _practice_member(request, shown),
        *_scenarios(request, shown),
        heading(_("Practise a video verification"), small=True),
        *_video_verification(),
        heading(_("Practise Connect Week"), small=True),
        *_connect_week(request, shown),
        heading(_("Practise an event"), small=True),
        *_event(request, shown),
        heading(_("Practice inbox"), small=True),
        *_mails(request, shown),
        *_rehearsals(request, shown),
    )


def _in_order(*steps):
    return stages(*(stage(words) for words in steps))


def _practice_member(request, shown):
    member, preset = shown["practice_user"], shown["current_preset"]
    if not member:
        return text(
            _("You do not have a practice member yet. Pick a scenario to create one.")
        )
    status = shown["practice_status"]
    return panel(
        member.get_full_name(),
        text(member.email, quiet=True),
        preset and text(preset.label),
        preset and text(preset.description, quiet=True),
        text("\n".join(_where_they_stand(status))),
        buttons(
            tell(
                request,
                _("Switch to my practice member"),
                address("coach_playground_switch"),
            )
        ),
        text(
            _(
                'This device then becomes the member. Use "Back to coach" in the practice bar to return.'
            ),
            quiet=True,
        ),
    )


def _where_they_stand(status):
    def mark(is_done):
        return "✓" if is_done else "✗"

    if not status:
        return
    yield f"LuxID {mark(status['luxid'])}"
    verified = f"{_('Profile verified')} {mark(status['verified'])}"
    yield f"{verified} ({status['method']})" if status["verified"] else verified
    yield (
        _("Photo approved")
        if status["photo_public"]
        else _("New photo waiting for review")
    )
    how = {"video": _("video"), "event": _("event")}
    yield (
        f"{_('Human verification:')} "
        f"{how.get(status['human_verification'], _('none yet'))}"
    )
    if check := status["open_check"]:
        yield (
            _("Video request claimed by %(name)s")
            % {"name": check.coach.user.first_name}
            if check.coach
            else _("Video request waiting in the channel")
        )
    yield f"{_('Connect Week')} {mark(status['connect_week_open'])}"


def _scenarios(request, shown):
    is_again, presets = bool(shown["practice_user"]), shown["presets"]
    current = shown["current_preset"] or presets[0]
    yield form(
        [
            section_json(
                (
                    _("Start again with a scenario")
                    if is_again
                    else _("Choose a starting scenario")
                ),
                "",
                question_json(
                    "preset",
                    "choice",
                    "",
                    current.key,
                    isLarge=True,
                    options=[
                        {
                            "value": preset.key,
                            "label": str(preset.label),
                            "text": str(preset.description),
                        }
                        for preset in presets
                    ],
                ),
                question_json(
                    "gender",
                    "select",
                    _("Practice member gender"),
                    "F",
                    options=[
                        {"value": "F", "label": _("Woman")},
                        {"value": "M", "label": _("Man")},
                    ],
                ),
            )
        ],
        tell(
            request,
            _("Start again") if is_again else _("Create my practice member"),
            address("coach_playground_scenario"),
            "second" if is_again else None,
        ),
    )
    if is_again:
        yield text(
            _(
                "Starting again retires the current practice member: its requests and appointments are released and its phone session ends."
            ),
            quiet=True,
        )


def _video_verification():
    yield fold(
        _("How it works"),
        _in_order(
            _(
                'Phone (member): open your verification page and press "Request a video verification".'
            ),
            _("Laptop (coach): claim the request in the Verification Channel."),
            _(
                "Book the call 1 to 15 minutes ahead: the call buttons open 15 minutes before the start."
            ),
            _(
                "Start the video on the laptop and join it on the phone. Allow the camera and microphone on both."
            ),
            _(
                "Tick the checklist and record your decision. Ending the call alone approves nobody."
            ),
        ),
        text(
            _(
                "Other coaches' practice members are hidden in the channel unless you choose to show them, so nobody claims yours by accident."
            ),
            quiet=True,
        ),
    )
    yield buttons(
        to(
            _("Open the Verification Channel"),
            address("coach_verification_channel"),
            "second",
        )
    )


def _connect_week(request, shown):
    if not shown["cast"]:
        yield text(
            _(
                "The test members (the cast) are not set up on this server yet. Ask Tom to run seed_playground_cast."
            )
        )
        return
    if not shown["practice_user"]:
        yield text(
            _(
                'Create a practice member first. "Connect Week ready" is the quickest start.'
            )
        )
        return
    yield text(
        _("Test members never act on their own: pick one and tell them what to do.")
    )

    def do(button, action):
        path = address("coach_playground_connect")
        return tell(request, button, path, "second", action=action)

    yield form(
        [
            section_json(
                "",
                "",
                question_json(
                    "cast",
                    "select",
                    _("Test member"),
                    shown["cast"][0].playground_account.persona_key,
                    options=[_of_the_cast(member) for member in shown["cast"]],
                ),
            )
        ],
        do(_("Sends me a request"), "send"),
        do(_("Accepts my request"), "accept"),
        do(_("Declines my request"), "decline"),
        do(_("Replies in the chat"), "reply"),
        do(_("Lets the request expire"), "expire"),
    )
    yield tools(
        do(_("Next day"), "next_day"),
        do(_("Jump to review day"), "review"),
        do(_("Reset my Connect history"), "reset"),
    )
    yield text(
        _(
            '"Next day" and "Jump to review day" move your practice member\'s own Connect Week. Open Connect Week once on the phone first.'
        ),
        quiet=True,
    )


def _of_the_cast(member):
    key, name = member.playground_account.persona_key, member.first_name
    return {
        "value": key,
        "label": f"{name} ({_('no LuxID')})" if key == "sam" else name,
    }


def _event(request, shown):
    mixer = shown["practice_mixer"]
    if not mixer:
        return
    yield text(f"{mixer.title} · {local(mixer.date_time, 'j M H:i')}")
    if not shown["lobby_enabled"]:
        yield card(
            "",
            _(
                'The Event Lobby is switched off on this server, so the Lobby and its recap will not open. Ask Tom to switch on CRUSH_EVENT_LOBBY_ENABLED, then press "Fill the room" again.'
            ),
            "warning",
        )
    yield fold(
        _("How it works"),
        _in_order(
            _("Phone (member): open Events, find your practice mixer and register."),
            _("Laptop (coach): open the door page and scan the ticket on the phone."),
            _(
                "Fill the room with test members, then try the Event Lobby on the phone."
            ),
            _(
                "End the mixer to see the recap and My Crush. Sam has no LuxID, so choosing him leads to My Crush."
            ),
        ),
    )

    def do(button, action):
        return tell(request, button, address("coach_playground_mixer"), action=action)

    yield tools(
        to(_("Mixer page"), address("event_detail", mixer.pk)),
        to(_("Door page"), address("coach_event_checkin", mixer.pk)),
        do(_("Fill the room"), "fill"),
        do(_("End the mixer now"), "end"),
        do(_("Fresh mixer"), "fresh"),
    )


def _mails(request, shown):
    yield text(
        _(
            "Emails your practice member would have received. They are kept here and never sent."
        ),
        quiet=True,
    )
    for mail in shown["mails"]:
        when = local(mail.created_at, "j M H:i")
        yield fold(
            f"{mail.subject or _('(no subject)')} · {when}",
            text(mail.body_text),
            tools(*(to(url, _own_path(request, url) or url) for url in mail.links)),
        )
    if not shown["mails"]:
        yield text(_("No emails yet."))


def _rehearsals(request, shown):
    menu = crush_user_context(request)
    if shown["quiz_rehearsal_enabled"]:
        yield heading(_("Quiz Night rehearsal"), small=True)
        yield links(
            link(
                _("Open the quiz rehearsal"),
                address("quiz_rehearsal"),
                _(
                    "Practise hosting a quiz with test guests. Reset it any time from the host panel."
                ),
            )
        )
    is_on = menu["crush_cache_enabled"]
    if not shown["cache_rehearsal_enabled"] or (
        menu["is_ios_native_app"] and not is_on
    ):
        return
    yield heading(_("Crush Cache field-test"), small=True)
    if not is_on:
        yield text(
            _(
                "Crush Cache is switched off on this server. Ask Tom to switch on CRUSH_CACHE_ENABLED, then try again."
            )
        )
    yield links(
        link(
            _("Open Crush Cache field-test"),
            address("cache_rehearsal"),
            _(
                "Test GPS & QR scavenger hunts outdoors in Safari. Runs stay live all day and auto-reset overnight."
            ),
        )
    )
