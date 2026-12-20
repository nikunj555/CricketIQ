import os
from pathlib import Path

# Prevent WinError 1450 memory paging exhaustion on Windows
os.environ["TF_ENABLE_ONEDNN_OPTS"] = "0"
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["OMP_NUM_THREADS"] = "1"

BASE_DIR = Path(__file__).resolve().parent.parent.parent
ROOT_DIR = BASE_DIR.parent

# Load local environment overrides if .env exists
try:
    from dotenv import load_dotenv
    env_file = ROOT_DIR / ".env"
    if env_file.exists():
        load_dotenv(env_file)
except ImportError:
    pass

class Settings:
    ROOT_DIR: Path = ROOT_DIR
    BASE_DIR: Path = BASE_DIR
    PROJECT_NAME: str = "CricketIQ — Explainable AI Cricket Batting Technique Analyzer"
    VERSION: str = "1.0.0"
    API_PREFIX: str = "/api"
    HOST: str = os.getenv("HOST", "127.0.0.1")
    PORT: int = int(os.getenv("PORT", "8000"))
    
    # Environment
    ENV: str = os.getenv("ENV", "development").strip().lower()

    # Storage directories
    STORAGE_DIR: Path = Path(os.getenv("STORAGE_DIR", str(ROOT_DIR / "storage")))
    UPLOADS_DIR: Path = STORAGE_DIR / "uploads"
    ANNOTATED_DIR: Path = STORAGE_DIR / "annotated"
    THUMBNAILS_DIR: Path = STORAGE_DIR / "thumbnails"
    PUBLIC_DIR: Path = STORAGE_DIR / "public"
    DATA_DIR: Path = Path(os.getenv("DATA_DIR", str(STORAGE_DIR.parent / "data")))

    @property
    def DB_PATH(self) -> Path:
        custom = os.getenv("DATABASE_URL") or os.getenv("DB_PATH")
        if custom:
            return Path(custom)
        return self.DATA_DIR / "cricketiq.db"

    @DB_PATH.setter
    def DB_PATH(self, value: Path):
        os.environ["DB_PATH"] = str(value)

    @property
    def USERS_DB_PATH(self) -> Path:
        custom = os.getenv("USERS_DB_PATH")
        if custom:
            return Path(custom)
        return self.DB_PATH.parent / "users.db"

    # Auth & Email configuration (values come from env; never hard-code secrets)
    JWT_SECRET: str = os.getenv("JWT_SECRET", "").strip()
    JWT_EXPIRE_HOURS: int = int(os.getenv("JWT_EXPIRE_HOURS", "12"))
    JKLU_EMAIL_DOMAINS: list = [
        d.strip().lower().lstrip("@")
        for d in os.getenv("JKLU_EMAIL_DOMAINS", "jklu.edu.in").split(",")
        if d.strip()
    ]
    AUTH_DATABASE_URL: str = os.getenv("AUTH_DATABASE_URL", "").strip()
    SMTP_HOST: str = os.getenv("SMTP_HOST", "").strip()
    SMTP_PORT: int = int(os.getenv("SMTP_PORT", "587"))
    SMTP_USER: str = os.getenv("SMTP_USER", "").strip()
    SMTP_PASSWORD: str = os.getenv("SMTP_PASSWORD", "").strip()
    SMTP_FROM: str = os.getenv("SMTP_FROM", "").strip()
    
    # Model assets
    MODEL_ASSET_PATH: Path = BASE_DIR / "app" / "models" / "assets" / "pose_landmarker_full.task"
    HAND_MODEL_PATH: Path = BASE_DIR / "app" / "models" / "assets" / "hand_landmarker.task"
    PHASE_MODEL_PATH: Path = BASE_DIR / "app" / "models" / "assets" / "phase_bilstm.pt"
    
    # Roboflow object detector configuration (RF-DETR hosted inference)
    ROBOFLOW_API_KEY: str = os.getenv("ROBOFLOW_API_KEY", "").strip()
    ROBOFLOW_MODEL_ID: str = os.getenv("ROBOFLOW_MODEL_ID", "nikunjs-workspace-a3ulh/cricketiq-1-rfdetr-small-t1").strip()
    ROBOFLOW_BASE_URL: str = os.getenv("ROBOFLOW_BASE_URL", "https://serverless.roboflow.com").rstrip("/")
    ROBOFLOW_CONFIDENCE_THRESHOLD: float = float(os.getenv("ROBOFLOW_CONFIDENCE_THRESHOLD", "0.35"))
    ROBOFLOW_MAX_CALLS_PER_VIDEO: int = int(os.getenv("ROBOFLOW_MAX_CALLS_PER_VIDEO", "15"))
    ROBOFLOW_TIMEOUT_SEC: float = float(os.getenv("ROBOFLOW_TIMEOUT_SEC", "8.0"))

    # Keep-alive self-ping configuration (prevents cloud services like Render free tier from idling)
    KEEP_ALIVE_URL: str = os.getenv("KEEP_ALIVE_URL", os.getenv("RENDER_EXTERNAL_URL", "")).strip()
    KEEP_ALIVE_INTERVAL_SEC: int = int(os.getenv("KEEP_ALIVE_INTERVAL_SEC", "540"))  # 9 minutes

    # Feature flags & validation gates
    ENABLE_EXPERIMENTAL_BAT_BALL: bool = os.getenv("ENABLE_EXPERIMENTAL_BAT_BALL", "false").lower() == "true"
    # Give feedback for every catalogue shot that has reference ranges, labelled "baseline guidance"
    # when it is not calibrated on enough labelled clips. Set false to restore preview-only gating.
    ALLOW_BASELINE_GUIDANCE: bool = os.getenv("ALLOW_BASELINE_GUIDANCE", "true").lower() == "true"
    # Show "this looks like another shot" only when the classifier is very sure. Set false to disable.
    SHOT_MISMATCH_NOTICE: bool = os.getenv("SHOT_MISMATCH_NOTICE", "true").lower() == "true"
    ENABLE_HAND_LANDMARKER: bool = os.getenv("ENABLE_HAND_LANDMARKER", "false").lower() == "true"
    MIN_CLIPS_FOR_SUPPORTED_SHOT: int = int(os.getenv("MIN_CLIPS_FOR_SUPPORTED_SHOT", "8"))
    MIN_BATTERS_FOR_SUPPORTED_SHOT: int = int(os.getenv("MIN_BATTERS_FOR_SUPPORTED_SHOT", "2"))
    LABELED_FIXTURES_DIR: Path = BASE_DIR / "tests" / "fixtures" / "labeled"
    
    # Upload limits & debug
    MAX_UPLOAD_SIZE_MB: int = int(os.getenv("MAX_UPLOAD_SIZE_MB", "100"))
    MEDIA_RETENTION_HOURS: int = int(os.getenv("MEDIA_RETENTION_HOURS", "24"))
    ENABLE_DEBUG_ENDPOINTS: bool = os.getenv("ENABLE_DEBUG_ENDPOINTS", "false").lower() == "true"
    ALLOWED_EXTENSIONS: set = {".mp4", ".mov", ".avi", ".webm", ".mkv", ".m4v"}
    MAX_FRAMES_TO_PROCESS: int = int(os.getenv("MAX_FRAMES_TO_PROCESS", "900"))
    MAX_VIDEO_DURATION_SEC: float = float(os.getenv("MAX_VIDEO_DURATION_SEC", "30.0"))
    DEFAULT_SAMPLE_RATE: int = 1       # 1 = every frame
    
    # CORS (localhost dev ports only by default; set exact Vercel origin in CORS_ORIGINS env)
    CORS_ORIGINS: list = [
        origin.strip() for origin in os.getenv(
            "CORS_ORIGINS",
            "http://localhost:5173,http://127.0.0.1:5173,http://localhost:3000,http://127.0.0.1:3000"
        ).split(",") if origin.strip()
    ]

settings = Settings()

# Ensure storage & data directories exist
os.makedirs(settings.UPLOADS_DIR, exist_ok=True)
os.makedirs(settings.ANNOTATED_DIR, exist_ok=True)
os.makedirs(settings.THUMBNAILS_DIR, exist_ok=True)
os.makedirs(settings.PUBLIC_DIR, exist_ok=True)
os.makedirs(settings.DATA_DIR, exist_ok=True)
