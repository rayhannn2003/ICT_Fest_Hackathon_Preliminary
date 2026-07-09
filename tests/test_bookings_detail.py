"""GET /bookings/{id} schema + cross-org isolation."""


def test_get_booking_returns_start_time_unchanged(client, make_admin, future_iso):
    _o, _u, headers = make_admin
    rid = client.post(
        "/rooms", json={"name": "R", "capacity": 1, "hourly_rate_cents": 1000}, headers=headers
    ).json()["id"]
    b = client.post(
        "/bookings",
        json={"room_id": rid, "start_time": future_iso(3), "end_time": future_iso(5)},
        headers=headers,
    ).json()
    r = client.get(f"/bookings/{b['id']}", headers=headers)
    assert r.status_code == 200
    body = r.json()
    # start_time must match what we created, not be overwritten with created_at
    assert body["start_time"] == b["start_time"]
    assert body["created_at"] != b["start_time"] or b["start_time"].startswith(body["created_at"][:10]) is False


def test_get_booking_refunds_list_present_after_cancel(client, make_admin, future_iso):
    _o, _u, headers = make_admin
    rid = client.post(
        "/rooms", json={"name": "R", "capacity": 1, "hourly_rate_cents": 1000}, headers=headers
    ).json()["id"]
    b = client.post(
        "/bookings",
        json={"room_id": rid, "start_time": future_iso(50), "end_time": future_iso(52)},
        headers=headers,
    ).json()
    client.post(f"/bookings/{b['id']}/cancel", headers=headers)
    r = client.get(f"/bookings/{b['id']}", headers=headers)
    assert r.status_code == 200
    refunds = r.json()["refunds"]
    assert len(refunds) == 1
    assert refunds[0]["amount_cents"] >= 0


def test_member_cannot_see_another_members_booking(client, make_admin, make_member, future_iso):
    _o, _u, headers = make_admin
    rid = client.post(
        "/rooms", json={"name": "R", "capacity": 1, "hourly_rate_cents": 1000}, headers=headers
    ).json()["id"]
    # Member makes booking
    _org, _muser, member_h = make_member
    b = client.post(
        "/bookings",
        json={"room_id": rid, "start_time": future_iso(3), "end_time": future_iso(4)},
        headers=member_h,
    ).json()
    # Admin of same org can see it (admin can read any in-org)
    r = client.get(f"/bookings/{b['id']}", headers=headers)
    assert r.status_code == 200

    # Register a second member and try to read first member's booking
    client.post(
        "/auth/register",
        json={"org_name": _org, "username": "carol", "password": "pw12345"},
    )
    r = client.post(
        "/auth/login",
        json={"org_name": _org, "username": "carol", "password": "pw12345"},
    )
    carol_h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    r = client.get(f"/bookings/{b['id']}", headers=carol_h)
    assert r.status_code == 404
    assert r.json()["code"] == "BOOKING_NOT_FOUND"


def test_cross_org_booking_returns_404(client, make_admin, future_iso):
    _o, _u, headers = make_admin
    rid = client.post(
        "/rooms", json={"name": "R", "capacity": 1, "hourly_rate_cents": 1000}, headers=headers
    ).json()["id"]
    b = client.post(
        "/bookings",
        json={"room_id": rid, "start_time": future_iso(3), "end_time": future_iso(4)},
        headers=headers,
    ).json()

    other = f"z-{__import__('time').time()}"
    client.post(
        "/auth/register", json={"org_name": other, "username": "x", "password": "pw12345"}
    )
    r = client.post(
        "/auth/login", json={"org_name": other, "username": "x", "password": "pw12345"}
    )
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    r = client.get(f"/bookings/{b['id']}", headers=h)
    assert r.status_code == 404