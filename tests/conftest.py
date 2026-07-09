"""Shared test fixtures.

Each test gets a fresh in-memory SQLite so module-level engine globals don't
leak across cases. We also reset the in-process caches and counters that the
services modules keep as module-level state.
"""
import importlib
import os
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def _fresh_db(monkeypatch):
    """Point DATABASE_URL at :memory: and re-import the engine modules."""
    monkeypatch.setenv("DATABASE_URL", "sqlite:///:memory:")
    monkeypatch.setenv("JWT_SECRET", "test-secret")

    # Re-import database/engine modules so the new env var takes effect.
    import app.database as database
    importlib.reload(database)
    import app.models as models
    importlib.reload(models)
    # models imported Base at module load; rebind it.
    models.Base = database.Base
    database.Base.metadata.create_all(bind=database.engine)

    # Reload everything that captures the engine at import time.
    import app.auth as auth_mod
    importlib.reload(auth_mod)
    import app.cache as cache_mod
    importlib.reload(cache_mod)
    import app.services.reference as reference
    importlib.reload(reference)
    import app.services.stats as stats_mod
    importlib.reload(stats_mod)
    import app.services.ratelimit as ratelimit_mod
    importlib.reload(ratelimit_mod)
    import app.services.refunds as refunds_mod
    importlib.reload(refunds_mod)
    import app.services.notifications as notifications_mod
    importlib.reload(notifications_mod)
    import app.services.export as export_mod
    importlib.reload(export_mod)
    import app.routers.health as health_r
    importlib.reload(health_r)
    import app.routers.auth as auth_r
    importlib.reload(auth_r)
    import app.routers.rooms as rooms_r
    importlib.reload(rooms_r)
    import app.routers.bookings as bookings_r
    importlib.reload(bookings_r)
    import app.routers.admin as admin_r
    importlib.reload(admin_r)
    import app.main as main_mod
    importlib.reload(main_mod)

    # Reset in-memory mutable service state.
    cache_mod._report_cache.clear()
    cache_mod._availability_cache.clear()
    reference._counter["value"] = 1000
    stats_mod._stats.clear()
    ratelimit_mod._buckets.clear()
    auth_mod._revoked_tokens.clear()

    yield


@pytest.fixture
def client():
    """FastAPI TestClient bound to a freshly loaded app."""
    from app.main import app
    return TestClient(app)


def _future_iso(hours: int) -> str:
    return (
        datetime.now(timezone.utc) + timedelta(hours=hours)
    ).replace(minute=0, second=0, microsecond=0).isoformat()


@pytest.fixture
def future_iso():
    return _future_iso


@pytest.fixture
def unique_org():
    """Yield a fresh org name per test."""
    return f"acme-{int(time.time() * 1000)}-{id(object())}"


def _register(client: TestClient, org_name: str, username: str, password: str = "pw12345"):
    return client.post(
        "/auth/register",
        json={"org_name": org_name, "username": username, "password": password},
    )


def _login(client: TestClient, org_name: str, username: str, password: str = "pw12345"):
    return client.post(
        "/auth/login",
        json={"org_name": org_name, "username": username, "password": password},
    )


@pytest.fixture
def make_admin(client, unique_org):
    """Register an org admin; return (org_name, username, headers)."""
    username = "alice"
    r = _register(client, unique_org, username)
    assert r.status_code == 201, r.text
    r = _login(client, unique_org, username)
    assert r.status_code == 200, r.text
    token = r.json()["access_token"]
    return unique_org, username, {"Authorization": f"Bearer {token}"}


@pytest.fixture
def make_member(client, make_admin):
    """Register a member in the same org as make_admin's admin."""
    org_name, _admin_user, admin_headers = make_admin
    username = "bob"
    r = _register(client, org_name, username)
    assert r.status_code == 201, r.text
    r = _login(client, org_name, username)
    assert r.status_code == 200, r.text
    token = r.json()["access_token"]
    return org_name, username, {"Authorization": f"Bearer {token}"}


@pytest.fixture
def room(client, make_admin):
    """Create a room and return (room_id, admin_headers)."""
    _org, _user, headers = make_admin
    r = client.post(
        "/rooms",
        json={"name": "Focus Room", "capacity": 4, "hourly_rate_cents": 1000},
        headers=headers,
    )
    assert r.status_code == 201, r.text
    return r.json()["id"], headers