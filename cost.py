"""Persist and display batch costs (MiniMax tokens + optional paid APIs)."""
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

# MiniMax pricing per 1M tokens (MiniMax-M2.5; update from platform.minimax.io if changing model)
MINIMAX_INPUT_PER_1M = 0.30
MINIMAX_OUTPUT_PER_1M = 1.20


@dataclass
class BatchCost:
    batch_id: int
    run_id: str | None
    prompt_tokens: int
    completion_tokens: int
    minimax_cost_usd: float
    other_cost_usd: float

    @property
    def total_usd(self) -> float:
        return self.minimax_cost_usd + self.other_cost_usd


def _ensure_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT,
                ts REAL NOT NULL,
                prompt_tokens INTEGER NOT NULL DEFAULT 0,
                completion_tokens INTEGER NOT NULL DEFAULT 0,
                minimax_cost_usd REAL NOT NULL DEFAULT 0,
                other_cost_usd REAL NOT NULL DEFAULT 0
            )
        """)
        # Add run_id column if missing (existing DBs)
        try:
            conn.execute("ALTER TABLE runs ADD COLUMN run_id TEXT")
            conn.commit()
        except sqlite3.OperationalError:
            pass
        conn.commit()
    finally:
        conn.close()


def _minimax_cost(prompt_tokens: int, completion_tokens: int) -> float:
    return (prompt_tokens / 1_000_000 * MINIMAX_INPUT_PER_1M +
            completion_tokens / 1_000_000 * MINIMAX_OUTPUT_PER_1M)


def record_batch(
    db_path: Path,
    prompt_tokens: int,
    completion_tokens: int,
    other_cost_usd: float = 0.0,
    run_id: str | None = None,
) -> BatchCost:
    """Record one batch and return its cost. Creates DB if needed."""
    _ensure_db(db_path)
    minimax_cost = _minimax_cost(prompt_tokens, completion_tokens)
    ts = time.time()
    conn = sqlite3.connect(str(db_path))
    try:
        cur = conn.execute(
            """
            INSERT INTO runs (run_id, ts, prompt_tokens, completion_tokens, minimax_cost_usd, other_cost_usd)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (run_id, ts, prompt_tokens, completion_tokens, minimax_cost, other_cost_usd),
        )
        conn.commit()
        batch_id = cur.lastrowid or 0
    finally:
        conn.close()
    return BatchCost(
        batch_id=batch_id,
        run_id=run_id,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        minimax_cost_usd=minimax_cost,
        other_cost_usd=other_cost_usd,
    )


def total_tracked(db_path: Path) -> float:
    """Sum of total cost across all batches."""
    _ensure_db(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT COALESCE(SUM(minimax_cost_usd + other_cost_usd), 0) FROM runs"
        ).fetchone()
        return float(row[0]) if row else 0.0
    finally:
        conn.close()


def show_cost_history(db_path: Path, limit: int = 20) -> list[tuple[int, float]]:
    """Return list of (batch_id, batch_total_usd) for last `limit` batches (newest first)."""
    _ensure_db(db_path)
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(
            """
            SELECT id, minimax_cost_usd + other_cost_usd
            FROM runs
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [(r[0], r[1]) for r in rows]
    finally:
        conn.close()
