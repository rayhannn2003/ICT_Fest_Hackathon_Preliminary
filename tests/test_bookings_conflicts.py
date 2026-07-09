"""Conflict detection per README §3."""


def test_overlap_returns_409(client, make_admin, room, future_iso):
    _o, _u, _ = make_admin
    rid, headers = room
    r1 = client.post(
        "/bookings",
        json={"room_id": rid, "start_time": future_iso(3), "end_time": future_iso(5)},
        headers=headers,
    )
    assert r1.status_code == 201
    r2 = client.post(
        "/bookings",
        json={"room_id": rid, "start_time": future_iso(4), "end_time": future_iso(6)},
        headers=headers,
    )
    assert r2.status_code == 409
    assert r2.json()["code"] == "ROOM_CONFLICT"


def test_back_to_back_allowed(client, make_admin, room, future_iso):
    """§3: 'Back-to-back bookings are allowed' — end == next.start is OK."""
    _o, _u, _ = make_admin
    rid, headers = room
    r1 = client.post(
        "/bookings",
        json={"room_id": rid, "start_time": future_iso(3), "end_time": future_iso(5)},
        headers=headers,
    )
    assert r1.status_code == 201
    r2 = client.post(
        "/bookings",
        json={"room_id": rid, "start_time": future_iso(5), "end_time": future_iso(7)},
        headers=headers,
    )
    assert r2.status_code == 201


def test_different_room_no_conflict(client, make_admin, future_iso):
    """Two rooms -> no conflict even with overlapping times."""
    _o, _u, headers = make_admin
    r1 = client.post(
        "/rooms", json={"name": "A", "capacity": 1, "hourly_rate_cents": 1000}, headers=headers
    ).json()
    r2 = client.post(
        "/rooms", json={"name": "B", "capacity": 1, "hourly_rate_cents": 1000}, headers=headers
    ).json()
    a = client.post(
        "/bookings",
        json={"room_id": r1["id"], "start_time": future_iso(3), "end_time": future_iso(5)},
        headers=headers,
    )
    assert a.status_code == 201
    b = client.post(
        "/bookings",
        json={"room_id": r2["id"], "start_time": future_iso(4), "end_time": future_iso(6)},
        headers=headers,
    )
    assert b.status_code == 201


def test_concurrent_overlap_only_one_wins(client, make_admin, room, future_iso):
    """§3 'hold under concurrent requests' — only one of N simultaneous overlapping bookings succeeds."""
    import threading
    _o, _u, _ = make_admin
    rid, headers = room
    results: list[int] = []
    lock = threading.Lock()

    def go():
        r = client.post(
            "/bookings",
            json={"room_id": rid, "start_time": future_iso(10), "end_time": future_iso(12)},
            headers=headers,
        )
        with lock:
            results.append(r.status_code)

    threads = [threading.Thread(target=go) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results.count(201) == 1
    assert results.count(409) == 7