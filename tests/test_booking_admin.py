"""운행 취소가 예약·점유·환불에 미치는 영향과 관리자 운영 조회를 HTTP로 검증한다."""

from booking_helpers import API, pay, reserve
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Run, SeatOccupancy

CANCEL = f"{API}/admin/runs/501/cancel"


def test_admin_operations_require_admin(ctx, member):
    client, _ = ctx
    for method, path in (
        ("POST", CANCEL),
        ("GET", f"{API}/admin/reservations"),
        ("GET", f"{API}/admin/refunds"),
    ):
        assert client.request(method, path).status_code == 401
        denied = client.request(method, path, headers=member)
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "ADMIN_REQUIRED"


def test_cancel_run_releases_all_seats_and_only_refunds_outstanding_tickets(ctx, member, admin):
    client, engine = ctx
    paid = reserve(client, member, [101, 102], alighting=5012).json()
    assert pay(client, member, paid["id"]).status_code == 201
    first, second = [ticket["id"] for ticket in paid["tickets"]]
    cancelled = client.post(
        f"{API}/reservations/{paid['id']}/ticket-cancellations",
        headers=member,
        json={"ticket_ids": [first]},
    )
    assert cancelled.status_code == 200, cancelled.text
    held = reserve(client, admin, [101], boarding=5012).json()

    response = client.post(CANCEL, headers=admin)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "run_id": 501,
        "status": "CANCELLED",
        "cancelled_reservations": 2,
        "pending_refunds": 1,
    }
    replay = client.post(CANCEL, headers=admin)
    assert replay.status_code == 200
    assert replay.json()["cancelled_reservations"] == replay.json()["pending_refunds"] == 0
    with Session(engine) as db:
        run = db.get(Run, 501)
        assert run.status == "CANCELLED"
        service_date = run.service_date.isoformat()
        assert db.scalar(select(func.count()).select_from(SeatOccupancy)) == 0

    reservations = f"{API}/admin/reservations"
    newest = client.get(reservations, params={"size": 1}, headers=admin).json()
    assert newest["total"] == 2
    assert newest["items"][0]["id"] == held["id"]
    assert newest["items"][0]["refunds"] == []
    selection = {
        "service_date": service_date,
        "service_number": "T101",
        "reservation_id": paid["id"],
    }
    match = client.get(reservations, params=selection, headers=admin).json()
    assert match["total"] == 1
    reservation = match["items"][0]
    assert reservation["id"] == paid["id"]
    assert reservation["status"] == "CANCELLED"
    assert all(ticket["status"] == "CANCELLED" for ticket in reservation["tickets"])
    assert len(reservation["payments"]) == 1
    for key, value in (("service_number", "unknown"), ("service_date", "2000-01-01")):
        assert (
            client.get(reservations, params={**selection, key: value}, headers=admin).json()[
                "total"
            ]
            == 0
        )

    refunds = f"{API}/admin/refunds"
    pending = client.get(refunds, headers=admin, params={"status": "PENDING"}).json()
    assert pending["total"] == 2
    assert {row["ticket_id"]: row["reason"] for row in pending["items"]} == {
        first: "USER_CANCELLED",
        second: "RUN_CANCELLED",
    }
    assert [row["amount"] for row in pending["items"]] == [15000, 15000]
    assert client.get(refunds, headers=admin, params={"status": "SUCCEEDED"}).json()["total"] == 0


def test_boarded_run_cannot_be_cancelled_even_if_other_reservations_are_pending(ctx, member, admin):
    client, engine = ctx
    unpaid = reserve(client, member, [101]).json()
    paid = reserve(client, member, [102]).json()
    assert pay(client, member, paid["id"]).status_code == 201
    boarding = client.post(
        f"{API}/admin/tickets/{paid['tickets'][0]['id']}/boarding", headers=admin
    )
    assert boarding.status_code == 201, boarding.text
    failed = client.post(CANCEL, headers=admin)
    assert failed.status_code == 409, failed.text
    with Session(engine) as db:
        assert db.get(Run, 501).status == "ON_SALE"
        assert db.scalar(select(func.count()).select_from(SeatOccupancy)) == 4
    for reservation_id, status in ((unpaid["id"], "HELD"), (paid["id"], "BOARDED")):
        detail = client.get(f"{API}/reservations/{reservation_id}", headers=member).json()
        assert detail["tickets"][0]["status"] == status
        assert detail["refunds"] == []
