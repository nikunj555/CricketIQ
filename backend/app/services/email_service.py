"""SMTP email delivery for OTP verification and password reset codes."""

from __future__ import annotations

import logging
import smtplib
from email.message import EmailMessage

from backend.app.core.config import settings

logger = logging.getLogger(__name__)


def is_smtp_configured() -> bool:
    return bool(settings.SMTP_HOST and settings.SMTP_USER and settings.SMTP_PASSWORD)


def send_otp_email(to_email: str, code: str, purpose: str = "verify") -> None:
    """Send a 6-digit OTP via SMTP STARTTLS.
    In non-production without SMTP configured, logs the code for local development/tests ONLY.
    In production without SMTP configured, logs an error and raises RuntimeError.
    """
    subject = (
        "Your CricketIQ verification code"
        if purpose == "verify"
        else "Your CricketIQ password reset code"
    )
    body = (
        f"Your CricketIQ verification code is {code}. It expires in 10 minutes. "
        "If you did not request this, ignore this email."
    )

    if not is_smtp_configured():
        if settings.ENV == "production":
            logger.error("SMTP is not configured in production; cannot send OTP email.")
            raise RuntimeError("Email service not configured.")
        logger.info("[DEV EMAIL] To=%s | Purpose=%s | Code=%s", to_email, purpose, code)
        return

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = settings.SMTP_FROM or settings.SMTP_USER
    msg["To"] = to_email
    msg.set_content(body)

    try:
        with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=15) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
            server.send_message(msg)
    except Exception as exc:
        logger.error("Failed to send OTP email to %s: %s", to_email, type(exc).__name__)
        raise
