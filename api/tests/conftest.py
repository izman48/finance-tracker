import os

# Populate required settings before importing the app (config is read at import
# time). Sandbox + non-production keeps the live-mode secret guard disabled, so a
# throwaway key is fine here. os.environ takes precedence over any .env file.
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("SECRET_KEY", "test-secret-key-not-for-production")
os.environ.setdefault("ENCRYPTION_KEY", "oGRxJNK_WkqVxoVJyfsMqY9qSjZQMZd_xJ706DSh62o=")
os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("TRUELAYER_SANDBOX", "true")

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import user_crypto
from app.core.database import Base, get_db
from app.core.rate_limit import auth_rate_limiter, user_rate_limiter
from app.main import app
import sys as _sys

from app.services.analytics import common as _common
from tests.clock import TODAY as _RUN_TODAY
from tests import shard as _shard

# One "today" for the whole run (T-08-27): test modules build dates from
# tests.clock.TODAY at import, so the app's `_today` returns that same day
# wherever it was imported, even if the run crosses midnight UTC.
_real_today = _common._today
for _module in list(_sys.modules.values()):
    if getattr(_module, "__name__", "").startswith("app.") and getattr(_module, "_today", None) is _real_today:
        _module._today = lambda: _RUN_TODAY
from app.core import security
from passlib.context import CryptContext

# Cheaper key stretching, in tests only (T-08-26). Most tests register and log
# in, and bcrypt (12 rounds) plus Argon2id (64 MiB, 3 passes) took about half
# of the suite's time. The same code runs, with the same algorithms, at a
# lower cost. The production parameters are recorded here and pinned by
# tests/unit/test_kdf_cost.py, so this can't hide a change to them.
PRODUCTION_KDF = {
    "argon2": (user_crypto._ARGON2_TIME_COST, user_crypto._ARGON2_MEMORY_COST, user_crypto._ARGON2_PARALLELISM),
    "pwd_context": security.pwd_context,
}
user_crypto._ARGON2_TIME_COST = 1
user_crypto._ARGON2_MEMORY_COST = 8 * user_crypto._ARGON2_PARALLELISM  # KiB, the least Argon2 allows
security.pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto", bcrypt__rounds=4)


# In-memory SQLite for tests
SQLALCHEMY_DATABASE_URL = "sqlite:///:memory:"

engine = create_engine(
    SQLALCHEMY_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def pytest_collection_modifyitems(config, items):
    _shard.deselect(config, items)


@pytest.fixture
def today_is(monkeypatch):
    """Move the run's pinned day to another one for this test (T-20-4).

    `today_is(day)` re-points the app's `_today` wherever it is bound, and
    returns the day, so the test builds its own dates from that same value.
    """
    def pin(day):
        for module in list(_sys.modules.values()):
            if getattr(module, "__name__", "").startswith("app.") and callable(getattr(module, "_today", None)):
                monkeypatch.setattr(module, "_today", lambda: day)
        return day
    return pin


@pytest.fixture(autouse=True)
def _test_dek():
    """Give direct-DB test code a session DEK for user-encrypted columns.

    Only affects the test's own thread: TestClient requests run in a separate
    thread, where the DEK comes from the bearer token via set_session_dek —
    the same path as production.
    """
    token = user_crypto.current_dek.set(user_crypto.generate_dek())
    auth_rate_limiter.reset()
    user_rate_limiter.reset()
    yield
    user_crypto.current_dek.reset(token)
    auth_rate_limiter.reset()
    user_rate_limiter.reset()


@pytest.fixture(scope="session")
def _empty_database():
    """The schema with no rows, built once per worker process."""
    source = create_engine("sqlite:///:memory:", poolclass=StaticPool)
    Base.metadata.create_all(bind=source)
    template = source.raw_connection()
    yield template.driver_connection
    template.close()
    source.dispose()


@pytest.fixture(scope="function")
def db_session(_empty_database):
    """Create a fresh database session for each test.

    Copies the empty template over the whole database (SQLite's backup API),
    so rows, ids and any schema change a test made all go. Creating and
    dropping every table instead took about 100 times as long.
    """
    # Back to the pool first: a transaction left open would block the copy.
    engine.dispose()
    with engine.connect() as connection:
        _empty_database.backup(connection.connection.driver_connection)
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture(scope="function")
def client(db_session):
    """Create a test client with database override."""

    def override_get_db():
        try:
            yield db_session
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def test_user_data():
    """Sample user data for tests."""
    return {
        "email": "test@example.com",
        "password": "securepassword123",
    }


@pytest.fixture
def authenticated_client(client, test_user_data):
    """Client with authenticated user."""
    # Register user
    client.post("/api/v1/auth/register", json=test_user_data)

    # Login to get token
    response = client.post(
        "/api/v1/auth/login",
        data={
            "username": test_user_data["email"],
            "password": test_user_data["password"],
        },
    )
    token = response.json()["access_token"]

    # Return client with auth header
    client.headers["Authorization"] = f"Bearer {token}"
    return client
