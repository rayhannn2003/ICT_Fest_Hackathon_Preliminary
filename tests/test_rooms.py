"""Room listing, admin-only creation, availability, stats."""
from datetime import datetime, timedelta, timezone


def _iso(dt):
    return dt.replace(microsecond=0).isoformat()


def test_list_rooms_is_org_scoped(client, make_admin, make_member):
    # Admin creates a room in their org
    _o, _u, admin_h = make_admin
    client.post(
        "/rooms",
        json={"name": "Admin Room", "capacity": 4, "hourly_rate_cents": 1000},
        headers=admin_h,
    )
    # Other org creates their own room
    other_org = f"other-{datetime.now().timestamp()}"
    client.post(
        "/auth/register",
        json={"org_name": other_org, "username": "x", "password": "pw12345"},
    )
    r = client.post(
        "/auth/login",
        json={"org_name": other_org, "username": "x", "password": "pw12345"},
    )
    other_h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    client.post(
        "/rooms",
        json={"name": "Other Room", "capacity": 2, "hourly_rate_cents": 500},
        headers=other_h,
    )

    # Admin should see only their room
    r = client.get("/rooms", headers=admin_h)
    assert r.status_code == 200
    names = {x["name"] for x in r.json()}
    assert names == {"Admin Room"}


def test_create_room_member_forbidden(client, make_member):
    _o, _u, member_h = make_member
    r = client.post(
        "/rooms",
        json={"name": "X", "capacity": 1, "hourly_rate_cents": 1},
        headers=member_h,
    )
    assert r.status_code == 403
    assert r.json()["code"] == "FORBIDDEN"


def test_availability_returns_sorted_busy(client, make_admin, future_iso):
    _o, _u, headers = make_admin
    room = client.post(
        "/rooms",
        json={"name": "R", "capacity": 1, "hourly_rate_cents": 1000},
        headers=headers,
    ).json()
    rid = room["id"]

    # Two bookings, intentionally inserted out of order
    client.post(
        "/bookings",
        json={"room_id": rid, "start_time": future_iso(5), "end_time": future_iso(6)},
        headers=headers,
    )
    client.post(
        "/bookings",
        json={"room_id": rid, "start_time": future_iso(2), "end_time": future_iso(3)},
        headers=headers,
    )

    # Use the date the second booking falls on
    target_day = (datetime.now(timezone.utc) + timedelta(hours=2)).date()
    r = client.get(
        f"/rooms/{rid}/availability",
        params={"date": target_day.isoformat()},
        headers=headers,
    )
    assert r.status_code == 200
    busy = r.json()["busy"]
    starts = [b["start_time"] for b in busy]
    assert starts == sorted(starts), f"availability not sorted: {starts}"


def test_stats_reflect_create_and_cancel(client, make_admin, future_iso):
    _o, _u, headers = make_admin
    room = client.post(
        "/rooms",
        json={"name": "R", "capacity": 1, "hourly_rate_cents": 1500},
        headers=headers,
    ).json()
    rid = room["id"]

    r = client.get(f"/rooms/{rid}/stats", headers=headers)
    assert r.json()["total_confirmed_bookings"] == 0
    assert r.json()["total_revenue_cents"] == 0

    b = client.post(
        "/bookings",
        json={"room_id": rid, "start_time": future_iso(2), "end_time": future_iso(4)},
        headers=headers,
    ).json()
    r = client.get(f"/rooms/{rid}/stats", headers=headers)
    assert r.json()["total_confirmed_bookings"] == 1
    assert r.json()["total_revenue_cents"] == 3000  # 1500 * 2 hours

    # Cancel and confirm stats drop
    client.post(f"/bookings/{b['id']}/cancel", headers=headers)
    r = client.get(f"/rooms/{rid}/stats", headers=headers)
    assert r.json()["total_confirmed_bookings"] == 0
    assert r.json()["total_revenue_cents"] == 0


def test_stats_room_in_other_org_returns_404(client, make_admin, make_member):
    _o, _u, admin_h = make_admin
    room = client.post(
        "/rooms",
        json={"name": "R", "capacity": 1, "hourly_rate_cents": 1000},
        headers=admin_h,
    ).json()

    # Member belongs to same org so this won't 404; create a *different* org:
    other = f"z-{datetime.now().timestamp()}"
    client.post(
        "/auth/register",
        json={"org_name": other, "username": "x", "password": "pw12345"},
    )
    r = client.post(
        "/auth/login",
        json={"org_name": other, "username": "x", "password": "pw12345"},
    )
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    r = client.get(f"/rooms/{room['id']}/stats", headers=h)
    assert r.status_code == 404
    assert r.json()["code"] == "ROOM_NOT_FOUND"