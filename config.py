"""Load configuration from environment."""
import os
from pathlib import Path

from dotenv import load_dotenv

# Load .env from project root
load_dotenv(Path(__file__).resolve().parent / ".env")


def get(key: str, default: str = "") -> str:
    return os.environ.get(key, default).strip()


# Required
MINIMAX_API_KEY = get("MINIMAX_API_KEY")
TELEGRAM_BOT_TOKEN = get("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = get("TELEGRAM_CHAT_ID")

# Optional
CLOUDFLARE_API_TOKEN = get("CLOUDFLARE_API_TOKEN")
CLOUDFLARE_ACCOUNT_ID = get("CLOUDFLARE_ACCOUNT_ID")
CACHE_AVAILABILITY = get("CACHE_AVAILABILITY", "0").lower() in ("1", "true", "yes")
CACHE_TTL_DAYS = int(get("CACHE_TTL_DAYS", "7") or "7")

# Loop limits (when running until stopped)
_loop_hours = get("LOOP_MAX_HOURS", "24")
LOOP_MAX_HOURS = int(_loop_hours) if _loop_hours.isdigit() else 24
_loop_cost = get("LOOP_MAX_COST_USD", "5.0")
try:
    LOOP_MAX_COST_USD = float(_loop_cost) if _loop_cost else 5.0
except (ValueError, TypeError):
    LOOP_MAX_COST_USD = 5.0

# Branding
APP_NAME = get("APP_NAME", "Urler") or "Urler"

# Paths
PROJECT_ROOT = Path(__file__).resolve().parent
DATA_DIR = PROJECT_ROOT / "data"
COST_DB_PATH = DATA_DIR / "cost.db"
CACHE_DB_PATH = DATA_DIR / "availability_cache.db"
RESULTS_JSON_PATH = DATA_DIR / "results.json"
REGISTRY_PATH = DATA_DIR / "domain_score_registry.json"
