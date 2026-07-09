"""Regression tests for concurrency, atomicity, and liveness."""
import json
import os
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

import pytest

BASE_URL = os.environ.get("COWORK_TEST_BASE_URL", "http://127.0.0.1:8000")
REQUEST_TIMEOUT = 30
FUTURE_TIMEOUT = 90
PASSWORD = "pass123"


def _unique_suffix() -> str:
    return str(datetime.now(timezone.utc).timestamp()).replace(".", "")


def _future_date(days_ahead: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days_ahead)).strftime("%Y-%m-%d")


def api_request(method: str, path: str, body: dict | None = None, token: str | None = None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        f"{BASE_URL}{path}",
        data=data,
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            raw = response.read()
            payload = json.loads(raw) if raw else {}
            return response.status, payload
    except urllib.error.HTTPError as error:
        raw = error.read()
        payload = json.loads(raw) if raw else {}
        return error.code, payload


def _register(org: str, username: str) -> None:
    status, _ = api_request(
        "POST",
        "/auth/register",
        {"org_name": org, "username": username, "password": PASSWORD},
    )
    assert status == 201


def _login(org: str, username: str) -> str:
    status, payload = api_request(
        "POST",
        "/auth/login",
        {"org_name": org, "username": username, "password": PASSWORD},
    )
    assert status == 200
    return payload["access_token"]


def _create_room(admin_token: str, name: str = "Concurrency Room") -> int:
    status, payload = api_request(
        "POST",
        "/rooms",
        {"name": name, "capacity": 8, "hourly_rate_cents": 1000},
        admin_token,
    )
    assert status == 201
    return payload["id"]


def _booking_payload_from_dt(room_id: int, start_dt: datetime, duration_hours: int = 1) -> dict:
    end_dt = start_dt + timedelta(hours=duration_hours)
    return {
        "room_id": room_id,
        "start_time": start_dt.isoformat().replace("+00:00", "Z"),
        "end_time": end_dt.isoformat().replace("+00:00", "Z"),
    }


def _quota_start(hours_from_now: int) -> datetime:
    return (datetime.now(timezone.utc) + timedelta(hours=hours_from_now)).replace(
        minute=0, second=0, microsecond=0
    )


def _booking_payload(room_id: int, date: str, start_hour: int, duration_hours: int = 1) -> dict:
    start = f"{date}T{start_hour:02d}:00:00Z"
    end_hour = start_hour + duration_hours
    end = f"{date}T{end_hour:02d}:00:00Z"
    return {"room_id": room_id, "start_time": start, "end_time": end}


def _create_booking(token: str, room_id: int, date: str, start_hour: int, duration_hours: int = 1):
    status, payload = api_request(
        "POST",
        "/bookings",
        _booking_payload(room_id, date, start_hour, duration_hours),
        token,
    )
    return status, payload


def _setup_member_org(label: str) -> dict:
    suffix = _unique_suffix()
    org = f"conc-{label}-{suffix}"
    admin = f"admin-{suffix}"
    member = f"member-{suffix}"
    _register(org, admin)
    admin_token = _login(org, admin)
    room_id = _create_room(admin_token, f"Room {label}")
    _register(org, member)
    member_token = _login(org, member)
    return {
        "org": org,
        "admin_token": admin_token,
        "member_token": member_token,
        "room_id": room_id,
        "date_near": _future_date(30),
        "date_far": _future_date(40),
    }


def _barrier_submit(executor, fn, count: int, *, start_barrier: threading.Barrier):
    futures = []
    for _ in range(count):
        futures.append(executor.submit(fn, start_barrier))
    return futures


def _collect(futures):
    results = []
    for future in as_completed(futures, timeout=FUTURE_TIMEOUT):
        results.append(future.result(timeout=FUTURE_TIMEOUT))
    return results


def _health_ok() -> None:
    status, payload = api_request("GET", "/health")
    assert status == 200
    assert payload == {"status": "ok"}


def test_concurrent_identical_room_bookings():
    ctx = _setup_member_org("conflict")
    date = ctx["date_near"]
    payload = _booking_payload(ctx["room_id"], date, 10)

    def attempt(barrier: threading.Barrier):
        barrier.wait(timeout=FUTURE_TIMEOUT)
        return api_request("POST", "/bookings", payload, ctx["member_token"])

    with ThreadPoolExecutor(max_workers=5) as executor:
        barrier = threading.Barrier(5)
        results = _collect(_barrier_submit(executor, attempt, 5, start_barrier=barrier))

    statuses = [status for status, _ in results]
    codes = [body.get("code") for _, body in results]
    assert statuses.count(201) == 1
    assert statuses.count(409) == 4
    assert all(code == "ROOM_CONFLICT" for status, code in zip(statuses, codes) if status == 409)

    status, listing = api_request("GET", "/bookings?page=1&limit=10", token=ctx["member_token"])
    assert status == 200
    matching = [
        item
        for item in listing["items"]
        if item["room_id"] == ctx["room_id"] and item["start_time"].startswith(f"{date}T10:00:00")
    ]
    assert len(matching) == 1
    _health_ok()


def test_back_to_back_bookings_allowed():
    ctx = _setup_member_org("backtoback")
    date = ctx["date_near"]
    first = _create_booking(ctx["member_token"], ctx["room_id"], date, 10)
    second = _create_booking(ctx["member_token"], ctx["room_id"], date, 11)
    assert first[0] == 201
    assert second[0] == 201
    _health_ok()


def test_concurrent_quota_enforcement():
    ctx = _setup_member_org("quota")
    starts = [_quota_start(2), _quota_start(4), _quota_start(6), _quota_start(8)]

    def attempt(barrier: threading.Barrier, start_dt: datetime):
        barrier.wait(timeout=FUTURE_TIMEOUT)
        return api_request(
            "POST",
            "/bookings",
            _booking_payload_from_dt(ctx["room_id"], start_dt),
            ctx["member_token"],
        )

    with ThreadPoolExecutor(max_workers=4) as executor:
        barrier = threading.Barrier(4)
        futures = [executor.submit(attempt, barrier, start_dt) for start_dt in starts]
        results = _collect(futures)

    statuses = [status for status, _ in results]
    assert statuses.count(201) == 3
    assert statuses.count(409) == 1
    quota_codes = [body.get("code") for status, body in results if status == 409]
    assert quota_codes == ["QUOTA_EXCEEDED"]
    _health_ok()


def test_booking_outside_quota_window_succeeds():
    ctx = _setup_member_org("quota-outside")
    date_near = ctx["date_near"]
    for hour in (10, 12, 14):
        status, _ = _create_booking(ctx["member_token"], ctx["room_id"], date_near, hour)
        assert status == 201
    status, _ = _create_booking(ctx["member_token"], ctx["room_id"], ctx["date_far"], 10)
    assert status == 201
    _health_ok()


def test_concurrent_rate_limiting():
    ctx = _setup_member_org("ratelimit")
    date = ctx["date_far"]

    def attempt(barrier: threading.Barrier, hour: int):
        barrier.wait(timeout=FUTURE_TIMEOUT)
        return api_request(
            "POST",
            "/bookings",
            _booking_payload(ctx["room_id"], date, hour + 1),
            ctx["member_token"],
        )

    with ThreadPoolExecutor(max_workers=21) as executor:
        barrier = threading.Barrier(21)
        futures = [executor.submit(attempt, barrier, hour) for hour in range(21)]
        results = _collect(futures)

    statuses = [status for status, _ in results]
    rate_limited = [body for status, body in results if status == 429]
    assert statuses.count(429) == 1
    assert rate_limited[0]["code"] == "RATE_LIMITED"
    assert statuses.count(429) + sum(1 for s in statuses if s != 429) == 21

    other_suffix = _unique_suffix()
    other = f"other-{other_suffix}"
    _register(ctx["org"], other)
    other_token = _login(ctx["org"], other)
    status, _ = _create_booking(other_token, ctx["room_id"], date, 22)
    assert status == 201
    _health_ok()


def test_failed_booking_attempts_count_toward_rate_limit():
    ctx = _setup_member_org("ratelimit-fail")
    missing_room_id = 9_999_999

    def fail_attempt(barrier: threading.Barrier):
        barrier.wait(timeout=FUTURE_TIMEOUT)
        return api_request(
            "POST",
            "/bookings",
            {
                "room_id": missing_room_id,
                "start_time": f"{ctx['date_far']}T10:00:00Z",
                "end_time": f"{ctx['date_far']}T11:00:00Z",
            },
            ctx["member_token"],
        )

    with ThreadPoolExecutor(max_workers=20) as executor:
        barrier = threading.Barrier(20)
        results = _collect(_barrier_submit(executor, fail_attempt, 20, start_barrier=barrier))

    assert all(status == 404 for status, _ in results)
    status, body = api_request(
        "POST",
        "/bookings",
        {
            "room_id": missing_room_id,
            "start_time": f"{ctx['date_far']}T11:00:00Z",
            "end_time": f"{ctx['date_far']}T12:00:00Z",
        },
        ctx["member_token"],
    )
    assert status == 429
    assert body["code"] == "RATE_LIMITED"
    _health_ok()


def test_rate_limiter_expires_old_timestamps(monkeypatch):
    from app.services import ratelimit

    fake_now = {"value": 1_000_000.0}
    monkeypatch.setattr(ratelimit.time, "time", lambda: fake_now["value"])
    ratelimit._buckets.clear()

    for _ in range(20):
        ratelimit.record_and_check(999001)

    fake_now["value"] += 61
    ratelimit.record_and_check(999001)
    assert len(ratelimit._buckets[999001]) == 1
    _health_ok()


def test_concurrent_reference_code_uniqueness():
    suffix = _unique_suffix()
    org = f"conc-ref-{suffix}"
    admin = f"admin-{suffix}"
    _register(org, admin)
    admin_token = _login(org, admin)
    room_id = _create_room(admin_token, "Ref Room")
    date = _future_date(50)

    members = []
    for index in range(10):
        username = f"member-{suffix}-{index}"
        _register(org, username)
        members.append(_login(org, username))

    def attempt(barrier: threading.Barrier, token: str, hour: int):
        barrier.wait(timeout=FUTURE_TIMEOUT)
        return api_request(
            "POST",
            "/bookings",
            _booking_payload(room_id, date, hour),
            token,
        )

    with ThreadPoolExecutor(max_workers=10) as executor:
        barrier = threading.Barrier(10)
        futures = [
            executor.submit(attempt, barrier, token, 1 + index)
            for index, token in enumerate(members)
        ]
        results = _collect(futures)

    successes = [payload for status, payload in results if status == 201]
    assert len(successes) == 10
    codes = [payload["reference_code"] for payload in successes]
    assert len(codes) == len(set(codes))
    _health_ok()


def test_concurrent_cancellation():
    ctx = _setup_member_org("cancel")
    status, booking = _create_booking(ctx["member_token"], ctx["room_id"], ctx["date_far"], 10)
    assert status == 201
    booking_id = booking["id"]

    def attempt(barrier: threading.Barrier):
        barrier.wait(timeout=FUTURE_TIMEOUT)
        return api_request("POST", f"/bookings/{booking_id}/cancel", token=ctx["member_token"])

    with ThreadPoolExecutor(max_workers=5) as executor:
        barrier = threading.Barrier(5)
        results = _collect(_barrier_submit(executor, attempt, 5, start_barrier=barrier))

    statuses = [status for status, _ in results]
    assert statuses.count(200) == 1
    assert statuses.count(409) == 4
    assert all(body.get("code") == "ALREADY_CANCELLED" for status, body in results if status == 409)

    status, detail = api_request("GET", f"/bookings/{booking_id}", token=ctx["member_token"])
    assert status == 200
    assert detail["status"] == "cancelled"
    assert len(detail["refunds"]) == 1
    success = next(payload for status, payload in results if status == 200)
    assert success["refund_amount_cents"] == detail["refunds"][0]["amount_cents"]
    _health_ok()


def test_stats_after_concurrent_booking_burst():
    suffix = _unique_suffix()
    org = f"conc-stats-{suffix}"
    admin = f"admin-{suffix}"
    _register(org, admin)
    admin_token = _login(org, admin)
    room_id = _create_room(admin_token, "Stats Room")
    date = _future_date(55)

    tokens = []
    for index in range(5):
        username = f"member-{suffix}-{index}"
        _register(org, username)
        tokens.append(_login(org, username))

    def attempt(barrier: threading.Barrier, token: str, hour: int):
        barrier.wait(timeout=FUTURE_TIMEOUT)
        status, payload = api_request(
            "POST",
            "/bookings",
            _booking_payload(room_id, date, hour),
            token,
        )
        return token, status, payload

    with ThreadPoolExecutor(max_workers=5) as executor:
        barrier = threading.Barrier(5)
        futures = [executor.submit(attempt, barrier, token, 10 + index) for index, token in enumerate(tokens)]
        results = _collect(futures)

    successes = [(token, payload) for token, status, payload in results if status == 201]
    assert len(successes) == 5

    status, stats_body = api_request("GET", f"/rooms/{room_id}/stats", token=admin_token)
    assert status == 200
    assert stats_body["total_confirmed_bookings"] == 5
    assert stats_body["total_revenue_cents"] == 5 * 1000

    owner_token, booking = successes[0]
    cancel_id = booking["id"]
    status, _ = api_request("POST", f"/bookings/{cancel_id}/cancel", token=owner_token)
    assert status == 200

    status, stats_body = api_request("GET", f"/rooms/{room_id}/stats", token=admin_token)
    assert status == 200
    assert stats_body["total_confirmed_bookings"] == 4
    assert stats_body["total_revenue_cents"] == 4 * 1000
    _health_ok()
