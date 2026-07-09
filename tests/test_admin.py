"""Admin usage report + CSV export."""
from datetime import datetime, timedelta, timezone


def test_usage_report_includes_zero_booking_rooms(client, make_admin, future_iso):
    _o, _u, headers = make_admin
    a = client.post(
        "/rooms", json={"name": "A", "capacity": 1, "hourly_rate_cents": 1000}, headers=headers
    ).json()
    b = client.post(
        "/rooms", json={"name": "B", "capacity": 1, "hourly_rate_cents": 1000}, headers=headers
    ).json()
    # Book only room A
    client.post(
        "/bookings",
        json={"room_id": a["id"], "start_time": future_iso(2), "end_time": future_iso(3)},
        headers=headers,
    )

    frm = datetime.now(timezone.utc).date().isoformat()
    to = (datetime.now(timezone.utc) + timedelta(days=7)).date().isoformat()
    r = client.get("/admin/usage-report", params={"from": frm, "to": to}, headers=headers)
    assert r.status_code == 200
    room_ids = {row["room_id"] for row in r.json()["rooms"]}
    assert room_ids == {a["id"], b["id"]}
    # Room B has zero bookings + zero revenue
    rb = next(row for row in r.json()["rooms"] if row["room_id"] == b["id"])
    assert rb["confirmed_bookings"] == 0
    assert rb["revenue_cents"] == 0


def test_usage_report_reflects_new_booking_immediately(client, make_admin, future_iso):
    """§12 'must reflect the current state immediately' — invalidating on create."""
    _o, _u, headers = make_admin
    a = client.post(
        "/rooms", json={"name": "A", "capacity": 1, "hourly_rate_cents": 1000}, headers=headers
    ).json()
    frm = datetime.now(timezone.utc).date().isoformat()
    to = (datetime.now(timezone.utc) + timedelta(days=7)).date().isoformat()

    # Warm the cache
    r1 = client.get("/admin/usage-report", params={"from": frm, "to": to}, headers=headers)
    before = next(row for row in r1.json()["rooms"] if row["room_id"] == a["id"])
    # Create a booking
    client.post(
        "/bookings",
        json={"room_id": a["id"], "start_time": future_iso(2), "end_time": future_iso(3)},
        headers=headers,
    )
    r2 = client.get("/admin/usage-report", params={"from": frm, "to": to}, headers=headers)
    after = next(row for row in r2.json()["rooms"] if row["room_id"] == a["id"])
    assert after["confirmed_bookings"] == before["confirmed_bookings"] + 1


def test_export_csv_header_exact(client, make_admin):
    _o, _u, headers = make_admin
    r = client.get("/admin/export", headers=headers)
    assert r.status_code == 200
    line = r.text.splitlines()[0]
    assert (
        line
        == "id,reference_code,room_id,user_id,start_time,end_time,status,price_cents"
    )


def test_export_scoped_to_org(client, make_admin, future_iso):
    _o, _u, headers = make_admin
    rid = client.post(
        "/rooms", json={"name": "R", "capacity": 1, "hourly_rate_cents": 1000}, headers=headers
    ).json()["id"]
    client.post(
        "/bookings",
        json={"room_id": rid, "start_time": future_iso(3), "end_time": future_iso(4)},
        headers=headers,
    )

    # Other org creates a booking
    other = f"z-{__import__('time').time()}"
    client.post(
        "/auth/register",
        json={"org_name": other, "username": "x", "password": "pw12345"},
    )
    r = client.post(
        "/auth/login", json={"org_name": other, "username": "x", "password": "pw12345"}
    )
    other_h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    other_rid = client.post(
        "/rooms", json={"name": "O", "capacity": 1, "hourly_rate_cents": 1}, headers=other_h
    ).json()["id"]
    client.post(
        "/bookings",
        json={"room_id": other_rid, "start_time": future_iso(3), "end_time": future_iso(4)},
        headers=other_h,
    )

    # admin export (include_all=False by default) returns just admin's bookings
    r = client.get("/admin/export", headers=headers)
    rows = [l for l in r.text.splitlines() if l]
    # header + 1 booking
    assert len(rows) == 2


def test_admin_endpoints_member_forbidden(client, make_member):
    _o, _u, member_h = make_member
    r = client.get("/admin/usage-report", params={"from": "2026-01-01", "to": "2026-01-02"}, headers=member_h)
    assert r.status_code == 403
    r = client.get("/admin/export", headers=member_h)
    assert r.status_code == 403