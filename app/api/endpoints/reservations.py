from typing import Annotated, Literal

from fastapi import APIRouter, Header, Path, Query, Response

from app.api.dependencies import CurrentUser, DbSession
from app.schemas import booking
from app.schemas.common import Error, Page
from app.services import payments, reservations

router = APIRouter(
    prefix="/reservations",
    tags=["reservations"],
    responses={code: {"model": Error} for code in (401, 403, 404, 409, 422, 503)},
)

ResourceId = Annotated[int, Path(ge=1)]
ReservationStatus = Literal[
    "PENDING_PAYMENT", "PAID", "PARTIALLY_CANCELLED", "CANCELLED", "EXPIRED"
]


@router.post(
    "",
    response_model=booking.Reservation,
    operation_id="post__reservations",
    status_code=201,
)
def create(payload: booking.ReservationCreate, user: CurrentUser, db: DbSession):
    return reservations.create_reservation(db, user.id, payload)


@router.get(
    "",
    response_model=Page[booking.ReservationSummary],
    operation_id="get__reservations",
)
def list_owned(
    user: CurrentUser,
    db: DbSession,
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
    status: ReservationStatus | None = None,
):
    return reservations.list_reservations(db, user.id, page, size, status)


@router.get(
    "/{reservation_id}",
    response_model=booking.Reservation,
    operation_id="get__reservations_reservation_id_",
)
def detail(reservation_id: ResourceId, user: CurrentUser, db: DbSession):
    return reservations.get_reservation(db, user.id, reservation_id)


@router.post(
    "/{reservation_id}/cancel",
    response_model=booking.Reservation,
    operation_id="post__reservations_reservation_id_cancel",
)
def cancel(reservation_id: ResourceId, user: CurrentUser, db: DbSession):
    return reservations.cancel_reservation(db, user.id, reservation_id)


@router.post(
    "/{reservation_id}/payments",
    response_model=booking.Payment,
    operation_id="post__reservations_reservation_id_payments",
    status_code=201,
    responses={200: {"model": booking.Payment, "description": "같은 요청의 기존 결제 결과"}},
)
def pay(
    reservation_id: ResourceId,
    payload: booking.PaymentCreate,
    user: CurrentUser,
    db: DbSession,
    response: Response,
    key: Annotated[
        str,
        Header(alias="Idempotency-Key", min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._:-]+$"),
    ],
):
    payment, created = payments.create_payment(db, user.id, reservation_id, payload, key)
    response.status_code = 201 if created else 200
    return payment


@router.post(
    "/{reservation_id}/ticket-cancellations",
    response_model=booking.Cancellation,
    operation_id="post__reservations_reservation_id_ticket_cancellations",
)
def cancel_tickets(
    reservation_id: ResourceId, payload: booking.TicketCancel, user: CurrentUser, db: DbSession
):
    return payments.cancel_tickets(db, user.id, reservation_id, payload)
