"""The screens that the server describes for the member app
(``crush_lu/api_member_app_screens*.py``).

The rules are tested with the website's pages. This checks that the app says
the same as the page at the same address, in every language, and that its
buttons and forms do what the page's do.
"""

import html
import json
import os
import re
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from crush_lu.models import (
    ConfirmedEncounter,
    ConfirmedEncounterRemovalRequest,
    CrushConnectMembership,
    CrushConnectWaitlist,
    CrushProfile,
    EventConnection,
    PastEventDeckOptOut,
    SwipeCampaign,
)
from crush_lu.onboarding_connect import CONNECT_STEPS
from crush_lu.real_person_check_rules import CONTACT_PREFERENCES, CONTACT_WINDOWS
from crush_lu.services import coach_presentation
from crush_lu.services.crush_connect import propose_coach_pick
from crush_lu.services.real_person_check import claim_check, release_check
from crush_lu.tests.real_person_check_helpers import make_coach, make_member
from crush_lu.tests.test_connect_chat_flows import _make_open_chat
from crush_lu.tests.test_crush_connect import (
    _coach_for,
    _grant_consent,
    _make_user,
    _mark_attended,
    _set_gate_questions,
)
from crush_lu.tests.test_crush_connect_onboarding import (
    _gate_question_data,
    _valid_step_data,
)
from crush_lu.tests.test_event_lobby import _attend, _end_event, _make_event
from crush_lu.tests.test_member_app_api import APP_FIXTURES, _shape
from crush_lu.tests.test_member_app_booking import LANGUAGES, UA
from crush_lu.tests.test_member_app_matches import _person

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

SCREENS = "/api/app/v1/screens"
WIZARD = "/en/id/connect/onboarding/{}/"
PROFILE = "/en/id/connect/profile/"
MIX = "/en/crush-connect/catalogue/"
PICK = "/en/crush-connect/coach-pick/"
PAUSE = "/en/crush-connect/pause/"
TEASER = "/en/crush-connect/"
PAST = "/en/events/swipe-past/"
PEOPLE = "/en/crush-connect/people-ive-met/"


@pytest.fixture(autouse=True)
def app_on(settings):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    settings.CRUSH_CONNECT_LAUNCHED = False
    settings.CRUSH_EVENT_LOBBY_ENABLED = True


def _app(user, platform="android"):
    _grant_consent(user)
    client = Client(HTTP_USER_AGENT=UA[platform])
    client.force_login(user)
    return client


def _address(path):
    """Where the app finds the screen of a page. Buttons name it themselves."""
    if path.startswith("/api/"):
        return path
    return SCREENS + re.sub(r"^/en(?=/)", "", path)


def _get(app, path, language="en"):
    response = app.get(_address(path), headers={"Accept-Language": language})
    assert response.status_code == 200, response.content
    return response.json()


def _post(app, path, data=None):
    return app.post(_address(path), data or {}, content_type="application/json")


def _send(app, path, data=None):
    response = _post(app, path, data)
    assert response.status_code == 200, response.content
    return response.json()


def _blocks(blocks):
    for block in blocks:
        yield block
        yield from _blocks(block.get("blocks", []))
        if block["kind"] == "search":
            yield from _blocks(item["block"] for item in block["items"])
        for card in block.get("cards", []):
            yield from _blocks(card["blocks"])


def _kind(screen, kind):
    return [block for block in _blocks(screen["blocks"]) if block["kind"] == kind]


def _buttons(screen):
    """Every button of a screen by its text."""
    actions = {}
    for block in _blocks(screen["blocks"]):
        for action in block.get("actions", []) + [block.get("submit")]:
            if action:
                actions[action["button"]] = action
    return actions


def _tap(app, screen, button):
    action = _buttons(screen)[button]
    return _send(app, action["send"], action["data"])


READ = (
    *("title", "text", "label", "button", "help", "hint", "error", "name", "note"),
    *("skills", "bio", "badge", "only", "on", "off"),
    *("undo", "progress", "summary", "end", "add", "mark", "tooLarge", "held"),
)
LISTS = ("items", "languages", "columns", "cells")


def _words(value, key=None):
    """Every line a member reads."""
    if isinstance(value, dict):
        for name, item in value.items():
            if name in READ or not isinstance(item, str):
                yield from _words(item, name)
    elif isinstance(value, list):
        for item in value:
            yield from _words(item, key)
    elif isinstance(value, str) and (key in READ or key in LISTS):
        yield from filter(None, value.split("\n"))


def _plain(text):
    text = " ".join(html.unescape(text).split())
    # Without the tags, "(<a>the page</a>)." has spaces that nobody sees.
    return re.sub(r" (?=[.,)])|(?<=\() ", "", text)


def _assert_page_says(user, path, screen, language="en", platform="android", but=()):
    """``but``: what the page writes in another way."""
    client = Client(HTTP_USER_AGENT=UA[platform])
    client.force_login(user)
    response = client.get(
        path.replace("/en/", f"/{language}/", 1), headers={"Accept-Language": language}
    )
    assert response.status_code == 200, response.get("Location")
    source = response.content.decode()
    # As ``escapejs`` writes the texts of a script.
    source = re.sub(r"\\u([0-9A-F]{4})", lambda found: chr(int(found[1], 16)), source)
    source = _plain(source)
    page = _plain(re.sub(r"<[^>]+>", " ", source))
    words = [line for line in _words(screen["blocks"]) if _plain(line) not in but]
    assert words
    # "First · second", and one line below the other, are often two elements on the
    # page.
    missing = [
        part
        for line in words
        for part in (
            [_plain(line)]
            if _plain(line) in page or _plain(line) in source
            else map(_plain, re.split(r" · |\n", line))
        )
        if part not in page and part not in source
    ]
    assert missing == []


@pytest.fixture
def lea():
    user = _make_user(
        username="lea", gender="F", preferred_genders=["M"], premium=False
    )
    _grant_consent(user)
    _set_gate_questions(user)
    membership = user.crush_connect_membership
    membership.relationship_goal = "serious"
    membership.languages = ["en", "lu"]
    membership.save()
    return user


@pytest.fixture
def new():
    """May join Crush Connect and has not started."""
    user = _make_user(username="new", preferred_genders=["F"], onboarded=False)
    _grant_consent(user)
    _mark_attended(user)
    return user


# --------------------------------------------------------------------------
# The address of a screen
# --------------------------------------------------------------------------


def test_only_for_members_and_only_while_the_app_api_is_on(lea, settings):
    assert Client().get(_address(PROFILE)).status_code == 401
    assert _app(lea).get(_address(PROFILE)).status_code == 200
    settings.MEMBER_APP_API_ENABLED = False
    assert _app(lea).get(_address(PROFILE)).status_code == 404


@pytest.mark.parametrize("path", ["/nothing/here/", "/about/", "/en/about/"])
def test_a_page_without_a_screen(lea, path):
    response = _app(lea).get(SCREENS + path)
    assert (response.status_code, response.json()) == (404, {"code": "no_screen"})


@pytest.mark.parametrize(
    "old, new",
    [
        ("/profile/", "/en/dashboard/"),
        ("/en/profile/", "/en/dashboard/"),
        ("/en/matches/", "/en/dashboard/"),
        ("/en/profile-submitted/", "/en/id/verify/"),
        ("/en/crush-connect/verification/?from=x", "/en/id/verify/?from=x"),
        ("/en/crush-connect/today/", "/en/crush-connect/home/"),
        ("/en/crush-connect/spark/7/", "/en/crush-connect/home/"),
        ("/en/crush-connect/sparks/7/respond/", "/en/crush-connect/home/"),
        ("/en/sparks/", "/en/crush-connect/home/"),
        ("/en/sparks/7/", "/en/crush-connect/home/"),
        ("/en/events/7/spark/request/", "/en/crush-connect/"),
        ("/en/account/settings/", "/en/id/profile/?section=account"),
        ("/en/account/delete/", "/en/id/data/delete-profile/"),
        ("/accounts/email/", "/id/account/?sub=settings"),
        ("/en/women-1-year/go/", "/en/crush-connect/"),
    ],
)
def test_an_old_address_leads_to_the_new_one(lea, old, new):
    assert _get(_app(lea), old)["path"] == new
    page = Client()
    page.force_login(lea)
    assert page.get(old)["Location"] == new


def test_a_browser_form_is_refused(lea):
    response = _app(lea).post(_address(PAUSE), {"pause": "1"})
    assert response.status_code == 400
    lea.crush_connect_membership.refresh_from_db()
    assert not lea.crush_connect_membership.is_paused


def test_screens_are_never_cached(lea):
    assert "no-store" in _app(lea).get(_address(PROFILE))["Cache-Control"]


# --------------------------------------------------------------------------
# Joining Crush Connect
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
def test_each_step_says_what_the_page_says(new, language):
    app = _app(new)
    _at_step(new, 7)
    for step in range(1, 8):
        path = WIZARD.format(step)
        # The age range is a slider with two ends, the height a slider.
        but = {f"{cm} cm" for cm in range(120, 231)}
        screen = _get(app, path, language)
        select = [
            word
            for form in _kind(screen, "form")
            for section in form["sections"]
            for question in section["fields"]
            if question["name"] in ("height_cm", "work_field", "education_level")
            for word in (question["label"], question.get("hint"))
        ]
        if step == 6:  # The headings of the profile editor.
            but |= {
                section["title"] for section in _kind(screen, "form")[0]["sections"]
            }
            but |= {section["text"] for section in _kind(screen, "form")[0]["sections"]}
        if step == 7:
            sections = _kind(screen, "form")[0]["sections"]
            but |= {sections[0]["text"], sections[1]["title"]}
        _assert_page_says(new, path, screen, language, but=but | set(select))


def _at_step(user, step):
    CrushConnectMembership.objects.filter(user=user).update(onboarding_step=step)


def _answers(step):
    """What the app sends for the website's form."""
    data = {
        name: [str(item) for item in value] if isinstance(value, list) else value
        for name, value in _valid_step_data(step).items()
    }
    if step == 6:
        data["preferred_age"] = [
            int(data.pop("preferred_age_min")),
            int(data.pop("preferred_age_max")),
        ]
    return {name: True if value == "on" else value for name, value in data.items()}


def test_joining_step_by_step(new):
    app = _app(new)
    path = _get(app, "/en/id/connect/onboarding/")["path"]
    assert path == WIZARD.format(1)
    for step in range(1, 8):
        screen = _get(app, path)
        assert _kind(screen, "steps")[0]["step"] == step
        submit = _kind(screen, "form")[0]["submit"]
        answer = _send(app, submit["send"], _answers(step))
        if step < 7:
            assert (answer["path"], answer["message"]) == (
                WIZARD.format(step + 1),
                None,
            )
        path = answer["path"]

    assert path == "/en/crush-connect/week/"
    assert answer["message"].startswith("You are now visible in Crush Connect.")
    membership = CrushConnectMembership.objects.get(user=new)
    assert membership.is_onboarded
    assert (membership.preferred_age_min, membership.preferred_age_max) == (25, 40)
    assert membership.astro_enabled and membership.photo_share_consent
    assert membership.gate_questions.count() == 3
    # It is said once, by the app, not again on the website.
    assert "You are now visible" not in app.get(PROFILE).content.decode()


def test_a_step_with_mistakes_keeps_the_answers(new):
    app = _app(new)
    sent = {**_answers(2), "qualities": [], "lifestyle_energy": "mix"}
    _at_step(new, 2)
    form = _kind(_send(app, WIZARD.format(2), sent)["screen"], "form")[0]
    fields = {
        field["name"]: field
        for section in form["sections"]
        for field in section["fields"]
    }
    assert fields["qualities"]["error"]
    assert fields["lifestyle_energy"]["error"] is None
    assert fields["lifestyle_energy"]["value"] == "mix"
    assert len(fields["defects"]["value"]) == 2
    assert CrushConnectMembership.objects.get(user=new).onboarding_step == 2


def test_exactly_three_questions(new):
    app = _app(new)
    _at_step(new, 7)
    questions = _gate_question_data()
    first = next(iter(questions))
    form = _kind(
        _send(app, WIZARD.format(7), {**questions, first: ""})["screen"], "form"
    )[0]
    assert form["error"] == "Pick exactly 3 questions and answer each about yourself."
    assert form["sections"][0]["count"] == 3


def test_no_step_can_be_skipped(new):
    app = _app(new)
    assert _get(app, WIZARD.format(5)) == {"path": WIZARD.format(1), "message": None}
    answer = _send(app, WIZARD.format(5), _answers(5))
    assert answer["path"] == WIZARD.format(1)


def test_a_missing_photo_comes_first(new):
    CrushProfile.objects.filter(user=new).update(photo_1="")
    answer = _get(_app(new), WIZARD.format(1))
    assert "section=photos" in answer["path"]
    assert answer["message"] == "Please upload a profile photo to join Crush Connect."


# --------------------------------------------------------------------------
# The Connect profile
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_profile_says_what_the_page_says(lea, language):
    screen = _get(_app(lea), PROFILE, language)
    _assert_page_says(lea, PROFILE, screen, language)
    paths = [
        link["path"] for block in _kind(screen, "links") for link in block["items"]
    ]
    assert len(paths) == 7


@pytest.mark.parametrize("language", LANGUAGES)
def test_who_sees_a_section(lea, language):
    app = _app(lea)
    for key in [step.key for step in CONNECT_STEPS]:
        path = f"{PROFILE}?section={key}"
        screen = _get(app, path, language)
        # The questions carry the wizard's words; what is around them is the page's.
        around = {
            "blocks": [block for block in screen["blocks"] if block["kind"] == "text"]
        }
        _assert_page_says(lea, path, around, language)
        assert _kind(screen, "form")


def test_changing_a_section(lea):
    app = _app(lea)
    path = f"{PROFILE}?section=ideal_match"
    submit = _kind(_get(app, path), "form")[0]["submit"]
    answer = _send(app, submit["send"], _answers(6))
    assert (answer["message"], answer["back"]) == (
        "Your changes have been saved.",
        True,
    )
    membership = CrushConnectMembership.objects.get(user=lea)
    assert membership.preferred_genders == ["F"]
    assert membership.preferred_age_max == 40


def test_the_terms_are_not_asked_again(lea):
    form = _kind(_get(_app(lea), f"{PROFILE}?section=questions"), "form")[0]
    names = [field["name"] for field in form["sections"][1]["fields"]]
    assert names == ["photo_share_consent"]


def test_no_profile_before_joining(new):
    assert _get(_app(new), PROFILE)["path"] == "/en/id/connect/onboarding/"


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("platform", ["android", "ios"])
def test_the_pause_says_what_the_page_says(lea, language, platform):
    screen = _get(_app(lea, platform), PAUSE, language)
    _assert_page_says(lea, PAUSE, screen, language, platform)


def test_pausing_and_coming_back(lea):
    app = _app(lea)
    answer = _tap(app, _get(app, PAUSE), "Pause Crush Connect")
    assert answer["back"] and answer["message"].startswith("Crush Connect is paused.")
    assert _get(app, PAUSE)["path"] == "/en/crush-connect/home/"
    screen = _get(app, PROFILE)
    _assert_page_says(lea, PROFILE, screen)
    assert (
        _tap(app, screen, "Reactivate")["message"] == "Crush Connect is active again."
    )
    lea.crush_connect_membership.refresh_from_db()
    assert not lea.crush_connect_membership.is_paused


def test_a_coach_exclusion_cannot_be_lifted(lea):
    CrushConnectMembership.objects.filter(user=lea).update(excluded_by_coach=True)
    app = _app(lea)
    for path in (PAUSE, WIZARD.format(1), MIX):
        assert _get(app, path)["path"] in (TEASER, "/en/crush-connect/home/")


# --------------------------------------------------------------------------
# The Mix and the first look
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("platform", ["android", "ios"])
def test_the_mix_says_what_the_page_says(lea, language, platform):
    app = _app(lea, platform)
    screen = _get(app, MIX, language)
    _assert_page_says(lea, MIX, screen, language, platform)
    CrushProfile.objects.filter(user=lea).update(photo_1="")
    screen = _get(app, MIX, language)
    assert _kind(screen, "chips")[0]["tone"] == "warning"
    _assert_page_says(lea, MIX, screen, language, platform)


def test_the_waitlist_of_the_closed_beta(lea):
    app = _app(lea)
    screen = _get(app, MIX)
    _tap(app, screen, "Join the Waitlist")
    assert CrushConnectWaitlist.objects.filter(user=lea).exists()
    screen = _get(app, MIX)
    assert "Join the Waitlist" not in _buttons(screen)
    _assert_page_says(lea, MIX, screen)


def test_a_premium_member_finds_the_coach_in_the_mix():
    member = _make_user(username="prem", preferred_genders=["F"])
    screen = _get(_app(member), MIX)
    _assert_page_says(member, MIX, screen)
    assert PICK in str(screen)
    assert "Premium" not in str(_get(_app(member, "ios"), MIX))


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("platform", ["android", "ios"])
def test_the_first_look_says_what_the_page_says(language, platform):
    member = _person("jo")
    screen = _get(_app(member, platform), TEASER, language)
    _assert_page_says(member, TEASER, screen, language, platform)
    _get(_app(member, platform), TEASER, language)


def test_who_can_use_connect_is_sent_on(lea, new):
    assert _get(_app(new), TEASER)["path"] == "/en/id/connect/onboarding/"
    assert _get(_app(lea), TEASER)["path"] == MIX


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("slug", ["coach-pick", "read-the-photo", "in-the-mix"])
def test_the_explainers_say_what_the_pages_say(lea, language, slug):
    path = f"/en/crush-connect/experiences/{slug}/"
    _assert_page_says(lea, path, _get(_app(lea), path, language), language)


def test_no_coachs_pick_in_the_iphone_app(lea):
    app = _app(lea, "ios")
    assert _get(app, "/en/crush-connect/experiences/coach-pick/")["path"] == TEASER
    assert _get(app, PICK)["path"] == "/en/crush-connect/home/"
    screen = _get(app, "/en/crush-connect/experiences/in-the-mix/")
    assert "coach-pick" not in str(screen)


# --------------------------------------------------------------------------
# Coach's Pick
# --------------------------------------------------------------------------


@pytest.fixture
def picked():
    """A Premium member with a pick to answer."""
    user = _make_user(username="prem", preferred_genders=["F"])
    _grant_consent(user)
    candidate = _make_user(
        username="anna", gender="F", preferred_genders=["M"], premium=False
    )
    _set_gate_questions(candidate)
    membership = candidate.crush_connect_membership
    membership.relationship_goal = "open"
    membership.lifestyle_energy = "mix"
    membership.save()
    pick = propose_coach_pick(_coach_for(user), user, candidate)
    type(pick).objects.filter(pk=pick.pk).update(note="You both love hiking.")
    return user, pick


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_pick_says_what_the_page_says(picked, language):
    user, pick = picked
    app = _app(user)
    for _state in ("proposed", "accepted"):
        screen = _get(app, PICK, language)
        # The page has no label before the goal and the lifestyle.
        but = [
            row["label"] for block in _kind(screen, "member") for row in block["rows"]
        ]
        _assert_page_says(user, PICK, screen, language, but=but)
        assert "anna@example.com" not in str(screen)
        if _buttons(screen):
            action = next(iter(_buttons(screen).values()))
            _send(app, PICK, action["data"])
    pick.refresh_from_db()
    assert pick.status == "accepted"


def test_declining_a_pick(picked):
    user, pick = picked
    app = _app(user)
    answer = _tap(app, _get(app, PICK), "Not for me")
    assert answer["message"].startswith("No problem")
    pick.refresh_from_db()
    assert pick.status == "declined"
    screen = _get(app, PICK)
    _assert_page_says(user, PICK, screen)
    assert _kind(screen, "notice")


def test_nobody_answers_the_pick_of_another(picked, lea):
    user, pick = picked
    other = _make_user(username="other", preferred_genders=["F"])
    data = {"pick": pick.pk, "accept": True}
    assert _post(_app(other), PICK, data).status_code == 404
    assert _post(_app(user), PICK, {"pick": "x"}).status_code == 400
    assert _send(_app(lea), PICK, data)["path"] == MIX  # no Premium
    pick.refresh_from_db()
    assert pick.status == "proposed"


# --------------------------------------------------------------------------
# A coach calls: how to reach the member, and matches shown live
# --------------------------------------------------------------------------


@pytest.fixture
def check(settings):
    """A coach wants to see this member on video."""
    settings.CONNECT_REAL_PERSON_CHECK_ENABLED = True
    settings.CONNECT_REAL_PERSON_CONTACT_REQUEST_ENABLED = True
    user = make_member("rob")
    CrushProfile.objects.filter(user=user).update(
        phone_number="+352621123456", phone_verified=True
    )
    coach = make_coach("cora")
    _grant_consent(coach.user)
    return claim_check(coach, user.crushprofile.pk)


def _contact(check):
    return f"/en/crush-connect/real-person-check/{check.pk}/contact/"


REACH_ME = {"preference": CONTACT_PREFERENCES[0], "windows": [CONTACT_WINDOWS[2]]}


@pytest.mark.parametrize("language", LANGUAGES)
def test_how_to_reach_me_says_what_the_page_says(check, language):
    user, path = check.profile.user, _contact(check)
    app = _app(user)
    _assert_page_says(user, path, _get(app, path, language), language)
    _send(app, path, REACH_ME)
    _assert_page_says(user, path, _get(app, path, language), language)


def test_telling_the_coach_how_to_reach_me(check):
    app = _app(check.profile.user)
    submit = _kind(_get(app, _contact(check)), "form")[0]["submit"]
    screen = _send(app, submit["send"], {**REACH_ME, "preference": ""})["screen"]
    preference, windows = _kind(screen, "form")[0]["sections"][0]["fields"]
    assert preference["error"] == "Choose how you would like to be contacted first."
    assert windows["value"] == REACH_ME["windows"]
    assert _send(app, submit["send"], REACH_ME)["message"] == "Saved"
    check.refresh_from_db()
    assert check.contact_preference == REACH_ME["preference"]
    assert check.contact_availability == REACH_ME["windows"]


def test_a_call_that_is_over(check, lea):
    release_check(check.coach, check.pk)
    screen = _get(_app(check.profile.user), _contact(check))
    [notice] = _kind(screen, "notice")
    assert notice["title"] == "This video call is not open right now"
    assert _app(lea).get(_address(_contact(check))).status_code == 404


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("platform", ["android", "ios"])
def test_matches_shown_live(lea, language, platform):
    live = "/en/id/live/"
    member = _make_user(username="mo", preferred_genders=["F"], premium=False)
    app = _app(member, platform)

    def says():
        screen = _get(app, live, language)
        _assert_page_says(member, live, screen, language, platform)
        return screen

    assert _kind(says(), "notice")  # nothing live
    presentation = coach_presentation.prepare(make_coach("cora"), member, [lea.pk])
    coach_presentation.go_live(presentation)
    submit = _kind(says(), "form")[0]["submit"]
    wrong = _post(app, submit["send"], {"code": "x"})
    assert (wrong.status_code, wrong.json()["code"]) == (409, "wrong_code")
    assert "Lea" not in str(_get(app, live))
    _send(app, submit["send"], {"code": presentation.code})
    screen = says()
    assert _kind(screen, "member")[0]["member"]["name"] == "Lea"
    assert screen["refresh"] == 3


# --------------------------------------------------------------------------
# People I've Met
# --------------------------------------------------------------------------


@pytest.fixture
def marc(lea):
    """Lea has met him."""
    user = _make_user(
        username="marc", gender="M", preferred_genders=["F"], premium=False
    )
    _grant_consent(user)
    membership = user.crush_connect_membership
    membership.relationship_goal = "open"
    membership.languages = ["fr"]
    membership.save()
    low, high = ConfirmedEncounter.canonical_pair(lea, user)
    ConfirmedEncounter.objects.create(user_low=low, user_high=high, status="active")
    return user


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_people_met_say_what_the_pages_say(lea, marc, language):
    app = _app(lea)
    listed = _get(app, PEOPLE, language)
    [row] = _kind(listed, "people")[0]["items"]
    assert row["member"]["name"] == "Marc"
    assert row["member"]["photos"][0]["url"].startswith("http://testserver/")
    path = row["path"].replace(f"/{language}/", "/en/", 1)
    _assert_page_says(lea, path, _get(app, path, language), language)


def test_nobody_met_yet(lea):
    screen = _get(_app(lea), PEOPLE)
    _assert_page_says(lea, PEOPLE, screen)


def test_only_someone_met_can_be_opened(lea, new):
    path = f"{PEOPLE}{new.pk}/"
    response = _app(lea).get(_address(path))
    assert (response.status_code, response.json()) == (404, {"code": "not_found"})


def test_hiding_someone(lea, marc):
    app = _app(lea)
    path = f"{PEOPLE}{marc.pk}/"
    submit = _kind(_get(app, path), "form")[0]["submit"]
    refused = _post(app, submit["send"], {"reason": "", "details": ""})
    assert refused.status_code == 409
    assert refused.json()["message"] == "Please select a valid reason."
    reason = ConfirmedEncounterRemovalRequest.REASON_CHOICES[0][0]
    answer = _send(app, submit["send"], {"reason": reason, "details": "Private."})
    assert answer["back"]
    assert ConfirmedEncounterRemovalRequest.objects.get().details == "Private."
    assert not _kind(_get(app, PEOPLE), "people")


# --------------------------------------------------------------------------
# Past events, once more
# --------------------------------------------------------------------------


@pytest.fixture
def campaign():
    now = timezone.now()
    return SwipeCampaign.objects.create(
        name="Winter",
        starts_at=now - timedelta(days=1),
        ends_at=now + timedelta(days=5),
        is_active=True,
    )


@pytest.fixture
def jo():
    """Was at an event with somebody to answer."""
    user = _person("jo", "F")
    past = _end_event(_make_event(), hours_ago=24 * 30)
    for guest in (user, _person("tim")):
        _attend(guest, past)
    return user


@pytest.mark.parametrize("language", LANGUAGES)
def test_past_events_say_what_the_page_says(jo, language, request):
    app = _app(jo)
    _assert_page_says(jo, PAST, _get(app, PAST, language), language)  # closed
    request.getfixturevalue("campaign")
    screen = _get(app, PAST, language)
    [deck] = _kind(screen, "card")
    assert deck["actions"][0]["path"].endswith("/attendees/")
    _assert_page_says(jo, PAST, screen, language)
    CrushProfile.objects.filter(user=jo).update(on_break_at=timezone.now())
    _assert_page_says(jo, PAST, _get(app, PAST, language), language)
    CrushProfile.objects.filter(user=jo).update(on_break_at=None)
    PastEventDeckOptOut.objects.create(user=jo)
    _assert_page_says(jo, PAST, _get(app, PAST, language), language)


def test_hiding_from_past_events(jo, campaign):
    app = _app(jo)
    answer = _tap(app, _get(app, PAST), "Hide me from past-event decks")
    assert answer["message"].startswith("Done.")
    assert PastEventDeckOptOut.objects.filter(user=jo).exists()
    _tap(app, _get(app, PAST), "Show me again")
    assert not PastEventDeckOptOut.objects.exists()


# --------------------------------------------------------------------------
# A match that a coach still arranges
# --------------------------------------------------------------------------


@pytest.fixture
def tim():
    return _person("tim")


@pytest.fixture
def ana():
    user = _person("ana", "F")
    CrushProfile.objects.filter(user=user).update(phone_number="+352621000009")
    return user


@pytest.fixture
def arranged(ana, tim):
    return EventConnection.objects.create(
        requester=tim,
        recipient=ana,
        event=_end_event(_make_event()),
        requester_note="We talked about sailing.",
        status="accepted",
    )


def _connection(found):
    return f"/en/connections/{found.pk}/"


def _set(found, **fields):
    EventConnection.objects.filter(pk=found.pk).update(**fields)
    found.refresh_from_db()


@pytest.mark.parametrize("language", LANGUAGES)
def test_an_arranged_match_says_what_the_page_says(ana, tim, arranged, language):
    for user in (ana, tim):
        for status in ("pending", "accepted", "coach_reviewing", "coach_approved"):
            _set(arranged, status=status)
            screen = _get(_app(user), _connection(arranged), language)
            [who] = _kind(screen, "member")
            assert who["member"]["photos"] == []
            # The page writes "Consented" in English only.
            but = [
                line
                for block in _kind(screen, "stages")
                for line in block["items"][3]["text"].split("\n")
            ]
            _assert_page_says(user, _connection(arranged), screen, language, but=but)


def test_nothing_private_before_both_agree(ana, tim, arranged):
    _set(
        arranged,
        status="coach_approved",
        requester_consents_to_share=True,
        requester_shares_email=True,
        requester_shares_phone=True,
    )
    app = _app(ana)
    chat = app.get(f"/api/app/v1/matches/{arranged.pk}/?chat=1")
    assert chat.status_code == 200, chat.content
    assert chat.json()["contact"] is None
    assert chat.json()["partner"]["photos"] == []
    for answer in (chat.json(), _get(app, _connection(arranged))):
        assert tim.email not in str(answer)


def test_consent_shares_only_what_was_ticked(ana, tim, arranged):
    _set(arranged, status="coach_approved", requester_consents_to_share=True)
    app = _app(ana)
    screen = _get(app, _connection(arranged))
    submit = _kind(screen, "form")[0]["submit"]
    sent = {**submit["data"], "agree": False, "share_email": True}
    assert _post(app, submit["send"], sent).status_code == 409
    answer = _send(app, submit["send"], {**sent, "agree": True})
    assert answer["path"] == _connection(arranged)
    arranged.refresh_from_db()
    assert arranged.status == "shared"
    assert arranged.recipient_shares_email and not arranged.recipient_shares_phone


def test_the_first_consent_waits_for_the_other(ana, tim, arranged):
    _set(arranged, status="coach_approved")
    app = _app(tim)
    submit = _kind(_get(app, _connection(arranged)), "form")[0]["submit"]
    answer = _send(app, submit["send"], {**submit["data"], "agree": True})
    assert (answer["message"], answer["path"]) == (
        "Your consent has been recorded.",
        None,
    )
    screen = _get(app, _connection(arranged))
    assert not _kind(screen, "form")
    assert "Waiting for" in str(_kind(screen, "card"))


def test_not_now_closes_it_quietly(ana, arranged):
    _set(arranged, status="coach_approved")
    app = _app(ana)
    answer = _tap(app, _get(app, _connection(arranged)), "Not now")
    assert answer["message"].startswith("No problem")
    arranged.refresh_from_db()
    assert arranged.status == "declined"


def test_the_two_can_write_while_the_coach_arranges(ana, arranged):
    app = _app(ana)
    here = f"/api/app/v1/matches/{arranged.pk}/"
    # The app learns first where the match stands.
    refused = app.get(here)
    assert (refused.status_code, refused.json()["path"]) == (409, _connection(arranged))
    [chat] = _kind(_get(app, _connection(arranged)), "links")[0]["items"]
    assert chat["path"] == f"{_connection(arranged)}messages/"
    sent = {"text": "Hi!", "submissionId": "5e0f7e0e-0b0a-4f0c-8f5c-0a4d9f6f2b11"}
    response = app.post(f"{here}send/", sent, content_type="application/json")
    assert response.status_code == 200, response.content
    assert arranged.messages.get().message == "Hi!"
    _set(arranged, status="pending")
    assert app.get(f"{here}?chat=1").status_code == 409
    assert not _kind(_get(app, _connection(arranged)), "links")


@pytest.mark.parametrize("status", ["pending", "coach_reviewing", "declined"])
def test_a_private_crush_shows_no_difference(ana, tim, arranged, status):
    _set(arranged, flow=EventConnection.FLOW_CRUSH, status="pending")
    first = _get(_app(tim), _connection(arranged))
    _assert_page_says(tim, _connection(arranged), first)
    _set(arranged, status=status)
    assert _get(_app(tim), _connection(arranged)) == first
    # She must not learn that it exists.
    assert _app(ana).get(_address(_connection(arranged))).status_code == 404
    chat = _app(ana).get(f"/api/app/v1/matches/{arranged.pk}/?chat=1")
    assert chat.status_code == 404


def test_a_match_that_moved_on(ana, arranged):
    app = _app(ana)
    _set(arranged, status="shared")
    assert _get(app, _connection(arranged))["path"] == _connection(arranged)
    answer = _send(app, _connection(arranged), {"consent": False})
    assert answer["path"] == _connection(arranged)
    arranged.refresh_from_db()
    assert arranged.status == "shared"


def test_a_pair_with_a_connect_chat_goes_there(lea, marc):
    found = EventConnection.objects.create(
        requester=marc,
        recipient=lea,
        event=_end_event(_make_event()),
        flow=EventConnection.FLOW_SWIPE,
        status="shared",
    )
    chat = _make_open_chat(marc, lea)[2]
    type(chat).objects.filter(pk=chat.pk).update(event_connection=found, request=None)
    answer = _get(_app(lea), _connection(found))
    assert answer["path"] == f"/en/crush-connect/week/chats/{chat.pk}/"


# --------------------------------------------------------------------------
# What the app's own tests run on
# --------------------------------------------------------------------------


def test_the_screens_the_app_is_tested_with_look_like_real_ones(
    lea, new, marc, ana, tim, arranged, picked
):
    """If this fails, the screens changed: old versions of the app still read
    the old ones, so add fields rather than rename them.
    ``WRITE_APP_FIXTURES=1`` rewrites the file."""
    screens = {}

    def keep(name, user, path, *sent):
        """What the app gets for the page, and for each answer it sends."""
        app = _app(user)
        screens[name] = {
            "path": path,
            "screen": _get(app, path),
            "answers": [_post(app, path, data).json() for data in sent],
        }

    keep("firstLook", _person("jo"), TEASER)
    _at_step(new, 2)
    keep("step", new, WIZARD.format(2), {**_answers(2), "qualities": []}, _answers(2))
    _at_step(new, 7)
    keep("questions", new, WIZARD.format(7))
    keep("profile", lea, PROFILE)
    keep("mix", lea, MIX)
    keep("explainer", lea, "/en/crush-connect/experiences/in-the-mix/")
    keep("pick", picked[0], PICK)
    keep("people", lea, PEOPLE)
    reason = ConfirmedEncounterRemovalRequest.REASON_CHOICES[0][0]
    keep("person", lea, f"{PEOPLE}{marc.pk}/", {"reason": reason, "details": ""})

    live = "/en/id/live/"
    called = _make_user(username="mo", preferred_genders=["F"], premium=False)
    presentation = coach_presentation.prepare(make_coach("cora"), called, [lea.pk])
    coach_presentation.go_live(presentation)
    keep("liveCode", called, live, {"code": "x"}, {"code": presentation.code})
    keep("live", called, live)

    _set(arranged, status="coach_approved", requester_consents_to_share=True)
    chat = _app(ana).get(f"/api/app/v1/matches/{arranged.pk}/?chat=1").json()
    agree = {"consent": True, "agree": True}
    keep("match", ana, _connection(arranged), {**agree, "agree": False}, agree)
    screens["match"]["chat"] = chat

    file = APP_FIXTURES / "screens.json"
    if os.getenv("WRITE_APP_FIXTURES"):
        file.write_text(json.dumps(screens, indent=1, ensure_ascii=False) + "\n")
    assert _shape(json.loads(file.read_text())) == _shape(screens)
