from datetime import timedelta
from io import BytesIO
from unittest.mock import Mock
from uuid import uuid4

import pytest
from allauth.account.models import EmailAddress
from django.contrib.auth.models import Permission
from django.core.exceptions import ImproperlyConfigured
from django.core.files.base import ContentFile
from django.core.files.storage import storages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client
from django.utils import timezone
from PIL import Image

from maxlooking.models import POLICY_VERSION, BlobRemoval, MaxLookingConsent, Photo
from maxlooking.photos import MAX_BYTES, key
from maxlooking.storage import PrivatePhotos

pytestmark = pytest.mark.django_db


@pytest.fixture
def store(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "maxlooking_private": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    }
    return storages["maxlooking_private"]


@pytest.fixture
def people(django_user_model):
    def make(name, staff=False, moderator=False, join=True):
        user = django_user_model.objects.create_user(
            name, email=f"{name}@example.org", is_staff=staff
        )
        EmailAddress.objects.create(
            user=user, email=user.email, verified=True, primary=True
        )
        if join:
            MaxLookingConsent.objects.create(user=user, policy_version=POLICY_VERSION)
        if moderator:
            user.user_permissions.add(
                Permission.objects.get(
                    content_type__app_label="maxlooking", codename="moderate_photo"
                )
            )
        client = Client(HTTP_HOST="maxlooking.lu")
        client.force_login(user)
        return user, client

    return make


def test_scheduled_removal_requires_bearer_post_and_opt_in(settings, store):
    client = Client(HTTP_HOST="crush.lu", enforce_csrf_checks=True)
    path = "/api/admin/maxlooking-deletions/"
    settings.ADMIN_API_KEY = "local-test"
    settings.MAXLOOKING_DELETION_RETRIES_ENABLED = False
    job = BlobRemoval.objects.create(photo_id=uuid4())
    auth = {"HTTP_AUTHORIZATION": "Bearer local-test"}
    assert client.get(path, **auth).status_code == 405
    assert client.post(path).status_code == 401
    assert client.post(path, **auth).json()["skipped"] is True
    assert BlobRemoval.objects.filter(pk=job.pk).exists()
    settings.MAXLOOKING_DELETION_RETRIES_ENABLED = True
    future = BlobRemoval.objects.create(
        photo_id=uuid4(), due=timezone.now() + timedelta(hours=1)
    )
    store.save(key(job.pk), ContentFile(b"test"))
    assert client.post(path, **auth).status_code == 200
    assert not store.exists(key(job.pk))
    assert not BlobRemoval.objects.filter(pk=job.pk).exists()
    assert BlobRemoval.objects.filter(pk=future.pk).exists()


def test_expired_sweep_budget_preserves_pending_work(store):
    from maxlooking.management.commands.retry_maxlooking_deletions import retry_due

    job = BlobRemoval.objects.create(photo_id=uuid4())
    store.save(key(job.pk), ContentFile(b"test"))
    assert retry_due(seconds=0)["processed"] == 0
    assert store.exists(key(job.pk))
    assert BlobRemoval.objects.filter(pk=job.pk).exists()


def test_scheduled_removal_reports_retry(settings, rf, store, monkeypatch):
    from crush_lu.api_admin_maxlooking import retry_deletions

    settings.ADMIN_API_KEY = "local-test"
    settings.MAXLOOKING_DELETION_RETRIES_ENABLED = True
    monkeypatch.setattr(store, "delete", Mock(side_effect=OSError()))
    job = BlobRemoval.objects.create(photo_id=uuid4())
    response = retry_deletions(rf.post("/", HTTP_AUTHORIZATION="Bearer local-test"))
    assert response.status_code == 503
    assert b'"rescheduled": 1' in response.content
    job.refresh_from_db()
    assert job.due > timezone.now()


def portrait(fmt="JPEG", size=(80, 50)):
    stream = BytesIO()
    exif = Image.Exif()
    exif[274] = 6
    exif[315] = "private-artist"
    Image.new("RGB", size, "blue").save(stream, fmt, exif=exif)
    return SimpleUploadedFile("original.jpg", stream.getvalue() + b"private-tail")


@pytest.fixture
def uploaded(store, people):
    owner, client = people("owner")
    response = client.post("/photos/", {"photo": portrait(), "ownership": "on"})
    assert response.status_code == 302
    photo = Photo.objects.get(owner=owner)
    return owner, client, photo, f"/photos/{photo.pk}/"


def test_gallery(uploaded, store):
    _, client, photo, path = uploaded
    assert photo.status == "pending"
    assert not BlobRemoval.objects.exists()
    assert store.exists(key(photo.pk))
    page = client.get("/photos/")
    assert path.encode() in page.content
    assert key(photo.pk).encode() not in page.content
    image = client.get(path)
    assert image.status_code == 200
    assert "no-store" in image["Cache-Control"]
    assert image["Content-Type"] == "image/jpeg"
    assert b"private-" not in image.content
    with Image.open(BytesIO(image.content)) as clean:
        assert clean.size == (50, 80)
        assert not clean.getexif()


def test_visibility(uploaded, people, store):
    _, client, photo, path = uploaded
    for name, staff, moderator in [
        ("member", False, False),
        ("staff", True, False),
        ("nonstaff", False, True),
    ]:
        _, other = people(name, staff, moderator)
        assert other.get(path).status_code == 404
        assert other.post(path + "delete/").status_code == 404
        assert other.get("/moderation/").status_code == 403
        assert (
            other.post(f"/moderation/{photo.pk}/", {"decision": "approve"}).status_code
            == 403
        )
    assert Client(HTTP_HOST="maxlooking.lu").get(path).status_code == 302
    assert client.get(path + "delete/").status_code == 405
    assert store.exists(key(photo.pk))
    assert client.get(path, HTTP_HOST="crush.lu").status_code != 200


@pytest.mark.parametrize("decision", ["approve", "privacy"])
def test_review(uploaded, people, decision):
    _, client, photo, path = uploaded
    mod, reviewer = people("moderator", True, True, False)
    assert path.encode() in reviewer.get("/moderation/").content
    assert reviewer.get(path).status_code == 200
    url = f"/moderation/{photo.pk}/"
    assert reviewer.post(url, {"decision": "other"}).status_code == 400
    assert reviewer.post(url, {"decision": decision}).status_code == 302
    assert reviewer.post(url, {"decision": decision}).status_code == 404
    assert reviewer.get(path).status_code == 404
    assert client.get(path).status_code == 200
    photo.refresh_from_db()
    assert photo.reviewed_by == mod and photo.reviewed_at
    assert photo.status == ("approved" if decision == "approve" else "rejected")
    assert photo.reason == ("" if decision == "approve" else decision)


def test_self_moderation(uploaded):
    owner, client, photo, path = uploaded
    owner.is_staff = owner.is_superuser = True
    owner.save()
    assert path.encode() not in client.get("/moderation/").content
    assert (
        client.post(f"/moderation/{photo.pk}/", {"decision": "approve"}).status_code
        == 404
    )


@pytest.mark.parametrize("action", ["delete", "withdraw", "account"])
def test_delete(uploaded, store, action, django_capture_on_commit_callbacks):
    owner, client, photo, path = uploaded
    with django_capture_on_commit_callbacks(execute=True):
        if action == "delete":
            assert client.post(path + "delete/").status_code == 302
        elif action == "withdraw":
            assert client.post("/withdraw/").status_code == 302
        else:
            owner.delete()
        assert not Photo.objects.exists()
        assert store.exists(key(photo.pk))
    assert not store.exists(key(photo.pk))
    assert not BlobRemoval.objects.exists()
    assert client.get(path).status_code != 200


def test_retry(uploaded, store, monkeypatch, django_capture_on_commit_callbacks):
    _, client, photo, path = uploaded
    with monkeypatch.context() as patch:
        patch.setattr(store, "delete", Mock(side_effect=OSError))
        with django_capture_on_commit_callbacks(execute=True):
            client.post(path + "delete/")
    assert client.get(path).status_code == 404
    assert BlobRemoval.objects.filter(pk=photo.pk).update(due=timezone.now()) == 1
    call_command("retry_maxlooking_deletions")
    assert not store.exists(key(photo.pk))
    assert not BlobRemoval.objects.exists()


def test_validation(people, store):
    _, client = people("visitor", join=False)
    assert (
        client.post("/photos/", {"photo": portrait(), "ownership": "on"}).url
        == "/consent/"
    )
    _, client = people("member")
    for upload in [
        SimpleUploadedFile("a.jpg", b"fake"),
        SimpleUploadedFile("a.jpg", b"x" * (MAX_BYTES + 1)),
        portrait("GIF"),
        portrait("PNG", (5000, 4100)),
    ]:
        response = client.post("/photos/", {"photo": upload, "ownership": "on"})
        assert response.status_code in (200, 413)
    client.post("/photos/", {"photo": portrait()})
    assert not Photo.objects.exists()
    assert not BlobRemoval.objects.exists()


def test_destination():
    private = PrivatePhotos("", "photos")
    with pytest.raises(ImproperlyConfigured):
        private.save("a.jpg", ContentFile(b"bytes"))
    with pytest.raises(NotImplementedError):
        private.url("a.jpg")
    private.verify_region = Mock()
    private.client = Mock()
    private.client.get_container_properties.return_value = {"public_access": "blob"}
    with pytest.raises(ImproperlyConfigured):
        private.save("a.jpg", ContentFile(b"bytes"))
    with pytest.raises(ImproperlyConfigured):
        private.open("a.jpg")
    private.client.upload_blob.assert_not_called()
    private.client.download_blob.assert_not_called()


def test_azure_boundary(monkeypatch):
    resource = "/subscriptions/1234/resourceGroups/demo/providers/Microsoft.Storage/storageAccounts/examplelu"
    storage = PrivatePhotos(resource, "photos")
    storage.credential = Mock()
    storage.client = Mock()
    storage.client.get_container_properties.return_value = {"public_access": None}
    arm = Mock()
    monkeypatch.setattr("maxlooking.storage.requests.get", arm)
    properties = {"primaryLocation": "luxembourg", "allowBlobPublicAccess": False}
    account = {
        "id": resource,
        "properties": properties,
        "location": "luxembourg",
        "sku": {"name": "Standard_LRS"},
    }
    arm.return_value.json.return_value = account
    for changes in (
        {"primaryLocation": "westeurope"},
        {"secondaryLocation": "northeurope"},
        {"allowBlobPublicAccess": True},
    ):
        account["properties"] = {**properties, **changes}
        with pytest.raises(ImproperlyConfigured):
            storage.save("photo.jpg", ContentFile(b"data"))
    account["properties"] = properties
    account["sku"]["name"] = "Standard_GRS"
    with pytest.raises(ImproperlyConfigured):
        storage.open("photo.jpg")
    storage.client.upload_blob.assert_not_called()
    storage.client.download_blob.assert_not_called()
    account["sku"]["name"] = "Standard_LRS"
    storage.save("photo.jpg", ContentFile(b"data"))
    assert storage.client.upload_blob.call_args.kwargs["overwrite"] is False
    storage.client.download_blob.return_value.readall.return_value = b"data"
    assert storage.open("photo.jpg").read() == b"data"
    storage.delete("photo.jpg")
    storage.client.delete_blob.assert_called_once_with(
        "photo.jpg", delete_snapshots="include"
    )


def test_disabled(people, settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "maxlooking_private": {
            "BACKEND": "maxlooking.storage.PrivatePhotos",
            "OPTIONS": {"resource_id": "", "container": "private"},
        },
    }
    _, client = people("offline")
    assert b"Uploads are paused" in client.get("/photos/").content
    client.post("/photos/", {"photo": portrait(), "ownership": "on"})
    assert not Photo.objects.exists()
    assert not BlobRemoval.objects.exists()


@pytest.mark.parametrize("fmt", ["WEBP", "PNG"])
def test_resize_and_quota(people, store, fmt):
    owner, client = people("uploader")
    client.post("/photos/", {"photo": portrait(fmt, (2300, 1600)), "ownership": "on"})
    photo = Photo.objects.get()
    with Image.open(store.open(key(photo.pk))) as result:
        assert result.format == "JPEG" and max(result.size) == 2048
        assert not result.getexif()
    Photo.objects.bulk_create([Photo(owner=owner) for _ in range(9)])
    response = client.post("/photos/", {"photo": portrait(), "ownership": "on"})
    assert b"limit is 10" in response.content
    assert Photo.objects.count() == 10
    assert not BlobRemoval.objects.exists()


def test_interrupted_upload(people, store, monkeypatch):
    _, client = people("interrupted")
    save = store.save

    def fail_after_write(*args):
        save(*args)
        raise OSError

    monkeypatch.setattr(store, "save", fail_after_write)
    response = client.post("/photos/", {"photo": portrait(), "ownership": "on"})
    assert b"storage is unavailable" in response.content
    assert not Photo.objects.exists()
    job = BlobRemoval.objects.get()
    assert store.exists(key(job.pk))
    BlobRemoval.objects.update(due=timezone.now())
    call_command("retry_maxlooking_deletions")
    assert not store.exists(key(job.pk))


def test_animated_and_disguised_files(people, store):
    _, client = people("animated")
    data = BytesIO()
    Image.new("RGB", (8, 8), "red").save(
        data, "PNG", save_all=True, append_images=[Image.new("RGB", (8, 8), "blue")]
    )
    for payload in (data.getvalue(), b"<svg></svg>"):
        upload = SimpleUploadedFile("test.png", payload, content_type="image/png")
        response = client.post("/photos/", {"photo": upload, "ownership": "on"})
        assert response.context["form"].has_error("photo")
    assert not Photo.objects.exists()


def test_rollback_keeps_blob(uploaded, store, django_capture_on_commit_callbacks):
    from django.db import transaction

    _, client, photo, path = uploaded
    with django_capture_on_commit_callbacks(execute=True), transaction.atomic():
        client.post(path + "delete/")
        transaction.set_rollback(True)
    assert store.exists(key(photo.pk))
    assert client.get(path).status_code == 200
    assert not BlobRemoval.objects.exists()


@pytest.mark.parametrize(
    "container", ["maxlooking-private", "maxlooking-private-staging"]
)
def test_luxembourg_extended_zone(monkeypatch, container):
    from maxlooking.config import PRODUCTION_RESOURCE_ID

    resource = PRODUCTION_RESOURCE_ID
    storage = PrivatePhotos(resource, container)
    storage.credential = Mock()
    storage.client = Mock()
    storage.client.get_container_properties.return_value = {"public_access": None}
    arm = Mock()
    monkeypatch.setattr("maxlooking.storage.requests.get", arm)
    zone = {"name": "luxembourg", "type": "EdgeZone"}
    properties = {
        "primaryLocation": "germanywestcentral",
        "allowBlobPublicAccess": True,
    }
    account = {
        "id": resource,
        "properties": properties,
        "location": "germanywestcentral",
        "extendedLocation": zone,
        "kind": "BlockBlobStorage",
        "sku": {"name": "Premium_LRS"},
    }
    for changes in (
        {"extendedLocation": None},
        {"extendedLocation": {**zone, "name": "other"}},
        {"extendedLocation": {**zone, "type": "Other"}},
        {"location": "westeurope"},
        {"kind": "StorageV2"},
        {"sku": {"name": "Standard_GRS"}},
        {"properties": {**properties, "primaryLocation": "westeurope"}},
    ):
        arm.return_value.json.return_value = {**account, **changes}
        with pytest.raises(ImproperlyConfigured):
            storage.save("photo.jpg", ContentFile(b"data"))
    storage.client.upload_blob.assert_not_called()
    arm.return_value.json.return_value = account
    storage.container = "crush-lu-private"
    with pytest.raises(ImproperlyConfigured):
        storage.verify_region()
    storage.container = container
    storage.save("photo.jpg", ContentFile(b"data"))
    storage.client.upload_blob.assert_called_once()
    for access in ({"public_access": "blob"}, {"public_access": "container"}, {}):
        storage.client.get_container_properties.return_value = access
        with pytest.raises(ImproperlyConfigured):
            storage.open("photo.jpg")
        with pytest.raises(ImproperlyConfigured):
            storage.save("another.jpg", ContentFile(b"data"))
    storage.client.upload_blob.assert_called_once()
    storage.client.download_blob.assert_not_called()


def test_storage_slot_defaults(monkeypatch):
    from maxlooking.config import photo_storage

    monkeypatch.delenv("MAXLOOKING_LU_RESOURCE_ID", raising=False)
    monkeypatch.delenv("MAXLOOKING_LU_CONTAINER", raising=False)
    for environment in (None, "staging", "development", ""):
        assert not PrivatePhotos(**photo_storage(environment)["OPTIONS"]).configured
    backend = PrivatePhotos(**photo_storage("production")["OPTIONS"])
    assert backend.configured
    assert backend.container == "maxlooking-private"
    assert backend.resource_id.endswith(
        "/resourceGroups/rg-lux-ez/providers/Microsoft.Storage/storageAccounts/mediacrushlux"
    )
    backend.credential = Mock(spec=["get_token"])
    assert backend.client.account_name == "mediacrushlux"
    monkeypatch.setenv("MAXLOOKING_LU_RESOURCE_ID", "")
    assert not PrivatePhotos(**photo_storage("production")["OPTIONS"]).configured


def test_shared_erasure(
    uploaded, people, store, django_capture_on_commit_callbacks, monkeypatch
):
    from crush_lu.views_account import delete_crushlu_profile_only, delete_full_account

    monkeypatch.setattr(
        "crush_lu.storage.delete_user_storage", Mock(return_value=(True, 0))
    )
    owner, _, photo, _ = uploaded
    other, _ = people("other")
    reviewed = Photo.objects.create(owner=other, reviewed_by=owner, status="approved")
    delete_crushlu_profile_only(owner)
    assert Photo.objects.filter(pk=photo.pk).exists()
    assert MaxLookingConsent.objects.filter(user=owner).exists()
    with django_capture_on_commit_callbacks(execute=True):
        delete_full_account(owner)
    assert not Photo.objects.filter(pk=photo.pk).exists()
    assert not MaxLookingConsent.objects.filter(user=owner).exists()
    assert not store.exists(key(photo.pk))
    reviewed.refresh_from_db()
    assert reviewed.reviewed_by is None


def test_demo_is_separate_from_private_gallery(uploaded):
    owner, client, photo, path = uploaded
    demo = client.get("/demo/")
    assert demo.status_code == 200
    assert path.encode() not in demo.content
    assert key(photo.pk).encode() not in demo.content
    assert owner.email.encode() not in demo.content
    assert b"maxlooking/demo.js" not in client.get("/photos/").content
    assert b"maxlooking/demo.js" not in client.get("/profile/").content
