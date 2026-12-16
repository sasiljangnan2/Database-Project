"""예약 쓰기의 열차 잠금과 구간 점유, 예약 조회."""

from collections import defaultdict
from collections.abc import Callable, Sequence
from contextlib import contextmanager
from datetime import datetime
from typing import TypeVar

from sqlalchemy import delete, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.time import utc_now
from app.models import Payment, Refund, Reservation, Run, SeatOccupancy, Ticket, Train
from app.schemas import booking as schemas
from app.services import crud

T = TypeVar("T")


@contextmanager
def read_snapshot(db: Session):
    """상세·페이지를 구성하는 여러 조회가 같은 시점의 데이터를 사용하도록 한다."""
    if db.in_transaction():
        db.rollback()
    try:
        if db.get_bind().dialect.name in {"mysql", "mariadb"}:
            db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        elif db.get_bind().dialect.name == "sqlite":
            db.execute(text("BEGIN"))
        yield
    finally:
        db.rollback()


class _TrainChanged(Exception):
    """열차를 잠그기 전 운행 배정이 바뀌면 새 열차부터 다시 잠근다."""


class _ExpiredDuringWrite(AppError):
    """요청을 거절하면서 만료 상태와 좌석 해제는 저장해야 한다."""


def write_transaction(db: Session, operation: Callable[[], T]) -> T:
    # 회원 인증이 연 읽기 트랜잭션을 끝낸 후 잠금용 격리 수준을 설정한다.
    if db.in_transaction():
        db.rollback()
    for attempt in range(3):
        try:
            if db.get_bind().dialect.name in {"mysql", "mariadb"}:
                # 잠금을 기다리는 동안 다른 요청이 커밋한 예약·점유를 재조회한다.
                db.connection(execution_options={"isolation_level": "READ COMMITTED"})
            elif db.get_bind().dialect.name == "sqlite":
                db.execute(text("BEGIN IMMEDIATE"))
            try:
                result = operation()
            except _ExpiredDuringWrite:
                db.commit()
                raise
            db.commit()
            return result
        except (_TrainChanged, OperationalError) as exc:
            db.rollback()
            if isinstance(exc, OperationalError):
                errno = exc.orig.args[0] if exc.orig.args else None
                if errno not in (1205, 1213, "database is locked"):
                    raise
            if attempt == 2:
                raise AppError(503, "RETRY_LATER", "잠시 후 다시 시도해 주세요.") from exc
        except Exception:
            db.rollback()
            raise
    raise AssertionError("unreachable")


def lock_run(db: Session, run_id: int) -> tuple[Train, Run]:
    train_id = db.scalar(select(Run.train_id).where(Run.id == run_id))
    if train_id is None:
        raise crud.not_found("운행을 찾을 수 없습니다.")
    train = crud.get_or_404(db, Train, train_id, lock=True)
    run = crud.get_or_404(db, Run, run_id, lock=True)
    if run.train_id != train.id:
        raise _TrainChanged()
    return train, run


def lock_reservation(
    db: Session, reservation_id: int, user_id: int | None = None
) -> tuple[Run, Reservation]:
    conditions = [Reservation.id == reservation_id]
    if user_id is not None:
        conditions.append(Reservation.user_id == user_id)
    run_id = db.scalar(select(Reservation.run_id).where(*conditions))
    if run_id is None:
        raise crud.not_found()
    _, run = lock_run(db, run_id)
    reservation = db.scalar(
        select(Reservation)
        .where(*conditions)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if reservation is None:
        raise crud.not_found()
    if reservation.run_id != run_id:
        raise _TrainChanged()
    return run, reservation


def locked_tickets(db: Session, reservation_id: int) -> list[Ticket]:
    return list(
        db.scalars(
            select(Ticket)
            .where(Ticket.reservation_id == reservation_id)
            .order_by(Ticket.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )


def release_occupancies(db: Session, ticket_ids: list[int]) -> None:
    if ticket_ids:
        db.execute(delete(SeatOccupancy).where(SeatOccupancy.ticket_id.in_(ticket_ids)))


def end_hold(db: Session, reservation: Reservation, status: str, now: datetime) -> None:
    """잠근 예약의 HELD 승차권과 모든 점유를 같은 트랜잭션에서 정리한다."""
    tickets = locked_tickets(db, reservation.id)
    if any(ticket.status != "HELD" for ticket in tickets):
        raise crud.invalid_state("결제 대기 예약의 승차권 상태가 올바르지 않습니다.")
    release_occupancies(db, [ticket.id for ticket in tickets])
    for ticket in tickets:
        ticket.status = status
        if status == "CANCELLED":
            ticket.cancelled_at = now
    reservation.status = status


def expire_train_holds(db: Session, train_id: int, now: datetime) -> None:
    train_runs = select(Run.id).where(Run.train_id == train_id)
    expired = db.scalars(
        select(Reservation)
        .where(
            Reservation.run_id.in_(train_runs),
            Reservation.status == "PENDING_PAYMENT",
            Reservation.expires_at <= now,
        )
        .order_by(Reservation.id)
        .with_for_update()
    ).all()
    for reservation in expired:
        end_hold(db, reservation, "EXPIRED", now)


def require_pending(db: Session, reservation: Reservation, now: datetime) -> None:
    if reservation.status == "PENDING_PAYMENT" and reservation.expires_at <= now:
        end_hold(db, reservation, "EXPIRED", now)
        raise _ExpiredDuringWrite(409, "RESERVATION_EXPIRED", "결제 기한이 지났습니다.")
    if reservation.status == "EXPIRED":
        raise AppError(409, "RESERVATION_EXPIRED", "결제 기한이 지났습니다.")
    if reservation.status != "PENDING_PAYMENT":
        raise crud.invalid_state("결제 대기 중인 예약만 처리할 수 있습니다.")


def reservation_summary(row: Reservation, now: datetime) -> schemas.ReservationSummary:
    summary = schemas.ReservationSummary.model_validate(row)
    if row.status == "PENDING_PAYMENT" and row.expires_at <= now:
        summary.status = "EXPIRED"
    return summary


def reservation_details(
    db: Session, rows: Sequence[Reservation], *, now: datetime | None = None
) -> list[schemas.Reservation]:
    if not rows:
        return []
    now = now or utc_now()
    ids = [row.id for row in rows]
    tickets = defaultdict(list)
    payments = defaultdict(list)
    refunds = defaultdict(list)
    for ticket in db.scalars(
        select(Ticket).where(Ticket.reservation_id.in_(ids)).order_by(Ticket.id)
    ):
        tickets[ticket.reservation_id].append(schemas.Ticket.model_validate(ticket))
    for payment in db.scalars(
        select(Payment).where(Payment.reservation_id.in_(ids)).order_by(Payment.id)
    ):
        payments[payment.reservation_id].append(schemas.Payment.model_validate(payment))
    for reservation_id, refund in db.execute(
        select(Payment.reservation_id, Refund)
        .join(Payment, Payment.id == Refund.payment_id)
        .where(Payment.reservation_id.in_(ids))
        .order_by(Refund.id)
    ):
        refunds[reservation_id].append(schemas.Refund.model_validate(refund))
    results = []
    for row in rows:
        summary = reservation_summary(row, now)
        if summary.status == "EXPIRED":
            for ticket in tickets[row.id]:
                if ticket.status == "HELD":
                    ticket.status = "EXPIRED"
        results.append(
            schemas.Reservation(
                **summary.model_dump(),
                tickets=tickets[row.id],
                payments=payments[row.id],
                refunds=refunds[row.id],
            )
        )
    return results


def reservation_detail(
    db: Session, reservation_id: int, user_id: int | None = None, *, now: datetime | None = None
) -> schemas.Reservation:
    query = select(Reservation).where(Reservation.id == reservation_id)
    if user_id is not None:
        query = query.where(Reservation.user_id == user_id)
    row = db.scalar(query)
    if row is None:
        raise crud.not_found()
    return reservation_details(db, [row], now=now)[0]
