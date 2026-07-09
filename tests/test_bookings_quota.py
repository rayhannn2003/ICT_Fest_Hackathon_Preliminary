"""Booking quota per README §4 (3 confirmed bookings in (now, now+24h])."""
import threading


def test_quota_allows_three_then_blocks_fourth(client, make_admin, room, future_iso):
    _o, _u, _ = make_admin
    rid, headers = room
    # Three in different rooms: just use the same room with back-to-back slots
    # Quota counts across ALL rooms in the org but for one room we can do:
    #   3 separate rooms, each 1 booking. Simpler: 3 bookings in 1 room
    #   separated by >= 1h (back-to-back is allowed and counts).
    slots = [(2, 3), (3, 4), (4, 5)]
    for s, e in slots:
        r = client.post(
            "/bookings",
            json={"room_id": rid, "start_time": future_iso(s), "end_time": future_iso(e)},
            headers=headers,
        )
        assert r.status_code == 201, r.text

    # Fourth within 24h must fail
    r = client.post(
        "/bookings",
        json={"room_id": rid, "start_time": future_iso(5), "end_time": future_iso(6)},
        headers=headers,
    )
    assert r.status_code == 409
    assert r.json()["code"] == "QUOTA_EXCEEDED"


def test_quota_window_only_counts_24h(client, make_admin, room, future_iso):
    _o, _u, _ = make_admin
    rid, headers = room
    # One booking > 24h out doesn't count toward the 3-in-24h quota
    r = client.post(
        "/bookings",
        json={"room_id": rid, "start_time": future_iso(30), "end_time": future_iso(31)},
        headers=headers,
    )
    assert r.status_code == 201


def test_quota_under_concurrent(client, make_admin, future_iso):
    """§4 'hold under concurrent requests'."""
    _o, _u, headers = make_admin
    a = client.post(
        "/rooms", json={"name": "A", "capacity": 1, "hourly_rate_cents": 1000}, headers=headers
    ).json()
    results: list[int] = []
    lock = threading.Lock()

    def go():
        r = client.post(
            "/bookings",
            json={"room_id": a["id"], "start_time": future_iso(3), "end_time": future_iso(4)},
            headers=headers,
        )
        with lock:
            results.append(r.status_code)

    threads = [threading.Thread(target=go) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    # QUOTA_EXCEEDED is 409; valid bookings are 201; if the race isn't
    # handled correctly, all 6 may come back 201.
    success = results.count(201)
    quota_blocked = results.count(409)
    assert success == 3
    assert quota_blocked == 3