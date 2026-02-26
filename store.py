"""Optional persistence: availability cache and run data."""
import sqlite3
import time
from pathlib import Path


def _ensure_cache_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS availability_cache (
                domain TEXT PRIMARY KEY,
                available INTEGER NOT NULL,
                checked_at REAL NOT NULL
            )
        """)
        conn.commit()
    finally:
        conn.close()


def get_cached_availability(db_path: Path, domain: str, ttl_days: float) -> bool | None:
    """Return cached available (True/False) or None if miss or expired."""
    _ensure_cache_db(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT available, checked_at FROM availability_cache WHERE domain = ?",
            (domain,),
        ).fetchone()
        if not row:
            return None
        available, checked_at = row
        if (time.time() - checked_at) > ttl_days * 86400:
            return None
        return bool(available)
    finally:
        conn.close()


def set_cached_availability(db_path: Path, domain: str, available: bool) -> None:
    _ensure_cache_db(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            """
            INSERT OR REPLACE INTO availability_cache (domain, available, checked_at)
            VALUES (?, ?, ?)
            """,
            (domain, 1 if available else 0, time.time()),
        )
        conn.commit()
    finally:
        conn.close()
