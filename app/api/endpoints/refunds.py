from typing import Annotated

from fastapi import APIRouter, Path, Query

from app.api.dependencies import CurrentUser, DbSession
from app.schemas import booking
from app.schemas.common import Error, Page
from app.services import payments

router = APIRouter(
    prefix="/refunds",
    tags=["refunds"],
    responses={code: {"model": Error} for code in (401, 403, 404, 409, 422, 503)},
)


@router.get(
    "",
    response_model=Page[booking.Refund],
    operation_id="get__refunds",
)
def list_owned(
    user: CurrentUser,
    db: DbSession,
    page: Annotated[int, Query(ge=1)] = 1,
    size: Annotated[int, Query(ge=1, le=100)] = 20,
):
    return payments.list_refunds(db, user.id, page, size)


@router.get(
    "/{refund_id}",
    response_model=booking.Refund,
    operation_id="get__refunds_refund_id_",
)
def detail(refund_id: Annotated[int, Path(ge=1)], user: CurrentUser, db: DbSession):
    return payments.get_refund(db, user.id, refund_id)
