"""GDPR data-minimization retention sweep.

Prunes personal-data tables whose rows have no operational value past a
bounded retention window, per the crush.lu GDPR retention rule (launch
checklist item 4). Runs dry-run by default; the scheduled caller
(``GdprRetention`` Azure Function -> ``POST /api/admin/gdpr-retention/``)
passes ``--apply``.

Categories and default windows (override via ``settings.GDPR_RETENTION``)::

    {
        "phone_otp_days": 30,        # PhoneOTP: phone number + code hash
        "daily_activity_days": 90,   # DailyUserActivity WAU rows
        "call_attempt_days": 365,    # CallAttempt screening-call audit trail
        "custom_sms_batch_days": 365, # Custom SMS batches (message + member ids)
        "event_preference_days": 30, # preferences + named group schedule
        "erased_phone_days": 90,     # ErasedPhoneNumber erasure tombstones
        "return_block_days": 1095,   # ReturnBlock: ban/rejection fingerprints
        "real_person_check_notes_days": 365,  # coach notes + checklist, blanked
    }

Real-person check rows (``ConnectRealPersonCheck``) are not deleted: the sweep
blanks the coach's ``notes`` and ``checklist`` once the check is older than its
window (measured from ``coalesce(decided_at, lease_expires_at, claimed_at)``),
and closes open claims whose lease has lapsed as ``released``. The outcome rows
stay as the audit trail of who was checked and how.

``DailyUserActivity`` pruning delegates to the existing
``cleanup_daily_activity`` command so the window logic lives in one place.

The sweep also deletes orphaned social login photos from storage
(``users/<id>/social_cache/``): copies whose member no longer has that provider
connected, was erased or is banned from Crush.lu. Deleting a SocialAccount
already removes its copy inline; this catches what a storage outage left
behind (see ``crush_lu.social_photos.sweep_orphaned_social_photo_cache``).

Usage:
    # Preview what would be deleted (safe default)
    python manage.py gdpr_retention_cleanup

    # Actually delete
    python manage.py gdpr_retention_cleanup --apply

    # One-off window overrides
    python manage.py gdpr_retention_cleanup --phone-otp-days 14 --apply
"""

from datetime import timedelta

import logging
from django.conf import settings
import time

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q
from django.db.models.functions import Coalesce
from django.utils import timezone

from crush_lu.models.custom_sms import CustomSmsBatch
from crush_lu.models.events import CuratedEventGroup, EventRegistrationPreference
from crush_lu.models.oauth_state import OAuthState
from crush_lu.models.phone_otp import PhoneOTP
from crush_lu.models.profiles import CallAttempt, DailyUserActivity
from crush_lu.models.real_person_check import ConnectRealPersonCheck
from crush_lu.models.return_block import ReturnBlock
from crush_lu.social_photos import sweep_orphaned_social_photo_cache
from hub.models import ErasedPhoneNumber

logger = logging.getLogger(__name__)

# The GdprRetention endpoint runs this synchronously under _call_admin_endpoint's
# 60s HTTP timeout. A single bulk DELETE of a large first-run backlog could
# exceed it (and gunicorn's 120s cap), leaving the weekly job perpetually
# failed. Delete in chunks under a wall-clock budget instead; the sweep is
# idempotent (re-queries expired rows), so the next weekly run resumes.
RETENTION_TIME_BUDGET_SECONDS = 45
RETENTION_CHUNK_SIZE = 2000
# Orphaned social photo files deleted per run (one storage call each).
SOCIAL_CACHE_SWEEP_LIMIT = 500

DEFAULT_RETENTION = {
    "phone_otp_days": 30,
    "daily_activity_days": 90,
    "call_attempt_days": 365,
    # Custom SMS batches: the composed message plus the member ids of a
    # manual audience. Same window as the CallAttempt rows they explain.
    "custom_sms_batch_days": 365,
    # Speed-dating preference rows (gender preference is Art. 9-adjacent):
    # organiser-only input for composing the group, worthless once the event
    # is a month behind us. Window measured from the event's start time.
    "event_preference_days": 30,
    # ErasedPhoneNumber: keyed digest of an erased member's number, kept only so
    # a late WhatsApp webhook or Hub send is stored sanitised. Late deliveries
    # arrive within minutes or days, so the suppression record is not kept
    # beyond this window (it also bounds retention if a number is reassigned).
    "erased_phone_days": 90,
    # ReturnBlock: keyed fingerprints that keep a ban or a rejection by the
    # team in force after the member deleted their account (review M15,
    # decision D7). Three years, counted from the deletion that recorded
    # them; after that the member may sign up again like anybody else.
    "return_block_days": 1095,
    # Connect real-person check: the coach's notes and checklist about a member
    # are blanked once the check is this old. The outcome row itself stays.
    "real_person_check_notes_days": 365,
}


class Command(BaseCommand):
    help = (
        "Prune personal-data tables past their GDPR retention windows "
        "(dry-run unless --apply is passed)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply",
            action="store_true",
            help="Actually delete rows. Default is a dry-run report.",
        )
        parser.add_argument("--phone-otp-days", type=int, default=None)
        parser.add_argument("--daily-activity-days", type=int, default=None)
        parser.add_argument("--call-attempt-days", type=int, default=None)
        parser.add_argument("--custom-sms-batch-days", type=int, default=None)
        parser.add_argument("--event-preference-days", type=int, default=None)
        parser.add_argument("--erased-phone-days", type=int, default=None)
        parser.add_argument("--return-block-days", type=int, default=None)
        parser.add_argument("--real-person-check-notes-days", type=int, default=None)

    def handle(self, *args, **options):
        apply_changes = options["apply"]
        configured = getattr(settings, "GDPR_RETENTION", {}) or {}
        windows = {**DEFAULT_RETENTION, **configured}

        # `opt if opt is not None else window` — NOT `opt or window`: 0 is a
        # valid boundary for a destructive purge ("delete everything older
        # than now"), and an `or` chain would silently fall back to the
        # default window, leaving up to 30/90/365 days of data behind.
        def _window(cli_value, key):
            return cli_value if cli_value is not None else windows[key]

        phone_days = _window(options["phone_otp_days"], "phone_otp_days")
        activity_days = _window(options["daily_activity_days"], "daily_activity_days")
        call_days = _window(options["call_attempt_days"], "call_attempt_days")
        batch_days = _window(options["custom_sms_batch_days"], "custom_sms_batch_days")
        pref_days = _window(options["event_preference_days"], "event_preference_days")
        erased_days = _window(options["erased_phone_days"], "erased_phone_days")
        block_days = _window(options["return_block_days"], "return_block_days")
        rpc_days = _window(
            options["real_person_check_notes_days"], "real_person_check_notes_days"
        )

        # A negative window (CLI or GDPR_RETENTION) produces a cutoff in the
        # future, so `created_at < cutoff` would match — and delete — every
        # row in the category. Reject it rather than purge everything. For
        # event preferences a negative window is doubly wrong: the cutoff is
        # measured from the event's start, so it would delete preferences for
        # events that have not happened yet.
        for label, value in (
            ("phone_otp_days", phone_days),
            ("daily_activity_days", activity_days),
            ("call_attempt_days", call_days),
            ("custom_sms_batch_days", batch_days),
            ("event_preference_days", pref_days),
            ("erased_phone_days", erased_days),
            ("return_block_days", block_days),
            ("real_person_check_notes_days", rpc_days),
        ):
            if value < 0:
                raise CommandError(
                    f"Retention window {label!r} must be >= 0 (got {value}). "
                    "A negative window makes a future cutoff that would delete "
                    "every row in the category."
                )

        mode = "APPLY" if apply_changes else "DRY-RUN"
        self.stdout.write(f"GDPR retention sweep [{mode}]")

        now = timezone.now()
        deadline = time.monotonic() + RETENTION_TIME_BUDGET_SECONDS
        total_deleted = 0
        budget_hit = False

        # Expired OAuth states include client metadata and no longer have
        # operational value. Reuse the scheduled sweep's bounded deletion.
        oauth_qs = OAuthState.objects.filter(expires_at__lte=now)
        if apply_changes:
            deleted, budget_hit = self._delete_in_chunks(
                oauth_qs, deadline, order_by="expires_at"
            )
            total_deleted += deleted
            self.stdout.write(f"  Expired OAuthState: deleted {deleted}")
        else:
            self.stdout.write(f"  Expired OAuthState: {oauth_qs.count()} row(s)")

        # 1. PhoneOTP — phone number + code hash, worthless after expiry.
        otp_qs = PhoneOTP.objects.filter(
            created_at__lt=now - timedelta(days=phone_days)
        )
        if apply_changes and not budget_hit:
            deleted, budget_hit = self._delete_in_chunks(
                otp_qs, deadline, order_by="created_at"
            )
            total_deleted += deleted
            self.stdout.write(f"  PhoneOTP older than {phone_days}d: deleted {deleted}")
        elif not apply_changes:
            self.stdout.write(
                f"  PhoneOTP older than {phone_days}d: {otp_qs.count()} row(s)"
            )

        # 2. CallAttempt — screening-call audit trail with PII notes.
        if not budget_hit:
            call_qs = CallAttempt.objects.filter(
                attempt_date__lt=now - timedelta(days=call_days)
            )
            if apply_changes:
                deleted, budget_hit = self._delete_in_chunks(
                    call_qs, deadline, order_by="attempt_date"
                )
                total_deleted += deleted
                self.stdout.write(
                    f"  CallAttempt older than {call_days}d: deleted {deleted}"
                )
            else:
                self.stdout.write(
                    f"  CallAttempt older than {call_days}d: "
                    f"{call_qs.count()} row(s)"
                )

        # 2b. CustomSmsBatch — the message and (for manual audiences) the
        # member ids behind a Custom SMS run; nothing to resume once its
        # CallAttempt audit rows have aged out. Measured from the batch's
        # last log/undo (last_activity_at), not its creation, so a list
        # resumed late is not deleted from under its own fresh audit rows.
        if not budget_hit:
            batch_qs = CustomSmsBatch.objects.filter(
                last_activity_at__lt=now - timedelta(days=batch_days)
            )
            if apply_changes:
                deleted, budget_hit = self._delete_in_chunks(
                    batch_qs, deadline, order_by="last_activity_at"
                )
                total_deleted += deleted
                self.stdout.write(
                    f"  CustomSmsBatch inactive for {batch_days}d: deleted {deleted}"
                )
            else:
                self.stdout.write(
                    f"  CustomSmsBatch inactive for {batch_days}d: "
                    f"{batch_qs.count()} row(s)"
                )

        # 3. DailyUserActivity — WAU snapshot rows. Prune through the same
        # bounded loop (mirrors cleanup_daily_activity's date cutoff) so a large
        # activity backlog can't blow the budget after the earlier categories.
        if not budget_hit:
            activity_cutoff = timezone.localdate() - timedelta(days=activity_days)
            activity_qs = DailyUserActivity.objects.filter(
                activity_date__lt=activity_cutoff
            )
            if apply_changes:
                deleted, budget_hit = self._delete_in_chunks(
                    activity_qs, deadline, order_by="activity_date"
                )
                total_deleted += deleted
                self.stdout.write(
                    f"  DailyUserActivity older than {activity_days}d: "
                    f"deleted {deleted}"
                )
            else:
                self.stdout.write(
                    f"  DailyUserActivity older than {activity_days}d: "
                    f"{activity_qs.count()} row(s)"
                )

        # 4. Curated group lineage — named rosters and exact pairings are
        # derived dating/preference information. The aggregate fairness proof
        # and digest have served their support window once the event is a month
        # behind us, so prune the group root and its cascaded member/schedule
        # rows before pruning the raw preference snapshots below. Event and
        # registration history remain intact.
        if not budget_hit:
            group_qs = CuratedEventGroup.objects.filter(
                event__date_time__lt=now - timedelta(days=pref_days)
            )
            if apply_changes:
                deleted, budget_hit = self._delete_in_chunks(
                    group_qs, deadline, order_by="event__date_time"
                )
                total_deleted += deleted
                self.stdout.write(
                    "  Curated group roster/schedule data for events older than "
                    f"{pref_days}d: deleted {deleted} row(s), including cascades"
                )
            else:
                self.stdout.write(
                    "  Curated groups for events older than "
                    f"{pref_days}d: {group_qs.count()} group(s)"
                )

        # 5. EventRegistrationPreference — speed-dating and mixer preference
        # snapshots (age range / languages / preferred genders). The
        # registration row itself is untouched; only the preference side row
        # is pruned, once the event started more than the window ago.
        if not budget_hit:
            pref_qs = EventRegistrationPreference.objects.filter(
                registration__event__date_time__lt=now - timedelta(days=pref_days)
            )
            if apply_changes:
                # Ordered by the event date, not created_at: expiry is keyed
                # off the event, and a preference submitted months before a
                # recent event is younger data than a last-minute registration
                # for a much older one. Ordering by row age would delete the
                # former first and leave the oldest special-category data
                # behind when the budget truncates the sweep.
                deleted, budget_hit = self._delete_in_chunks(
                    pref_qs, deadline, order_by="registration__event__date_time"
                )
                total_deleted += deleted
                self.stdout.write(
                    f"  EventRegistrationPreference for events older than "
                    f"{pref_days}d: deleted {deleted}"
                )
            else:
                self.stdout.write(
                    f"  EventRegistrationPreference for events older than "
                    f"{pref_days}d: {pref_qs.count()} row(s)"
                )

        # 6. ErasedPhoneNumber — erasure tombstones past their window.
        if not budget_hit:
            erased_qs = ErasedPhoneNumber.objects.filter(
                created_at__lt=now - timedelta(days=erased_days)
            )
            if apply_changes:
                deleted, budget_hit = self._delete_in_chunks(
                    erased_qs, deadline, order_by="created_at"
                )
                total_deleted += deleted
                self.stdout.write(
                    f"  ErasedPhoneNumber older than {erased_days}d: "
                    f"deleted {deleted}"
                )
            else:
                self.stdout.write(
                    f"  ErasedPhoneNumber older than {erased_days}d: "
                    f"{erased_qs.count()} row(s)"
                )

        # 6b. ReturnBlock — fingerprints of members the team banned or
        # rejected before they deleted. Once the window is over the decision
        # no longer follows them.
        if not budget_hit:
            block_qs = ReturnBlock.objects.filter(
                created_at__lt=now - timedelta(days=block_days)
            )
            if apply_changes:
                deleted, budget_hit = self._delete_in_chunks(
                    block_qs, deadline, order_by="created_at"
                )
                total_deleted += deleted
                self.stdout.write(
                    f"  ReturnBlock older than {block_days}d: deleted {deleted}"
                )
            else:
                self.stdout.write(
                    f"  ReturnBlock older than {block_days}d: "
                    f"{block_qs.count()} row(s)"
                )

        # 7. Connect real-person checks: close lapsed claims, blank old notes.
        # Updates, not deletes: the outcome rows stay as the audit trail.
        if not budget_hit:
            budget_hit = self._sweep_real_person_checks(
                now, rpc_days, deadline, apply_changes
            )

        # 8. Orphaned social login photos in storage. Last, because listing
        # the users/ prefix is the slowest step; bounded by count and by the
        # same deadline. A storage error is logged and reported, not raised:
        # the database categories above are already committed.
        if not budget_hit:
            try:
                found, deleted, budget_hit = sweep_orphaned_social_photo_cache(
                    apply=apply_changes,
                    deadline=deadline,
                    limit=SOCIAL_CACHE_SWEEP_LIMIT,
                )
            except Exception:  # noqa: BLE001 - reported below, next run retries
                logger.exception("Orphaned social photo cache sweep failed")
                self.stdout.write(
                    self.style.WARNING(
                        "  Orphaned social photo cache: storage error, skipped"
                    )
                )
            else:
                if apply_changes:
                    self.stdout.write(
                        f"  Orphaned social photo cache: deleted {deleted} "
                        f"of {found} file(s)"
                    )
                else:
                    self.stdout.write(f"  Orphaned social photo cache: {found} file(s)")

        if apply_changes and budget_hit:
            self.stdout.write(
                self.style.WARNING(
                    f"Time budget reached — {total_deleted} row(s) deleted so far; "
                    "remaining expired rows will be pruned on the next sweep."
                )
            )
        elif apply_changes:
            self.stdout.write(
                self.style.SUCCESS(
                    f"Retention sweep applied — {total_deleted} row(s) deleted."
                )
            )
        else:
            self.stdout.write("Dry-run only — re-run with --apply to delete.")

    def _sweep_real_person_checks(self, now, notes_days, deadline, apply_changes):
        """Close lapsed open claims and blank notes/checklist of old checks.

        Returns True when the time budget ran out. Blanking is an UPDATE, so it
        does not fit ``_delete_in_chunks``; it walks the oldest rows first in
        pk-bounded batches under the same deadline, and only touches rows that
        still hold something, so a re-run is idempotent and the dry-run count
        is the real work.
        """
        lapsed_qs = ConnectRealPersonCheck.objects.filter(
            status=ConnectRealPersonCheck.STATUS_OPEN
        ).filter(Q(lease_expires_at__lte=now) | Q(lease_expires_at__isnull=True))
        if apply_changes:
            closed = lapsed_qs.update(status=ConnectRealPersonCheck.STATUS_RELEASED)
            self.stdout.write(f"  Lapsed real-person claims: closed {closed}")
        else:
            self.stdout.write(
                f"  Lapsed real-person claims: {lapsed_qs.count()} row(s)"
            )

        cutoff = now - timedelta(days=notes_days)
        stale_qs = (
            ConnectRealPersonCheck.objects.annotate(
                _last_touched=Coalesce("decided_at", "lease_expires_at", "claimed_at")
            )
            .filter(_last_touched__lt=cutoff)
            .filter(
                ~Q(notes="")
                | ~Q(checklist={})
                | Q(contact_preference__isnull=False)
                | Q(contact_availability__isnull=False)
            )
        )
        if not apply_changes:
            self.stdout.write(
                f"  Real-person check notes older than {notes_days}d: "
                f"{stale_qs.count()} row(s)"
            )
            return False
        blanked = 0
        ordered = stale_qs.order_by("_last_touched", "pk")
        while True:
            pks = list(ordered.values_list("pk", flat=True)[:RETENTION_CHUNK_SIZE])
            if not pks:
                break
            # Re-apply the filter to the write: a row refreshed since selection
            # must survive.
            # The member's contact answer goes with the coach's notes.
            blanked += stale_qs.filter(pk__in=pks).update(
                notes="",
                checklist={},
                contact_preference=None,
                contact_availability=None,
            )
            if time.monotonic() >= deadline:
                self.stdout.write(
                    f"  Real-person check notes older than {notes_days}d: "
                    f"blanked {blanked}"
                )
                return True
        self.stdout.write(
            f"  Real-person check notes older than {notes_days}d: blanked {blanked}"
        )
        return False

    def _delete_in_chunks(
        self, queryset, deadline, order_by, chunk_size=RETENTION_CHUNK_SIZE
    ):
        """Delete a filtered queryset in bounded batches, oldest first, stopping
        at the wall-clock deadline. Returns (deleted_count, budget_exhausted).

        Ordering by the age field (asc) with a pk tiebreaker guarantees the
        oldest expired PII is deleted first, so a budget-truncated run can never
        indefinitely leave the oldest rows behind while newer rows keep ageing
        in. Each batch re-queries the (shrinking) filtered set, so the deletes
        stay small and the loop makes progress; the next scheduled run prunes
        whatever is left.
        """
        ordered = queryset.order_by(order_by, "pk")
        total = 0
        while True:
            pks = list(ordered.values_list("pk", flat=True)[:chunk_size])
            if not pks:
                return total, False
            # Re-apply the category's own filter (cutoff) to the delete: a
            # row refreshed after it was selected must survive.
            deleted, _ = queryset.filter(pk__in=pks).delete()
            total += deleted
            if time.monotonic() >= deadline:
                return total, True
