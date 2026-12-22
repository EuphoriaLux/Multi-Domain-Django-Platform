"""PostgreSQL regression for a Mollie checkout racing door cash."""

import time
from concurrent.futures import ThreadPoolExecutor
from queue import Queue

import pytest
from django.db import connection, connections, transaction

# Selected by the CI PostgreSQL job (`pytest -m postgres`); SQLite skips the races.
pytestmark = pytest.mark.postgres

from crush_lu.models.events import EventRegistration, MeetupEvent
from crush_lu.models.payments import PaymentTransaction
from crush_lu.services.manual_payments import CashPaymentRefused, record_cash_payment


@pytest.mark.skipif(connection.vendor != "postgresql", reason="Requires row locks")
@pytest.mark.django_db(transaction=True)
def test_checkout_committed_while_cash_waits_for_event_blocks_receipt(
    sample_event, test_user, coach_user
):
    seat = EventRegistration.objects.create(
        event=sample_event, user=test_user, status="pending"
    )
    worker_pid = Queue()

    def take_cash():
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET statement_timeout = '20s'")
                cursor.execute("SET lock_timeout = '10s'")
                cursor.execute("SELECT pg_backend_pid()")
                worker_pid.put(cursor.fetchone()[0])
            record_cash_payment(seat.pk, actor=coach_user[0])
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            MeetupEvent.objects.select_for_update().get(pk=sample_event.pk)
            cash = pool.submit(take_cash)
            pid = worker_pid.get(timeout=10)
            # Only the event is locked here. Wait until the cash worker has
            # finished its initial payment scan and actually blocks on us.
            with connection.cursor() as cursor:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    cursor.execute(
                        "SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))", [pid]
                    )
                    if cursor.fetchone()[0]:
                        break
                    time.sleep(0.01)
                else:
                    pytest.fail("Cash worker never waited for the event lock")

            # Mollie checkout creation commits this row before asking for a URL.
            checkout = PaymentTransaction.objects.create(
                event_registration=seat,
                user=test_user,
                purpose=PaymentTransaction.Purpose.EVENT_REGISTRATION,
                provider=PaymentTransaction.Provider.MOLLIE,
                amount=sample_event.registration_fee,
                status=PaymentTransaction.Status.PENDING,
            )

        with pytest.raises(CashPaymentRefused):
            cash.result(timeout=15)

    seat.refresh_from_db()
    assert seat.status == "pending"
    assert not seat.payment_confirmed
    assert seat.payment_date is None
    only_payment = PaymentTransaction.objects.get(event_registration=seat)
    assert only_payment.pk == checkout.pk
    assert only_payment.status == PaymentTransaction.Status.PENDING
