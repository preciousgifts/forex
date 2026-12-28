"""JWT authentication, scrypt password hashing, and RBAC dependencies."""

import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict

from forex_core.settings import Settings

_bearer_scheme = HTTPBearer(auto_error=False)


class AuthenticatedUser(BaseModel):
    model_config = ConfigDict(frozen=True)

    username: str
    role: str


class TokenPair(BaseModel):
    model_config = ConfigDict(frozen=True)

    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in_sec: int


def hash_password(password: str, salt: str | None = None) -> str:
    """Hash a password with scrypt and a random 16-byte hex salt."""
    salt_hex = salt or secrets.token_hex(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt_hex.encode("utf-8"),
        n=16384,
        r=8,
        p=1,
        dklen=32,
    )
    return f"scrypt${salt_hex}${derived.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a password against a stored `scrypt$salt$digest` string."""
    parts = stored_hash.split("$")
    if len(parts) != 3 or parts[0] != "scrypt":
        return False
    _, salt_hex, expected_hex = parts
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt_hex.encode("utf-8"),
        n=16384,
        r=8,
        p=1,
        dklen=32,
    )
    return hmac.compare_digest(derived.hex(), expected_hex)


def create_token_pair(user: AuthenticatedUser, settings: Settings) -> TokenPair:
    now = datetime.now(UTC)
    access_ttl = timedelta(minutes=settings.jwt_access_ttl_min)
    refresh_ttl = timedelta(days=7)

    access_payload = {
        "sub": user.username,
        "role": user.role,
        "type": "access",
        "iat": int(now.timestamp()),
        "exp": int((now + access_ttl).timestamp()),
    }
    refresh_payload = {
        "sub": user.username,
        "role": user.role,
        "type": "refresh",
        "iat": int(now.timestamp()),
        "exp": int((now + refresh_ttl).timestamp()),
    }
    access_token = jwt.encode(access_payload, settings.jwt_secret, algorithm="HS256")
    refresh_token = jwt.encode(refresh_payload, settings.jwt_secret, algorithm="HS256")
    return TokenPair(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in_sec=int(access_ttl.total_seconds()),
    )


def decode_token(
    token: str, settings: Settings, expected_type: str = "access"
) -> AuthenticatedUser:
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        ) from exc

    if payload.get("type") != expected_type:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token type",
        )
    sub = payload.get("sub")
    role = payload.get("role")
    if not isinstance(sub, str) or not isinstance(role, str):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Malformed token claims",
        )
    return AuthenticatedUser(username=sub, role=role)


def get_settings() -> Settings:
    return Settings()


def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthenticatedUser:
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer token",
        )
    return decode_token(credentials.credentials, settings, expected_type="access")


def require_admin(
    user: Annotated[AuthenticatedUser, Depends(get_current_user)],
) -> AuthenticatedUser:
    if user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin role required",
        )
    return user
