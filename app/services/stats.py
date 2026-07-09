"""Live per-room booking statistics derived from committed bookings."""
from sqlalchemy.orm import Session

from ..models import Booking


def get(db: Session, room_id: int) -> dict:
    rows = (
        db.query(Booking)
        .filter(Booking.room_id == room_id, Booking.status == "confirmed")
        .all()
    )
    return {"count": len(rows), "revenue": sum(row.price_cents for row in rows)}
