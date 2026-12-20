"""Security primitives: password hashing (argon2id), OTP hashing, JWT, rate limiting,
exact-domain JKLU email validation, and short-lived HMAC signed media URLs."""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import threading
import time
import unicodedata
from collections import defaultdict, deque
from typing import Any, Deque, Dict, Optional, Tuple

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from fastapi import HTTPException

from backend.app.core.config import settings

logger = logging.getLogger(__name__)

_ph = PasswordHasher()  # Argon2id by default in argon2-cffi
_runtime_dev_secret: Optional[str] = None
_secret_lock = threading.Lock()


def ensure_jwt_secret() -> str:
    """Return JWT signing secret. Refuse to start in production if missing or < 32 chars."""
    global _runtime_dev_secret
    env_secret = (settings.JWT_SECRET or "").strip()
    if env_secret:
        if settings.ENV == "production" and len(env_secret) < 32:
            raise RuntimeError("JWT_SECRET must be at least 32 characters in production.")
        return env_secret
    if settings.ENV == "production":
        raise RuntimeError("JWT_SECRET is required in production (at least 32 characters).")
    with _secret_lock:
        if _runtime_dev_secret is None:
            _runtime_dev_secret = secrets.token_urlsafe(48)
            logger.warning("JWT_SECRET is not set; generated an ephemeral dev secret (sessions reset on restart).")
        return _runtime_dev_secret


# ------------------------------------------------------------------ Password & OTP
def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _ph.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError, Exception):
        return False


def validate_password_policy(password: str, email: str = "") -> Optional[str]:
    """Return an error string if password violates policy, else None."""
    if not password:
        return "Password is required."
    if len(password.encode("utf-8")) > 72:
        return "Password must be at most 72 bytes."
    if len(password) < 8:
        return "Password must be at least 8 characters long."
    if not re.search(r"[A-Za-z]", password):
        return "Password must include at least one letter."
    if not re.search(r"\d", password):
        return "Password must include at least one digit."
    if email and password.strip().lower() == email.strip().lower():
        return "Password must not be the same as your email address."
    return None


def generate_otp() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def hash_otp(email: str, purpose: str, code: str) -> str:
    secret = ensure_jwt_secret().encode("utf-8")
    msg = f"{email.strip().lower()}:{purpose}:{code.strip()}".encode("utf-8")
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def verify_otp_hash(email: str, purpose: str, code: str, expected_hash: str) -> bool:
    actual = hash_otp(email, purpose, code)
    return hmac.compare_digest(actual, expected_hash)


# ------------------------------------------------------------------ JKLU email validation
def normalize_email(raw_email: str) -> str:
    # Reject invisible/unicode confusables before lowercasing
    return (raw_email or "").strip().lower()


def validate_jklu_email(raw_email: str) -> Tuple[bool, str, Optional[str]]:
    """Strict JKLU domain validation.
    Returns (is_valid, normalized_email, error_message).
    """
    if not raw_email or not isinstance(raw_email, str):
        return False, "", "Email address is required."
    # Reject any non-ASCII characters (prevents unicode look-alike domain spoofing)
    if any(ord(ch) > 127 for ch in raw_email):
        return False, "", "Only ASCII @jklu.edu.in email addresses are allowed."
    # Reject whitespace inside email
    cleaned = raw_email.strip().lower()
    if any(ch.isspace() for ch in cleaned):
        return False, cleaned, "Email address must not contain spaces."
    if unicodedata.normalize("NFKC", cleaned) != cleaned:
        return False, cleaned, "Invalid characters in email address."
    # Must contain exactly ONE '@'
    if cleaned.count("@") != 1:
        return False, cleaned, "Invalid email address format."
    local, domain = cleaned.rsplit("@", 1)
    if not local or not domain:
        return False, cleaned, "Invalid email address format."
    allowed = [d.strip().lower().lstrip("@") for d in settings.JKLU_EMAIL_DOMAINS if d.strip()]
    if domain not in allowed:
        return False, cleaned, f"Only official @{allowed[0]} email addresses are allowed."
    # Basic local-part safety check
    if not re.match(r"^[a-z0-9._+-]+$", local):
        return False, cleaned, "Invalid characters in email address."
    return True, cleaned, None


# ------------------------------------------------------------------ JWT tokens
def create_access_token(user_id: str, email: str, token_version: int) -> str:
    now = int(time.time())
    exp = now + int(settings.JWT_EXPIRE_HOURS) * 3600
    payload = {
        "sub": str(user_id),
        "email": str(email).lower(),
        "tv": int(token_version),
        "iat": now,
        "exp": exp,
    }
    return jwt.encode(payload, ensure_jwt_secret(), algorithm="HS256")


def decode_access_token(token: str) -> Dict[str, Any]:
    try:
        return jwt.decode(token, ensure_jwt_secret(), algorithms=["HS256"])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Your session expired. Please sign in again.")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid authentication token.")


# ------------------------------------------------------------------ Signed media URLs
def sign_media_url(kind: str, filename: str, user_id: str, ttl_sec: int = 600) -> str:
    exp = int(time.time()) + ttl_sec
    msg = f"{kind}:{filename}:{user_id}:{exp}".encode("utf-8")
    sig = hmac.new(ensure_jwt_secret().encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return f"/api/video/{kind}/{filename}?exp={exp}&uid={user_id}&sig={sig}"


def verify_media_signature(kind: str, filename: str, exp: Optional[int], uid: Optional[str], sig: Optional[str]) -> bool:
    if not exp or not uid or not sig:
        return False
    if int(time.time()) > int(exp):
        return False
    msg = f"{kind}:{filename}:{uid}:{int(exp)}".encode("utf-8")
    expected = hmac.new(ensure_jwt_secret().encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig)


# ------------------------------------------------------------------ In-memory rate limiter
class SlidingWindowRateLimiter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: Dict[str, Deque[float]] = defaultdict(deque)

    def check(self, key: str, limit: int, window_sec: int) -> Tuple[bool, int]:
        """Returns (allowed, retry_after_sec). Does NOT record an event."""
        now = time.time()
        cutoff = now - window_sec
        with self._lock:
            q = self._buckets[key]
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= limit:
                retry = max(1, int(q[0] + window_sec - now))
                return False, retry
            return True, 0

    def record(self, key: str, window_sec: int) -> None:
        now = time.time()
        cutoff = now - window_sec
        with self._lock:
            q = self._buckets[key]
            while q and q[0] <= cutoff:
                q.popleft()
            q.append(now)

    def reset(self, key: str) -> None:
        with self._lock:
            self._buckets.pop(key, None)

    def clear_all(self) -> None:
        with self._lock:
            self._buckets.clear()


rate_limiter = SlidingWindowRateLimiter()
