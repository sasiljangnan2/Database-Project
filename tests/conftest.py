import os
from pathlib import Path

import pytest
from booking_helpers import seed, token
from fastapi.testclient import TestClient
from pydantic import SecretStr
from pymysql.constants import CLIENT
from sqlalchemy import create_engine, event, inspect
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.db.base import Base
from app.db.session import get_db
from app.main import create_app

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def ctx(monkeypatch):
    monkeypatch.setattr(settings, "jwt_secret_key", SecretStr("test-key-" + "a" * 48))
    monkeypatch.setattr(settings, "enable_frontend_preview", False)
    engine = create_engine(
        "sqlite+pysqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _record):
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    seed(engine)
    application = create_app()

    def sessions():
        with Session(engine, expire_on_commit=False) as session:
            yield session

    application.dependency_overrides[get_db] = sessions
    with TestClient(application) as client:
        yield client, engine
    engine.dispose()


@pytest.fixture
def admin(ctx):
    return token(ctx[0], "admin@example.com")


@pytest.fixture
def member(ctx):
    return token(ctx[0], "member@example.com")


@pytest.fixture(scope="session")
def mysql_engine():
    dsn = os.getenv("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("TEST_DATABASE_URL is required for disposable MySQL checks")
    url = make_url(dsn)
    if url.drivername != "mysql+pymysql" or not (url.database or "").endswith("_test"):
        pytest.fail("Use mysql+pymysql and a dedicated empty database ending in _test")
    engine = create_engine(url, connect_args={"client_flag": CLIENT.MULTI_STATEMENTS})
    try:
        if inspect(engine).get_table_names():
            pytest.fail("Test database must be empty; existing tables will not be removed")
        with engine.begin() as connection:
            for filename in ("001_schema.sql", "002_seed.sql"):
                with connection.connection.driver_connection.cursor() as cursor:
                    cursor.execute((ROOT / "db" / filename).read_text(encoding="utf-8"))
                    while cursor.nextset():
                        pass
        yield engine
    finally:
        engine.dispose()
