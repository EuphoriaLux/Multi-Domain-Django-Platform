"""Deliver due booking notices once (what the BookingNoticeDispatch timer does).

Usage:
    python manage.py dispatch_booking_notices

Logic: ``crush_lu/services/notice_outbox.py``; endpoint:
``crush_lu/api_admin_booking_notices.py``.
"""

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Deliver due booking notices once (bounded)."

    def handle(self, *args, **options):
        from crush_lu.api_admin_booking_notices import run_dispatch

        counts = run_dispatch()
        summary = ", ".join(f"{key}={value}" for key, value in sorted(counts.items()))
        self.stdout.write(
            self.style.SUCCESS(f"Booking notices: {summary or 'nothing due'}")
        )
