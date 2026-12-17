import pytest
from booking_helpers import pay, reserve
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.models import (
    BoardingCheck,
    Fare,
    Payment,
    Refund,
    Reservation,
    Run,
    RunStop,
    SeatOccupancy,
    Ticket,
)
from app.services import payments

API = "/api/v1"


def cancel(client, headers, reservation_id, *ticket_ids):
    return client.post(
        f"{API}/reservations/{reservation_id}/ticket-cancellations",
        headers=headers,
        json={"ticket_ids": list(ticket_ids)},
    )


def process(client, headers, refund_id, result):
    return client.post(
        f"{API}/admin/refunds/{refund_id}/process",
        headers=headers,
        json={"demo_result": result},
    )


def test_failed_payment_can_retry_with_new_key_and_original_fare(ctx, member, admin):
    client, engine = ctx
    held = reserve(client, member, (101, 102)).json()
    reservation_id = held["id"]
    assert pay(client, admin, reservation_id).status_code == 404
    declined = pay(client, member, reservation_id, key="try1", result="FAILURE")
    assert declined.status_code == 201
    assert declined.json()["status"] == "FAILED"
    replay = pay(client, member, reservation_id, key="try1", result="FAILURE")
    assert replay.status_code == 200
    assert replay.json() == declined.json()
    different = pay(client, member, reservation_id, key="try1", result="SUCCESS")
    assert different.status_code == 409
    assert different.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    detail_url = f"{API}/reservations/{reservation_id}"
    held = client.get(detail_url, headers=member).json()
    assert held["status"] == "PENDING_PAYMENT"
    assert all(t["status"] == "HELD" and t["issued_at"] is None for t in held["tickets"])

    with Session(engine) as db:
        db.get(Fare, 901).amount = 12345
        db.get(Run, 501).status = "CLOSED"
        db.commit()
    success = pay(client, member, reservation_id, key="try2")
    assert success.status_code == 201
    assert success.json()["amount"] == 60000
    assert success.json()["status"] == "SUCCEEDED"
    assert "request_hash" not in success.json()
    replay = pay(client, member, reservation_id, key="try2")
    assert replay.status_code == 200
    assert replay.json() == success.json()
    assert pay(client, member, reservation_id, key="try3").json()["error"]["code"] == "ALREADY_PAID"
    paid = client.get(detail_url, headers=member).json()
    assert paid["status"] == "PAID"
    assert len(paid["payments"]) == 2
    assert all(t["status"] == "ISSUED" and t["issued_at"] for t in paid["tickets"])
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(SeatOccupancy)) == 4


def test_payment_requires_each_ticket_to_own_its_complete_segment(ctx, member):
    client, engine = ctx
    held = reserve(client, member, (101, 102)).json()
    first, second = held["tickets"]
    # Keep the number of occupied seats and segments unchanged, but corrupt one segment's owner.
    with Session(engine) as db:
        db.execute(
            update(SeatOccupancy)
            .where(
                SeatOccupancy.ticket_id == first["id"],
                SeatOccupancy.segment_start_order == 2,
            )
            .values(ticket_id=second["id"])
        )
        db.commit()
    rejected = pay(client, member, held["id"])
    assert rejected.status_code == 409
    assert rejected.json()["error"]["code"] == "INVALID_STATE"
    detail = client.get(f"{API}/reservations/{held['id']}", headers=member).json()
    assert detail["payments"] == []
    assert all(t["status"] == "HELD" and t["issued_at"] is None for t in detail["tickets"])


@pytest.mark.parametrize("replay_decline", [False, True])
def test_payment_at_expiry_releases_all_seats(ctx, member, monkeypatch, replay_decline):
    client, engine = ctx
    held = reserve(client, member).json()
    if replay_decline:
        decline = pay(client, member, held["id"], result="FAILURE")
        assert decline.status_code == 201
    with Session(engine) as db:
        deadline = db.get(Reservation, held["id"]).expires_at
    monkeypatch.setattr(payments, "utc_now", lambda: deadline)
    if replay_decline:
        result = pay(client, member, held["id"], result="FAILURE")
        assert result.status_code == 200
        assert result.json() == decline.json()
    else:
        result = pay(client, member, held["id"])
        assert result.status_code == 409
        assert result.json()["error"]["code"] == "RESERVATION_EXPIRED"
    with Session(engine) as db:
        assert db.get(Reservation, held["id"]).status == "EXPIRED"
        assert db.get(Ticket, held["tickets"][0]["id"]).status == "EXPIRED"
        assert db.scalar(select(func.count()).select_from(SeatOccupancy)) == 0
        assert db.scalar(select(func.count()).select_from(Payment)) == int(replay_decline)


def test_partial_cancel_refund_retry_boarding_and_ownership(ctx, member, admin):
    client, engine = ctx
    original = reserve(client, member, (101, 102)).json()
    rid = original["id"]
    first, second = [t["id"] for t in original["tickets"]]
    board_url = f"{API}/admin/tickets/{second}/boarding"
    assert client.post(board_url, headers=admin).status_code == 409
    assert pay(client, member, rid).status_code == 201
    assert cancel(client, admin, rid, first).status_code == 404
    cancelled = cancel(client, member, rid, first)
    assert cancelled.status_code == 200
    assert cancelled.json()["reservation"]["status"] == "PARTIALLY_CANCELLED"
    (refund,) = cancelled.json()["refunds"]
    assert refund["amount"] == original["tickets"][0]["confirmed_amount"]
    assert (refund["status"], refund["reason"]) == ("PENDING", "USER_CANCELLED")
    assert cancel(client, member, rid, first).json() == cancelled.json()
    assert client.post(f"{API}/admin/tickets/{first}/boarding", headers=admin).status_code == 409
    assert process(client, member, refund["id"], "SUCCESS").status_code == 403
    assert client.get(f"{API}/refunds/{refund['id']}", headers=admin).status_code == 404
    assert client.get(f"{API}/refunds", headers=admin).json()["total"] == 0
    assert client.get(f"{API}/refunds", headers=member).json()["items"] == [refund]
    failure = process(client, admin, refund["id"], "FAILURE")
    assert failure.status_code == 200 and failure.json()["status"] == "FAILED"
    with Session(engine) as db:
        assert set(db.scalars(select(SeatOccupancy.ticket_id))) == {second}
    success = process(client, admin, refund["id"], "SUCCESS")
    assert success.status_code == 200 and success.json()["status"] == "SUCCEEDED"
    assert process(client, admin, refund["id"], "SUCCESS").json() == success.json()
    assert process(client, admin, refund["id"], "FAILURE").status_code == 409
    assert client.get(f"{API}/refunds/{refund['id']}", headers=member).json() == success.json()

    assert client.post(board_url, headers=member).status_code == 403
    boarded = client.post(board_url, headers=admin)
    assert boarded.status_code == 201
    assert boarded.json()["ticket_id"] == second and boarded.json()["checked_by"] == 1
    assert client.post(board_url, headers=admin).json()["error"]["code"] == "ALREADY_BOARDED"
    assert cancel(client, member, rid, second).status_code == 409
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(BoardingCheck)) == 1
        assert db.scalar(select(func.count()).select_from(Refund)) == 1


def test_ticket_cancellation_rejects_mixed_reservations_and_departure(ctx, member, monkeypatch):
    client, engine = ctx
    first = reserve(client, member, (101,)).json()
    other = reserve(client, member, (102,)).json()
    assert pay(client, member, first["id"]).status_code == 201
    first_id = first["tickets"][0]["id"]
    other_id = other["tickets"][0]["id"]
    mixed = cancel(client, member, first["id"], first_id, other_id)
    assert mixed.status_code == 404
    with Session(engine) as db:
        departure = db.get(RunStop, 5011).departure_at
    monkeypatch.setattr(payments, "utc_now", lambda: departure)
    assert cancel(client, member, first["id"], first_id).status_code == 409
    assert client.get(f"{API}/tickets/{first_id}", headers=member).json()["status"] == "ISSUED"
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(Refund)) == 0
        assert db.scalar(select(func.count()).select_from(SeatOccupancy)) == 4


def test_failed_refund_retry_checks_remaining_limit(ctx, member, admin):
    client, engine = ctx
    held = reserve(client, member, (101, 102)).json()
    assert pay(client, member, held["id"]).status_code == 201
    cancelled = cancel(client, member, held["id"], *(t["id"] for t in held["tickets"]))
    assert cancelled.json()["reservation"]["status"] == "CANCELLED"
    first, second = cancelled.json()["refunds"]
    assert process(client, admin, first["id"], "FAILURE").json()["status"] == "FAILED"
    assert process(client, admin, second["id"], "SUCCESS").json()["status"] == "SUCCEEDED"
    with Session(engine) as db:
        db.get(Refund, first["id"]).amount += 1
        db.commit()
    refused = process(client, admin, first["id"], "SUCCESS")
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "REFUND_LIMIT_EXCEEDED"
    with Session(engine) as db:
        assert db.get(Refund, first["id"]).status == "FAILED"
        assert db.scalar(select(func.count()).select_from(SeatOccupancy)) == 0
