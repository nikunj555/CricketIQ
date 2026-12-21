# CricketIQ Architecture

## Overview
- **Frontend:** React 19, TypeScript, Vite, Tailwind CSS (deployed to Vercel from `frontend/` via `frontend/vercel.json`, rewriting `/api/*` and `/public/*` to Render).
- **Backend:** FastAPI, MediaPipe Pose Landmarker (CPU/XNNPACK), OpenCV headless, FFmpeg (`imageio-ffmpeg`), SQLite (deployed on Render Python runtime: `pip install` + `uvicorn backend.app.main:app`).
- **Access model:** Direct website entry — no signup/login gate.

## Request & Analysis Flow
1. User selects a batting shot, uploads a clip (`0.8–30.0 s`, max `100 MB`).
2. `POST /api/video/upload` streams the file in 1 MB chunks (`413` on overflow), saves under a UUID filename (never the client filename), and checks the FIFO queue (`1 running + 3 waiting`, else `429`).
3. `video_service.process_video_session` acquires `_processing_lock` (updating `status="queued"` and `queue_position` if busy), validates/transcodes video via FFmpeg, runs optional Roboflow two-pass striker detection (with MediaPipe fallback), extracts 33 pose landmarks per frame, runs kinematic phase detection, writes annotated H.264 video frame by frame, computes scores/feedback against the selected shot reference, persists to SQLite (`data/cricketiq.db`), and calls `gc.collect()`.
4. Frontend polls `GET /api/video/status/{session_id}` and renders the Workspace with original/annotated `<video>` streams.

## Model Notes
- **BiLSTM (`phase_bilstm.npz`):** Trained benchmark model evaluated on **synthetic** test sequences; **live phase detection uses the kinematic detector**.
- **Hand Landmarker:** Disabled by default (`ENABLE_HAND_LANDMARKER=false`) to stay inside Render's 512 MB memory budget.
- **Roboflow RF-DETR:** Hosted serverless inference (`ROBOFLOW_API_KEY` from env only); zero local detector weights.

## Storage & Security Hygiene
- Database lives at `DATA_DIR/cricketiq.db` (outside any served static mount). Only `storage/public` is mounted at `/public`.
- Media endpoints validate exact filenames (`^[A-Za-z0-9_.-]+$`) and verify `resolve().is_relative_to(...)` (no glob, no path traversal).
- Debug endpoints (`/api/video/debug*`) return `404` unless `ENABLE_DEBUG_ENDPOINTS=true`.
- Startup sweep removes stale `temp_*` files (> 1 h) and expired media (> `MEDIA_RETENTION_HOURS`, default 24 h).
- Session history is stored in SQLite on Render's ephemeral disk and **may reset when the free server restarts**.
