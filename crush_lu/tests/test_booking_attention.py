"""The staff queue, the coach tile and the KPI line for unresolved bookings.

Paths are literal (AGENTS.md: reverse() resolves against the wrong urlconf in
tests). Mail goes to the test outbox.
"""

from datetime import timedelta
from unittest import mock

from django.contrib.auth.models import User
from django.core import mail
from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone

from crush_lu.models import CrushCoach
from crush_lu.models.booking_cases import BookingCase
from crush_lu.models.booking_notices import BookingNotice
from crush_lu.services import booking_attention
from crush_lu.services.booking_cases import open_case, resolve_case
from crush_lu.services.booking_notices import enqueue
from crush_lu.services.weekly_kpis import compute_weekly_snapshot
from crush_lu.tests.test_crush_credit import CreditFixture

QUEUE = "/crush-admin/bookings/attention/"
SEND = "crush_lu.email_helpers.send_domain_email"
ON = {"BOOKING_NOTICE_OUTBOX_ENABLED": "on"}
Kind = BookingNotice.Kind
Status = BookingNotice.Status


@override_settings(ROOT_URLCONF="azureproject.urls_crush")
class _Fixture(CreditFixture):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.member = self._user("guest@crush.lu")
        self.target = self._event(hours_away=96, max_participants=10)
        self.seat = self._registration(self.target, self.member, status="confirmed")
        self.boss = User.objects.create_superuser("boss@crush.lu", "boss@crush.lu", "x")
        mail.outbox = []

    def _notice(self, status=Status.FAILED, kind=Kind.REGISTRATION_RECEIVED, **fields):
        with override_settings(**ON):
            notice, _created = enqueue(kind, self.seat)
        BookingNotice.objects.filter(pk=notice.pk).update(status=status, **fields)
        notice.refresh_from_db()
        return notice

    def _case(self):
        case, _created = open_case(
            BookingCase.Kind.STALE_PRICE, registration=self.seat, detail="Old price"
        )
        return case


class AttentionSourcesTests(_Fixture):
    def _stuck(self):
        return list(booking_attention.stuck_notices())

    def test_a_failed_notice_is_listed_and_a_sent_one_is_not(self):
        notice = self._notice()
        self.assertEqual(self._stuck(), [notice])
        BookingNotice.objects.update(status=Status.SENT)
        self.assertEqual(self._stuck(), [])

    def test_a_waiting_notice_is_listed_only_once_it_is_overdue(self):
        now = timezone.now()
        notice = self._notice(Status.PENDING)
        self.assertEqual(self._stuck(), [])
        # In backoff: due later, so nothing is wrong yet.
        BookingNotice.objects.update(
            created_at=now - timedelta(hours=2),
            next_attempt_at=now + timedelta(hours=5),
        )
        self.assertEqual(self._stuck(), [])
        BookingNotice.objects.update(next_attempt_at=now - timedelta(minutes=20))
        self.assertEqual(self._stuck(), [notice])
        BookingNotice.objects.update(next_attempt_at=None)
        self.assertEqual(self._stuck(), [notice])

    def test_a_shadow_row_never_needs_attention(self):
        self._notice(Status.SHADOW, created_at=timezone.now() - timedelta(days=2))
        self.assertEqual(self._stuck(), [])

    def test_unreached_promotion_is_listed_once(self):
        self.seat.waitlist_promoted_at = timezone.now() - timedelta(hours=1)
        self.seat.save(update_fields=["waitlist_promoted_at"])
        self.assertEqual(list(booking_attention.unreached_promotions()), [self.seat])
        self.assertEqual(booking_attention.attention_count(), 1)
        # Its own failed notice carries the retry button, so it moves there.
        self._notice(kind=Kind.WAITLIST_PROMOTED)
        self.assertEqual(list(booking_attention.unreached_promotions()), [])
        self.assertEqual(booking_attention.attention_count(), 1)

    def test_a_notice_without_registration_does_not_hide_promotions(self):
        """NOT IN with a NULL matches nothing, so it is filtered out."""
        self.seat.waitlist_promoted_at = timezone.now() - timedelta(hours=1)
        self.seat.save(update_fields=["waitlist_promoted_at"])
        self._notice(kind=Kind.WAITLIST_PROMOTED, registration=None)
        self.assertEqual(list(booking_attention.unreached_promotions()), [self.seat])


class AttentionPageTests(_Fixture):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.boss)

    def _post(self, **data):
        response = self.client.post(QUEUE, data, follow=True)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_only_superusers_get_in(self):
        coach = User.objects.create_user("c@crush.lu", "c@crush.lu", "x", is_staff=True)
        CrushCoach.objects.create(user=coach, is_active=True)
        case = self._case()
        self.client.force_login(coach)
        self.assertEqual(self.client.get(QUEUE).status_code, 302)
        self.client.post(QUEUE, {"action": "resolve_case", "id": case.pk, "note": "x"})
        case.refresh_from_db()
        self.assertEqual(case.status, BookingCase.Status.OPEN)

    def test_empty_page(self):
        content = self.client.get(QUEUE).content.decode()
        self.assertIn("No open payment cases.", content)
        self.assertIn("No failed or overdue booking emails.", content)

    def test_page_lists_all_three_sources(self):
        case, notice = self._case(), self._notice()
        other = self._registration(self.target, self._user("p@crush.lu"), "confirmed")
        other.waitlist_promoted_at = timezone.now() - timedelta(hours=1)
        other.save(update_fields=["waitlist_promoted_at"])
        content = self.client.get(QUEUE).content.decode()
        self.assertIn(f'data-case="{case.pk}"', content)
        self.assertIn("Ask for a top-up, issue credit, or refund", content)
        self.assertIn(f'data-notice="{notice.pk}"', content)
        self.assertIn(f'data-promotion="{other.pk}"', content)

    def test_index_shows_the_count(self):
        self._case()
        content = self.client.get("/crush-admin/").content.decode()
        self.assertIn("Bookings to settle (1)", content)

    def test_closing_a_case_needs_a_note(self):
        case = self._case()
        self._post(action="resolve_case", id=case.pk, note="  ")
        case.refresh_from_db()
        self.assertEqual(case.status, BookingCase.Status.OPEN)
        self._post(action="resolve_case", id=case.pk, note="Credited 5 euro")
        case.refresh_from_db()
        self.assertEqual(case.status, BookingCase.Status.RESOLVED)
        self.assertEqual(case.resolved_by, self.boss)
        self.assertEqual(case.resolution_note, "Credited 5 euro")

    def test_a_second_close_keeps_the_first_note(self):
        case = self._case()
        self._post(action="resolve_case", id=case.pk, note="first")
        content = self._post(action="resolve_case", id=case.pk, note="second")
        self.assertIn("already closed", content)
        case.refresh_from_db()
        self.assertEqual(case.resolution_note, "first")

    @override_settings(**ON)
    def test_send_again_delivers_the_email(self):
        notice = self._notice(attempt_count=6)
        self._post(action="retry_notice", id=notice.pk)
        notice.refresh_from_db()
        self.assertEqual(notice.status, Status.SENT)
        self.assertEqual([m.to for m in mail.outbox], [[self.member.email]])

    @override_settings(**ON)
    def test_send_again_during_an_outage_says_so_and_stays_queued(self):
        notice = self._notice(attempt_count=6)
        with mock.patch(SEND, side_effect=OSError("down")):
            content = self._post(action="retry_notice", id=notice.pk)
        self.assertIn("Still not delivered", content)
        notice.refresh_from_db()
        self.assertEqual((notice.status, notice.attempt_count), (Status.PENDING, 1))

    def test_send_again_is_refused_while_the_outbox_is_off(self):
        notice = self._notice()
        content = self._post(action="retry_notice", id=notice.pk)
        self.assertIn("switched off", content)
        notice.refresh_from_db()
        self.assertEqual(notice.status, Status.FAILED)
        self.assertEqual(mail.outbox, [])

    def test_told_them_myself_closes_without_sending(self):
        notice = self._notice()
        self._post(action="close_notice", id=notice.pk)
        notice.refresh_from_db()
        self.assertEqual(notice.status, Status.STALE)
        self.assertEqual(mail.outbox, [])
        self.assertEqual(booking_attention.attention_count(), 0)

    def test_a_sent_notice_can_be_neither_closed_nor_resent(self):
        notice = self._notice(Status.SENT)
        with override_settings(**ON):
            self._post(action="retry_notice", id=notice.pk)
        self._post(action="close_notice", id=notice.pk)
        notice.refresh_from_db()
        self.assertEqual(notice.status, Status.SENT)
        self.assertEqual(mail.outbox, [])

    def test_bad_input_is_not_an_error_page(self):
        for data in ({"action": "nope"}, {"action": "close_notice", "id": "x"}, {}):
            self._post(**data)


class CoachTileTests(_Fixture):
    MARK = "data-booking-email-failed"

    def setUp(self):
        super().setUp()
        user = self._user("coach@crush.lu")
        self.coach = CrushCoach.objects.create(user=user, is_active=True)
        self.client.force_login(user)

    def _page(self):
        response = self.client.get(f"/en/coach/events/{self.target.pk}/")
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_the_events_own_coach_sees_the_member_and_no_money(self):
        self.target.coaches.add(self.coach)
        self._notice(kind=Kind.PAYMENT_CONFIRMED, last_error="SMTP secret")
        self._case()
        content = self._page()
        self.assertIn(self.MARK, content)
        self.assertNotIn("SMTP secret", content)
        self.assertNotIn("Old price", content)

    def test_another_coach_sees_nothing(self):
        self._notice()
        self.assertNotIn(self.MARK, self._page())

    def test_an_outdated_failure_is_not_shown(self):
        """The waitlist email failed, but they have a seat since."""
        self.target.coaches.add(self.coach)
        self._notice(kind=Kind.WAITLIST_JOINED)
        self.assertNotIn(self.MARK, self._page())

    def test_a_failure_from_an_earlier_sign_up_is_not_shown(self):
        self.target.coaches.add(self.coach)
        self._notice()
        self.seat.registered_at = timezone.now() + timedelta(seconds=5)
        self.seat.save(update_fields=["registered_at"])
        self.assertNotIn(self.MARK, self._page())


class ReliabilityKpiTests(_Fixture):
    def test_counts_for_the_week(self):
        self._notice()
        case = self._case()
        today = timezone.localdate()
        monday = today - timedelta(days=today.weekday())
        expected = {
            "booking_notices_sent": 0,
            "booking_notices_failed": 1,
            "booking_cases_opened": 1,
            "booking_cases_open": 1,
        }
        self.assertEqual(compute_weekly_snapshot(monday)["booking"], expected)
        resolve_case(case, actor=self.boss, note="done")
        self.assertEqual(
            compute_weekly_snapshot(monday)["booking"],
            {**expected, "booking_cases_open": 0},
        )
        self.assertEqual(
            compute_weekly_snapshot(monday - timedelta(days=7))["booking"],
            dict.fromkeys(expected, 0),
        )

    def test_opening_a_case_reaches_the_console_log(self):
        """infra/booking-alerts.bicep matches this text at ERROR."""
        with self.assertLogs("crush_lu.services.booking_cases", "ERROR") as logs:
            self._case()
        self.assertIn("[booking_case] opened", logs.output[0])
