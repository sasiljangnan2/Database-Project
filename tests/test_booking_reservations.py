"""예약·승차권 API와 점유 행의 상태를 함께 검증한다."""

from datetime import timedelta

from booking_helpers import reserve
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.time import utc_now
from app.models import Fare, Reservation, Run, RunStop, Seat, SeatOccupancy, Ticket, Train
from app.services import reservations

API = "/api/v1"


def test_adjacent_segments_and_multi_seat_rollback(ctx, member, monkeypatch):
    client, engine = ctx
    first = reserve(client, member, seat_ids=(102,), alighting=5012)
    assert first.status_code == 201, first.text
    conflict = reserve(client, member, seat_ids=(101, 102))
    assert (conflict.status_code, conflict.json()["error"]["code"]) == (409, "SEAT_CONFLICT")
    # 사전 조회에서 충돌을 놓쳐도 복합 PK가 두 번째 좌석에서 전체 요청을 롤백한다.
    with monkeypatch.context() as patch:
        patch.setattr(reservations.runs, "occupied_seat_ids", lambda *args: set())
        duplicate = reserve(client, member, seat_ids=(101, 102))
    assert (duplicate.status_code, duplicate.json()["error"]["code"]) == (409, "SEAT_CONFLICT")
    adjacent = reserve(client, member, seat_ids=(102,), boarding=5012)
    assert adjacent.status_code == 201, adjacent.text
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(Reservation)) == 2
        assert db.scalar(select(func.count()).select_from(Ticket)) == 2
        assert db.execute(
            select(SeatOccupancy.seat_id, SeatOccupancy.segment_start_order).order_by(
                SeatOccupancy.segment_start_order
            )
        ).all() == [(102, 1), (102, 2)]


def test_unpaid_cancel_releases_all_segments_and_is_scoped_to_owner(ctx, member, admin):
    client, engine = ctx
    created = reserve(client, member, seat_ids=(101, 102))
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["status"] == "PENDING_PAYMENT" and body["total_amount"] == 60000
    assert [t["confirmed_amount"] for t in body["tickets"]] == [30000, 30000]
    url = f"{API}/reservations/{body['id']}"
    ticket = f"{API}/tickets/{body['tickets'][0]['id']}"
    assert client.get(url, headers=member).json() == body
    assert client.get(ticket, headers=member).json() == body["tickets"][0]
    assert client.get(ticket, headers=admin).status_code == 404
    assert client.get(url, headers=admin).status_code == 404
    assert client.post(f"{url}/cancel", headers=admin).status_code == 404
    assert client.get(f"{API}/reservations", headers=admin).json()["total"] == 0
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(SeatOccupancy)) == 4
    cancelled = client.post(f"{url}/cancel", headers=member)
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["status"] == "CANCELLED"
    assert cancelled.json()["refunds"] == [] and cancelled.json()["payments"] == []
    assert all(
        t["status"] == "CANCELLED" and t["cancelled_at"] for t in cancelled.json()["tickets"]
    )
    assert reserve(client, member, seat_ids=(101, 102)).status_code == 201


def test_foreign_train_stop_fare_and_input_validation(ctx, member):
    client, engine = ctx
    assert reserve(client, member, boarding=5012, alighting=5011).status_code == 422
    assert reserve(client, member, seat_ids=(True,)).status_code == 422
    assert reserve(client, member, seat_ids=(101, 101)).status_code == 422
    with Session(engine) as db:
        db.add(Train(id=2, identifier="OTHER", train_type_code="EXPRESS"))
        db.flush()
        db.add(Seat(id=103, train_id=2, carriage_no=1, seat_number="1A", seat_class="STANDARD"))
        db.add(
            Run(
                id=502,
                train_id=2,
                route_id=1,
                service_number="T102",
                service_date=utc_now().date(),
                direction="A_TO_C",
            )
        )
        db.flush()
        db.add(
            RunStop(
                id=5023,
                run_id=502,
                route_stop_id=3,
                stop_order=3,
                arrival_at=utc_now() + timedelta(days=2),
            )
        )
        db.delete(db.get(Fare, 901))
        db.commit()
    assert reserve(client, member, seat_ids=(103,), alighting=5012).status_code == 422
    assert reserve(client, member, alighting=5023).status_code == 422
    assert reserve(client, member).status_code == 422
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(Reservation)) == 0


def test_expiry_at_deadline_is_visible_and_frees_occupancy(ctx, member, monkeypatch):
    client, engine = ctx
    first = reserve(client, member, seat_ids=(101, 102)).json()
    with Session(engine) as db:
        expires = db.get(Reservation, first["id"]).expires_at
    monkeypatch.setattr(reservations, "utc_now", lambda: expires)
    expired = client.get(f"{API}/reservations", params={"status": "EXPIRED"}, headers=member)
    assert [r["id"] for r in expired.json()["items"]] == [first["id"]]
    detail = client.get(f"{API}/reservations/{first['id']}", headers=member).json()
    assert detail["status"] == "EXPIRED"
    assert [ticket["status"] for ticket in detail["tickets"]] == ["EXPIRED", "EXPIRED"]
    ticket_id = first["tickets"][0]["id"]
    assert client.get(f"{API}/tickets/{ticket_id}", headers=member).json()["status"] == "EXPIRED"
    rejected = client.post(f"{API}/reservations/{first['id']}/cancel", headers=member)
    assert (rejected.status_code, rejected.json()["error"]["code"]) == (409, "RESERVATION_EXPIRED")
    with Session(engine) as db:
        assert db.get(Reservation, first["id"]).status == "EXPIRED"
        assert db.get(Ticket, ticket_id).status == "EXPIRED"
        assert db.scalar(select(func.count()).select_from(SeatOccupancy)) == 0
    assert reserve(client, member, seat_ids=(101, 102)).status_code == 201


def test_new_reservation_sweeps_expired_holds_and_caps_expiry_at_departure(
    ctx, member, monkeypatch
):
    client, engine = ctx
    with Session(engine) as db:
        departure = db.get(RunStop, 5011).departure_at
    start = departure - timedelta(minutes=12)
    monkeypatch.setattr(reservations, "utc_now", lambda: start)
    first = reserve(client, member).json()
    start = departure - timedelta(minutes=2)
    second = reserve(client, member)
    assert second.status_code == 201, second.text
    with Session(engine) as db:
        assert db.get(Reservation, first["id"]).status == "EXPIRED"
        assert db.get(Reservation, second.json()["id"]).expires_at == departure
        assert set(db.scalars(select(SeatOccupancy.ticket_id))) == {
            second.json()["tickets"][0]["id"]
        }
    start = departure
    assert reserve(client, member, seat_ids=(102,)).status_code == 409
