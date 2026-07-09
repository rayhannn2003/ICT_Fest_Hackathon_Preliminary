"""Regression tests for multi-tenancy, booking visibility, and role enforcement."""
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _unique_suffix() -> str:
    return str(datetime.now(timezone.utc).timestamp()).replace(".", "")


def _future_date(days_ahead: int = 90) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days_ahead)).strftime("%Y-%m-%d")


def _register(org: str, username: str, password: str = "pass123") -> None:
    response = client.post(
        "/auth/register",
        json={"org_name": org, "username": username, "password": password},
    )
    assert response.status_code == 201


def _login(org: str, username: str, password: str = "pass123") -> str:
    response = client.post(
        "/auth/login",
        json={"org_name": org, "username": username, "password": password},
    )
    assert response.status_code == 200
    return response.json()["access_token"]


def _headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _create_room(token: str, name: str) -> int:
    response = client.post(
        "/rooms",
        json={"name": name, "capacity": 8, "hourly_rate_cents": 1000},
        headers=_headers(token),
    )
    assert response.status_code == 201
    return response.json()["id"]


def _create_booking(token: str, room_id: int, date: str, hour: int = 10) -> int:
    start = f"{date}T{hour:02d}:00:00Z"
    end = f"{date}T{hour + 2:02d}:00:00Z"
    response = client.post(
        "/bookings",
        json={"room_id": room_id, "start_time": start, "end_time": end},
        headers=_headers(token),
    )
    assert response.status_code == 201
    return response.json()["id"]


def _error_code(response) -> str:
    return response.json().get("code", "")


class OrgFixture:
    def __init__(self, label: str):
        suffix = _unique_suffix()
        self.org = f"mt-{label}-{suffix}"
        self.admin = f"admin-{label}-{suffix}"
        self.member1 = f"member1-{label}-{suffix}"
        self.member2 = f"member2-{label}-{suffix}"
        self.date = _future_date(90 + hash(label) % 30)

        _register(self.org, self.admin)
        self.admin_token = _login(self.org, self.admin)
        self.room_id = _create_room(self.admin_token, f"Room {label}")

        _register(self.org, self.member1)
        _register(self.org, self.member2)
        self.member1_token = _login(self.org, self.member1)
        self.member2_token = _login(self.org, self.member2)

        self.booking_member1 = _create_booking(
            self.member1_token, self.room_id, self.date, hour=10
        )
        self.booking_member2 = _create_booking(
            self.member2_token, self.room_id, self.date, hour=14
        )


def _setup_two_orgs() -> tuple[OrgFixture, OrgFixture]:
    return OrgFixture("A"), OrgFixture("B")


def test_room_listing_isolation():
    org_a, org_b = _setup_two_orgs()

    for token in (org_a.admin_token, org_a.member1_token):
        response = client.get("/rooms", headers=_headers(token))
        assert response.status_code == 200
        room_ids = {room["id"] for room in response.json()}
        assert org_a.room_id in room_ids
        assert org_b.room_id not in room_ids

    for token in (org_b.admin_token, org_b.member1_token):
        response = client.get("/rooms", headers=_headers(token))
        room_ids = {room["id"] for room in response.json()}
        assert org_b.room_id in room_ids
        assert org_a.room_id not in room_ids


def test_cross_org_room_availability_returns_404():
    org_a, org_b = _setup_two_orgs()
    for token in (org_a.admin_token, org_a.member1_token):
        response = client.get(
            f"/rooms/{org_b.room_id}/availability?date={org_b.date}",
            headers=_headers(token),
        )
        assert response.status_code == 404
        assert _error_code(response) == "ROOM_NOT_FOUND"


def test_cross_org_room_stats_returns_404():
    org_a, org_b = _setup_two_orgs()
    for token in (org_a.admin_token, org_a.member1_token):
        response = client.get(
            f"/rooms/{org_b.room_id}/stats",
            headers=_headers(token),
        )
        assert response.status_code == 404
        assert _error_code(response) == "ROOM_NOT_FOUND"


def test_cross_org_booking_creation_returns_404():
    org_a, org_b = _setup_two_orgs()
    response = client.post(
        "/bookings",
        json={
            "room_id": org_b.room_id,
            "start_time": f"{org_a.date}T18:00:00Z",
            "end_time": f"{org_a.date}T20:00:00Z",
        },
        headers=_headers(org_a.member1_token),
    )
    assert response.status_code == 404
    assert _error_code(response) == "ROOM_NOT_FOUND"


def test_cross_org_booking_detail_returns_404():
    org_a, org_b = _setup_two_orgs()
    for token in (org_a.admin_token, org_a.member1_token):
        response = client.get(
            f"/bookings/{org_b.booking_member1}",
            headers=_headers(token),
        )
        assert response.status_code == 404
        assert _error_code(response) == "BOOKING_NOT_FOUND"


def test_cross_org_booking_cancel_returns_404_and_booking_stays_confirmed():
    org_a, org_b = _setup_two_orgs()
    for token in (org_a.admin_token, org_a.member1_token):
        response = client.post(
            f"/bookings/{org_b.booking_member1}/cancel",
            headers=_headers(token),
        )
        assert response.status_code == 404
        assert _error_code(response) == "BOOKING_NOT_FOUND"

    detail = client.get(
        f"/bookings/{org_b.booking_member1}",
        headers=_headers(org_b.admin_token),
    )
    assert detail.status_code == 200
    assert detail.json()["status"] == "confirmed"


def test_member_cannot_read_another_members_booking():
    org_a, _ = _setup_two_orgs()
    response = client.get(
        f"/bookings/{org_a.booking_member2}",
        headers=_headers(org_a.member1_token),
    )
    assert response.status_code == 404
    assert _error_code(response) == "BOOKING_NOT_FOUND"


def test_member_cannot_cancel_another_members_booking():
    org_a, _ = _setup_two_orgs()
    response = client.post(
        f"/bookings/{org_a.booking_member2}/cancel",
        headers=_headers(org_a.member1_token),
    )
    assert response.status_code == 404
    assert _error_code(response) == "BOOKING_NOT_FOUND"

    detail = client.get(
        f"/bookings/{org_a.booking_member2}",
        headers=_headers(org_a.admin_token),
    )
    assert detail.status_code == 200
    assert detail.json()["status"] == "confirmed"


def test_admin_can_read_same_org_member_bookings():
    org_a, _ = _setup_two_orgs()
    for booking_id in (org_a.booking_member1, org_a.booking_member2):
        response = client.get(
            f"/bookings/{booking_id}",
            headers=_headers(org_a.admin_token),
        )
        assert response.status_code == 200


def test_admin_can_cancel_same_org_member_booking():
    org_a, _ = _setup_two_orgs()
    booking_id = _create_booking(org_a.member1_token, org_a.room_id, org_a.date, hour=18)
    response = client.post(
        f"/bookings/{booking_id}/cancel",
        headers=_headers(org_a.admin_token),
    )
    assert response.status_code == 200
    assert response.json()["status"] == "cancelled"


def test_member_booking_list_contains_only_own_bookings():
    org_a, org_b = _setup_two_orgs()

    response = client.get("/bookings", headers=_headers(org_a.member1_token))
    assert response.status_code == 200
    body = response.json()
    item_ids = {item["id"] for item in body["items"]}
    assert org_a.booking_member1 in item_ids
    assert org_a.booking_member2 not in item_ids
    assert org_b.booking_member1 not in item_ids
    assert body["total"] == len(item_ids)

    response = client.get("/bookings", headers=_headers(org_a.member2_token))
    body = response.json()
    item_ids = {item["id"] for item in body["items"]}
    assert org_a.booking_member2 in item_ids
    assert org_a.booking_member1 not in item_ids
    assert body["total"] == len(item_ids)


def test_member_cannot_create_room():
    org_a, _ = _setup_two_orgs()
    response = client.post(
        "/rooms",
        json={"name": "Blocked", "capacity": 4, "hourly_rate_cents": 1000},
        headers=_headers(org_a.member1_token),
    )
    assert response.status_code == 403
    assert _error_code(response) == "FORBIDDEN"


def test_member_cannot_access_usage_report():
    org_a, _ = _setup_two_orgs()
    response = client.get(
        f"/admin/usage-report?from={org_a.date}&to={org_a.date}",
        headers=_headers(org_a.member1_token),
    )
    assert response.status_code == 403
    assert _error_code(response) == "FORBIDDEN"


def test_member_cannot_access_export():
    org_a, _ = _setup_two_orgs()
    response = client.get("/admin/export", headers=_headers(org_a.member1_token))
    assert response.status_code == 403
    assert _error_code(response) == "FORBIDDEN"


def test_usage_report_includes_only_caller_organization():
    org_a, org_b = _setup_two_orgs()
    response = client.get(
        f"/admin/usage-report?from={org_a.date}&to={org_a.date}",
        headers=_headers(org_a.admin_token),
    )
    assert response.status_code == 200
    room_ids = {row["room_id"] for row in response.json()["rooms"]}
    assert org_a.room_id in room_ids
    assert org_b.room_id not in room_ids


def test_export_does_not_leak_cross_org_rows():
    org_a, org_b = _setup_two_orgs()

    response = client.get(
        "/admin/export?include_all=true",
        headers=_headers(org_a.admin_token),
    )
    assert response.status_code == 200
    lines = response.text.strip().splitlines()
    assert lines[0] == "id,reference_code,room_id,user_id,start_time,end_time,status,price_cents"
    for line in lines[1:]:
        assert f",{org_b.room_id}," not in line

    response = client.get(
        f"/admin/export?room_id={org_a.room_id}&include_all=true",
        headers=_headers(org_a.admin_token),
    )
    assert response.status_code == 200
    for line in response.text.strip().splitlines()[1:]:
        assert f",{org_b.room_id}," not in line

    response = client.get(
        f"/admin/export?room_id={org_b.room_id}&include_all=true",
        headers=_headers(org_a.admin_token),
    )
    assert response.status_code == 404
    assert _error_code(response) == "ROOM_NOT_FOUND"
