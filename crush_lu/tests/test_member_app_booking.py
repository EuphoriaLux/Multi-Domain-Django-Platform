"""Booking in the member app: ``/api/app/v1/events/<id>/booking/`` and friends.

Who gets a seat and what a cancellation returns is tested with the website's
pages (test_events, test_registration_idempotency, test_crush_credit, ...); this
checks that the app gets the same answers and says the same.
"""

import html
import json
import os
import re
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.core import mail
from django.core.cache import cache
from django.test import Client
from django.utils import timezone

from crush_lu.models import CrushProfile, EventInvitation, EventRegistration
from crush_lu.models.booking_cases import BookingCase
from crush_lu.models.credits import CrushCredit
from crush_lu.models.events import EventMenuOption, EventRegistrationPreference
from crush_lu.models.payments import PaymentTransaction
from crush_lu.services.credits import available_credit_cents, issue_credit
from crush_lu.tests.test_member_app_api import (
    API,
    APP_FIXTURES,
    _book,
    _event,
    _member,
    _shape,
)

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

UA = {
    "ios": "CrushLUApp/2.0 CrushMember/2.0",
    "android": "CrushLUAndroid/2.0 CrushMember/2.0",
}
LANGUAGES = ("en", "de", "fr")


@pytest.fixture(autouse=True)
def api_on(settings):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True
    settings.ONLINE_PAYMENTS_ENABLED = True
    settings.MOLLIE_EVENT_PAYMENTS_ENABLED = False


@pytest.fixture
def lea():
    user = _member("lea")
    CrushProfile.objects.filter(user=user).update(
        verification_status="verified", is_approved=True, event_languages=["en"]
    )
    return user


def _app(user, platform="android", **kwargs):
    client = Client(HTTP_USER_AGENT=UA[platform], **kwargs)
    client.force_login(user)
    return client


@pytest.fixture
def app(lea):
    return _app(lea)


def _url(event, action=""):
    return f"{API}/events/{event.pk}/" + (f"{action}/" if action else "")


def _get(app, event, action="", language="en"):
    return app.get(_url(event, action), headers={"Accept-Language": language})


def _post(app, event, action, data=None, language="en"):
    return app.post(
        _url(event, action),
        data or {},
        content_type="application/json",
        headers={"Accept-Language": language},
    )


def _fill(event, users=1):
    for number in range(users):
        _book(_member(f"guest{number}"), event)


# --------------------------------------------------------------------------
# The same words as the website
# --------------------------------------------------------------------------

NOT_TEXT = {
    "event",
    "name",
    "kind",
    "value",
    "path",
    "tone",
    "outcome",
    "status",
    "shownWith",
}


def _texts(value):
    """Every line a member reads in an answer."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key not in NOT_TEXT:
                yield from _texts(item)
    elif isinstance(value, list):
        for item in value:
            yield from _texts(item)
    elif isinstance(value, str):
        yield from filter(None, value.split("\n"))


def _assert_page_says(user, path, answer):
    client = Client()
    client.force_login(user)
    response = client.get(path)
    assert response.status_code == 200, response.get("Location")
    source = " ".join(html.unescape(response.content.decode()).split())
    page = " ".join(re.sub(r"<[^>]+>", " ", source).split())
    texts = [" ".join(text.split()) for text in _texts(answer)]
    assert texts
    for text in texts:
        assert text in page or text in source, text


FORMS = {
    "food": {"has_food_component": True},
    "paid": {"registration_fee": Decimal("15.50")},
    "guest": {"allow_plus_ones": True},
    "mixer": {"event_type": "mixer"},
    "speed dating": {"event_type": "speed_dating", "languages": ["en", "fr"]},
    "curated": {
        "event_type": "speed_dating",
        "registration_mode": "curated",
        "registration_fee": 25,
        "min_age": 25,
        "max_age": 45,
    },
    "curated, free": {"event_type": "speed_dating", "registration_mode": "curated"},
    "wine": {"event_type": "wine_tasting"},
    "wine with a minimum": {"event_type": "wine_tasting"},
    "full": {"max_participants": 1},
}


def _formulas(event, minimum=False):
    for order, (name, text, price) in enumerate(
        (("Discovery", "4 wines", "12"), ("Wine Lover", "7 wines\n1 Crémant", "16.50"))
    ):
        EventMenuOption.objects.create(
            event=event,
            name=name,
            description=text,
            price=Decimal(price),
            sort_order=order,
            is_minimum=minimum and order == 0,
        )


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("kind", FORMS)
def test_the_form_asks_what_the_page_asks(app, lea, settings, kind, language):
    settings.EVENT_GUESTS_ENABLED = True
    event = _event(**FORMS[kind])
    if kind.startswith("wine"):
        _formulas(event, minimum="minimum" in kind)
    if kind == "full":
        _fill(event)
    answer = _get(app, event, "booking", language)
    assert answer.status_code == 200
    data = answer.json()
    assert bool(data["warning"]) is (kind == "full")
    fields = {f["name"] for s in data["sections"] for f in s["fields"]}
    assert fields == {
        "food": {"dietary_restrictions"},
        "guest": {"bringing_guest", "guest_name"},
        "mixer": {"preferred_genders"},
        "speed dating": {"preferred_genders", "preferred_age", "languages"},
        "curated": {"preferred_genders", "preferred_age", "languages"},
        "curated, free": {"preferred_genders", "preferred_age", "languages"},
        "wine": {"menu_option"},
        "wine with a minimum": {"menu_option"},
    }.get(kind, set())
    _assert_page_says(lea, f"/{language}/events/{event.pk}/register/", data)


def test_a_visitor_without_a_profile_confirms_their_age(lea):
    lea.crushprofile.delete()
    event = _event(profile_requirement="none")
    app = _app(lea)
    data = _get(app, event, "booking").json()
    _assert_page_says(lea, f"/en/events/{event.pk}/register/", data)

    answer = _post(app, event, "booking").json()
    (section,) = answer["form"]["sections"]
    assert section["fields"][0]["error"] == (
        "You must confirm that you are at least 18 years old to register."
    )
    assert _post(app, event, "booking", {"age_confirmation": True}).json()["done"]


SEATS = {
    "confirmed": ({}, {"status": "confirmed", "payment_confirmed": True}),
    "moved up": (
        {},
        {"status": "confirmed", "waitlist_promoted_at": timezone.now()},
    ),
    "to pay": ({"registration_fee": Decimal("15.50")}, {"status": "pending"}),
    "at the door": ({"registration_fee": 15}, {"status": "pending"}),
    "waiting": ({}, {"status": "waitlist"}),
    "waiting for the walk": (
        {
            "event_type": "crush_cache",
            "max_participants": 8,
            "max_participants_m": 4,
            "max_participants_f": 4,
            "max_participants_nb": 0,
        },
        {"status": "waitlist"},
    ),
    "applied": (FORMS["curated"], {"status": "applied"}),
    "applied, free": (FORMS["curated, free"], {"status": "applied"}),
    "not selected": (FORMS["curated"], {"status": "not_selected"}),
    "missed": (
        {"date_time": timezone.now() - timedelta(days=2)},
        {"status": "waitlist"},
    ),
    "cancelled by us": ({"is_cancelled": True}, {"status": "confirmed"}),
    "asked": (
        {"registration_fee": 15},
        {"status": "pending", "attendance_check_sent_at": timezone.now()},
    ),
    "not payable": ({"registration_fee": 15}, {"status": "pending"}),
}


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("state", SEATS)
def test_the_event_says_what_the_page_says(
    app, lea, settings, monkeypatch, state, language
):
    fields, seat = SEATS[state]
    if state == "not payable":
        monkeypatch.setattr(
            "crush_lu.templatetags.registration_status_tags.registration_is_payable",
            lambda *_args: False,
        )
    settings.ONLINE_PAYMENTS_ENABLED = state != "at the door"
    if state == "to pay":
        issue_credit(lea, 2000, CrushCredit.Reason.GOODWILL)
    event = _event(**fields)
    _book(lea, event, **seat)
    data = _get(app, event, language=language).json()
    assert data["blocked"] is None
    assert data["seat"]["card"]
    pay = data["seat"]["payment"]
    assert bool(pay) is (state in ("to pay", "at the door", "asked"))
    if pay:
        assert bool(pay["credit"]) is (state == "to pay")
        assert bool(pay["card"]) is not bool(pay["atDoor"])
    assert bool(data["seat"]["attendance"]) is (state == "asked")
    _assert_page_says(lea, f"/{language}/events/{event.pk}/", data["seat"])


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize(
    "state", ("review", "twice", "processing", "released", "released with credit")
)
def test_a_payment_in_doubt(app, lea, state, language):
    event = _event(registration_fee=15)
    seat = _book(lea, event, "pending")
    if state == "processing":
        _payment(seat)
    elif state.startswith("released"):
        now = timezone.now()
        EventRegistration.objects.filter(pk=seat.pk).update(
            status="cancelled", cancelled_at=now, checkout_released_at=now
        )
        if "credit" in state:
            issue_credit(
                lea,
                1500,
                CrushCredit.Reason.SEAT_RELEASED_UNPAID,
                registration=seat,
            )
    else:
        BookingCase.objects.create(
            dedupe_key=state,
            registration=seat,
            user=lea,
            kind=(
                BookingCase.Kind.CAPTURE_WITHOUT_SEAT
                if state == "review"
                else BookingCase.Kind.DUPLICATE_CAPTURE
            ),
        )
    data = _get(app, event, language=language).json()
    card = data["paymentStatus"]
    assert bool(card["check"]) is (state == "processing")
    if state == "review":
        assert data["seat"]["payment"] is data["seat"]["card"] is None
    _assert_page_says(lea, f"/{language}/events/{event.pk}/", card)


def _payment(seat, **fields):
    return PaymentTransaction.objects.create(
        **{
            "transaction_reference": f"CRUSH-EVT-{seat.pk}",
            "provider": PaymentTransaction.Provider.MOLLIE,
            "mollie_payment_id": "tr_test123456",
            "amount": seat.event.registration_fee,
            "currency": "EUR",
            "status": PaymentTransaction.Status.PENDING,
            "purpose": PaymentTransaction.Purpose.EVENT_REGISTRATION,
            "user": seat.user,
            "event_registration": seat,
            **fields,
        }
    )


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("state", ("free", "credit", "own credit", "late", "claim"))
def test_cancelling_promises_what_the_page_promises(app, lea, state, language):
    hours = 30 if state in ("late", "claim") else 24 * 7
    event = _event(
        date_time=timezone.now() + timedelta(hours=hours),
        registration_fee=0 if state == "free" else 15,
    )
    seat = _book(lea, event, payment_confirmed=state != "free")
    if state in ("credit", "claim"):
        _payment(seat, status=PaymentTransaction.Status.PAID, paid_at=timezone.now())
    elif state == "own credit":
        issue_credit(lea, 1500, CrushCredit.Reason.GOODWILL)
        seat.payment_confirmed = False
        seat.save()
        assert _post(app, event, "pay", {"payment_method": "credit"}).status_code == 200
    data = _get(app, event, "cancel", language).json()
    assert data["outcome"] == {
        "free": "nothing_paid",
        "credit": "credit",
        "own credit": "credit",
    }.get(state, "late")
    _assert_page_says(lea, f"/{language}/events/{event.pk}/cancel/", data)


# --------------------------------------------------------------------------
# Who may book
# --------------------------------------------------------------------------


def test_nothing_without_a_session_or_with_the_api_switched_off(app, settings):
    event = _event()
    for action in ("booking", "cancel"):
        assert _get(Client(), event, action).status_code == 401
    for action in ("booking", "cancel", "pay", "payment-check", "coming"):
        assert _post(Client(), event, action).status_code == 401
    settings.MEMBER_APP_API_ENABLED = False
    assert _get(app, event, "booking").status_code == 404
    assert _post(app, event, "booking").status_code == 404


def test_booking_needs_the_csrf_token(lea):
    event = _event()
    app = _app(lea, enforce_csrf_checks=True)
    assert _post(app, event, "booking").status_code == 403
    assert not EventRegistration.objects.exists()


@pytest.mark.parametrize(
    "event, profile, path, button",
    [
        (
            {"profile_requirement": "completed"},
            {"verification_status": "incomplete"},
            "/en/create-profile/",
            "Finish your profile",
        ),
        (
            {"profile_requirement": "approved"},
            {"verification_status": "pending"},
            "/en/id/",
            "Get verified",
        ),
        (
            {"languages": ["de"]},
            {},
            "/en/id/profile/?section=event_identity",
            "Update Profile Languages",
        ),
        ({"min_age": 40}, {}, None, None),
        ({"profile_requirement": "coach_assigned"}, {}, None, None),
        (
            {"profile_requirement": "approved"},
            {"verification_status": "rejected", "is_approved": False},
            None,
            None,
        ),
    ],
)
def test_the_event_says_why_not_and_what_helps(app, lea, event, profile, path, button):
    CrushProfile.objects.filter(user=lea).update(**profile)
    event = _event(**event)
    blocked = _get(app, event).json()["blocked"]
    assert blocked["text"]
    assert (blocked["path"], blocked["button"]) == (path, button)
    # The form and the booking itself refuse with the same words.
    for answer in (_get(app, event, "booking"), _post(app, event, "booking")):
        assert answer.status_code == 409
        assert answer.json()["message"] == blocked["text"]
        assert answer.json().get("path") == path
    assert not EventRegistration.objects.exists()


def test_a_closed_event_and_a_second_booking_are_refused(app, lea):
    closed = _event(registration_deadline=timezone.now() - timedelta(hours=1))
    answer = _get(app, closed, "booking")
    assert answer.status_code == 409
    assert answer.json()["message"] == "Registration is closed for this event."
    assert _get(app, closed).json()["blocked"] is None

    booked = _event()
    _book(lea, booked)
    answer = _post(app, booked, "booking")
    assert answer.json()["code"] == "already_registered"


def test_a_private_event_needs_an_invitation(app, lea):
    event = _event(is_private_invitation=True)
    assert _get(app, event, "booking").status_code == 404
    event.invited_users.add(lea)
    assert _get(app, event, "booking").status_code == 200
    assert EventInvitation.objects.count() == 0


# --------------------------------------------------------------------------
# Booking
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize(
    "fields, taken, status",
    [
        ({}, 0, "confirmed"),
        ({"registration_fee": 15}, 0, "pending"),
        ({"max_participants": 1, "registration_fee": 15}, 1, "waitlist"),
        (FORMS["curated"], 0, "applied"),
    ],
)
def test_the_app_and_the_page_book_alike(
    app, lea, fields, taken, status, language, django_capture_on_commit_callbacks
):
    """Two events, one booked in the app and one on the page: same seat, same
    words afterwards."""
    in_app, on_page = _event(**fields), _event(**fields)
    for event in (in_app, on_page):
        for number in range(taken):
            _book(_member(f"guest-{event.pk}-{number}"), event)
    with django_capture_on_commit_callbacks(execute=True):
        answer = _post(app, in_app, "booking", language=language)
    assert answer.status_code == 200
    done = answer.json()["done"]
    assert done["status"] == status
    if status != "applied":
        assert mail.outbox[-1].to == [lea.email]

    browser = Client(HTTP_HX_REQUEST="true")
    browser.force_login(lea)
    path = f"/{language}/events/{on_page.pk}/register/"
    page = " ".join(html.unescape(browser.post(path).content.decode()).split())
    for text in _texts({**done, "position": None}):
        assert text in page, text
    assert done["position"] == (1 if status == "waitlist" else None)
    seats = EventRegistration.objects.filter(user=lea)
    assert [seat.status for seat in seats] == [status, status]


def test_every_answer_is_saved(app, lea):
    wine = _event(event_type="wine_tasting", has_food_component=True)
    _formulas(wine)
    wanted = wine.menu_options.get(name="Wine Lover")
    answer = _post(app, wine, "booking", {"dietary_restrictions": "No nuts"})
    form = answer.json()["form"]
    menu, food = (section["fields"][0] for section in form["sections"])
    assert menu["error"] == "Please choose your formula."
    # What was typed is still there.
    assert (food["value"], food["error"]) == ("No nuts", None)
    assert not EventRegistration.objects.exists()

    answers = {"menu_option": str(wanted.pk), "dietary_restrictions": "No nuts"}
    done = _post(app, wine, "booking", answers).json()["done"]
    assert done["menu"]["choice"] == "Wine Lover — 16.50 €"
    seat = EventRegistration.objects.get()
    assert (seat.menu_option, seat.dietary_restrictions) == (wanted, "No nuts")

    dates = _event(event_type="speed_dating")
    answers = {
        "preferred_genders": ["M", "NB"],
        "preferred_age": [28, 39],
        "languages": ["fr"],
    }
    assert _post(app, dates, "booking", answers).json()["done"]
    saved = EventRegistrationPreference.objects.get(registration__event=dates)
    assert saved.preferred_genders == ["M", "NB"]
    assert (saved.preferred_age_min, saved.preferred_age_max) == (28, 39)
    assert saved.languages == ["fr"]


@pytest.mark.parametrize(
    "answers",
    [
        {"preferred_age": ["x", None]},
        {"preferred_age": [5, 300]},
        {"preferred_genders": ["P"]},
        {"languages": {"a": 1}},
    ],
)
def test_nonsense_is_an_error_in_the_form(app, answers):
    event = _event(event_type="speed_dating", languages=["en", "fr"])
    answer = _post(app, event, "booking", answers)
    assert answer.status_code == 200
    fields = answer.json()["form"]["sections"][0]["fields"]
    assert any(field["error"] for field in fields)
    assert not EventRegistration.objects.exists()


def test_a_gender_that_is_missing_is_asked_for(app, lea):
    CrushProfile.objects.filter(user=lea).update(gender="")
    event = _event(max_participants_f=1, max_participants_m=5, max_participants_nb=2)
    _fill(event)
    (section,) = _get(app, event, "booking").json()["sections"]
    assert section["fields"][0]["name"] == "gender"
    done = _post(app, event, "booking", {"gender": "F"}).json()["done"]
    assert done["status"] == "waitlist"
    lea.crushprofile.refresh_from_db()
    assert lea.crushprofile.gender == "F"


def test_six_tries_an_hour_are_too_many(app):
    event = _event(event_type="wine_tasting")
    _formulas(event)
    answers = [_post(app, event, "booking") for _try in range(6)]
    assert [answer.status_code for answer in answers] == [200] * 5 + [429]
    # Looking at the form does not count.
    assert _get(app, event, "booking").status_code == 200


# --------------------------------------------------------------------------
# Cancelling, paying, answering
# --------------------------------------------------------------------------


def test_cancelling_returns_the_money_and_the_seat(app, lea):
    event = _event(registration_fee=15, max_participants=1)
    seat = _book(lea, event, payment_confirmed=True)
    _payment(seat, status=PaymentTransaction.Status.PAID, paid_at=timezone.now())
    waiting = _book(_member("next"), event, "waitlist")
    assert _get(app, event).json()["seat"]["cancel"] == "Cancel Registration"

    # Other terms than the member saw: nothing happens yet.
    answer = _post(app, event, "cancel", {"outcome": "late"})
    assert (answer.status_code, answer.json()["code"]) == (409, "terms_changed")
    seat.refresh_from_db()
    assert seat.status == "confirmed"

    answer = _post(app, event, "cancel", {"outcome": "credit"})
    assert answer.status_code == 200
    assert "€15.00 in Crush Credit" in answer.json()["message"]
    seat.refresh_from_db()
    waiting.refresh_from_db()
    assert (seat.status, waiting.status) == ("cancelled", "pending")
    assert available_credit_cents(lea) == 1500
    # A second tap changes nothing.
    answer = _post(app, event, "cancel", {"outcome": "credit"})
    assert answer.json()["message"] == "Your registration was already cancelled."
    assert available_credit_cents(lea) == 1500


def test_an_event_that_has_started_cannot_be_cancelled(app, lea):
    event = _event(date_time=timezone.now() - timedelta(minutes=5))
    _book(lea, event)
    assert _get(app, event).json()["seat"]["cancel"] is None
    answer = _get(app, event, "cancel")
    assert answer.status_code == 409
    assert "already started" in answer.json()["message"]


def test_only_the_own_booking_can_be_touched(app):
    event = _event(registration_fee=15)
    seat = _book(_member("other"), event, "pending")
    assert _get(app, event, "cancel").status_code == 404
    for action in ("cancel", "pay", "payment-check", "coming"):
        assert _post(app, event, action).status_code == 404
    seat.refresh_from_db()
    assert seat.status == "pending"


def test_paying_with_credit(app, lea):
    issue_credit(lea, 1500, CrushCredit.Reason.GOODWILL)
    event = _event(registration_fee=15)
    seat = _book(lea, event, "pending")
    answer = _post(app, event, "pay", {"payment_method": "credit"})
    assert answer.json() == {
        "url": None,
        "message": "Payment completed successfully!",
    }
    seat.refresh_from_db()
    assert (seat.status, seat.payment_confirmed) == ("confirmed", True)
    answer = _post(app, event, "pay", {"payment_method": "credit"})
    assert answer.status_code == 409
    assert answer.json()["message"] == "This registration is already paid."


def test_paying_by_card_opens_the_providers_page(app, lea, settings):
    settings.MOLLIE_EVENT_PAYMENTS_ENABLED = True
    settings.MOLLIE_API_KEY = "test_dummy"
    event = _event(registration_fee=15)
    seat = _book(lea, event, "pending")
    opened = {
        "id": "tr_test123456",
        "status": "open",
        "amount": {"value": "15.00", "currency": "EUR"},
        "_links": {"checkout": {"href": "https://www.mollie.com/checkout/x"}},
    }
    client = "crush_lu.services.mollie.MollieClient"
    with patch(f"{client}.create_payment", return_value=opened) as create:
        answer = _post(app, event, "pay", {"payment_method": "card"})
    assert answer.json() == {
        "url": "https://www.mollie.com/checkout/x",
        "message": None,
    }
    back = create.call_args.kwargs["redirect_url"]
    assert back.endswith("&app=1")

    # The phone's browser comes back without a session: no sign-in page.
    page = Client().get(back.partition("testserver")[2])
    assert page.status_code == 200
    assert "Go back to the app" in page.content.decode()

    # Meanwhile the app asks about the payment itself.
    paid = {**opened, "status": "paid", "paidAt": timezone.now().isoformat()}
    assert _get(app, event).json()["paymentStatus"]["check"] == "Check again"
    with patch(f"{client}.get_payment", return_value=paid):
        answer = _post(app, event, "payment-check")
    assert answer.json() == {
        "message": "Payment completed successfully!",
        "paid": True,
    }
    seat.refresh_from_db()
    assert seat.payment_confirmed


def test_no_card_payment_while_it_is_paused(app, lea, settings):
    settings.ONLINE_PAYMENTS_ENABLED = False
    event = _event(registration_fee=15)
    _book(lea, event, "pending")
    answer = _post(app, event, "pay", {"payment_method": "card"})
    assert answer.status_code == 409
    assert "at the door" in answer.json()["message"]


def test_yes_i_am_coming(app, lea):
    event = _event(registration_fee=15)
    asked = timezone.now()
    seat = _book(lea, event, "pending", attendance_check_sent_at=asked)
    assert _post(app, event, "coming").json()["message"] == "Thanks, see you there!"
    seat.refresh_from_db()
    assert seat.attendance_confirmed_at
    assert _get(app, event).json()["seat"]["attendance"] is None
    assert _post(app, event, "coming").json()["message"] is None


# --------------------------------------------------------------------------
# Contract with the app
# --------------------------------------------------------------------------


def test_the_apps_test_data_looks_like_real_answers(app, lea):
    """See the test of this name in test_member_app_api."""
    issue_credit(lea, 1500, CrushCredit.Reason.GOODWILL)
    answers = {}
    wine = _event(
        title="Wine tasting",
        event_type="wine_tasting",
        has_food_component=True,
        registration_fee=15,
        max_participants=1,
    )
    _formulas(wine, minimum=True)
    _fill(wine)
    answers["booking"] = _get(app, wine, "booking").json()
    dates = _event(title="Speed dating", **FORMS["curated"])
    answers["booking_dates"] = _get(app, dates, "booking").json()
    answers["booking_invalid"] = _post(
        app, dates, "booking", {"preferred_age": [5, 40]}
    ).json()
    quiz = _event(registration_fee=15)
    answers["booking_done"] = _post(app, quiz, "booking").json()
    EventRegistration.objects.filter(event=quiz).update(
        attendance_check_sent_at=timezone.now()
    )
    _payment(EventRegistration.objects.get(event=quiz, user=lea))
    answers["event_to_pay"] = _get(app, quiz).json()
    mixer = _event(title="Mixer", event_type="mixer", profile_requirement="approved")
    CrushProfile.objects.filter(user=lea).update(verification_status="pending")
    answers["event_blocked"] = _get(app, mixer).json()
    seat = EventRegistration.objects.get(event=quiz, user=lea)
    EventRegistration.objects.filter(pk=seat.pk).update(
        status="confirmed", payment_confirmed=True
    )
    PaymentTransaction.objects.filter(event_registration=seat).update(status="paid")
    answers["cancel"] = _get(app, quiz, "cancel").json()

    for name, answer in answers.items():
        file = APP_FIXTURES / f"{name}.json"
        if os.getenv("WRITE_APP_FIXTURES"):
            file.write_text(json.dumps(answer, indent=2, ensure_ascii=False) + "\n")
        assert _shape(json.loads(file.read_text())) == _shape(answer), name
