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
