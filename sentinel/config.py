"""Environment variables. Values are never committed."""
import os


def load():
    origins = os.environ.get("ALLOWED_ORIGINS", "")
    return {
        "DATABASE_URL": os.environ.get("DATABASE_URL", ""),
        "SESSION_SECRET": os.environ.get("SESSION_SECRET", ""),
        "CRON_SECRET": os.environ.get("CRON_SECRET", ""),
        "APPEAL_EMAIL": os.environ.get("APPEAL_EMAIL", ""),
        "ALLOWED_ORIGINS": {o.strip().rstrip("/") for o in origins.split(",") if o.strip()},
        "LOG_LEVEL": os.environ.get("LOG_LEVEL", "INFO"),
    }
