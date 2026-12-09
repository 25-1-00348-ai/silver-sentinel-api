"""App settings. SUPABASE_URL and SUPABASE_KEY are read by supabase_client."""
import os


def load():
    origins = os.environ.get("ALLOWED_ORIGINS", "")
    return {
        "SESSION_SECRET": os.environ.get("SESSION_SECRET", ""),
        "GOOGLE_CLIENT_ID": [c.strip() for c in os.environ.get("GOOGLE_CLIENT_ID", "").split(",")
                             if c.strip()],
        "CRON_SECRET": os.environ.get("CRON_SECRET", ""),
        "APPEAL_EMAIL": os.environ.get("APPEAL_EMAIL", ""),
        "WEB_PROXY_KEY": os.environ.get("SILVER_SENTINEL_WEB_PROXY_KEY", ""),
        "API_PROXY_KEY": os.environ.get("SILVER_SENTINEL_API_PROXY_KEY", ""),
        "VERCEL_ENV": os.environ.get("VERCEL_ENV", ""),
        "ALLOWED_ORIGINS": {o.strip().rstrip("/") for o in origins.split(",") if o.strip()},
        "LOG_LEVEL": os.environ.get("LOG_LEVEL", "INFO"),
    }
