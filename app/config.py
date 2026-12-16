import logging
import os
from dotenv import load_dotenv

load_dotenv()
# Keep CrewAI quiet and offline-friendly
os.environ.setdefault("CREWAI_DISABLE_TELEMETRY", "true")
os.environ.setdefault("OTEL_SDK_DISABLED", "true")
os.environ.setdefault("CREWAI_TRACING_ENABLED", "false")

GROQ_API_KEY = os.getenv("GROQ_API_KEY", "").strip()
GROQ_MODEL = os.getenv("GROQ_MODEL", "").strip() or "openai/gpt-oss-120b"
DATABASE_URL = os.getenv("DATABASE_URL", "").strip() or "sqlite:///./briefready.db"
TEAM_PASSWORD = os.getenv("TEAM_PASSWORD", "").strip()
DISABLE_AUTH = os.getenv("DISABLE_AUTH", "").strip().lower() in ("1", "true", "yes", "on")
DEFAULT_JWT_SECRET = "briefready-dev-secret-change-in-prod"
JWT_SECRET = os.getenv("JWT_SECRET", "").strip() or os.getenv("SESSION_SECRET", "").strip() or DEFAULT_JWT_SECRET
JWT_EXPIRY_HOURS = int(os.getenv("JWT_EXPIRY_HOURS", "").strip() or 168)

if not DISABLE_AUTH and JWT_SECRET == DEFAULT_JWT_SECRET:
    logging.getLogger("briefready").warning(
        "JWT_SECRET is using the default placeholder while DISABLE_AUTH is false. "
        "Set a strong JWT_SECRET environment variable in production."
    )

# Optional email integration (leave blank to keep copy/paste mode)
SMTP_USER = os.getenv("SMTP_USER", "").strip()
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "").strip()
SMTP_HOST = os.getenv("SMTP_HOST", "").strip() or ("smtp.gmail.com" if SMTP_USER else "")
SMTP_PORT = int(os.getenv("SMTP_PORT", "").strip() or 587)
SMTP_FROM = os.getenv("SMTP_FROM", "").strip() or SMTP_USER
IMAP_USER = os.getenv("IMAP_USER", "").strip() or SMTP_USER
IMAP_PASSWORD = os.getenv("IMAP_PASSWORD", "").strip() or SMTP_PASSWORD
IMAP_HOST = os.getenv("IMAP_HOST", "").strip() or ("imap.gmail.com" if IMAP_USER else "")
IMAP_PORT = int(os.getenv("IMAP_PORT", "").strip() or 993)
