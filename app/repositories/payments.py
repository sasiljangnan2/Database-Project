"""예약 잠금 안에서 사용하는 결제·환불·구간 점유 조회."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Payment, Refund, Reservation, RunStop, SeatOccupancy, Ticket


def locked_payments(db: Session, reservation_id: int) -> list[Payment]:
    stmt = (
        select(Payment)
        .where(Payment.reservation_id == reservation_id)
        .order_by(Payment.id)
        .with_for_update()
    )
    return list(db.scalars(stmt))


def locked_refunds(db: Session, payment_id: int) -> list[Refund]:
    stmt = (
        select(Refund).where(Refund.payment_id == payment_id).order_by(Refund.id).with_for_update()
    )
    return list(db.scalars(stmt))


def stops_for_tickets(db: Session, run_id: int, tickets: list[Ticket]) -> dict[int, RunStop]:
    stop_ids = {
        stop_id
        for ticket in tickets
        for stop_id in (ticket.boarding_run_stop_id, ticket.alighting_run_stop_id)
    }
    stmt = select(RunStop).where(RunStop.run_id == run_id, RunStop.id.in_(stop_ids))
    return {stop.id: stop for stop in db.scalars(stmt)}


def occupancy_keys(db: Session, tickets: list[Ticket]) -> set[tuple[int, int, int, int]]:
    # Include ticket_id: even neighboring tickets in one booking cannot swap segment owners.
    stmt = select(
        SeatOccupancy.ticket_id,
        SeatOccupancy.run_id,
        SeatOccupancy.seat_id,
        SeatOccupancy.segment_start_order,
    ).where(SeatOccupancy.ticket_id.in_(ticket.id for ticket in tickets))
    return {tuple(row) for row in db.execute(stmt)}


def owned_payments(user_id: int):
    return (
        select(Payment.id)
        .join(Reservation, Reservation.id == Payment.reservation_id)
        .where(Reservation.user_id == user_id)
    )


def refund_reservation_id(db: Session, refund_id: int) -> int | None:
    return db.scalar(
        select(Payment.reservation_id)
        .join(Refund, Refund.payment_id == Payment.id)
        .where(Refund.id == refund_id)
    )
