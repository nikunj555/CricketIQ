# CricketIQ API Reference

Base URL: `/api` (direct website entry — no authentication token required).

## Health & Limits

| Method | Path | Description |
|---|---|---|
| `GET`/`HEAD` | `/api/health` | Instant liveness check (`status`, `ready`, `is_analyzing`, `limits: {max_mb, min_sec, max_sec}`, model-loaded flags). No DB queries. |
| `GET` | `/api/health/details` | Detailed diagnostics (DB check, FFmpeg path, disk space, RSS memory, detector status, keep-alive). Returns `503` if PoseLandmarker is unavailable. |

## Video Upload, Queue & Media

| Method | Path | Description |
|---|---|---|
| `POST` | `/api/video/inspect-strikers` | Fast frame-0 inspection (Roboflow two-pass or MediaPipe fallback). Enforces streaming `MAX_UPLOAD_SIZE_MB` limit (`413` on overflow). |
| `POST` | `/api/video/upload` | Streaming video upload (`100 MB` max, `0.8–30.0 s`). Returns `429` if queue is full (`1 running + 3 waiting`). Queues background analysis. |
| `GET` | `/api/video/status/{session_id}` | Polling status (`queued`, `processing`, `completed`, `failed`), `progress`, `current_step`, `queue_position`, `error`, and `result` when complete. |
| `POST` | `/api/video/session/{session_id}/select-striker` | Override locked striker track and re-process. |
| `GET` | `/api/video/original/{filename}` | Stream uploaded video (`Range` supported). Strict filename validation (no glob/traversal). |
| `GET` | `/api/video/annotated/{filename}` | Stream skeleton-annotated H.264 video (`Range` supported). Strict filename validation. |
| `GET` | `/api/video/thumbnail/{filename}` | Fetch JPEG thumbnail. Strict filename validation. |
| `POST` | `/api/video/debug` | Diagnostic pipeline report. **Disabled (`404`) unless `ENABLE_DEBUG_ENDPOINTS=true`.** |
| `GET` | `/api/video/debug/{session_id}` | Diagnostic report for a session. **Disabled (`404`) unless `ENABLE_DEBUG_ENDPOINTS=true`.** |

## Analysis, Sessions & Progress

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/analysis/{session_id}` | Completed biomechanical analysis result (`202` if still processing, `422` if failed). |
| `POST` | `/api/analysis/{session_id}/reanalyze` | Re-score an existing session against a different selected shot type. |
| `GET` | `/api/sessions` | List session history (optional `shot_type`, `category`, `limit`). |
| `GET` | `/api/sessions/{session_id}` | Single session detail. |
| `POST` | `/api/sessions/{session_id}/confirm-shot` | Confirm or override shot type. |
| `DELETE` | `/api/sessions/{session_id}` | Delete session row and associated media files. |
| `GET` | `/api/progress/summary` | Aggregate progress summary across completed sessions. |
| `GET` | `/api/progress/shots` | Shot types with completed history. |
| `GET` | `/api/progress/shots/{shot_type}` | Chronological trend for one shot type. |

## Shots, Reference, Comparison & Evaluation

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/shots` | 25-shot batting catalogue (filterable by `category`, `search`). |
| `GET` | `/api/shots/{id_or_slug}` | Single shot metadata and coaching cues. |
| `GET` | `/api/shots/{id_or_slug}/videos` | Curated external Sikana lesson links (`exact` or `related`). |
| `GET` | `/api/reference/list` | Reference metadata entries. |
| `GET` | `/api/reference/shots/{shot_id_or_slug}` | Reference details for one shot. |
| `POST` | `/api/reference/upload` | Upload custom reference clip (streaming size limit). |
| `GET` | `/api/comparison/references` | Reference benchmark list for comparison. |
| `POST` | `/api/comparison/compare` | Compare a session against a reference or another session. |
| `GET` | `/api/evaluation/report` | Classifier evaluation report (**synthetic benchmark** labelled clearly). |

## Live Batting Coach

| Method | Path | Description |
|---|---|---|
| `POST` | `/api/live/process-frame` | Analyze single base64 frame (capped at `2 MB`). |
| `POST` | `/api/live/analyze-attempt` | Analyze completed live attempt (capped at `300` frames). |
| `GET` | `/api/live/session/{session_id}/attempts` | Attempts recorded in a live session. |
| `WS` | `/api/live/ws/{session_id}` | Bidirectional live frame streaming WebSocket. |

## Real Limits
- Clip duration: **`0.8–30.0 s`** (`MAX_VIDEO_DURATION_SEC`).
- Upload size: **`100 MB`** (`MAX_UPLOAD_SIZE_MB`, exposed via `GET /api/health` → `limits.max_mb`).
- Frame rate: below **`15 fps`** triggers a warning (not a rejection).
