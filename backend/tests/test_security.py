"""Security checks kept after removing JKLU login/signup (direct website entry)."""

import io
from fastapi.testclient import TestClient

from backend.app.core.config import settings
from backend.app.main import app

client = TestClient(app)


def test_direct_access_no_login_required():
    for path in ["/api/health", "/api/sessions", "/api/shots", "/api/progress/summary"]:
        r = client.get(path)
        assert r.status_code == 200, f"Expected 200 for {path}, got {r.status_code}"


def test_s1_db_not_downloadable_and_outside_public():
    resp = client.get("/videos/cricketiq.db")
    assert resp.status_code == 404
    assert not settings.DB_PATH.resolve().is_relative_to(settings.PUBLIC_DIR.resolve())


def test_s3_path_traversal_and_glob_blocked():
    for bad in ["*mp4", "test..mp4", "a*b.mp4"]:
        r = client.get(f"/api/video/original/{bad}")
        assert r.status_code in (400, 404)


def test_s4_debug_endpoints_disabled_by_default():
    assert settings.ENABLE_DEBUG_ENDPOINTS is False
    r_post = client.post("/api/video/debug", files={"file": ("clip.mp4", b"fake", "video/mp4")})
    assert r_post.status_code == 404
    r_get = client.get("/api/video/debug/nonexistent")
    assert r_get.status_code == 404


def test_s6_upload_size_limit_streaming(monkeypatch):
    monkeypatch.setattr(settings, "MAX_UPLOAD_SIZE_MB", 1)
    oversized = io.BytesIO(b"\x00" * (2 * 1024 * 1024))
    r = client.post(
        "/api/video/inspect-strikers",
        files={"file": ("big.mp4", oversized, "video/mp4")},
    )
    assert r.status_code in (413, 503)


def test_auth_routes_removed():
    assert client.post("/api/auth/login", json={"email": "a@b.com", "password": "x"}).status_code in (404, 405)
    assert client.post("/api/auth/signup", json={"email": "a@b.com", "password": "x"}).status_code in (404, 405)


def test_r2_queue_position_and_429_cap(monkeypatch):
    from backend.app.services import video_service as vs

    # Simulate 1 running job + 3 waiting jobs
    acquired = vs._processing_lock.acquire(blocking=False)
    assert acquired
    try:
        with vs._queue_meta_lock:
            vs._waiting_queue.clear()
            vs._waiting_queue.extend(["q1", "q2", "q3"])
        assert vs.get_queue_position("q1") == 1
        assert vs.get_queue_position("q2") == 2
        assert vs.get_queue_position("q3") == 3
        assert vs.get_queue_position("other") is None

        # 4th queued upload must be rejected with HTTP 429
        r = client.post(
            "/api/video/upload",
            files={"file": ("clip.mp4", b"\x00" * 1024, "video/mp4")},
        )
        assert r.status_code == 429
        assert "busy" in r.json()["detail"].lower()
    finally:
        with vs._queue_meta_lock:
            vs._waiting_queue.clear()
        vs._processing_lock.release()
