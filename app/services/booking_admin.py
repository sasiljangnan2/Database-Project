"""운행 취소와 관리자의 예약·환불 운영 조회."""

from collections import defaultdict
from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.time import utc_now
from app.models import Refund, Reservation, Run, Ticket
from app.repositories import booking
from app.schemas import booking as schemas
from app.schemas.common import Page
from app.services import crud
from app.services.payments import cancel_issued_tickets


def cancel_run(db: Session, run_id: int) -> schemas.RunCancelResult:
    def cancel_locked() -> schemas.RunCancelResult:
        train, run = booking.lock_run(db, run_id)
        result = schemas.RunCancelResult(
            run_id=run.id, status="CANCELLED", cancelled_reservations=0, pending_refunds=0
        )
        if run.status == "CANCELLED":
            return result

        now = utc_now()
        booking.expire_train_holds(db, train.id, now)
        reservations = db.scalars(
            select(Reservation)
            .where(
                Reservation.run_id == run.id,
                Reservation.status.in_(("PENDING_PAYMENT", "PAID", "PARTIALLY_CANCELLED")),
            )
            .order_by(Reservation.id)
            .with_for_update()
        ).all()
        ticket_rows = db.scalars(
            select(Ticket)
            .where(Ticket.reservation_id.in_([reservation.id for reservation in reservations]))
            .order_by(Ticket.id)
            .with_for_update()
        )
        by_reservation: dict[int, list[Ticket]] = defaultdict(list)
        for ticket in ticket_rows:
            if ticket.status == "BOARDED":
                raise crud.invalid_state("탑승 확인된 승차권이 있어 운행을 취소할 수 없습니다.")
            by_reservation[ticket.reservation_id].append(ticket)

        for reservation in reservations:
            tickets = by_reservation[reservation.id]
            if reservation.status == "PENDING_PAYMENT":
                booking.end_hold(db, reservation, "CANCELLED", now)
            else:
                refunds = cancel_issued_tickets(
                    db,
                    reservation,
                    tickets,
                    {ticket.id for ticket in tickets if ticket.status == "ISSUED"},
                    "RUN_CANCELLED",
                    now,
                )
                result.pending_refunds += len(refunds)
        run.status = "CANCELLED"
        result.cancelled_reservations = len(reservations)
        return result

    return booking.write_transaction(db, cancel_locked)


def list_reservations(
    db: Session,
    page: int = 1,
    size: int = 20,
    service_date: date | None = None,
    service_number: str | None = None,
    reservation_id: int | None = None,
) -> Page[schemas.Reservation]:
    query = select(Reservation).join(Run, Run.id == Reservation.run_id)
    if service_date is not None:
        query = query.where(Run.service_date == service_date)
    if service_number is not None:
        query = query.where(Run.service_number == service_number)
    if reservation_id is not None:
        query = query.where(Reservation.id == reservation_id)
    with booking.read_snapshot(db):
        total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
        offset = (page - 1) * size
        if offset >= total:
            return Page[schemas.Reservation](items=[], page=page, size=size, total=total)
        rows = db.scalars(
            query.order_by(Reservation.created_at.desc(), Reservation.id.desc())
            .offset(offset)
            .limit(size)
        ).all()
        return Page[schemas.Reservation](
            items=booking.reservation_details(db, rows), page=page, size=size, total=total
        )


def list_refunds(
    db: Session, page: int = 1, size: int = 20, status: str | None = None
) -> Page[schemas.Refund]:
    filters = (Refund.status == status,) if status is not None else ()
    with booking.read_snapshot(db):
        return crud.page_of(
            db,
            Refund,
            schemas.Refund,
            page,
            size,
            order=(Refund.created_at.desc(), Refund.id.desc()),
            where=filters,
        )
