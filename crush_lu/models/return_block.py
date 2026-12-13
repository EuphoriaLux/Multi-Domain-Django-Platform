"""Fingerprints that keep a staff decision in force after an account is deleted."""

import uuid

from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _


class ReturnBlock(models.Model):
    """A keyed fingerprint of one identifier of a member who deleted their
    profile or account while the team had banned them or rejected their profile.

    Verification review of 2026-12-13, finding M15, owner decision D7: leaving
    never bans, and a ban or a rejection survives a deletion. Deleting the
    whole account used to free the email address, the phone number and the
    LuxID identity, so a member rejected at the door could sign up again the
    same evening and let LuxID verify the new profile.

    Only an HMAC-SHA256 of the identifier is kept, never the identifier
    (``services.return_blocks``): nobody can read an address or a number back
    from a row, and a row can only be matched by somebody who proves the same
    identifier again. Rows of one person share a ``group``, so the team
    lifting the decision for one identifier lifts it for all of them.

    Retention: ``gdpr_retention_cleanup`` prunes rows after
    ``return_block_days`` (three years by default), counted from the last
    deletion that recorded them.

    Key: ``settings.ERASURE_DIGEST_KEY``, like ``hub.ErasedPhoneNumber``, and
    for the same reason it must never be rotated: the identifiers are gone,
    so a digest cannot be rebuilt.
    """

    class Identifier(models.TextChoices):
        ACCOUNT = "account", _("Login account")
        EMAIL = "email", _("Email address")
        PHONE = "phone", _("Phone number")
        LUXID = "luxid", _("LuxID")

    class Block(models.TextChoices):
        BANNED = "banned", _("Banned by the team")
        REJECTED = "rejected", _("Profile rejected by the team")

    digest = models.CharField(max_length=64)
    identifier = models.CharField(max_length=10, choices=Identifier.choices)
    block = models.CharField(max_length=10, choices=Block.choices)
    group = models.UUIDField(default=uuid.uuid4, db_index=True, editable=False)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = _("Return block")
        verbose_name_plural = _("Return blocks")
        constraints = [
            models.UniqueConstraint(
                fields=["digest", "block"], name="return_block_unique_digest_block"
            )
        ]

    def __str__(self):
        return f"{self.block}:{self.identifier}:{self.digest[:8]}"
