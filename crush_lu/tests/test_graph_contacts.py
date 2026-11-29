"""
Tests for the Outlook contact sync (crush_lu/services/graph_contacts.py).

This sync writes to a live shared mailbox and has a destructive delete path, so
it had no business being untested. The invariants pinned here are the ones that
fail *silently* in production -- nothing raises, the sync reports success, and
the contact is simply wrong or absent from caller ID:

1. mobilePhone must reach Outlook in strict E.164. Outlook/Teams caller-ID
   lookup only matches '+' followed by digits; CrushProfile's own validator
   permits spaces and dashes, and LuxID writes bypass the form that strips
   them. A '+352 621 123 456' contact syncs "successfully" and never matches.
2. Stored contact IDs must be immutable IDs. A default Outlook ID changes when
   the item moves container; the stale ID then 404s and the next sync creates a
   duplicate contact rather than updating the existing one.
3. Bulk delete must not touch contacts it did not create. noreply@crush.lu is a
   shared mailbox and the delete path is reachable over HTTP.
4. Photos must not be re-uploaded when unchanged -- Exchange caps a mailbox at
   150 MB of writes per 5 minutes, and photos are the only large payload here.
5. 429 backoff must be bounded, because these calls run on the web request
   thread via post_save.
"""

from datetime import date
from types import SimpleNamespace
from unittest import mock

import pytest

from crush_lu.services import graph_contacts
from crush_lu.services.graph_contacts import (
    CRUSH_CATEGORY,
    IMMUTABLE_ID_PREFER,
    GraphContactsService,
    normalize_e164,
)


def _response(status_code=200, json_data=None, headers=None):
    """Build a stand-in for a requests.Response."""
    return SimpleNamespace(
        status_code=status_code,
        headers=headers or {},
        text="",
        json=lambda: json_data if json_data is not None else {},
    )


# The root conftest installs an autouse `disable_outlook_sync` fixture that
# stubs these four methods out for every test in the suite, so nothing can ever
# reach the live shared mailbox by accident. That guard stays; this module is
# the one place that needs the real implementations back, so it captures them
# at import time (before any patching) and restores them per-test.
_REAL_METHODS = {
    name: getattr(GraphContactsService, name)
    for name in ("create_contact", "update_contact", "delete_contact", "sync_profile")
}


@pytest.fixture
def service(disable_outlook_sync, monkeypatch):
    """A service with credentials stubbed and token acquisition short-circuited.

    Depends on disable_outlook_sync so it is guaranteed to run *after* the
    global stubs are installed, then puts the real methods back for this test
    only. Network access is still impossible -- every test here patches
    requests.request.
    """
    for name, func in _REAL_METHODS.items():
        monkeypatch.setattr(GraphContactsService, name, func)

    svc = GraphContactsService.__new__(GraphContactsService)
    svc.tenant_id = "tenant"
    svc.client_id = "client"
    svc.client_secret = "secret"
    svc.mailbox = "noreply@crush.lu"
    svc.retry_budget = graph_contacts.MAX_RETRY_SLEEP_TOTAL
    svc.get_access_token = lambda: "token"
    return svc


# ---------------------------------------------------------------------------
# E.164 normalization
# ---------------------------------------------------------------------------


class TestNormalizeE164:
    """Caller ID matches only on E.164. Anything else is a silent no-match."""

    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("+352621123456", "+352621123456"),
            ("+352 621 123 456", "+352621123456"),
            ("+352-621-123-456", "+352621123456"),
            ("+352 (621) 123.456", "+352621123456"),
            ("00352621123456", "+352621123456"),
            ("  +352 621 123 456  ", "+352621123456"),
        ],
    )
    def test_normalizes_accepted_formats(self, raw, expected):
        assert normalize_e164(raw) == expected

    @pytest.mark.parametrize(
        "raw",
        [
            "",
            None,
            "621123456",  # no country code / no '+'
            "352621123456",  # digits only, ambiguous
            "+0352621123456",  # E.164 country codes never start with 0
            "+35262",  # too short
            "+3526211234567890123",  # more than 15 digits
            "not a phone",
        ],
    )
    def test_rejects_unusable_input(self, raw):
        assert normalize_e164(raw) is None


# ---------------------------------------------------------------------------
# Contact payload
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestBuildContactPayload:
    @pytest.fixture
    def profile(self, django_user_model):
        from crush_lu.models import CrushProfile

        user = django_user_model.objects.create_user(
            username="payload@crush.lu",
            email="payload@crush.lu",
            first_name="Ada",
            last_name="Lovelace",
        )
        return CrushProfile.objects.create(
            user=user,
            date_of_birth=date(1995, 5, 15),
            gender="F",
            location="Luxembourg City",
            is_approved=True,
            phone_number="+352 621 123 456",
        )

    def test_mobile_phone_is_normalized_to_e164(self, service, profile):
        """A DB value with spaces is valid per the model validator, and would
        never match an inbound call if forwarded to Outlook verbatim."""
        payload = service._build_contact_payload(profile)

        assert payload["mobilePhone"] == "+352621123456"

    def test_unnormalizable_phone_clears_the_number(self, service, profile):
        """Explicit null, not an omitted key. Graph PATCH is a merge, so
        omitting mobilePhone would leave the previously synced number live --
        and caller ID would keep resolving a number this member no longer has,
        which by then may belong to somebody else."""
        profile.phone_number = "621123456"

        payload = service._build_contact_payload(profile)

        assert "mobilePhone" in payload
        assert payload["mobilePhone"] is None

    def test_blank_phone_also_clears_rather_than_omitting(self, service, profile):
        profile.phone_number = ""

        payload = service._build_contact_payload(profile)

        assert payload["mobilePhone"] is None

    def test_contact_is_stamped_with_the_crush_category(self, service, profile):
        """The category is the only thing that distinguishes our rows from a
        human's contacts in the shared mailbox; the bulk delete filters on it."""
        payload = service._build_contact_payload(profile)

        assert payload["categories"] == [CRUSH_CATEGORY]

    def test_identity_fields_are_mapped(self, service, profile):
        payload = service._build_contact_payload(profile)

        assert payload["givenName"] == "Ada"
        assert payload["surname"] == "Lovelace"
        assert payload["emailAddresses"][0]["address"] == "payload@crush.lu"
        assert "(Crush.lu)" in payload["displayName"]


# ---------------------------------------------------------------------------
# Immutable IDs
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestImmutableIds:
    @pytest.fixture
    def profile(self, django_user_model):
        from crush_lu.models import CrushProfile

        user = django_user_model.objects.create_user(
            username="immutable@crush.lu",
            email="immutable@crush.lu",
            first_name="Grace",
            last_name="Hopper",
        )
        return CrushProfile.objects.create(
            user=user,
            date_of_birth=date(1990, 1, 1),
            gender="F",
            is_approved=True,
            phone_number="+352621999999",
        )

    def test_create_requests_an_immutable_id(self, service, profile):
        """Without this header Outlook returns an ID that changes when the
        contact moves folder, orphaning the row and duplicating the contact."""
        with mock.patch(
            "requests.request", return_value=_response(201, {"id": "IMMUTABLE"})
        ) as request:
            contact_id = service.create_contact(profile, force=True)

        assert contact_id == "IMMUTABLE"
        assert request.call_args.kwargs["headers"]["Prefer"] == IMMUTABLE_ID_PREFER

    def test_update_reads_etag_with_the_immutable_id_header(self, service, profile):
        """The ETag GET must speak the same ID dialect as the stored ID."""
        profile.outlook_contact_id = "IMMUTABLE"
        responses = [
            _response(200, {"id": "IMMUTABLE"}, {"ETag": 'W/"1"'}),  # ETag GET
            _response(204),  # PATCH
        ]

        with mock.patch("requests.request", side_effect=responses) as request:
            assert service.update_contact(profile, force=True) is True

        get_call = request.call_args_list[0]
        assert get_call.kwargs["headers"]["Prefer"] == IMMUTABLE_ID_PREFER

    def test_update_survives_an_unmigrated_legacy_id(self, service, profile):
        """The critical deploy-ordering case. Rows written before this change
        still hold restIds; if the immutable-dialect 404 were believed, the ID
        would be cleared and sync_profile would create a SECOND contact -- for
        every pre-existing profile, on the first nightly run after deploy."""
        from crush_lu.models import CrushProfile

        profile.outlook_contact_id = "LEGACY"
        profile.save(update_fields=["outlook_contact_id"])
        responses = [
            _response(404),  # ETag GET, immutable dialect -> not found
            _response(200, {"id": "LEGACY"}, {"ETag": 'W/"1"'}),  # legacy retry
            _response(404),  # PATCH, immutable dialect
            _response(204),  # PATCH, legacy retry
        ]

        with mock.patch("requests.request", side_effect=responses):
            assert service.update_contact(profile, force=True) is True

        # The ID must survive: clearing it is what causes the duplicate.
        assert CrushProfile.objects.get(pk=profile.pk).outlook_contact_id == "LEGACY"

    def test_forgetting_a_contact_also_forgets_its_photo(self, service, profile):
        """outlook_photo_key describes a photo on the contact that just went
        away. Left set, a single failed upload during the recreate makes the key
        equal photo_1.name again, so every later sync reads 'photo unchanged'
        and skips it -- the contact stays photo-less until the member happens to
        change their picture."""
        from crush_lu.models import CrushProfile

        profile.outlook_contact_id = "GONE"
        profile.outlook_photo_key = "users/1/photos/abc.jpg"
        profile.save(update_fields=["outlook_contact_id", "outlook_photo_key"])

        with mock.patch(
            "requests.request", side_effect=[_response(404), _response(404)]
        ):
            assert service.update_contact(profile, force=True) is False

        refreshed = CrushProfile.objects.get(pk=profile.pk)
        assert refreshed.outlook_contact_id == ""
        assert refreshed.outlook_photo_key == ""

    def test_update_still_clears_when_both_dialects_404(self, service, profile):
        """The fallback must not mask a genuinely deleted contact -- that one
        does need clearing so it gets recreated."""
        from crush_lu.models import CrushProfile

        profile.outlook_contact_id = "GONE"
        profile.save(update_fields=["outlook_contact_id"])
        responses = [_response(404), _response(404)]

        with mock.patch("requests.request", side_effect=responses):
            assert service.update_contact(profile, force=True) is False

        assert CrushProfile.objects.get(pk=profile.pk).outlook_contact_id == ""

    def test_delete_sends_the_immutable_id_header(self, service):
        """The ID being deleted came from create/backfill/list, so it is an
        immutable ID. Without the header Graph can 404 -- and delete_contact
        treats 404 as success, silently leaving the contact and its PII in the
        shared mailbox."""
        with mock.patch("requests.request", return_value=_response(204)) as request:
            assert service.delete_contact("IMMUTABLE", force=True) is True

        assert request.call_args.kwargs["headers"]["Prefer"] == IMMUTABLE_ID_PREFER

    def test_delete_falls_back_to_the_legacy_dialect(self, service):
        """A stored ID is only immutable once the backfill has run. Believing
        the first 404 would report a clean delete while the contact -- and its
        PII -- stayed in the shared mailbox."""
        responses = [_response(404), _response(204)]

        with mock.patch("requests.request", side_effect=responses) as request:
            assert service.delete_contact("LEGACY", force=True) is True

        assert request.call_count == 2
        assert "Prefer" in request.call_args_list[0].kwargs["headers"]
        assert "Prefer" not in request.call_args_list[1].kwargs["headers"]

    def test_delete_reports_gone_only_when_both_dialects_404(self, service):
        responses = [_response(404), _response(404)]

        with mock.patch("requests.request", side_effect=responses) as request:
            assert service.delete_contact("REALLY-GONE", force=True) is True

        assert request.call_count == 2

    def test_photo_upload_sends_the_immutable_id_header(self, service):
        """Same dialect problem on the photo PUT: a 404 here means every new
        profile syncs its contact but never gets a picture, and the key is not
        remembered so the full sync retries the failure forever."""
        profile = SimpleNamespace(
            pk=1,
            photo_1=SimpleNamespace(
                name="users/1/photos/abc.jpg",
                read=lambda: _image_bytes("JPEG"),
                seek=lambda _: None,
            ),
            outlook_photo_key="",
        )

        with mock.patch("requests.request", return_value=_response(200)) as request:
            with mock.patch.object(GraphContactsService, "_remember_photo_key"):
                service._upload_contact_photo("IMMUTABLE", profile, "token")

        assert request.call_args.kwargs["headers"]["Prefer"] == IMMUTABLE_ID_PREFER

    def test_conflict_retry_clears_the_id_when_the_contact_vanished(
        self, service, profile
    ):
        """A contact can be deleted between the conflicting write and the 412
        retry. If the dead ID is not cleared the profile is stranded: sync_profile
        keeps choosing update over create, and update keeps 404ing."""
        from crush_lu.models import CrushProfile

        profile.outlook_contact_id = "GONE"
        profile.save(update_fields=["outlook_contact_id"])
        responses = [
            _response(200, {"id": "GONE"}, {"ETag": 'W/"1"'}),  # first ETag GET
            _response(412),  # PATCH -> concurrency conflict
            _response(404),  # retry ETag GET, immutable dialect
            _response(404),  # retry ETag GET, legacy dialect -> really gone
        ]

        with mock.patch("requests.request", side_effect=responses):
            assert service.update_contact(profile, force=True) is False

        assert CrushProfile.objects.get(pk=profile.pk).outlook_contact_id == ""

    def test_conflict_retry_clears_the_id_when_the_patch_404s(self, service, profile):
        """Same stranding, one step later: the retry GET succeeds but the
        contact is deleted before the retry PATCH lands."""
        from crush_lu.models import CrushProfile

        profile.outlook_contact_id = "GONE"
        profile.save(update_fields=["outlook_contact_id"])
        responses = [
            _response(200, {"id": "GONE"}, {"ETag": 'W/"1"'}),
            _response(412),
            _response(200, {"id": "GONE"}, {"ETag": 'W/"2"'}),
            _response(404),  # retry PATCH, immutable dialect
            _response(404),  # retry PATCH, legacy dialect -> really gone
        ]

        with mock.patch("requests.request", side_effect=responses):
            assert service.update_contact(profile, force=True) is False

        assert CrushProfile.objects.get(pk=profile.pk).outlook_contact_id == ""

    def test_translate_maps_ids_and_skips_errored_entries(self, service):
        """Already-immutable IDs come back with errorDetails; they must be
        dropped rather than written back as empty or garbage."""
        payload = {
            "value": [
                {"sourceId": "old-a", "targetId": "new-a"},
                {"sourceId": "old-b", "errorDetails": {"message": "bad id"}},
                {"sourceId": "old-c", "targetId": "new-c"},
            ]
        }

        with mock.patch("requests.request", return_value=_response(200, payload)):
            result = service.translate_ids_to_immutable(["old-a", "old-b", "old-c"])

        assert result == {"old-a": "new-a", "old-c": "new-c"}

    def test_translate_refuses_oversized_batches(self, service):
        """Graph caps translateExchangeIds at 1000 ids; silently truncating
        would leave the tail un-migrated and looking done."""
        with pytest.raises(ValueError):
            service.translate_ids_to_immutable(["x"] * 1001)


# ---------------------------------------------------------------------------
# Photo upload gating
# ---------------------------------------------------------------------------


def _image_bytes(fmt):
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (4, 4), "pink").save(out, format=fmt)
    return out.getvalue()


@pytest.mark.django_db
class TestPhotoFormat:
    """Exchange refuses anything but JPEG/PNG/GIF with HTTP 400 InputNotAnImage.
    The upload form allows WebP, and the old filename guess sent it labelled
    image/jpeg: the same 15 members failed every night in Nov 2026."""

    def test_jpeg_and_png_pass_through_untouched(self):
        for fmt, ctype in (("JPEG", "image/jpeg"), ("PNG", "image/png")):
            data = _image_bytes(fmt)
            assert graph_contacts._outlook_compatible_photo(data) == (data, ctype)

    def test_webp_is_converted_to_jpeg(self):
        from PIL import Image
        import io

        data, ctype = graph_contacts._outlook_compatible_photo(_image_bytes("WEBP"))
        assert ctype == "image/jpeg"
        assert Image.open(io.BytesIO(data)).format == "JPEG"

    def test_garbage_is_rejected(self):
        assert graph_contacts._outlook_compatible_photo(b"not an image") is None

    def test_webp_upload_sends_jpeg(self, service, django_user_model):
        from crush_lu.models import CrushProfile

        user = django_user_model.objects.create_user(
            username="webp@crush.lu", email="webp@crush.lu"
        )
        profile = CrushProfile.objects.create(
            user=user, date_of_birth=date(1990, 1, 1), phone_number="+352621999111"
        )
        profile.photo_1 = mock.Mock()
        profile.photo_1.name = "users/1/photos/abc.webp"
        profile.photo_1.read.return_value = _image_bytes("WEBP")
        profile.photo_1.__bool__ = lambda self: True

        with mock.patch("requests.request", return_value=_response(200)) as request:
            assert service._upload_contact_photo("cid", profile, "token") is True

        kwargs = request.call_args.kwargs
        assert kwargs["headers"]["Content-Type"] == "image/jpeg"
        assert kwargs["data"][:3] == b"\xff\xd8\xff"


@pytest.mark.django_db
class TestPhotoUploadGating:
    @pytest.fixture
    def profile(self, django_user_model):
        from crush_lu.models import CrushProfile

        user = django_user_model.objects.create_user(
            username="photo@crush.lu", email="photo@crush.lu"
        )
        profile = CrushProfile.objects.create(
            user=user,
            date_of_birth=date(1990, 1, 1),
            is_approved=True,
            phone_number="+352621888888",
        )
        # Stand in for a real ImageField without touching storage.
        profile.photo_1 = mock.Mock()
        profile.photo_1.name = "users/1/photos/abc123.jpg"
        profile.photo_1.read.return_value = _image_bytes("JPEG")
        profile.photo_1.__bool__ = lambda self: True
        return profile

    def test_unchanged_photo_is_not_re_uploaded(self, service, profile):
        """The nightly full sync touches every profile; re-PUTting every photo
        is the most likely way to hit the 150 MB / 5 min mailbox write cap."""
        profile.outlook_photo_key = "users/1/photos/abc123.jpg"

        with mock.patch("requests.request") as request:
            uploaded = service._upload_contact_photo("cid", profile, "token")

        assert uploaded is False
        request.assert_not_called()

    def test_changed_photo_is_uploaded_and_key_recorded(self, service, profile):
        from crush_lu.models import CrushProfile

        profile.outlook_photo_key = "users/1/photos/OLD.jpg"

        with mock.patch("requests.request", return_value=_response(200)):
            uploaded = service._upload_contact_photo("cid", profile, "token")

        assert uploaded is True
        assert (
            CrushProfile.objects.get(pk=profile.pk).outlook_photo_key
            == "users/1/photos/abc123.jpg"
        )

    def test_force_uploads_even_when_key_matches(self, service, profile):
        """A newly created contact carries no photo, even if the profile's key
        is still set from a contact that was deleted."""
        profile.outlook_photo_key = "users/1/photos/abc123.jpg"

        with mock.patch("requests.request", return_value=_response(200)) as request:
            uploaded = service._upload_contact_photo(
                "cid", profile, "token", force=True
            )

        assert uploaded is True
        request.assert_called_once()

    def test_failed_upload_does_not_record_the_key(self, service, profile):
        """Otherwise a transient failure is remembered as success and the photo
        is never retried."""
        from crush_lu.models import CrushProfile

        profile.outlook_photo_key = ""

        with mock.patch("requests.request", return_value=_response(500)):
            uploaded = service._upload_contact_photo("cid", profile, "token")

        assert uploaded is False
        assert CrushProfile.objects.get(pk=profile.pk).outlook_photo_key == ""


# ---------------------------------------------------------------------------
# Destructive bulk delete
# ---------------------------------------------------------------------------


class TestDeleteAllScoping:
    """noreply@crush.lu is a shared mailbox and delete_all_contacts_endpoint
    exposes this over HTTP. Deleting uncategorized contacts destroys anything a
    human filed there."""

    CONTACTS = [
        {"id": "ours-1", "displayName": "A (Crush.lu)", "categories": [CRUSH_CATEGORY]},
        {"id": "theirs", "displayName": "Accountant", "categories": []},
        {"id": "ours-2", "displayName": "B (Crush.lu)", "categories": [CRUSH_CATEGORY]},
        {"id": "theirs-2", "displayName": "Landlord"},  # no categories key at all
    ]

    def test_only_crush_contacts_are_deleted_by_default(self, service):
        deleted = []
        service.list_all_contacts_from_outlook = lambda: list(self.CONTACTS)
        service.delete_contact = lambda cid: (deleted.append(cid), True)[1]

        # The loop paces itself between deletes; without this the suite would
        # spend real seconds asleep here.
        with mock.patch.object(graph_contacts, "is_sync_enabled", return_value=True):
            with mock.patch.object(graph_contacts.time, "sleep"):
                stats = service.delete_all_contacts_from_outlook()

        assert deleted == ["ours-1", "ours-2"]
        assert stats["deleted"] == 2
        assert stats["skipped"] == 2

    def test_include_foreign_is_opt_in(self, service):
        deleted = []
        service.list_all_contacts_from_outlook = lambda: list(self.CONTACTS)
        service.delete_contact = lambda cid: (deleted.append(cid), True)[1]

        with mock.patch.object(graph_contacts, "is_sync_enabled", return_value=True):
            with mock.patch.object(graph_contacts.time, "sleep"):
                stats = service.delete_all_contacts_from_outlook(include_foreign=True)

        assert len(deleted) == 4
        assert stats["skipped"] == 0


@pytest.mark.django_db
class TestDeleteAllEndpointFlagParsing:
    """include_foreign is the only thing standing between this HTTP endpoint
    and every contact in a shared mailbox, so it must not be coerced --
    bool("false") and bool("0") are both True in Python."""

    # Literal path: the domain middleware swaps urlconf per host, so
    # reverse() would build a /crush/... path that 404s under crush.lu.
    URL = "/api/admin/sync-contacts/delete-all/"

    def _post(self, client, body):
        import json as _json

        # The endpoint hands the deletion to a daemon thread (it paces itself
        # and would otherwise outrun the App Service request ceiling), so the
        # thread is run inline here to keep the assertion deterministic.
        def _inline_thread(target, daemon=None):
            return SimpleNamespace(start=target)

        service = mock.Mock()
        service.delete_all_contacts_from_outlook.return_value = {
            "total": 0,
            "deleted": 0,
            "errors": 0,
            "skipped": 0,
        }

        with mock.patch(
            "crush_lu.api_admin_sync._authenticate_admin_request", return_value=True
        ), mock.patch(
            "crush_lu.api_admin_sync.is_sync_enabled", return_value=True
        ), mock.patch(
            "crush_lu.api_admin_sync.threading.Thread", side_effect=_inline_thread
        ), mock.patch(
            "crush_lu.api_admin_sync._validated_service", return_value=service
        ):
            response = client.post(
                self.URL,
                data=_json.dumps(body),
                content_type="application/json",
                HTTP_HOST="crush.lu",
            )
        assert response.status_code == 202
        return service.delete_all_contacts_from_outlook

    @pytest.mark.parametrize(
        "body", [{"include_foreign": "false"}, {"include_foreign": "0"}]
    )
    def test_stringy_false_does_not_enable_the_destructive_path(self, client, body):
        called = self._post(client, body)

        called.assert_called_once_with(include_foreign=False)

    def test_json_true_enables_it(self, client):
        called = self._post(client, {"include_foreign": True})

        called.assert_called_once_with(include_foreign=True)

    def test_absent_flag_defaults_to_safe(self, client):
        called = self._post(client, {})

        called.assert_called_once_with(include_foreign=False)

    def test_broken_credentials_are_reported_not_swallowed_by_202(self, client):
        """The work happens in a daemon thread, so a service that cannot even
        authenticate would fail after the response. Telling an operator their
        destructive cleanup 'started' when nothing will be touched is the same
        succeed-while-doing-nothing silence this module is being cleaned of."""
        import json as _json

        spawned = []

        with mock.patch(
            "crush_lu.api_admin_sync._authenticate_admin_request", return_value=True
        ), mock.patch(
            "crush_lu.api_admin_sync.is_sync_enabled", return_value=True
        ), mock.patch(
            "crush_lu.api_admin_sync.threading.Thread",
            side_effect=lambda **kw: spawned.append(kw) or mock.Mock(),
        ), mock.patch(
            "crush_lu.api_admin_sync._validated_service",
            side_effect=ValueError("Microsoft Graph credentials not configured"),
        ):
            response = client.post(
                self.URL,
                data=_json.dumps({}),
                content_type="application/json",
                HTTP_HOST="crush.lu",
            )

        assert response.status_code == 500
        assert response.json()["success"] is False
        assert spawned == []  # nothing was started


# ---------------------------------------------------------------------------
# Throttling
# ---------------------------------------------------------------------------


class TestRetryBudget:
    """post_save runs this on the web request thread, so an unbounded
    Retry-After would park a user's profile save for the full wait."""

    def test_sleeps_are_capped_by_the_budget(self, service):
        service.retry_budget = 5.0
        throttled = _response(429, headers={"Retry-After": "60"})

        with mock.patch("requests.request", return_value=throttled) as request:
            with mock.patch.object(graph_contacts.time, "sleep") as sleep:
                response = service._request_with_retry("get", "https://example.test")

        assert response.status_code == 429
        sleep.assert_not_called()  # 60s > 5s budget, so give up immediately
        assert request.call_count == 1

    def test_retries_within_budget(self, service):
        service.retry_budget = 30.0
        responses = [
            _response(429, headers={"Retry-After": "2"}),
            _response(429, headers={"Retry-After": "2"}),
            _response(200, {"ok": True}),
        ]

        with mock.patch("requests.request", side_effect=responses):
            with mock.patch.object(graph_contacts.time, "sleep") as sleep:
                response = service._request_with_retry("get", "https://example.test")

        assert response.status_code == 200
        assert sleep.call_count == 2

    def test_non_429_is_returned_without_retrying(self, service):
        with mock.patch("requests.request", return_value=_response(404)) as request:
            response = service._request_with_retry("get", "https://example.test")

        assert response.status_code == 404
        assert request.call_count == 1


# ---------------------------------------------------------------------------
# Request shaping
# ---------------------------------------------------------------------------


class TestListContacts:
    def test_list_selects_only_needed_fields(self, service):
        """Without $select Graph returns every property of every contact --
        a large multiple of the payload we use, against the mailbox budget."""
        page = {"value": [{"id": "a"}]}

        with mock.patch.object(graph_contacts, "is_sync_enabled", return_value=True):
            with mock.patch(
                "requests.request", return_value=_response(200, page)
            ) as request:
                contacts = service.list_all_contacts_from_outlook()

        assert contacts == [{"id": "a"}]
        params = request.call_args.kwargs["params"]
        assert "$select" in params
        assert "mobilePhone" in params["$select"]

    def test_pagination_does_not_resend_params(self, service):
        """The @odata.nextLink already encodes the query; re-appending $select
        to it is at best redundant and at worst a 400."""
        pages = [
            _response(200, {"value": [{"id": "a"}], "@odata.nextLink": "https://next"}),
            _response(200, {"value": [{"id": "b"}]}),
        ]

        with mock.patch.object(graph_contacts, "is_sync_enabled", return_value=True):
            with mock.patch("requests.request", side_effect=pages) as request:
                contacts = service.list_all_contacts_from_outlook()

        assert [c["id"] for c in contacts] == ["a", "b"]
        assert request.call_args_list[1].kwargs["params"] is None


# ---------------------------------------------------------------------------
# Token caching
# ---------------------------------------------------------------------------


class TestMsalAppCaching:
    def test_app_is_reused_across_calls(self):
        """A fresh ConfidentialClientApplication per call has an empty token
        cache, so acquire_token_silent always misses and every Graph operation
        pays a round trip to login.microsoftonline.com."""
        graph_contacts._MSAL_APP_CACHE.clear()
        fake_msal = mock.Mock()
        fake_msal.ConfidentialClientApplication.side_effect = (
            lambda *a, **kw: mock.Mock()
        )

        with mock.patch.dict("sys.modules", {"msal": fake_msal}):
            first = graph_contacts._get_msal_app("t", "c", "s")
            second = graph_contacts._get_msal_app("t", "c", "s")

        assert first is second
        assert fake_msal.ConfidentialClientApplication.call_count == 1
        graph_contacts._MSAL_APP_CACHE.clear()

    def test_distinct_tenants_get_distinct_apps(self):
        graph_contacts._MSAL_APP_CACHE.clear()
        fake_msal = mock.Mock()
        fake_msal.ConfidentialClientApplication.side_effect = (
            lambda *a, **kw: mock.Mock()
        )

        with mock.patch.dict("sys.modules", {"msal": fake_msal}):
            first = graph_contacts._get_msal_app("tenant-a", "c", "s")
            second = graph_contacts._get_msal_app("tenant-b", "c", "s")

        assert first is not second
        graph_contacts._MSAL_APP_CACHE.clear()


# ---------------------------------------------------------------------------
# Signal wiring
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestSignalWiring:
    """The post_save handler defers its Graph calls to on_commit. That is the
    one part of this change with no natural unit test, so it is pinned here
    rather than left to reasoning.

    Uses django_capture_on_commit_callbacks rather than transaction=True: a
    TransactionTestCase flushes the database, which destroys the seed rows the
    Connect data migrations install, and with --reuse-db in addopts that damage
    outlives the run and breaks the rest of the suite.
    """

    @pytest.fixture
    def profile(self, django_user_model):
        from crush_lu.models import CrushProfile

        user = django_user_model.objects.create_user(
            username="signal@crush.lu", email="signal@crush.lu"
        )
        return CrushProfile.objects.create(
            user=user,
            date_of_birth=date(1990, 1, 1),
            is_approved=True,
            phone_number="+352621777777",
            phone_verified=True,
            outlook_contact_id="EXISTING",
        )

    @staticmethod
    def _patched_service():
        """Re-enable the signal path and hand back the stub service it uses."""
        stub = mock.Mock()
        stub.sync_profile.return_value = "EXISTING"
        stub.delete_contact.return_value = True
        return (
            mock.patch.multiple(
                graph_contacts,
                is_sync_enabled=mock.Mock(return_value=True),
                GraphContactsService=mock.Mock(return_value=stub),
            ),
            stub,
        )

    def test_sync_does_not_fire_when_the_transaction_rolls_back(self, profile):
        """The whole point of the on_commit deferral: no contact is written for
        a profile whose save is undone. Has teeth because an inline (undeferred)
        Graph call would have landed before the rollback."""
        from django.db import transaction as db_transaction

        patcher, stub = self._patched_service()

        class Rollback(Exception):
            pass

        with patcher:
            with pytest.raises(Rollback):
                with db_transaction.atomic():
                    profile.location = "Esch-sur-Alzette"
                    profile.save()
                    raise Rollback()

        stub.sync_profile.assert_not_called()

    def test_sync_is_deferred_then_fires_on_commit(
        self, profile, django_capture_on_commit_callbacks
    ):
        patcher, stub = self._patched_service()

        with patcher:
            with django_capture_on_commit_callbacks() as callbacks:
                profile.location = "Differdange"
                profile.save()
                # Deferred: the save itself must not have touched Graph.
                stub.sync_profile.assert_not_called()

            assert len(callbacks) == 1
            for callback in callbacks:
                callback()

        stub.sync_profile.assert_called_once()

    @staticmethod
    def _write_bypassing_save(profile, **fields):
        """Apply a change the way the only paths that can reach this state do.

        CrushProfile.save() restores phone_number *and* phone_verified from the
        DB whenever the stored row is verified, so neither field can be cleared
        through save() at all. The paths that can are QuerySet.update() plus a
        hand-sent post_save -- exactly what _luxid_save_profile does.
        """
        from django.db.models.signals import post_save

        from crush_lu.models import CrushProfile

        CrushProfile.objects.filter(pk=profile.pk).update(**fields)
        for field, value in fields.items():
            setattr(profile, field, value)
        post_save.send(
            sender=CrushProfile,
            instance=profile,
            created=False,
            update_fields=frozenset(fields),
        )

    def test_clearing_the_phone_number_deletes_the_contact(
        self, profile, django_capture_on_commit_callbacks
    ):
        """The handler used to return early on a falsy phone_number, *before*
        the delete branch, so a profile whose number was wiped kept a live
        contact in the shared mailbox indefinitely."""
        from crush_lu.models import CrushProfile

        patcher, stub = self._patched_service()

        with patcher:
            with django_capture_on_commit_callbacks(execute=True):
                self._write_bypassing_save(profile, phone_number="")

        stub.delete_contact.assert_called_once_with("EXISTING")
        assert CrushProfile.objects.get(pk=profile.pk).outlook_contact_id == ""

    def test_unverifying_the_phone_still_deletes_the_contact(
        self, profile, django_capture_on_commit_callbacks
    ):
        patcher, stub = self._patched_service()

        with patcher:
            with django_capture_on_commit_callbacks(execute=True):
                self._write_bypassing_save(profile, phone_verified=False)

        stub.delete_contact.assert_called_once_with("EXISTING")

    def test_user_rename_does_not_resurrect_a_contact_being_removed(
        self, profile, django_capture_on_commit_callbacks
    ):
        """Because a failed delete now deliberately keeps outlook_contact_id,
        a profile mid-removal still looks synced. Without a phone_verified
        check, a later name change would call sync_profile() -- which does not
        enforce it -- and update or recreate the contact the other handler is
        trying to delete."""
        patcher, stub = self._patched_service()

        self._write_bypassing_save(profile, phone_verified=False)

        with patcher:
            with django_capture_on_commit_callbacks(execute=True):
                profile.user.first_name = "Renamed"
                profile.user.save(update_fields=["first_name"])

        stub.sync_profile.assert_not_called()

    def test_a_failed_delete_keeps_the_id_for_retry(
        self, profile, django_capture_on_commit_callbacks
    ):
        """delete_contact() returns False for a throttle that outlasted the
        retry budget, a 5xx, or an auth failure. Clearing the ID then would
        discard the only DB handle to a contact still holding PII in the
        shared mailbox."""
        from crush_lu.models import CrushProfile

        patcher, stub = self._patched_service()
        stub.delete_contact.return_value = False

        with patcher:
            with django_capture_on_commit_callbacks(execute=True):
                self._write_bypassing_save(profile, phone_verified=False)

        stub.delete_contact.assert_called_once_with("EXISTING")
        assert CrushProfile.objects.get(pk=profile.pk).outlook_contact_id == "EXISTING"

    def test_deactivating_the_user_deletes_the_contact(
        self, profile, django_capture_on_commit_callbacks
    ):
        """Ban, account deletion and duplicate merge only save the User with
        is_active=False. The profile handler never fires for that, and the
        nightly sync skips inactive users, so the contact used to stay in the
        shared mailbox for good (5 such contacts found on prod 2026-11-29)."""
        from crush_lu.models import CrushProfile

        patcher, stub = self._patched_service()
        stub.remove_stale_contact.side_effect = (
            lambda p, reason: GraphContactsService.remove_stale_contact(stub, p, reason)
        )

        with patcher:
            with django_capture_on_commit_callbacks(execute=True):
                profile.user.is_active = False
                profile.user.save(update_fields=["is_active"])

        stub.delete_contact.assert_called_once_with("EXISTING")
        stub.sync_profile.assert_not_called()
        assert CrushProfile.objects.get(pk=profile.pk).outlook_contact_id == ""

    def test_merged_away_profile_is_not_deleted_with_the_duplicate(
        self, profile, django_user_model, django_capture_on_commit_callbacks
    ):
        """merge_accounts() moves the duplicate's profile to the keeper, then
        deactivates the duplicate. The duplicate's cached crushprofile still
        points at the moved profile; the keeper's contact must survive."""
        from crush_lu.models import CrushProfile

        duplicate = profile.user
        duplicate.crushprofile  # warm the reverse-relation cache
        keeper = django_user_model.objects.create_user(
            username="keeper@crush.lu", email="keeper@crush.lu"
        )
        CrushProfile.objects.filter(pk=profile.pk).update(user=keeper)

        patcher, stub = self._patched_service()
        with patcher:
            with django_capture_on_commit_callbacks(execute=True):
                duplicate.is_active = False
                duplicate.save(update_fields=["is_active"])

        stub.delete_contact.assert_not_called()
        stub.remove_stale_contact.assert_not_called()
        assert CrushProfile.objects.get(pk=profile.pk).outlook_contact_id == "EXISTING"

    def test_deactivation_with_a_failed_delete_keeps_the_id(
        self, profile, django_capture_on_commit_callbacks
    ):
        from crush_lu.models import CrushProfile

        patcher, stub = self._patched_service()
        stub.delete_contact.return_value = False
        stub.remove_stale_contact.side_effect = (
            lambda p, reason: GraphContactsService.remove_stale_contact(stub, p, reason)
        )

        with patcher:
            with django_capture_on_commit_callbacks(execute=True):
                profile.user.is_active = False
                profile.user.save(update_fields=["is_active"])

        stub.delete_contact.assert_called_once_with("EXISTING")
        assert CrushProfile.objects.get(pk=profile.pk).outlook_contact_id == "EXISTING"


@pytest.mark.django_db
class TestNightlyStaleRemoval:
    """sync_all_profiles only visits profiles that should have a contact, so
    without a backstop a profile that drops out of that set (deactivated user,
    unverified phone written via update(), failed delete) keeps its contact."""

    @pytest.fixture
    def make_profile(self, django_user_model):
        from crush_lu.models import CrushProfile

        counter = iter(range(100, 200))

        def _make(name, active=True, verified=True, contact_id=""):
            user = django_user_model.objects.create_user(
                username=f"{name}@crush.lu", email=f"{name}@crush.lu"
            )
            if not active:
                django_user_model.objects.filter(pk=user.pk).update(is_active=False)
            profile = CrushProfile.objects.create(
                user=user,
                date_of_birth=date(1990, 1, 1),
                phone_number=f"+352621000{next(counter)}",
            )
            CrushProfile.objects.filter(pk=profile.pk).update(
                phone_verified=verified, outlook_contact_id=contact_id
            )
            return profile

        return _make

    @pytest.fixture
    def enabled(self, monkeypatch):
        monkeypatch.setattr(graph_contacts, "is_sync_enabled", lambda *a: True)
        monkeypatch.setattr(graph_contacts.time, "sleep", lambda *_: None)

    def test_contacts_of_ineligible_profiles_are_removed(
        self, service, enabled, make_profile
    ):
        from crush_lu.models import CrushProfile

        inactive = make_profile("gone", active=False, contact_id="C-INACTIVE")
        unverified = make_profile("unver", verified=False, contact_id="C-UNVER")
        no_contact = make_profile("never", active=False)

        service.sync_profile = mock.Mock(return_value="X")
        service.delete_contact = mock.Mock(return_value=True)

        stats = service.sync_all_profiles()

        deleted = sorted(c.args[0] for c in service.delete_contact.call_args_list)
        assert deleted == ["C-INACTIVE", "C-UNVER"]
        assert stats["removed"] == 2
        for p in (inactive, unverified, no_contact):
            assert CrushProfile.objects.get(pk=p.pk).outlook_contact_id == ""

    def test_failed_removal_keeps_the_id_and_counts_an_error(
        self, service, enabled, make_profile
    ):
        from crush_lu.models import CrushProfile

        inactive = make_profile("gone2", active=False, contact_id="C-KEEP")
        service.sync_profile = mock.Mock(return_value="X")
        service.delete_contact = mock.Mock(return_value=False)

        stats = service.sync_all_profiles()

        assert stats["removed"] == 0
        assert stats["errors"] >= 1
        assert CrushProfile.objects.get(pk=inactive.pk).outlook_contact_id == "C-KEEP"

    def test_dry_run_deletes_nothing(self, service, enabled, make_profile):
        make_profile("gone3", active=False, contact_id="C-DRY")
        service.delete_contact = mock.Mock(return_value=True)

        stats = service.sync_all_profiles(dry_run=True)

        service.delete_contact.assert_not_called()
        assert stats["removed"] == 1


# ---------------------------------------------------------------------------
# Environment guard
# ---------------------------------------------------------------------------


class TestSyncEnabledGuard:
    def test_sync_is_disabled_under_pytest(self):
        """Defense in depth: nothing in the test suite may reach the live
        shared mailbox, whatever else is mocked."""
        assert graph_contacts.is_sync_enabled() is False
