import os
import sys
import hashlib
import logging
import sqlite3
from pathlib import Path
from contextlib import asynccontextmanager

# Suppress harmless internal C++ logging from TFLite / MediaPipe
os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "3")
os.environ.setdefault("GLOG_minloglevel", "3")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")

# Preload bundled Linux GLES/EGL libraries on Linux before any MediaPipe/CV2 imports
from backend.app.core.linux_gl_shim import preload_linux_gl_libraries
preload_linux_gl_libraries()

from fastapi import Depends, FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from backend.app.core.config import settings
from backend.app.api.routes import auth, media, health, video, analysis, comparison, sessions, evaluation, live, shots, reference, progress
from backend.app.services.auth_service import get_current_user

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger("cricketiq")

def _get_file_sha256(path: Path) -> str:
    if not path.exists():
        return "MISSING"
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            while chunk := f.read(65536):
                h.update(chunk)
        return h.hexdigest()[:16]
    except OSError as hash_err:
        logger.warning(f"Could not calculate hash for {path}: {hash_err}")
        return "ERROR"

def _recover_stale_jobs(session_repo):
    """On startup, mark any session stuck in 'processing' as failed so the UI never hangs."""
    try:
        stale = [
            s for s in session_repo.list_sessions(limit=500)
            if s.get("status") == "processing"
        ]
        for s in stale:
            sid = s.get("session_id")
            logger.warning(f"Recovering stale job {sid}: marking as failed (server restarted)")
            session_repo.update_progress(
                sid, "failed", 0.0,
                "Server restarted during analysis. Please retry.",
                error="Server restarted during analysis. Please retry your upload."
            )
        if stale:
            logger.info(f"Recovered {len(stale)} stale processing job(s) from previous server instance.")
    except Exception as e:
        logger.warning(f"Could not recover stale jobs: {e}")

def _sweep_temp_and_expired_media():
    """Delete leftover temp_* files older than 1 hour and media older than MEDIA_RETENTION_HOURS."""
    import time
    now = time.time()
    temp_cutoff = now - 3600.0
    retention_cutoff = now - (settings.MEDIA_RETENTION_HOURS * 3600.0)
    removed_temp = 0
    removed_expired = 0

    for d in (settings.UPLOADS_DIR, settings.ANNOTATED_DIR, settings.THUMBNAILS_DIR):
        if not d.exists():
            continue
        for f in d.iterdir():
            if not f.is_file() or f.name == ".gitkeep" or f.name.startswith("sample_"):
                continue
            try:
                mtime = f.stat().st_mtime
                if f.name.startswith("temp_") and mtime < temp_cutoff:
                    f.unlink(missing_ok=True)
                    removed_temp += 1
                elif settings.MEDIA_RETENTION_HOURS > 0 and mtime < retention_cutoff:
                    f.unlink(missing_ok=True)
                    removed_expired += 1
            except OSError:
                pass
    if removed_temp or removed_expired:
        logger.info(f"Media sweep: removed {removed_temp} stale temp file(s), {removed_expired} expired media file(s).")


def _compute_shot_calibration_counts() -> tuple[int, int]:
    """Compute real calibrated vs baseline-guidance shot counts from labelled fixtures."""
    try:
        from backend.app.data.shot_catalogue import SHOT_CATALOGUE
        total = len(SHOT_CATALOGUE)
        calibrated = 0
        labeled_dir = settings.LABELED_FIXTURES_DIR
        if labeled_dir.exists():
            for d in labeled_dir.iterdir():
                if d.is_dir() and len(list(d.glob("*.mp4"))) >= settings.MIN_CLIPS_FOR_SUPPORTED_SHOT:
                    calibrated += 1
        return calibrated, max(0, total - calibrated)
    except Exception:
        return 0, 25


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Ensure storage & data subdirectories exist
    settings.STORAGE_DIR.mkdir(parents=True, exist_ok=True)
    settings.UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    settings.ANNOTATED_DIR.mkdir(parents=True, exist_ok=True)
    settings.THUMBNAILS_DIR.mkdir(parents=True, exist_ok=True)
    settings.PUBLIC_DIR.mkdir(parents=True, exist_ok=True)
    settings.DATA_DIR.mkdir(parents=True, exist_ok=True)

    # S9 & R4: Sweep stale temp_* files and expired media on startup
    _sweep_temp_and_expired_media()

    # Validate JWT_SECRET in production
    from backend.app.core.security import ensure_jwt_secret
    ensure_jwt_secret()

    pose_hash = _get_file_sha256(settings.MODEL_ASSET_PATH)
    hand_hash = _get_file_sha256(settings.HAND_MODEL_PATH)
    phase_hash = _get_file_sha256(settings.PHASE_MODEL_PATH)
    
    # Database status
    db_status = "Connected" if settings.DB_PATH.exists() else "Initialized"
    session_count = 0
    try:
        from backend.app.repositories.session_repository import session_repo
        # One-time cleanup of legacy unauthenticated rows (user_id IS NULL) after backing up DB
        unowned_cnt = session_repo.count_unowned_sessions()
        if unowned_cnt > 0 and settings.DB_PATH.exists():
            import shutil
            from datetime import datetime
            ts = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
            backup_path = settings.DB_PATH.with_name(f"{settings.DB_PATH.stem}_backup_before_auth_{ts}.db")
            shutil.copy2(settings.DB_PATH, backup_path)
            removed = session_repo.delete_legacy_unowned_sessions()
            logger.info(f"Backed up DB to {backup_path.name} and removed {removed} legacy unowned session(s).")
        session_count = len(session_repo.list_sessions(limit=1000))
        # PART 1.5: Recover stale jobs stuck in "processing" from a prior crash/restart
        _recover_stale_jobs(session_repo)
    except sqlite3.Error as db_err:
        logger.warning(f"Could not read session count on startup: {db_err}")

    calibrated_cnt, baseline_cnt = _compute_shot_calibration_counts()
    frontend_dist = settings.BASE_DIR.parent / "frontend" / "dist"
    single_port_mode = "Single-Port SPA Mounted" if frontend_dist.exists() else "API Mode Only"

    banner = f"""
+========================================================================+
|                    CricketIQ Biomechanics Engine                       |
+========================================================================+
| Python Version       : {sys.version.split()[0]} ({sys.platform})
| Environment          : {settings.ENV}
| API Prefix           : {settings.API_PREFIX}
| SQLite Database      : {db_status} ({settings.DB_PATH.name}) [{session_count} sessions]
| Pose Landmarker      : SHA256: {pose_hash}
| Hand Landmarker      : SHA256: {hand_hash}
| Phase BiLSTM         : SHA256: {phase_hash}
| Shots                : Calibrated: {calibrated_cnt} · Baseline guidance: {baseline_cnt}
| Storage Base Dir     : {settings.STORAGE_DIR}
| Web Frontend         : {single_port_mode}
+========================================================================+
"""
    logger.info(banner)

    # Start non-blocking background model pre-warming so port binds immediately (< 2s)
    import threading
    def _warmup_worker():
        logger.info("Background model warmup starting...")
        try:
            from backend.app.services.pose_service import pose_service
            pose_service.ensure_loaded()
            logger.info("PoseLandmarker pre-warmed successfully.")
        except Exception as e:
            logger.warning(f"Background pose warmup notice: {e}")
        if settings.ENABLE_HAND_LANDMARKER:
            try:
                from backend.app.services.hand_service import hand_service
                hand_service.ensure_loaded()
                logger.info("HandLandmarker pre-warmed successfully.")
            except Exception as e:
                logger.warning(f"Background hand warmup notice: {e}")
        else:
            logger.info("HandLandmarker skipped in background warmup (ENABLE_HAND_LANDMARKER=False).")
        logger.info("Background model warmup complete.")

    threading.Thread(target=_warmup_worker, daemon=True, name="model-warmup").start()

    from backend.app.services.keepalive_service import keepalive_service
    keepalive_service.start(settings.KEEP_ALIVE_URL, settings.KEEP_ALIVE_INTERVAL_SEC)

    yield
    keepalive_service.stop()
    logger.info("CricketIQ Engine shutdown complete.")

app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    description="Explainable AI System for Cricket Batting Technique Assessment and Kinematic Video Analysis",
    lifespan=lifespan
)

# Gzip compression for large telemetry and landmark payloads
app.add_middleware(GZipMiddleware, minimum_size=1000)

# Enable CORS (strict allow_origins without wildcard credentials)
_cors_origins = [o for o in settings.CORS_ORIGINS if o != "*"]
if not _cors_origins:
    _cors_origins = ["http://localhost:5173", "http://127.0.0.1:5173"]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "HEAD"],
    allow_headers=["Authorization", "Content-Type", "Accept"],
)

# Public API routes
app.include_router(health.router, prefix=settings.API_PREFIX)
app.include_router(health.router, include_in_schema=False)
app.include_router(auth.router, prefix=settings.API_PREFIX)

# Media endpoints accept short-lived HMAC signed URLs or Bearer tokens (verified inside handlers)
app.include_router(video.media_router, prefix=settings.API_PREFIX)

# Protected API routes (auth required via Bearer JWT)
_auth_deps = [Depends(get_current_user)]
app.include_router(media.router, prefix=settings.API_PREFIX, dependencies=_auth_deps)
app.include_router(video.router, prefix=settings.API_PREFIX, dependencies=_auth_deps)
app.include_router(analysis.router, prefix=settings.API_PREFIX, dependencies=_auth_deps)
app.include_router(comparison.router, prefix=settings.API_PREFIX, dependencies=_auth_deps)
app.include_router(sessions.router, prefix=settings.API_PREFIX, dependencies=_auth_deps)
app.include_router(evaluation.router, prefix=settings.API_PREFIX, dependencies=_auth_deps)
# live.router has a WebSocket route that handles ?token= auth itself; HTTP routes use Depends(get_current_user)
app.include_router(live.router, prefix=settings.API_PREFIX)
app.include_router(shots.router, prefix=settings.API_PREFIX, dependencies=_auth_deps)
app.include_router(reference.router, prefix=settings.API_PREFIX, dependencies=_auth_deps)
app.include_router(progress.router, prefix=settings.API_PREFIX, dependencies=_auth_deps)

# Public static media only (never mount STORAGE_DIR which may contain private uploads or DB files!)
if settings.PUBLIC_DIR.exists():
    app.mount("/public", StaticFiles(directory=settings.PUBLIC_DIR), name="public")

FRONTEND_DIST = settings.BASE_DIR.parent / "frontend" / "dist"

@app.api_route("/", methods=["GET", "HEAD"])
def root(request: Request):
    accept = request.headers.get("accept", "")
    # If client specifically requests HTML (e.g. browser navigation) and frontend is built, serve SPA
    if (FRONTEND_DIST / "index.html").exists() and "text/html" in accept and "application/json" not in accept:
        return FileResponse(FRONTEND_DIST / "index.html")
    return {
        "project": settings.PROJECT_NAME,
        "version": settings.VERSION,
        "docs": "/docs",
        "status": "operational"
    }

# SPA static asset mounting and client-side routing fallback
if FRONTEND_DIST.exists():
    assets_dir = FRONTEND_DIST / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

    @app.get("/{full_path:path}")
    async def serve_spa(request: Request, full_path: str):
        # Exclude reserved prefixes
        if (
            full_path.startswith("api")
            or full_path.startswith("docs")
            or full_path.startswith("redoc")
            or full_path.startswith("openapi.json")
            or full_path.startswith("thumbnails")
            or full_path.startswith("videos")
        ):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        target_file = FRONTEND_DIST / full_path
        if target_file.is_file():
            return FileResponse(target_file)
        index_file = FRONTEND_DIST / "index.html"
        if index_file.exists():
            return FileResponse(index_file)
        return JSONResponse({"detail": "Not Found"}, status_code=404)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.app.main:app", host=settings.HOST, port=settings.PORT, reload=True)
