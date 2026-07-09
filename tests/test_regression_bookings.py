"""Regression tests for confirmed booking-list, detail, and availability bugs."""
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _unique_suffix() -> str:
    return str(datetime.now(timezone.utc).timestamp()).replace(".", "")


def _register_org_admin(org: str, admin: str, password: str = "pass123") -> dict:
    reg = client.post(
        "/auth/register",
        json={"org_name": org, "username": admin, "password": password},
    )
    assert reg.status_code == 201
    return reg.json()


def _login(org: str, username: str, password: str = "pass123") -> str:
    login = client.post(
        "/auth/login",
        json={"org_name": org, "username": username, "password": password},
    )
    assert login.status_code == 200
    return login.json()["access_token"]


def _register_member(org: str, member: str, password: str = "pass123") -> dict:
    reg = client.post(
        "/auth/register",
        json={"org_name": org, "username": member, "password": password},
    )
    assert reg.status_code == 201
    assert reg.json()["role"] == "member"
    return reg.json()


def _create_room(headers: dict, name: str = "Regression Room") -> int:
    room = client.post(
        "/rooms",
        json={"name": name, "capacity": 8, "hourly_rate_cents": 1000},
        headers=headers,
    )
    assert room.status_code == 201
    return room.json()["id"]


def test_list_bookings_page_one_returns_items_in_ascending_order():
    suffix = _unique_suffix()
    org = f"reg-pagination-{suffix}"
    admin = f"admin-{suffix}"
    member = f"member-{suffix}"

    _register_org_admin(org, admin)
    admin_token = _login(org, admin)
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    room_id = _create_room(admin_headers)

    _register_member(org, member)
    member_token = _login(org, member)
    member_headers = {"Authorization": f"Bearer {member_token}"}

    later = client.post(
        "/bookings",
        json={
            "room_id": room_id,
            "start_time": "2026-08-10T14:00:00Z",
            "end_time": "2026-08-10T16:00:00Z",
        },
        headers=member_headers,
    )
    assert later.status_code == 201
    later_id = later.json()["id"]

    earlier = client.post(
        "/bookings",
        json={
            "room_id": room_id,
            "start_time": "2026-08-10T10:00:00Z",
            "end_time": "2026-08-10T12:00:00Z",
        },
        headers=member_headers,
    )
    assert earlier.status_code == 201
    earlier_id = earlier.json()["id"]

    listing = client.get("/bookings?page=1&limit=10", headers=member_headers)
    assert listing.status_code == 200
    body = listing.json()
    assert body["total"] >= 2
    assert body["items"], "page 1 must include the caller's bookings"
    item_ids = [item["id"] for item in body["items"]]
    assert earlier_id in item_ids
    assert later_id in item_ids

    start_times = [item["start_time"] for item in body["items"]]
    assert start_times == sorted(start_times)
    ids_for_same_start = [
        item["id"]
        for item in body["items"]
        if item["start_time"] == body["items"][0]["start_time"]
    ]
    assert ids_for_same_start == sorted(ids_for_same_start)


def test_get_booking_detail_uses_booking_start_time_not_created_at():
    suffix = _unique_suffix()
    org = f"reg-detail-{suffix}"
    admin = f"admin-{suffix}"
    member = f"member-{suffix}"
    booking_start = "2026-08-12T10:00:00Z"
    booking_end = "2026-08-12T12:00:00Z"

    _register_org_admin(org, admin)
    admin_token = _login(org, admin)
    room_id = _create_room({"Authorization": f"Bearer {admin_token}"})

    _register_member(org, member)
    member_token = _login(org, member)
    member_headers = {"Authorization": f"Bearer {member_token}"}

    created = client.post(
        "/bookings",
        json={
            "room_id": room_id,
            "start_time": booking_start,
            "end_time": booking_end,
        },
        headers=member_headers,
    )
    assert created.status_code == 201
    created_body = created.json()
    booking_id = created_body["id"]

    detail = client.get(f"/bookings/{booking_id}", headers=member_headers)
    assert detail.status_code == 200
    body = detail.json()

    assert body["start_time"].startswith("2026-08-12T10:00:00")
    assert body["end_time"].startswith("2026-08-12T12:00:00")
    assert body["created_at"]
    assert body["start_time"] != body["created_at"]


def test_availability_cache_invalidated_after_cancellation():
    suffix = _unique_suffix()
    org = f"reg-availability-{suffix}"
    admin = f"admin-{suffix}"
    member = f"member-{suffix}"
    booking_date = "2026-08-15"

    _register_org_admin(org, admin)
    admin_token = _login(org, admin)
    room_id = _create_room({"Authorization": f"Bearer {admin_token}"})

    _register_member(org, member)
    member_token = _login(org, member)
    member_headers = {"Authorization": f"Bearer {member_token}"}

    created = client.post(
        "/bookings",
        json={
            "room_id": room_id,
            "start_time": f"{booking_date}T10:00:00Z",
            "end_time": f"{booking_date}T12:00:00Z",
        },
        headers=member_headers,
    )
    assert created.status_code == 201
    booking_id = created.json()["id"]

    before = client.get(
        f"/rooms/{room_id}/availability?date={booking_date}",
        headers=member_headers,
    )
    assert before.status_code == 200
    assert before.json()["busy"], "confirmed booking must appear before cancellation"

    cancelled = client.post(
        f"/bookings/{booking_id}/cancel",
        headers=member_headers,
    )
    assert cancelled.status_code == 200

    after = client.get(
        f"/rooms/{room_id}/availability?date={booking_date}",
        headers=member_headers,
    )
    assert after.status_code == 200
    assert after.json()["busy"] == []
