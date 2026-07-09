"""Authentication contract tests.

Covers registration role split, duplicate-username error, login error code,
logout invalidation, refresh token rotation, and refresh single-use.
"""
import time


def test_register_first_user_is_admin(client, unique_org):
    r = client.post(
        "/auth/register",
        json={"org_name": unique_org, "username": "alice", "password": "pw12345"},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["role"] == "admin"
    assert body["username"] == "alice"


def test_register_second_user_is_member(client, make_admin):
    org_name, _admin, _admin_headers = make_admin
    r = client.post(
        "/auth/register",
        json={"org_name": org_name, "username": "carol", "password": "pw12345"},
    )
    assert r.status_code == 201, r.text
    assert r.json()["role"] == "member"


def test_register_duplicate_username_is_409(client, make_admin):
    org_name, _admin_user, _headers = make_admin
    r = client.post(
        "/auth/register",
        json={"org_name": org_name, "username": "alice", "password": "pw12345"},
    )
    assert r.status_code == 409, r.text
    body = r.json()
    assert body["code"] == "USERNAME_TAKEN"


def test_login_bad_password_is_401_invalid_credentials(client, make_admin):
    org_name, username, _h = make_admin
    r = client.post(
        "/auth/login",
        json={"org_name": org_name, "username": username, "password": "WRONG"},
    )
    assert r.status_code == 401, r.text
    assert r.json()["code"] == "INVALID_CREDENTIALS"


def test_logout_invalidates_access_token(client, make_admin):
    org_name, _username, headers = make_admin

    # Confirm the token works.
    r = client.get("/rooms", headers=headers)
    assert r.status_code == 200, r.text

    # Logout.
    r = client.post("/auth/logout", headers=headers)
    assert r.status_code == 200, r.text

    # The same token must NOT be usable any more.
    r = client.get("/rooms", headers=headers)
    assert r.status_code == 401, r.text


def test_refresh_returns_new_tokens(client, make_admin):
    org_name, _username, headers = make_admin
    r = client.post(
        "/auth/login",
        json={"org_name": org_name, "username": "alice", "password": "pw12345"},
    )
    refresh = r.json()["refresh_token"]

    r = client.post("/auth/refresh", json={"refresh_token": refresh})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["access_token"]
    assert body["refresh_token"]
    # New tokens must be different from the presented ones.
    assert body["refresh_token"] != refresh


def test_refresh_single_use(client, make_admin):
    org_name, _username, _h = make_admin
    r = client.post(
        "/auth/login",
        json={"org_name": org_name, "username": "alice", "password": "pw12345"},
    )
    refresh = r.json()["refresh_token"]

    # First refresh succeeds.
    r1 = client.post("/auth/refresh", json={"refresh_token": refresh})
    assert r1.status_code == 200, r1.text

    # Reusing the same refresh token must be rejected with 401.
    r2 = client.post("/auth/refresh", json={"refresh_token": refresh})
    assert r2.status_code == 401, r2.text


def test_access_token_cannot_be_used_for_refresh(client, make_admin):
    org_name, _username, headers = make_admin
    r = client.get("/rooms", headers=headers)
    assert r.status_code == 200, r.text
    access = r.request.headers["Authorization"].split(" ", 1)[1]

    r = client.post("/auth/refresh", json={"refresh_token": access})
    assert r.status_code == 401, r.text