"""Booking input validation per README §2 and §4."""
from datetime import datetime, timedelta, timezone


def _past_iso(seconds: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()


def test_past_start_rejected(client, make_admin, room):
    _o, _u, _ = make_admin
    rid, headers = room
    r = client.post(
        "/bookings",
        json={"room_id": rid, "start_time": _past_iso(60), "end_time": _past_iso(58)},
        headers=headers,
    )
    assert r.status_code == 400
    assert r.json()["code"] == "INVALID_BOOKING_WINDOW"


def test_past_start_no_grace_window(client, make_admin, room):
    """§2: 'no grace window' — start 10s in the past must be rejected."""
    _o, _u, _ = make_admin
    rid, headers = room
    # 10 seconds in the past
    start = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()
    end = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    r = client.post(
        "/bookings",
        json={"room_id": rid, "start_time": start, "end_time": end},
        headers=headers,
    )
    assert r.status_code == 400
    assert r.json()["code"] == "INVALID_BOOKING_WINDOW"


def test_end_before_start_rejected(client, make_admin, room, future_iso):
    _o, _u, _ = make_admin
    rid, headers = room
    r = client.post(
        "/bookings",
        json={"room_id": rid, "start_time": future_iso(5), "end_time": future_iso(4)},
        headers=headers,
    )
    assert r.status_code == 400
    assert r.json()["code"] == "INVALID_BOOKING_WINDOW"


def test_fractional_duration_rejected(client, make_admin, room, future_iso):
    _o, _u, _ = make_admin
    rid, headers = room
    r = client.post(
        "/bookings",
        json={"room_id": rid, "start_time": future_iso(5), "end_time": future_iso(6.5)},
        headers=headers,
    )
    assert r.status_code == 400
    assert r.json()["code"] == "INVALID_BOOKING_WINDOW"


def test_duration_over_8_rejected(client, make_admin, room, future_iso):
    _o, _u, _ = make_admin
    rid, headers = room
    r = client.post(
        "/bookings",
        json={"room_id": rid, "start_time": future_iso(5), "end_time": future_iso(14)},
        headers=headers,
    )
    assert r.status_code == 400
    assert r.json()["code"] == "INVALID_BOOKING_WINDOW"


def test_duration_zero_rejected(client, make_admin, room, future_iso):
    _o, _u, _ = make_admin
    rid, headers = room
    r = client.post(
        "/bookings",
        json={"room_id": rid, "start_time": future_iso(5), "end_time": future_iso(5)},
        headers=headers,
    )
    assert r.status_code == 400


def test_price_equals_rate_times_hours(client, make_admin, room, future_iso):
    _o, _u, _ = make_admin
    rid, headers = room
    r = client.post(
        "/bookings",
        json={"room_id": rid, "start_time": future_iso(3), "end_time": future_iso(6)},
        headers=headers,
    )
    assert r.status_code == 201
    assert r.json()["price_cents"] == 3000  # 1000 * 3h