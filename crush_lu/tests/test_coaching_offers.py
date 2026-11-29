"""Coaching offers on /coaching/, step 1: model, admin and the listing.

Tom, 2026-11-29: staff create offers in the admin, one coach at a time.
Members keep the "coming in 2027" teaser until COACHING_OFFERS_ENABLED is on;
staff see the offers page before that so they can check it. Workshops are
events with the ``coaching_workshop`` type.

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

from crush_lu.models import CoachingOffer, MeetupEvent
from crush_lu.models.profiles import UserDataConsent
from crush_lu.tests.test_crush_connect import _get_coach
from hub.models import OFFER_EVENT_TYPE_CHOICES

pytestmark = pytest.mark.urls("azureproject.urls_crush")

URL = "/en/coaching/"


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()


def _body(resp):
    assert resp.status_code == 200, resp.status_code
    return html.unescape(resp.content.decode())


def _offer(**kwargs):
    defaults = {
        "coach": _get_coach(),
        "title": "Profile review call",
        "description": "We look at your profile together.",
        "format": CoachingOffer.Format.VIDEO,
        "duration_minutes": 45,
        "price": Decimal("35.00"),
        "coach_share_percent": 60,
        "is_active": True,
    }
    defaults.update(kwargs)
    return CoachingOffer.objects.create(**defaults)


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
        offer = CoachingOffer(coach=_get_coach(), title="x", coach_share_percent=101)
        with pytest.raises(ValidationError):
            offer.full_clean()

    def test_duration_out_of_range_refused_by_validation(self):
        offer = CoachingOffer(coach=_get_coach(), title="x", duration_minutes=5)
        with pytest.raises(ValidationError):
            offer.full_clean()

    def test_negative_price_refused_by_database(self):
        with pytest.raises(IntegrityError), transaction.atomic():
            _offer(price=Decimal("-1"))

    def test_visible_needs_active_offer_and_active_coach(self):
        shown = _offer(title="Shown")
        _offer(title="Switched off", is_active=False)
        other_user = User.objects.create_user(username="away_coach")
        from crush_lu.models import CrushCoach

        inactive_coach = CrushCoach.objects.create(user=other_user, is_active=False)
        _offer(title="Inactive coach", coach=inactive_coach)

        assert list(CoachingOffer.objects.visible()) == [shown]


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

    def test_offers_listed_when_switched_on(self, client, offers_on):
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
        assert "Booking opens soon" in body

    def test_anonymous_sees_coach_initial_not_private_photo(self, client, offers_on):
        coach = _get_coach()
        coach.photo = "coaches/test.jpg"
        coach.save(update_fields=["photo"])
        _offer(coach=coach)

        body = _body(client.get(URL))

        assert f"/media/coach/{coach.id}/" not in body

    def test_upcoming_workshops_listed(self, client, offers_on):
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
        body = _body(client.get(URL))

        assert "No coaching sessions are open yet" in body
        assert "No workshop is planned right now" in body

    def test_german_page_renders(self, client, offers_on):
        _offer(price=Decimal("35.00"))
        body = _body(client.get("/de/coaching/"))

        assert "35 €" in body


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
        _get_coach()
        call_command("seed_coaching_samples")
        call_command("seed_coaching_samples")

        assert CoachingOffer.objects.visible().count() == 3
        assert CoachingOffer.objects.filter(price=0).count() == 1
        workshop = MeetupEvent.objects.get(event_type="coaching_workshop")
        assert workshop.is_published
        assert workshop.coaches.count() == 1
