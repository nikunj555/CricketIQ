"""HTTPS transactional email delivery (Brevo API over port 443).

Render free tier blocks outbound SMTP ports 25, 465, and 587, so OTP emails
are sent over HTTPS using Brevo's transactional email API.
"""

from __future__ import annotations

import logging
import time

import requests

from backend.app.core.config import settings

logger = logging.getLogger(__name__)

BREVO_API_URL = "https://api.brevo.com/v3/smtp/email"
REQUEST_TIMEOUT_SEC = 10
MAX_RETRIES = 1  # 1 retry after initial attempt (2 attempts total)


def is_email_configured() -> bool:
    """True when the HTTPS email provider has all required credentials configured."""
    if settings.EMAIL_PROVIDER != "brevo":
        return False
    return bool(settings.BREVO_API_KEY and settings.MAIL_FROM_EMAIL)


def send_otp_email(to_email: str, code: str, purpose: str = "verify") -> bool:
    """Send a 6-digit OTP via Brevo HTTPS API (port 443).

    - In non-production without credentials configured, logs the code locally for dev/tests.
    - In production without credentials configured, logs an error and raises RuntimeError.
    - Logs ONLY status codes and error class names — never the API key, OTP code, or body.
    - Returns True if sent (or dev-logged), False if the provider failed after retry.
    """
    subject = (
        "Your CricketIQ verification code"
        if purpose == "verify"
        else "Your CricketIQ password reset code"
    )
    text_content = (
        f"Your CricketIQ verification code is {code}. It expires in 10 minutes. "
        "If you did not request this, ignore this email."
    )

    if not is_email_configured():
        if settings.ENV == "production":
            logger.error("Email provider (%s) is not configured in production; cannot send OTP.", settings.EMAIL_PROVIDER)
            raise RuntimeError("Email service not configured.")
        logger.info("[DEV EMAIL] To=%s | Purpose=%s | Code=%s", to_email, purpose, code)
        return True

    payload = {
        "sender": {
            "name": settings.MAIL_FROM_NAME or "CricketIQ",
            "email": settings.MAIL_FROM_EMAIL,
        },
        "to": [{"email": to_email}],
        "subject": subject,
        "textContent": text_content,
    }
    headers = {
        "api-key": settings.BREVO_API_KEY,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }

    for attempt in range(MAX_RETRIES + 1):
        try:
            resp = requests.post(
                BREVO_API_URL,
                json=payload,
                headers=headers,
                timeout=REQUEST_TIMEOUT_SEC,
            )
            status = resp.status_code
            if 200 <= status < 300:
                logger.info("Brevo OTP email sent (purpose=%s, status=%d).", purpose, status)
                return True
            logger.error(
                "Brevo email provider returned error status=%d (purpose=%s, attempt=%d/%d).",
                status,
                purpose,
                attempt + 1,
                MAX_RETRIES + 1,
            )
            # Do not retry client errors (4xx) other than 429
            if 400 <= status < 500 and status != 429:
                return False
        except requests.Timeout:
            logger.error(
                "Brevo email request timed out after %ds (purpose=%s, attempt=%d/%d).",
                REQUEST_TIMEOUT_SEC,
                purpose,
                attempt + 1,
                MAX_RETRIES + 1,
            )
        except requests.RequestException as exc:
            logger.error(
                "Brevo email request failed with %s (purpose=%s, attempt=%d/%d).",
                type(exc).__name__,
                purpose,
                attempt + 1,
                MAX_RETRIES + 1,
            )
        if attempt < MAX_RETRIES:
            time.sleep(0.5)

    return False
