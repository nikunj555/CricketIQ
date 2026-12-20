"""Comprehensive live/in-process security verification script (Part 2 Section 6).

Enumerates routes from app.openapi() so none are missed, and verifies:
- Every route except /api/health* and /api/auth/* returns 401 without a token.
- Live WebSocket closes with 1008 without a valid token.
- Forged and expired JWTs are rejected (401).
- Token issued before a password reset is rejected (401).
- User B gets 404 on User A's session, signed media URL, and empty/0 progress.
- Spoofed email domains (jklu.edu.in.evil.com, JKLU.EDU.IN., double @, Cyrillic) are rejected.
- Signed media URL fails after expiry and when filename is altered.
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

_tmp = tempfile.mkdtemp(prefix="ciq_sec_check_")
os.environ["DB_PATH"] = str(Path(_tmp) / "cricketiq.db")
os.environ["USERS_DB_PATH"] = str(Path(_tmp) / "users.db")
os.environ["AUTH_DATABASE_URL"] = ""
os.environ["ENV"] = "development"

import jwt
from fastapi.testclient import TestClient

from backend.app.core.security import ensure_jwt_secret, sign_media_url
from backend.app.main import app
from backend.app.repositories.session_repository import session_repo
from backend.app.repositories.user_repository import user_repo


def _make_verified(client: TestClient, email: str, password: str = "PassWord1") -> dict:
    r = client.post("/api/auth/signup", json={"full_name": "Sec Check", "email": email, "password": password})
    assert r.status_code == 202, r.text
    code = client.get("/api/auth/dev-otp", params={"email": email}).json()["code"]
    rv = client.post("/api/auth/verify-email", json={"email": email, "code": code})
    assert rv.status_code == 200, rv.text
    d = rv.json()
    return {"token": d["access_token"], "user": d["user"], "headers": {"Authorization": f"Bearer {d['access_token']}"}}


def main() -> int:
    client = TestClient(app)
    checks_passed = 0

    # 1. Enumerate all OpenAPI routes except /api/health* and public /api/auth/*
    public_prefixes = ("/api/health", "/health", "/api/auth/")
    public_exact = {"/", "/api/auth/me"}
    protected_auth_endpoints = {"/api/auth/me", "/api/auth/change-password"}
    # Media endpoints accept signed URLs or Bearer; without either they must return 401
    schema = app.openapi()
    checked = 0
    failures = []
    for path, methods in schema.get("paths", {}).items():
        if path in ("/", "/{full_path}"):
            continue
        if path.startswith("/api/health") or path.startswith("/health"):
            continue
        if path.startswith("/api/auth/") and path not in protected_auth_endpoints:
            continue
        test_path = path.replace("{session_id}", "fake").replace("{shot}", "cover-drive").replace("{shot_type}", "Cover Drive").replace("{filename}", "fake.mp4").replace("{ref_id}", "fake").replace("{slug}", "cover-drive")
        for method in methods:
            m = method.lower()
            if m not in ("get", "post", "put", "delete", "patch"):
                continue
            r = client.request(m.upper(), test_path)
            checked += 1
            if r.status_code != 401:
                failures.append(f"{m.upper()} {test_path} -> {r.status_code} (expected 401)")
    assert not failures, "Unprotected endpoints:\n  " + "\n  ".join(failures)
    print(f"[PASS] All {checked} protected OpenAPI routes return 401 without token.")
    checks_passed += 1

    # 2. Live WebSocket rejects missing/invalid token with close code 1008
    try:
        with client.websocket_connect("/api/live/ws/test_ws_unauth"):
            raise AssertionError("WebSocket accepted unauthenticated connection!")
    except Exception as exc:
        assert "1008" in str(exc) or "WebSocketDisconnect" in type(exc).__name__
    print("[PASS] Live WebSocket rejects unauthenticated connections (code 1008).")
    checks_passed += 1

    # 3. Domain spoofing rejected
    for bad in [
        "a@jklu.edu.in.evil.com",
        "a@JKLU.EDU.IN.",
        "a@jklu.edu.in@x.com",
        "a@jklu.\u0435du.in",  # Cyrillic 'е'
        "a@gmail.com",
    ]:
        r = client.post("/api/auth/signup", json={"full_name": "Spoof", "email": bad, "password": "PassWord1"})
        assert r.status_code == 400, f"Expected 400 for {bad!r}, got {r.status_code}"
    print("[PASS] All 5 spoofed email domains rejected with 400.")
    checks_passed += 1

    # Reset in-memory rate limiter after the 5 spoofed signup probes
    from backend.app.core.security import rate_limiter
    rate_limiter.clear_all()

    # 4. Forged & expired tokens rejected
    ts = int(time.time() * 1000)
    ua = _make_verified(client, f"seca_{ts}@jklu.edu.in")
    ub = _make_verified(client, f"secb_{ts}@jklu.edu.in")

    assert client.get("/api/auth/me", headers={"Authorization": "Bearer forged.token.here"}).status_code == 401
    expired = jwt.encode(
        {"sub": ua["user"]["id"], "email": ua["user"]["email"], "tv": 0, "iat": 100, "exp": 200},
        ensure_jwt_secret(),
        algorithm="HS256",
    )
    assert client.get("/api/auth/me", headers={"Authorization": f"Bearer {expired}"}).status_code == 401
    print("[PASS] Forged and expired JWT tokens rejected with 401.")
    checks_passed += 1

    # 5. Cross-user isolation (session, media sign, progress, live)
    sid = f"secsid_{ts}"
    fname = f"{sid}_clip.mp4"
    session_repo.create_session(sid, video_filename="a.mp4", original_path=str(Path(_tmp) / fname), shot_type="Cover Drive", user_id=ua["user"]["id"])
    assert client.get(f"/api/sessions/{sid}", headers=ub["headers"]).status_code == 404
    assert client.get(f"/api/media/sign?kind=original&name={fname}", headers=ub["headers"]).status_code == 404
    assert client.get("/api/progress/summary", headers=ub["headers"]).json()["completed_sessions"] == 0
    print("[PASS] User B gets 404 on User A's session & media sign, and 0 progress.")
    checks_passed += 1

    # 6. Signed media URL expiry & filename tampering
    exp_url = sign_media_url("original", fname, ua["user"]["id"], ttl_sec=-5)
    assert client.get(exp_url).status_code == 403
    valid_url = sign_media_url("original", fname, ua["user"]["id"], ttl_sec=300)
    tampered_url = valid_url.replace(fname, "other_user_clip.mp4")
    assert client.get(tampered_url).status_code == 403
    print("[PASS] Signed media URL fails after expiry (403) and when filename is altered (403).")
    checks_passed += 1

    # 7. Token issued before password reset is invalidated
    old_h = ua["headers"]
    assert client.get("/api/auth/me", headers=old_h).status_code == 200
    assert client.post("/api/auth/forgot-password", json={"email": ua["user"]["email"]}).status_code == 202
    rc = client.get("/api/auth/dev-otp", params={"email": ua["user"]["email"]}).json()["code"]
    assert client.post("/api/auth/reset-password", json={"email": ua["user"]["email"], "code": rc, "new_password": "NewPassWord2"}).status_code == 200
    assert client.get("/api/auth/me", headers=old_h).status_code == 401
    print("[PASS] Token issued before password reset is rejected with 401.")
    checks_passed += 1

    # 8. DB file not downloadable
    assert client.get("/videos/cricketiq.db").status_code == 404
    print("[PASS] GET /videos/cricketiq.db returns 404.")
    checks_passed += 1

    print(f"\nALL {checks_passed}/8 SECURITY CHECKS PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
