"""Cancellation + refund per README §6."""


def _create(client, headers, rid, start_hours, end_hours, future_iso):
    return client.post(
        "/bookings",
        json={
            "room_id": rid,
            "start_time": future_iso(start_hours),
            "end_time": future_iso(end_hours),
        },
        headers=headers,
    ).json()


def test_refund_100_when_notice_over_48h(client, make_admin, future_iso):
    _o, _u, headers = make_admin
    rid = client.post(
        "/rooms", json={"name": "R", "capacity": 1, "hourly_rate_cents": 1000}, headers=headers
    ).json()["id"]
    b = _create(client, headers, rid, 60, 61, future_iso)
    r = client.post(f"/bookings/{b['id']}/cancel", headers=headers)
    assert r.status_code == 200
    assert r.json()["refund_percent"] == 100
    assert r.json()["refund_amount_cents"] == 1000


def test_refund_50_when_notice_between_24_and_48h(client, make_admin, future_iso):
    _o, _u, headers = make_admin
    rid = client.post(
        "/rooms", json={"name": "R", "capacity": 1, "hourly_rate_cents": 1000}, headers=headers
    ).json()["id"]
    b = _create(client, headers, rid, 30, 31, future_iso)
    r = client.post(f"/bookings/{b['id']}/cancel", headers=headers)
    assert r.status_code == 200
    assert r.json()["refund_percent"] == 50
    assert r.json()["refund_amount_cents"] == 500


def test_refund_zero_when_notice_under_24h(client, make_admin, future_iso):
    _o, _u, headers = make_admin
    rid = client.post(
        "/rooms", json={"name": "R", "capacity": 1, "hourly_rate_cents": 1000}, headers=headers
    ).json()["id"]
    b = _create(client, headers, rid, 2, 3, future_iso)
    r = client.post(f"/bookings/{b['id']}/cancel", headers=headers)
    assert r.status_code == 200
    assert r.json()["refund_percent"] == 0
    assert r.json()["refund_amount_cents"] == 0


def test_cancel_already_cancelled_returns_409(client, make_admin, future_iso):
    _o, _u, headers = make_admin
    rid = client.post(
        "/rooms", json={"name": "R", "capacity": 1, "hourly_rate_cents": 1000}, headers=headers
    ).json()["id"]
    b = _create(client, headers, rid, 60, 61, future_iso)
    client.post(f"/bookings/{b['id']}/cancel", headers=headers)
    r = client.post(f"/bookings/{b['id']}/cancel", headers=headers)
    assert r.status_code == 409
    assert r.json()["code"] == "ALREADY_CANCELLED"


def test_cancel_other_members_booking_returns_404(client, make_admin, make_member, future_iso):
    _o, _u, headers = make_admin
    rid = client.post(
        "/rooms", json={"name": "R", "capacity": 1, "hourly_rate_cents": 1000}, headers=headers
    ).json()["id"]
    # Bob (member) makes booking
    _org, _muser, member_h = make_member
    b = client.post(
        "/bookings",
        json={"room_id": rid, "start_time": future_iso(3), "end_time": future_iso(4)},
        headers=member_h,
    ).json()
    # Carol (another member) tries to cancel
    client.post(
        "/auth/register",
        json={"org_name": _org, "username": "carol", "password": "pw12345"},
    )
    r = client.post(
        "/auth/login",
        json={"org_name": _org, "username": "carol", "password": "pw12345"},
    )
    carol_h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    r = client.post(f"/bookings/{b['id']}/cancel", headers=carol_h)
    assert r.status_code == 404


def test_refund_amount_matches_refund_log(client, make_admin, future_iso):
    """§6: refund_amount_cents in cancel response == amount in RefundLog."""
    _o, _u, headers = make_admin
    rid = client.post(
        "/rooms", json={"name": "R", "capacity": 1, "hourly_rate_cents": 1234}, headers=headers
    ).json()["id"]
    b = _create(client, headers, rid, 30, 33, future_iso)  # 50% tier
    r = client.post(f"/bookings/{b['id']}/cancel", headers=headers).json()
    detail = client.get(f"/bookings/{b['id']}", headers=headers).json()
    assert r["refund_amount_cents"] == detail["refunds"][0]["amount_cents"]