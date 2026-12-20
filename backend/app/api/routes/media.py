"""Short-lived HMAC signed media URL generator (auth + ownership checked)."""

from pathlib import Path
from typing import Any, Dict, Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from backend.app.core.security import sign_media_url
from backend.app.repositories.session_repository import session_repo
from backend.app.services.auth_service import get_current_user

router = APIRouter(prefix="/media", tags=["Media"])


@router.get("/sign")
def sign_media_endpoint(
    kind: Literal["original", "annotated", "thumbnail"] = Query(...),
    name: str = Query(..., min_length=1, max_length=200),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Return a 10-minute signed URL for a media file owned by the authenticated user."""
    uid = str(current_user["id"])
    clean_name = Path(name.replace("\\", "/")).name
    if clean_name != name or ".." in clean_name:
        raise HTTPException(status_code=400, detail="Invalid filename.")

    # Ownership check: filename must belong to one of this user's sessions
    user_sessions = session_repo.list_sessions(limit=500, user_id=uid)
    allowed = False
    for s in user_sessions:
        if kind == "original" and s.get("original_path") and Path(s["original_path"]).name == clean_name:
            allowed = True
            break
        if kind == "annotated" and (
            (s.get("annotated_path") and Path(s["annotated_path"]).name == clean_name)
            or f"{s.get('session_id')}_annotated.mp4" == clean_name
        ):
            allowed = True
            break
        if kind == "thumbnail" and (
            (s.get("thumbnail_path") and Path(s["thumbnail_path"]).name == clean_name)
            or f"{s.get('session_id')}_thumb.jpg" == clean_name
        ):
            allowed = True
            break

    if not allowed:
        raise HTTPException(status_code=404, detail="Media file not found.")

    signed_url = sign_media_url(kind, clean_name, uid, ttl_sec=600)
    return {"url": signed_url, "expires_in_sec": 600}
