"""A ban or a rejection by the team survives the member deleting their account.

Verification review of 2026-12-13, finding M15, owner decision D7:

* **Leaving never bans.** A member who deletes their own profile may come
  back by themselves and starts again with a new, unverified profile
  (``views_account.account_rejoin``).
* **A staff decision stays.** Deleting the whole account used to free the
  email address, the phone number and the LuxID identity, so a member the
  team had banned, or rejected at the door, signed up again as if nothing
  had happened. Now a deletion by such a member leaves a keyed fingerprint
  of each identifier they had *proven* (``ReturnBlock``), and whoever proves
  one of them again gets the same decision back: the ban, or the rejection.

Only proven identifiers count, on both sides: a verified email address, a
phone number confirmed by code or by LuxID, the LuxID identity, and the login
account itself. An address somebody merely typed proves nothing about who
they are, and acting on it would tell any visitor who types a stranger's
address into the signup form that this stranger was banned from a dating
site.

The team stays in charge. Unbanning the returned account, or verifying the
returned member at the door or in crush-admin (the only two ways out of a
rejection, decision D6), lifts every fingerprint of that person, so a number
they prove a week later does not quietly undo it.
"""

import hashlib
import hmac
import logging
import uuid
from collections import namedtuple

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from crush_lu.models import CrushProfile, ReturnBlock
from crush_lu.models.profiles import UserDataConsent
from crush_lu.services.phone_ownership import canonical_phone

logger = logging.getLogger(__name__)

BANNED = ReturnBlock.Block.BANNED
REJECTED = ReturnBlock.Block.REJECTED

#: Reasons a member puts on their own account by deleting their profile. Any
#: other reason on a banned account is a decision of the team.
SELF_DELETION_REASONS = ("user_deletion", "deletion_in_progress")

#: Written when a ban is applied again to a member who came back.
RETURNED_AFTER_BAN = "returned_after_ban"

#: What ``enforce`` found on record for an account.
Outcome = namedtuple("Outcome", "banned rejected")
NOTHING = Outcome(False, False)


# --- Fingerprints -----------------------------------------------------------


def _keys():
    """The dedicated erasure key first, like ``hub.ErasedPhoneNumber``."""
    dedicated = getattr(settings, "ERASURE_DIGEST_KEY", "") or ""
    return [
        *([dedicated] if dedicated else []),
        settings.SECRET_KEY,
        *getattr(settings, "SECRET_KEY_FALLBACKS", []),
    ]


def _digests(kind, value):
    """``(digest under the current key, digests under every configured key)``.

    New rows are written under the current key. Lookups try them all, so a
    rotated ``SECRET_KEY`` keeps matching for as long as the old one stays in
    ``SECRET_KEY_FALLBACKS``. The message carries its own prefix: a digest
    here never equals the ``ErasedPhoneNumber`` digest of the same number.
    """
    message = f"crush-return-block:{kind}:{value}".encode()
    found = [
        hmac.new(str(key).encode(), message, hashlib.sha256).hexdigest()
        for key in _keys()
    ]
    return found[0], found


def _email_value(email):
    value = (email or "").strip().lower()
    # The address an erased account is renamed to identifies nobody.
    if not value or value.endswith("@deleted.crush.lu"):
        return ""
    return value


def _phone_value(phone):
    canonical = canonical_phone(phone)
    if canonical:
        return canonical.lstrip("+")
    return "".join(ch for ch in str(phone or "") if ch.isdigit())


def proven_identifiers(user):
    """Everything this account has proven to be its own, as ``{(kind, value)}``.

    The login account itself is one of them: it is what links a member who
    deleted only their profile to the profile they create when they return.
    """
    from allauth.account.models import EmailAddress
    from allauth.socialaccount.models import SocialAccount

    kinds = ReturnBlock.Identifier
    found = {(kinds.ACCOUNT, str(user.pk))}
    for email in EmailAddress.objects.filter(user=user, verified=True).values_list(
        "email", flat=True
    ):
        value = _email_value(email)
        if value:
            found.add((kinds.EMAIL, value))
    for phone in CrushProfile.objects.filter(
        user=user, phone_verified=True
    ).values_list("phone_number", flat=True):
        value = _phone_value(phone)
        if value:
            found.add((kinds.PHONE, value))
    native, oidc_token = CrushProfile.luxid_account_querysets(user.pk)
    luxid_ids = set(native.values_list("uid", flat=True)) | set(
        SocialAccount.objects.filter(
            pk__in=oidc_token.values("account_id")
        ).values_list("uid", flat=True)
    )
    for uid in luxid_ids:
        value = (uid or "").strip()
        if value:
            found.add((kinds.LUXID, value))
    return found


def _matching_rows(user):
    """The fingerprints on record for anything ``user`` has proven."""
    every = [
        digest
        for kind, value in proven_identifiers(user)
        for digest in _digests(kind, value)[1]
    ]
    return ReturnBlock.objects.filter(digest__in=every)


def blocks_on_record(user) -> set:
    """Which staff decisions are on record for this account: a subset of
    ``{BANNED, REJECTED}``."""
    if user is None or not getattr(user, "pk", None):
        return set()
    if not ReturnBlock.objects.exists():
        return set()
    return set(_matching_rows(user).values_list("block", flat=True))


def lookup(term):
    """Rows matching what an administrator typed: an email address, a phone
    number or a LuxID identifier. Nothing can be listed by name, because no
    name, address or number is stored."""
    term = (term or "").strip()
    if not term:
        return ReturnBlock.objects.none()
    kinds = ReturnBlock.Identifier
    candidates = {
        (kinds.EMAIL, _email_value(term)),
        (kinds.PHONE, _phone_value(term)),
        (kinds.LUXID, term),
    }
    every = [
        digest
        for kind, value in candidates
        if value
        for digest in _digests(kind, value)[1]
    ]
    return ReturnBlock.objects.filter(digest__in=every)


# --- What the team decided about an account ---------------------------------


def is_staff_banned(user) -> bool:
    """The team banned this account (not: the member deleted their profile)."""
    reasons = list(
        UserDataConsent.objects.filter(user=user, crushlu_banned=True).values_list(
            "crushlu_ban_reason", flat=True
        )[:1]
    )
    return bool(reasons) and (reasons[0] or "") not in SELF_DELETION_REASONS


def is_staff_rejected(user) -> bool:
    """The team rejected this member's profile and nobody has lifted it.

    ``verification_status`` is the record: members who joined after the
    pre-event review was retired have no submission row at all, and a
    rejected submission of a member who was verified since says nothing.
    """
    return CrushProfile.objects.filter(
        user=user, verification_status="rejected"
    ).exists()


def _staff_decisions(accounts) -> set:
    """What the team decided about these accounts themselves."""
    blocks = set()
    for account in accounts:
        if is_staff_banned(account):
            blocks.add(BANNED)
        if is_staff_rejected(account):
            blocks.add(REJECTED)
    return blocks


def _carried_over(accounts, on_record, own) -> set:
    """Which decisions ``on_record`` for something these accounts have proven
    a deletion carries on to everything else they have proven.

    A member who came back, was recognised by their LuxID and deletes again
    must not shed the decision by having changed their email address in
    between. Two matches are never carried on, because nothing was applied to
    the account while it lived either (``enforce``):

    * on an account of the team, which is exempt from any match;
    * a rejection on a member somebody on the team verified after it.

    ``own`` is what the team decided about these accounts themselves.
    """
    carried = set(on_record)
    if not carried:
        return carried
    if any(_is_team_account(account) for account in accounts):
        return set()
    if (
        REJECTED in carried
        and REJECTED not in own
        and CrushProfile.objects.filter(
            user__in=accounts, verification_status="verified"
        ).exists()
    ):
        carried.discard(REJECTED)
    return carried


def keeps_fingerprint(user) -> bool:
    """A deletion by this member will leave fingerprints behind. The deletion
    pages say so before the member confirms, so this answers exactly what
    ``record_for_deletion`` is going to do."""
    if user is None or not getattr(user, "pk", None):
        return False
    own = _staff_decisions([user])
    return bool(own or _carried_over([user], blocks_on_record(user), own))


def blocks_that_apply(user) -> set:
    """The decisions on record that ``enforce`` acts on for this account:
    none for an account of the team."""
    blocks = blocks_on_record(user)
    if blocks and _is_team_account(user):
        return set()
    return blocks


def recorded_as_banned(user) -> bool:
    """A ban was recorded for this very account when its deletion began.

    ``record_for_deletion`` fingerprints the login account itself together
    with everything it has proven, so this still answers long after the
    erasure replaced the ban reason and removed the profile. It is narrower
    than ``blocks_on_record`` on purpose: a team account that merely matches
    somebody else's ban (a phone number that changed hands) was never banned,
    and deleting its own profile must not turn that match into a ban.
    """
    if user is None or not getattr(user, "pk", None):
        return False
    digests = _digests(ReturnBlock.Identifier.ACCOUNT, str(user.pk))[1]
    return ReturnBlock.objects.filter(digest__in=digests, block=BANNED).exists()


# --- Recording, at deletion -------------------------------------------------


def record_for_deletion(accounts, *, account_survives=True) -> set:
    """Fingerprint a member the team banned or rejected, before they are erased.

    ``accounts`` is the member's account and every account merged into it:
    the merge is staff's statement that they are one person.

    Call it first in a deletion: before ``deletion_in_progress`` replaces the
    ban reason, and before the profile, which carries the rejection, is gone.
    It is safe to call again when a deletion is retried: by then the account
    carries nothing to record, and what the first attempt wrote stays.

    ``account_survives`` is False when the login account's row itself is
    about to be removed (an administrator deleting it in crush-admin): its
    number will never be seen again, so it is not worth a fingerprint.

    Returns the decisions recorded, a subset of ``{BANNED, REJECTED}``.
    """
    accounts = [a for a in accounts if a is not None and getattr(a, "pk", None)]
    blocks = _staff_decisions(accounts)
    if not blocks and not ReturnBlock.objects.exists():
        return set()

    identifiers = set()
    for account in accounts:
        identifiers |= proven_identifiers(account)
    current = {}
    every = []
    for kind, value in identifiers:
        digest, all_digests = _digests(kind, value)
        # Looked up in any case: an earlier, profile-only deletion may have
        # left its decision under this account.
        every.extend(all_digests)
        if account_survives or kind != ReturnBlock.Identifier.ACCOUNT:
            current[digest] = kind

    on_record = list(
        ReturnBlock.objects.filter(digest__in=every).values_list("block", "group")
    )
    # A decision already on record for one of these identifiers travels on
    # with everything else this account has proven since, unless it never
    # applied to the account in the first place (``_carried_over``).
    blocks |= _carried_over(accounts, {block for block, _group in on_record}, blocks)
    if not blocks or not current:
        return set()

    now = timezone.now()
    with transaction.atomic():
        # One person, one group: the rows already on record for a decision
        # that is recorded now. A match that was not carried over stays the
        # other person's, in their own group.
        groups = {group for block, group in on_record if block in blocks}
        group = min(groups, key=str) if groups else uuid.uuid4()
        if len(groups) > 1:
            # Two sets of fingerprints turn out to be one person.
            ReturnBlock.objects.filter(group__in=groups).update(group=group)
        for block in blocks:
            for digest, kind in current.items():
                # Recorded again: the retention clock restarts, so the sweep
                # cannot drop the row right after this deletion.
                ReturnBlock.objects.update_or_create(
                    digest=digest,
                    block=block,
                    defaults={"identifier": kind, "group": group, "created_at": now},
                )
    logger.info(
        "[RETURN-BLOCK] Recorded %s for %s identifier(s) of user pk(s) %s",
        sorted(blocks),
        len(current),
        sorted(a.pk for a in accounts),
    )
    return blocks


def record_quietly(accounts, **kwargs) -> set:
    """``record_for_deletion`` for a deletion that goes on whatever happens
    here (an administrator removing the account row). Never raises."""
    try:
        return _behind_a_savepoint(lambda: record_for_deletion(accounts, **kwargs))
    except Exception:
        logger.exception(
            "[RETURN-BLOCK] Could not record the bans and rejections of user "
            "pk(s) %s before the deletion",
            sorted(getattr(a, "pk", None) or 0 for a in accounts),
        )
        return set()


# --- Applying, when somebody comes back -------------------------------------


def enforce(user, *, rejection=True, profile=None) -> Outcome:
    """Give a returning member the decision the team took before they deleted.

    Looks at what ``user`` has proven right now, so it is called wherever
    something gets proven or a profile appears: sign-in, a confirmed email
    address, a confirmed phone number, a connected LuxID, a new profile, the
    "come back" button, and, as the net under all of them, the shared
    verification claim. Idempotent, and one cheap query while nothing is on
    record, which is nearly always.

    A ban is applied to the account. A rejection is applied to the profile,
    unless ``rejection`` is False: the door and crush-admin are allowed to
    verify a rejected member, and must not have the door's own evidence wiped
    a moment before they do.

    Pass the caller's own ``profile`` instance when it has one: the rejection
    is then written on that object too, so a ``save()`` the caller makes
    afterwards does not put the old status back.

    Nothing is ever applied to an account of the team (staff, administrators,
    active coaches): it is logged for an administrator instead.

    Returns what is on record for this account, applied or already in place.
    """
    if user is None or not getattr(user, "pk", None):
        return NOTHING
    blocks = blocks_on_record(user)
    if not blocks:
        return NOTHING
    if _is_team_account(user):
        # Whoever made this account part of the team decided after the ban
        # or the rejection, and knew the person. A match must not lock a
        # coach out of the door tools on the evening of an event because
        # their new phone number once belonged to a banned member.
        logger.warning(
            "[RETURN-BLOCK] Team account pk=%s proved an identifier of a "
            "member the team had banned or rejected before they deleted (%s): "
            "nothing was applied, for an administrator to look at",
            user.pk,
            ", ".join(sorted(blocks)),
        )
        return NOTHING
    if BANNED in blocks:
        _apply_ban(user)
    if REJECTED in blocks and rejection:
        _apply_rejection(user, profile)
    return Outcome(BANNED in blocks, REJECTED in blocks)


def _behind_a_savepoint(call):
    """Run ``call``; inside a transaction, behind a savepoint.

    For the callers that go on whatever happens here. A database error that
    is only caught leaves the surrounding transaction unusable for its next
    query; rolled back to a savepoint, it does not. Outside a transaction
    there is nothing to protect, and no reason to open one.
    """
    if connection.in_atomic_block:
        with transaction.atomic():
            return call()
    return call()


def enforce_quietly(user, *, profile=None) -> Outcome:
    """``enforce`` for a sign-in, a signup or a confirmation: never raises.

    Those must succeed whatever this lookup does (the table being absent for
    the minutes between a deployment and its migration, for one). The shared
    verification claim calls ``enforce`` itself and does fail: nobody is
    verified on a lookup that could not be made.
    """
    if user is None or not getattr(user, "pk", None):
        return NOTHING
    try:
        return _behind_a_savepoint(lambda: enforce(user, profile=profile))
    except Exception:
        logger.exception(
            "[RETURN-BLOCK] Could not check user pk=%s against the bans and "
            "rejections kept from deleted accounts",
            user.pk,
        )
        return NOTHING


def _is_team_account(user) -> bool:
    """Staff, administrators and active coaches."""
    if user.is_staff or user.is_superuser:
        return True
    from crush_lu.models import CrushCoach

    return CrushCoach.objects.filter(user=user, is_active=True).exists()


def _apply_ban(user) -> bool:
    with transaction.atomic():
        consent, _created = UserDataConsent.objects.select_for_update().get_or_create(
            user=user
        )
        # Already banned by the team, or a deletion is under way and needs its
        # own reason to stay retryable. An account whose member deleted their
        # profile ("user_deletion") is taken over: it must not offer the
        # "come back" button.
        if consent.crushlu_banned and consent.crushlu_ban_reason != "user_deletion":
            return False
        consent.crushlu_banned = True
        consent.crushlu_ban_reason = RETURNED_AFTER_BAN
        consent.crushlu_ban_date = timezone.now()
        consent.crushlu_consent_given = False
        consent.save(
            update_fields=[
                "crushlu_banned",
                "crushlu_ban_reason",
                "crushlu_ban_date",
                "crushlu_consent_given",
                "updated_at",
            ]
        )
    # The login stays active, unlike after the admin action: this ban was
    # applied by a match, a phone number can have changed hands, and the
    # banned page is where the member reads why and how to reach the team.
    logger.warning(
        "[RETURN-BLOCK] User pk=%s proved an identifier of a member the team "
        "had banned before they deleted: the ban was applied again",
        user.pk,
    )
    return True


def _apply_rejection(user, profile=None) -> bool:
    from crush_lu.services.profile_verification import transition_unverified_profile

    if profile is None or profile.user_id != user.pk:
        profile = CrushProfile.objects.filter(user=user).first()
    if profile is None:
        return False
    # The row decides, not a copy the caller may have loaded a while ago.
    status = (
        CrushProfile.objects.filter(pk=profile.pk)
        .values_list("verification_status", flat=True)
        .first()
    )
    if status is None or status == "rejected":
        return False
    if status == "verified":
        # Verified since, by somebody who did not know: un-verifying a member
        # on a match alone is the team's call, not this module's.
        logger.warning(
            "[RETURN-BLOCK] Verified profile pk=%s proved an identifier of a "
            "member whose profile the team had rejected before they deleted: "
            "left verified, for the team to look at",
            profile.pk,
        )
        return False
    if not transition_unverified_profile(
        profile, target_status="rejected", transition_from=("incomplete", "pending")
    ):
        return False
    logger.warning(
        "[RETURN-BLOCK] Profile pk=%s belongs to a member whose profile the "
        "team had rejected before they deleted: the rejection was applied again",
        profile.pk,
    )
    try:
        # The helper writes with QuerySet.update(), which skips post_save.
        from crush_lu.signals import sync_profile_to_outlook

        sync_profile_to_outlook(
            sender=CrushProfile, instance=profile, created=False, update_fields=None
        )
    except Exception:
        logger.exception(
            "[RETURN-BLOCK] Outlook sync failed for profile pk=%s", profile.pk
        )
    return True


# --- Lifting, when the team overrules ---------------------------------------


def lift(user, block) -> int:
    """The team overruled ``block`` for this member: drop their fingerprints.

    Every row of the person goes, not only the ones this account matches.
    Otherwise the number they confirm next week would match what is left and
    undo the team's decision without anybody noticing.
    """
    if user is None or not getattr(user, "pk", None):
        return 0
    if not ReturnBlock.objects.exists():
        return 0
    groups = set(
        _matching_rows(user).filter(block=block).values_list("group", flat=True)
    )
    if not groups:
        return 0
    deleted, _per_model = ReturnBlock.objects.filter(
        group__in=groups, block=block
    ).delete()
    logger.info(
        "[RETURN-BLOCK] Lifted %s fingerprint(s) (%s) for user pk=%s",
        deleted,
        block,
        user.pk,
    )
    return deleted


# --- The team's own actions, from crush-admin --------------------------------


def is_erased_account(user) -> bool:
    """A whole-account deletion left only this shell (``_anonymize_login_account``)."""
    return user.username == f"deleted_user_{user.pk}" or (user.email or "").endswith(
        "@deleted.crush.lu"
    )


def ban(user) -> bool:
    """Ban an account from crush-admin. True when this call banned it.

    An account whose member deleted their own profile carries the same flag,
    with the reason "user_deletion". That member can come back on their own,
    so the team must be able to ban the account for real: the reason is
    replaced and the login switched off, like for any other ban. An account
    the team already banned, and one whose deletion is still running, are
    left as they are.
    """
    with transaction.atomic():
        consent, _created = UserDataConsent.objects.select_for_update().get_or_create(
            user=user
        )
        if consent.crushlu_banned and consent.crushlu_ban_reason != "user_deletion":
            return False
        consent.crushlu_banned = True
        consent.crushlu_ban_reason = "admin_action"
        consent.crushlu_ban_date = timezone.now()
        consent.crushlu_consent_given = False
        consent.save()
        if user.is_active:
            user.is_active = False
            user.save(update_fields=["is_active"])
    return True


def unban(user) -> str:
    """Lift a ban from crush-admin. Returns what happened.

    ``"erased"``: the account was deleted and anonymised; there is nobody to
    let back in, and switching its login back on would revive an empty shell.
    ``"deleting"``: a deletion did not finish; opening the account again
    would hand the member a half-deleted profile, so it has to finish first.
    ``"not_banned"``: nothing to do. ``"unbanned"``: the flag is cleared, the
    login is active again and the fingerprints that would bring the ban back
    are gone. The member is asked for their consent again on their next visit.

    One action for every other reason on purpose: for a member who deleted
    their own profile it does what the "come back" button does.
    """
    if is_erased_account(user):
        return "erased"
    with transaction.atomic():
        consent = (
            UserDataConsent.objects.select_for_update()
            .filter(user=user, crushlu_banned=True)
            .first()
        )
        if consent is None:
            return "not_banned"
        if consent.crushlu_ban_reason == "deletion_in_progress":
            return "deleting"
        consent.crushlu_banned = False
        consent.crushlu_ban_reason = ""
        consent.crushlu_ban_date = None
        consent.save()
        if not user.is_active:
            user.is_active = True
            user.save(update_fields=["is_active"])
        lift(user, BANNED)
    return "unbanned"


#: How crush-admin words each reason an account is shut out of Crush.lu.
_ADMIN_REASONS = {
    "user_deletion": "deleted their own profile, may come back",
    "deletion_in_progress": "deletion not finished",
    "admin_action": "admin action",
    "terms_violation": "terms violation",
    RETURNED_AFTER_BAN: "returned after a ban",
}


def admin_summary(consent) -> tuple:
    """``(state, text)`` for crush-admin (English, like the rest of it).

    ``state`` is ``""`` (nothing in the way), ``"left"`` (the member deleted
    their own profile: not a ban) or ``"banned"`` (a decision of the team).
    """
    if consent is None or not consent.crushlu_banned:
        return "", "Not banned"
    reason = consent.crushlu_ban_reason or ""
    since = (
        consent.crushlu_ban_date.strftime("%Y-%m-%d")
        if consent.crushlu_ban_date
        else "unknown date"
    )
    wording = _ADMIN_REASONS.get(reason, reason or "unknown reason")
    if reason in SELF_DELETION_REASONS:
        return "left", f"Left Crush.lu on {since} ({wording})"
    return "banned", f"BANNED since {since} ({wording})"
