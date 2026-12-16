"""Personal account authentication, JWT session cookies, and demo user/project seeding."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hmac
import secrets
import bcrypt
import jwt
from fastapi import Depends, Header, HTTPException, Request, Response
from sqlalchemy.orm import Session
from . import config
from .db import Change, Field, Message, Project, SessionLocal, User
from .templates_data import LIB, TYPES

COOKIE_NAME = "br_session"
ROLES = ("lead", "member", "reviewer")
DEMO_EMAIL = "demo@briefready.app"
DEMO_NAME = "Atharv (Demo Lead)"
DEMO_ROLE = "lead"


@dataclass
class AuthPrincipal:
    id: int | None
    name: str
    email: str
    role: str
    is_team_fallback: bool = False


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def hash_password(password: str) -> str:
    raw = password.encode("utf-8")
    if len(raw) > 72:
        raise ValueError("Password must be 72 bytes or fewer.")
    return bcrypt.hashpw(raw, bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    if not password or not password_hash:
        return False
    try:
        raw = password.encode("utf-8")
        if len(raw) > 72:
            return False
        return bcrypt.checkpw(raw, password_hash.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def create_token(user: User) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user.id),
        "email": user.email,
        "name": user.name,
        "role": user.role,
        "iat": now,
        "exp": now + timedelta(hours=config.JWT_EXPIRY_HOURS),
    }
    return jwt.encode(payload, config.JWT_SECRET, algorithm="HS256")


def decode_token(token: str) -> dict | None:
    if not token:
        return None
    try:
        return jwt.decode(token, config.JWT_SECRET, algorithms=["HS256"])
    except jwt.PyJWTError:
        return None


def is_https_request(request: Request | None) -> bool:
    if request is None:
        return False
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return request.url.scheme == "https" or proto == "https"


def set_session_cookie(response: Response, user: User, request: Request | None = None) -> str:
    token = create_token(user)
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=is_https_request(request),
        path="/",
        max_age=config.JWT_EXPIRY_HOURS * 3600,
    )
    return token


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(key=COOKIE_NAME, path="/")


def user_dict(user: User | AuthPrincipal) -> dict:
    return {
        "id": user.id,
        "name": user.name,
        "email": user.email,
        "role": user.role,
    }


def _extract_token(request: Request) -> str:
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return request.cookies.get(COOKIE_NAME, "")


def resolve_principal(
    request: Request,
    db: Session,
    x_team_password: str = "",
) -> AuthPrincipal | None:
    token = _extract_token(request)
    if token:
        payload = decode_token(token)
        if payload and payload.get("sub"):
            try:
                uid = int(payload["sub"])
            except (TypeError, ValueError):
                uid = None
            if uid is not None:
                user = db.get(User, uid)
                if user:
                    return AuthPrincipal(id=user.id, name=user.name, email=user.email, role=user.role)
    if config.TEAM_PASSWORD and x_team_password and hmac.compare_digest(x_team_password, config.TEAM_PASSWORD):
        return AuthPrincipal(id=None, name="Team (Shared)", email="", role="lead", is_team_fallback=True)
    return None


def require_auth(
    request: Request,
    db: Session = Depends(get_db),
    x_team_password: str = Header(default=""),
) -> AuthPrincipal | None:
    principal = resolve_principal(request, db, x_team_password)
    if principal is not None:
        return principal
    if config.DISABLE_AUTH:
        return None
    raise HTTPException(401, "Authentication required")


def seed_demo_project(db: Session, demo_user: User) -> bool:
    """Seed one realistic 'Gym booking app' project if the database has no projects yet."""
    if db.query(Project).count() > 0:
        return False

    request_text = (
        "Hi team! We want to build a Gym booking app for our gym members and personal trainers. "
        "It needs to run on iOS and Android. Key features we need are class schedule, slot booking, "
        "QR check-in, and push reminders. It should also connect to Razorpay for membership payments. "
        "We'd like a modern dark fitness vibe, ideally live before the summer rush. "
        "Our budget is flexible in the mid-range. Vikram Mehta will give final sign-off."
    )

    p = Project(
        name="Gym booking app",
        ptype="mobile_app",
        customer="Vikram Mehta (PulseFit Gym)",
        customer_email="vikram@pulsefit.example",
        owner_id=demo_user.id,
    )

    confirmed = {
        "audience": ("Gym members and personal trainers", "for our gym members and personal trainers"),
        "platforms": ("iOS and Android", "needs to run on iOS and Android"),
        "features": (
            "Class schedule, slot booking, QR check-in, and push reminders",
            "class schedule, slot booking, QR check-in, and push reminders",
        ),
        "integrations": ("Razorpay for membership payments", "connect to Razorpay for membership payments"),
        "decision_maker": ("Vikram Mehta", "Vikram Mehta will give final sign-off"),
    }
    unclear = {
        "deadline": (
            "Before the summer rush",
            "ideally live before the summer rush",
            "No exact launch date specified ('before the summer rush')",
        ),
        "budget": (
            "Mid-range / flexible",
            "budget is flexible in the mid-range",
            "No concrete amount or fixed/hourly pricing terms given",
        ),
        "design_refs": (
            "Modern dark fitness vibe",
            "modern dark fitness vibe",
            "No specific reference apps or links shared",
        ),
    }

    for key in TYPES["mobile_app"]["fields"]:
        label, hint, req = LIB[key]
        if key in confirmed:
            val, quote = confirmed[key]
            p.fields.append(Field(key=key, label=label, hint=hint, required=req, value=val, quote=quote, status="confirmed"))
        elif key in unclear:
            val, quote, note = unclear[key]
            p.fields.append(Field(key=key, label=label, hint=hint, required=req, value=val, quote=quote, note=note, status="unclear"))
        else:
            p.fields.append(Field(key=key, label=label, hint=hint, required=req, status="missing"))

    db.add(p)
    db.flush()

    msg = Message(project_id=p.id, kind="request", text=request_text)
    db.add(msg)
    db.flush()

    for f in p.fields:
        if f.status in ("confirmed", "unclear"):
            f.source_message_id = msg.id
            db.add(
                Change(
                    project_id=p.id,
                    field_key=f.key,
                    old_value="",
                    new_value=f.value,
                    quote=f.quote,
                    message_id=msg.id,
                    kind="auto",
                    status="applied",
                    reason=f.note or "Extracted from initial request",
                    actor_name=demo_user.name,
                    actor_id=demo_user.id,
                )
            )

    db.commit()
    return True


def get_or_create_demo_user(db: Session) -> User:
    user = db.query(User).filter_by(email=DEMO_EMAIL).first()
    if not user:
        user = User(
            name=DEMO_NAME,
            email=DEMO_EMAIL,
            password_hash=hash_password(secrets.token_urlsafe(24)),
            role=DEMO_ROLE,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
    return user
