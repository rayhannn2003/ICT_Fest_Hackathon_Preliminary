"""Refund bookkeeping.

When a booking is cancelled a refund is calculated from its price and the
applicable notice tier, then written to the refund ledger with a processed
status. Amounts are stored in whole cents.
"""
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from ..models import Booking, RefundLog


def refund_percent_for_notice(notice: timedelta) -> int:
    if notice >= timedelta(hours=48):
        return 100
    if notice >= timedelta(hours=24):
        return 50
    return 0


def refund_amount_cents(price_cents: int, refund_percent: int) -> int:
    return (price_cents * refund_percent + 50) // 100


def create_refund_entry(db: Session, booking: Booking, amount_cents: int) -> RefundLog:
    entry = RefundLog(
        booking_id=booking.id,
        amount_cents=amount_cents,
        status="processed",
        processed_at=datetime.utcnow(),
    )
    db.add(entry)
    return entry


def log_refund(db: Session, booking: Booking, amount_cents: int) -> RefundLog:
    entry = create_refund_entry(db, booking, amount_cents)
    db.commit()
    db.refresh(entry)
    return entry
