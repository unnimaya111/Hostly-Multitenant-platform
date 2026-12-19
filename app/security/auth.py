"""Passwords, server-side sessions and sign-in attempt tracking for all three audiences."""
import hashlib
import secrets
from datetime import timedelta

from flask import current_app
from sqlalchemy import select
from werkzeug.security import check_password_hash, generate_password_hash

from app.extensions import db
from app.models.base import utcnow
from app.models.system import AuthSession

PASSWORD_MIN_LENGTH = 12
PASSWORD_MAX_LENGTH = 128
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_MINUTES = 15
INVITE_EXPIRY_HOURS = 72
RESET_EXPIRY_HOURS = 1
INFO_RESPONSE_EXPIRY_HOURS = 168

# (idle minutes, absolute minutes) per audience
SESSION_LIMITS = {"platform": (30, 480), "staff": (60, 720), "visitor": (120, 720)}
# Separate cookie per audience, each limited to its own part of the site.
COOKIES = {
    "platform": ("hostly_platform", "/platform"),
    "staff": ("hostly_staff", "/c"),
    "visitor": ("hostly_visitor", "/c"),
}

_dummy_hash: str | None = None


def unusable_password_hash() -> str:
    """Return a non-scrypt marker so pending invited accounts can never sign in."""
    return f"!{secrets.token_hex(16)}"


def hash_password(password: str) -> str:
    return generate_password_hash(password, method="scrypt")


def verify_password(password_hash: str, password: str) -> bool:
    if not password_hash or not password_hash.startswith("scrypt:") or len(password) > 1024:
        return False
    return check_password_hash(password_hash, password)


def password_problem(password: str, email: str = "", *, login_id: str = "") -> str | None:
    """Return a plain-language reason the password is not acceptable, or None."""
    if len(password) < PASSWORD_MIN_LENGTH:
        return f"Use at least {PASSWORD_MIN_LENGTH} characters."
    if len(password) > PASSWORD_MAX_LENGTH:
        return f"Use at most {PASSWORD_MAX_LENGTH} characters."
    if len(set(password)) < 5:
        return "That password repeats too few different characters."
    if email and password.lower() == email.lower():
        return "The password must not be the same as the email address."
    if login_id and password.lower() == login_id.lower():
        return "The password must not be the same as the login ID."
    return None


def check_credentials(user, password: str) -> bool:
    """Verify a password with lockout. Takes the same time whether or not the account exists."""
    global _dummy_hash
    now = utcnow()
    usable = (
        user is not None
        and user.status == "active"
        and not (user.locked_until and user.locked_until > now)
    )
    if not usable:
        _dummy_hash = _dummy_hash or hash_password("not-a-real-password")
        verify_password(_dummy_hash, password)
        return False
    if verify_password(user.password_hash, password):
        user.failed_attempts = 0
        user.locked_until = None
        user.last_login_at = now
        return True
    user.failed_attempts += 1
    if user.failed_attempts >= MAX_FAILED_ATTEMPTS:
        user.locked_until = now + timedelta(minutes=LOCKOUT_MINUTES)
        user.failed_attempts = 0
    return False


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def start_session(audience: str, subject_id, company_id=None) -> str:
    """Create a session and return the cookie token. Only its hash is stored."""
    token = secrets.token_urlsafe(32)
    now = utcnow()
    db.session.add(
        AuthSession(
            token_hash=hash_token(token),
            audience=audience,
            subject_id=subject_id,
            company_id=company_id,
            created_at=now,
            last_seen_at=now,
            expires_at=now + timedelta(minutes=SESSION_LIMITS[audience][1]),
        )
    )
    return token


def load_session(audience: str, token: str | None) -> AuthSession | None:
    """Return the live session for this cookie, or None if it is unknown, expired or revoked."""
    if not token:
        return None
    session = db.session.execute(
        select(AuthSession).where(AuthSession.token_hash == hash_token(token))
    ).scalar_one_or_none()
    now = utcnow()
    if session is None or session.audience != audience:
        return None
    if session.revoked_at is not None or session.expires_at <= now:
        return None
    if session.last_seen_at + timedelta(minutes=SESSION_LIMITS[audience][0]) <= now:
        session.revoked_at = now
        db.session.commit()
        return None
    if now - session.last_seen_at > timedelta(seconds=60):
        session.last_seen_at = now
        db.session.commit()
    return session


def end_session(audience: str, token: str | None) -> None:
    session = load_session(audience, token)
    if session is not None:
        session.revoked_at = utcnow()


def revoke_subject_sessions(audience: str, subject_id, *, except_session_id=None) -> int:
    """Immediately revoke all live sessions for a subject (optionally keeping one)."""
    now = utcnow()
    query = select(AuthSession).where(
        AuthSession.audience == audience,
        AuthSession.subject_id == subject_id,
        AuthSession.revoked_at.is_(None),
    )
    if except_session_id is not None:
        query = query.where(AuthSession.id != except_session_id)
    sessions = db.session.scalars(query).all()
    for session in sessions:
        session.revoked_at = now
    return len(sessions)


def revoke_company_staff_sessions(company_id) -> int:
    """Immediately revoke all live staff sessions for a suspended/cancelled company."""
    now = utcnow()
    sessions = db.session.scalars(
        select(AuthSession).where(
            AuthSession.audience == "staff",
            AuthSession.company_id == company_id,
            AuthSession.revoked_at.is_(None),
        )
    ).all()
    for session in sessions:
        session.revoked_at = now
    return len(sessions)


def set_auth_cookie(response, audience: str, token: str) -> None:
    name, path = COOKIES[audience]
    response.set_cookie(
        name,
        token,
        path=path,
        httponly=True,
        samesite="Lax",
        secure=bool(current_app.config.get("SESSION_COOKIE_SECURE")),
    )


def clear_auth_cookie(response, audience: str) -> None:
    name, path = COOKIES[audience]
    response.delete_cookie(name, path=path)