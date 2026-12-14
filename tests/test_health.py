from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health_is_process_only():
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "scope": "process"}


def test_home_renders_booking_navigation():
    response = client.get("/")
    assert response.status_code == 200
    assert 'data-action="home">열차 예매</button>' in response.text
    assert 'data-action="bookings">예약 내역</button>' in response.text
