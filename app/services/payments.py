"""시연 결제, 승차권 취소·환불과 탑승 확인."""

import hashlib
import json
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.time import utc_now
from app.models import BoardingCheck, Payment, Refund, Reservation, Ticket
from app.repositories import booking
from app.repositories import payments as repo
from app.schemas import booking as schema
from app.schemas.common import Page
from app.services import crud


def _verify_held_segments(db: Session, run_id: int, tickets: list[Ticket]) -> None:
    stops = repo.stops_for_tickets(db, run_id, tickets)
    expected = set()
    for ticket in tickets:
        start = stops.get(ticket.boarding_run_stop_id)
        end = stops.get(ticket.alighting_run_stop_id)
        if start is None or end is None or start.stop_order >= end.stop_order:
            raise crud.invalid_state("승차권의 승하차 구간이 올바르지 않습니다.")
        expected.update(
            (ticket.id, run_id, ticket.seat_id, segment)
            for segment in range(start.stop_order, end.stop_order)
        )
    if repo.occupancy_keys(db, tickets) != expected:
        raise crud.invalid_state("승차권이 확보한 좌석 구간을 확인해 주세요.")


def create_payment(
    db: Session, user_id: int, reservation_id: int, body: schema.PaymentCreate, key: str
) -> tuple[schema.Payment, bool]:
    normalized = json.dumps(body.model_dump(), sort_keys=True, separators=(",", ":"))
    request_hash = hashlib.sha256(normalized.encode("utf-8")).hexdigest()

    def pay():
        run, reservation = booking.lock_reservation(db, reservation_id, user_id)
        tickets = booking.locked_tickets(db, reservation_id)
        attempts = repo.locked_payments(db, reservation_id)
        now = utc_now()
        previous = next((attempt for attempt in attempts if attempt.idempotency_key == key), None)
        if previous is not None:
            if previous.request_hash != request_hash:
                raise AppError(409, "IDEMPOTENCY_CONFLICT", "같은 결제 키의 요청 내용이 다릅니다.")
            if reservation.status == "PENDING_PAYMENT" and now >= reservation.expires_at:
                booking.end_hold(db, reservation, "EXPIRED", now)
            return schema.Payment.model_validate(previous), False
        if any(attempt.status == "SUCCEEDED" for attempt in attempts):
            raise AppError(409, "ALREADY_PAID", "이미 결제된 예약입니다.")

        booking.require_pending(db, reservation, now)
        if run.status == "CANCELLED" or not tickets or any(t.status != "HELD" for t in tickets):
            raise crud.invalid_state("현재 예약의 승차권을 결제할 수 없습니다.")
        amount = sum(ticket.confirmed_amount for ticket in tickets)
        if amount != reservation.total_amount:
            raise crud.invalid_state("승차권 확정금액과 예약 금액이 일치하지 않습니다.")
        success = body.demo_result == "SUCCESS"
        if success:
            _verify_held_segments(db, run.id, tickets)
            for ticket in tickets:
                ticket.status = "ISSUED"
                ticket.issued_at = now
            reservation.status = "PAID"
        payment = Payment(
            reservation_id=reservation_id,
            method=body.method,
            amount=amount,
            status="SUCCEEDED" if success else "FAILED",
            created_at=now,
            idempotency_key=key,
            request_hash=request_hash,
        )
        db.add(payment)
        db.flush()
        return schema.Payment.model_validate(payment), True

    return booking.write_transaction(db, pay)


def _check_refund_limit(payment: Payment, refunds: list[Refund], additional: int) -> None:
    allocated = sum(
        refund.amount for refund in refunds if refund.status in ("PENDING", "SUCCEEDED")
    )
    if allocated + additional > payment.amount:
        raise AppError(409, "REFUND_LIMIT_EXCEEDED", "누적 환불액이 결제 금액을 초과합니다.")


def cancel_issued_tickets(
    db: Session,
    reservation: Reservation,
    tickets: list[Ticket],
    selected_ids: set[int],
    reason: str,
    now: datetime,
) -> list[Refund]:
    """열차·운행·예약·승차권을 이미 잠근 호출자와 같은 트랜잭션을 사용한다."""
    selected = [ticket for ticket in tickets if ticket.id in selected_ids]
    if len(selected) != len(selected_ids):
        raise crud.not_found("예약에 속한 승차권을 찾을 수 없습니다.")
    payments = repo.locked_payments(db, reservation.id)
    payment = next((p for p in payments if p.status == "SUCCEEDED"), None)
    if payment is None:
        raise crud.invalid_state("성공 결제가 없는 예약입니다.")
    refunds = repo.locked_refunds(db, payment.id)
    by_ticket = {refund.ticket_id: refund for refund in refunds}
    fresh = []
    for ticket in selected:
        if ticket.status == "CANCELLED" and ticket.id in by_ticket:
            continue
        if ticket.status != "ISSUED" or ticket.id in by_ticket:
            raise crud.invalid_state("발권 후 탑승 전인 승차권만 취소할 수 있습니다.")
        fresh.append(ticket)
    if fresh:
        if reason == "USER_CANCELLED":
            stops = repo.stops_for_tickets(db, reservation.run_id, fresh)
            for ticket in fresh:
                stop = stops.get(ticket.boarding_run_stop_id)
                if stop is None or stop.departure_at is None or now >= stop.departure_at:
                    raise crud.invalid_state("승차역 출발 전까지만 취소할 수 있습니다.")
        _check_refund_limit(payment, refunds, sum(t.confirmed_amount for t in fresh))
        booking.release_occupancies(db, [ticket.id for ticket in fresh])
        for ticket in fresh:
            ticket.status = "CANCELLED"
            ticket.cancelled_at = now
            refund = Refund(
                payment_id=payment.id,
                ticket_id=ticket.id,
                amount=ticket.confirmed_amount,
                reason=reason,
                status="PENDING",
                created_at=now,
            )
            db.add(refund)
            by_ticket[ticket.id] = refund
        all_cancelled = all(t.status == "CANCELLED" for t in tickets)
        reservation.status = "CANCELLED" if all_cancelled else "PARTIALLY_CANCELLED"
        db.flush()
    return [by_ticket[ticket.id] for ticket in selected]


def cancel_tickets(
    db: Session, user_id: int, reservation_id: int, body: schema.TicketCancel
) -> schema.Cancellation:
    def cancel():
        _, reservation = booking.lock_reservation(db, reservation_id, user_id)
        tickets = booking.locked_tickets(db, reservation_id)
        refunds = cancel_issued_tickets(
            db, reservation, tickets, set(body.ticket_ids), "USER_CANCELLED", utc_now()
        )
        return schema.Cancellation(
            reservation=booking.reservation_detail(db, reservation_id, user_id), refunds=refunds
        )

    return booking.write_transaction(db, cancel)


def list_refunds(db: Session, user_id: int, page: int, size: int) -> Page[schema.Refund]:
    with booking.read_snapshot(db):
        return crud.page_of(
            db,
            Refund,
            schema.Refund,
            page,
            size,
            order=(Refund.created_at.desc(), Refund.id.desc()),
            where=(Refund.payment_id.in_(repo.owned_payments(user_id)),),
        )


def get_refund(db: Session, user_id: int, refund_id: int) -> schema.Refund:
    refund = db.scalar(
        select(Refund).where(
            Refund.id == refund_id, Refund.payment_id.in_(repo.owned_payments(user_id))
        )
    )
    if refund is None:
        raise crud.not_found("환불을 찾을 수 없습니다.")
    return schema.Refund.model_validate(refund)


def process_refund(db: Session, refund_id: int, body: schema.RefundProcess) -> schema.Refund:
    def process():
        reservation_id = repo.refund_reservation_id(db, refund_id)
        if reservation_id is None:
            raise crud.not_found("환불을 찾을 수 없습니다.")
        booking.lock_reservation(db, reservation_id)
        booking.locked_tickets(db, reservation_id)
        payments = repo.locked_payments(db, reservation_id)
        payment = next((p for p in payments if p.status == "SUCCEEDED"), None)
        if payment is None:
            raise crud.invalid_state("환불할 성공 결제가 없습니다.")
        refunds = repo.locked_refunds(db, payment.id)
        refund = next((f for f in refunds if f.id == refund_id), None)
        if refund is None:
            raise crud.invalid_state("환불이 성공 결제에 연결되어 있지 않습니다.")
        success = body.demo_result == "SUCCESS"
        if refund.status == "SUCCEEDED":
            if not success:
                raise crud.invalid_state("완료된 환불 결과는 변경할 수 없습니다.")
            return schema.Refund.model_validate(refund)
        if refund.status == "FAILED":
            _check_refund_limit(payment, refunds, refund.amount)
            refund.status = "PENDING"
        if success:
            _check_refund_limit(payment, refunds, 0)
        refund.status = "SUCCEEDED" if success else "FAILED"
        refund.processed_at = utc_now()
        return schema.Refund.model_validate(refund)

    return booking.write_transaction(db, process)


def confirm_boarding(db: Session, admin_id: int, ticket_id: int) -> schema.Boarding:
    def board():
        reservation_id = db.scalar(select(Ticket.reservation_id).where(Ticket.id == ticket_id))
        if reservation_id is None:
            raise crud.not_found("승차권을 찾을 수 없습니다.")
        run, _ = booking.lock_reservation(db, reservation_id)
        ticket = crud.get_or_404(db, Ticket, ticket_id, lock=True)
        if ticket.status == "BOARDED":
            raise AppError(409, "ALREADY_BOARDED", "이미 탑승 확인한 승차권입니다.")
        if run.status == "CANCELLED" or ticket.status != "ISSUED":
            raise crud.invalid_state("현재 운행·승차권 상태로 탑승 확인할 수 없습니다.")
        check = BoardingCheck(ticket_id=ticket.id, checked_by=admin_id, checked_at=utc_now())
        ticket.status = "BOARDED"
        db.add(check)
        db.flush()
        return schema.Boarding.model_validate(check)

    return booking.write_transaction(db, board)
