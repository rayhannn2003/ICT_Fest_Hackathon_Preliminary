"""Regression tests for JWT authentication: logout, refresh rotation, claims."""
from datetime import datetime, timezone

import jwt
from fastapi.testclient import TestClient

from app.config import JWT_ALGORITHM, JWT_SECRET
from app.main import app

client = TestClient(app)

REQUIRED_CLAIMS = {"sub", "org", "role", "jti", "iat", "exp", "type"}
ACCESS_LIFETIME_SECONDS = 900
REFRESH_LIFETIME_SECONDS = 7 * 24 * 60 * 60


def _unique_suffix() -> str:
    return str(datetime.now(timezone.utc).timestamp()).replace(".", "")


def _register_and_login(org: str, username: str, password: str = "pass123") -> dict:
    reg = client.post(
        "/auth/register",
        json={"org_name": org, "username": username, "password": password},
    )
    assert reg.status_code == 201
    login = client.post(
        "/auth/login",
        json={"org_name": org, "username": username, "password": password},
    )
    assert login.status_code == 200
    return login.json()


def _decode(token: str) -> dict:
    return jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])


def test_logout_invalidates_access_token_immediately():
    suffix = _unique_suffix()
    org = f"auth-logout-{suffix}"
    user = f"admin-{suffix}"

    tokens = _register_and_login(org, user)
    access = tokens["access_token"]
    headers = {"Authorization": f"Bearer {access}"}

    rooms_before = client.get("/rooms", headers=headers)
    assert rooms_before.status_code == 200

    logout = client.post("/auth/logout", headers=headers)
    assert logout.status_code == 200
    assert logout.json() == {"status": "ok"}

    rooms_after = client.get("/rooms", headers=headers)
    assert rooms_after.status_code == 401


def test_refresh_token_is_single_use():
    suffix = _unique_suffix()
    org = f"auth-refresh-reuse-{suffix}"
    user = f"admin-{suffix}"

    tokens = _register_and_login(org, user)
    refresh_r1 = tokens["refresh_token"]

    first = client.post("/auth/refresh", json={"refresh_token": refresh_r1})
    assert first.status_code == 200
    body = first.json()
    assert "access_token" in body
    assert "refresh_token" in body
    assert body["token_type"] == "bearer"

    second = client.post("/auth/refresh", json={"refresh_token": refresh_r1})
    assert second.status_code == 401


def test_refresh_returns_newly_rotated_tokens():
    suffix = _unique_suffix()
    org = f"auth-refresh-rotate-{suffix}"
    user = f"admin-{suffix}"

    tokens = _register_and_login(org, user)
    access_a1 = tokens["access_token"]
    refresh_r1 = tokens["refresh_token"]

    rotated = client.post("/auth/refresh", json={"refresh_token": refresh_r1})
    assert rotated.status_code == 200
    body = rotated.json()

    access_a2 = body["access_token"]
    refresh_r2 = body["refresh_token"]

    assert access_a2 != access_a1
    assert refresh_r2 != refresh_r1

    access_claims = _decode(access_a2)
    refresh_claims = _decode(refresh_r2)

    assert access_claims["type"] == "access"
    assert refresh_claims["type"] == "refresh"
    assert access_claims["jti"] != refresh_claims["jti"]


def test_token_types_are_enforced():
    suffix = _unique_suffix()
    org = f"auth-token-types-{suffix}"
    user = f"admin-{suffix}"

    tokens = _register_and_login(org, user)
    access = tokens["access_token"]
    refresh = tokens["refresh_token"]

    refresh_with_access = client.post(
        "/auth/refresh",
        json={"refresh_token": access},
    )
    assert refresh_with_access.status_code == 401

    rooms_with_refresh = client.get(
        "/rooms",
        headers={"Authorization": f"Bearer {refresh}"},
    )
    assert rooms_with_refresh.status_code == 401


def test_required_jwt_claims_present():
    suffix = _unique_suffix()
    org = f"auth-claims-{suffix}"
    user = f"admin-{suffix}"

    tokens = _register_and_login(org, user)
    access_claims = _decode(tokens["access_token"])
    refresh_claims = _decode(tokens["refresh_token"])

    assert REQUIRED_CLAIMS.issubset(access_claims.keys())
    assert REQUIRED_CLAIMS.issubset(refresh_claims.keys())

    assert isinstance(access_claims["sub"], str)
    assert access_claims["type"] == "access"
    assert refresh_claims["type"] == "refresh"
    assert access_claims["jti"] != refresh_claims["jti"]


def test_exact_token_expiration_durations():
    suffix = _unique_suffix()
    org = f"auth-expiry-{suffix}"
    user = f"admin-{suffix}"

    tokens = _register_and_login(org, user)
    access_claims = _decode(tokens["access_token"])
    refresh_claims = _decode(tokens["refresh_token"])

    access_lifetime = access_claims["exp"] - access_claims["iat"]
    refresh_lifetime = refresh_claims["exp"] - refresh_claims["iat"]

    assert access_lifetime == ACCESS_LIFETIME_SECONDS
    assert refresh_lifetime == REFRESH_LIFETIME_SECONDS
