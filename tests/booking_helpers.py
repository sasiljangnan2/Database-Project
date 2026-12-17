"""공통 테스트 데이터와 예약·결제 HTTP 요청."""

from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from app.core.security import hash_password
from app.models import (
    Fare,
    Route,
    RouteStop,
    Run,
    RunStop,
    Seat,
    Station,
    Train,
    TrainType,
    User,
)

PASSWORD = "member-test-password-123"
API = "/api/v1"
# 시연 운행: 지금부터 이틀 뒤 정각에 A역 출발, 40분 B역, 80분 C역 도착(UTC).
NOW = datetime.now(UTC).replace(tzinfo=None, minute=0, second=0, microsecond=0)
BASE = NOW + timedelta(days=2)
SEARCH_DATE = (BASE + timedelta(hours=9)).date().isoformat()  # Asia/Seoul 검색일


def seed(engine):
    """부모 행부터 단계별로 flush한다. relationship이 없어 FK 순서가 자동 보장되지 않는다."""
    with Session(engine) as db:
        levels = [
            [
                User(
                    id=1,
                    email="admin@example.com",
                    password_hash=hash_password(PASSWORD),
                    name="관리자",
                    phone="010",
                    role="ADMIN",
                ),
                User(
                    id=2,
                    email="member@example.com",
                    password_hash=hash_password(PASSWORD),
                    name="회원",
                    phone="010",
                ),
                Station(id=1, name="A역"),
                Station(id=2, name="B역"),
                Station(id=3, name="C역"),
                Station(id=4, name="폐역", is_active=False),
                TrainType(code="EXPRESS", name="급행"),
                Route(id=1, name="A~C"),
                Route(id=2, name="다른 노선"),
            ],
            [Train(id=1, identifier="TRAIN-010", train_type_code="EXPRESS")],
            [
                Seat(id=101, train_id=1, carriage_no=1, seat_number="1A", seat_class="STANDARD"),
                Seat(id=102, train_id=1, carriage_no=1, seat_number="1B", seat_class="STANDARD"),
                RouteStop(id=1, route_id=1, station_id=1, stop_order=1),
                RouteStop(id=2, route_id=1, station_id=2, stop_order=2),
                RouteStop(id=3, route_id=1, station_id=3, stop_order=3),
                RouteStop(id=4, route_id=2, station_id=1, stop_order=1),
                Fare(
                    id=901,
                    departure_station_id=1,
                    arrival_station_id=3,
                    train_type_code="EXPRESS",
                    seat_class="STANDARD",
                    amount=30000,
                ),
                Fare(
                    id=902,
                    departure_station_id=1,
                    arrival_station_id=2,
                    train_type_code="EXPRESS",
                    seat_class="STANDARD",
                    amount=15000,
                ),
                Fare(
                    id=903,
                    departure_station_id=2,
                    arrival_station_id=3,
                    train_type_code="EXPRESS",
                    seat_class="STANDARD",
                    amount=15000,
                ),
                Run(
                    id=501,
                    train_id=1,
                    route_id=1,
                    service_number="T101",
                    service_date=(BASE + timedelta(hours=9)).date(),
                    direction="A_TO_C",
                ),
            ],
            [
                RunStop(
                    id=5011,
                    run_id=501,
                    route_stop_id=1,
                    stop_order=1,
                    arrival_at=None,
                    departure_at=BASE,
                ),
                RunStop(
                    id=5012,
                    run_id=501,
                    route_stop_id=2,
                    stop_order=2,
                    arrival_at=BASE + timedelta(minutes=40),
                    departure_at=BASE + timedelta(minutes=45),
                ),
                RunStop(
                    id=5013,
                    run_id=501,
                    route_stop_id=3,
                    stop_order=3,
                    arrival_at=BASE + timedelta(minutes=80),
                    departure_at=None,
                ),
            ],
        ]
        for rows in levels:
            db.add_all(rows)
            db.flush()
        db.commit()


def token(client, email):
    response = client.post(f"{API}/auth/login", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def reserve(client, headers, seat_ids=(101,), boarding=5011, alighting=5013):
    return client.post(
        "/api/v1/reservations",
        headers=headers,
        json={
            "run_id": 501,
            "boarding_run_stop_id": boarding,
            "alighting_run_stop_id": alighting,
            "seat_ids": list(seat_ids),
            "passenger_count": len(seat_ids),
        },
    )


def pay(client, headers, reservation_id, key="payment-1", result="SUCCESS"):
    return client.post(
        f"/api/v1/reservations/{reservation_id}/payments",
        headers={**headers, "Idempotency-Key": key},
        json={"method": "DEMO_CARD", "demo_result": result},
    )
