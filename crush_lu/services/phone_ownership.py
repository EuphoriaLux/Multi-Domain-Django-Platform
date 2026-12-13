"""Who holds a phone number, and who gets it when two members claim it.

Verification review of 2026-12-13, finding M4. ``CrushProfile.phone_number``
is unique among non-empty values, whether the number was ever proven or not
(``unique_non_empty_phone_number``). A number that somebody typed and never
verified, on an old account, by a typo or on purpose, therefore locked its
real owner out for good: the WhatsApp code was refused before it was sent,
the SMS code was sent and then refused, LuxID's own number was silently
dropped, and nothing told the member why.

The rule now: **a number belongs to whoever proved it.**

* A number another member has *verified* stays theirs. Every path refuses it,
  before any code is sent.
* A number another member only *typed* does not block anybody. When a member
  proves the number (SMS code, WhatsApp code, LuxID), it is taken off the
  profiles that never proved it, in the same transaction as the write.
* Typing alone never takes a number from anybody (wizard step 1).

Numbers are compared in canonical form, because stored rows are not all
canonical: step 1 keeps the typed spelling, and the constraint compares
strings.
"""

import logging
import re

from django.utils.translation import gettext_lazy as _

from crush_lu.models import CrushProfile

logger = logging.getLogger(__name__)

#: Shown wherever a member enters a number another account holds.
PHONE_IN_USE_MESSAGE = _(
    "This phone number is already associated with another account."
)


def canonical_phone(raw) -> str:
    """Collapse a typed number to a single canonical ``+<digits>`` form.

    ``+352621…``, ``352621…`` and ``00352621…`` must all map to one string, or
    the string-based uniqueness constraint and the dedup query miss a match: a
    second account could verify the same real number under a different spelling
    (Meta normalizes them all to the same recipient anyway). save() does not run
    the model's ``+``-prefixed validator, so we must canonicalize here.

    Returns "" when the digit count is outside E.164's plausible range. The
    upper bound matters before sending: a 20+ digit input still yields a
    non-empty ``+<digits>`` string, so the send would reach Meta (billable) and
    only then fail when ``PhoneOTP``/``CrushProfile`` try to store it in their
    ``max_length=20`` columns. E.164 caps a real number at 15 digits, so reject
    here and never burn a send on a number we can't store.
    """
    digits = re.sub(r"[^\d]", "", raw or "")
    digits = re.sub(r"^00", "", digits)  # international call prefix -> "+"
    if not 8 <= len(digits) <= 15:  # E.164: up to 15 digits
        return ""
    return f"+{digits}"


def other_holders(phone, *, exclude_pk=None, exclude_user=None):
    """Every other profile that holds this real number, in any spelling.

    Returns ``[(profile pk, phone_verified), ...]``. The comparison is
    canonical where the number has a canonical form, and exact otherwise.
    """
    if not phone:
        return []
    canonical = canonical_phone(phone)
    rows = CrushProfile.objects.exclude(phone_number="")
    if exclude_pk is not None:
        rows = rows.exclude(pk=exclude_pk)
    if exclude_user is not None:
        rows = rows.exclude(user=exclude_user)
    return [
        (pk, verified)
        for pk, stored, verified in rows.values_list(
            "pk", "phone_number", "phone_verified"
        ).iterator()
        if stored == phone or (canonical and canonical_phone(stored) == canonical)
    ]


def verified_elsewhere(phone, *, exclude_pk=None, exclude_user=None) -> bool:
    """Another member has proven this number: nobody else can have it."""
    return any(
        verified
        for _pk, verified in other_holders(
            phone, exclude_pk=exclude_pk, exclude_user=exclude_user
        )
    )


def release_unproven_claims(phone, *, keep_pk) -> list:
    """Take ``phone`` off every other profile that never proved it.

    Call it inside the transaction that writes the number as verified on
    ``keep_pk``, after ``verified_elsewhere`` said no: if that write fails,
    the release rolls back with it. The UPDATE repeats the "not verified"
    condition, so a holder who proves the number in between keeps it and the
    caller's own write then fails on the unique constraint, as it should.

    Returns the pks that lost the number. Only ids are logged, never the
    number.
    """
    unproven = [
        pk for pk, verified in other_holders(phone, exclude_pk=keep_pk) if not verified
    ]
    if not unproven:
        return []
    CrushProfile.objects.filter(pk__in=unproven, phone_verified=False).update(
        phone_number=""
    )
    logger.warning(
        "[PHONE] Profile pk=%s proved a phone number that profile(s) %s had "
        "only typed: the number was taken off them",
        keep_pk,
        sorted(unproven),
    )
    return unproven
