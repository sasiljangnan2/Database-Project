"""Independent MySQL connections race on the same inventory in a disposable test DB."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.time import utc_now
from app.models import (
    BoardingCheck,
    Payment,
    Refund,
    Reservation,
    Run,
    RunStop,
    SeatOccupancy,
    Ticket,
    User,
)
from app.schemas.booking import PaymentCreate, ReservationCreate, TicketCancel
from app.services import booking_admin, payments, reservations


@pytest.fixture
def journey(mysql_engine):
    # Keep the original seed run available for independent constraint tests.
    with Session(mysql_engine) as db:
        start = utc_now() + timedelta(days=1)
        ref = uuid4().hex
        user = User(email=f"{ref}@example.test", name="Test", phone="000", password_hash="unused")
        run = Run(
            train_id=1,
            route_id=1,
            direction="A_TO_C",
            service_number=ref[:24],
            service_date=start.date(),
        )
        db.add_all([user, run])
        db.flush()
        stops = [
            RunStop(
                run_id=run.id,
                route_stop_id=i,
                stop_order=i,
                arrival_at=start + timedelta(hours=i) if i > 1 else None,
                departure_at=start + timedelta(hours=i) if i < 3 else None,
            )
            for i in (1, 2, 3)
        ]
        db.add_all(stops)
        db.flush()
        request = ReservationCreate(
            run_id=run.id,
            seat_ids=[101],
            passenger_count=1,
            boarding_run_stop_id=stops[0].id,
            alighting_run_stop_id=stops[2].id,
        )
        user_id = user.id
        admin = User(
            email=f"admin-{ref}@example.test",
            name="Staff",
            phone="000",
            role="ADMIN",
            password_hash="unused",
        )
        db.add(admin)
        db.flush()
        admin_id = admin.id
        db.commit()
    return user_id, admin_id, request


def call_concurrently(engine, left, right):
    barrier = Barrier(2, timeout=10)

    def call(operation):
        with Session(engine) as db:
            # Start each connection's auth-time snapshot before the two operations race.
            db.scalar(select(User.id).limit(1))
            barrier.wait()
            try:
                return operation(db)
            except AppError as exc:
                return exc.code

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(call, operation) for operation in (left, right)]
        return [future.result(timeout=30) for future in futures]


def test_overlapping_requests_claim_one_ticket(mysql_engine, journey):
    user_id, _, request = journey

    def reserve(db):
        return reservations.create_reservation(db, user_id, request)

    results = call_concurrently(mysql_engine, reserve, reserve)
    assert results.count("SEAT_CONFLICT") == 1
    with Session(mysql_engine) as db:
        rid = db.scalars(select(Reservation.id).where(Reservation.run_id == request.run_id)).one()
        ticket = db.scalars(select(Ticket).where(Ticket.reservation_id == rid)).one()
        owners = db.scalars(
            select(SeatOccupancy.ticket_id).where(SeatOccupancy.run_id == request.run_id)
        ).all()
        assert ticket.status == "HELD" and owners == [ticket.id, ticket.id]


def test_concurrent_payment_replay_issues_once(mysql_engine, journey):
    user_id, _, request = journey
    with Session(mysql_engine) as db:
        reservation = reservations.create_reservation(db, user_id, request)

    def pay(db):
        return payments.create_payment(
            db,
            user_id,
            reservation.id,
            PaymentCreate(method="DEMO_CARD", demo_result="SUCCESS"),
            "same-key",
        )

    results = call_concurrently(mysql_engine, pay, pay)
    assert sorted(created for _, created in results) == [False, True]
    assert results[0][0].id == results[1][0].id
    with Session(mysql_engine) as db:
        payment = db.scalars(select(Payment).where(Payment.reservation_id == reservation.id)).one()
        ticket = db.get(Ticket, reservation.tickets[0].id)
        assert (
            payment.status == "SUCCEEDED"
            and ticket.status == "ISSUED"
            and ticket.issued_at is not None
        )


def test_cancellation_and_boarding_exclude_each_other(mysql_engine, journey):
    user_id, admin_id, request = journey
    with Session(mysql_engine) as db:
        reservation = reservations.create_reservation(db, user_id, request)
        payments.create_payment(
            db,
            user_id,
            reservation.id,
            PaymentCreate(method="DEMO_CARD", demo_result="SUCCESS"),
            "sale",
        )
    ticket_id = reservation.tickets[0].id
    results = call_concurrently(
        mysql_engine,
        lambda db: payments.confirm_boarding(db, admin_id, ticket_id),
        lambda db: payments.cancel_tickets(
            db, user_id, reservation.id, TicketCancel(ticket_ids=[ticket_id])
        ),
    )
    assert results.count("INVALID_STATE") == 1
    with Session(mysql_engine) as db:
        status = db.get(Ticket, ticket_id).status
        checks = db.scalar(
            select(func.count(BoardingCheck.id)).where(BoardingCheck.ticket_id == ticket_id)
        )
        refunds = db.scalar(select(func.count(Refund.id)).where(Refund.ticket_id == ticket_id))
        segments = db.scalar(
            select(func.count())
            .select_from(SeatOccupancy)
            .where(SeatOccupancy.ticket_id == ticket_id)
        )
        assert (status, checks, refunds, segments) in [("BOARDED", 1, 0, 2), ("CANCELLED", 0, 1, 0)]


def test_run_cancellation_racing_payment_cannot_leave_issued_ticket(mysql_engine, journey):
    user_id, _, request = journey
    with Session(mysql_engine) as db:
        reservation = reservations.create_reservation(db, user_id, request)
    call_concurrently(
        mysql_engine,
        lambda db: booking_admin.cancel_run(db, request.run_id),
        lambda db: payments.create_payment(
            db,
            user_id,
            reservation.id,
            PaymentCreate(method="DEMO_CARD", demo_result="SUCCESS"),
            "pay",
        ),
    )
    with Session(mysql_engine) as db:
        detail = reservations.get_reservation(db, user_id, reservation.id)
        assert db.get(Run, request.run_id).status == "CANCELLED"
        assert detail.status == "CANCELLED" and detail.tickets[0].status == "CANCELLED"
        assert len(detail.payments) == len(detail.refunds)
        if detail.payments:
            assert detail.refunds[0].reason == "RUN_CANCELLED"
            assert detail.refunds[0].amount == detail.payments[0].amount
        assert (
            db.scalar(select(SeatOccupancy.ticket_id).where(SeatOccupancy.run_id == request.run_id))
            is None
        )
