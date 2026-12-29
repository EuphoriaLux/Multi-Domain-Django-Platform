"""Coaching, Premium, rewards and the founders' campaign in the member app
(``crush_lu/api_member_app_screens_premium.py``)."""

import json
import os
from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.cache import cache
from django.utils import timezone

from crush_lu.models import (
    CrushConnectWaitlist,
    CrushProfile,
    PaymentTransaction,
    PremiumMembership,
    PremiumPaymentRecoveryCase,
)
from crush_lu.tests.test_coaching_offers import _offer, _second_coach, _workshop
from crush_lu.tests.test_crush_connect import _get_coach, _make_user
from crush_lu.tests.test_founders_campaign import _contribution, _open_campaign
from crush_lu.tests.test_member_app_api import APP_FIXTURES, _shape
from crush_lu.tests.test_member_app_booking import LANGUAGES
from crush_lu.tests.test_member_app_screens import (
    _address,
    _app,
    _assert_page_says,
    _buttons,
    _get,
    _kind,
    _post,
    _tap,
    _words,
)

pytestmark = [
    pytest.mark.django_db,
    pytest.mark.urls("azureproject.urls_crush"),
]

COACHING = "/en/coaching/"
PREMIUM = "/en/premium/"
COACHES = "/en/premium/coaches/"
MEMBERSHIP = "/en/membership/"
FOUNDERS = "/en/founders/"
DASHBOARD = "/en/dashboard/"
OUTSIDE = "Available outside the mobile app"


@pytest.fixture(autouse=True)
def app_on(settings):
    cache.clear()
    settings.MEMBER_APP_API_ENABLED = True
    settings.PREMIUM_REDIRECTS_TO_BETA = True


@pytest.fixture
def lea():
    return _make_user(
        username="lea", gender="F", preferred_genders=["M"], premium=False
    )


@pytest.fixture
def prem():
    """Has Premium until the end of the paid month."""
    user = _make_user(username="prem", preferred_genders=["F"], premium=True)
    PremiumMembership.objects.filter(user=user).update(
        current_period_end=timezone.now() + timedelta(days=20)
    )
    return user


@pytest.fixture
def ben():
    coach = _second_coach("Ben")
    coach.accepting_premium = True
    coach.specializations = "First dates"
    coach.spoken_languages = ["en", "de"]
    coach.bio = "Hello, I am Ben."
    coach.save()
    return coach


@pytest.fixture
def tester(lea):
    """May choose a coach although Premium is not open yet."""
    CrushConnectWaitlist.objects.create(user=lea, selected_as_tester=True)
    return lea


@pytest.fixture
def campaign():
    return _open_campaign()


def _text(screen):
    return "\n".join(_words(screen["blocks"]))


def _wallet_card(screen):
    """The words of the dashboard's card, which this page writes in another way."""
    cards = [block["membership"] for block in _kind(screen, "membership")]
    return [
        text
        for card in cards
        for text in (card["title"], card["text"], card["referral"]["text"])
    ]


def _pending(user, coach):
    return PremiumMembership.objects.create(user=user, coach=coach, status="pending")


def _paid(user, membership):
    return PaymentTransaction.objects.create(
        transaction_reference="REC-APP",
        amount=Decimal("10.00"),
        currency="EUR",
        status=PaymentTransaction.Status.PAID,
        purpose=PaymentTransaction.Purpose.PREMIUM_MEMBERSHIP,
        user=user,
        premium_membership=membership,
    )


def _recovery_case(user, coach):
    membership = _pending(user, coach)
    return PremiumPaymentRecoveryCase.objects.create(
        payment=_paid(user, membership),
        user=user,
        premium_membership=membership,
        reason=PremiumPaymentRecoveryCase.Reason.COACH_UNAVAILABLE,
    )


# --------------------------------------------------------------------------
# Coaching
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("is_on", [False, True])
def test_coaching_without_premium(lea, is_on, language, settings):
    settings.COACHING_OFFERS_ENABLED = is_on
    screen = _get(_app(lea), COACHING, language)
    _assert_page_says(lea, COACHING, screen, language)
    assert (len(_buttons(screen)) == 2) == is_on


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_offers_and_workshops(prem, ben, language, settings):
    settings.COACHING_OFFERS_ENABLED = True
    offer = _offer([_get_coach(), ben])
    event = _workshop()
    app = _app(prem)

    screen = _get(app, COACHING, language)
    [workshop] = [item for block in _kind(screen, "links") for item in block["items"]]
    _assert_page_says(prem, COACHING, screen, language, but=(workshop["text"],))
    assert workshop["path"].endswith(f"/events/{event.pk}/")
    assert "€" in _text(screen)

    path = f"/en/coaching/{offer.pk}/"
    screen = _get(app, path, language)
    _assert_page_says(prem, path, screen, language)
    names = [block["coach"]["name"] for block in _kind(screen, "coach")]
    assert "Ben" in names and len(names) == 2


def test_an_offer_is_only_for_who_may_see_the_offers(lea, prem, ben, settings):
    settings.COACHING_OFFERS_ENABLED = True
    offer = _offer([ben])
    path = f"/en/coaching/{offer.pk}/"
    assert _get(_app(lea), path)["path"] == COACHING
    assert _app(prem).get(_address("/en/coaching/99/")).status_code == 404


def test_staff_see_that_it_is_a_preview(lea, ben):
    lea.is_staff = True
    lea.save()
    _offer([ben])
    screen = _get(_app(lea), COACHING)
    _assert_page_says(lea, COACHING, screen)
    assert _kind(screen, "card")[0]["tone"] == "warning"


# --------------------------------------------------------------------------
# Premium
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("who", ["lea", "prem"])
def test_what_premium_is(who, language, request):
    user = request.getfixturevalue(who)
    request.getfixturevalue("campaign")
    screen = _get(_app(user), PREMIUM, language)
    _assert_page_says(user, PREMIUM, screen, language)
    if language == "en":
        assert (OUTSIDE in _text(screen)) == (who == "lea")


@pytest.mark.parametrize("path", [PREMIUM, COACHES])
@pytest.mark.parametrize("language", LANGUAGES)
def test_a_payment_that_did_not_arrive(tester, ben, path, language):
    _recovery_case(tester, ben)
    screen = _get(_app(tester), path, language)
    _assert_page_says(tester, path, screen, language)
    assert "REC-APP" in _text(screen) or path == COACHES
    assert "10.00" not in _text(screen) or language == "en"


@pytest.mark.parametrize("path", [PREMIUM, MEMBERSHIP])
def test_a_payment_before_the_team_knows_of_it(tester, ben, path):
    _paid(tester, _pending(tester, ben))
    screen = _get(_app(tester), path)
    _assert_page_says(tester, path, screen, but=_wallet_card(screen))
    assert _buttons(screen)["Contact support about your Premium payment"][
        "path"
    ].endswith("/support/")
    assert OUTSIDE not in _text(screen)


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_coaches_to_choose_from(tester, ben, language):
    screen = _get(_app(tester), COACHES, language)
    _assert_page_says(tester, COACHES, screen, language)
    [shown] = [
        block for block in _kind(screen, "coach") if block["coach"]["name"] == "Ben"
    ]
    assert (shown["coach"]["skills"], shown["coach"]["bio"]) == (
        "First dates",
        "Hello, I am Ben.",
    )
    assert shown["actions"][0]["data"] == {"coach": ben.pk}


def test_choosing_a_coach_and_changing_ones_mind(tester, ben):
    app = _app(tester)
    answer = _tap(app, _get(app, COACHES), "Choose Ben")
    assert answer["path"] == DASHBOARD
    assert "We've reserved Ben for you" in answer["message"]
    assert PremiumMembership.objects.get(user=tester).status == "pending"

    # The app takes no money, so it does not ask for any.
    screen = _get(app, COACHES)
    [chosen] = _kind(screen, "card")
    assert chosen["title"] == "You've chosen Ben — payment pending."
    assert chosen["text"] == OUTSIDE

    answer = _tap(app, screen, "Cancel request")
    assert answer["path"] is None
    assert answer["message"].startswith("Your premium request has been cancelled.")
    assert PremiumMembership.objects.get(user=tester).status == "cancelled"
    assert _kind(_get(app, COACHES), "card") == []


@pytest.mark.parametrize("language", LANGUAGES)
def test_a_request_of_who_may_not_buy_yet(lea, ben, language):
    _pending(lea, ben)
    screen = _get(_app(lea), COACHES, language)
    _assert_page_says(lea, COACHES, screen, language)
    assert len(_kind(screen, "card")) == 1


def test_a_coach_who_cannot_be_chosen(tester, ben):
    app = _app(tester)
    screen = _get(app, COACHES)
    ben.is_away = True
    ben.save()
    answer = _tap(app, screen, "Choose Ben")
    assert answer["path"] is None
    assert "no longer available" in answer["message"]
    assert not PremiumMembership.objects.filter(user=tester).exists()

    assert _post(app, COACHES, {"coach": "x"}).status_code == 400
    assert _post(app, COACHES, {"coach": 9999}).status_code == 404


def test_nothing_to_choose(lea, prem, ben):
    """Before Premium opens, and for who has a coach."""
    assert _get(_app(lea), COACHES)["path"] == PREMIUM
    CrushConnectWaitlist.objects.create(user=prem, selected_as_tester=True)
    answer = _get(_app(prem), COACHES)
    assert answer == {
        "path": DASHBOARD,
        "message": "You already have a personal coach.",
    }


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("is_free", [True, False])
def test_a_founder_chooses_a_coach_or_waits(lea, ben, campaign, is_free, language):
    from crush_lu.services.founder_premium import start_founder_premium

    ben.accepting_premium = is_free
    ben.save()
    tier = campaign.tiers.filter(includes_coach_place=True).first()
    start_founder_premium(_contribution(lea, tier, "paid", "F1", "Lea"))
    app = _app(lea)
    screen = _get(app, COACHES, language)
    _assert_page_says(lea, COACHES, screen, language)
    assert bool(_kind(screen, "coach")) == is_free
    if is_free and language == "en":
        answer = _tap(app, screen, "Choose Ben")
        assert "Ben is now your personal coach" in answer["message"]


# --------------------------------------------------------------------------
# Membership and rewards
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("platform", ["android", "ios"])
@pytest.mark.parametrize("who", ["lea", "prem"])
def test_the_membership(who, platform, language, request):
    user = request.getfixturevalue(who)
    CrushProfile.objects.filter(user=user).update(
        referral_points=120, membership_tier="bronze"
    )
    screen = _get(_app(user, platform), MEMBERSHIP, language)
    _assert_page_says(
        user, MEMBERSHIP, screen, language, platform, but=_wallet_card(screen)
    )
    assert len(_kind(screen, "membership")) == 1
    assert "120" in _text(screen)
    assert ("Premium" in _text(screen)) == (platform == "android")


def test_premium_ends_and_goes_on_again(prem):
    app = _app(prem)
    screen = _get(app, MEMBERSHIP)
    answer = _tap(app, screen, "Cancel renewal")
    assert answer["path"] is None
    assert answer["message"].startswith("Your Premium will not renew.")

    screen = _get(app, MEMBERSHIP)
    assert "will not renew" in _text(screen)
    answer = _tap(app, screen, "Keep Premium")
    assert answer["message"] == "Your Premium will renew as before."
    assert "Cancel renewal" in _buttons(_get(app, MEMBERSHIP))

    PremiumMembership.objects.filter(user=prem).update(
        current_period_end=timezone.now() - timedelta(days=1)
    )
    assert "Your renewal payment is due." in _text(_get(app, MEMBERSHIP))
    assert _post(app, MEMBERSHIP, {"renewal": "x"}).status_code == 400


# --------------------------------------------------------------------------
# The founders' campaign
# --------------------------------------------------------------------------


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_campaign(lea, prem, campaign, language):
    tiers = list(campaign.tiers.all())
    _contribution(lea, tiers[1], "paid", "F1", "Lea")
    _contribution(
        prem, campaign.tiers.get(is_partner_tier=True), "paid", "F2", "Café Test"
    )
    screen = _get(_app(lea), FOUNDERS, language)
    outside = [block["text"] for block in _kind(screen, "card")][-1]
    _assert_page_says(lea, FOUNDERS, screen, language, but=(outside,))
    text = _text(screen)
    assert "Lea" in text and "Café Test" in text
    assert "Crush Test S.à r.l.-S, Luxembourg. VAT line for tests" in text
    if language == "en":
        assert outside == OUTSIDE


def test_the_campaign_before_it_starts(lea, campaign):
    campaign.starts_at = timezone.now() + timedelta(days=10)
    campaign.save()
    screen = _get(_app(lea), FOUNDERS)
    _assert_page_says(lea, FOUNDERS, screen)
    assert "Contributions open on" in _text(screen)


def test_only_staff_see_a_campaign_that_is_not_published(lea, campaign):
    campaign.is_published = False
    campaign.save()
    assert _app(lea).get(_address(FOUNDERS)).status_code == 404
    lea.is_staff = True
    lea.save()
    screen = _get(_app(lea), FOUNDERS)
    _assert_page_says(lea, FOUNDERS, screen)
    assert "Preview: only staff see this page" in _text(screen)


# --------------------------------------------------------------------------
# The iPhone app does not know Premium
# --------------------------------------------------------------------------


def test_the_iphone_app_has_no_premium(prem, ben, campaign, settings):
    settings.COACHING_OFFERS_ENABLED = True
    _offer([ben])
    app = _app(prem, "ios")
    assert "Premium" not in json.dumps(_get(app, COACHING))
    for path in (PREMIUM, COACHES):
        assert _get(app, path) == {"path": "/en/events/", "message": None}
    assert app.get(_address(FOUNDERS)).status_code == 404
    home = app.get("/api/app/v1/home/").json()
    assert [link["path"] for link in home["links"]] == [MEMBERSHIP]


@pytest.mark.parametrize("has_case", [True, False])
def test_the_iphone_app_helps_with_a_payment_from_the_website(tester, ben, has_case):
    if has_case:
        _recovery_case(tester, ben)
    else:
        _paid(tester, _pending(tester, ben))
    screen = _get(_app(tester, "ios"), MEMBERSHIP)
    if has_case:
        assert "REC-APP" in _text(screen)
    else:
        assert _buttons(screen)["Contact support"]["path"].endswith("/support/")


# --------------------------------------------------------------------------
# For the tests of the app itself
# --------------------------------------------------------------------------


def test_the_screens_the_app_is_tested_with_look_like_real_ones(
    tester, prem, ben, campaign, settings
):
    """See the test of the same name in ``test_member_app_screens.py``."""
    settings.COACHING_OFFERS_ENABLED = True
    offer = _offer([ben])
    _workshop()
    screens = {}

    def keep(name, user, path, *sent):
        app = _app(user)
        screens[name] = {
            "path": path,
            "screen": _get(app, path),
            "answers": [_post(app, path, data).json() for data in sent],
        }

    keep("coaching", prem, COACHING)
    keep("offer", prem, f"/en/coaching/{offer.pk}/")
    keep("premium", tester, PREMIUM)
    keep("coaches", tester, COACHES, {"coach": ben.pk})
    keep("membership", prem, MEMBERSHIP, {"renewal": "stop"})
    keep("founders", tester, FOUNDERS)

    file = APP_FIXTURES / "premium.json"
    if os.getenv("WRITE_APP_FIXTURES"):
        file.write_text(json.dumps(screens, indent=1, ensure_ascii=False) + "\n")
    assert _shape(json.loads(file.read_text())) == _shape(screens)
