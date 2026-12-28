"""One member as their coach sees them in the member app
(``crush_lu/api_member_app_screens_coach_member.py``)."""

import json
import os
from datetime import timedelta

import pytest
from django.core.cache import cache
from django.utils import timezone

from crush_lu.models import (
    CallAttempt,
    CoachPresentation,
    CoachSession,
    CrushProfile,
    EventConnection,
    EventRegistration,
    ProfilePhotoReviewState,
    ProfileSubmission,
    VerificationCallInvite,
)
from crush_lu.models.crush_spark import CrushSpark
from crush_lu.services import coach_presentation
from crush_lu.services.verification_claim import claim_member
from crush_lu.tests.test_member_app_api import APP_FIXTURES, _shape
from crush_lu.tests.test_member_app_booking import LANGUAGES
from crush_lu.tests.test_member_app_screens import (
    _app,
    _assert_page_says,
    _buttons,
    _get,
    _kind,
    _post,
    _send,
    _tap,
    _words,
)
from crush_lu.tests.test_member_app_screens_coach import coach_page, make_team

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]


@pytest.fixture(autouse=True)
def app_on(settings):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True


@pytest.fixture
def team():
    """Two coaches and Mia, whom nobody looks after yet."""
    team = make_team()
    team.mia = team._profile(
        "mia@example.com",
        name="Mia",
        phone_verified=True,
        phone_number="+352691777001",
        date_of_birth=timezone.localdate() - timedelta(days=30 * 366),
        photo_2="users/1/photos/b.jpg",
        event_languages=["en", "lu"],
        preferred_genders=["F", "NB"],
        preferred_age_min=25,
        preferred_age_max=40,
        event_vibe="social_butterfly",
        bio="I like long walks.",
        interests="Hiking, Chess",
    )
    return team


@pytest.fixture
def mine(team):
    """Mia is in the hands of the coach."""
    claim_member(team.coach, team.mia)
    team.review = ProfileSubmission.objects.get(profile=team.mia)
    return team


def _approve_photos(team):
    for field in ("photo_1", "photo_2"):
        ProfilePhotoReviewState.objects.update_or_create(
            profile=team.mia,
            photo_field=field,
            defaults={
                "photo_key": getattr(team.mia, field).name,
                "status": "approved",
                "reviewed_by": team.coach,
            },
        )


def _workspace(team, query=""):
    return f"/en/coach/verify/{team.mia.pk}/{query}"


def _overview(team):
    return f"/en/coach/member/{team.mia.user_id}/"


def _call(team, query=""):
    return f"/en/coach/call/{team.mia.pk}/{query}"


def _text(screen):
    return " ".join(_words(screen["blocks"]))


def _start(days=2):
    start = timezone.localtime() + timedelta(days=days)
    return start.replace(hour=18, minute=0, second=0, microsecond=0)


# --------------------------------------------------------------------------
# The verification workspace
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("part", ["photos", "schedule", "outcome-box"])
def test_a_member_whom_nobody_has(team, part, language):
    coach_page(team, _workspace(team, f"?part={part}"), language)


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize(
    "query",
    [
        "?part=photos",
        "?part=schedule",
        "?part=outcome-box&outcome=log",
        "?part=outcome-box&outcome=revision",
        "?part=outcome-box&outcome=reject",
    ],
)
def test_a_member_of_the_coach(mine, query, language):
    coach_page(mine, _workspace(mine, query), language)


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("part", ["photos", "schedule", "outcome-box"])
def test_a_member_whose_photos_are_approved(mine, part, language):
    _approve_photos(mine)
    CallAttempt.objects.create(
        submission=mine.review,
        coach=mine.coach,
        result="failed",
        failure_reason="no_answer",
        notes="Tried twice",
    )
    coach_page(mine, _workspace(mine, f"?part={part}"), language)


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("part", ["schedule", "outcome-box"])
def test_a_member_of_another_coach(team, part, language):
    claim_member(team.other_coach, team.mia)
    coach_page(team, _workspace(team, f"?part={part}"), language)


def test_take_a_member(team):
    app = _app(team.coach_user)
    answer = _tap(app, _get(app, _workspace(team)), "Take & review")
    assert answer["message"] == "Mia is now in your hands."
    assert answer["path"] == _workspace(team)
    assert "In your hands" in _text(_get(app, answer["path"]))


def _decide(app, screen, **answers):
    form = _kind(screen, "form")[0]
    return _send(app, form["submit"]["send"], {**form["submit"]["data"], **answers})


def test_decide_on_the_photos(mine):
    app = _app(mine.coach_user)
    screen = _get(app, _workspace(mine))
    questions = [
        question
        for section in _kind(screen, "form")[0]["sections"]
        for question in section["fields"]
    ]
    assert [question["name"] for question in questions] == [
        *("photo_1_decision", "photo_1_reason"),
        *("photo_2_decision", "photo_2_reason"),
    ]
    assert questions[1]["shownWith"] == "photo_1_decision"

    # One of them is still open.
    answer = _decide(app, screen, photo_1_decision="approved", photo_2_decision="")
    assert "Choose a decision for each photo" in answer["message"]

    answer = _decide(
        app,
        screen,
        photo_1_decision="approved",
        photo_2_decision="needs_revision",
        photo_2_reason="blurry_photo",
    )
    assert answer["message"] == "Photo review saved."
    assert answer["path"] == _workspace(mine, "?part=schedule")
    mine.mia.refresh_from_db()
    assert mine.mia.get_photo_field_review_status("photo_1") == "approved"
    assert mine.mia.get_photo_field_review_status("photo_2") == "needs_revision"


def test_choose_another_main_photo(mine):
    _approve_photos(mine)
    app = _app(mine.coach_user)
    screen = _get(app, _workspace(mine, "?part=photos"))
    button = next(name for name in _buttons(screen) if name.endswith("Make main photo"))
    answer = _tap(app, screen, button)
    assert answer["path"] == _workspace(mine)
    mine.mia.refresh_from_db()
    assert mine.mia.photo_1.name == "users/1/photos/b.jpg"


def test_propose_times_for_the_call(mine):
    _approve_photos(mine)
    app = _app(mine.coach_user)
    schedule = _workspace(mine, "?part=schedule")
    send = _buttons(_get(app, schedule))["Send invitation"]
    times = {"start_1": f"{_start():%Y-%m-%dT%H:%M}", "start_2": "", "start_3": ""}

    # Too close to the first.
    second = _start() + timedelta(minutes=5)
    wrong = {**times, "start_2": f"{second:%Y-%m-%dT%H:%M}"}
    answer = _send(app, send["send"], {**send["data"], **wrong})
    assert answer["path"] == _workspace(mine, "?part=appointment")
    screen = _get(app, answer["path"])
    assert _kind(screen, "form")[0]["sections"][0]["fields"][1]["value"] == (
        wrong["start_2"]
    )

    answer = _send(app, send["send"], {**send["data"], **times})
    assert answer["message"] == "Invitation posted on the member’s dashboard."
    screen = coach_page(mine, answer["path"])
    assert "Waiting for a reply" in _text(screen)
    invite = VerificationCallInvite.objects.get(submission=mine.review)
    assert invite.starts == [_start()]

    answer = _tap(app, screen, "Withdraw invitation")
    assert answer["message"] == "Verification call cancelled"


def test_the_coach_logs_a_call(mine):
    app = _app(mine.coach_user)
    screen = _get(app, _workspace(mine, "?part=outcome-box&outcome=log"))
    button = _kind(screen, "form")[0]["actions"][0]
    assert button["button"] == "No answer"
    _send(app, button["send"], {**button["data"], "call_notes": "Left a voicemail"})
    call = CallAttempt.objects.get()
    assert (call.result, call.notes) == ("failed", "Left a voicemail")


def test_verify_a_member(mine, django_capture_on_commit_callbacks):
    _approve_photos(mine)
    CrushProfile.objects.filter(pk=mine.mia.pk).update(
        photo_review_status="approved", photo_review_key=mine.mia.photo_1.name
    )
    app = _app(mine.coach_user)
    screen = coach_page(mine, _workspace(mine, "?part=outcome-box&outcome=verify"))
    verify = _buttons(screen)["Verify member"]
    assert verify["question"]["text"] == "I checked this member's identity and photo"

    answer = _send(app, verify["send"], {**verify["data"], "how": "", "reason": ""})
    assert answer["message"] == "How did you verify them?"
    assert answer["path"] == _workspace(mine, "?part=outcome-box")

    answer = _send(app, verify["send"], {**verify["data"], "how": "call"})
    assert answer["message"] == "Mia is now verified."
    assert answer["path"] == "/en/coach/verify/"
    mine.mia.refresh_from_db()
    assert mine.mia.verification_status == "verified"
    assert mine.mia.verification_method == "coach_call"


def test_ask_for_changes_or_reject(mine):
    app = _app(mine.coach_user)
    changes = "?part=outcome-box&outcome=revision"
    screen = _get(app, _workspace(mine, changes))
    question = _kind(screen, "form")[0]["sections"][0]["fields"][0]
    assert question["options"][0]["label"] == "+ Add a clear photo"
    answer = _decide(app, screen, feedback_to_user=question["options"][0]["value"])
    assert answer["message"] == "Revision requested and member notified."

    screen = coach_page(mine, _workspace(mine))
    assert "Resubmission — revision round 1" in _text(screen)

    screen = _get(app, _workspace(mine, "?part=outcome-box&outcome=reject"))
    assert _buttons(screen)["Reject profile"]["question"]
    _decide(app, screen, reject_reason="underage", feedback_to_user="")
    mine.mia.refresh_from_db()
    assert mine.mia.verification_status == "rejected"


# --------------------------------------------------------------------------
# Who they could meet
# --------------------------------------------------------------------------


@pytest.fixture
def candidates(mine, monkeypatch):
    """Who fits is not the matter here."""
    people = [mine._member(name, date_of_birth=mine.mia.date_of_birth) for name in "XY"]
    users = [profile.user for profile in people]
    monkeypatch.setattr(coach_presentation, "presentation_pool", lambda *_, **__: users)
    monkeypatch.setattr(
        coach_presentation, "rank_pool", lambda _member, pool: [(u, 0.5) for u in pool]
    )
    monkeypatch.setattr(
        coach_presentation, "candidate_cards", lambda presentation: users
    )
    return users


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("address", [_workspace, _call])
def test_choose_who_to_present(mine, candidates, address, language):
    coach_page(mine, address(mine), language)


@pytest.mark.parametrize("address", [_workspace, _call])
def test_present_people_during_the_call(mine, candidates, address):
    app = _app(mine.coach_user)
    prepare = _buttons(_get(app, address(mine)))["Prepare these (up to 3)"]
    answer = _send(app, prepare["send"], {**prepare["data"], "candidates": []})
    assert answer["message"] == "Pick at least one person to present."
    picked = [str(user.pk) for user in candidates]
    answer = _send(app, prepare["send"], {**prepare["data"], "candidates": picked})
    assert answer["path"].startswith(address(mine))

    screen = coach_page(mine, address(mine))
    assert "refresh" not in screen or not screen["refresh"]
    _tap(app, screen, "Go live")
    # The page asks for this line later.
    screen = coach_page(mine, address(mine), but=["Waiting for them to join"])
    live = CoachPresentation.objects.get()
    assert f"Code to read out: {live.code}" in _text(screen)
    assert screen["refresh"] == 5
    assert "1 / 2" in _text(screen)
    _tap(app, screen, "Next →")
    assert "2 / 2" in _text(_get(app, address(mine)))
    CoachPresentation.objects.update(joined_at=timezone.now())
    screen = coach_page(mine, address(mine), but=["● Live on their phone"])
    assert screen["refresh"] is None
    _tap(app, screen, "End presentation")
    assert CoachPresentation.objects.get().status == "ended"


# --------------------------------------------------------------------------
# The page for the call
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_call_page(team, language):
    coach_page(team, _call(team), language)
    claim_member(team.coach, team.mia)
    coach_page(team, _call(team), language)
    _approve_photos(team)
    coach_page(team, _call(team), language)


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_call_page_of_another_coach(team, language):
    claim_member(team.other_coach, team.mia)
    coach_page(team, _call(team), language)


def test_take_and_call_a_member(team):
    app = _app(team.coach_user)
    answer = _tap(app, _get(app, _call(team)), "Take this member")
    assert answer["path"] == _call(team)
    screen = _get(app, _call(team))
    buttons = _buttons(screen)
    assert buttons["Call"]["path"] == "tel:+352691777001"
    assert buttons["SMS template"]["path"].startswith("sms:+352691777001?body=")
    _tap(app, screen, "I sent an SMS")
    assert CallAttempt.objects.get().result == "sms_sent"


# --------------------------------------------------------------------------
# Everything about a member
# --------------------------------------------------------------------------


@pytest.fixture
def known(mine):
    """Mia has been here for a while."""
    now = timezone.now()
    mia = mine.mia.user
    other = mine._member("Fred").user
    EventRegistration.objects.create(
        event=mine.event,
        user=mia,
        status="attended",
        checked_in_at=now,
        payment_confirmed=True,
        payment_date=now,
        dietary_restrictions="No nuts",
        bringing_guest=True,
        guest_name="Paul",
    )
    EventConnection.objects.create(
        requester=mia, recipient=other, event=mine.event, status="accepted"
    )
    EventConnection.objects.create(
        requester=other, recipient=mia, event=mine.event, status="pending"
    )
    CrushSpark.objects.create(
        event=mine.event,
        sender=mia,
        sender_description="The one with the red scarf",
        status="requested",
    )
    CoachSession.objects.create(
        coach=mine.coach,
        user=mia,
        session_type="onboarding",
        notes="Very friendly",
        scheduled_at=now,
    )
    CallAttempt.objects.create(
        profile=mine.mia, coach=mine.coach, result="success", notes="Nice talk"
    )
    ProfileSubmission.objects.filter(pk=mine.review.pk).update(
        coach_notes="Call after 18:00",
        feedback_to_user="A clearer photo, please",
        review_call_date=now,
        review_call_checklist={"language": True, "residence": False},
    )
    ProfileSubmission.objects.create(
        profile=mine.mia, coach=mine.other_coach, status="rejected", reviewed_at=now
    )
    ProfileSubmission.objects.filter(status="rejected").update(
        submitted_at=now - timedelta(days=30)
    )
    return mine


# The page shows these as icons or without a label.
LABELS = {
    "en": ("Age & Gender", "Location", "Phone", "Email", "Signup", "View"),
    "de": ("Alter und Geschlecht", "Telefon", "Standort", "E-Mail-Adresse", "Ansehen"),
    "fr": ("Âge et genre", "Téléphone", "Localisation", "Courriel", "Voir"),
}


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_overview(known, language):
    coach_page(known, _overview(known), language, but=LABELS[language])


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_overview_of_a_verified_member(team, language):
    fred = team._member("Fred")
    path = f"/en/coach/member/{fred.user_id}/"
    coach_page(team, path, language, but=LABELS[language])


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_overview_without_a_profile(team, language):
    guest = team._user("guest@example.com", first_name="Gus", last_name="Guest")
    coach_page(team, f"/en/coach/member/{guest.pk}/", language)


def test_hand_a_review_to_another_coach(mine):
    app = _app(mine.coach_user)
    screen = _get(app, _overview(mine))
    assert "Claim Review" not in _buttons(screen)
    other = str(mine.other_coach.pk)
    _decide(app, screen, target_coach_id=other)
    mine.review.refresh_from_db()
    assert mine.review.coach == mine.other_coach
    assert "Claim Review" in _buttons(_get(app, _overview(mine)))


# --------------------------------------------------------------------------
# Photos
# --------------------------------------------------------------------------


def _photos(team, query=""):
    return f"/en/coach/member/{team.mia.user_id}/photos/{query}"


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_framing_of_photos(mine, language):
    # The page has only the flags and "EN", "LU".
    spoken = ("🇬🇧 English", "🇱🇺 Lëtzebuergesch")
    coach_page(mine, _photos(mine), language, but=spoken)
    coach_page(mine, _photos(mine, "?from=verify"), language, but=spoken)


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_photos_of_a_verified_member(team, language):
    fred = team._approve_main(team._member("Fred", photo_2="users/1/photos/b.jpg"))
    coach_page(team, f"/en/coach/member/{fred.user_id}/photos/", language)


def test_move_the_point_that_stays_visible(mine):
    app = _app(mine.coach_user)
    framing = _kind(_get(app, _photos(mine)), "framing")[0]
    assert framing["focus"] == [50, 25]
    assert framing["reset"] is None

    save = framing["save"]
    data = {**save["data"], "focus_x": 40, "focus_y": 60}
    assert _send(app, save["send"], data)["message"] == "Framing saved."
    framing = _kind(_get(app, _photos(mine)), "framing")[0]
    assert framing["focus"] == [40, 60]

    answer = _send(app, framing["reset"]["send"], framing["reset"]["data"])
    assert answer["message"] == "Back to the default framing."
    assert _kind(_get(app, _photos(mine)), "framing")[0]["reset"] is None

    # The member has another photo by now.
    old = {**data, "photo_key": "users/1/photos/old.jpg"}
    response = _post(app, save["send"], old)
    assert response.status_code == 409


def test_approve_and_order_photos(mine):
    app = _app(mine.coach_user)
    path = _photos(mine, "?from=verify")
    answer = _tap(app, _get(app, path), "★ Approve & Make main photo")
    assert answer["path"] == path
    mine.mia.refresh_from_db()
    assert mine.mia.photo_1.name == "users/1/photos/b.jpg"
    answer = _tap(app, _get(app, path), "✓ Approve all pending photos (1)")
    assert "All pending photos approved" in answer["message"]


DECK = "/en/coach/photo-review/"


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("scope", ["", "?scope=connect"])
def test_new_photos(team, scope, language):
    screen = _get(_app(team.coach_user), DECK + scope, language)
    if scope:
        assert "Mia" not in _text(screen)
        # The page counts with a script.
        waiting = next(words for words in _words(screen["blocks"]) if "0 " in words)
        _assert_page_says(
            team.coach_user, DECK + scope, screen, language, but=[waiting]
        )
    else:
        # The page draws the member with a script.
        assert "Mia" in _text(screen)
        assert len(_kind(screen, "form")[0]["sections"]) == 2


def test_review_new_photos(team):
    app = _app(team.coach_user)
    screen = _get(app, DECK)
    answer = _decide(
        app,
        screen,
        photo_1_decision="approved",
        photo_2_decision="flag",
        photo_2_reason="group_photo",
        photo_2_notes="Four people",
    )
    team.mia.refresh_from_db()
    assert team.mia.get_photo_field_review_status("photo_1") == "approved"
    assert team.mia.get_photo_field_review_status("photo_2") == "needs_revision"

    screen = _get(app, answer["path"])
    assert "No more members in this review pass." in _text(screen)
    answer = _tap(app, screen, "Undo")
    assert "Mia" in _text(_get(app, answer["path"]))


def test_a_photo_without_a_decision(team):
    app = _app(team.coach_user)
    submit = _kind(_get(app, DECK), "form")[0]["submit"]
    response = _post(app, submit["send"], submit["data"])
    assert response.status_code >= 400
    assert response.json()["message"]


def test_a_fake_profile(team):
    app = _app(team.coach_user)
    _decide(
        app,
        _get(app, DECK),
        photo_1_decision="flag",
        photo_1_reason="fake_profile",
        photo_2_decision="approved",
    )
    team.mia.refresh_from_db()
    assert team.mia.photo_review_status == "flagged_fake"


def test_skip_a_member(team):
    team._profile("noa@example.com", name="Noa")
    app = _app(team.coach_user)
    names = []
    path = DECK
    for _card in range(2):
        screen = _get(app, path)
        names += [name for name in ("Mia", "Noa") if name in _text(screen)]
        path = _buttons(screen)["Skip"]["path"]
    assert sorted(names) == ["Mia", "Noa"]
    assert "No more members in this review pass." in _text(_get(app, path))


# --------------------------------------------------------------------------
# The app's own tests
# --------------------------------------------------------------------------


def test_the_screens_the_app_is_tested_with_look_like_real_ones(mine, candidates):
    screens, app = {}, _app(mine.coach_user)

    def keep(name, path, *sent):
        """``sent``: for each answer the button and what is typed."""
        screen = _get(app, path)
        answers = []
        for button, data in sent:
            action = _buttons(screen)[button]
            sends = {**action["data"], **data}
            answers.append(_post(app, action["send"], sends).json())
        screens[name] = {"path": path, "screen": screen, "answers": answers}

    keep("dashboard", "/en/coach/dashboard/")
    keep("unverified", "/en/coach/unverified/", ("Reached", {}))
    keep("checkPhotos", _workspace(mine, "?part=photos"))
    keep("framing", _photos(mine))
    keep("newPhotos", DECK)
    _approve_photos(mine)
    keep("schedule", _workspace(mine, "?part=schedule"))
    log = ("No answer", {"call_notes": "Voicemail"})
    keep("log", _workspace(mine, "?part=outcome-box&outcome=log"), log)
    keep("changes", _workspace(mine, "?part=outcome-box&outcome=revision"))
    keep("call", _call(mine))
    keep("overview", _overview(mine))

    file = APP_FIXTURES / "coach.json"
    if os.getenv("WRITE_APP_FIXTURES"):
        file.write_text(json.dumps(screens, indent=1, ensure_ascii=False) + "\n")
    assert _shape(json.loads(file.read_text())) == _shape(screens)
