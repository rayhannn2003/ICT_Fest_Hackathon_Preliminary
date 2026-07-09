"""Process-local locks for booking critical sections."""
import threading

_registry_guard = threading.Lock()
_room_locks: dict[int, threading.Lock] = {}
_user_locks: dict[int, threading.Lock] = {}
_booking_locks: dict[int, threading.Lock] = {}


def _get_lock(registry: dict[int, threading.Lock], key: int) -> threading.Lock:
    with _registry_guard:
        lock = registry.get(key)
        if lock is None:
            lock = threading.Lock()
            registry[key] = lock
        return lock


def room_lock(room_id: int) -> threading.Lock:
    return _get_lock(_room_locks, room_id)


def user_lock(user_id: int) -> threading.Lock:
    return _get_lock(_user_locks, user_id)


def booking_lock(booking_id: int) -> threading.Lock:
    return _get_lock(_booking_locks, booking_id)
