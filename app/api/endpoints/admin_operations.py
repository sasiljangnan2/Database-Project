from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Path, Query

from app.api.dependencies import AdminUser, DbSession
from app.schemas import booking
from app.schemas.common import Error, Page
from app.services import booking_admin, payments

router = APIRouter(
    prefix="/admin",
    tags=["admin_operations"],
    responses={code: {"model": Error} for code in (401, 403, 404, 409, 422, 503)},
)

PageNumber = Annotated[int, Query(ge=1)]
PageSize = Annotated[int, Query(ge=1, le=100)]
ResourceId = Annotated[int, Path(ge=1)]


@router.post(
    "/runs/{run_id}/cancel",
    response_model=booking.RunCancelResult,
    operation_id="post__admin_runs_run_id_cancel",
)
def cancel_run(run_id: ResourceId, admin: AdminUser, db: DbSession):
    return booking_admin.cancel_run(db, run_id)


@router.get(
    "/reservations",
    response_model=Page[booking.Reservation],
    operation_id="get__admin_reservations",
)
def list_reservations(
    admin: AdminUser,
    db: DbSession,
    page: PageNumber = 1,
    size: PageSize = 20,
    service_date: date | None = None,
    service_number: Annotated[str | None, Query(min_length=1)] = None,
    reservation_id: Annotated[int | None, Query(ge=1)] = None,
):
    return booking_admin.list_reservations(
        db, page, size, service_date, service_number, reservation_id
    )


@router.get(
    "/refunds",
    response_model=Page[booking.Refund],
    operation_id="get__admin_refunds",
)
def list_refunds(
    admin: AdminUser,
    db: DbSession,
    page: PageNumber = 1,
    size: PageSize = 20,
    status: Literal["PENDING", "SUCCEEDED", "FAILED"] | None = None,
):
    return booking_admin.list_refunds(db, page, size, status)


@router.post(
    "/refunds/{refund_id}/process",
    response_model=booking.Refund,
    operation_id="post__admin_refunds_refund_id_process",
)
def process_refund(
    refund_id: ResourceId, payload: booking.RefundProcess, admin: AdminUser, db: DbSession
):
    return payments.process_refund(db, refund_id, payload)


@router.post(
    "/tickets/{ticket_id}/boarding",
    response_model=booking.Boarding,
    operation_id="post__admin_tickets_ticket_id_boarding",
    status_code=201,
)
def confirm_boarding(ticket_id: ResourceId, admin: AdminUser, db: DbSession):
    return payments.confirm_boarding(db, admin.id, ticket_id)
