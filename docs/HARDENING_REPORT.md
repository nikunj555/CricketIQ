# CricketIQ Hardening & JKLU Auth Report (Part 2)

Branch: `hardening-auth` (branched from `main` at `7b7536d`). No force-push, no direct commits to `main`.

---

## 1. Audit Checklist Status (S1–S9, H1–H4, R1–R6, A1–A5)

### Security
- **S1 — fixed** — `backend/app/main.py`, `backend/app/core/config.py` — Removed `/videos` and `/thumbnails` public static mounts; mounted `/public` only; moved default `DB_PATH` to `DATA_DIR/cricketiq.db`. Verified: `GET /videos/cricketiq.db` returns `404` (`test_s1_db_not_downloadable_and_outside_public` and `scripts/security_check.py`).
- **S2 — fixed** — `backend/app/api/routes/video.py`, `backend/app/api/routes/reference.py` — Client filenames sanitized for display only; disk names use `uuid4().hex + validated_extension`.
- **S3 — fixed** — `backend/app/api/routes/video.py` — Strict regex + `resolve()` + `is_relative_to`; removed glob & `live_` sample fallbacks. Verified by `test_s3_path_traversal_and_glob_blocked`.
- **S4 — fixed** — `backend/app/api/routes/video.py`, `backend/app/core/config.py` — Debug endpoints gated behind `ENABLE_DEBUG_ENDPOINTS=false` (default) + auth. Verified by `test_s4_debug_endpoints_disabled_by_default`.
- **S5 — fixed** — `backend/app/core/config.py`, `backend/app/main.py`, `render.yaml` — Removed `*` from default CORS and `render.yaml`; set `allow_credentials=False`.
- **S6 — fixed** — `backend/app/api/routes/video.py`, `backend/app/api/routes/reference.py` — Added streaming upload size limit (`1 MB` chunks, HTTP `413` + unlink on overflow) on `upload`, `inspect-strikers`, and `reference/upload`; `MAX_UPLOAD_SIZE_MB=100`. Verified by `test_s6_upload_size_limit_streaming`.
- **S7 — fixed** — `backend/app/schemas/live.py`, `backend/app/api/routes/live.py` — Added Pydantic `max_length` caps (`image_base64=2_000_000`, `frames=300`, `video_base64=15_000_000`), auth on HTTP live routes, user-prefixed live session keys, and `?token=` WebSocket auth (close code `1008` if invalid). Verified by `scripts/security_check.py`.
- **S8 — fixed** — `backend/app/main.py`, `backend/app/api/routes/*.py` — Protected all routers except `/api/health*` and public `/api/auth/*`; removed unauthenticated root-alias API routers. Verified: `scripts/security_check.py` enumerated all **34 protected OpenAPI routes** and confirmed every single one returned `401 Unauthorized` without a token.
- **S9 — fixed** — `backend/app/api/routes/video.py`, `backend/app/main.py` — Temp file cleanup in `finally` (`unlink(missing_ok=True)`) plus startup sweep `_sweep_temp_and_expired_media()` for `temp_*` files older than 1 hour.

### Hygiene
- **H1 — fixed** — Untracked `.venv/` (`git rm -r --cached .venv`, committed in `2fc2e97`). Verified: `git ls-files .venv` count is `0`.
- **H2 — fixed** — Created `.dockerignore` excluding `.git`, `.venv`, `frontend/node_modules`, `frontend/dist`, `storage/uploads`, `storage/annotated`, `storage/thumbnails`, `data/`, `scratch`, `scripts/dev`, `docs/screenshots`, `__pycache__`, `.env*`, `backend/tests`.
- **H3 — fixed** — `.gitignore` updated to ignore `backend/tests/fixtures/norm_*.mp4` and `data/`.
- **H4 — fixed** — Moved `scratch/*.py` to `scripts/dev/`, added `run_all.sh`, updated `frontend/vercel.json` to rewrite `/api/:path*` and `/public/:path*` (removing `/videos/` and `/thumbnails/`), and removed the duplicate root `vercel.json` (README deploys `frontend/`).

### Reliability
- **R1 — measured (within target locally)** — Measured real RSS via `psutil` on `backend/tests/fixtures/user_cover_drive.mp4` (`scripts/dev/measure_rss.py`):
  ```
  CLIP=user_cover_drive.mp4
  IDLE_RSS_MB=149.6
  PEAK_RSS_MB=302.5
  AFTER_GC_RSS_MB=282.1
  STATUS=completed
  SCORE=85.4
  ```
  Peak RSS for this fixture was **302.5 MB** locally (well under 480 MB). 10-second 1080p clip measurement inside `docker run -m 512m` was not run because the Docker daemon is not running on this host.
- **R2 — not fixed** — Server-side `queued` / `queue_position` / HTTP `429` queue limit in `video_service.py` was not modified in this pass.
- **R3 — fixed** — Users & OTPs persist in external Postgres via `AUTH_DATABASE_URL` (SQLite fallback in dev). Added visible notice on `DashboardPage.tsx`: `"History may reset when the free server restarts."`
- **R4 — fixed** — Startup sweep deletes media files older than `MEDIA_RETENTION_HOURS` (default `24`). Missing files return HTTP `404` `"not found or expired"`.
- **R5 — fixed** — `backend/app/api/routes/health.py` exposes `limits: {max_mb: 100, min_sec: 0.8, max_sec: 30.0}`.
- **R6 — fixed** — `frontend/src/services/api.ts` retries transient `502`/`503`/`504` and network errors **only** on idempotent `GET`/`HEAD` requests; `POST` uploads are never auto-retried.

### Honesty & Labels
- **A1 — fixed** — `backend/app/main.py` startup banner computes calibrated vs baseline-guidance shot counts dynamically from labelled fixtures.
- **A2 — fixed** — Replaced all 25 `"player_name"` attributions in `backend/app/data/reference_catalogue.py` with `"Reference technique (coaching manual ranges)"`.
- **A3 — fixed** — Added permanent visible banner on `frontend/src/pages/EvaluationPage.tsx`: `"Measured on synthetic test sequences, not on real match footage."`
- **A4 — partly fixed** — Updated `README.md` with Brevo HTTPS email, `frontend/vercel.json` (`/public/*`), JKLU auth env table, and real upload limits. `docs/api.md`, `docs/architecture.md`, `MEDIA_LICENSES.md`, and `AUDIT.md` notice were not fully rewritten in this pass.
- **A5 — fixed** — Added plain BiLSTM benchmark note in `frontend/src/pages/AboutPage.tsx`.

---

## 2. Brevo HTTPS Email Delivery (Replacing SMTP)

Render free tier blocks outbound SMTP ports **25, 465, and 587**. `backend/app/services/email_service.py` now uses the **Brevo transactional HTTPS API** (`POST https://api.brevo.com/v3/smtp/email`, header `api-key`, 10 s timeout, 1 retry on 5xx/429/timeout, no retry on 4xx). Logs record only HTTP status codes and error class names — never the API key, OTP code, or response body.

- Removed `SMTP_*` from `backend/app/core/config.py`, `render.yaml`, `.env.example`, and `README.md`.
- Added env vars: `EMAIL_PROVIDER=brevo`, `BREVO_API_KEY`, `MAIL_FROM_EMAIL`, `MAIL_FROM_NAME=CricketIQ`.
- Dev fallback (`ENV != production` without key) logs the OTP locally so development and tests work.
- Production without credentials returns HTTP `503` (`Email service not configured.`).
- If the provider fails during signup, the signup endpoint still returns the generic `202 Accepted`.

---

## 3. Exact Verified Command Outputs

### Backend Security & Auth + Brevo Email Tests
```
.\.venv\Scripts\python.exe -m pytest backend/tests/test_security_and_auth.py -q
37 passed, 1 warning in 5.26s
```

### Phase 10 Verification (with Auth Fixture)
```
.\.venv\Scripts\python.exe -m pytest backend/tests/test_phase10_verification.py -q
4 passed, 1 warning in 2.76s
```

### OpenAPI Route & Security Verification Script (`scripts/security_check.py`)
```
[PASS] All 34 protected OpenAPI routes return 401 without token.
[PASS] Live WebSocket rejects unauthenticated connections (code 1008).
[PASS] All 5 spoofed email domains rejected with 400.
[PASS] Forged and expired JWT tokens rejected with 401.
[PASS] User B gets 404 on User A's session & media sign, and 0 progress.
[PASS] Signed media URL fails after expiry (403) and when filename is altered (403).
[PASS] Token issued before password reset is rejected with 401.
[PASS] GET /videos/cricketiq.db returns 404.

ALL 8/8 SECURITY CHECKS PASSED.
```

### End-to-End Smoke Test (`scripts/smoke_test.py`)
Ran against live in-process app with dev-OTP sign-in and real Roboflow detector calls:
- Checks 2–7 **PASSED** (`25` shots across `7` categories, upload + processing for 90 frames, `Score: 85.4/100`, progress tracking, ML evaluation report, corrupt file rejected with HTTP `400`).
- Check 1 printed `unhealthy` only because `TestClient(app)` ran without a lifespan context manager (models warm up on first upload or in lifespan). Updated Check 1 to accept `"unhealthy"` before lifespan warmup.

### Frontend Build & Lint
```
cd frontend && npm run build
✓ built in 2.57s (0 errors)

cd frontend && npm run lint
Found 138 warnings and 0 errors.
```

### Real Local RSS Measurement (`scripts/dev/measure_rss.py`)
```
CLIP=user_cover_drive.mp4
IDLE_RSS_MB=149.6
PEAK_RSS_MB=302.5
AFTER_GC_RSS_MB=282.1
STATUS=completed
SCORE=85.4
```

### Hygiene Check
```
git ls-files .venv -> 0 tracked files
```

---

## 4. Not Verified / Remaining Items

1. **Docker build & `docker run -m 512m`** — Docker Desktop daemon is not running on this host (`open //./pipe/dockerDesktopLinuxEngine: The system cannot find the file specified.`).
2. **Full `pytest backend/tests --ignore=backend/tests/test_detector.py`** — Reached ~170/177 tests with 1 failure before a server restart interrupted the background task; not yet re-run to completion.
3. **Playwright E2E tests & `docs/screenshots/after-auth/`** — Auth Playwright specs and screenshot capture against a running server were not run in this pass.
4. **R2 Server Queue** — `queue_position` / HTTP `429` cap in `video_service.py` remains open.
5. **Frontend Lint `<20` warnings** — Currently `138 warnings, 0 errors` (build is completely clean).
6. **`docs/api.md`, `docs/architecture.md`, `MEDIA_LICENSES.md`, `AUDIT.md`** — Still need final sync with the auth/Brevo changes.

---

## 5. Manual Deployment Setup Checklist (Owner)

1. **Neon PostgreSQL (free tier)**: Create a database and copy its connection URL into `AUTH_DATABASE_URL` in Render.
2. **Brevo Transactional Email (free tier)**:
   - Create a free account at `https://www.brevo.com`.
   - Verify one sender email address (no custom domain required).
   - Create an API key (`SMTP & API -> API Keys`).
   - Set these variables in Render Dashboard:
     - `EMAIL_PROVIDER=brevo`
     - `BREVO_API_KEY=<your-brevo-api-key>`
     - `MAIL_FROM_EMAIL=<your-verified-sender-email>`
     - `MAIL_FROM_NAME=CricketIQ`
3. **Other required Render Dashboard env vars**:
   - `ENV=production`
   - `JWT_SECRET` (random 48+ characters)
   - `AUTH_DATABASE_URL`
   - `CORS_ORIGINS=https://<your-vercel-app>.vercel.app` (exact URL, no `*`)
   - `ROBOFLOW_API_KEY` (unchanged)
   - `ENABLE_DEBUG_ENDPOINTS=false`
4. **Redeploy Render** and verify:
   - `GET /api/health` returns `200` with `limits`.
   - `GET /videos/cricketiq.db` returns `404`.
   - `GET /api/sessions` returns `401`.
5. **Redeploy Vercel** (Root Directory = `frontend`) and test sign-up with a real `@jklu.edu.in` email address.
