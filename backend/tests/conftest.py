import os
import shutil
import tempfile
import pytest
from pathlib import Path

# Threading & TF optimizations
os.environ["TF_ENABLE_ONEDNN_OPTS"] = "0"
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["OMP_NUM_THREADS"] = "1"

# Create an isolated temporary directory and database file for the test session
_test_dir = tempfile.mkdtemp(prefix="cricketiq_test_db_")
_test_db = Path(_test_dir) / "test_cricketiq.db"

# Set environment variables immediately at conftest load time before any module imports
_test_users_db = Path(_test_dir) / "test_users.db"
os.environ["DATABASE_URL"] = str(_test_db)
os.environ["DB_PATH"] = str(_test_db)
os.environ["USERS_DB_PATH"] = str(_test_users_db)
os.environ["AUTH_DATABASE_URL"] = ""
os.environ.setdefault("ENV", "development")

from backend.app.core.config import settings
from backend.app.repositories.session_repository import session_repo
from backend.app.repositories.user_repository import user_repo

# Explicitly point settings and repos to the temporary databases
settings.DB_PATH = _test_db
settings.AUTH_DATABASE_URL = ""
session_repo.set_db_path(_test_db)
user_repo.set_sqlite_path(_test_users_db)


@pytest.fixture(scope="session", autouse=True)
def isolated_test_database():
    """
    Guarantees that every test in the suite operates on the temporary database.
    Verifies that the production database path is not being used.
    """
    real_db_path = settings.STORAGE_DIR / "cricketiq.db"
    assert Path(settings.DB_PATH).resolve() != real_db_path.resolve(), (
        f"CRITICAL: Tests must not use production database {real_db_path}!"
    )
    assert Path(session_repo.db_path).resolve() != real_db_path.resolve(), (
        f"CRITICAL: session_repo must not use production database {real_db_path}!"
    )
    
    yield _test_db

    # Clean up test database directory after all tests complete
    try:
        shutil.rmtree(_test_dir, ignore_errors=True)
    except Exception:
        pass


def make_test_auth_headers(email: str = "suite@jklu.edu.in", name: str = "Test Suite Batter") -> dict:
    """Create (or reuse) a verified test user directly via UserRepository and return Bearer headers."""
    from backend.app.core.security import create_access_token, hash_password
    norm = email.strip().lower()
    user = user_repo.get_user_by_email(norm)
    if not user:
        user = user_repo.create_user(
            email=norm,
            full_name=name,
            password_hash=hash_password("TestPass123"),
            roll_no="2023BTECH999",
        )
        user_repo.mark_verified(norm)
        user = user_repo.get_user_by_email(norm)
    elif not user.get("is_verified"):
        user_repo.mark_verified(norm)
        user = user_repo.get_user_by_email(norm)
    token = create_access_token(
        user_id=str(user["id"]),
        email=str(user["email"]),
        token_version=int(user.get("token_version") or 0),
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="session")
def auth_headers() -> dict:
    return make_test_auth_headers()


@pytest.fixture(scope="session")
def auth_client(auth_headers):
    from fastapi.testclient import TestClient
    from backend.app.main import app
    c = TestClient(app)
    c.headers.update(auth_headers)
    return c
