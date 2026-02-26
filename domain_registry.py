"""Domain score registry: per-domain last_scored_at and current score. Used for re-score and pipeline."""
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def load_registry(path: Path) -> dict[str, dict[str, Any]]:
    """Load registry JSON. Returns dict domain -> {score, score_type, scoring_model, last_scored_at}. Empty if missing or invalid."""
    if not path.exists():
        return {}
    raw = path.read_text()
    start = raw.find("{")
    if start < 0:
        return {}
    try:
        data = json.loads(raw[start:])
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def save_registry(path: Path, data: dict[str, dict[str, Any]]) -> None:
    """Write registry JSON atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.replace(tmp, path)


def update_domains_scores(
    path: Path,
    domain_to_info: dict[str, dict[str, Any]],
    *,
    score_type: str = "ai",
    scoring_model: str | None = "MiniMax-M2.5",
) -> None:
    """Merge domain_to_info into registry. Each value must have 'score' and 'last_scored_at' (ISO str).
    Sets score_up_to_date=True so re-score will skip these until the user marks all for re-score."""
    if not domain_to_info:
        return
    registry = load_registry(path)
    now = datetime.now(timezone.utc).isoformat()
    for domain, info in domain_to_info.items():
        d = (domain or "").strip().lower()
        if not d:
            continue
        sc = info.get("score")
        ts = info.get("last_scored_at") or now
        registry[d] = {
            "score": sc if isinstance(sc, (int, float)) else 0.0,
            "score_type": info.get("score_type", score_type),
            "scoring_model": info.get("scoring_model") or scoring_model,
            "last_scored_at": ts,
            "score_up_to_date": True,
        }
    save_registry(path, registry)


def clear_score_up_to_date_for_all(path: Path) -> None:
    """Un-mark all domains as up to date so the next re-score will process them (e.g. after user chooses 'Mark all for re-score')."""
    registry = load_registry(path)
    if not registry:
        return
    for rec in registry.values():
        rec["score_up_to_date"] = False
    save_registry(path, registry)


def _get_available_domains_with_batch_timestamps(results_path: Path) -> dict[str, str]:
    """From results.json, return domain -> latest batch timestamp (ISO) for each domain in 'available'."""
    if not results_path.exists():
        return {}
    raw = results_path.read_text()
    start = raw.find("{")
    if start < 0:
        return {}
    try:
        data = json.loads(raw[start:])
    except json.JSONDecodeError:
        return {}
    batches: list[tuple[str, list[str]]] = []
    for run in data.get("runs") or []:
        if "batches" in run:
            for b in run["batches"]:
                ts = (b.get("timestamp") or "").strip()
                avail = b.get("available") or []
                if ts:
                    batches.append((ts, [str(d).strip().lower() for d in avail if d]))
        else:
            ts = (run.get("timestamp") or "").strip()
            avail = run.get("available") or []
            if ts:
                batches.append((ts, [str(d).strip().lower() for d in avail if d]))
    batches.sort(key=lambda x: x[0])
    out: dict[str, str] = {}
    for ts, domains in batches:
        for d in domains:
            if d:
                out[d] = ts
    return out


def get_rescore_candidates(
    results_path: Path,
    registry_path: Path,
) -> list[tuple[str, str]]:
    """Return list of (domain, last_scored_at) to rescore: available in results and not marked score_up_to_date. No ordering."""
    batch_ts = _get_available_domains_with_batch_timestamps(results_path)
    registry = load_registry(registry_path)
    candidates: list[tuple[str, str]] = []
    for domain, batch_ts_str in batch_ts.items():
        rec = registry.get(domain) or {}
        if rec.get("score_up_to_date") is True:
            continue
        last_str = rec.get("last_scored_at") or batch_ts_str or "1970-01-01T00:00:00+00:00"
        candidates.append((domain, last_str))
    return candidates
