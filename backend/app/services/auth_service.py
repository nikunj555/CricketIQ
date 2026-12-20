"""Authentication business logic and FastAPI get_current_user dependency."""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from backend.app.core.config import settings
from backend.app.core.security import (
    create_access_token,
    decode_access_token,
    generate_otp,
    hash_otp,
    hash_password,
    rate_limiter,
    validate_jklu_email,
    validate_password_policy,
    verify_otp_hash,
    verify_password,
)
from backend.app.repositories.user_repository import user_repo
from backend.app.schemas.auth import UserPublic
from backend.app.services.email_service import is_email_configured, send_otp_email

logger = logging.getLogger(__name__)

_bearer = HTTPBearer(auto_error=False)
_OTP_TTL_SEC = 600
_OTP_MAX_ATTEMPTS = 5
_INVALID_LOGIN_MSG = "Invalid email or password"

# Test-only in-memory store for dev OTP inspection (NEVER used in production)
_dev_last_otp: Dict[str, str] = {}


def _ts_to_iso(ts: Any) -> Optional[str]:
    if ts is None:
        return None
    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc).isoformat()
    except Exception:
        return str(ts)


def to_public_user(user: Dict[str, Any]) -> UserPublic:
    return UserPublic(
        id=str(user["id"]),
        email=str(user["email"]),
        full_name=str(user["full_name"]),
        roll_no=user.get("roll_no"),
        is_verified=bool(user.get("is_verified")),
        created_at=_ts_to_iso(user.get("created_at")),
        last_login_at=_ts_to_iso(user.get("last_login_at")),
    )


def get_dev_last_otp(email: str) -> Optional[str]:
    if settings.ENV == "production":
        return None
    return _dev_last_otp.get(email.strip().lower())


def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
) -> Dict[str, Any]:
    if credentials is None or credentials.scheme.lower() != "bearer" or not credentials.credentials:
        raise HTTPException(status_code=401, detail="Authentication required.")
    payload = decode_access_token(credentials.credentials)
    user_id = payload.get("sub")
    token_ver = payload.get("tv")
    if not user_id:
        raise HTTPException(status_code=401, detail="Invalid authentication token.")
    user = user_repo.get_user_by_id(str(user_id))
    if not user or not user.get("is_verified"):
        raise HTTPException(status_code=401, detail="Invalid authentication token.")
    if int(user.get("token_version") or 0) != int(token_ver if token_ver is not None else -1):
        raise HTTPException(status_code=401, detail="Your session expired. Please sign in again.")
    return user


def resolve_user_from_token_str(token: Optional[str]) -> Optional[Dict[str, Any]]:
    """Used by WebSocket endpoints where Authorization headers cannot be attached."""
    if not token:
        return None
    try:
        payload = decode_access_token(token)
        uid = payload.get("sub")
        tv = payload.get("tv")
        if not uid:
            return None
        user = user_repo.get_user_by_id(str(uid))
        if not user or not user.get("is_verified"):
            return None
        if int(user.get("token_version") or 0) != int(tv if tv is not None else -1):
            return None
        return user
    except Exception:
        return None


def _ensure_email_or_dev() -> None:
    if settings.ENV == "production" and not is_email_configured():
        raise HTTPException(status_code=503, detail="Email service not configured.")


def _issue_and_send_otp(email: str, purpose: str, background_tasks=None) -> str:
    code = generate_otp()
    code_h = hash_otp(email, purpose, code)
    user_repo.create_otp(email, purpose, code_h, ttl_sec=_OTP_TTL_SEC)
    if settings.ENV != "production":
        _dev_last_otp[email.strip().lower()] = code
    if background_tasks is not None:
        background_tasks.add_task(send_otp_email, email, code, purpose)
    else:
        send_otp_email(email, code, purpose)
    return code


def signup(full_name: str, raw_email: str, password: str, roll_no: Optional[str], ip: str, background_tasks=None) -> str:
    # Rate limit sign-up: 5 per hour per IP
    allowed, retry = rate_limiter.check(f"signup_ip:{ip}", limit=5, window_sec=3600)
    if not allowed:
        raise HTTPException(status_code=429, detail="Too many sign-up requests. Please try again later.", headers={"Retry-After": str(retry)})
    rate_limiter.record(f"signup_ip:{ip}", window_sec=3600)

    ok, email, email_err = validate_jklu_email(raw_email)
    if not ok:
        raise HTTPException(status_code=400, detail=email_err)

    pw_err = validate_password_policy(password, email=email)
    if pw_err:
        raise HTTPException(status_code=400, detail=pw_err)

    _ensure_email_or_dev()

    # Rate limit OTP send: 3 per hour per email
    otp_allowed, otp_retry = rate_limiter.check(f"otp_email:{email}", limit=3, window_sec=3600)
    if not otp_allowed:
        raise HTTPException(status_code=429, detail="Too many verification codes requested. Please try again later.", headers={"Retry-After": str(otp_retry)})

    existing = user_repo.get_user_by_email(email)
    if existing and existing.get("is_verified"):
        # Do not reveal that the email is already registered
        return "If this email can be registered, a code was sent."

    pw_hash = hash_password(password)
    if existing:
        user_repo.update_unverified_user(email, full_name, pw_hash, roll_no)
    else:
        user_repo.create_user(email=email, full_name=full_name, password_hash=pw_hash, roll_no=roll_no, is_verified=False)

    rate_limiter.record(f"otp_email:{email}", window_sec=3600)
    _issue_and_send_otp(email, "verify", background_tasks=background_tasks)
    return "If this email can be registered, a code was sent."


def resend_code(raw_email: str, background_tasks=None) -> str:
    ok, email, email_err = validate_jklu_email(raw_email)
    if not ok:
        raise HTTPException(status_code=400, detail=email_err)
    _ensure_email_or_dev()

    otp_allowed, otp_retry = rate_limiter.check(f"otp_email:{email}", limit=3, window_sec=3600)
    if not otp_allowed:
        raise HTTPException(status_code=429, detail="Too many verification codes requested. Please try again later.", headers={"Retry-After": str(otp_retry)})

    existing = user_repo.get_user_by_email(email)
    if existing and not existing.get("is_verified"):
        rate_limiter.record(f"otp_email:{email}", window_sec=3600)
        _issue_and_send_otp(email, "verify", background_tasks=background_tasks)
    return "If this email can be verified, a new code was sent."


def _check_and_consume_otp(email: str, purpose: str, code: str) -> None:
    otp = user_repo.get_latest_otp(email, purpose)
    if not otp:
        raise HTTPException(status_code=400, detail="Invalid or expired verification code.")
    if otp.get("used_at") is not None:
        raise HTTPException(status_code=400, detail="This verification code has already been used.")
    if int(time.time()) > int(otp["expires_at"]):
        raise HTTPException(status_code=400, detail="Verification code has expired. Please request a new one.")
    if int(otp.get("attempts") or 0) >= _OTP_MAX_ATTEMPTS:
        raise HTTPException(status_code=429, detail="Too many incorrect attempts. Please request a new code.")
    if not verify_otp_hash(email, purpose, code, otp["code_hash"]):
        attempts = user_repo.increment_otp_attempts(otp["id"])
        if attempts >= _OTP_MAX_ATTEMPTS:
            raise HTTPException(status_code=429, detail="Too many incorrect attempts. Please request a new code.")
        raise HTTPException(status_code=400, detail="Invalid or expired verification code.")
    user_repo.mark_otp_used(otp["id"])


def verify_email(raw_email: str, code: str) -> Dict[str, Any]:
    ok, email, email_err = validate_jklu_email(raw_email)
    if not ok:
        raise HTTPException(status_code=400, detail=email_err)
    _check_and_consume_otp(email, "verify", code)
    user = user_repo.mark_verified(email)
    if not user:
        raise HTTPException(status_code=400, detail="Invalid or expired verification code.")
    user_repo.update_last_login(user["id"])
    user["last_login_at"] = int(time.time())
    token = create_access_token(user["id"], user["email"], user["token_version"])
    return {"access_token": token, "token_type": "bearer", "user": to_public_user(user)}


def login(raw_email: str, password: str, ip: str) -> Dict[str, Any]:
    ok, email, _ = validate_jklu_email(raw_email)
    if not ok:
        raise HTTPException(status_code=401, detail=_INVALID_LOGIN_MSG)

    rl_key = f"login_fail:{email}:{ip}"
    allowed, retry = rate_limiter.check(rl_key, limit=5, window_sec=900)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Too many failed sign-in attempts. Please wait 15 minutes.",
            headers={"Retry-After": str(retry)},
        )

    user = user_repo.get_user_by_email(email)
    if not user or not verify_password(password, user["password_hash"]):
        rate_limiter.record(rl_key, window_sec=900)
        raise HTTPException(status_code=401, detail=_INVALID_LOGIN_MSG)

    if not user.get("is_verified"):
        raise HTTPException(status_code=403, detail="email_not_verified")

    rate_limiter.reset(rl_key)
    user_repo.update_last_login(user["id"])
    user["last_login_at"] = int(time.time())
    token = create_access_token(user["id"], user["email"], user["token_version"])
    return {"access_token": token, "token_type": "bearer", "user": to_public_user(user)}


def forgot_password(raw_email: str, background_tasks=None) -> str:
    ok, email, _ = validate_jklu_email(raw_email)
    if not ok:
        return "If an account exists for that email, a reset code was sent."
    _ensure_email_or_dev()
    otp_allowed, otp_retry = rate_limiter.check(f"otp_email:{email}", limit=3, window_sec=3600)
    if not otp_allowed:
        raise HTTPException(status_code=429, detail="Too many codes requested. Please try again later.", headers={"Retry-After": str(otp_retry)})

    existing = user_repo.get_user_by_email(email)
    if existing and existing.get("is_verified"):
        rate_limiter.record(f"otp_email:{email}", window_sec=3600)
        _issue_and_send_otp(email, "reset", background_tasks=background_tasks)
    return "If an account exists for that email, a reset code was sent."


def reset_password(raw_email: str, code: str, new_password: str) -> str:
    ok, email, email_err = validate_jklu_email(raw_email)
    if not ok:
        raise HTTPException(status_code=400, detail=email_err)
    pw_err = validate_password_policy(new_password, email=email)
    if pw_err:
        raise HTTPException(status_code=400, detail=pw_err)
    _check_and_consume_otp(email, "reset", code)
    user = user_repo.get_user_by_email(email)
    if not user:
        raise HTTPException(status_code=400, detail="Invalid or expired verification code.")
    user_repo.update_password_and_bump_version(user["id"], hash_password(new_password))
    return "Password reset successfully. Please sign in with your new password."


def change_password(user: Dict[str, Any], old_password: str, new_password: str) -> str:
    if not verify_password(old_password, user["password_hash"]):
        raise HTTPException(status_code=400, detail="Current password is incorrect.")
    pw_err = validate_password_policy(new_password, email=user["email"])
    if pw_err:
        raise HTTPException(status_code=400, detail=pw_err)
    user_repo.update_password_and_bump_version(user["id"], hash_password(new_password))
    return "Password updated successfully. Please sign in again."


def get_client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"
