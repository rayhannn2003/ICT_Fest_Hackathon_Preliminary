"""Authentication endpoints: register, login, refresh, logout."""
import threading

from fastapi import APIRouter, Depends
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..auth import (
    consume_refresh_token,
    create_access_token,
    create_refresh_token,
    decode_token,
    get_token_payload,
    hash_password,
    revoke_access_token,
    verify_password,
)
from ..database import get_db
from ..errors import AppError
from ..models import Organization, User
from ..schemas import LoginRequest, RefreshRequest, RegisterRequest

router = APIRouter(prefix="/auth", tags=["auth"])

# Serializes the find-or-create-org / uniqueness-check / create-user sequence so
# concurrent registrations cannot create duplicate orgs, duplicate users, or two
# admins. IntegrityError handling below remains as a cross-process backstop.
_register_guard = threading.Lock()


@router.post("/register", status_code=201)
def register(payload: RegisterRequest, db: Session = Depends(get_db)):
    hashed = hash_password(payload.password)
    with _register_guard:
        org = db.query(Organization).filter(Organization.name == payload.org_name).first()
        role = "admin" if org is None else "member"
        if org is None:
            org = Organization(name=payload.org_name)
            db.add(org)
            try:
                db.commit()
            except IntegrityError:
                # Another process created the org first; join it as member.
                db.rollback()
                org = (
                    db.query(Organization)
                    .filter(Organization.name == payload.org_name)
                    .first()
                )
                role = "member"
            else:
                db.refresh(org)

        existing = (
            db.query(User)
            .filter(User.org_id == org.id, User.username == payload.username)
            .first()
        )
        if existing is not None:
            raise AppError(409, "USERNAME_TAKEN", "Username already taken in this organization")

        user = User(
            org_id=org.id,
            username=payload.username,
            hashed_password=hashed,
            role=role,
        )
        db.add(user)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise AppError(409, "USERNAME_TAKEN", "Username already taken in this organization")
        db.refresh(user)
    return {
        "user_id": user.id,
        "org_id": org.id,
        "username": user.username,
        "role": user.role,
    }


@router.post("/login")
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    org = db.query(Organization).filter(Organization.name == payload.org_name).first()
    user = None
    if org is not None:
        user = (
            db.query(User)
            .filter(User.org_id == org.id, User.username == payload.username)
            .first()
        )
    if user is None or not verify_password(payload.password, user.hashed_password):
        raise AppError(401, "INVALID_CREDENTIALS", "Invalid username or password")
    return {
        "access_token": create_access_token(user),
        "refresh_token": create_refresh_token(user),
        "token_type": "bearer",
    }


@router.post("/refresh")
def refresh(payload: RefreshRequest, db: Session = Depends(get_db)):
    data = decode_token(payload.refresh_token)
    if data.get("type") != "refresh":
        raise AppError(401, "UNAUTHORIZED", "Wrong token type")
    consume_refresh_token(data)
    try:
        user_id = int(data["sub"])
    except (KeyError, TypeError, ValueError):
        raise AppError(401, "UNAUTHORIZED", "Invalid token claims")
    user = db.query(User).filter(User.id == user_id).first()
    if user is None:
        raise AppError(401, "UNAUTHORIZED", "Unknown user")
    return {
        "access_token": create_access_token(user),
        "refresh_token": create_refresh_token(user),
        "token_type": "bearer",
    }


@router.post("/logout")
def logout(payload: dict = Depends(get_token_payload)):
    revoke_access_token(payload)
    return {"status": "ok"}
