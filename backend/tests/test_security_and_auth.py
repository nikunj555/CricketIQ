"""Comprehensive security (S1-S9) and JKLU-only authentication tests (section 3.8)."""

from __future__ import annotations

import io
import time
import jwt
import pytest
from fastapi.testclient import TestClient

from backend.app.core.config import settings
from backend.app.core.security import (
    create_access_token,
    ensure_jwt_secret,
    hash_otp,
    rate_limiter,
    validate_jklu_email,
    validate_password_policy,
)
from backend.app.main import app
from backend.app.repositories.session_repository import session_repo
from backend.app.repositories.user_repository import user_repo
from backend.app.services import auth_service


client = TestClient(app)


@pytest.fixture(autouse=True)
def _reset_rate_limits():
    rate_limiter.clear_all()
    yield
    rate_limiter.clear_all()


def _create_verified_user(email: str, password: str = "Cricket123", name: str = "Test Batter") -> dict:
    """Sign up, verify via dev OTP, and return {token, user, headers}."""
    r1 = client.post("/api/auth/signup", json={
        "full_name": name,
        "email": email,
        "password": password,
        "roll_no": "2023BTECH001",
    })
    assert r1.status_code == 202, r1.text
    otp_resp = client.get("/api/auth/dev-otp", params={"email": email})
    assert otp_resp.status_code == 200, otp_resp.text
    code = otp_resp.json()["code"]
    r2 = client.post("/api/auth/verify-email", json={"email": email, "code": code})
    assert r2.status_code == 200, r2.text
    data = r2.json()
    return {
        "token": data["access_token"],
        "user": data["user"],
        "headers": {"Authorization": f"Bearer {data['access_token']}"},
    }


# ------------------------------------------------------------------ Security S1-S9
def test_s1_db_not_downloadable_and_outside_public():
    resp = client.get("/videos/cricketiq.db")
    assert resp.status_code == 404
    db_resolved = settings.DB_PATH.resolve()
    assert not db_resolved.is_relative_to(settings.PUBLIC_DIR.resolve())


def test_s4_debug_endpoints_disabled_by_default():
    assert settings.ENABLE_DEBUG_ENDPOINTS is False
    # Without auth -> 401; with auth -> 404 because disabled
    u = _create_verified_user(f"s4_{int(time.time()*1000)}@jklu.edu.in")
    r_post = client.post(
        "/api/video/debug",
        headers=u["headers"],
        files={"file": ("clip.mp4", b"fake", "video/mp4")},
    )
    assert r_post.status_code == 404
    r_get = client.get("/api/video/debug/nonexistent", headers=u["headers"])
    assert r_get.status_code == 404


def test_s8_protected_routes_require_auth():
    for path in [
        "/api/sessions",
        "/api/progress/summary",
        "/api/evaluation/report",
        "/api/comparison/references",
        "/api/shots",
        "/api/auth/me",
    ]:
        r = client.get(path)
        assert r.status_code == 401, f"Expected 401 for {path}, got {r.status_code}"

    # Unauthenticated root alias API routes must not leak JSON (either 404 or SPA HTML)
    root_alias = client.get("/sessions")
    if root_alias.status_code == 200:
        assert "text/html" in root_alias.headers.get("content-type", "")
    else:
        assert root_alias.status_code in (401, 404)


def test_s3_path_traversal_and_glob_blocked():
    u = _create_verified_user(f"s3_{int(time.time()*1000)}@jklu.edu.in")
    for bad in ["*mp4", "test..mp4", "a*b.mp4"]:
        r = client.get(f"/api/video/original/{bad}", headers=u["headers"])
        assert r.status_code in (400, 404)


def test_s6_upload_size_limit_streaming(monkeypatch):
    monkeypatch.setattr(settings, "MAX_UPLOAD_SIZE_MB", 1)
    u = _create_verified_user(f"s6_{int(time.time()*1000)}@jklu.edu.in")
    oversized = io.BytesIO(b"\x00" * (2 * 1024 * 1024))
    r = client.post(
        "/api/video/inspect-strikers",
        headers=u["headers"],
        files={"file": ("big.mp4", oversized, "video/mp4")},
    )
    # 503 is allowed if pose landmarker isn't loaded in unit test env; otherwise must be 413
    assert r.status_code in (413, 503)


def test_health_stays_public():
    r = client.get("/api/health")
    assert r.status_code == 200


# ------------------------------------------------------------------ Email domain rules
@pytest.mark.parametrize("bad_email", [
    "user@gmail.com",
    "user@jklu.edu.in.evil.com",
    "user@evil.com",
    "user@jklu.edu.in@evil.com",
    "user@sub.jklu.edu.in",
    "user@jklu.edu",
    "user @jklu.edu.in",
    "us\u0435r@jklu.edu.in",  # Cyrillic 'е'
    "",
    "notanemail",
])
def test_invalid_jklu_emails_rejected(bad_email: str):
    ok, _, err = validate_jklu_email(bad_email)
    assert not ok
    assert err


@pytest.mark.parametrize("good_email", [
    "student@jklu.edu.in",
    "  STUDENT.2024@JKLU.EDU.IN  ",
    "faculty+cricket@jklu.edu.in",
])
def test_valid_jklu_emails_accepted(good_email: str):
    ok, norm, err = validate_jklu_email(good_email)
    assert ok, err
    assert norm.endswith("@jklu.edu.in")


# ------------------------------------------------------------------ Password policy
@pytest.mark.parametrize("pw,email,should_pass", [
    ("short1", "a@jklu.edu.in", False),
    ("allletters", "a@jklu.edu.in", False),
    ("12345678", "a@jklu.edu.in", False),
    ("a@jklu.edu.in", "a@jklu.edu.in", False),
    ("x" * 73, "a@jklu.edu.in", False),
    ("ValidPass1", "a@jklu.edu.in", True),
])
def test_password_policy(pw: str, email: str, should_pass: bool):
    err = validate_password_policy(pw, email)
    assert (err is None) is should_pass


# ------------------------------------------------------------------ Auth flows & OTP
def test_signup_rejects_non_jklu_and_login_before_verify():
    r_bad = client.post("/api/auth/signup", json={
        "full_name": "Outsider",
        "email": "outsider@gmail.com",
        "password": "Password1",
    })
    assert r_bad.status_code == 400

    email = f"unver_{int(time.time()*1000)}@jklu.edu.in"
    r_ok = client.post("/api/auth/signup", json={
        "full_name": "New Student",
        "email": email,
        "password": "Password1",
    })
    assert r_ok.status_code == 202

    # Generic response for duplicate signup
    r_dup = client.post("/api/auth/signup", json={
        "full_name": "New Student",
        "email": email,
        "password": "Password1",
    })
    assert r_dup.status_code == 202
    assert r_dup.json()["message"] == r_ok.json()["message"]

    # Login before verification -> 403 email_not_verified
    r_login = client.post("/api/auth/login", json={"email": email, "password": "Password1"})
    assert r_login.status_code == 403
    assert "email_not_verified" in r_login.text


def test_otp_lockout_and_reuse():
    email = f"otp_{int(time.time()*1000)}@jklu.edu.in"
    client.post("/api/auth/signup", json={
        "full_name": "OTP User",
        "email": email,
        "password": "Password1",
    })
    code = client.get("/api/auth/dev-otp", params={"email": email}).json()["code"]
    wrong = "000000" if code != "000000" else "999999"

    # 5 wrong attempts lock out the OTP (400 or 429)
    for _ in range(5):
        r = client.post("/api/auth/verify-email", json={"email": email, "code": wrong})
        assert r.status_code in (400, 429)

    # Even the right code fails now because max attempts exceeded
    r_after = client.post("/api/auth/verify-email", json={"email": email, "code": code})
    assert r_after.status_code in (400, 429)


def test_otp_single_use_and_reset_invalidates_token():
    email = f"rst_{int(time.time()*1000)}@jklu.edu.in"
    u = _create_verified_user(email, "Password1")
    old_headers = u["headers"]

    # Code reuse rejected
    code = client.get("/api/auth/dev-otp", params={"email": email}).json()["code"]
    assert client.post("/api/auth/verify-email", json={"email": email, "code": code}).status_code == 400

    # Valid /me with current token
    assert client.get("/api/auth/me", headers=old_headers).status_code == 200

    # Forgot + reset password bumps token_version
    assert client.post("/api/auth/forgot-password", json={"email": email}).status_code == 202
    reset_code = client.get("/api/auth/dev-otp", params={"email": email}).json()["code"]
    r_reset = client.post("/api/auth/reset-password", json={
        "email": email,
        "code": reset_code,
        "new_password": "NewPassword2",
    })
    assert r_reset.status_code == 200

    # Old JWT must now be rejected (token_version bumped)
    assert client.get("/api/auth/me", headers=old_headers).status_code == 401

    # New password works
    r_login = client.post("/api/auth/login", json={"email": email, "password": "NewPassword2"})
    assert r_login.status_code == 200


def test_tampered_and_expired_jwt_rejected():
    email = f"jwt_{int(time.time()*1000)}@jklu.edu.in"
    u = _create_verified_user(email)
    tampered = u["token"][:-4] + "XXXX"
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {tampered}"}).status_code == 401

    expired = jwt.encode(
        {"sub": u["user"]["id"], "email": email, "tv": 1, "iat": 1000, "exp": 2000},
        ensure_jwt_secret(),
        algorithm="HS256",
    )
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {expired}"}).status_code == 401


def test_login_rate_limit_and_generic_error():
    email = f"rl_{int(time.time()*1000)}@jklu.edu.in"
    _create_verified_user(email, "Password1")
    for i in range(5):
        r = client.post("/api/auth/login", json={"email": email, "password": "WrongPassword1"})
        assert r.status_code == 401
        assert r.json()["detail"] == "Invalid email or password"
    r6 = client.post("/api/auth/login", json={"email": email, "password": "WrongPassword1"})
    assert r6.status_code == 429
    assert "Retry-After" in r6.headers


def test_dev_otp_disabled_in_production(monkeypatch):
    monkeypatch.setattr(settings, "ENV", "production")
    r = client.get("/api/auth/dev-otp", params={"email": "anyone@jklu.edu.in"})
    assert r.status_code == 404


# ------------------------------------------------------------------ Cross-user isolation (3.4)
def test_cross_user_session_isolation():
    ts = int(time.time() * 1000)
    ua = _create_verified_user(f"usera_{ts}@jklu.edu.in", name="User A")
    ub = _create_verified_user(f"userb_{ts}@jklu.edu.in", name="User B")

    sid = f"iso_{ts}"
    session_repo.create_session(
        session_id=sid,
        video_filename="a_clip.mp4",
        original_path="",
        shot_type="Cover Drive",
        user_id=ua["user"]["id"],
    )

    # User A can see it
    assert client.get(f"/api/sessions/{sid}", headers=ua["headers"]).status_code == 200
    assert any(s["session_id"] == sid for s in client.get("/api/sessions", headers=ua["headers"]).json()["sessions"])

    # User B cannot read, list, confirm, delete, reanalyse, or check status (all 404 or empty)
    assert client.get(f"/api/sessions/{sid}", headers=ub["headers"]).status_code == 404
    assert not any(s["session_id"] == sid for s in client.get("/api/sessions", headers=ub["headers"]).json()["sessions"])
    assert client.get(f"/api/video/status/{sid}", headers=ub["headers"]).status_code == 404
    assert client.get(f"/api/analysis/{sid}", headers=ub["headers"]).status_code == 404
    assert client.post(f"/api/analysis/{sid}/reanalyze", json={"shot_type": "Pull Shot"}, headers=ub["headers"]).status_code == 404
    assert client.delete(f"/api/sessions/{sid}", headers=ub["headers"]).status_code == 404
    assert client.get("/api/progress/summary", headers=ub["headers"]).json()["completed_sessions"] == 0


# ------------------------------------------------------------------ Brevo HTTPS email tests
def test_brevo_email_success_logs_only_status(monkeypatch, caplog):
    from unittest.mock import MagicMock, patch
    from backend.app.services import email_service

    secret_key = "xkeysib-SUPER_SECRET_TEST_KEY_12345"
    otp_code = "654321"
    monkeypatch.setattr(settings, "ENV", "production")
    monkeypatch.setattr(settings, "EMAIL_PROVIDER", "brevo")
    monkeypatch.setattr(settings, "BREVO_API_KEY", secret_key)
    monkeypatch.setattr(settings, "MAIL_FROM_EMAIL", "sender@example.com")
    monkeypatch.setattr(settings, "MAIL_FROM_NAME", "CricketIQ")

    mock_resp = MagicMock(status_code=201, text='{"messageId":"abc-123"}')
    with patch.object(email_service.requests, "post", return_value=mock_resp) as mock_post:
        with caplog.at_level("INFO"):
            ok = email_service.send_otp_email("student@jklu.edu.in", otp_code, "verify")

    assert ok is True
    assert mock_post.call_count == 1
    assert mock_post.call_args.args[0] == email_service.BREVO_API_URL
    assert mock_post.call_args.kwargs["headers"]["api-key"] == secret_key
    assert mock_post.call_args.kwargs["timeout"] == 10
    logs = caplog.text
    assert "201" in logs
    assert secret_key not in logs
    assert otp_code not in logs
    assert "messageId" not in logs


def test_brevo_email_4xx_no_retry_and_5xx_retries_once(monkeypatch, caplog):
    from unittest.mock import MagicMock, patch
    from backend.app.services import email_service

    secret_key = "xkeysib-ANOTHER_SECRET_999"
    monkeypatch.setattr(settings, "ENV", "production")
    monkeypatch.setattr(settings, "EMAIL_PROVIDER", "brevo")
    monkeypatch.setattr(settings, "BREVO_API_KEY", secret_key)
    monkeypatch.setattr(settings, "MAIL_FROM_EMAIL", "sender@example.com")
    monkeypatch.setattr(email_service.time, "sleep", lambda _: None)

    # 400 client error -> no retry (1 attempt)
    with patch.object(email_service.requests, "post", return_value=MagicMock(status_code=400, text="bad")) as mp:
        with caplog.at_level("ERROR"):
            assert email_service.send_otp_email("a@jklu.edu.in", "111222", "verify") is False
        assert mp.call_count == 1

    # 500 server error -> 1 retry (2 attempts total)
    with patch.object(email_service.requests, "post", return_value=MagicMock(status_code=500, text="boom")) as mp:
        with caplog.at_level("ERROR"):
            assert email_service.send_otp_email("a@jklu.edu.in", "111222", "verify") is False
        assert mp.call_count == 2

    assert secret_key not in caplog.text
    assert "111222" not in caplog.text
    assert "boom" not in caplog.text


def test_brevo_email_timeout_retries_once(monkeypatch, caplog):
    from unittest.mock import patch
    import requests as req_mod
    from backend.app.services import email_service

    monkeypatch.setattr(settings, "ENV", "production")
    monkeypatch.setattr(settings, "EMAIL_PROVIDER", "brevo")
    monkeypatch.setattr(settings, "BREVO_API_KEY", "xkeysib-TIMEOUT_KEY")
    monkeypatch.setattr(settings, "MAIL_FROM_EMAIL", "sender@example.com")
    monkeypatch.setattr(email_service.time, "sleep", lambda _: None)

    with patch.object(email_service.requests, "post", side_effect=req_mod.Timeout("timed out")) as mp:
        with caplog.at_level("ERROR"):
            assert email_service.send_otp_email("a@jklu.edu.in", "333444", "reset") is False
    assert mp.call_count == 2
    assert "xkeysib-TIMEOUT_KEY" not in caplog.text
    assert "333444" not in caplog.text


def test_brevo_missing_key_in_production_returns_503(monkeypatch):
    monkeypatch.setattr(settings, "ENV", "production")
    monkeypatch.setattr(settings, "EMAIL_PROVIDER", "brevo")
    monkeypatch.setattr(settings, "BREVO_API_KEY", "")
    monkeypatch.setattr(settings, "MAIL_FROM_EMAIL", "")

    r = client.post("/api/auth/signup", json={
        "full_name": "Prod User",
        "email": f"prod_{int(time.time()*1000)}@jklu.edu.in",
        "password": "Password1",
    })
    assert r.status_code == 503
    assert "Email service not configured" in r.text


def test_signup_still_returns_202_when_provider_fails(monkeypatch):
    from unittest.mock import MagicMock, patch
    from backend.app.services import email_service

    monkeypatch.setattr(settings, "ENV", "production")
    monkeypatch.setattr(settings, "JWT_SECRET", "test-production-jwt-secret-key-at-least-32-chars-long")
    monkeypatch.setattr(settings, "EMAIL_PROVIDER", "brevo")
    monkeypatch.setattr(settings, "BREVO_API_KEY", "xkeysib-FAKE_KEY")
    monkeypatch.setattr(settings, "MAIL_FROM_EMAIL", "sender@example.com")
    monkeypatch.setattr(email_service.time, "sleep", lambda _: None)

    with patch.object(email_service.requests, "post", return_value=MagicMock(status_code=502, text="down")):
        r = client.post("/api/auth/signup", json={
            "full_name": "Resilient User",
            "email": f"resil_{int(time.time()*1000)}@jklu.edu.in",
            "password": "Password1",
        })
    assert r.status_code == 202
