"""Concurrent booking + cancel + reference uniqueness checks."""
import threading


def test_reference_codes_unique_under_concurrent_creation(client, make_admin, future_iso):
    _o, _u, headers = make_admin
    a = client.post(
        "/rooms", json={"name": "A", "capacity": 1, "hourly_rate_cents": 1000}, headers=headers
    ).json()
    b = client.post(
        "/rooms", json={"name": "B", "capacity": 1, "hourly_rate_cents": 1000}, headers=headers
    ).json()

    codes: list[str] = []
    lock = threading.Lock()

    def go(rid, h):
        r = client.post(
            "/bookings",
            json={"room_id": rid, "start_time": future_iso(20), "end_time": future_iso(21)},
            headers=h,
        )
        if r.status_code == 201:
            with lock:
                codes.append(r.json()["reference_code"])

    threads = []
    for i in range(10):
        h = headers
        rid = a["id"] if i % 2 == 0 else b["id"]
        threads.append(threading.Thread(target=go, args=(rid, h)))
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    # All codes must be unique
    assert len(codes) == len(set(codes)), f"duplicate codes: {codes}"


def test_concurrent_cancel_only_succeeds_once(client, make_admin, future_iso):
    _o, _u, headers = make_admin
    rid = client.post(
        "/rooms", json={"name": "R", "capacity": 1, "hourly_rate_cents": 1000}, headers=headers
    ).json()["id"]
    b = client.post(
        "/bookings",
        json={"room_id": rid, "start_time": future_iso(60), "end_time": future_iso(61)},
        headers=headers,
    ).json()

    results: list[int] = []
    lock = threading.Lock()

    def go():
        r = client.post(f"/bookings/{b['id']}/cancel", headers=headers)
        with lock:
            results.append(r.status_code)

    threads = [threading.Thread(target=go) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    # Exactly one success, the rest are 409 ALREADY_CANCELLED
    assert results.count(200) == 1
    assert results.count(409) == 7