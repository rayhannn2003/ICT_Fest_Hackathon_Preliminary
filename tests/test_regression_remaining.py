"""Final audit regression tests: registration, auth errors, usage report,
availability, stats, export, error contract, models, concurrency, liveness."""
import csv
import io
import json
import os
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

import jwt
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)

BASE_URL = os.environ.get("COWORK_TEST_BASE_URL", "http://127.0.0.1:8000")
REQUEST_TIMEOUT = 30
FUTURE_TIMEOUT = 90
PASSWORD = "pass123"
JWT_SECRET = os.getenv("JWT_SECRET", "cowork-dev-secret-change-me")

EXPECTED_HEADER = "id,reference_code,room_id,user_id,start_time,end_time,status,price_cents"


def _suffix() -> str:
    return str(datetime.now(timezone.utc).timestamp()).replace(".", "")


def _future_day(days_ahead: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days_ahead)).strftime("%Y-%m-%d")


def _register(org: str, username: str, expect: int = 201):
    response = client.post(
        "/auth/register",
        json={"org_name": org, "username": username, "password": PASSWORD},
    )
    assert response.status_code == expect, response.text
    return response


def _login(org: str, username: str) -> str:
    response = client.post(
        "/auth/login",
        json={"org_name": org, "username": username, "password": PASSWORD},
    )
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _create_room(token: str, name: str, rate: int = 1000) -> int:
    response = client.post(
        "/rooms",
        json={"name": name, "capacity": 8, "hourly_rate_cents": rate},
        headers=_headers(token),
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _book(token: str, room_id: int, start: str, end: str, expect: int = 201):
    response = client.post(
        "/bookings",
        json={"room_id": room_id, "start_time": start, "end_time": end},
        headers=_headers(token),
    )
    assert response.status_code == expect, response.text
    return response.json()


def _report(token: str, frm: str, to: str) -> dict:
    response = client.get(
        f"/admin/usage-report?from={frm}&to={to}", headers=_headers(token)
    )
    assert response.status_code == 200, response.text
    return response.json()


def _room_row(report: dict, room_id: int) -> dict:
    rows = [r for r in report["rooms"] if r["room_id"] == room_id]
    assert len(rows) == 1, report
    return rows[0]


class Org:
    """Fresh organization with one admin (and optionally members)."""

    def __init__(self, label: str):
        s = _suffix()
        self.name = f"rem-{label}-{s}"
        self.admin = f"admin-{label}-{s}"
        _register(self.name, self.admin)
        self.admin_token = _login(self.name, self.admin)

    def add_member(self, label: str) -> str:
        username = f"member-{label}-{_suffix()}"
        _register(self.name, username)
        return _login(self.name, username)


# ---------------------------------------------------------------------------
# Registration and authentication
# ---------------------------------------------------------------------------

def test_a_duplicate_username_same_org_rejected():
    org = f"rem-dup-{_suffix()}"
    _register(org, "alice")
    response = client.post(
        "/auth/register",
        json={"org_name": org, "username": "alice", "password": "other-pass"},
    )
    assert response.status_code == 409, response.text
    assert response.json()["code"] == "USERNAME_TAKEN"
    assert "detail" in response.json()


def test_b_same_username_in_different_orgs_allowed():
    s = _suffix()
    r1 = _register(f"rem-orga-{s}", "alice")
    r2 = _register(f"rem-orgb-{s}", "alice")
    assert r1.json()["org_id"] != r2.json()["org_id"]
    assert r1.json()["username"] == r2.json()["username"] == "alice"


def test_c_first_user_admin_second_member():
    org = f"rem-roles-{_suffix()}"
    first = _register(org, "first-user").json()
    second = _register(org, "second-user").json()
    assert first["role"] == "admin"
    assert second["role"] == "member"


def test_d_invalid_password_401():
    org = Org("badpass")
    response = client.post(
        "/auth/login",
        json={"org_name": org.name, "username": org.admin, "password": "wrong"},
    )
    assert response.status_code == 401
    assert response.json()["code"] == "INVALID_CREDENTIALS"


def test_e_unknown_org_login_401():
    response = client.post(
        "/auth/login",
        json={"org_name": f"no-such-org-{_suffix()}", "username": "x", "password": "y"},
    )
    assert response.status_code == 401
    body = response.json()
    assert body["code"] == "INVALID_CREDENTIALS"
    # Must not disclose whether the org or user exists.
    assert "org" not in body["detail"].lower()


def test_f_missing_and_malformed_tokens_401():
    # No Authorization header.
    assert client.get("/rooms").status_code == 401
    # Not a bearer scheme.
    assert client.get("/rooms", headers={"Authorization": "Basic abc"}).status_code == 401
    # Garbage bearer token.
    assert client.get("/rooms", headers=_headers("not.a.jwt")).status_code == 401

    now = int(datetime.now(timezone.utc).timestamp())
    # Expired but properly signed access token.
    expired = jwt.encode(
        {"sub": "1", "org": 1, "role": "member", "jti": "e1",
         "iat": now - 2000, "exp": now - 1000, "type": "access"},
        JWT_SECRET, algorithm="HS256",
    )
    assert client.get("/rooms", headers=_headers(expired)).status_code == 401

    # Signed token missing the sub claim.
    no_sub = jwt.encode(
        {"org": 1, "role": "member", "jti": "e2",
         "iat": now, "exp": now + 900, "type": "access"},
        JWT_SECRET, algorithm="HS256",
    )
    assert client.get("/rooms", headers=_headers(no_sub)).status_code == 401

    # Signed token missing the jti claim.
    no_jti = jwt.encode(
        {"sub": "1", "org": 1, "role": "member",
         "iat": now, "exp": now + 900, "type": "access"},
        JWT_SECRET, algorithm="HS256",
    )
    assert client.get("/rooms", headers=_headers(no_jti)).status_code == 401

    # Signed token with a non-numeric sub.
    bad_sub = jwt.encode(
        {"sub": "not-a-number", "org": 1, "role": "member", "jti": "e3",
         "iat": now, "exp": now + 900, "type": "access"},
        JWT_SECRET, algorithm="HS256",
    )
    assert client.get("/rooms", headers=_headers(bad_sub)).status_code == 401


# ---------------------------------------------------------------------------
# Usage report
# ---------------------------------------------------------------------------

def test_g_zero_booking_rooms_included():
    org = Org("zeroroom")
    day = _future_day(120)
    busy_room = _create_room(org.admin_token, "Busy Room")
    idle_room = _create_room(org.admin_token, "Idle Room")
    _book(org.admin_token, busy_room, f"{day}T10:00:00Z", f"{day}T12:00:00Z")

    report = _report(org.admin_token, day, day)
    busy = _room_row(report, busy_room)
    idle = _room_row(report, idle_room)
    assert busy["confirmed_bookings"] == 1
    assert busy["revenue_cents"] == 2000
    assert idle["confirmed_bookings"] == 0
    assert idle["revenue_cents"] == 0


def test_h_inclusive_from_boundary():
    org = Org("fromb")
    day = _future_day(121)
    room = _create_room(org.admin_token, "From Room")
    # Starts exactly at the from-date midnight.
    _book(org.admin_token, room, f"{day}T00:00:00Z", f"{day}T01:00:00Z")
    report = _report(org.admin_token, day, _future_day(122))
    assert _room_row(report, room)["confirmed_bookings"] == 1


def test_i_inclusive_to_boundary():
    org = Org("tob")
    day = _future_day(124)
    room = _create_room(org.admin_token, "To Room")
    # Starts on the final day of the range.
    _book(org.admin_token, room, f"{day}T22:00:00Z", f"{day}T23:00:00Z")
    report = _report(org.admin_token, _future_day(123), day)
    assert _room_row(report, room)["confirmed_bookings"] == 1


def test_j_outside_boundaries_excluded():
    org = Org("outside")
    room = _create_room(org.admin_token, "Boundary Room")
    day_before = _future_day(126)
    day = _future_day(127)
    day_after = _future_day(128)

    # One second before the from-day midnight.
    _book(org.admin_token, room, f"{day_before}T23:59:59Z", f"{day}T00:59:59Z")
    # Exactly one second after the to-day ends (start of next day).
    _book(org.admin_token, room, f"{day_after}T00:00:00Z", f"{day_after}T01:00:00Z")
    # In-range control booking.
    _book(org.admin_token, room, f"{day}T10:00:00Z", f"{day}T11:00:00Z")

    report = _report(org.admin_token, day, day)
    row = _room_row(report, room)
    assert row["confirmed_bookings"] == 1
    assert row["revenue_cents"] == 1000


def test_k_confirmed_bookings_only():
    org = Org("confonly")
    day = _future_day(130)
    room = _create_room(org.admin_token, "Confirmed Room")
    _book(org.admin_token, room, f"{day}T09:00:00Z", f"{day}T10:00:00Z")
    doomed = _book(org.admin_token, room, f"{day}T11:00:00Z", f"{day}T12:00:00Z")
    cancel = client.post(
        f"/bookings/{doomed['id']}/cancel", headers=_headers(org.admin_token)
    )
    assert cancel.status_code == 200

    report = _report(org.admin_token, day, day)
    row = _room_row(report, room)
    assert row["confirmed_bookings"] == 1
    assert row["revenue_cents"] == 1000


def test_l_report_updates_immediately():
    org = Org("fresh")
    day = _future_day(132)
    room = _create_room(org.admin_token, "Fresh Room")

    before = _room_row(_report(org.admin_token, day, day), room)
    assert before["confirmed_bookings"] == 0

    booking = _book(org.admin_token, room, f"{day}T10:00:00Z", f"{day}T11:00:00Z")
    after_create = _room_row(_report(org.admin_token, day, day), room)
    assert after_create["confirmed_bookings"] == 1, "report stale after creation"
    assert after_create["revenue_cents"] == 1000

    cancel = client.post(
        f"/bookings/{booking['id']}/cancel", headers=_headers(org.admin_token)
    )
    assert cancel.status_code == 200
    after_cancel = _room_row(_report(org.admin_token, day, day), room)
    assert after_cancel["confirmed_bookings"] == 0, "report stale after cancellation"
    assert after_cancel["revenue_cents"] == 0


# ---------------------------------------------------------------------------
# Availability
# ---------------------------------------------------------------------------

def test_m_creation_invalidates_availability_cache():
    org = Org("availcache")
    day = _future_day(134)
    room = _create_room(org.admin_token, "Avail Room")

    first = client.get(
        f"/rooms/{room}/availability?date={day}", headers=_headers(org.admin_token)
    )
    assert first.status_code == 200
    assert first.json()["busy"] == []

    _book(org.admin_token, room, f"{day}T10:00:00Z", f"{day}T11:00:00Z")
    second = client.get(
        f"/rooms/{room}/availability?date={day}", headers=_headers(org.admin_token)
    )
    assert second.status_code == 200
    assert len(second.json()["busy"]) == 1, "availability stale after creation"


def test_n_busy_interval_ordering():
    org = Org("ordering")
    day = _future_day(136)
    room = _create_room(org.admin_token, "Order Room")
    # Created out of chronological order.
    for hour in (14, 8, 11):
        _book(org.admin_token, room, f"{day}T{hour:02d}:00:00Z", f"{day}T{hour + 1:02d}:00:00Z")

    body = client.get(
        f"/rooms/{room}/availability?date={day}", headers=_headers(org.admin_token)
    ).json()
    starts = [interval["start_time"] for interval in body["busy"]]
    assert starts == sorted(starts)
    assert len(starts) == 3


def test_o_utc_date_filtering():
    org = Org("utcdate")
    day = _future_day(138)
    next_day = _future_day(139)
    room = _create_room(org.admin_token, "UTC Room")

    # +05:00 offset: local next_day 02:00 is UTC day 21:00.
    _book(org.admin_token, room, f"{next_day}T02:00:00+05:00", f"{next_day}T03:00:00+05:00")

    on_day = client.get(
        f"/rooms/{room}/availability?date={day}", headers=_headers(org.admin_token)
    ).json()
    on_next = client.get(
        f"/rooms/{room}/availability?date={next_day}", headers=_headers(org.admin_token)
    ).json()
    assert len(on_day["busy"]) == 1, "offset input must be filed under its UTC date"
    assert on_day["busy"][0]["start_time"].startswith(f"{day}T21:00:00")
    assert on_next["busy"] == []


# ---------------------------------------------------------------------------
# Room stats
# ---------------------------------------------------------------------------

def test_p_stats_confirmed_only():
    org = Org("statsconf")
    day = _future_day(140)
    room = _create_room(org.admin_token, "Stats Room")
    _book(org.admin_token, room, f"{day}T09:00:00Z", f"{day}T10:00:00Z")
    doomed = _book(org.admin_token, room, f"{day}T11:00:00Z", f"{day}T13:00:00Z")
    client.post(f"/bookings/{doomed['id']}/cancel", headers=_headers(org.admin_token))

    body = client.get(f"/rooms/{room}/stats", headers=_headers(org.admin_token)).json()
    assert body["total_confirmed_bookings"] == 1
    assert body["total_revenue_cents"] == 1000


def test_q_stats_after_create_and_cancel():
    org = Org("statslive")
    day = _future_day(142)
    room = _create_room(org.admin_token, "Live Stats Room")

    def stats() -> dict:
        return client.get(f"/rooms/{room}/stats", headers=_headers(org.admin_token)).json()

    assert stats()["total_confirmed_bookings"] == 0
    booking = _book(org.admin_token, room, f"{day}T09:00:00Z", f"{day}T10:00:00Z")
    assert stats() == {
        "room_id": room,
        "total_confirmed_bookings": 1,
        "total_revenue_cents": 1000,
    }
    client.post(f"/bookings/{booking['id']}/cancel", headers=_headers(org.admin_token))
    after = stats()
    assert after["total_confirmed_bookings"] == 0
    assert after["total_revenue_cents"] == 0


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

def _export_text(token: str, query: str = "") -> str:
    response = client.get(f"/admin/export{query}", headers=_headers(token))
    assert response.status_code == 200, response.text
    return response.text


def test_r_exact_csv_header():
    org = Org("csvheader")
    text = _export_text(org.admin_token)
    first_line = text.splitlines()[0]
    assert first_line == EXPECTED_HEADER
    assert not text.startswith("\ufeff"), "BOM not allowed"


def test_s_csv_row_field_order():
    org = Org("csvorder")
    day = _future_day(144)
    room = _create_room(org.admin_token, "CSV Room", rate=1500)
    booking = _book(org.admin_token, room, f"{day}T10:00:00Z", f"{day}T12:00:00Z")

    rows = list(csv.reader(io.StringIO(_export_text(org.admin_token))))
    assert rows[0] == EXPECTED_HEADER.split(",")
    data = [r for r in rows[1:] if r and r[0] == str(booking["id"])]
    assert len(data) == 1
    row = data[0]
    assert row[1] == booking["reference_code"]
    assert row[2] == str(room)
    assert row[3] == str(booking["user_id"])
    assert row[4] == booking["start_time"]
    assert row[5] == booking["end_time"]
    assert row[6] == "confirmed"
    assert row[7] == "3000"


def test_t_room_filtering_and_cross_org_room_404():
    org = Org("roomfilter")
    day = _future_day(146)
    room_a = _create_room(org.admin_token, "Filter A")
    room_b = _create_room(org.admin_token, "Filter B")
    _book(org.admin_token, room_a, f"{day}T09:00:00Z", f"{day}T10:00:00Z")
    _book(org.admin_token, room_b, f"{day}T09:00:00Z", f"{day}T10:00:00Z")

    rows = list(csv.reader(io.StringIO(_export_text(org.admin_token, f"?room_id={room_a}"))))
    data = rows[1:]
    assert data, "expected filtered rows"
    assert all(r[2] == str(room_a) for r in data if r)

    other = Org("roomfilter-other")
    other_room = _create_room(other.admin_token, "Other Org Room")
    response = client.get(
        f"/admin/export?room_id={other_room}", headers=_headers(org.admin_token)
    )
    assert response.status_code == 404
    assert response.json()["code"] == "ROOM_NOT_FOUND"


def test_u_export_org_isolation_both_modes():
    org_a = Org("iso-a")
    org_b = Org("iso-b")
    day = _future_day(148)
    room_b = _create_room(org_b.admin_token, "B Room")
    booking_b = _book(org_b.admin_token, room_b, f"{day}T09:00:00Z", f"{day}T10:00:00Z")

    for query in ("?include_all=true", "?include_all=false", ""):
        text = _export_text(org_a.admin_token, query)
        assert booking_b["reference_code"] not in text
        for row in csv.reader(io.StringIO(text)):
            assert row == EXPECTED_HEADER.split(",") or row[2] != str(room_b)


def test_v_include_all_semantics():
    org = Org("incall")
    member_token = org.add_member("incall")
    day = _future_day(150)
    room = _create_room(org.admin_token, "IncAll Room")
    admin_booking = _book(org.admin_token, room, f"{day}T08:00:00Z", f"{day}T09:00:00Z")
    member_booking = _book(member_token, room, f"{day}T10:00:00Z", f"{day}T11:00:00Z")

    own_only = _export_text(org.admin_token, "?include_all=false")
    assert admin_booking["reference_code"] in own_only
    assert member_booking["reference_code"] not in own_only

    whole_org = _export_text(org.admin_token, "?include_all=true")
    assert admin_booking["reference_code"] in whole_org
    assert member_booking["reference_code"] in whole_org


def test_w_cancelled_rows_present_with_status():
    org = Org("cancelrows")
    day = _future_day(152)
    room = _create_room(org.admin_token, "Cancel Row Room")
    booking = _book(org.admin_token, room, f"{day}T09:00:00Z", f"{day}T10:00:00Z")
    client.post(f"/bookings/{booking['id']}/cancel", headers=_headers(org.admin_token))

    rows = list(csv.reader(io.StringIO(_export_text(org.admin_token, "?include_all=true"))))
    match = [r for r in rows[1:] if r and r[0] == str(booking["id"])]
    assert len(match) == 1, "cancelled bookings stay in the export"
    assert match[0][6] == "cancelled"


def test_x_csv_datetime_utc_designator():
    org = Org("csvutc")
    day = _future_day(154)
    room = _create_room(org.admin_token, "UTC CSV Room")
    booking = _book(org.admin_token, room, f"{day}T09:00:00Z", f"{day}T10:00:00Z")

    rows = list(csv.reader(io.StringIO(_export_text(org.admin_token))))
    row = [r for r in rows[1:] if r and r[0] == str(booking["id"])][0]
    for value in (row[4], row[5]):
        assert value.endswith("+00:00") or value.endswith("Z"), value


def test_y_empty_export():
    org = Org("emptycsv")
    text = _export_text(org.admin_token)
    lines = [line for line in text.splitlines() if line]
    assert lines == [EXPECTED_HEADER]


# ---------------------------------------------------------------------------
# Pagination limit parameter
# ---------------------------------------------------------------------------

def test_pagination_respects_limit_param():
    org = Org("pagelimit")
    day = _future_day(156)
    room = _create_room(org.admin_token, "Page Room")
    for hour in (8, 10, 12):
        _book(org.admin_token, room, f"{day}T{hour:02d}:00:00Z", f"{day}T{hour + 1:02d}:00:00Z")

    page1 = client.get("/bookings?page=1&limit=2", headers=_headers(org.admin_token)).json()
    page2 = client.get("/bookings?page=2&limit=2", headers=_headers(org.admin_token)).json()
    assert page1["total"] == 3
    assert len(page1["items"]) == 2, "limit param must cap page size"
    assert len(page2["items"]) == 1
    ids = [b["id"] for b in page1["items"] + page2["items"]]
    assert len(set(ids)) == 3


# ---------------------------------------------------------------------------
# Error contract
# ---------------------------------------------------------------------------

def _assert_app_error(response, status: int, code: str):
    assert response.status_code == status, response.text
    body = response.json()
    assert set(body.keys()) == {"detail", "code"}, body
    assert body["code"] == code
    assert isinstance(body["detail"], str)


def test_z_application_error_shapes():
    org = Org("errshape")
    member_token = org.add_member("errshape")
    day = _future_day(158)
    room = _create_room(org.admin_token, "Error Room")

    # USERNAME_TAKEN 409
    _assert_app_error(
        client.post(
            "/auth/register",
            json={"org_name": org.name, "username": org.admin, "password": "x"},
        ),
        409,
        "USERNAME_TAKEN",
    )
    # INVALID_CREDENTIALS 401
    _assert_app_error(
        client.post(
            "/auth/login",
            json={"org_name": org.name, "username": org.admin, "password": "bad"},
        ),
        401,
        "INVALID_CREDENTIALS",
    )
    # INVALID_BOOKING_WINDOW 400 (end before start)
    _assert_app_error(
        client.post(
            "/bookings",
            json={
                "room_id": room,
                "start_time": f"{day}T10:00:00Z",
                "end_time": f"{day}T09:00:00Z",
            },
            headers=_headers(org.admin_token),
        ),
        400,
        "INVALID_BOOKING_WINDOW",
    )
    # ROOM_NOT_FOUND 404
    _assert_app_error(
        client.get("/rooms/99999999/stats", headers=_headers(org.admin_token)),
        404,
        "ROOM_NOT_FOUND",
    )
    # BOOKING_NOT_FOUND 404
    _assert_app_error(
        client.get("/bookings/99999999", headers=_headers(org.admin_token)),
        404,
        "BOOKING_NOT_FOUND",
    )
    # FORBIDDEN 403 (member creating a room)
    _assert_app_error(
        client.post(
            "/rooms",
            json={"name": "Nope", "capacity": 2, "hourly_rate_cents": 100},
            headers=_headers(member_token),
        ),
        403,
        "FORBIDDEN",
    )
    # ROOM_CONFLICT 409
    _book(org.admin_token, room, f"{day}T10:00:00Z", f"{day}T11:00:00Z")
    _assert_app_error(
        client.post(
            "/bookings",
            json={
                "room_id": room,
                "start_time": f"{day}T10:00:00Z",
                "end_time": f"{day}T11:00:00Z",
            },
            headers=_headers(org.admin_token),
        ),
        409,
        "ROOM_CONFLICT",
    )
    # ALREADY_CANCELLED 409
    booking = _book(org.admin_token, room, f"{day}T12:00:00Z", f"{day}T13:00:00Z")
    assert (
        client.post(f"/bookings/{booking['id']}/cancel", headers=_headers(org.admin_token)).status_code
        == 200
    )
    _assert_app_error(
        client.post(f"/bookings/{booking['id']}/cancel", headers=_headers(org.admin_token)),
        409,
        "ALREADY_CANCELLED",
    )


def test_z_quota_exceeded_shape():
    org = Org("quota")
    member_token = org.add_member("quota")
    room = _create_room(org.admin_token, "Quota Room")
    base = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    starts = [base + timedelta(hours=offset) for offset in (3, 5, 7)]
    for start in starts:
        _book(
            member_token,
            room,
            start.strftime("%Y-%m-%dT%H:%M:%SZ"),
            (start + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
    fourth = base + timedelta(hours=9)
    _assert_app_error(
        client.post(
            "/bookings",
            json={
                "room_id": room,
                "start_time": fourth.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "end_time": (fourth + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
            headers=_headers(member_token),
        ),
        409,
        "QUOTA_EXCEEDED",
    )


def test_z_rate_limited_shape():
    org = Org("ratelimit")
    member_token = org.add_member("ratelimit")
    day = _future_day(160)
    # All booking requests count toward the limit, including invalid ones.
    payload = {
        "room_id": 1,
        "start_time": f"{day}T10:00:00Z",
        "end_time": f"{day}T10:00:00Z",  # invalid window: fast rejection, no side effects
    }
    last = None
    for _ in range(21):
        last = client.post("/bookings", json=payload, headers=_headers(member_token))
    _assert_app_error(last, 429, "RATE_LIMITED")


def test_z_malformed_datetime_not_500():
    org = Org("baddt")
    room = _create_room(org.admin_token, "BadDT Room")
    response = client.post(
        "/bookings",
        json={"room_id": room, "start_time": "not-a-date", "end_time": "nope"},
        headers=_headers(org.admin_token),
    )
    assert response.status_code in (400, 422), f"malformed datetime must not 500: {response.status_code}"
    if response.status_code == 400:
        assert response.json()["code"] == "INVALID_BOOKING_WINDOW"


def test_aa_framework_validation_422():
    org = Org("val422")
    # Missing required field.
    response = client.post("/auth/register", json={"org_name": "x"})
    assert response.status_code == 422
    assert "detail" in response.json()
    # Wrong data type.
    response = client.post(
        "/rooms",
        json={"name": "X", "capacity": "not-int", "hourly_rate_cents": 1},
        headers=_headers(org.admin_token),
    )
    assert response.status_code == 422
    # Invalid query parameter (page must be >= 1).
    response = client.get("/bookings?page=0", headers=_headers(org.admin_token))
    assert response.status_code == 422


# ---------------------------------------------------------------------------
# Model and schema constraints
# ---------------------------------------------------------------------------

def test_model_constraints_declared():
    from sqlalchemy import UniqueConstraint

    from app.models import Booking, Organization, User

    assert Organization.__table__.columns["name"].unique is True

    composite = [
        c for c in User.__table__.constraints
        if isinstance(c, UniqueConstraint) and {col.name for col in c.columns} == {"org_id", "username"}
    ]
    assert composite, "username uniqueness must be scoped to the organization"
    assert User.__table__.columns["username"].unique is not True, "username must not be globally unique"

    assert Booking.__table__.columns["reference_code"].unique is True
    assert Booking.__table__.columns["status"].default.arg == "confirmed"


# ---------------------------------------------------------------------------
# Concurrent registration (live server)
# ---------------------------------------------------------------------------

def _live_request(method: str, path: str, body: dict | None = None):
    headers = {"Content-Type": "application/json"}
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(f"{BASE_URL}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as error:
        raw = error.read()
        try:
            payload = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            payload = {"raw": raw.decode(errors="replace")}
        return error.code, payload


def test_ab_concurrent_duplicate_registration():
    org = f"rem-conc-dup-{_suffix()}"
    username = "race-user"
    workers = 6
    barrier = threading.Barrier(workers)

    def attempt():
        barrier.wait(timeout=FUTURE_TIMEOUT)
        return _live_request(
            "POST",
            "/auth/register",
            {"org_name": org, "username": username, "password": PASSWORD},
        )

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(attempt) for _ in range(workers)]
        results = [f.result(timeout=FUTURE_TIMEOUT) for f in as_completed(futures, timeout=FUTURE_TIMEOUT)]

    statuses = sorted(status for status, _ in results)
    assert statuses.count(201) == 1, f"exactly one success expected, got {statuses}"
    assert all(status in (201, 409) for status in statuses), f"no 5xx allowed: {statuses}"
    for status, payload in results:
        if status == 409:
            assert payload.get("code") == "USERNAME_TAKEN", payload


def test_ac_concurrent_new_org_creation():
    org = f"rem-conc-org-{_suffix()}"
    workers = 4
    barrier = threading.Barrier(workers)

    def attempt(index: int):
        barrier.wait(timeout=FUTURE_TIMEOUT)
        return _live_request(
            "POST",
            "/auth/register",
            {"org_name": org, "username": f"user-{index}", "password": PASSWORD},
        )

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(attempt, i) for i in range(workers)]
        results = [f.result(timeout=FUTURE_TIMEOUT) for f in as_completed(futures, timeout=FUTURE_TIMEOUT)]

    statuses = [status for status, _ in results]
    assert all(status == 201 for status in statuses), f"no failures expected: {results}"

    org_ids = {payload["org_id"] for _, payload in results}
    assert len(org_ids) == 1, f"duplicate organizations created: {org_ids}"

    roles = sorted(payload["role"] for _, payload in results)
    assert roles.count("admin") == 1, f"exactly one admin expected: {roles}"
    assert roles.count("member") == workers - 1


# ---------------------------------------------------------------------------
# Notification liveness (lock ordering)
# ---------------------------------------------------------------------------

_DEADLOCK_PROBE = """
import sys, threading
from app.services import notifications

barrier = threading.Barrier(2)

def created():
    barrier.wait()
    for _ in range(3):
        notifications.notify_created(None)

def cancelled():
    barrier.wait()
    for _ in range(3):
        notifications.notify_cancelled(None)

t1 = threading.Thread(target=created, daemon=True)
t2 = threading.Thread(target=cancelled, daemon=True)
t1.start(); t2.start()
t1.join(15); t2.join(15)
sys.exit(1 if (t1.is_alive() or t2.is_alive()) else 0)
"""


def test_notification_locks_do_not_deadlock():
    result = subprocess.run(
        [sys.executable, "-c", _DEADLOCK_PROBE],
        timeout=60,
        capture_output=True,
    )
    assert result.returncode == 0, "concurrent create/cancel notifications deadlocked"


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------

def test_health_contract():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
