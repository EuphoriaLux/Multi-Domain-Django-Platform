import logging
import uuid
from datetime import timedelta
from io import BytesIO

from django import forms
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import storages
from django.db import transaction
from django.utils import timezone
from PIL import Image, ImageOps

from .models import POLICY_VERSION, BlobRemoval, MaxLookingConsent, Photo

logger = logging.getLogger(__name__)
MAX_BYTES = 8 * 1024 * 1024
MAX_PHOTOS = 10


class Upload(forms.Form):
    photo = forms.FileField(
        widget=forms.FileInput(attrs={"accept": "image/jpeg,image/png,image/webp"})
    )
    ownership = forms.BooleanField(
        label="This is a solo photo of me as an adult. I have the right to upload it for staff review."
    )

    def clean_photo(self):
        source = self.cleaned_data["photo"]
        if source.size > MAX_BYTES:
            raise forms.ValidationError("Choose a photo under 8 MiB.")
        try:
            with Image.open(source, formats=("JPEG", "PNG", "WEBP")) as image:
                if image.width * image.height > 20_000_000 or getattr(
                    image, "is_animated", False
                ):
                    raise forms.ValidationError(
                        "Choose a still photo up to 20 megapixels."
                    )
                image.load()
                ImageOps.exif_transpose(image, in_place=True)
                image.thumbnail((2048, 2048))
                # Copy pixels onto a fresh canvas. Never propagate original info,
                # EXIF, GPS, text chunks, profiles, filenames or trailing data.
                rgba = image.convert("RGBA")
                clean = Image.new("RGB", rgba.size, "white")
                clean.paste(rgba, mask=rgba.getchannel("A"))
                data = BytesIO()
                clean.save(data, format="JPEG", quality=88)
                return ContentFile(data.getvalue())
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
            raise forms.ValidationError(
                "Choose a readable JPEG, PNG or WebP photo."
            ) from exc


def key(photo_id):
    return f"photos/{photo_id.hex}.jpg"


def remove_blob(photo_id, using="default"):
    with transaction.atomic(using=using):
        job = (
            BlobRemoval.objects.using(using)
            .select_for_update()
            .filter(pk=photo_id, due__lte=timezone.now())
            .first()
        )
        if not job:
            return
        try:
            storages["maxlooking_private"].delete(key(photo_id))
        except Exception:
            logger.exception("MaxLooking photo removal pending retry")
            job.due = timezone.now() + timedelta(minutes=5)
            job.save(update_fields=["due"])
        else:
            job.delete()


def save_photo(user, content):
    # Commit a cleanup record first. Even a crash after a successful blob write
    # leaves a retryable deletion unless the photo and cancellation both commit.
    job = BlobRemoval.objects.create(
        photo_id=uuid.uuid4(), due=timezone.now() + timedelta(hours=1)
    )
    error = None
    with transaction.atomic():
        BlobRemoval.objects.select_for_update().get(pk=job.pk)
        get_user_model().objects.select_for_update().get(pk=user.pk)
        if not MaxLookingConsent.objects.filter(
            user=user, withdrawn_at=None, policy_version=POLICY_VERSION
        ).exists():
            error = "Please renew your membership."
        elif Photo.objects.filter(owner=user).count() >= MAX_PHOTOS:
            error = "Delete a photo before adding another. The limit is 10."
        else:
            try:
                storages["maxlooking_private"].save(key(job.pk), content)
            except Exception as exc:
                logger.exception("MaxLooking private upload unavailable")
                raise forms.ValidationError(
                    "Private storage is unavailable. Please try again later."
                ) from exc
            Photo.objects.create(id=job.pk, owner=user)
        job.delete()
    if error:
        raise forms.ValidationError(error)
