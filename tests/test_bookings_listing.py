"""Booking list pagination + ordering per README §11."""


def test_list_bookings_pagination_and_ordering(client, make_admin, future_iso):
    _o, _u, headers = make_admin
    r = client.post(
        "/rooms", json={"name": "R", "capacity": 1, "hourly_rate_cents": 100}, headers=headers
    )
    rid = r.json()["id"]

    # Create 5 bookings across non-overlapping 1h slots
    ids = []
    for i in range(5):
        r = client.post(
            "/bookings",
            json={
                "room_id": rid,
                "start_time": future_iso(1 + i),
                "end_time": future_iso(2 + i),
            },
            headers=headers,
        )
        assert r.status_code == 201
        ids.append(r.json()["id"])

    # Page 1, limit 2 -> earliest 2 bookings (ascending by start_time)
    r = client.get("/bookings", params={"page": 1, "limit": 2}, headers=headers)
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 5
    assert body["limit"] == 2
    items = body["items"]
    assert len(items) == 2
    # ascending by start_time
    starts = [i["start_time"] for i in items]
    assert starts == sorted(starts)

    # Page 2, limit 2 -> next 2 bookings
    r2 = client.get("/bookings", params={"page": 2, "limit": 2}, headers=headers)
    items2 = r2.json()["items"]
    page_ids = {i["id"] for i in items} | {i["id"] for i in items2}
    # No overlap between page 1 and page 2
    assert not ({i["id"] for i in items} & {i["id"] for i in items2})

    # Page 3 -> last 1 booking
    r3 = client.get("/bookings", params={"page": 3, "limit": 2}, headers=headers)
    assert len(r3.json()["items"]) == 1