"""회원 예약, 좌석별 승차권·구간 점유, 미결제 취소."""

from datetime import datetime, timedelta

from sqlalchemy import case, func, insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.time import utc_now
from app.models import Fare, Reservation, Route, Run, RunStop, Seat, SeatOccupancy, Ticket, Train
from app.repositories import booking, runs
from app.schemas import booking as schemas
from app.schemas.common import Page
from app.services import crud


def _seat_conflict() -> AppError:
    return AppError(409, "SEAT_CONFLICT", "선택 구간에 이미 확보된 좌석입니다.")


def _sale_segment(
    db: Session, run: Run, train: Train, payload: schemas.ReservationCreate, now: datetime
) -> tuple[RunStop, RunStop, int, int]:
    route = db.get(Route, run.route_id)
    if run.status != "ON_SALE" or not train.is_active or not route.is_active:
        raise crud.invalid_state("현재 판매 중인 운행만 예약할 수 있습니다.")
    pair = {
        stop.id: (stop, station)
        for stop, station in runs.run_stop_pair(
            db, run.id, payload.boarding_run_stop_id, payload.alighting_run_stop_id
        )
    }
    if len(pair) != 2:
        raise crud.invalid_input("해당 운행의 승·하차 정차를 선택해 주세요.", "run_stop")
    boarding, departure = pair[payload.boarding_run_stop_id]
    alighting, arrival = pair[payload.alighting_run_stop_id]
    if boarding.stop_order >= alighting.stop_order or alighting.arrival_at is None:
        raise crud.invalid_input("유효한 순서의 승·하차 정차를 선택해 주세요.", "run_stop")
    if boarding.departure_at is None or boarding.departure_at <= now:
        raise crud.invalid_state("해당 승차역의 예약 가능 시간이 지났습니다.")
    if runs.active_station_ids(db, departure, arrival) != {departure, arrival}:
        raise crud.invalid_state("운영 중인 역에서만 승하차할 수 있습니다.")
    segments = db.scalar(
        select(func.count())
        .select_from(RunStop)
        .where(
            RunStop.run_id == run.id,
            RunStop.stop_order >= boarding.stop_order,
            RunStop.stop_order < alighting.stop_order,
        )
    )
    if segments != alighting.stop_order - boarding.stop_order:
        raise crud.invalid_state("선택 구간에 누락된 운행정차 일정이 있습니다.")
    return boarding, alighting, departure, arrival


def _seat_fares(
    db: Session, train: Train, seat_ids: list[int], departure: int, arrival: int
) -> list[tuple[int, Fare]]:
    rows = db.execute(
        select(Seat.id, Fare)
        .outerjoin(
            Fare,
            (
                (Fare.seat_class == Seat.seat_class)
                & (Fare.train_type_code == train.train_type_code)
                & (Fare.departure_station_id == departure)
                & (Fare.arrival_station_id == arrival)
            ),
        )
        .where(Seat.train_id == train.id, Seat.id.in_(seat_ids))
        .order_by(Seat.id)
        .with_for_update(read=True)
    ).all()
    if len(rows) != len(seat_ids):
        raise crud.invalid_input("해당 운행의 열차 좌석을 선택해 주세요.", "seat_ids")
    if any(fare is None for _, fare in rows):
        raise crud.invalid_input("선택한 구간과 좌석 등급의 운임이 없습니다.", "seat_ids")
    return [(seat_id, fare) for seat_id, fare in rows]


def create_reservation(
    db: Session, user_id: int, payload: schemas.ReservationCreate, *, now: datetime | None = None
) -> schemas.Reservation:
    def create():
        train, run = booking.lock_run(db, payload.run_id)
        created_at = now or utc_now()
        boarding, alighting, departure, arrival = _sale_segment(db, run, train, payload, created_at)
        fares = _seat_fares(db, train, payload.seat_ids, departure, arrival)
        booking.expire_train_holds(db, train.id, created_at)
        occupied = runs.occupied_seat_ids(
            db, run.id, boarding.stop_order, alighting.stop_order, created_at
        )
        if occupied.intersection(payload.seat_ids):
            raise _seat_conflict()
        reservation = Reservation(
            user_id=user_id,
            run_id=run.id,
            status="PENDING_PAYMENT",
            created_at=created_at,
            expires_at=min(created_at + timedelta(minutes=10), boarding.departure_at),
            total_amount=sum(fare.amount for _, fare in fares),
        )
        db.add(reservation)
        db.flush()
        tickets = [
            Ticket(
                reservation_id=reservation.id,
                seat_id=seat_id,
                boarding_run_stop_id=boarding.id,
                alighting_run_stop_id=alighting.id,
                fare_id=fare.id,
                confirmed_amount=fare.amount,
                status="HELD",
            )
            for seat_id, fare in fares
        ]
        db.add_all(tickets)
        db.flush()
        segments = [
            {
                "run_id": run.id,
                "seat_id": ticket.seat_id,
                "segment_start_order": order,
                "ticket_id": ticket.id,
            }
            for ticket in tickets
            for order in range(boarding.stop_order, alighting.stop_order)
        ]
        try:
            db.execute(insert(SeatOccupancy), segments)
        except IntegrityError as error:
            translated = crud.translate_integrity_error(error, "create")
            if translated and translated.code == "RESOURCE_CONFLICT":
                raise _seat_conflict() from error
            raise
        return booking.reservation_detail(db, reservation.id, user_id, now=created_at)

    return booking.write_transaction(db, create)


def list_reservations(
    db: Session,
    user_id: int,
    page: int,
    size: int,
    status: str | None = None,
    *,
    now: datetime | None = None,
) -> Page[schemas.ReservationSummary]:
    with booking.read_snapshot(db):
        observed_at = now or utc_now()
        conditions = [Reservation.user_id == user_id]
        if status is not None:
            expired = (Reservation.status == "PENDING_PAYMENT") & (
                Reservation.expires_at <= observed_at
            )
            conditions.append(case((expired, "EXPIRED"), else_=Reservation.status) == status)
        total = db.scalar(select(func.count(Reservation.id)).where(*conditions))
        offset = (page - 1) * size
        rows = (
            []
            if offset >= total
            else db.scalars(
                select(Reservation)
                .where(*conditions)
                .order_by(Reservation.created_at.desc(), Reservation.id.desc())
                .limit(size)
                .offset(offset)
            )
        )
        return Page[schemas.ReservationSummary](
            items=[booking.reservation_summary(row, observed_at) for row in rows],
            page=page,
            size=size,
            total=total,
        )


def get_reservation(
    db: Session, user_id: int, reservation_id: int, *, now: datetime | None = None
) -> schemas.Reservation:
    with booking.read_snapshot(db):
        return booking.reservation_detail(db, reservation_id, user_id, now=now or utc_now())


def get_ticket(
    db: Session, user_id: int, ticket_id: int, *, now: datetime | None = None
) -> schemas.Ticket:
    row = db.execute(
        select(Ticket, Reservation.expires_at)
        .join(Reservation, Reservation.id == Ticket.reservation_id)
        .where(Ticket.id == ticket_id, Reservation.user_id == user_id)
    ).first()
    if row is None:
        raise crud.not_found()
    ticket, expires_at = row
    result = schemas.Ticket.model_validate(ticket)
    if result.status == "HELD" and expires_at <= (now or utc_now()):
        result.status = "EXPIRED"
    return result


def cancel_reservation(
    db: Session, user_id: int, reservation_id: int, *, now: datetime | None = None
) -> schemas.Reservation:
    def cancel():
        _, reservation = booking.lock_reservation(db, reservation_id, user_id)
        cancelled_at = now or utc_now()
        booking.require_pending(db, reservation, cancelled_at)
        booking.end_hold(db, reservation, "CANCELLED", cancelled_at)
        return booking.reservation_detail(db, reservation_id, user_id, now=cancelled_at)

    return booking.write_transaction(db, cancel)
