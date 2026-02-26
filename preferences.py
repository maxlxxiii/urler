"""Persistent user preferences (e.g. generation spectrum)."""
import json
from pathlib import Path

from config import DATA_DIR

PREFERENCES_PATH = DATA_DIR / "preferences.json"
GENERATION_SPECTRUM_MIN = 1
GENERATION_SPECTRUM_MAX = 5
GENERATION_SPECTRUM_DEFAULT = 3


def get_generation_spectrum() -> int:
    """Return saved generation spectrum (1-5). Default 3 if missing or invalid."""
    if not PREFERENCES_PATH.exists():
        return GENERATION_SPECTRUM_DEFAULT
    try:
        data = json.loads(PREFERENCES_PATH.read_text())
        val = data.get("generation_spectrum", GENERATION_SPECTRUM_DEFAULT)
        if isinstance(val, int) and GENERATION_SPECTRUM_MIN <= val <= GENERATION_SPECTRUM_MAX:
            return val
    except (OSError, json.JSONDecodeError, TypeError):
        pass
    return GENERATION_SPECTRUM_DEFAULT


def set_generation_spectrum(value: int) -> None:
    """Persist generation spectrum (clamped to 1-5). Creates data dir and file if needed."""
    value = max(GENERATION_SPECTRUM_MIN, min(GENERATION_SPECTRUM_MAX, value))
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    data = {}
    if PREFERENCES_PATH.exists():
        try:
            data = json.loads(PREFERENCES_PATH.read_text())
        except (OSError, json.JSONDecodeError):
            pass
    if not isinstance(data, dict):
        data = {}
    data["generation_spectrum"] = value
    PREFERENCES_PATH.write_text(json.dumps(data, indent=2))
