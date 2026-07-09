# CoWork API — Bug Report

Generated against the unmodified `rifti` branch.
Baseline: `pytest --no-header -q --tb=line` → **18 failed, 30 passed** (Python 3.11-slim, `python -m pytest`).

Legend per entry:
- **Rule** — section of the README the test enforces.
- **Failing test** — pytest node-id with the captured assertion.
- **Where** — suspected file / line (to confirm by reading the file before fixing).
- **Direction** — short hint for the fix (not a patch — the production code is untouched in this phase).

---

## 1. Auth — `app/routers/auth.py`, `app/auth.py`

### 1.1 Duplicate username is not rejected (USERNAME_TAKEN 409)
- **Rule**: §1 registration must return `409 USERNAME_TAKEN` when the username already exists in the org.
- **Failing test**: `tests/test_auth.py::test_register_duplicate_username_is_409` — `assert 201 == 409`.
- **Where**: `POST /auth/register` in `app/routers/auth.py`. Looks like a missing `IntegrityError` handler (or no uniqueness check at all) — a second `POST` for the same `(org, username)` returned 201.
- **Direction**: Wrap the insert in `try / except IntegrityError` and return `409 USERNAME_TAKEN` (or query first and short-circuit).

### 1.2 Logout does not invalidate the access token
- **Rule**: §8 "Logout invalidates the access token so it cannot be reused."
- **Failing test**: `tests/test_auth.py::test_logout_invalidates_access_token` — after `POST /auth/logout`, `GET /rooms` with the same bearer returned `200` instead of `401`.
- **Where**: `app/auth.py` — `_revoked_tokens` set. The dependency that checks revocation appears to be looking up the wrong claim (suspected `payload["sub"]` instead of `payload["jti"]`), so the lookup never matches.
- **Direction**: In the FastAPI dependency used by protected routes, compute `key = payload["jti"]` and return 401 when `key in _revoked_tokens`. `POST /auth/logout` should add the `jti` of the *current* access token to the set.

### 1.3 Refresh token is not single-use
- **Rule**: §8 "Refresh tokens are single-use; reusing one must fail."
- **Failing test**: `tests/test_auth.py::test_refresh_single_use` — replaying the same refresh token still returned 200 with a fresh pair.
- **Where**: `POST /auth/refresh` in `app/routers/auth.py` — it issues a new pair but never marks the presented `jti` as consumed.
- **Direction**: Persist a `RefreshToken` row keyed by `jti` (status `active` / `used`) or use a process set `_refresh_consumed`. On every refresh, mark the old one `used` and reject any further presentation of that `jti` with 401.

---

## 2. Room + Admin — `app/routers/admin.py`, `app/cache.py`

### 2.1 Usage-report cache not invalidated on new bookings
- **Rule**: §12 "the report must reflect the current state immediately after a booking is created or cancelled."
- **Failing test**: `tests/test_admin.py::test_usage_report_reflects_new_booking_immediately` — `assert 0 == (0 + 1)`. After warming the report and creating a new booking, the row's `confirmed_bookings` did not increase.
- **Where**: `app/routers/admin.py` and `app/cache.py`. The `_report_cache` is only cleared on cancel (or not at all); creating a booking leaves the stale entry in place.
- **Direction**: In the booking create path, after `commit`, invalidate the per-org report cache (e.g. `_report_cache.pop(org_id, None)`), mirroring the existing cancel path.

---

## 3. Bookings — `app/routers/bookings.py`

### 3.1 Booking conflict predicate is wrong at the boundary
- **Rule**: §3 "Back-to-back bookings are allowed" — a booking that ends at `T` must not conflict with one that starts at `T`.
- **Failing test**: `tests/test_bookings_conflicts.py::test_back_to_back_allowed` — `assert 409 == 201`. Creating `(10:00, 11:00)` then `(11:00, 12:00)` returned 409 `ROOM_CONFLICT`.
- **Where**: `app/routers/bookings.py` around the overlap check. Predicate currently uses `<=` on both ends, e.g. `existing.start < new_end and new_start < existing.end` is the correct form (or `>` for both strict bounds).
- **Direction**: Replace `<=` with `<` in both comparisons, or use the standard half-open interval overlap test.

### 3.2 Concurrent overlap is not serialized
- **Rule**: §3 "must hold under concurrent requests" — only one of N simultaneous overlapping bookings may succeed.
- **Failing test**: `tests/test_bookings_conflicts.py::test_concurrent_overlap_only_one_wins` — `assert 8 == 1` (all 8 threaded `POST` succeeded; expected 1×201 + 7×409).
- **Where**: `app/routers/bookings.py` create path, plus the `Booking` table. There is no row lock / `with_for_update` and no in-process serialization around the conflict check.
- **Direction**: Take a SQLite transaction-level lock (e.g. `BEGIN IMMEDIATE` or `with_for_update()` on the `Room` row) before the conflict count; or wrap the create in an in-process `threading.Lock` keyed by `room_id`.

### 3.3 `start_time` is overwritten with `created_at`
- **Rule**: §3 "GET /bookings/{id} returns the booking with its `start_time` field set to the original requested start."
- **Failing test**: `tests/test_bookings_detail.py::test_get_booking_returns_start_time_unchanged` — `body["start_time"]` is the timestamp of `created_at`, not the user-supplied start. Captured diff:
  ```
  - 2026-07-09T17:00:00+00:00
  + 2026-07-09T14:38:37.123770+00:00
  ```
- **Where**: `app/routers/bookings.py` (~line 166). The detail response is mutating the dict and overwriting `start_time` with `iso_utc(booking.created_at)`.
- **Direction**: Remove the assignment. `start_time` should come straight from `booking.start_time`.

### 3.4 A member can read another member's booking in the same org
- **Rule**: §3 booking detail — "Only the owning user (or an admin in the same org) can see a booking; otherwise 404."
- **Failing test**: `tests/test_bookings_detail.py::test_member_cannot_see_another_members_booking` — second member gets `200` instead of `404 BOOKING_NOT_FOUND`.
- **Where**: `GET /bookings/{id}` in `app/routers/bookings.py`. Visibility check is missing the "owner or admin" predicate.
- **Direction**: After fetching the booking, return 404 unless `current_user.role == "admin"` or `current_user.id == booking.user_id`.

### 3.5 Listing bookings is not actually paginated / ordered
- **Rule**: §11 — `GET /bookings` returns `total`, `page`, `limit`, `items`, ordered ascending by `start_time`; page 1 returns the earliest bookings.
- **Failing test**: `tests/test_bookings_listing.py::test_list_bookings_pagination_and_ordering` — `assert 409 == 201` while building the dataset, and subsequent page assertions cannot hold. The pagination+ordering shape is also not honored.
- **Where**: `GET /bookings` in `app/routers/bookings.py` (~lines 137–139).
- **Direction**: Read `page`/`limit` from query params (default `page=1`, `limit=20`, hard cap e.g. 100). Apply `.order_by(Booking.start_time.asc(), Booking.id.asc())`, then `.offset((page-1) * limit).limit(limit)`. Return `total` via a separate `count()` query.

### 3.6 3-in-24h quota is not enforced sequentially
- **Rule**: §4 "A user may have at most 3 confirmed bookings whose start lies in `(now, now+24h]`."
- **Failing test**:
  - `tests/test_bookings_quota.py::test_quota_allows_three_then_blocks_fourth` — `assert 409 == 201`. The 4th booking was created (4 back-to-back 1h slots all returned 201), but only 3 should fit.
  - `tests/test_bookings_quota.py::test_quota_under_concurrent` — `assert 6 == 3` (all 6 threaded `POST` succeeded; expected 3×201 + 3×409 `QUOTA_EXCEEDED`).
- **Where**: `app/routers/bookings.py` create path. The quota check does not happen *inside* the same transaction as the insert (or it happens after the count without a row lock), so reads+inserts race.
- **Direction**: Move the quota count + insert into a single transaction with a per-user serialization point (e.g. `with_for_update()` on the user row, or a `threading.Lock` keyed by `user_id`). Reject with 409 `QUOTA_EXCEEDED` before insert.

### 3.7 Rate-limit window does not hold under load
- **Rule**: §5 "At most 20 successful POSTs in any 60-second window, per user."
- **Failing test**: `tests/test_bookings_ratelimit.py::test_rate_limit_blocks_after_20` — captured 21 sequential responses: `[201, 409, 201, 409, 201, 409, 409, ...]` (only 3×201, then the rest alternate 409). The test created 21 sequential 1h non-overlapping slots; the 21st was expected to be `429` (rate limit) but appears to be a `409` (`ROOM_CONFLICT` from the cache/availability path). 21st is "expected 429, got 409" → the rate-limiter isn't even on the hot path, or the requests aren't independent enough to trigger it.
- **Where**: `app/services/ratelimit.py` and the booking create path. The bucket is read, slept, then appended — the append happens *after* the request, so over-counting and the "20 cap" are not enforced.
- **Direction**: Append the timestamp first, then trim entries older than the window *before* the length check; reject with 429 when length > 20.

### 3.8 Past / fractional / zero / reversed durations accepted
- **Rule**: §2 "Bookings must be for a future time slot of 1–8 hours, integer hour boundaries."
- **Failing tests** (all `assert 201 == 400` — server accepted what the spec forbids):
  - `tests/test_bookings_validation.py::test_end_before_start_rejected` — `end_time < start_time` accepted.
  - `tests/test_bookings_validation.py::test_fractional_duration_rejected` — duration `1.5h` accepted.
  - `tests/test_bookings_validation.py::test_duration_zero_rejected` — `start_time == end_time` accepted.
- **Where**: `app/routers/bookings.py` ~`create_booking`. The validation step is missing the order check, the integer-hour check, and the zero check. Likely only the past-start check runs.
- **Direction**: Reject (400 `INVALID_BOOKING_WINDOW`) when `start >= end`, when `(end - start) % 1h != 0`, when `(end - start) == 0`, and when duration `> 8h` or `< 1h`.

> Note: `test_past_start_no_grace_window` and `test_past_start_rejected` *pass*, so the "no grace" rule (the suspected bug #4 in the plan) is in fact enforced. Not a real bug — leave that plan item closed.

---

## 4. Cancellation + Refunds — `app/routers/bookings.py`, `app/services/refunds.py`

### 4.1 Notice < 24h returns 50% instead of 0%
- **Rule**: §6 — refund tiers are 100% (>48h), 50% (24–48h), **0%** (<24h).
- **Failing test**: `tests/test_cancel.py::test_refund_zero_when_notice_under_24h` — `assert 50 == 0`.
- **Where**: `app/routers/bookings.py` `cancel_booking`. The tier map has an `else` (or `< 24`) branch that returns `50` instead of `0`. Likely a copy-paste from the 24–48h branch.
- **Direction**: In the tier ladder, set `refund_percent = 0` for `notice < timedelta(hours=24)`.

> `test_refund_100_when_notice_over_48h` and `test_refund_50_when_notice_between_24_and_48h` pass — the 100% and 50% branches are correct. The bug is only in the third branch.

### 4.2 Concurrent cancellations: all 8 succeed
- **Rule**: §6 "Cancel is idempotent under retry" — only one cancel may succeed; the rest must 409 `ALREADY_CANCELLED`.
- **Failing test**: `tests/test_concurrency.py::test_concurrent_cancel_only_succeeds_once` — `assert 8 == 1` (all 8 threaded `POST /bookings/{id}/cancel` returned 200).
- **Where**: `app/routers/bookings.py` `cancel_booking`. The "load booking → check status → set cancelled → commit" sequence is not atomic; the in-memory status is set before commit so parallel requests can all pass the status check.
- **Direction**: Run the load+update under `with_for_update()` on the booking row, and re-check `status == "confirmed"` *after* acquiring the lock before issuing the update. Add a `UNIQUE` constraint on the cancel idempotency key if you want DB-level safety.

### 4.3 Reference code generator races on concurrent creation
- **Rule**: §7 "Reference codes are unique under concurrent creation."
- **Failing test**: `tests/test_concurrency.py::test_reference_codes_unique_under_concurrent_creation` — 10 threaded `POST /bookings` all returned `reference_code == "CW-001000"`.
- **Where**: `app/services/reference.py`. The counter is read, then slept (`_format_pause` is essentially `time.sleep`), then written — every thread reads the same value first.
- **Direction**: Persist a per-org counter as a row in the DB and increment it under a `with_for_update()` (or use SQLite `INTEGER PRIMARY KEY` autoincrement, or generate codes from a server-side atomic counter). Remove the `time.sleep`.

---

## 5. Cross-cutting

### 5.1 In-memory caches are not invalidated across the right code paths
- **Already covered**: §2.1 (report cache) and §3.7 (rate-limit window). There is no `app/cache.py` test that *directly* probes the availability cache, but the symptom shows up in §3.1 / §3.6 (stale conflict/quota state). Treat this as a class of bug, not a single fix.
- **Direction**: Audit every write path (`create_booking`, `cancel_booking`, `create_room`) and make sure each cache (`_report_cache`, `_availability_cache`, `_stats`, `_buckets`, `_counter`) is invalidated appropriately. Consider just deleting the caches — they're the source of most races.

### 5.2 Tests show non-determinism (`pytest -p no:cacheprovider` recommended)
- **Direction**: When running locally, always use `pytest -p no:cacheprovider --tb=line` to avoid `__pycache__` from the in-container run bleeding into the next. The 18-vs-X pass/fail count is stable across reruns at the time of writing.

---

## Suspected-but-NOT-confirmed (from the original plan)

These were in the plan's bug map but the tests **pass** on the unmodified code, so they are **not bugs**:

- **Plan #1 (revocation by `sub` vs `jti`)** — *re-confirmed as a real bug* via `test_logout_invalidates_access_token`. See 1.2 above.
- **Plan #4 (5-minute past-start grace)** — `test_past_start_no_grace_window` passes. Not a bug.
- **Plan #6 (`int()` truncation in refunds)** — `test_refund_amount_matches_refund_log` passes; no off-by-cent failure observed. Keep an eye on it if refund tiers change.
- **Plan #11 (boundary predicate wrong)** — *re-confirmed as a real bug* via `test_back_to_back_allowed`. See 3.1 above.
- **Plan #12 (pagination math)** — *re-confirmed as a real bug* via `test_list_bookings_pagination_and_ordering`. See 3.5 above.
- **Plan #14 (tier boundary off-by-one)** — passes. Not a bug.
- **Plan #15 (nested lock deadlock in notifications)** — no test currently exercises the notifications path; deferred.

---

## Reproduction

```bash
docker run --rm \
  -v "${PWD}:/app" -w /app \
  -e JWT_SECRET=test -e PYTHONPATH=/app \
  python:3.11-slim \
  bash -c "pip install -q -r requirements.txt pytest && pytest --no-header -q --tb=line --color=no"
```

Expected: `18 failed, 30 passed in ~1m30s`.
