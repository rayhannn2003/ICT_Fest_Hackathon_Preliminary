"""Regression tests for datetime normalization, booking windows, and refunds."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _unique_suffix() -> str:
    return str(datetime.now(timezone.utc).timestamp()).replace(".", "")


def _future_utc_date(days_ahead: int = 60) -> str:
    dt = datetime.now(timezone.utc) + timedelta(days=days_ahead)
    return dt.strftime("%Y-%m-%d")


def _setup_member_with_room(suffix: str) -> tuple[dict, int]:
    org = f"dt-refund-{suffix}"
    admin = f"admin-{suffix}"
    member = f"member-{suffix}"
    password = "pass123"

    client.post(
        "/auth/register",
        json={"org_name": org, "username": admin, "password": password},
    )
    admin_login = client.post(
        "/auth/login",
        json={"org_name": org, "username": admin, "password": password},
    )
    admin_headers = {"Authorization": f"Bearer {admin_login.json()['access_token']}"}
    room_id = client.post(
        "/rooms",
        json={"name": "DT Room", "capacity": 6, "hourly_rate_cents": 1000},
        headers=admin_headers,
    ).json()["id"]

    client.post(
        "/auth/register",
        json={"org_name": org, "username": member, "password": password},
    )
    member_login = client.post(
        "/auth/login",
        json={"org_name": org, "username": member, "password": password},
    )
    member_headers = {"Authorization": f"Bearer {member_login.json()['access_token']}"}
    return member_headers, room_id


def _booking_error(response) -> str:
    return response.json().get("code", "")


def test_offset_input_converts_to_utc():
    suffix = _unique_suffix()
    headers, room_id = _setup_member_with_room(suffix)
    date = _future_utc_date()

    created = client.post(
        "/bookings",
        json={
            "room_id": room_id,
            "start_time": f"{date}T16:00:00+06:00",
            "end_time": f"{date}T18:00:00+06:00",
        },
        headers=headers,
    )
    assert created.status_code == 201
    body = created.json()
    assert body["start_time"].startswith(f"{date}T10:00:00")
    assert body["end_time"].startswith(f"{date}T12:00:00")
    assert body["price_cents"] == 2000

    detail = client.get(f"/bookings/{body['id']}", headers=headers)
    assert detail.status_code == 200
    detail_body = detail.json()
    assert detail_body["start_time"] == body["start_time"]
    assert detail_body["end_time"] == body["end_time"]


def test_equivalent_timezone_bookings_conflict():
    suffix = _unique_suffix()
    headers, room_id = _setup_member_with_room(suffix)
    date = _future_utc_date(61)

    first = client.post(
        "/bookings",
        json={
            "room_id": room_id,
            "start_time": f"{date}T10:00:00Z",
            "end_time": f"{date}T12:00:00Z",
        },
        headers=headers,
    )
    assert first.status_code == 201

    second = client.post(
        "/bookings",
        json={
            "room_id": room_id,
            "start_time": f"{date}T16:00:00+06:00",
            "end_time": f"{date}T18:00:00+06:00",
        },
        headers=headers,
    )
    assert second.status_code == 409
    assert _booking_error(second) == "ROOM_CONFLICT"


def test_naive_input_treated_as_utc():
    suffix = _unique_suffix()
    headers, room_id = _setup_member_with_room(suffix)
    date = _future_utc_date(62)

    created = client.post(
        "/bookings",
        json={
            "room_id": room_id,
            "start_time": f"{date}T10:00:00",
            "end_time": f"{date}T12:00:00",
        },
        headers=headers,
    )
    assert created.status_code == 201
    body = created.json()
    assert body["start_time"].startswith(f"{date}T10:00:00")
    assert body["end_time"].startswith(f"{date}T12:00:00")
    assert "+00:00" in body["start_time"] or body["start_time"].endswith("Z")


def test_end_equals_start_rejected():
    suffix = _unique_suffix()
    headers, room_id = _setup_member_with_room(suffix)
    date = _future_utc_date(63)
    start = f"{date}T10:00:00Z"

    response = client.post(
        "/bookings",
        json={"room_id": room_id, "start_time": start, "end_time": start},
        headers=headers,
    )
    assert response.status_code == 400
    assert _booking_error(response) == "INVALID_BOOKING_WINDOW"


def test_end_before_start_rejected():
    suffix = _unique_suffix()
    headers, room_id = _setup_member_with_room(suffix)
    date = _future_utc_date(64)

    response = client.post(
        "/bookings",
        json={
            "room_id": room_id,
            "start_time": f"{date}T12:00:00Z",
            "end_time": f"{date}T10:00:00Z",
        },
        headers=headers,
    )
    assert response.status_code == 400
    assert _booking_error(response) == "INVALID_BOOKING_WINDOW"


def test_past_start_rejected():
    suffix = _unique_suffix()
    headers, room_id = _setup_member_with_room(suffix)

    response = client.post(
        "/bookings",
        json={
            "room_id": room_id,
            "start_time": "2020-01-01T10:00:00Z",
            "end_time": "2020-01-01T12:00:00Z",
        },
        headers=headers,
    )
    assert response.status_code == 400
    assert _booking_error(response) == "INVALID_BOOKING_WINDOW"


@pytest.mark.parametrize(
    "start_offset,end_offset",
    [
        (0, 30),
        (0, 90),
        (0, 61),
        (0, 450),
    ],
)
def test_fractional_hour_durations_rejected(start_offset, end_offset):
    suffix = _unique_suffix()
    headers, room_id = _setup_member_with_room(suffix)
    date = _future_utc_date(65)
    base = datetime.fromisoformat(f"{date}T10:00:00+00:00")
    start = base.isoformat().replace("+00:00", "Z")
    end = (base + timedelta(minutes=end_offset)).isoformat().replace("+00:00", "Z")

    response = client.post(
        "/bookings",
        json={"room_id": room_id, "start_time": start, "end_time": end},
        headers=headers,
    )
    assert response.status_code == 400
    assert _booking_error(response) == "INVALID_BOOKING_WINDOW"


def test_one_hour_booking_accepted():
    suffix = _unique_suffix()
    headers, room_id = _setup_member_with_room(suffix)
    date = _future_utc_date(66)

    response = client.post(
        "/bookings",
        json={
            "room_id": room_id,
            "start_time": f"{date}T10:00:00Z",
            "end_time": f"{date}T11:00:00Z",
        },
        headers=headers,
    )
    assert response.status_code == 201
    assert response.json()["price_cents"] == 1000


def test_eight_hour_booking_accepted():
    suffix = _unique_suffix()
    headers, room_id = _setup_member_with_room(suffix)
    date = _future_utc_date(67)

    response = client.post(
        "/bookings",
        json={
            "room_id": room_id,
            "start_time": f"{date}T10:00:00Z",
            "end_time": f"{date}T18:00:00Z",
        },
        headers=headers,
    )
    assert response.status_code == 201
    assert response.json()["price_cents"] == 8000


def test_less_than_one_hour_rejected():
    suffix = _unique_suffix()
    headers, room_id = _setup_member_with_room(suffix)
    date = _future_utc_date(68)
    base = datetime.fromisoformat(f"{date}T10:00:00+00:00")

    response = client.post(
        "/bookings",
        json={
            "room_id": room_id,
            "start_time": base.isoformat().replace("+00:00", "Z"),
            "end_time": (base + timedelta(minutes=30)).isoformat().replace("+00:00", "Z"),
        },
        headers=headers,
    )
    assert response.status_code == 400
    assert _booking_error(response) == "INVALID_BOOKING_WINDOW"


def test_more_than_eight_hours_rejected():
    suffix = _unique_suffix()
    headers, room_id = _setup_member_with_room(suffix)
    date = _future_utc_date(69)

    response = client.post(
        "/bookings",
        json={
            "room_id": room_id,
            "start_time": f"{date}T10:00:00Z",
            "end_time": f"{date}T19:00:00Z",
        },
        headers=headers,
    )
    assert response.status_code == 400
    assert _booking_error(response) == "INVALID_BOOKING_WINDOW"


def test_refund_percent_exactly_48_hours():
    from app.services.refunds import refund_percent_for_notice

    notice = timedelta(hours=48)
    assert refund_percent_for_notice(notice) == 100


def test_refund_percent_just_below_48_hours():
    from app.services.refunds import refund_percent_for_notice

    notice = timedelta(hours=48) - timedelta(seconds=1)
    assert refund_percent_for_notice(notice) == 50


def test_refund_percent_exactly_24_hours():
    from app.services.refunds import refund_percent_for_notice

    notice = timedelta(hours=24)
    assert refund_percent_for_notice(notice) == 50


def test_refund_percent_just_below_24_hours():
    from app.services.refunds import refund_percent_for_notice

    notice = timedelta(hours=24) - timedelta(seconds=1)
    assert refund_percent_for_notice(notice) == 0


def test_refund_half_cent_rounding():
    from app.services.refunds import refund_amount_cents

    assert refund_amount_cents(101, 50) == 51
    assert refund_amount_cents(100, 50) == 50
    assert refund_amount_cents(1, 50) == 1


def test_cancel_response_matches_refund_log():
    suffix = _unique_suffix()
    headers, room_id = _setup_member_with_room(suffix)
    date = _future_utc_date(70)

    created = client.post(
        "/bookings",
        json={
            "room_id": room_id,
            "start_time": f"{date}T10:00:00Z",
            "end_time": f"{date}T12:00:00Z",
        },
        headers=headers,
    )
    assert created.status_code == 201
    booking_id = created.json()["id"]

    cancelled = client.post(f"/bookings/{booking_id}/cancel", headers=headers)
    assert cancelled.status_code == 200
    cancel_body = cancelled.json()

    detail = client.get(f"/bookings/{booking_id}", headers=headers)
    assert detail.status_code == 200
    refunds = detail.json()["refunds"]
    assert len(refunds) == 1
    assert refunds[0]["amount_cents"] == cancel_body["refund_amount_cents"]
    assert refunds[0]["status"] == "processed"
    assert refunds[0]["processed_at"]
