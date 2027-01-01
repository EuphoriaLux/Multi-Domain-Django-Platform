"""Coach photo → Microsoft 365 profile photo (services/coach_microsoft_photo.py)."""

import io
from types import SimpleNamespace
from unittest import mock

import pytest
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import InMemoryStorage
from django.db import IntegrityError, transaction
from PIL import Image

from crush_lu.models import CrushCoach
from crush_lu.services import coach_microsoft_photo as sync
from crush_lu.services.graph_contacts import GraphContactsService

pytestmark = pytest.mark.django_db


def _image(size=(900, 1200), fmt="WEBP", mode="RGB"):
    out = io.BytesIO()
    Image.new(mode, size, "red" if mode == "RGB" else (0, 0, 0, 0)).save(out, fmt)
    return out.getvalue()


@pytest.fixture(autouse=True)
def storage(monkeypatch):
    memory = InMemoryStorage()
    monkeypatch.setattr(CrushCoach._meta.get_field("photo"), "storage", memory)
    return memory


@pytest.fixture
def graph(monkeypatch):
    """Graph answers 200; the calls are recorded, nothing leaves the process."""
    monkeypatch.setattr(GraphContactsService, "get_access_token", lambda self: "t")
    with mock.patch("requests.request") as request:
        request.return_value = SimpleNamespace(status_code=200, headers={})
        yield request


def _coach(name="alex", account="Alex@crush.lu", photo=True, **extra):
    user = get_user_model().objects.create_user(name, f"{name}@gmail.com", "x")
    coach = CrushCoach(user=user, microsoft_account=account, **extra)
    if photo:
        coach.photo.save("a.webp", ContentFile(_image()), save=False)
    coach.save()
    return coach


def test_uploads_a_square_jpeg_to_the_named_account_once(graph):
    coach = _coach()
    assert sync.sync_coach_photo(coach) == (sync.UPLOADED, "")

    method, url = graph.call_args.args
    assert method == "put"
    assert url.endswith("/v1.0/users/Alex@crush.lu/photo/$value")
    assert graph.call_args.kwargs["headers"]["Content-Type"] == "image/jpeg"
    with Image.open(io.BytesIO(graph.call_args.kwargs["data"])) as sent:
        assert (sent.format, sent.size) == ("JPEG", (648, 648))

    coach.refresh_from_db()
    assert sync.sync_coach_photo(coach) == (sync.UNCHANGED, "")
    assert graph.call_count == 1


def test_new_photo_or_new_account_uploads_again(graph):
    coach = _coach()
    sync.sync_coach_photo(coach)
    coach.photo.save("b.webp", ContentFile(_image()), save=True)
    assert sync.sync_coach_photo(coach)[0] == sync.UPLOADED
    coach.microsoft_account = "other@crush.lu"
    assert sync.sync_coach_photo(coach)[0] == sync.UPLOADED


def test_transparent_photo_gets_a_white_background():
    with Image.open(io.BytesIO(sync._square_jpeg(_image(fmt="PNG", mode="RGBA")))) as i:
        assert i.getpixel((5, 5)) == (255, 255, 255)


@pytest.mark.parametrize(
    "fields", [{"account": ""}, {"photo": False}, {"is_active": False}]
)
def test_skips_coaches_that_cannot_sync(graph, fields):
    assert sync.sync_coach_photo(_coach(**fields))[0] == sync.SKIPPED
    graph.assert_not_called()


def test_refused_upload_is_reported_and_stays_pending(graph):
    graph.return_value.status_code = 403
    coach = _coach()
    outcome, reason = sync.sync_coach_photo(coach)
    assert outcome == sync.FAILED and "ProfilePhoto.ReadWrite.All" in reason
    coach.refresh_from_db()
    assert sync.needs_sync(coach)


def test_one_broken_photo_does_not_stop_the_nightly_pass(graph, storage):
    broken = _coach()
    storage.delete(broken.photo.name)
    _coach("david", "David@crush.lu")
    _coach("wesley", "")
    stats = sync.sync_all_coach_photos()
    assert (stats[sync.UPLOADED], stats[sync.FAILED]) == (1, 1)


def test_saving_a_coach_syncs_only_when_enabled(
    graph, django_capture_on_commit_callbacks
):
    enabled = "crush_lu.services.graph_contacts.is_sync_enabled"
    with django_capture_on_commit_callbacks(execute=True):
        coach = _coach()
    graph.assert_not_called()

    with mock.patch(enabled, return_value=True):
        with django_capture_on_commit_callbacks(execute=True):
            coach.save()
        assert graph.call_count == 1
        with django_capture_on_commit_callbacks(execute=True):
            coach.save()
        assert graph.call_count == 1


def test_two_coaches_cannot_share_an_account():
    _coach()
    with pytest.raises(IntegrityError), transaction.atomic():
        _coach("david", "alex@crush.lu")


def test_admin_action_reports_each_coach(graph, admin_client):
    coach = _coach()
    with mock.patch(
        "crush_lu.services.graph_contacts.is_sync_enabled", return_value=True
    ):
        response = admin_client.post(
            "/crush-admin/crush_lu/crushcoach/",
            {"action": "send_photo_to_microsoft", "_selected_action": [coach.pk]},
            HTTP_HOST="crush.lu",
            follow=True,
        )
    assert response.status_code == 200
    assert graph.call_count == 1
    assert b"uploaded" in response.content
