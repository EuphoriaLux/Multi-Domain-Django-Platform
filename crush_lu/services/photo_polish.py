"""Coach photo quick-approve and non-destructive-trust image polish tools.

Supports Step 1 of the unified coach verification flow:
- ``approve_and_make_main``: approves a pending secondary photo silently and
  promotes it to ``photo_1`` in one flow (without emailing an unverified
  candidate).
- ``approve_all_unflagged_photos``: approves every pending photo slot on a
  profile (never overriding ``needs_revision`` or ``flagged_fake``) silently.
- ``polish_member_photo``: applies a fast Rotate Left/Right or Auto-Enhance
  Lighting pass via Pillow, saves a new blob under ``users/<id>/photos/``,
  updates ``CrushProfile`` via conditional ``QuerySet.update()`` (never calling
  ``CrushProfile.save()`` so upload quotas and review states are preserved),
  and atomically repoints every key-pinned table (``ProfilePhotoReviewState``,
  ``PublishedProfilePhoto``, ``ProfilePhotoFraming``,
  ``ConnectRealPersonBadge``, ``ConnectRealPersonCheck``,
  ``photo_review_key``, ``photo_verification_key``).
"""

import io
import logging
import uuid

from django.core.files.base import ContentFile
from django.db import transaction
from django.utils.translation import gettext as _
from PIL import Image, ImageEnhance, ImageOps

from crush_lu.services.photo_framing import move_focus
from crush_lu.services.photo_order import PhotoOrderError, swap_photo_slots
from crush_lu.services.photo_publication import PHOTO_FIELDS
from crush_lu.services.photo_review import PhotoReviewError, submit_member_review

logger = logging.getLogger(__name__)

VALID_POLISH_OPERATIONS = ("rotate_right", "rotate_left", "auto_enhance")


class PhotoPolishError(Exception):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.message = message
        self.status = status


def approve_and_make_main(
    coach, profile_id, photo_field, photo_key, main_key, *, request=None
):
    """Approve ``photo_field`` if needed, then swap it into ``photo_1``.

    Suppresses member notifications while the member is unverified.
    """
    from crush_lu.models import CrushProfile

    if photo_field not in PHOTO_FIELDS:
        raise PhotoPolishError(_("Unknown photo."), status=400)

    profile = CrushProfile.objects.filter(pk=profile_id).first()
    if profile is None:
        raise PhotoPolishError(_("Profile not found."), status=404)

    current_status = profile.get_photo_field_review_status(photo_field)
    if current_status != "approved":
        try:
            submit_member_review(
                coach,
                profile_id,
                [
                    {
                        "photo_field": photo_field,
                        "photo_key": photo_key,
                        "decision": "approved",
                    }
                ],
                request=request,
                suppress_member_notice=True,
            )
        except PhotoReviewError as exc:
            raise PhotoPolishError(exc.message, status=exc.status) from exc
        profile.refresh_from_db()

    if photo_field != "photo_1":
        try:
            swap_photo_slots(
                coach,
                profile,
                photo_field,
                "photo_1",
                photo_key,
                main_key,
                request=request,
                notify_member=(profile.verification_status == "verified"),
            )
        except PhotoOrderError as exc:
            raise PhotoPolishError(exc.message, status=exc.status) from exc

    return True


def approve_all_unflagged_photos(coach, profile, *, request=None):
    """Approve every non-empty slot whose review status is still ``pending``.

    Never overrides ``needs_revision`` or ``flagged_fake``, and never sends a
    member notification. Returns the list of approved field names.
    """
    decisions = []
    for field_name in PHOTO_FIELDS:
        photo = getattr(profile, field_name)
        key = getattr(photo, "name", "") or ""
        if not key:
            continue
        status = profile.get_photo_field_review_status(field_name)
        if status == "pending":
            decisions.append(
                {
                    "photo_field": field_name,
                    "photo_key": key,
                    "decision": "approved",
                }
            )
    if not decisions:
        return []
    try:
        submit_member_review(
            coach,
            profile.pk,
            decisions,
            request=request,
            suppress_member_notice=True,
        )
    except PhotoReviewError as exc:
        raise PhotoPolishError(exc.message, status=exc.status) from exc
    return [item["photo_field"] for item in decisions]


def _delete_blob_safely(storage, key):
    if not key:
        return
    try:
        if storage.exists(key):
            storage.delete(key)
    except Exception:
        logger.warning("Could not delete old photo blob after polish: %s", key)


def _transform_image_bytes(raw_bytes: bytes, operation: str) -> bytes:
    with Image.open(io.BytesIO(raw_bytes)) as opened:
        img = ImageOps.exif_transpose(opened)
        if img.mode not in ("RGB", "L"):
            # Flatten alpha onto clean white if PNG/WEBP with transparency
            if "A" in img.mode:
                bg = Image.new("RGB", img.size, (255, 255, 255))
                bg.paste(img, mask=img.getchannel("A"))
                img = bg
            else:
                img = img.convert("RGB")
        elif img.mode == "L":
            img = img.convert("RGB")

        if operation == "rotate_right":
            img = img.transpose(Image.Transpose.ROTATE_270)
        elif operation == "rotate_left":
            img = img.transpose(Image.Transpose.ROTATE_90)
        elif operation == "auto_enhance":
            img = ImageOps.autocontrast(img, cutoff=1)
            img = ImageEnhance.Brightness(img).enhance(1.06)
            img = ImageEnhance.Color(img).enhance(1.05)
            img = ImageEnhance.Sharpness(img).enhance(1.12)

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=90, optimize=True)
        return buf.getvalue()


def _repoint_framing(profile, old_key: str, new_key: str, operation: str):
    """Carry or rotate the coach-set focal point to ``new_key``."""
    from crush_lu.models import ProfilePhotoFraming

    if operation == "auto_enhance":
        move_focus(profile, old_key, new_key)
        row = ProfilePhotoFraming.objects.filter(
            profile_id=profile.pk, photo_key=new_key
        ).first()
        return (row.focus_x, row.focus_y) if row else None

    row = ProfilePhotoFraming.objects.filter(
        profile_id=profile.pk, photo_key=old_key
    ).first()
    if row is None:
        return None
    if operation == "rotate_right":
        new_x, new_y = 100 - row.focus_y, row.focus_x
    elif operation == "rotate_left":
        new_x, new_y = row.focus_y, 100 - row.focus_x
    else:
        new_x, new_y = row.focus_x, row.focus_y
    row.photo_key = new_key
    row.focus_x = max(0, min(100, int(new_x)))
    row.focus_y = max(0, min(100, int(new_y)))
    row.save(update_fields=["photo_key", "focus_x", "focus_y"])
    return (row.focus_x, row.focus_y)


def polish_member_photo(coach, profile, photo_field, photo_key, operation):
    """Rotate or auto-enhance a member photo in place without resetting review.

    Returns ``{"photo_key": new_key, "focus_x": ..., "focus_y": ...}``.
    """
    from crush_lu.models import (
        ConnectRealPersonBadge,
        ConnectRealPersonCheck,
        CrushProfile,
        ProfilePhotoReviewState,
        PublishedProfilePhoto,
    )

    if photo_field not in PHOTO_FIELDS:
        raise PhotoPolishError(_("Unknown photo."), status=400)
    if operation not in VALID_POLISH_OPERATIONS:
        raise PhotoPolishError(_("Unsupported photo operation."), status=400)
    if profile.user_id == coach.user_id:
        raise PhotoPolishError(_("You cannot polish your own photo."), status=403)
    if profile.photo_review_status == "flagged_fake":
        raise PhotoPolishError(
            _("This member is flagged as a fake profile."), status=403
        )
    if not photo_key:
        raise PhotoPolishError(_("No photo to edit."), status=400)

    field_file = getattr(profile, photo_field)
    storage = field_file.storage
    if not field_file.name or field_file.name != photo_key:
        raise PhotoPolishError(
            _("This photo changed since the page loaded. Reload and try again."),
            status=409,
        )
    try:
        with storage.open(photo_key, "rb") as fh:
            raw_bytes = fh.read()
    except Exception as exc:
        raise PhotoPolishError(
            _("Could not read the photo file from storage."), status=404
        ) from exc

    try:
        transformed = _transform_image_bytes(raw_bytes, operation)
    except Exception as exc:
        raise PhotoPolishError(_("Could not process this image."), status=400) from exc

    target_name = f"users/{profile.user_id}/photos/{uuid.uuid4().hex}.jpg"
    new_key = storage.save(target_name, ContentFile(transformed))

    try:
        with transaction.atomic():
            locked = CrushProfile.objects.select_for_update().get(pk=profile.pk)
            current_key = getattr(getattr(locked, photo_field), "name", "") or ""
            if current_key != photo_key:
                raise PhotoPolishError(
                    _(
                        "This photo changed since the page loaded. Reload and try again."
                    ),
                    status=409,
                )

            updates = {photo_field: new_key}
            if locked.photo_review_key == photo_key:
                updates["photo_review_key"] = new_key
            if locked.photo_verification_key == photo_key:
                updates["photo_verification_key"] = new_key

            updated = CrushProfile.objects.filter(
                pk=locked.pk, **{photo_field: photo_key}
            ).update(**updates)
            if updated != 1:
                raise PhotoPolishError(
                    _(
                        "This photo changed since the page loaded. Reload and try again."
                    ),
                    status=409,
                )

            ProfilePhotoReviewState.objects.filter(
                profile_id=locked.pk, photo_field=photo_field, photo_key=photo_key
            ).update(photo_key=new_key)
            PublishedProfilePhoto.objects.filter(
                profile_id=locked.pk, photo_field=photo_field, photo_key=photo_key
            ).update(photo_key=new_key)
            ConnectRealPersonBadge.objects.filter(
                profile_id=locked.pk, photo_key=photo_key
            ).update(photo_key=new_key)
            ConnectRealPersonCheck.objects.filter(
                profile_id=locked.pk, photo_key=photo_key
            ).update(photo_key=new_key)
            new_focus = _repoint_framing(locked, photo_key, new_key, operation)

            still_referenced = any(
                slot != photo_field
                and (getattr(getattr(locked, slot), "name", "") or "") == photo_key
                for slot in PHOTO_FIELDS
            )
            if not still_referenced:
                transaction.on_commit(lambda: _delete_blob_safely(storage, photo_key))
    except Exception:
        _delete_blob_safely(storage, new_key)
        raise

    profile.__dict__.pop("_photo_focus_memo", None)
    logger.info(
        "Coach %s applied %s to profile %s %s (%s -> %s)",
        getattr(coach, "pk", None),
        operation,
        profile.pk,
        photo_field,
        photo_key,
        new_key,
    )
    return {
        "photo_key": new_key,
        "focus_x": new_focus[0] if new_focus else None,
        "focus_y": new_focus[1] if new_focus else None,
    }
