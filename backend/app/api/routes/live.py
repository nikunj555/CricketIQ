import json
import logging
from typing import List, Dict, Any, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, WebSocketDisconnect
from backend.app.schemas.live import (
    LiveFrameRequest,
    LivePoseState,
    LiveAttemptFeedback,
    LiveAttemptPayload,
    LiveSessionSummary,
)
from backend.app.services.live_coach_service import live_coach_service
from backend.app.services.auth_service import get_current_user, resolve_user_from_token_str

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/live", tags=["Live Batting Coach"])


def _scoped_live_session_id(user_id: str, session_id: str) -> str:
    return f"u_{user_id}:{session_id}"


@router.post("/process-frame", response_model=LivePoseState)
def process_live_frame(
    payload: LiveFrameRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    img = live_coach_service.decode_base64_image(payload.image_base64)
    if img is None:
        raise HTTPException(status_code=400, detail="Invalid base64 image data")

    session_id = _scoped_live_session_id(str(current_user["id"]), payload.session_id or "default_live_session")
    res = live_coach_service.process_live_frame(
        session_id=session_id,
        image_bgr=img,
        timestamp_ms=payload.timestamp_ms,
        handedness=payload.handedness,
        shot_hint=payload.shot_hint or "Cover Drive",
        manual_trigger=payload.manual_trigger
    )
    return res

@router.post("/analyze-attempt", response_model=LiveAttemptFeedback)
def analyze_attempt(
    payload: LiveAttemptPayload,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    frames_dict = [f.model_dump() for f in payload.frames]
    scoped_id = _scoped_live_session_id(str(current_user["id"]), payload.session_id)
    feedback = live_coach_service.analyze_completed_attempt(
        session_id=scoped_id,
        shot_type=payload.shot_type,
        handedness=payload.handedness,
        camera_angle=payload.camera_angle,
        provided_frames=frames_dict,
        video_base64=payload.video_base64
    )
    return feedback

@router.get("/session/{session_id}/attempts", response_model=List[LiveAttemptFeedback])
def get_session_attempts(
    session_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    scoped_id = _scoped_live_session_id(str(current_user["id"]), session_id)
    sess = live_coach_service.get_or_create_session(scoped_id)
    return sess.completed_attempts

@router.websocket("/ws/{session_id}")
async def live_stream_websocket(
    websocket: WebSocket,
    session_id: str,
    token: Optional[str] = Query(default=None),
):
    """
    Bidirectional WebSocket stream for ultra-low latency live camera tracking.
    Client must pass ?token=<jwt>. Closes with code 1008 if invalid.
    """
    user = resolve_user_from_token_str(token)
    if not user:
        await websocket.close(code=1008)
        return

    scoped_id = _scoped_live_session_id(str(user["id"]), session_id)
    await websocket.accept()
    sess = live_coach_service.get_or_create_session(scoped_id)
    logger.info(f"WebSocket client connected for live session {scoped_id}")

    try:
        while True:
            raw_text = await websocket.receive_text()
            data = json.loads(raw_text)
            action = data.get("action", "frame")

            if action == "frame":
                b64 = data.get("image_base64", "")
                if len(b64) > 2_000_000:
                    await websocket.send_text(json.dumps({"type": "error", "detail": "Frame too large"}))
                    continue
                ts = data.get("timestamp_ms", 0.0)
                handedness = data.get("handedness", "Right")
                shot_hint = data.get("shot_hint", "Cover Drive")
                manual = data.get("manual_trigger")

                img = live_coach_service.decode_base64_image(b64)
                if img is not None:
                    pose_state = live_coach_service.process_live_frame(
                        session_id=scoped_id,
                        image_bgr=img,
                        timestamp_ms=ts,
                        handedness=handedness,
                        shot_hint=shot_hint,
                        manual_trigger=manual
                    )
                    
                    # If shot just completed automatically, generate feedback immediately!
                    if pose_state.state == "shot_completed":
                        feedback = live_coach_service.analyze_completed_attempt(
                            session_id=scoped_id,
                            shot_type=shot_hint,
                            handedness=handedness
                        )
                        await websocket.send_text(json.dumps({
                            "type": "attempt_feedback",
                            "data": feedback.model_dump()
                        }))
                    else:
                        await websocket.send_text(json.dumps({
                            "type": "pose_state",
                            "data": pose_state.model_dump()
                        }))

            elif action == "analyze_now":
                shot_hint = data.get("shot_hint", "Cover Drive")
                handedness = data.get("handedness", "Right")
                feedback = live_coach_service.analyze_completed_attempt(
                    session_id=scoped_id,
                    shot_type=shot_hint,
                    handedness=handedness
                )
                await websocket.send_text(json.dumps({
                    "type": "attempt_feedback",
                    "data": feedback.model_dump()
                }))

    except WebSocketDisconnect:
        logger.info(f"WebSocket client disconnected for session {scoped_id}")
    except (RuntimeError, ValueError, OSError) as e:
        logger.exception(f"WebSocket error for session {scoped_id}: {e}")
        try:
            await websocket.close()
        except (RuntimeError, OSError):
            pass
