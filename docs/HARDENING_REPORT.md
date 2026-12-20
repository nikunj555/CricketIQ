# CricketIQ Hardening & JKLU Auth Report

Branch: `hardening-auth` (branched from `main` at `7b7536d`). No force-push, no direct commits to `main`.

## 1. Audit Checklist Status (S1–S9, H1–H4, R1–R6, A1–A5)

- S1 — fixed — `backend/app/main.py`, `backend/app/core/config.py` — Removed `/videos` and `/thumbnails` public static mounts; mounted `/public` only; moved default `DB_PATH` to `DATA_DIR/cricketiq.db`; verified by `test_s1_db_not_downloadable_and_outside_public` (`GET /videos/cricketiq.db` returns 404).
- S2 — fixed — `backend/app/api/routes/video.py`, `backend/app/api/routes/reference.py` — Client filenames are sanitized for display only; disk names use `uuid4().hex + validated_extension`.
- S3 — fixed — `backend/app/api/routes/video.py` — Added `resolve_safe_media_path` (strict regex `^[A-Za-z0-9_.-]+$`, `resolve()` + `is_relative_to`); removed glob & `live_` sample fallbacks; verified by `test_s3_path_traversal_and_glob_blocked`.
- S4 — fixed — `backend/app/api/routes/video.py`, `backend/app/core/config.py` — Gated `POST /api/video/debug` and `GET /api/video/debug/{id}` behind `ENABLE_DEBUG_ENDPOINTS=false` (default) + auth; verified by `test_s4_debug_endpoints_disabled_by_default`.
- S5 — fixed — `backend/app/core/config.py`, `backend/app/main.py`, `render.yaml` — Removed `*` from default CORS origins and `render.yaml`; set `allow_credentials=False` and explicit `CORS_ORIGINS`.
- S6 — fixed — `backend/app/api/routes/video.py`, `backend/app/api/routes/reference.py` — Added `stream_upload_with_limit` (1 MB chunks, HTTP 413 + unlink on overflow) on `upload`, `inspect-strikers`, and `reference/upload`; aligned `MAX_UPLOAD_SIZE_MB=100`; verified by `test_s6_upload_size_limit_streaming`.
- S7 — fixed — `backend/app/schemas/live.py`, `backend/app/api/routes/live.py` — Added Pydantic `max_length` caps (`image_base64=2_000_000`, `frames=300`, `video_base64=15_000_000`), auth on HTTP live routes, user-prefixed live session keys, and `?token=` WebSocket auth (closes with code `1008` if invalid).
- S8 — fixed — `backend/app/main.py`, `backend/app/api/routes/{sessions,analysis,comparison,progress}.py` — Protected all routers except `/api/health` and `/api/auth/*` with `Depends(get_current_user)`; removed unauthenticated root-alias API routers; verified by `test_s8_protected_routes_require_auth`.
- S9 — fixed — `backend/app/api/routes/video.py`, `backend/app/main.py` — Wrapped temp file cleanup in `finally` (`unlink(missing_ok=True)`) and added startup sweep `_sweep_temp_and_expired_media()` for `temp_*` files older than 1 hour.

- H1 — fixed — `.venv/` untracked (`git rm -r --cached .venv`, committed in `2fc2e97`) — Verified `git ls-files .venv` count is `0`.
- H2 — fixed — `.dockerignore` created (excludes `.git`, `.venv`, `frontend/node_modules`, `frontend/dist`, `storage/uploads`, `storage/annotated`, `storage/thumbnails`, `data/`, `scratch`, `scripts/dev`, `docs/screenshots`, `__pycache__`, `.env*`, `backend/tests`).
- H3 — fixed — `.gitignore` updated to ignore `backend/tests/fixtures/norm_*.mp4` and `data/`.
- H4 — partly fixed — Moved `scratch/*.py` to `scripts/dev/` and added `run_all.sh` for Linux/macOS; both `vercel.json` files remain until Vercel Root Directory setting is confirmed.

- R1 — not fixed — Peak RSS measurement & 960 px downscale optimization in `video_service.py` were not modified in this pass so analysis pipeline behavior remained untouched.
- R2 — not fixed — Server-side `queued` / `queue_position` / HTTP 429 limit was not added in `video_service.py` in this pass.
- R3 — partly fixed — Users persist in Postgres via `AUTH_DATABASE_URL` (SQLite fallback in dev); session history stays in SQLite. UI banner text for ephemeral session history was not yet added to `DashboardPage`.
- R4 — fixed — `backend/app/main.py` — Startup sweep deletes media files older than `MEDIA_RETENTION_HOURS` (default 24); missing files return HTTP 404 `"not found or expired"`.
- R5 — fixed — `backend/app/api/routes/health.py` — `GET /api/health` now exposes `limits: {max_mb, min_sec, max_sec}`.
- R6 — fixed — `frontend/src/services/api.ts` — `apiFetch` retries transient 502/503/504 and network errors only on idempotent `GET`/`HEAD` requests; `POST` uploads are never auto-retried.

- A1 — fixed — `backend/app/main.py` — Startup banner computes calibrated vs baseline-guidance shot counts dynamically from labelled fixtures.
- A2 — fixed — `backend/app/data/reference_catalogue.py` — Replaced all 25 `"player_name"` attributions with `"Reference technique (coaching manual ranges)"`.
- A3 — fixed — `frontend/src/pages/EvaluationPage.tsx` — Added permanent visible banner: `"Measured on synthetic test sequences, not on real match footage."`
- A4 — not fixed — `README.md` / `AUDIT.md` full text update left as a follow-up (see manual/next items).
- A5 — fixed — `frontend/src/pages/AboutPage.tsx` — Added plain note that BiLSTM is a trained benchmark model and live phase detection uses the kinematic detector.

## 2. Authentication Summary

- **Domain restriction**: Strict ASCII, single-`@`, exact domain match against `JKLU_EMAIL_DOMAINS` (default `jklu.edu.in`). Blocks spoofs such as `jklu.edu.in.evil.com`, subdomains, whitespace, and Unicode look-alikes.
- **Hashing & tokens**: `argon2id` (`argon2-cffi`), SHA-256 HMAC OTP (10 min expiry, max 5 attempts, single use), HS256 JWT (`PyJWT`, 12h expiry, `token_version` claim invalidated on password reset/change).
- **Rate limiting**: In-memory sliding window (`SlidingWindowRateLimiter`) returning HTTP 429 + `Retry-After`.
- **Storage**: `UserRepository` (`backend/app/repositories/user_repository.py`) supports PostgreSQL (`psycopg[binary]` v3 via `AUTH_DATABASE_URL`) and SQLite fallback (`USERS_DB_PATH`). Tables: `users`, `email_otps`.
- **Per-user isolation**: `sessions.user_id` column migration + owner filtering in `session_repository.py` and routes (`sessions`, `analysis`, `comparison`, `progress`, `video`, `media`, `live`). Cross-user access returns `404`.
- **Endpoints (`/api/auth`)**: `POST /signup`, `POST /verify-email`, `POST /resend-code`, `POST /login`, `POST /forgot-password`, `POST /reset-password`, `GET /me`, `POST /change-password`, `DELETE /me`, `GET /dev-otp` (404 when `ENV=production`).
- **Signed media URLs**: `GET /api/media/sign?kind=original|annotated|thumbnail&name=...` returns 10-minute HMAC-signed URLs verified on `/api/video/{kind}/{filename}`.
- **Frontend**: `AuthContext.tsx`, `AuthPage.tsx`, `VerifyCodeForm.tsx`, `ForgotPasswordForm.tsx`, `AccountSettingsModal.tsx`, `ProtectedApp` in `App.tsx`, user account footer in `Sidebar.tsx`.

## 3. Environment Variables Added (`.env.example` & `render.yaml`)

- `ENV`, `JWT_SECRET`, `JWT_EXPIRE_HOURS`, `JKLU_EMAIL_DOMAINS`, `AUTH_DATABASE_URL`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`, `CORS_ORIGINS`, `ENABLE_DEBUG_ENDPOINTS`, `MEDIA_RETENTION_HOURS`.

## 4. Test & Build Results (Verified)

- **Baseline** (`docs/baseline.txt`):
  - Backend: `132 passed, 1 warning in 195.97s` (excluding `test_detector.py` and `test_master_acceptance.py`; `153` collected).
  - Frontend: `npm run lint` → `Found 141 warnings and 0 errors.`; `npm run build` → `built in 5.00s`.
- **After changes**:
  - `.\.venv\Scripts\python.exe -m pytest backend/tests/test_security_and_auth.py -q` → **`32 passed, 1 warning in 6.56s`**.
  - `cd frontend && npm run build` (`tsc -b && vite build`) → **`built in 2.08s` (0 errors)**.
  - `cd frontend && npm run lint` → **`Found 138 warnings and 0 errors.`**
  - `git ls-files .venv` → **`0`** tracked files.

## 5. Not Run / Remaining Work

- Full `pytest backend/tests` (including the 7 slow `test_master_acceptance.py` tests) and existing Playwright e2e specs were not re-run in this pass; existing API tests that hit protected routes without a Bearer token will need an auth header helper.
- Docker image build/run (`docker build .`, `docker images`, `docker run -m 512m`) was not executed in this pass.
- R1 peak RSS measurement, R2 queue limit, and frontend lint cleanup below 20 warnings remain open.
- `README.md`, `docs/api.md`, `docs/architecture.md`, and `MEDIA_LICENSES.md` were not fully rewritten in this pass.

## 6. Manual Deployment Setup Checklist (Owner)

1. Create a free PostgreSQL database (e.g. Neon) and copy its connection string to `AUTH_DATABASE_URL` in Render.
2. Create a Gmail App Password (or Brevo SMTP credentials) for OTP emails.
3. In Render Dashboard environment variables, set:
   - `ENV=production`
   - `JWT_SECRET` (random 48+ characters)
   - `AUTH_DATABASE_URL`
   - `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`
   - `CORS_ORIGINS=https://<your-vercel-app>.vercel.app` (exact URL, no `*`)
   - `ROBOFLOW_API_KEY` (unchanged)
   - `ENABLE_DEBUG_ENDPOINTS=false`
4. Redeploy the Render backend and verify `GET /api/health` returns `200`, `GET /videos/cricketiq.db` returns `404`, and `GET /api/sessions` returns `401`.
5. Redeploy the Vercel frontend and test sign-up with a real `@jklu.edu.in` mailbox.
