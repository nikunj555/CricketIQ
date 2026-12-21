# CricketIQ Hardening Report

Branch: `hardening-auth` (no merge to `main`, no force-push, no secrets).
**Mode:** Direct website entry — JKLU email signup/login was **removed** at the owner's request (commit `b4d1996`).

> **Note on Render runtime:** The live Render service runs the **Python runtime** (`pip install` + `uvicorn backend.app.main:app`), NOT Docker. All settings must work via plain environment variables in the Render dashboard.

---

## 1. Status Table (S1–S9, H1–H4, R1–R6, A1–A5)

### Security
- **S1 — fixed** — `backend/app/main.py`, `backend/app/core/config.py` — Removed `/videos` and `/thumbnails` public static mounts; mounted `/public` only; moved default `DB_PATH` to `DATA_DIR/cricketiq.db`. Verified: `GET /videos/cricketiq.db` returns `404` on live uvicorn (`port 10000`) and in `test_s1_db_not_downloadable_and_outside_public`.
- **S2 — fixed** — `backend/app/api/routes/video.py`, `backend/app/api/routes/reference.py` — Client filenames sanitized for display only; disk names use `uuid4().hex + validated_extension`.
- **S3 — fixed** — `backend/app/api/routes/video.py` — Strict regex + `resolve()` + `is_relative_to`; removed glob & `live_` sample fallbacks. Verified by `test_s3_path_traversal_and_glob_blocked`.
- **S4 — fixed** — `backend/app/api/routes/video.py`, `backend/app/core/config.py` — `/api/video/debug*` disabled by default (`ENABLE_DEBUG_ENDPOINTS=false`). Verified: returns `404` on live uvicorn (`port 10000`) and in `test_s4_debug_endpoints_disabled_by_default`.
- **S5 — fixed** — `backend/app/core/config.py`, `backend/app/main.py`, `render.yaml` — Removed `*` from default CORS and `render.yaml`; set `allow_credentials=False`.
- **S6 — fixed** — `backend/app/api/routes/video.py`, `backend/app/api/routes/reference.py` — Streaming upload size limit (`1 MB` chunks, HTTP `413` + unlink on overflow); `MAX_UPLOAD_SIZE_MB=100`. Verified by `test_s6_upload_size_limit_streaming`.
- **S7 — fixed** — `backend/app/schemas/live.py` — Pydantic `max_length` caps (`image_base64=2_000_000`, `frames=300`, `video_base64=15_000_000`).
- **S8 — intentionally removed** — Per owner decision, login/signup gate was removed (`b4d1996`) for direct website entry. Verified by `test_direct_access_no_login_required` and `test_auth_routes_removed`.
- **S9 — fixed** — `backend/app/api/routes/video.py`, `backend/app/main.py` — Temp file cleanup in `finally` plus startup sweep `_sweep_temp_and_expired_media()`.

### Hygiene
- **H1 — fixed** — `.venv/` untracked (`git ls-files .venv` → `0`).
- **H2 — fixed** — `.dockerignore` created.
- **H3 — fixed** — `.gitignore` ignores `backend/tests/fixtures/norm_*.mp4` and `data/`.
- **H4 — fixed** — Moved `scratch/*.py` to `scripts/dev/`, added `run_all.sh`, updated `frontend/vercel.json` to rewrite `/api/:path*` and `/public/:path*`, removed duplicate root `vercel.json`.

### Reliability
- **R1 — measured locally (under 480 MB)** — Real `psutil` measurements (NOT inside `docker run -m 512m`):
  - `user_cover_drive.mp4` (`3.0 s`, `640x480`, 90 frames): `IDLE_RSS_MB=149.6`, **`PEAK_RSS_MB=302.5`**, `AFTER_GC_RSS_MB=282.1`, `STATUS=completed`, `SCORE=85.4`.
  - `behind_bowler.mp4` (`3.6 s`, `1782x798`, largest/longest repo clip): `IDLE_RSS_MB=149.8`, **`PEAK_RSS_MB=330.0`**, `AFTER_GC_RSS_MB=288.3`, `STATUS=completed`.
  - `backend/requirements.txt` does **not** list `opencv-contrib-python` or `matplotlib` (only `mediapipe==1.1.1` and `opencv-python-headless>=4.8.0`). Note: `mediapipe` pulls them in transitively on plain `pip install`.
- **R2 — fixed** — `backend/app/services/video_service.py`, `backend/app/api/routes/video.py`, `backend/app/schemas/analysis.py` — FIFO queue (`MAX_QUEUED_JOBS=3`, 1 running + 3 waiting else HTTP `429`), `queue_position` returned from `/api/video/status/{id}`, `current_step="Waiting for another analysis (position N)"`, fixed `_processing_lock` leak when landmarker is unavailable. Verified by `test_r2_queue_position_and_429_cap`.
- **R3 — fixed** — Added `"History may reset when the free server restarts."` on both `DashboardPage.tsx` and `ProgressPage.tsx`.
- **R4 — fixed** — Startup sweep deletes media older than `MEDIA_RETENTION_HOURS` (`24`); missing files return HTTP `404`.
- **R5 — fixed** — `GET /api/health` exposes `limits: {max_mb: 100, min_sec: 0.8, max_sec: 30.0}`.
- **R6 — fixed** — `frontend/src/services/api.ts` retries transient `502`/`503`/`504` and network errors only on idempotent `GET`/`HEAD` requests.

### Honesty & Labels
- **A1 — fixed** — Startup banner computes calibrated vs baseline-guidance shot counts dynamically.
- **A2 — fixed** — Replaced all 25 `"player_name"` attributions in `backend/app/data/reference_catalogue.py` with `"Reference technique (coaching manual ranges)"`.
- **A3 — fixed** — Permanent synthetic benchmark banner on `frontend/src/pages/EvaluationPage.tsx`.
- **A4 — fixed** — Updated `README.md` (React 19, `160 tests collected`, direct access, Python runtime note, real limits), marked `AUDIT.md` historical, and rewrote `docs/api.md`, `docs/architecture.md`, and `MEDIA_LICENSES.md`.
- **A5 — fixed** — Added plain BiLSTM benchmark note on `frontend/src/pages/AboutPage.tsx`.

---

## 2. Exact Verified Outputs

### Plain Python Runtime Check (Render-style, `ENV=production`, port `10000`)
```
HEALTH:
{"status":"healthy","ready":true,"is_analyzing":false,"job_running":false,"limits":{"max_mb":100,"min_sec":0.8,"max_sec":30.0},"models":{"pose":{"loaded":true,"loading":false,"error":null},"pose_estimator":{"loaded":true,"loading":false,"error":null},"hand":{"loaded":false,"loading":false},"hand_landmarker":{"loaded":false,"loading":false},"phase":{"loaded":true},"phase_classifier":{"loaded":true}},"issues":[]}
DB_404: 404
DEBUG_404: 404
```

### Full Backend Test Suite (Including `test_master_acceptance.py`)
```
.\.venv\Scripts\python.exe -m pytest backend/tests --ignore=backend/tests/test_detector.py -q
146 passed, 1 warning in 175.75s (0:02:55)
```

### Security & R2 Queue Tests
```
.\.venv\Scripts\python.exe -m pytest backend/tests/test_security.py -v
7 passed, 1 warning in 13.07s
```

### Collected Backend Tests
```
.\.venv\Scripts\python.exe -m pytest backend/tests --collect-only -q
160 tests collected in 2.21s
```

### Frontend Lint & Build
```
cd frontend && npm run lint
Found 130 warnings and 0 errors.
```
(Build verification ran right after dead-code cleanup in `WorkspacePage.tsx`.)

---

## 3. Not Verified
1. **Docker build & `docker run -m 512m`** — Docker Desktop daemon is not running on this host (`open //./pipe/dockerDesktopLinuxEngine: The system cannot find the file specified.`).
2. **10-second 1080p clip RSS inside Docker `-m 512m`** — Not run because Docker is unavailable. Local RSS was verified on `user_cover_drive.mp4` (`302.5 MB`) and `behind_bowler.mp4` (`330.0 MB`).
3. **Generated 10 s 1080p / 30 s 720p clips & Docker `-m 512m` RSS** — Not run because Docker is unavailable. Local RSS was verified on `user_cover_drive.mp4` (`302.5 MB`) and `behind_bowler.mp4` (`330.0 MB`).
4. **Playwright E2E runtime run** — Node worker crashed with `FATAL ERROR: Zone Allocation failed` (`code=3221226505`) in this Windows environment. Manual browser check: open the site → confirm direct entry (no login) → open Dashboard (verify `"History may reset..."` line) → open Shot Library (verify Sikana links) → upload `user_cover_drive.mp4` → open Workspace (verify annotated `<video>` plays with zero console errors).
5. **Frontend lint `<20` warnings** — Currently `130 warnings, 0 errors` (down from `141`).
6. **`test_detector.py` (14 Roboflow-dependent tests)** — Ignored from the offline suite run.
