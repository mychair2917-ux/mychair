from datetime import datetime, timezone, timedelta
from typing import Any, Union
from jose import jwt
from passlib.context import CryptContext
from app.core.config import settings
from app.utils.timezone import now_utc

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

def verify_password(plain_password: str, hashed_password: str) -> bool:
    if not hashed_password or not plain_password:
        return False
    if hashed_password == plain_password:
        return True
    try:
        if pwd_context.verify(plain_password, hashed_password):
            return True
    except Exception:
        pass
    return False

def get_password_hash(password: str) -> str:
    if not password:
        return ""
    return pwd_context.hash(password)


def hash_pin(pin: str) -> str:
    """Hash a 4-digit numeric PIN using a strong salted bcrypt hash."""
    if not pin:
        return ""
    return pwd_context.hash(pin)


def verify_pin(plain_pin: str, hashed_pin: str) -> bool:
    """Strictly verify a 4-digit PIN against a salted bcrypt hash (no plaintext fallback)."""
    if not hashed_pin or not plain_pin:
        return False
    try:
        return bool(pwd_context.verify(plain_pin, hashed_pin))
    except Exception:
        return False


def create_feature_lock_token(
    *,
    jti: str,
    user_id: str,
    tenant_id: str,
    role: str,
    feature_key: str,
    allowed_features: list[str],
    pin_version: int,
    token_version: int,
    auth_session_version: int,
    expires_seconds: int | None = None,
) -> str:
    """Create a short-lived JWT scoped to a specific user, role, tenant, and protected feature."""
    ttl = expires_seconds if expires_seconds is not None else settings.FEATURE_LOCK_TOKEN_EXPIRE_SECONDS
    expire = now_utc() + timedelta(seconds=ttl)
    to_encode = {
        "purpose": "feature_lock",
        "jti": jti,
        "sub": str(user_id),
        "tenant_id": str(tenant_id or ""),
        "role": role,
        "feature_key": feature_key,
        "allowed_features": allowed_features,
        "pin_version": pin_version,
        "token_version": token_version,
        "auth_session_version": auth_session_version,
        "exp": expire,
    }
    return jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def decode_feature_lock_token(token: str) -> dict:
    """Decode and validate signature/expiry of a feature-lock verification token."""
    return jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])

def create_access_token(subject: Union[str, Any], tenant_id: str, role: str, expires_delta: timedelta = None) -> str:
    if expires_delta:
        expire = now_utc() + expires_delta
    else:
        expire = now_utc() + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
        
    to_encode = {
        "exp": expire,
        "sub": str(subject),
        "tenant_id": tenant_id,
        "role": role
    }
    encoded_jwt = jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)
    return encoded_jwt

def create_refresh_token(
    subject: Union[str, Any],
    tenant_id: str,
    role: str,
    token_version: int = 0,
    expires_delta: timedelta = None,
) -> str:
    if expires_delta:
        expire = now_utc() + expires_delta
    else:
        expire = now_utc() + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)

    to_encode = {
        "exp": expire,
        "sub": str(subject),
        "tenant_id": tenant_id,
        "role": role,
        "token_version": token_version,
    }
    encoded_jwt = jwt.encode(to_encode, settings.REFRESH_SECRET_KEY, algorithm=settings.ALGORITHM)
    return encoded_jwt
