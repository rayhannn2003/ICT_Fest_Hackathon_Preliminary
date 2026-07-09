"""Rate-limit on POST /bookings per README §5 (20 / 60s per user)."""


def _setup_room(client, make_admin):
    _org, _user, headers = make_admin
    r = client.post(
        "/rooms", json={"name": "R", "capacity": 1, "hourly_rate_cents": 100}, headers=headers
    )
    return r.json()["id"], headers


def test_rate_limit_blocks_after_20(client, make_admin, future_iso):
    rid, headers = _setup_room(client, make_admin)
    codes: list[int] = []
    for i in range(21):
        r = client.post(
            "/bookings",
            json={
                "room_id": rid,
                "start_time": future_iso(1 + i),
                "end_time": future_iso(2 + i),
            },
            headers=headers,
        )
        codes.append(r.status_code)

    assert codes[:20].count(201) == 20, f"expected 20 successes, got {codes[:20]}"
    assert codes[20] == 429, f"expected 429 on 21st, got {codes[20]}"


def test_rate_limit_per_user(client, make_admin, future_iso):
    """Admin burns through the limit; member should be unaffected."""
    admin_rid, admin_h = _setup_room(client, make_admin)
    for i in range(21):
        client.post(
            "/bookings",
            json={
                "room_id": admin_rid,
                "start_time": future_iso(1 + i),
                "end_time": future_iso(2 + i),
            },
            headers=admin_h,
        )

    # Member: set up their own room via admin, then book
    _org, _user, headers = make_admin
    m_rid = client.post(
        "/rooms", json={"name": "M", "capacity": 1, "hourly_rate_cents": 100}, headers=headers
    ).json()["id"]

    # Member registration
    from datetime import datetime
    member = f"m-{datetime.now().timestamp()}"
    r = client.post(
        "/auth/register",
        json={"org_name": _org, "username": member, "password": "pw12345"},
    )
    assert r.status_code == 201
    r = client.post(
        "/auth/login",
        json={"org_name": _org, "username": member, "password": "pw12345"},
    )
    member_h = {"Authorization": f"Bearer {r.json()['access_token']}"}

    r = client.post(
        "/bookings",
        json={
            "room_id": m_rid,
            "start_time": future_iso(40),
            "end_time": future_iso(41),
        },
        headers=member_h,
    )
    assert r.status_code != 429, "member's bucket should be independent"