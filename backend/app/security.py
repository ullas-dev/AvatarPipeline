from __future__ import annotations

import base64
import hashlib
import hmac
import os
from datetime import timedelta
from typing import Optional

import jwt
from fastapi import Depends, Header, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from .db import utcnow
from .models import User

_SCRYPT = dict(n=2 ** 14, r=8, p=1, dklen=32)
_bearer = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(digest).decode()


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, salt_b64, digest_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        digest = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt_b64), **_SCRYPT)
        return hmac.compare_digest(digest, base64.b64decode(digest_b64))
    except Exception:
        return False


def create_access_token(user_id: str, secret: str, ttl_minutes: int) -> str:
    now = utcnow()
    payload = {"sub": user_id, "iat": now, "exp": now + timedelta(minutes=ttl_minutes), "typ": "access"}
    return jwt.encode(payload, secret, algorithm="HS256")


def decode_access_token(token: str, secret: str) -> Optional[str]:
    try:
        payload = jwt.decode(token, secret, algorithms=["HS256"], options={"require": ["exp", "sub"]})
        return payload["sub"] if payload.get("typ") == "access" else None
    except jwt.PyJWTError:
        return None


# ---------------- FastAPI dependencies ----------------
async def get_db(request: Request):
    async for s in request.app.state.db.session():
        yield s


async def current_user(request: Request,
                       creds: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
                       db: AsyncSession = Depends(get_db)) -> User:
    if creds is None or creds.scheme.lower() != "bearer":
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not authenticated",
                            headers={"WWW-Authenticate": "Bearer"})
    user_id = decode_access_token(creds.credentials, request.app.state.settings.app_secret_key)
    user = await db.get(User, user_id) if user_id else None
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired token",
                            headers={"WWW-Authenticate": "Bearer"})
    request.state.user_id = user.id
    return user


async def admin_user(user: User = Depends(current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Administrator access required")
    return user


async def internal_caller(request: Request, x_internal_token: str = Header(default="")):
    expected = request.app.state.settings.app_internal_token
    if not x_internal_token or not hmac.compare_digest(x_internal_token, expected):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Forbidden")
