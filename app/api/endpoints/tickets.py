from typing import Annotated

from fastapi import APIRouter, Path

from app.api.dependencies import CurrentUser, DbSession
from app.schemas import booking
from app.schemas.common import Error
from app.services import reservations

router = APIRouter(
    prefix="/tickets",
    tags=["tickets"],
    responses={code: {"model": Error} for code in (401, 403, 404, 409, 422, 503)},
)


@router.get(
    "/{ticket_id}",
    response_model=booking.Ticket,
    operation_id="get__tickets_ticket_id_",
)
def detail(ticket_id: Annotated[int, Path(ge=1)], user: CurrentUser, db: DbSession):
    return reservations.get_ticket(db, user.id, ticket_id)
