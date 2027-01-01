# crush_lu/services/coach_microsoft_photo.py
"""
One-way sync of a Crush coach's photo to their Microsoft 365 account.

``CrushCoach.photo`` becomes the profile photo of the Microsoft 365 user named
in ``CrushCoach.microsoft_account``, so Outlook and Teams show the same face as
crush.lu. Coaches sign in to crush.lu with private addresses, so the account is
never guessed from ``user.email``: no ``microsoft_account`` means no sync.

Runs when a coach is saved (``signals.sync_coach_photo_to_microsoft``) and in the
nightly contact sync, which retries whatever failed. Same app registration and
on/off switch as the contact sync (``graph_contacts.is_sync_enabled``).

Needs the Graph *application* permission ``ProfilePhoto.ReadWrite.All``.
https://learn.microsoft.com/graph/api/profilephoto-update

Removing the photo on crush.lu, or deactivating the coach, leaves the Microsoft
photo alone: it may since have been replaced by hand.
"""

import io
import logging
from urllib.parse import quote

from crush_lu.services.graph_contacts import (
    GRAPH_API_BASE,
    PHOTO_TIMEOUT,
    GraphContactsService,
)

logger = logging.getLogger(__name__)

# Largest size Microsoft 365 serves. Square, because every client crops to a
# centred circle, like the coach photo on crush.lu.
PHOTO_SIZE = 648

UPLOADED = "uploaded"
UNCHANGED = "unchanged"
SKIPPED = "skipped"
FAILED = "failed"


def photo_key(coach) -> str:
    """What is live in Microsoft 365 once this coach's photo is uploaded.

    Holds the account as well as the file, so pointing the coach at another
    account uploads again. Every upload gets a fresh file name.
    """
    return f"{coach.microsoft_account.strip().lower()}|{coach.photo.name}"


def can_sync(coach) -> bool:
    return bool(coach.is_active and coach.photo and coach.microsoft_account)


def needs_sync(coach) -> bool:
    return can_sync(coach) and coach.microsoft_photo_key != photo_key(coach)


def _square_jpeg(content: bytes) -> bytes:
    """Centre-cropped JPEG, the only type the endpoint documents."""
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(content)) as source:
        image = ImageOps.exif_transpose(source)
        # Transparent areas would otherwise turn black in the JPEG.
        if image.mode in ("RGBA", "LA", "P"):
            image = image.convert("RGBA")
            background = Image.new("RGBA", image.size, "white")
            image = Image.alpha_composite(background, image)
        image = image.convert("RGB")
        side = min(PHOTO_SIZE, *image.size)
        image = ImageOps.fit(image, (side, side), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        image.save(out, format="JPEG", quality=90)
    return out.getvalue()


def sync_coach_photo(coach, service=None, force=False) -> tuple[str, str]:
    """Upload one coach's photo. Returns (outcome, reason); never raises."""
    if not can_sync(coach):
        return SKIPPED, "needs an active coach, a photo and a Microsoft account"
    if not force and not needs_sync(coach):
        return UNCHANGED, ""

    key = photo_key(coach)
    try:
        with coach.photo.storage.open(coach.photo.name, "rb") as stored:
            body = _square_jpeg(stored.read())
        service = service or GraphContactsService()
        account = quote(coach.microsoft_account.strip(), safe="@")
        response = service._request_with_retry(
            "put",
            f"{GRAPH_API_BASE}/users/{account}/photo/$value",
            headers={
                "Authorization": f"Bearer {service.get_access_token()}",
                "Content-Type": "image/jpeg",
            },
            data=body,
            timeout=PHOTO_TIMEOUT,
        )
    except Exception as e:
        # Only the type: a requests error quotes the URL, which holds the address.
        reason = type(e).__name__
        logger.warning("Microsoft photo sync failed for coach %s: %s", coach.pk, reason)
        return FAILED, reason

    if response.status_code not in (200, 204):
        reason = {
            403: "the app lacks the ProfilePhoto.ReadWrite.All permission",
            404: "Microsoft 365 has no such account",
        }.get(response.status_code, f"Microsoft answered {response.status_code}")
        logger.warning("Microsoft photo sync failed for coach %s: %s", coach.pk, reason)
        return FAILED, reason

    # update() so that recording the result does not fire post_save again.
    type(coach).objects.filter(pk=coach.pk).update(microsoft_photo_key=key)
    coach.microsoft_photo_key = key
    logger.info("Uploaded the Microsoft photo of coach %s", coach.pk)
    return UPLOADED, ""


def sync_all_coach_photos(service=None) -> dict:
    """Nightly pass: upload every coach photo that is not live yet."""
    from crush_lu.models import CrushCoach

    stats = {UPLOADED: 0, UNCHANGED: 0, SKIPPED: 0, FAILED: 0}
    coaches = CrushCoach.objects.filter(is_active=True).exclude(microsoft_account="")
    for coach in coaches:
        outcome, _reason = sync_coach_photo(coach, service=service)
        stats[outcome] += 1
    return stats
