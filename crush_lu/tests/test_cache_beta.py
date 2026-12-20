"""The production pilot is an explicit, idempotent and unpublished admin draft."""

from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.test import Client
from django.utils import timezone

from crush_lu.models import EventRegistration, MeetupEvent
from crush_lu.models.crush_cache import CacheHunt
from crush_lu.services.cache_beta import prepare_beta
from crush_lu.tests.test_cache_christmas_command import _form_token
from crush_lu.tests.test_crush_cache import _grant_consent

ADMIN = "/crush-admin/crush_lu/cachehunt/"
CREATE = ADMIN + "christmas-beta/"


@pytest.fixture
def beta_admin(settings, coach_user, monkeypatch):
    monkeypatch.setenv("DJANGO_ENV", "production")
    settings.ROOT_URLCONF = "azureproject.urls_crush"
    settings.CRUSH_CACHE_ENABLED = False
    user, coach = coach_user
    user.is_staff = user.is_superuser = True
    user.save(update_fields=["is_staff", "is_superuser"])
    _grant_consent(user)
    return user, coach


def test_create_admin_beta_and_verify_unpublished_draft(beta_admin, mailoutbox):
    user, coach = beta_admin
    browser = Client(enforce_csrf_checks=True, HTTP_HOST="crush.lu")
    browser.force_login(user)
    response = browser.get(ADMIN)
    assert response.status_code == 200
    token = _form_token(response, CREATE)
    assert browser.get(CREATE).status_code == 405
    assert browser.post(CREATE).status_code == 403
    when = timezone.localtime().replace(
        hour=15, minute=0, second=0, microsecond=0
    ) + timedelta(days=7)
    for _ in range(2):
        response = browser.post(
            CREATE,
            {
                "csrfmiddlewaretoken": token,
                "starts_at": when.strftime("%Y-%m-%d %H:%M"),
            },
        )
        assert response.status_code == 302
        hunt = CacheHunt.objects.get(production_beta=True)
        assert (
            response.url == f"/crush-admin/crush_lu/meetupevent/{hunt.event_id}/change/"
        )
        assert browser.get(response.url).status_code == 200
    assert CREATE.encode() not in browser.get(ADMIN).content
    assert MeetupEvent.objects.filter(event_type="crush_cache").count() == 1
    event = hunt.event
    assert event.date_time == when
    assert event.duration_minutes == 90
    assert event.registration_deadline == when - timedelta(hours=1)
    assert not event.is_published and not event.is_private_invitation
    assert event.profile_requirement == "approved" and event.registration_fee == 0
    assert event.max_participants == 8 and event.coaches.get() == coach
    assert not event.unmet_publish_requirements(as_published=True)
    assert all(getattr(event, f"description_{lang}") for lang in ("fr", "en", "de"))
    assert not EventRegistration.objects.filter(event=event).exists()
    assert not mailoutbox
    assert (
        hunt.status == "draft" and hunt.rotation_mode and not hunt.memberships.exists()
    )
    assert hunt.stations.count() == 4 and hunt.teams.count() == 2
    assert [s.challenges.count() for s in hunt.ordered_stations()] == [2, 2, 2, 1]
    dashboard = browser.get(f"/fr/events/{event.pk}/cache/coach/")
    assert dashboard.status_code == 200
    assert b'data-read-only="true"' in dashboard.content
    assert b"/cache/coach/start/" not in dashboard.content
    visitor = Client(HTTP_HOST="crush.lu")
    assert visitor.get(f"/fr/events/{event.pk}/").status_code == 404
    assert event.title_fr.encode() not in visitor.get("/fr/events/").content


@pytest.mark.parametrize("reason", ["non_admin", "inactive", "staging"])
def test_scoped_admin_only(beta_admin, reason, monkeypatch):
    user, coach = beta_admin
    if reason == "non_admin":
        user.is_superuser = False
    elif reason == "inactive":
        coach.is_active = False
        coach.save(update_fields=["is_active"])
    else:
        monkeypatch.setenv("DJANGO_ENV", "staging")
    with pytest.raises(PermissionDenied):
        prepare_beta(user, timezone.now() + timedelta(days=7))
    assert not CacheHunt.objects.exists()
    assert not MeetupEvent.objects.filter(event_type="crush_cache").exists()


def test_singleton_constraint_and_retry_preserve_edits(beta_admin, sample_event):
    user, _ = beta_admin
    when = timezone.now() + timedelta(days=7)
    first, created = prepare_beta(user, when)
    assert created
    first.event.location = "Coach adjustment"
    first.event.save(update_fields=["location"])
    duplicate, created = prepare_beta(user, when + timedelta(days=3))
    assert not created and duplicate == first
    assert duplicate.event.location == "Coach adjustment"
    with pytest.raises(IntegrityError), transaction.atomic():
        CacheHunt.objects.create(
            event=sample_event, title="Another", created_by=user, production_beta=True
        )
