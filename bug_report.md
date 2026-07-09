# CoWork API — Fixed Bugs

## Bug: Booking list pagination skips page 1

### Location

- File: `app/routers/bookings.py`
- Function: `list_bookings`
- Original code or line:

```python
items = (
    base.order_by(Booking.start_time.desc(), Booking.id.asc())
    .offset(page * limit)
    .limit(10)
    .all()
)
```

### Incorrect behavior

`GET /bookings?page=1&limit=10` returned HTTP 200 with `total: 1` but `items: []`, so the member's booking was not listed on the first page.

### Root cause

`offset(page * limit)` evaluates to `offset(10)` when `page=1` and `limit=10`, skipping the first page of results. Ordering was also descending by `start_time`, which does not match the required ascending sort.

### Fix

Changed the offset to `(page - 1) * limit` and ordering to `Booking.start_time.asc(), Booking.id.asc()`.

### Verification

- Regression test: `tests/test_regression_bookings.py::test_list_bookings_page_one_returns_items_in_ascending_order`
- API check after fix: `GET /bookings?page=1&limit=10` returned HTTP 200 with the booking in `items`.

---

## Bug: Booking detail returns `created_at` as `start_time`

### Location

- File: `app/routers/bookings.py`
- Function: `get_booking`
- Original code or line:

```python
response = serialize_booking(booking)
response["start_time"] = iso_utc(booking.created_at)
```

### Incorrect behavior

`GET /bookings/{id}` returned `start_time` equal to `created_at` (for example `2026-07-09T13:12:10.705766+00:00`) instead of the stored booking start (`2026-08-12T10:00:00+00:00`).

### Root cause

`serialize_booking()` already sets the correct `start_time`, but `get_booking` overwrote that field with `booking.created_at`.

### Fix

Removed the erroneous `response["start_time"] = iso_utc(booking.created_at)` line so the shared serializer values are returned unchanged.

### Verification

- Regression test: `tests/test_regression_bookings.py::test_get_booking_detail_uses_booking_start_time_not_created_at`
- API check after fix: `GET /bookings/13` returned `start_time: "2026-08-20T10:00:00+00:00"` and a separate `created_at`.

---

## Bug: Availability cache stale after cancellation

### Location

- File: `app/routers/bookings.py`
- Function: `cancel_booking`
- Original code or line:

```python
stats.record_cancel(booking.room_id, booking.price_cents)
cache.invalidate_report(user.org_id)
notifications.notify_cancelled(booking)
```

### Incorrect behavior

After a successful `POST /bookings/{id}/cancel`, `GET /rooms/{room_id}/availability?date=2026-07-15` still returned the cancelled booking in `busy`.

### Root cause

Availability responses are cached per `(room_id, date)` in `app/cache.py`. `cancel_booking` invalidated the usage-report cache but did not invalidate the availability cache entry for the booking's room and UTC date. Booking creation already called `cache.invalidate_availability()`; cancellation did not.

### Fix

Added `cache.invalidate_availability(booking.room_id, booking.start_time.date().isoformat())` after the successful database commit in `cancel_booking`.

### Verification

- Regression test: `tests/test_regression_bookings.py::test_availability_cache_invalidated_after_cancellation`
- API check after fix: availability showed the booking before cancel and `busy: []` after cancel.

---

## Bug: Logout did not invalidate access token

### Location

- File: `app/auth.py`
- Function: `revoke_access_token`, `get_token_payload`

### Incorrect behavior

After `POST /auth/logout`, the same access token could still access protected endpoints such as `GET /rooms` with HTTP 200.

### Root cause

`revoke_access_token` stored the token's `jti` in `_revoked_tokens`, but `get_token_payload` checked `payload.get("sub")` (user ID) against that set. The stored and checked claims did not match, so revocation never took effect.

### Fix

Changed the revocation check to `payload.get("jti") in _revoked_tokens`.

### Verification

- Regression test: `tests/test_regression_auth.py::test_logout_invalidates_access_token_immediately`
- API request: `GET /rooms` after logout with the same access token
- Expected: HTTP 401
- Actual after fix: HTTP 401

---

## Bug: Refresh tokens were reusable

### Location

- File: `app/routers/auth.py`
- Function: `refresh`
- Related: `app/auth.py` (no prior refresh consumption tracking)

### Incorrect behavior

Calling `POST /auth/refresh` multiple times with the same refresh token returned HTTP 200 each time instead of rejecting reuse with HTTP 401.

### Root cause

The refresh endpoint validated token type and user identity but never recorded or checked whether a refresh token's `jti` had already been consumed.

### Fix

Added in-memory `_used_refresh_jtis` tracking and `consume_refresh_token()` in `app/auth.py`. The refresh endpoint now calls `consume_refresh_token(data)` before issuing rotated tokens.

### Verification

- Regression test: `tests/test_regression_auth.py::test_refresh_token_is_single_use`
- API request: reuse original refresh token R1 after a successful refresh
- Expected: HTTP 401
- Actual after fix: HTTP 401

---

## Bug: Access token lifetime was 900 minutes instead of 900 seconds

### Location

- File: `app/auth.py`
- Function: `create_access_token`

### Incorrect behavior

Access tokens were issued with `exp - iat = 54000` (15 hours) instead of the required 900 seconds (15 minutes).

### Root cause

`timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES * 60)` multiplied the configured 15-minute value by 60 again, producing a 900-minute lifetime.

### Fix

Changed to `timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)` so access tokens expire 900 seconds after issuance.

### Verification

- Regression test: `tests/test_regression_auth.py::test_exact_token_expiration_durations`
- Expected: `access_exp - access_iat == 900`
- Actual after fix: 900 seconds

---

## Bug: Offset datetimes were not converted to UTC

### Location

- File: `app/timeutils.py`
- Function: `parse_input_datetime`

### Incorrect behavior

Input such as `2030-01-10T16:00:00+06:00` was stored and returned as `16:00:00+00:00` instead of `10:00:00+00:00`, allowing equivalent intervals in different offsets to be treated as non-overlapping.

### Root cause

Offset-aware datetimes had `tzinfo` stripped with `.replace(tzinfo=None)` without calling `.astimezone(timezone.utc)` first.

### Fix

Normalize naive input as UTC and convert offset-aware input with `.astimezone(timezone.utc)` before storing as naive UTC.

### Verification

- Regression tests: `test_offset_input_converts_to_utc`, `test_equivalent_timezone_bookings_conflict`, `test_naive_input_treated_as_utc`
- API: offset booking returned `10:00:00+00:00` for `16:00:00+06:00` input

---

## Bug: Invalid booking windows were accepted

### Location

- File: `app/routers/bookings.py`
- Function: `create_booking`

### Incorrect behavior

- A 5-minute grace period allowed past `start_time` values.
- `end_time == start_time` and `end_time < start_time` were accepted.
- Durations below 1 hour were not rejected.

### Root cause

Validation used `start <= now - timedelta(seconds=300)` and only checked maximum duration, not minimum duration or ordering of start/end.

### Fix

Require `end > start`, `start > now` with no grace period, and validate duration in seconds with whole-hour, 1–8 hour bounds.

### Verification

- Regression tests: `test_end_equals_start_rejected`, `test_end_before_start_rejected`, `test_past_start_rejected`, `test_less_than_one_hour_rejected`, `test_more_than_eight_hours_rejected`
- API: 90-minute booking returns HTTP 400 `INVALID_BOOKING_WINDOW`

---

## Bug: Refund boundary comparison was incorrect

### Location

- File: `app/routers/bookings.py`
- Function: `cancel_booking`

### Incorrect behavior

- Exactly 48 hours notice received 50% instead of 100%.
- Notice below 24 hours received 50% instead of 0%.

### Root cause

The code used `notice_hours > 48` (hour truncation) instead of `notice >= timedelta(hours=48)`, and the final `else` branch always returned 50%.

### Fix

Extracted `refund_percent_for_notice()` with `>= 48h → 100%`, `>= 24h → 50%`, otherwise `0%`.

### Verification

- Regression tests: `test_refund_percent_exactly_48_hours`, `test_refund_percent_just_below_48_hours`, `test_refund_percent_exactly_24_hours`, `test_refund_percent_just_below_24_hours`

---

## Bug: Refund half-cent values were truncated

### Location

- File: `app/services/refunds.py`, `app/routers/bookings.py`
- Function: `log_refund`, `cancel_booking`

### Incorrect behavior

`101 cents × 50%` could produce different amounts in the cancel response (`round`) versus `RefundLog` (`int` truncation via float math).

### Root cause

Cancel used Python `round()` on floats while `log_refund` recalculated with `int(refund_dollars * 100)`, which truncates.

### Fix

Added `refund_amount_cents()` using half-up integer math `(price_cents * refund_percent + 50) // 100` and passed the same computed amount to both the response and `RefundLog`.

### Verification

- Regression tests: `test_refund_half_cent_rounding`, `test_cancel_response_matches_refund_log`
- `101 × 50% = 51`, `1 × 50% = 1`

---

## Bug: Member could read another member's booking in the same organization

### Location

- File: `app/routers/bookings.py`
- Function: `get_booking`

### Incorrect behavior

`GET /bookings/{id}` returned HTTP 200 for a member requesting another member's booking in the same organization.

### Root cause

The booking lookup filtered only by organization (`Room.org_id`) and not by `Booking.user_id` for non-admin callers.

### Fix

Added `Booking.user_id == current_user.id` to the query when the caller is not an admin.

### Verification

- Regression test: `tests/test_regression_multitenancy.py::test_member_cannot_read_another_members_booking`
- Manual API: member reading another member's booking returns HTTP 404 `BOOKING_NOT_FOUND`

---

## Bug: Export accepted cross-organization room IDs

### Location

- File: `app/routers/admin.py`, `app/services/export.py`
- Function: `export`, `generate_export`

### Incorrect behavior

`GET /admin/export?room_id={other_org_room}&include_all=true` returned HTTP 200 with rows from another organization's room.

### Root cause

The export endpoint did not validate that a supplied `room_id` belonged to the caller's organization, and `generate_export` used `fetch_bookings_raw()` without an organization filter when `include_all=true`.

### Fix

Validated `room_id` against `admin.org_id` in the export endpoint (404 `ROOM_NOT_FOUND` when missing), and routed `include_all` exports through `_fetch_scoped()` so rows are always organization-scoped.

### Verification

- Regression test: `tests/test_regression_multitenancy.py::test_export_does_not_leak_cross_org_rows`
- Manual API: cross-org room export returns HTTP 404 `ROOM_NOT_FOUND`

---

## Bug: Concurrent room bookings could all succeed

### Location

- File: `app/routers/bookings.py`
- Function: `_has_conflict`, `create_booking`

### Incorrect behavior

Five simultaneous `POST /bookings` requests for the same room and interval could all return HTTP 201.

### Root cause

Conflict checking and insertion were separated by artificial `time.sleep()` delays, and the overlap check used `<=` instead of strict `<`. There was no lock around the check-and-insert transaction.

### Fix

Removed request-path sleeps, corrected overlap to `existing.start < new.end and new.start < existing.end`, and wrapped conflict check, quota check, insert, and commit in per-room and per-user locks.

### Verification

- Regression test: `tests/test_regression_concurrency.py::test_concurrent_identical_room_bookings`
- Pre-fix: 5×201; after fix: 1×201 and 4×409 `ROOM_CONFLICT`

---

## Bug: Concurrent quota enforcement race

### Location

- File: `app/routers/bookings.py`
- Function: `_check_quota`, `create_booking`

### Incorrect behavior

Four simultaneous bookings inside the 24-hour quota window could all succeed instead of allowing only three.

### Root cause

Quota counting and booking insertion were not atomic; concurrent requests could all observe a count below the limit before any commit.

### Fix

Performed quota check and booking commit inside the same per-user lock used for booking creation.

### Verification

- Regression test: `tests/test_regression_concurrency.py::test_concurrent_quota_enforcement`
- After fix: 3×201 and 1×409 `QUOTA_EXCEEDED`

---

## Bug: Rate limiter was not thread-safe

### Location

- File: `app/services/ratelimit.py`
- Function: `record_and_check`

### Incorrect behavior

Concurrent booking requests could exceed the 20-requests-per-60-seconds limit.

### Root cause

Bucket read/update used a shared dict without a lock and included an artificial `time.sleep()` between trimming and appending.

### Fix

Protected the full trim-append-check sequence with `threading.Lock()` and removed the sleep.

### Verification

- Regression tests: `test_concurrent_rate_limiting`, `test_failed_booking_attempts_count_toward_rate_limit`, `test_rate_limiter_expires_old_timestamps`

---

## Bug: Duplicate reference codes under concurrency

### Location

- File: `app/services/reference.py`, `app/models.py`
- Function: `next_reference_code`

### Incorrect behavior

Concurrent booking creation could issue duplicate `reference_code` values.

### Root cause

Counter increment was non-atomic and included a `time.sleep()` race window; the database had no uniqueness constraint on `reference_code`.

### Fix

Wrapped counter increment in a lock and added `unique=True` on `Booking.reference_code`.

### Verification

- Regression test: `tests/test_regression_concurrency.py::test_concurrent_reference_code_uniqueness`

---

## Bug: Concurrent cancellation created multiple refunds

### Location

- File: `app/routers/bookings.py`, `app/services/refunds.py`
- Function: `cancel_booking`, `log_refund`

### Incorrect behavior

Multiple simultaneous cancel requests could succeed or create more than one `RefundLog`.

### Root cause

Cancellation status check, refund creation, and status update were not atomic; `log_refund()` committed separately before the booking status change.

### Fix

Added per-booking locks and a single transaction that creates the refund entry and marks the booking cancelled before commit.

### Verification

- Regression test: `tests/test_regression_concurrency.py::test_concurrent_cancellation`
- After fix: 1×200, 4×409 `ALREADY_CANCELLED`, exactly one refund

---

## Bug: Room stats were inconsistent after concurrent bookings

### Location

- File: `app/services/stats.py`, `app/routers/rooms.py`
- Function: `get`, `record_create`, `record_cancel`

### Incorrect behavior

`GET /rooms/{id}/stats` could under-count bookings and revenue after concurrent successful bookings.

### Root cause

Stats were maintained in a non-thread-safe in-memory dict with artificial delays between read and write.

### Fix

Changed `stats.get()` to derive count and revenue directly from confirmed bookings in the database.

### Verification

- Regression test: `tests/test_regression_concurrency.py::test_stats_after_concurrent_booking_burst`

---

## Bug: Duplicate username in same organization returned 201 instead of 409

### Location

- File: `app/routers/auth.py`
- Function: `register`

### Incorrect behavior

Registering an existing username in the same organization returned HTTP 201 with the existing user's data (id, role) instead of `409 USERNAME_TAKEN`. Anyone could probe accounts and the spec-mandated error was never raised.

### Root cause

The route treated an existing `(org_id, username)` row as an idempotent success and returned it, instead of rejecting the registration.

### Fix

Raise `AppError(409, "USERNAME_TAKEN", ...)` when the username already exists in the organization.

### Verification

- Regression test: `tests/test_regression_remaining.py::test_a_duplicate_username_same_org_rejected`
- Pre-fix: HTTP 201 with existing user body. Post-fix: HTTP 409 `USERNAME_TAKEN`.

---

## Bug: Concurrent registration raced (500s, duplicate-user risk)

### Location

- File: `app/routers/auth.py`
- Function: `register`

### Incorrect behavior

Simultaneous registrations for the same new organization returned HTTP 500 for all but one request (unique-name `IntegrityError` was unhandled). Simultaneous duplicate-username registrations could also race the check-then-insert sequence.

### Root cause

The find-or-create-organization / username-uniqueness-check / insert-user sequence was not atomic and `IntegrityError` was never caught.

### Fix

Serialized the sequence behind a module-level registration lock (single-process app, same pattern as booking locks) and added `IntegrityError` handling as a backstop: a lost org-creation race joins the existing org as `member`; a lost user-insert race returns `409 USERNAME_TAKEN`.

### Verification

- Regression tests: `tests/test_regression_remaining.py::test_ab_concurrent_duplicate_registration`, `::test_ac_concurrent_new_org_creation`
- Pre-fix: 3×HTTP 500 on concurrent new-org creation. Post-fix: one org row, exactly one admin, remaining users `member`, no 5xx.

---

## Bug: `GET /bookings` ignored the `limit` parameter

### Location

- File: `app/routers/bookings.py`
- Function: `list_bookings`

### Incorrect behavior

`GET /bookings?limit=2` still returned up to 10 items per page; the offset used the requested `limit` while the page size was hardcoded, so pages could overlap or skip for any `limit != 10`.

### Root cause

`.limit(10)` was hardcoded instead of using the validated `limit` query parameter.

### Fix

Changed to `.limit(limit)`.

### Verification

- Regression test: `tests/test_regression_remaining.py::test_pagination_respects_limit_param`
- Post-fix: `limit=2` returns 2 items on page 1, 1 item on page 2, no overlap.

---

## Bug: Usage report stayed stale after booking creation

### Location

- File: `app/routers/bookings.py`
- Function: `create_booking`

### Incorrect behavior

After a usage report was cached, creating a new booking did not appear in subsequent report calls (rule 12: "The report reflects the current state immediately"). Cancellation already invalidated the cache; creation did not.

### Root cause

`create_booking` invalidated the availability cache but never called `cache.invalidate_report(...)`.

### Fix

Added `cache.invalidate_report(user.org_id)` after the successful commit, mirroring `cancel_booking`.

### Verification

- Regression test: `tests/test_regression_remaining.py::test_l_report_updates_immediately`
- Pre-fix: report showed 0 bookings after creation. Post-fix: creation and cancellation both reflected immediately.

---

## Bug: Malformed booking datetime returned HTTP 500

### Location

- File: `app/routers/bookings.py`
- Function: `create_booking`

### Incorrect behavior

`POST /bookings` with `start_time: "not-a-date"` returned HTTP 500 (unhandled `ValueError`), violating liveness and the error contract.

### Root cause

`parse_input_datetime` raises `ValueError` for non-ISO strings and the route did not handle it.

### Fix

Wrapped parsing in `try/except ValueError` and raised `AppError(400, "INVALID_BOOKING_WINDOW", "Invalid datetime format")`, consistent with the availability endpoint's invalid-date handling.

### Verification

- Regression test: `tests/test_regression_remaining.py::test_z_malformed_datetime_not_500`
- Pre-fix: HTTP 500. Post-fix: HTTP 400 `INVALID_BOOKING_WINDOW`.

---

## Bug: Signed tokens with missing/invalid claims returned HTTP 500

### Location

- File: `app/auth.py` (`get_token_payload`, `get_current_user`), `app/routers/auth.py` (`refresh`)

### Incorrect behavior

A correctly signed access token missing the `sub` claim (or with a non-numeric `sub`) caused `int(payload["sub"])` to raise `KeyError`/`ValueError`, returning HTTP 500 instead of 401. The compose file ships a known dev `JWT_SECRET`, so such tokens are craftable.

### Root cause

Required claims (`sub`, `jti`) were never validated before use.

### Fix

`get_token_payload` now rejects tokens missing `sub` or `jti` with 401; `get_current_user` and the refresh endpoint parse `sub` defensively and return 401 `UNAUTHORIZED` on invalid claims.

### Verification

- Regression test: `tests/test_regression_remaining.py::test_f_missing_and_malformed_tokens_401`
- Pre-fix: HTTP 500 for a signed token without `sub`. Post-fix: HTTP 401 for all malformed-token variants.

---

## Bug: Notification lock-ordering deadlock froze the service

### Location

- File: `app/services/notifications.py`
- Function: `notify_created`, `notify_cancelled`

### Incorrect behavior

A booking creation and a cancellation processed at the same time could deadlock permanently: every later request that sent a notification then blocked forever, freezing `POST /bookings` and `POST /bookings/{id}/cancel` (liveness rule 16).

### Root cause

`notify_created` acquired `_email_lock` then `_audit_lock` (nested); `notify_cancelled` acquired them nested in the opposite order (`_audit_lock` then `_email_lock`) — a classic lock-ordering deadlock, made near-certain by the 0.1–0.12 s sleeps held inside the locks.

### Fix

Un-nested the acquisitions: each function takes one lock at a time (email write, release, then audit write, release). Side-effect order and the simulated sleeps are preserved.

### Verification

- Regression test: `tests/test_regression_remaining.py::test_notification_locks_do_not_deadlock` (isolated subprocess with barrier-synchronized concurrent create/cancel notifications)
- Pre-fix: probe deadlocked (exit 1). Post-fix: completes in under a second of lock time.
