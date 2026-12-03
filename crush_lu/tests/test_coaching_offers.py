"""Coaching offers on /coaching/: model, admin, listing and access.

Tom, 2026-11-29: staff create offers in the admin. 2026-11-30: several
coaches can give the same offer (coaches tick theirs in Coach Settings), and
only Premium members see Coaching. Everyone else gets the "coming in 2027"
teaser while COACHING_OFFERS_ENABLED is off, then a "part of Crush Premium"
page. Staff always see the offers. Workshops are events with the
``coaching_workshop`` type.

Literal ``/en/...`` paths; testserver resolves to crush.lu.
"""

import html
from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from crush_lu.models import CoachingOffer, EventRegistration, MeetupEvent
from crush_lu.models.profiles import UserDataConsent
from crush_lu.tests.test_crush_connect import _get_coach, _login_eligible, _make_user
from hub.models import OFFER_EVENT_TYPE_CHOICES

pytestmark = pytest.mark.urls("azureproject.urls_crush")

URL = "/en/coaching/"


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()


def _body(resp):
    assert resp.status_code == 200, resp.status_code
    return html.unescape(resp.content.decode())


WEEKLY_HOURS = [{"day": "tuesday", "start": "18:00", "end": "21:00", "label": ""}]


def _plan(coach, mode="hybrid", windows=WEEKLY_HOURS):
    """Give a coach a planning so members can book them for coaching."""
    coach.working_mode = mode
    coach.availability_windows = list(windows)
    coach.save(update_fields=["working_mode", "availability_windows"])
    return coach


def _offer(coaches=None, plan=True, **kwargs):
    defaults = {
        "title": "Profile review call",
        "description": "We look at your profile together.",
        "format": CoachingOffer.Format.VIDEO,
        "duration_minutes": 45,
        "price": Decimal("35.00"),
        "coach_share_percent": 60,
        "is_active": True,
    }
    defaults.update(kwargs)
    offer = CoachingOffer.objects.create(**defaults)
    coaches = coaches if coaches is not None else [_get_coach()]
    if plan:
        for coach in coaches:
            _plan(coach)
    offer.coaches.set(coaches)
    return offer


def _second_coach(first_name="Sarah", is_active=True):
    from crush_lu.models import CrushCoach

    user = User.objects.create_user(
        username=f"coach_{first_name.lower()}", first_name=first_name
    )
    return CrushCoach.objects.create(user=user, is_active=is_active)


def _premium_member(client, username="premium_member"):
    user = _make_user(username=username, premium=True)
    _login_eligible(client, user)
    return user


def _free_member(client, username="free_member"):
    user = _make_user(username=username, premium=False)
    _login_eligible(client, user)
    return user


def _workshop(**kwargs):
    defaults = {
        "title": "First date workshop",
        "description": "Small group, 90 minutes.",
        "event_type": "coaching_workshop",
        "date_time": timezone.now() + timedelta(days=7),
        "location": "Luxembourg",
        "address": "1 Test Street",
        "max_participants": 12,
        "registration_deadline": timezone.now() + timedelta(days=6),
        "is_published": True,
    }
    defaults.update(kwargs)
    return MeetupEvent.objects.create(**defaults)


@pytest.fixture
def offers_on(settings):
    settings.COACHING_OFFERS_ENABLED = True


class TestModel:
    def test_coach_share_amount(self):
        offer = CoachingOffer(price=Decimal("35.00"), coach_share_percent=60)
        assert offer.coach_share_amount == Decimal("21.00")

    def test_zero_price_is_free(self):
        assert CoachingOffer(price=Decimal("0")).is_free
        assert not CoachingOffer(price=Decimal("15")).is_free

    def test_workshop_is_an_event_type(self):
        assert ("coaching_workshop", "Coaching Workshop") in (
            MeetupEvent.EVENT_TYPE_CHOICES
        )

    def test_hub_offer_choices_stay_in_sync(self):
        assert OFFER_EVENT_TYPE_CHOICES == MeetupEvent.EVENT_TYPE_CHOICES


@pytest.mark.django_db
class TestModelValidation:
    def test_share_above_100_refused_by_validation(self):
        offer = CoachingOffer(title="x", coach_share_percent=101)
        with pytest.raises(ValidationError):
            offer.full_clean()

    def test_duration_out_of_range_refused_by_validation(self):
        offer = CoachingOffer(title="x", duration_minutes=5)
        with pytest.raises(ValidationError):
            offer.full_clean()

    def test_negative_price_refused_by_database(self):
        with pytest.raises(IntegrityError), transaction.atomic():
            _offer(price=Decimal("-1"))

    def test_visible_needs_active_offer_and_active_coach(self):
        shown = _offer(title="Shown")
        _offer(title="Switched off", is_active=False)
        inactive_coach = _second_coach("Away", is_active=False)
        _offer(title="Inactive coach", coaches=[inactive_coach])
        _offer(title="No coach", coaches=[])

        assert list(CoachingOffer.objects.visible()) == [shown]

    def test_offer_has_several_coaches_listed_once(self):
        offer = _offer(coaches=[_get_coach(), _second_coach()])

        assert offer.coaches.count() == 2
        assert list(CoachingOffer.objects.visible()) == [offer]


@pytest.mark.django_db
class TestCoachingPage:
    def test_members_keep_teaser_while_switched_off(self, client):
        _offer()
        body = _body(client.get(URL))

        assert "data-coaching-soon" in body
        assert "Profile review call" not in body

    def test_staff_preview_while_switched_off(self, client):
        _offer()
        staff = User.objects.create_user(
            username="staffer", password="pw12345!", is_staff=True
        )
        UserDataConsent.objects.filter(user=staff).update(crushlu_consent_given=True)
        client.force_login(staff)

        body = _body(client.get(URL))

        assert "data-coaching-offers" in body
        assert "data-coaching-staff-preview" in body
        assert "Profile review call" in body

    def test_free_member_sees_premium_page_when_switched_on(self, client, offers_on):
        _offer()
        _free_member(client)

        body = _body(client.get(URL))

        assert "data-coaching-premium-only" in body
        assert "Profile review call" not in body
        assert "/en/membership/" in body

    def test_anonymous_sees_premium_page_when_switched_on(self, client, offers_on):
        _offer()
        body = _body(client.get(URL))

        assert "data-coaching-premium-only" in body
        assert "Profile review call" not in body

    def test_premium_member_keeps_teaser_while_switched_off(self, client):
        _offer()
        _premium_member(client)

        body = _body(client.get(URL))

        assert "data-coaching-soon" in body
        assert "Profile review call" not in body

    def test_offers_listed_for_premium_when_switched_on(self, client, offers_on):
        _premium_member(client)
        _offer(title="Profile review call", price=Decimal("35.00"), sort_order=2)
        _offer(
            title="Free intro call",
            price=Decimal("0"),
            duration_minutes=15,
            sort_order=1,
        )
        _offer(title="Hidden offer", is_active=False)

        body = _body(client.get(URL))

        assert "data-coaching-offers" in body
        assert "data-coaching-staff-preview" not in body
        assert "Hidden offer" not in body
        assert body.index("Free intro call") < body.index("Profile review call")
        assert "€35" in body
        assert "Free" in body
        assert "15 min" in body
        assert "Choose a coach" in body

    def test_card_counts_coaches_and_links_to_offer(self, client, offers_on):
        _premium_member(client)
        offer = _offer(
            coaches=[
                _get_coach(),
                _second_coach("Sarah"),
                _second_coach("Gone", is_active=False),
            ]
        )

        body = _body(client.get(URL))

        assert body.count('data-coaching-offer="') == 1
        assert 'data-coaching-offer-coach-count="2"' in body
        assert "2 coaches offer this" in body
        assert f'href="/en/coaching/{offer.pk}/"' in body

    def test_card_with_one_coach_uses_singular(self, client, offers_on):
        _premium_member(client)
        _offer()

        body = _body(client.get(URL))

        assert "1 coach offers this" in body

    def test_upcoming_workshops_listed(self, client, offers_on):
        _premium_member(client)
        _workshop(title="First date workshop")
        _workshop(title="Past workshop", date_time=timezone.now() - timedelta(days=3))
        _workshop(title="Cancelled workshop", is_cancelled=True)
        _workshop(title="Draft workshop", is_published=False)
        _workshop(title="Ordinary mixer", event_type="mixer")

        body = _body(client.get(URL))

        assert "First date workshop" in body
        for hidden in (
            "Past workshop",
            "Cancelled workshop",
            "Draft workshop",
            "Ordinary mixer",
        ):
            assert hidden not in body

    def test_empty_state(self, client, offers_on):
        _premium_member(client)
        body = _body(client.get(URL))

        assert "No coaching sessions are open yet" in body
        assert "No workshop is planned right now" in body

    def test_german_page_renders(self, client, offers_on):
        _premium_member(client)
        _offer(price=Decimal("35.00"))
        body = _body(client.get("/de/coaching/"))

        assert "35 €" in body


@pytest.mark.django_db
class TestOfferDetailPage:
    def test_lists_every_available_coach(self, client, offers_on):
        _premium_member(client)
        sarah = _second_coach("Sarah")
        away = _second_coach("Away")
        away.is_away = True
        away.save(update_fields=["is_away"])
        gone = _second_coach("Gone", is_active=False)
        offer = _offer(coaches=[_get_coach(), sarah, away, gone])

        body = _body(client.get(f"/en/coaching/{offer.pk}/"))

        assert f'data-coaching-offer-detail="{offer.pk}"' in body
        assert "Choose your coach" in body
        assert f'data-coaching-offer-coach="{_get_coach().pk}"' in body
        assert f'data-coaching-offer-coach="{sarah.pk}"' in body
        assert f'data-coaching-offer-coach="{away.pk}"' not in body
        assert f'data-coaching-offer-coach="{gone.pk}"' not in body

    def test_free_member_is_sent_back_to_coaching(self, client, offers_on):
        offer = _offer()
        _free_member(client)

        resp = client.get(f"/en/coaching/{offer.pk}/")

        assert resp.status_code == 302
        assert resp["Location"].endswith("/coaching/")

    def test_switched_off_offer_is_404(self, client, offers_on):
        _premium_member(client)
        offer = _offer(is_active=False)

        assert client.get(f"/en/coaching/{offer.pk}/").status_code == 404

    def test_staff_preview_while_switched_off(self, client):
        offer = _offer()
        staff = User.objects.create_user(username="staff2", is_staff=True)
        UserDataConsent.objects.filter(user=staff).update(crushlu_consent_given=True)
        client.force_login(staff)

        body = _body(client.get(f"/en/coaching/{offer.pk}/"))

        assert "data-coaching-staff-preview" in body


@pytest.mark.django_db
def test_admin_changelist_and_add_form_render(client):
    admin = User.objects.create_superuser(
        username="coaching_admin", email="a@example.com", password="pw12345!"
    )
    client.force_login(admin)
    _offer()

    assert client.get("/crush-admin/crush_lu/coachingoffer/").status_code == 200
    assert client.get("/crush-admin/crush_lu/coachingoffer/add/").status_code == 200


@pytest.mark.django_db
class TestSeedCommand:
    def test_refused_off_staging(self, monkeypatch):
        from django.core.management import CommandError, call_command

        monkeypatch.setattr(
            "crush_lu.management.commands.seed_coaching_samples.playground_enabled",
            lambda: False,
        )
        with pytest.raises(CommandError):
            call_command("seed_coaching_samples")

    def test_seeds_idempotently(self, monkeypatch):
        from django.core.management import call_command

        monkeypatch.setattr(
            "crush_lu.management.commands.seed_coaching_samples.playground_enabled",
            lambda: True,
        )
        _plan(_get_coach())
        call_command("seed_coaching_samples")
        call_command("seed_coaching_samples")

        assert CoachingOffer.objects.visible().count() == 3
        assert CoachingOffer.objects.get(title="Free intro call").coaches.count() == 1
        assert CoachingOffer.objects.filter(price=0).count() == 1
        workshop = MeetupEvent.objects.get(event_type="coaching_workshop")
        assert workshop.is_published
        assert workshop.coaches.count() == 1

    def test_warns_about_coach_without_planning(self, monkeypatch):
        from io import StringIO

        from django.core.management import call_command

        monkeypatch.setattr(
            "crush_lu.management.commands.seed_coaching_samples.playground_enabled",
            lambda: True,
        )
        _plan(_get_coach(), mode="hybrid", windows=[])  # no weekly hours
        out = StringIO()
        call_command("seed_coaching_samples", stdout=out)

        assert "not listed on /coaching/ yet" in out.getvalue()
        assert CoachingOffer.objects.visible().count() == 0


@pytest.mark.django_db
class TestCoachSettings:
    def _coach_client(self, client):
        coach = _get_coach()
        coach.user.set_password("pw12345!")
        coach.user.save()
        UserDataConsent.objects.filter(user=coach.user).update(
            crushlu_consent_given=True
        )
        client.force_login(coach.user)
        return coach

    def _post(self, client, coach, offer_ids):
        return client.post(
            "/en/coach/settings/",
            {
                "working_mode": coach.working_mode,
                "max_active_reviews": coach.max_active_reviews,
                "coaching_offers_shown": "1",
                "coaching_offers": [str(pk) for pk in offer_ids],
            },
        )

    def test_coach_ticks_the_offers_they_give(self, client):
        coach = self._coach_client(client)
        given = _offer(title="Given", coaches=[])
        dropped = _offer(title="Dropped", coaches=[coach])
        switched_off = _offer(title="Switched off", is_active=False, coaches=[coach])

        body = _body(client.get("/en/coach/settings/"))
        assert "data-coach-coaching-offers" in body
        assert "Switched off" not in body

        resp = self._post(client, coach, [given.pk])
        assert resp.status_code == 302, resp.content[:500]

        assert coach in given.coaches.all()
        assert coach not in dropped.coaches.all()
        # Offers staff switched off are not on the form, so stay untouched.
        assert coach in switched_off.coaches.all()

    def test_other_coaches_are_kept(self, client):
        coach = self._coach_client(client)
        sarah = _second_coach()
        offer = _offer(coaches=[coach, sarah])

        self._post(client, coach, [])

        assert list(offer.coaches.all()) == [sarah]


@pytest.mark.django_db
def test_migration_copies_the_single_coach():
    """0310 moved each offer's coach into ``coaches`` (kept as legacy_coach)."""
    from importlib import import_module

    migration = import_module("crush_lu.migrations.0310_coaching_offer_many_coaches")
    from django.apps import apps

    coach = _get_coach()
    offer = CoachingOffer.objects.create(title="Old offer")
    CoachingOffer.objects.filter(pk=offer.pk).update(legacy_coach=coach)

    migration.copy_coach_to_coaches(apps, None)

    assert list(offer.coaches.all()) == [coach]


@pytest.mark.django_db
class TestCoachPlanning:
    """Planning coaches need weekly hours (Tom, 2026-11-30); spontaneous
    coaches give coaching by calling the member back (Tom, 2026-12-03)."""

    @pytest.mark.parametrize(
        "mode,windows,ready",
        [
            ("hybrid", WEEKLY_HOURS, True),
            ("booking", WEEKLY_HOURS, True),
            ("spontaneous", WEEKLY_HOURS, True),
            ("spontaneous", [], True),
            ("hybrid", [], False),
            ("booking", [], False),
        ],
    )
    def test_rule(self, mode, windows, ready):
        coach = _plan(_get_coach(), mode=mode, windows=windows)

        assert coach.has_coaching_planning is ready
        offer = _offer(coaches=[coach], plan=False)
        assert CoachingOffer.objects.visible().filter(pk=offer.pk).exists() is ready

    def test_spontaneous_coach_offered_with_callback(self, client, offers_on):
        sarah = _second_coach()
        offer = _offer(coaches=[_get_coach(), sarah])
        _plan(sarah, mode="spontaneous", windows=[])
        _premium_member(client)

        listing = _body(client.get(URL))
        detail = _body(client.get(f"/en/coaching/{offer.pk}/"))

        assert 'data-coaching-offer-coach-count="2"' in listing
        assert f'data-coaching-offer-coach="{sarah.pk}"' in detail
        assert detail.count("data-coaching-callback") == 1

    def test_hybrid_coach_without_hours_left_out(self, client, offers_on):
        sarah = _second_coach()
        offer = _offer(coaches=[_get_coach(), sarah])
        _plan(sarah, mode="hybrid", windows=[])
        _premium_member(client)

        listing = _body(client.get(URL))
        detail = _body(client.get(f"/en/coaching/{offer.pk}/"))

        assert 'data-coaching-offer-coach-count="1"' in listing
        assert f'data-coaching-offer-coach="{sarah.pk}"' not in detail

    @pytest.mark.parametrize(
        "mode,windows,notice",
        [
            ("spontaneous", [], "callback"),
            ("hybrid", [], "hours"),
            ("hybrid", WEEKLY_HOURS, None),
        ],
    )
    def test_coach_settings_explains_why_not_listed(
        self, client, mode, windows, notice
    ):
        _offer(plan=False)
        coach = _plan(_get_coach(), mode=mode, windows=windows)
        UserDataConsent.objects.filter(user=coach.user).update(
            crushlu_consent_given=True
        )
        client.force_login(coach.user)

        body = _body(client.get("/en/coach/settings/"))

        if notice == "callback":
            assert "data-coach-coaching-callback" in body
            assert "data-coach-coaching-not-ready" not in body
        elif notice:
            assert f'data-coach-coaching-not-ready="{notice}"' in body
        else:
            assert "data-coach-coaching-not-ready" not in body
            assert "data-coach-coaching-callback" not in body


@pytest.mark.django_db
class TestWorkshopsPremiumOnly:
    """Coaching workshops are Premium only, like 1:1 sessions (Tom, 2026-11-30)."""

    def test_hidden_from_event_list_for_free_member(self, client, offers_on):
        _workshop(title="Confident first dates")
        _free_member(client)

        body = _body(client.get("/en/events/"))

        assert "Confident first dates" not in body

    def test_listed_for_premium_member(self, client, offers_on):
        _workshop(title="Confident first dates")
        _premium_member(client)

        body = _body(client.get("/en/events/"))

        assert "Confident first dates" in body

    def test_detail_redirects_free_member_to_coaching(self, client, offers_on):
        event = _workshop()
        _free_member(client)

        resp = client.get(f"/en/events/{event.pk}/")

        assert resp.status_code == 302
        assert resp["Location"].endswith("/coaching/")

    def test_free_member_cannot_register(self, client, offers_on):
        event = _workshop()
        user = _free_member(client)

        resp = client.post(f"/en/events/{event.pk}/register/")

        assert resp.status_code == 302
        assert resp["Location"].endswith("/coaching/")
        assert not EventRegistration.objects.filter(event=event, user=user).exists()

    def test_not_in_sitemap(self):
        from crush_lu.sitemaps import CrushEventSitemap

        workshop = _workshop()
        assert workshop not in list(CrushEventSitemap().items())
