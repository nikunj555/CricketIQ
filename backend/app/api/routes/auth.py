"""Authentication routes under /api/auth."""

from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, status

from backend.app.core.config import settings
from backend.app.core.security import verify_password
from backend.app.repositories.session_repository import session_repo
from backend.app.repositories.user_repository import user_repo
from backend.app.schemas.auth import (
    AuthTokenResponse,
    ChangePasswordRequest,
    DeleteAccountRequest,
    ForgotPasswordRequest,
    GenericMessageResponse,
    LoginRequest,
    ResendCodeRequest,
    ResetPasswordRequest,
    SignupRequest,
    UserPublic,
    VerifyEmailRequest,
)
from backend.app.services import auth_service

router = APIRouter(prefix="/auth", tags=["Authentication"])


@router.post("/signup", status_code=status.HTTP_202_ACCEPTED, response_model=GenericMessageResponse)
def signup_endpoint(payload: SignupRequest, request: Request, background_tasks: BackgroundTasks):
    ip = auth_service.get_client_ip(request)
    msg = auth_service.signup(
        full_name=payload.full_name,
        raw_email=payload.email,
        password=payload.password,
        roll_no=payload.roll_no,
        ip=ip,
        background_tasks=background_tasks,
    )
    return GenericMessageResponse(message=msg)


@router.post("/verify-email", response_model=AuthTokenResponse)
def verify_email_endpoint(payload: VerifyEmailRequest):
    return auth_service.verify_email(payload.email, payload.code)


@router.post("/resend-code", status_code=status.HTTP_202_ACCEPTED, response_model=GenericMessageResponse)
def resend_code_endpoint(payload: ResendCodeRequest, background_tasks: BackgroundTasks):
    msg = auth_service.resend_code(payload.email, background_tasks=background_tasks)
    return GenericMessageResponse(message=msg)


@router.post("/login", response_model=AuthTokenResponse)
def login_endpoint(payload: LoginRequest, request: Request):
    ip = auth_service.get_client_ip(request)
    return auth_service.login(payload.email, payload.password, ip=ip)


@router.post("/forgot-password", status_code=status.HTTP_202_ACCEPTED, response_model=GenericMessageResponse)
def forgot_password_endpoint(payload: ForgotPasswordRequest, background_tasks: BackgroundTasks):
    msg = auth_service.forgot_password(payload.email, background_tasks=background_tasks)
    return GenericMessageResponse(message=msg)


@router.post("/reset-password", response_model=GenericMessageResponse)
def reset_password_endpoint(payload: ResetPasswordRequest):
    msg = auth_service.reset_password(payload.email, payload.code, payload.new_password)
    return GenericMessageResponse(message=msg)


@router.get("/me", response_model=UserPublic)
def me_endpoint(current_user: Dict[str, Any] = Depends(auth_service.get_current_user)):
    return auth_service.to_public_user(current_user)


@router.post("/change-password", response_model=GenericMessageResponse)
def change_password_endpoint(
    payload: ChangePasswordRequest,
    current_user: Dict[str, Any] = Depends(auth_service.get_current_user),
):
    msg = auth_service.change_password(current_user, payload.old_password, payload.new_password)
    return GenericMessageResponse(message=msg)


@router.delete("/me", response_model=GenericMessageResponse)
def delete_me_endpoint(
    payload: DeleteAccountRequest,
    current_user: Dict[str, Any] = Depends(auth_service.get_current_user),
):
    if not verify_password(payload.password, current_user["password_hash"]):
        raise HTTPException(status_code=400, detail="Password is incorrect.")

    uid = str(current_user["id"])
    # Delete all sessions & media belonging to this user
    user_sessions = session_repo.list_sessions(limit=1000, user_id=uid)
    for s in user_sessions:
        sid = s.get("session_id")
        if s.get("original_path"):
            Path(s["original_path"]).unlink(missing_ok=True)
        (settings.ANNOTATED_DIR / f"{sid}_annotated.mp4").unlink(missing_ok=True)
        (settings.THUMBNAILS_DIR / f"{sid}_thumb.jpg").unlink(missing_ok=True)
        session_repo.delete_session(sid, user_id=uid)

    user_repo.delete_user(uid, current_user["email"])
    return GenericMessageResponse(message="Account and associated data deleted.")


@router.get("/dev-otp")
def dev_otp_endpoint(email: str):
    """Test/development-only endpoint to read the last OTP. Disabled (404) in production."""
    if settings.ENV == "production":
        raise HTTPException(status_code=404, detail="Not Found")
    code = auth_service.get_dev_last_otp(email)
    if not code:
        raise HTTPException(status_code=404, detail="No OTP found for email.")
    return {"email": email.strip().lower(), "code": code}
