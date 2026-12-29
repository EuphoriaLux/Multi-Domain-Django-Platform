"""Crush ID and the own profile in the member app: ``/api/app/v1/id/``.

What Crush ID says and what a profile may contain is tested with the website's
pages; this checks that the app gets the same answers and saves by the same
rules.
"""

import html
import json
import os
from unittest.mock import patch

import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from crush_lu.models import CrushProfile, ProfileSubmission, Trait
from crush_lu.models.crush_connect import Interest
from crush_lu.services.photo_publication import uploads_per_slot_per_day
from crush_lu.tests.test_crush_connect import _login_eligible, _make_user
from crush_lu.tests.test_event_lobby import _attend, _make_event
from crush_lu.tests.test_member_app_api import APP_FIXTURES, _shape
from crush_lu.tests.test_pending_member_photos import _jpeg

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

ID = "/api/app/v1/id"
PROFILE = f"{ID}/profile"
UA = {
    "ios": "CrushLUApp/2.0 CrushMember/2.0",
    "android": "CrushLUAndroid/2.0 CrushMember/2.0",
}


@pytest.fixture(autouse=True)
def api_on(settings, tmp_path):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True
    settings.CRUSH_CONNECT_CANDIDATE_OPEN = True
    settings.MEDIA_ROOT = str(tmp_path)


def _app(user, platform="android"):
    client = Client(HTTP_USER_AGENT=UA[platform])
    _login_eligible(client, user)
    return client


def _save(app, section, data):
    return app.post(f"{PROFILE}/{section}/", data, content_type="application/json")


def _upload(app, slot=1, photo=None):
    return app.post(f"{ID}/photos/{slot}/", {"photo": photo or _jpeg()})


def _become(user, **fields):
    CrushProfile.objects.filter(user=user).update(**fields)


@pytest.fixture
def lea():
    user = _make_user(username="lea", gender="F", onboarded=False, premium=False)
    _become(
        user,
        phone_number="+352621000001",
        phone_verified=True,
        event_languages=["en"],
    )
    return user


@pytest.fixture
def app(lea):
    return _app(lea)


def _pending(user):
    _become(user, is_approved=False, verification_status="pending")


# --------------------------------------------------------------------------
# Who gets in
# --------------------------------------------------------------------------


@pytest.mark.parametrize("route", ("", "profile/"))
def test_nothing_without_a_session_or_with_the_api_switched_off(app, settings, route):
    assert Client().get(f"{ID}/{route}").status_code == 401
    answer = app.get(f"{ID}/{route}")
    assert answer.status_code == 200
    assert "no-store" in answer["Cache-Control"]
    settings.MEMBER_APP_API_ENABLED = False
    assert app.get(f"{ID}/{route}").status_code == 404


def test_changes_need_the_csrf_token(lea):
    client = Client(enforce_csrf_checks=True, HTTP_USER_AGENT=UA["android"])
    _login_eligible(client, lea)
    assert _upload(client).status_code == 403
    assert _save(client, "privacy", {"exactAge": True}).status_code == 403


# --------------------------------------------------------------------------
# Crush ID
# --------------------------------------------------------------------------


def _texts(value):
    """Every sentence in an answer, without paths and keys."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key not in ("key", "kind", "editable") and "path" not in key.lower():
                yield from _texts(item)
    elif isinstance(value, list):
        for item in value:
            yield from _texts(item)
    elif isinstance(value, str) and value:
        yield value


def _page(user, language="en"):
    client = Client()
    _login_eligible(client, user)
    body = html.unescape(client.get(f"/{language}/id/").content.decode())
    return " ".join(body.split())


@pytest.mark.parametrize("language", ("en", "de", "fr"))
@pytest.mark.parametrize("state", ("verified", "met", "pending", "rejected", "new"))
def test_crush_id_says_what_the_page_says(lea, state, language):
    if state == "met":
        registration = _attend(lea, _make_event())
        registration.checkin_attested_photo_key = "door.jpg"
        registration.save(update_fields=["checkin_attested_photo_key"])
    elif state == "pending":
        _pending(lea)
    elif state == "rejected":
        _become(lea, is_approved=False, verification_status="rejected")
    elif state == "new":
        lea.crushprofile.delete()

    answer = _app(lea).get(f"{ID}/", headers={"Accept-Language": language})
    assert answer.status_code == 200
    data = answer.json()
    assert data["verified"] is (state in ("verified", "met"))
    if state == "met":
        assert data["badge"]["shown"]["kind"] == "met"
    page = _page(lea, language)
    # The badge explains itself on a tap, which the page has as a tooltip for
    # other members only.
    if data["badge"] and data["badge"]["shown"]:
        data["badge"]["shown"] = data["badge"]["shown"]["label"]
    for text in _texts(data):
        assert text in page, text


def test_premium_does_not_exist_on_the_iphone():
    marc = _make_user(username="marc", premium=True)
    premium = _app(marc).get(f"{ID}/").json()["premium"]
    assert premium["path"] == "/en/dashboard/"
    answer = _app(marc, "ios").get(f"{ID}/")
    assert answer.json()["premium"] is None
    assert "Premium" not in answer.content.decode()


def test_who_may_edit_what(app, lea):
    def editable():
        return app.get(f"{ID}/").json()["editable"]

    assert editable() == "all"
    _pending(lea)
    assert editable() == "photos"
    ProfileSubmission.objects.create(profile=lea.crushprofile, status="rejected")
    assert editable() is None


# --------------------------------------------------------------------------
# The profile
# --------------------------------------------------------------------------


def test_a_member_waiting_to_be_verified_only_has_photos(app, lea):
    _pending(lea)
    data = app.get(f"{PROFILE}/").json()
    assert len(data["photos"]) == 3
    assert data["identity"] is data["contact"] is data["privacy"] is None
    answer = _save(app, "privacy", {"exactAge": True})
    assert answer.status_code == 409
    assert answer.json()["code"] == "open_page"
    assert answer.json()["path"] == "/en/id/verify/"
    assert _upload(app).status_code == 200


@pytest.mark.parametrize(
    "status, path",
    (
        ("incomplete", "crush_lu:create_profile"),
        ("rejected", "crush_lu:profile_rejected"),
    ),
)
def test_the_page_that_comes_first(app, lea, status, path):
    _become(lea, is_approved=False, verification_status=status)
    answers = [
        app.get(f"{PROFILE}/"),
        _save(app, "contact", {"region": "canton-esch"}),
    ]
    # Photos are part of joining as well.
    if status != "incomplete":
        remove = f"{ID}/photos/1/remove/"
        answers += [_upload(app), app.post(remove, {}, "application/json")]
    for answer in answers:
        assert answer.status_code == 409
        assert answer.json()["path"] == reverse(path)


def test_saving_the_event_identity(app, lea):
    qualities = [
        Trait.objects.get_or_create(
            slug=f"q{n}",
            defaults={"label": f"Q{n}", "trait_type": "quality", "category": "social"},
        )[0].pk
        for n in range(6)
    ]
    interests = list(Interest.objects.values_list("pk", flat=True)[:3])
    assert len(interests) == 3
    answer = _save(
        app,
        "event_identity",
        {
            "qualities": qualities[:2],
            "interests": interests,
            "askMeAbout": interests[:1],
            "vibe": "at_the_bar",
            "languages": ["fr", "lu"],
        },
    )
    assert answer.status_code == 200, answer.content
    data = app.get(f"{PROFILE}/").json()["identity"]
    assert sorted(data["qualities"]) == qualities[:2]
    assert sorted(data["interests"]) == sorted(interests)
    assert data["askMeAbout"] == interests[:1]
    assert data["vibe"] == "at_the_bar"
    assert data["languages"] == ["fr", "lu"]

    # What is not sent stays; the website's limits hold.
    assert _save(app, "event_identity", {"vibe": ""}).status_code == 200
    data = app.get(f"{PROFILE}/").json()["identity"]
    assert data["vibe"] == ""
    assert sorted(data["qualities"]) == qualities[:2]
    for change, message in (
        ({"qualities": qualities}, "You can select at most 5 qualities."),
        ({"languages": []}, "Select at least one language you can speak at events."),
    ):
        answer = _save(app, "event_identity", change)
        assert answer.status_code == 409
        assert answer.json() == {"code": "invalid", "message": message}


def test_saving_region_and_privacy_leaves_the_locked_fields_alone(app, lea):
    before = CrushProfile.objects.get(user=lea)
    answer = _save(
        app,
        "contact",
        {"region": "canton-esch", "gender": "NB", "phone_number": "+352621999999"},
    )
    assert answer.status_code == 200, answer.content
    privacy = {"fullName": True, "exactAge": False}
    assert _save(app, "privacy", privacy).status_code == 200
    after = CrushProfile.objects.get(user=lea)
    assert after.location == "canton-esch"
    assert (after.gender, after.phone_number) == (before.gender, before.phone_number)
    assert (after.show_full_name, after.show_exact_age) == (True, False)
    data = app.get(f"{PROFILE}/").json()
    assert data["privacy"] == privacy
    assert data["contact"]["region"] == "canton-esch"

    assert _save(app, "contact", {"region": "canton-moon"}).status_code == 409
    assert _save(app, "account", {}).status_code == 404


# --------------------------------------------------------------------------
# Photos
# --------------------------------------------------------------------------


def test_replacing_and_removing_a_photo(app, lea):
    first = _upload(app, 2, _jpeg("one.jpg")).json()
    second = _upload(app, 2, _jpeg("two.jpg", "blue")).json()
    assert first["slot"] == second["slot"] == 2
    # Same place, other picture: the address must change.
    assert first["photo"]["url"] != second["photo"]["url"]
    assert second["review"]["title"] == "In review"
    assert app.get(second["photo"]["url"]).status_code in (200, 302)
    photos = app.get(f"{PROFILE}/").json()["photos"]
    assert photos[1] == second

    removed = app.post(f"{ID}/photos/2/remove/", {}, content_type="application/json")
    assert removed.json() == {"slot": 2, "photo": None, "review": None}
    assert not CrushProfile.objects.get(user=lea).photo_2


def test_a_photo_a_coach_wants_replaced(app, lea):
    _upload(app)
    with patch.object(
        CrushProfile, "get_photo_field_review_status", return_value="needs_revision"
    ):
        review = app.get(f"{PROFILE}/").json()["photos"][0]["review"]
    assert review["replace"] is True
    assert review["title"].startswith("Needs replacement: ")
    assert review["note"] == "Other members do not see this photo."


def test_uploads_that_are_refused(app, lea):
    from django.core.files.uploadedfile import SimpleUploadedFile

    broken = SimpleUploadedFile("photo.jpg", b"not a picture", "image/jpeg")
    answer = _upload(app, 1, broken)
    assert answer.status_code == 409
    assert answer.json()["message"] == (
        "The uploaded file is not a valid or supported image."
    )
    assert app.post(f"{ID}/photos/1/").status_code == 400
    assert _upload(app, 4).status_code == 404
    for _ in range(uploads_per_slot_per_day()):
        assert _upload(app, 3).status_code == 200
    answer = _upload(app, 3)
    assert answer.status_code == 409
    assert "too often today" in answer.json()["message"]


# --------------------------------------------------------------------------
# The app's own test data
# --------------------------------------------------------------------------


def test_the_apps_test_data_looks_like_real_answers(app, lea):
    """``WRITE_APP_FIXTURES=1`` rewrites the files."""

    def check(name, answer):
        file = APP_FIXTURES / f"{name}.json"
        if os.getenv("WRITE_APP_FIXTURES"):
            file.write_text(json.dumps(answer, indent=2, ensure_ascii=False) + "\n")
        assert _shape(json.loads(file.read_text())) == _shape(answer), name

    _become(lea, approved_at=timezone.now(), verification_method="luxid")
    interests = list(Interest.objects.values_list("pk", flat=True)[:3])
    _save(
        app,
        "event_identity",
        {
            "qualities": list(
                Trait.objects.filter(trait_type="quality").values_list("pk", flat=True)
            )[:2],
            "interests": interests,
            "askMeAbout": interests[:1],
            "languages": ["en", "fr"],
        },
    )
    _upload(app)
    check("crush_id", app.get(f"{ID}/").json())
    check("profile", app.get(f"{PROFILE}/").json())
