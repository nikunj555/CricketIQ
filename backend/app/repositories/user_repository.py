"""User & OTP repository supporting PostgreSQL (via psycopg v3 when AUTH_DATABASE_URL is set)
and SQLite fallback (local development / tests) with an identical interface."""

from __future__ import annotations

import logging
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Optional

from backend.app.core.config import settings

logger = logging.getLogger(__name__)


class UserRepository:
    def __init__(self, sqlite_path: Optional[Path] = None, pg_url: Optional[str] = None):
        self._custom_sqlite_path = str(sqlite_path) if sqlite_path else None
        self._custom_pg_url = pg_url
        self._init_schema()

    @property
    def pg_url(self) -> str:
        if self._custom_pg_url is not None:
            return self._custom_pg_url
        return (settings.AUTH_DATABASE_URL or "").strip()

    @property
    def using_postgres(self) -> bool:
        return self.pg_url.startswith(("postgres://", "postgresql://"))

    @property
    def sqlite_path(self) -> str:
        if self._custom_sqlite_path:
            return self._custom_sqlite_path
        return str(settings.USERS_DB_PATH)

    def set_sqlite_path(self, path: Path | str) -> None:
        self._custom_pg_url = ""
        self._custom_sqlite_path = str(path)
        self._init_schema()

    @contextmanager
    def _conn(self):
        if self.using_postgres:
            import psycopg
            from psycopg.rows import dict_row
            conn = psycopg.connect(self.pg_url, row_factory=dict_row, autocommit=False)
            try:
                yield conn, True
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
        else:
            p = Path(self.sqlite_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(p), timeout=30.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode = WAL;")
            try:
                yield conn, False
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _ph(self, is_pg: bool) -> str:
        return "%s" if is_pg else "?"

    def _init_schema(self) -> None:
        try:
            with self._conn() as (conn, is_pg):
                cur = conn.cursor()
                if is_pg:
                    cur.execute("""
                        CREATE TABLE IF NOT EXISTS users (
                            id TEXT PRIMARY KEY,
                            email TEXT UNIQUE NOT NULL,
                            full_name TEXT NOT NULL,
                            roll_no TEXT,
                            password_hash TEXT NOT NULL,
                            is_verified BOOLEAN NOT NULL DEFAULT FALSE,
                            token_version INTEGER NOT NULL DEFAULT 0,
                            created_at BIGINT NOT NULL,
                            last_login_at BIGINT
                        )
                    """)
                    cur.execute("""
                        CREATE TABLE IF NOT EXISTS email_otps (
                            id TEXT PRIMARY KEY,
                            email TEXT NOT NULL,
                            purpose TEXT NOT NULL,
                            code_hash TEXT NOT NULL,
                            expires_at BIGINT NOT NULL,
                            attempts INTEGER NOT NULL DEFAULT 0,
                            used_at BIGINT,
                            created_at BIGINT NOT NULL
                        )
                    """)
                    cur.execute("CREATE INDEX IF NOT EXISTS idx_otps_email_purpose ON email_otps(email, purpose)")
                else:
                    cur.execute("""
                        CREATE TABLE IF NOT EXISTS users (
                            id TEXT PRIMARY KEY,
                            email TEXT UNIQUE NOT NULL,
                            full_name TEXT NOT NULL,
                            roll_no TEXT,
                            password_hash TEXT NOT NULL,
                            is_verified INTEGER NOT NULL DEFAULT 0,
                            token_version INTEGER NOT NULL DEFAULT 0,
                            created_at INTEGER NOT NULL,
                            last_login_at INTEGER
                        )
                    """)
                    cur.execute("""
                        CREATE TABLE IF NOT EXISTS email_otps (
                            id TEXT PRIMARY KEY,
                            email TEXT NOT NULL,
                            purpose TEXT NOT NULL,
                            code_hash TEXT NOT NULL,
                            expires_at INTEGER NOT NULL,
                            attempts INTEGER NOT NULL DEFAULT 0,
                            used_at INTEGER,
                            created_at INTEGER NOT NULL
                        )
                    """)
                    cur.execute("CREATE INDEX IF NOT EXISTS idx_otps_email_purpose ON email_otps(email, purpose)")
        except Exception as exc:
            logger.warning("Could not initialize user schema on startup: %s", exc)

    @staticmethod
    def _row_to_user(row: Any) -> Optional[Dict[str, Any]]:
        if not row:
            return None
        d = dict(row)
        d["is_verified"] = bool(d.get("is_verified"))
        d["token_version"] = int(d.get("token_version") or 0)
        return d

    # ------------------------------------------------------------------ Users
    def get_user_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        em = email.strip().lower()
        with self._conn() as (conn, is_pg):
            cur = conn.cursor()
            cur.execute(f"SELECT * FROM users WHERE email = {self._ph(is_pg)}", (em,))
            return self._row_to_user(cur.fetchone())

    def get_user_by_id(self, user_id: str) -> Optional[Dict[str, Any]]:
        with self._conn() as (conn, is_pg):
            cur = conn.cursor()
            cur.execute(f"SELECT * FROM users WHERE id = {self._ph(is_pg)}", (user_id,))
            return self._row_to_user(cur.fetchone())

    def create_user(
        self,
        email: str,
        full_name: str,
        password_hash: str,
        roll_no: Optional[str] = None,
        is_verified: bool = False,
    ) -> Dict[str, Any]:
        uid = str(uuid.uuid4())
        now = int(time.time())
        em = email.strip().lower()
        with self._conn() as (conn, is_pg):
            p = self._ph(is_pg)
            cur = conn.cursor()
            cur.execute(
                f"""INSERT INTO users (id, email, full_name, roll_no, password_hash, is_verified, token_version, created_at)
                    VALUES ({p}, {p}, {p}, {p}, {p}, {p}, 0, {p})""",
                (uid, em, full_name.strip(), (roll_no or "").strip() or None, password_hash, is_verified if is_pg else int(is_verified), now),
            )
        return self.get_user_by_id(uid)  # type: ignore[return-value]

    def update_unverified_user(self, email: str, full_name: str, password_hash: str, roll_no: Optional[str] = None) -> None:
        em = email.strip().lower()
        with self._conn() as (conn, is_pg):
            p = self._ph(is_pg)
            cur = conn.cursor()
            cur.execute(
                f"""UPDATE users SET full_name = {p}, roll_no = {p}, password_hash = {p}
                    WHERE email = {p} AND is_verified = {p}""",
                (full_name.strip(), (roll_no or "").strip() or None, password_hash, em, False if is_pg else 0),
            )

    def mark_verified(self, email: str) -> Optional[Dict[str, Any]]:
        em = email.strip().lower()
        with self._conn() as (conn, is_pg):
            p = self._ph(is_pg)
            cur = conn.cursor()
            cur.execute(f"UPDATE users SET is_verified = {p} WHERE email = {p}", (True if is_pg else 1, em))
        return self.get_user_by_email(em)

    def update_last_login(self, user_id: str) -> None:
        now = int(time.time())
        with self._conn() as (conn, is_pg):
            p = self._ph(is_pg)
            cur = conn.cursor()
            cur.execute(f"UPDATE users SET last_login_at = {p} WHERE id = {p}", (now, user_id))

    def update_password_and_bump_version(self, user_id: str, new_password_hash: str) -> None:
        with self._conn() as (conn, is_pg):
            p = self._ph(is_pg)
            cur = conn.cursor()
            cur.execute(
                f"UPDATE users SET password_hash = {p}, token_version = token_version + 1 WHERE id = {p}",
                (new_password_hash, user_id),
            )

    def delete_user(self, user_id: str, email: str) -> None:
        em = email.strip().lower()
        with self._conn() as (conn, is_pg):
            p = self._ph(is_pg)
            cur = conn.cursor()
            cur.execute(f"DELETE FROM email_otps WHERE email = {p}", (em,))
            cur.execute(f"DELETE FROM users WHERE id = {p}", (user_id,))

    # ------------------------------------------------------------------ OTPs
    def create_otp(self, email: str, purpose: str, code_hash: str, ttl_sec: int = 600) -> str:
        otp_id = str(uuid.uuid4())
        now = int(time.time())
        exp = now + ttl_sec
        em = email.strip().lower()
        with self._conn() as (conn, is_pg):
            p = self._ph(is_pg)
            cur = conn.cursor()
            # Invalidate prior unused OTPs for same email+purpose
            cur.execute(
                f"UPDATE email_otps SET used_at = {p} WHERE email = {p} AND purpose = {p} AND used_at IS NULL",
                (now, em, purpose),
            )
            cur.execute(
                f"""INSERT INTO email_otps (id, email, purpose, code_hash, expires_at, attempts, used_at, created_at)
                    VALUES ({p}, {p}, {p}, {p}, {p}, 0, NULL, {p})""",
                (otp_id, em, purpose, code_hash, exp, now),
            )
        return otp_id

    def get_latest_otp(self, email: str, purpose: str) -> Optional[Dict[str, Any]]:
        em = email.strip().lower()
        with self._conn() as (conn, is_pg):
            p = self._ph(is_pg)
            cur = conn.cursor()
            cur.execute(
                f"""SELECT * FROM email_otps
                    WHERE email = {p} AND purpose = {p}
                    ORDER BY created_at DESC LIMIT 1""",
                (em, purpose),
            )
            row = cur.fetchone()
            return dict(row) if row else None

    def increment_otp_attempts(self, otp_id: str) -> int:
        with self._conn() as (conn, is_pg):
            p = self._ph(is_pg)
            cur = conn.cursor()
            cur.execute(f"UPDATE email_otps SET attempts = attempts + 1 WHERE id = {p}", (otp_id,))
            cur.execute(f"SELECT attempts FROM email_otps WHERE id = {p}", (otp_id,))
            row = cur.fetchone()
            return int(row["attempts"]) if row else 0

    def mark_otp_used(self, otp_id: str) -> None:
        now = int(time.time())
        with self._conn() as (conn, is_pg):
            p = self._ph(is_pg)
            cur = conn.cursor()
            cur.execute(f"UPDATE email_otps SET used_at = {p} WHERE id = {p}", (now, otp_id))


user_repo = UserRepository()
