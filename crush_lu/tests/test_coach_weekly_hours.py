"""Coach Settings: weekly hours (availability windows), reworked 2026-11-30.

The same windows serve verification calls and coaching sessions (Tom). The
section shows a Monday-to-Sunday week, adds the same hours to several days at
once, edits a window in place, offers an undo after a remove and warns when
coaching sessions can't fit.

Literal ``/en/...`` paths; testserver resolves to crush.lu.
"""

import html

import pytest
from django.core.cache import cache

from crush_lu.models import CoachingOffer
from crush_lu.models.profiles import UserDataConsent
from crush_lu.tests.test_crush_connect import _get_coach

pytestmark = pytest.mark.urls("azureproject.urls_crush")

ADD = "/en/coach/settings/availability/add/"
SETTINGS = "/en/coach/settings/"


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()


@pytest.fixture
def coach(client):
    coach = _get_coach()
    coach.availability_windows = []
    coach.save(update_fields=["availability_windows"])
    UserDataConsent.objects.filter(user=coach.user).update(crushlu_consent_given=True)
    client.force_login(coach.user)
    return coach


def _text(resp):
    return html.unescape(resp.content.decode())


@pytest.mark.django_db
class TestAdd:
    def test_same_hours_on_several_days(self, client, coach):
        resp = client.post(
            ADD,
            {
                "days": ["monday", "wednesday", "friday"],
                "start": "18:00",
                "end": "21:00",
            },
        )

        assert resp.status_code == 200
        coach.refresh_from_db()
        assert [w["day"] for w in coach.availability_windows] == [
            "monday",
            "wednesday",
            "friday",
        ]
        body = _text(resp)
        assert "data-weekly-hours-saved" in body
        assert "9 h per week" in body

    def test_no_day_is_refused(self, client, coach):
        resp = client.post(ADD, {"start": "18:00", "end": "21:00"})

        assert resp.status_code == 400
        assert "at least one day" in resp.content.decode()

    def test_overlap_on_one_day_adds_nothing(self, client, coach):
        coach.availability_windows = [
            {"day": "tuesday", "start": "19:00", "end": "20:00", "label": ""}
        ]
        coach.save(update_fields=["availability_windows"])

        resp = client.post(
            ADD, {"days": ["monday", "tuesday"], "start": "18:00", "end": "21:00"}
        )

        assert resp.status_code == 400
        assert "Tuesday" in resp.content.decode()
        coach.refresh_from_db()
        assert len(coach.availability_windows) == 1

    def test_single_day_field_still_works(self, client, coach):
        """The undo after a remove posts ``day``, not ``days``."""
        resp = client.post(ADD, {"day": "sunday", "start": "10:00", "end": "11:30"})

        assert resp.status_code == 200
        coach.refresh_from_db()
        assert coach.availability_windows[0]["day"] == "sunday"
        assert "1 h 30 min per week" in _text(resp)


@pytest.mark.django_db
class TestEditAndRemove:
    def _two_windows(self, coach):
        coach.availability_windows = [
            {"day": "monday", "start": "18:00", "end": "20:00", "label": ""},
            {"day": "monday", "start": "20:30", "end": "22:00", "label": "Late"},
        ]
        coach.save(update_fields=["availability_windows"])

    def test_edit_changes_hours_in_place(self, client, coach):
        self._two_windows(coach)

        resp = client.post(
            "/en/coach/settings/availability/0/update/",
            {"start": "17:00", "end": "19:00", "label": "Early"},
        )

        assert resp.status_code == 200
        coach.refresh_from_db()
        assert coach.availability_windows[0] == {
            "day": "monday",
            "start": "17:00",
            "end": "19:00",
            "label": "Early",
        }

    def test_edit_refuses_overlap(self, client, coach):
        self._two_windows(coach)

        resp = client.post(
            "/en/coach/settings/availability/0/update/",
            {"start": "18:00", "end": "21:00"},
        )

        assert resp.status_code == 400
        coach.refresh_from_db()
        assert coach.availability_windows[0]["end"] == "20:00"

    def test_remove_offers_undo(self, client, coach):
        self._two_windows(coach)

        resp = client.post("/en/coach/settings/availability/1/remove/")

        body = _text(resp)
        assert "data-weekly-hours-undo" in body
        assert '"start": "20:30"' in body
        coach.refresh_from_db()
        assert len(coach.availability_windows) == 1


@pytest.mark.django_db
class TestPage:
    def test_week_view_with_translated_days(self, client, coach):
        coach.availability_windows = [
            {"day": "tuesday", "start": "18:00", "end": "21:00", "label": ""}
        ]
        coach.save(update_fields=["availability_windows"])

        body = _text(client.get("/de/coach/settings/"))

        assert "data-weekly-hours" in body
        assert 'data-weekly-hours-day="monday"' in body
        assert "Dienstag" in body

    def test_warns_when_coaching_coach_has_no_hours(self, client, coach):
        offer = CoachingOffer.objects.create(title="Intro", is_active=True)
        offer.coaches.add(coach)

        body = _text(client.get(SETTINGS))

        assert 'data-weekly-hours-warning="none"' in body

    def test_warns_about_window_shorter_than_session(self, client, coach):
        offer = CoachingOffer.objects.create(
            title="First date coaching", duration_minutes=60, is_active=True
        )
        offer.coaches.add(coach)
        coach.availability_windows = [
            {"day": "monday", "start": "18:00", "end": "18:30", "label": ""},
            {"day": "tuesday", "start": "18:00", "end": "20:00", "label": ""},
        ]
        coach.save(update_fields=["availability_windows"])

        body = _text(client.get(SETTINGS))

        assert body.count('data-weekly-hours-warning="short"') == 1
        assert "First date coaching" in body

    def test_no_warning_without_coaching_offers(self, client, coach):
        body = _text(client.get(SETTINGS))

        assert "data-weekly-hours-warning" not in body
