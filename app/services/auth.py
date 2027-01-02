"""Neon Auth REST + JWKS verification, CSRF protection, and RBAC dependencies.

Follows CORRECTIONS.md #4: Neon Auth is the primary auth path (fallback to
4-6 seeded hashed-password demo accounts only if Neon Auth fails before Fri 2 Jan 2027 10:00 IST).
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import ssl
import time
from typing import Any
from urllib.parse import urlparse
import uuid

import certifi
from fastapi import Depends, HTTPException, Request, status
import httpx
import jwt
from jwt import PyJWKClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.domain.constants import UserRole
from app.models import AppUser

SESSION_COOKIE_NAME = "tarnfield_session"
CSRF_COOKIE_NAME = "tarnfield_csrf"
SESSION_TTL_SECONDS = 3600  # 60 minutes (exceeds 30-min minimum)
APP_SESSION_ISSUER = "tarnfield-app"

_jwks_client: PyJWKClient | None = None
_jwks_client_url: str | None = None
_jwks_client_created_at: float = 0.0
_JWKS_CACHE_TTL_SECONDS = 900  # 15 minutes per PRD 10.2


def _get_jwks_client() -> PyJWKClient:
    global _jwks_client, _jwks_client_url, _jwks_client_created_at
    settings = get_settings()
    if not settings.neon_auth_jwks_url:
        raise RuntimeError("NEON_AUTH_JWKS_URL is not set.")
    now = time.monotonic()
    if (
        _jwks_client is None
        or _jwks_client_url != settings.neon_auth_jwks_url
        or (now - _jwks_client_created_at) >= _JWKS_CACHE_TTL_SECONDS
    ):
        ssl_context = ssl.create_default_context(cafile=certifi.where())
        _jwks_client = PyJWKClient(
            settings.neon_auth_jwks_url,
            cache_jwk_set=True,
            lifespan=_JWKS_CACHE_TTL_SECONDS,
            timeout=45,
            ssl_context=ssl_context,
        )
        _jwks_client_url = settings.neon_auth_jwks_url
        _jwks_client_created_at = now
    return _jwks_client


def _auth_origin() -> str:
    parsed = urlparse(get_settings().neon_auth_base_url)
    return f"{parsed.scheme}://{parsed.netloc}"


def create_app_session_token(
    *,
    user_id: str,
    neon_sub: str,
    email: str,
    real_admin_id: str | None = None,
    real_admin_email: str | None = None,
    real_admin_sub: str | None = None,
) -> str:
    """Create a 60-minute signed app session JWT after Neon Auth verifies credentials."""
    secret = get_settings().app_session_secret
    if not secret:
        raise RuntimeError("APP_SESSION_SECRET must be set to issue session tokens.")
    now_ts = int(time.time())
    payload: dict[str, Any] = {
        "iss": APP_SESSION_ISSUER,
        "sub": neon_sub or user_id,
        "uid": user_id,
        "email": email.lower(),
        "iat": now_ts,
        "exp": now_ts + SESSION_TTL_SECONDS,
    }
    if real_admin_id:
        payload["real_admin_id"] = real_admin_id
        payload["real_admin_email"] = (real_admin_email or "").lower()
        payload["real_admin_sub"] = real_admin_sub or real_admin_id
    return jwt.encode(payload, secret, algorithm="HS256")


def verify_neon_auth_jwt(token: str) -> dict[str, Any]:
    """Verify EdDSA JWT from Neon Auth against branch JWKS."""
    jwks = _get_jwks_client()
    signing_key = jwks.get_signing_key_from_jwt(token)
    origin = _auth_origin()
    return jwt.decode(
        token,
        signing_key.key,
        algorithms=["EdDSA", "RS256"],
        issuer=origin,
        audience=origin,
    )


def verify_any_session_token(token: str) -> dict[str, Any]:
    """Verify either our 60-min HS256 app session token or a Neon Auth EdDSA/RS256 JWT."""
    secret = get_settings().app_session_secret
    try:
        header = jwt.get_unverified_header(token)
    except Exception as exc:
        raise jwt.InvalidTokenError("Malformed token") from exc
    if header.get("alg") == "HS256" and secret:
        return jwt.decode(token, secret, algorithms=["HS256"], issuer=APP_SESSION_ISSUER)
    return verify_neon_auth_jwt(token)


async def neon_auth_sign_in(email: str, password: str) -> tuple[str, dict[str, Any]]:
    """Sign in via Neon Auth REST endpoint and return (jwt_token, user_dict)."""
    settings = get_settings()
    if not settings.neon_auth_base_url:
        raise HTTPException(status_code=503, detail="Neon Auth is not configured.")
    origin = settings.app_base_url
    async with httpx.AsyncClient(timeout=45.0) as client:
        try:
            resp = await client.post(
                f"{settings.neon_auth_base_url}/sign-in/email",
                json={"email": email, "password": password},
                headers={"Origin": origin, "Content-Type": "application/json"},
            )
        except httpx.TimeoutException as exc:
            raise HTTPException(
                status_code=504,
                detail="Sign-in timed out while reaching the authentication service. Please try again.",
            ) from exc
        except httpx.RequestError as exc:
            raise HTTPException(
                status_code=502,
                detail="Could not reach the authentication service. Please check your connection and try again.",
            ) from exc
        if resp.status_code != 200:
            raise HTTPException(status_code=401, detail="Invalid email or password.")
        data = resp.json()
        token = resp.headers.get("set-auth-jwt")
        if not token:
            try:
                token_resp = await client.get(
                    f"{settings.neon_auth_base_url}/token",
                    headers={"Origin": origin},
                    cookies=resp.cookies,
                )
            except httpx.TimeoutException as exc:
                raise HTTPException(
                    status_code=504,
                    detail="Sign-in timed out while completing your session. Please try again.",
                ) from exc
            if token_resp.status_code == 200:
                token = token_resp.json().get("token")
        if not token:
            raise HTTPException(status_code=502, detail="Auth service did not return a JWT.")
        return token, data.get("user") or {}


def generate_csrf_token(subject: str) -> str:
    secret = get_settings().app_session_secret
    if not secret:
        # Ephemeral fallback for local dev only if APP_SESSION_SECRET unset
        raise RuntimeError("APP_SESSION_SECRET must be set to sign CSRF tokens.")
    nonce = secrets.token_hex(16)
    msg = f"{subject}:{nonce}".encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return f"{nonce}.{sig}"


def verify_csrf_token(token: str | None, cookie_token: str | None) -> bool:
    if not token or not cookie_token:
        return False
    return hmac.compare_digest(token, cookie_token)


def get_current_user(
    request: Request,
    db: Session = Depends(get_db),
) -> AppUser:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        auth_header = request.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Your session has expired. Please sign in again.",
        )

    try:
        claims = verify_any_session_token(token)
    except jwt.ExpiredSignatureError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Your session has expired. Please sign in again.",
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Your session has expired. Please sign in again.",
        ) from exc

    uid = claims.get("uid")
    sub = claims.get("sub")
    email = claims.get("email")
    user = None
    if uid:
        try:
            user = db.get(AppUser, uuid.UUID(str(uid)))
        except Exception:
            user = None
    if user is None and sub:
        user = db.execute(select(AppUser).where(AppUser.neon_auth_user_id == str(sub))).scalar_one_or_none()
    if user is None and email:
        user = db.execute(select(AppUser).where(AppUser.email == str(email).lower())).scalar_one_or_none()
        if user is not None and sub and not user.neon_auth_user_id:
            user.neon_auth_user_id = str(sub)
            db.commit()
    if user is None or not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="User is not provisioned or inactive.")

    claim_admin_id = claims.get("real_admin_id")
    if claim_admin_id:
        request.state.real_admin_id = str(claim_admin_id)
        request.state.real_admin_email = str(claims.get("real_admin_email") or "")
        request.state.real_admin_sub = str(claims.get("real_admin_sub") or claim_admin_id)
        request.state.is_impersonating = str(claim_admin_id) != str(user.id)
        request.state.can_switch_roles = True
    elif user.role == UserRole.ADMIN.value:
        request.state.real_admin_id = str(user.id)
        request.state.real_admin_email = user.email
        request.state.real_admin_sub = user.neon_auth_user_id or str(user.id)
        request.state.is_impersonating = False
        request.state.can_switch_roles = True
    else:
        request.state.real_admin_id = None
        request.state.real_admin_email = ""
        request.state.real_admin_sub = ""
        request.state.is_impersonating = False
        request.state.can_switch_roles = False
    return user


def require_roles(*allowed_roles: UserRole):
    allowed = {r.value for r in allowed_roles}

    def _checker(user: AppUser = Depends(get_current_user)) -> AppUser:
        if user.role not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Role {user.role} is not permitted for this action.",
            )
        return user

    return _checker


async def require_csrf(request: Request) -> None:
    if request.method in {"POST", "PATCH", "PUT", "DELETE"}:
        cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
        token = request.headers.get("x-csrf-token")
        if not token:
            ctype = request.headers.get("content-type", "")
            if "application/x-www-form-urlencoded" in ctype or "multipart/form-data" in ctype:
                form = await request.form()
                raw = form.get("csrf_token")
                token = str(raw) if raw is not None else None
        if not verify_csrf_token(token, cookie_token):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid CSRF token.")
