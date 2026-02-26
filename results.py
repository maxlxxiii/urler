"""Append pipeline run results to a JSON log file. Runs contain batches."""
import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Literal

from domain_registry import load_registry
from generate import MAX_DOMAINS, MIN_DOMAINS


def _read_results(path: Path) -> dict[str, Any]:
    """Load results JSON; tolerate leading junk (e.g. from a partial write)."""
    if not path.exists():
        return {"runs": []}
    raw = path.read_text()
    # If file doesn't start with '{', skip until we find the real start (repair partial writes)
    start = raw.find("{")
    if start < 0:
        return {"runs": []}
    raw = raw[start:]
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"runs": []}


def _iter_batches(data: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Yield each batch from runs. Legacy entries (no 'batches' key) are treated as single-batch runs."""
    for run in data.get("runs") or []:
        if "batches" in run:
            for b in run["batches"]:
                yield b
        else:
            yield run


def _write_results(path: Path, data: dict[str, Any]) -> None:
    """Write results JSON atomically (write to .tmp then rename)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.replace(tmp, path)


def get_total_available_count(path: Path) -> int:
    """Return the number of unique available domains across all batches in results."""
    data = _read_results(path)
    available: set[str] = set()
    for batch in _iter_batches(data):
        for d in batch.get("available") or []:
            if d and isinstance(d, str):
                available.add(d.strip().lower())
    return len(available)


def load_known_domains(path: Path) -> set[str]:
    """Return the set of all domains that have ever appeared in results (any batch).
    Used to skip availability checks for domains we've already seen (including taken)."""
    known: set[str] = set()
    data = _read_results(path)
    for batch in _iter_batches(data):
        for d in batch.get("generated_domains") or []:
            if d and isinstance(d, str):
                known.add(d.strip().lower())
        for d in batch.get("available") or []:
            if d and isinstance(d, str):
                known.add(d.strip().lower())
        for d in batch.get("taken") or []:
            if d and isinstance(d, str):
                known.add(d.strip().lower())
        for item in batch.get("availability") or []:
            if isinstance(item, dict) and item.get("domain"):
                known.add(str(item["domain"]).strip().lower())
    return known


def get_last_run_options(path: Path) -> dict[str, Any] | None:
    """Return options from the most recent run for replaying. Includes run_options (exit_criteria, batches, max_spend_usd, llm_scores) when stored. Returns None if no runs."""
    data = _read_results(path)
    runs = data.get("runs") or []
    if not runs:
        return None
    last_run = runs[-1]
    batches = last_run.get("batches")
    if batches:
        last_batch = batches[-1]
    else:
        last_batch = last_run  # legacy: run is a single batch
    run_opts = last_run.get("run_options") or {}
    opts = (last_batch or {}).get("options") or {}
    if not isinstance(opts, dict):
        opts = {}
    raw_count = opts.get("count", MAX_DOMAINS)
    try:
        count_val = int(raw_count) if raw_count is not None else MAX_DOMAINS
    except (TypeError, ValueError):
        count_val = MAX_DOMAINS
    count = max(MIN_DOMAINS, min(MAX_DOMAINS, count_val))
    tlds = opts.get("tlds") or ["com"]
    if not isinstance(tlds, list):
        tlds = ["com"]
    tlds = [str(t).strip().lower().lstrip(".") for t in tlds if t]
    if not tlds:
        tlds = ["com"]
    # Prefer run_options for exit/llm so we restore what the user chose, not what the batch recorded
    llm_scores = run_opts.get("llm_scores")
    if llm_scores is None:
        llm_scores = (last_batch or {}).get("score_type") == "ai"
    from preferences import get_generation_spectrum
    gen_spec = opts.get("generation_spectrum")
    if gen_spec is None or not isinstance(gen_spec, int) or gen_spec < 1 or gen_spec > 5:
        gen_spec = get_generation_spectrum()
    return {
        "keywords": opts.get("keywords") if opts.get("keywords") else None,
        "count": count,
        "no_hyphens": bool(opts.get("no_hyphens", False)),
        "tlds": tlds,
        "generation_spectrum": gen_spec,
        "llm_scores": bool(llm_scores),
        "exit_criteria": run_opts.get("exit_criteria", "batches"),
        "batches": run_opts.get("batches", 1),
        "max_spend_usd": run_opts.get("max_spend_usd"),
    }


def _normalize_batch(batch: dict[str, Any]) -> None:
    """Ensure batch has expected shape (e.g. options.tlds, score_type, taken for older entries)."""
    opts = batch.get("options")
    if isinstance(opts, dict) and "tlds" not in opts:
        opts["tlds"] = ["com"]
    if "score_type" not in batch:
        batch["score_type"] = "heuristic"
    if "scoring_model" not in batch:
        batch["scoring_model"] = None
    # Backfill "taken" from availability so we can skip re-checking known-taken domains
    if "taken" not in batch or batch.get("taken") is None:
        batch["taken"] = [
            str(item["domain"]).strip()
            for item in (batch.get("availability") or [])
            if isinstance(item, dict) and item.get("available") is False and item.get("domain")
        ]
    elif not isinstance(batch.get("taken"), list):
        batch["taken"] = []
    if "time_to_complete_seconds" not in batch:
        batch["time_to_complete_seconds"] = None
    if "time_to_generate_seconds" not in batch:
        batch["time_to_generate_seconds"] = None


def repair_results(path: Path) -> None:
    """Load, normalize all runs/batches, and write back (fixes missing keys and leading junk)."""
    data = _read_results(path)
    for run in data.get("runs") or []:
        if "batches" in run:
            for batch in run["batches"]:
                _normalize_batch(batch)
        else:
            _normalize_batch(run)
    _write_results(path, data)


def get_recent_domains(
    path: Path,
    *,
    last_n_batches: int | None = 10,
    available_only: bool = True,
    tlds: list[str] | None = None,
    max_domains: int = 20,
) -> list[str]:
    """Return up to max_domains domains from the last_n_batches batches (None = all). Optionally filter to available only and/or by TLD."""
    data = _read_results(path)
    batches = list(_iter_batches(data))
    if last_n_batches is not None and len(batches) > last_n_batches:
        batches = batches[-last_n_batches:]
    batches = list(reversed(batches))
    out: list[str] = []
    for batch in batches:
        if available_only:
            domains = batch.get("available") or []
        else:
            avail = batch.get("available") or []
            taken = batch.get("taken") or []
            domains = avail + taken
        for d in domains:
            if not d or not isinstance(d, str):
                continue
            d = d.strip().lower()
            if tlds:
                if not any(d.endswith("." + t.strip().lower().lstrip(".")) for t in tlds):
                    continue
            out.append(d)
            if len(out) >= max_domains:
                return out
    return out


def get_recent_domains_ranked(
    path: Path,
    *,
    last_n_batches: int | None = 10,
    score_type_filter: Literal["ai", "heuristic"] | None = None,
    tlds: list[str] | None = None,
    max_domains: int = 20,
    registry_path: Path | None = None,
) -> list[tuple[str, float]]:
    """Return top max_domains (domain, score) from last_n_batches (None = all), filtered by score_type and TLD, ranked by score descending.
    If registry_path is set, domains with score_up_to_date False in the registry are excluded."""
    data = _read_results(path)
    batches = list(_iter_batches(data))
    if last_n_batches is not None and len(batches) > last_n_batches:
        batches = batches[-last_n_batches:]
    batches = list(reversed(batches))
    if score_type_filter:
        batches = [b for b in batches if (b.get("score_type") or "heuristic") == score_type_filter]
    best: dict[str, float] = {}
    for batch in batches:
        available = batch.get("available") or []
        scores = batch.get("domain_scores") or {}
        for d in available:
            if not d or not isinstance(d, str):
                continue
            d = d.strip().lower()
            if tlds and not any(d.endswith("." + t.strip().lower().lstrip(".")) for t in tlds):
                continue
            sc = scores.get(d, 0.0) if isinstance(scores.get(d), (int, float)) else 0.0
            if d not in best or sc > best[d]:
                best[d] = sc
    if registry_path and registry_path.exists():
        registry = load_registry(registry_path)
        best = {d: sc for d, sc in best.items() if registry.get(d, {}).get("score_up_to_date") is not False}
    out = sorted(best.items(), key=lambda x: -x[1])[:max_domains]
    return out


def get_run_domains_ranked(
    path: Path,
    run_id: str,
    *,
    max_domains: int = 50,
    registry_path: Path | None = None,
) -> list[tuple[str, float]]:
    """Return top max_domains (domain, score) for the given run_id, ranked by score descending.
    If registry_path is set, domains with score_up_to_date False in the registry are excluded."""
    data = _read_results(path)
    runs = data.get("runs") or []
    run = None
    for r in runs:
        if r.get("id") == run_id:
            run = r
            break
    if not run:
        return []
    batches = run.get("batches")
    if not batches:
        # Legacy: run is a single batch
        batches = [run]
    best: dict[str, float] = {}
    for batch in batches:
        available = batch.get("available") or []
        scores = batch.get("domain_scores") or {}
        for d in available:
            if not d or not isinstance(d, str):
                continue
            d = d.strip().lower()
            sc = scores.get(d, 0.0) if isinstance(scores.get(d), (int, float)) else 0.0
            if d not in best or sc > best[d]:
                best[d] = sc
    if registry_path and registry_path.exists():
        registry = load_registry(registry_path)
        best = {d: sc for d, sc in best.items() if registry.get(d, {}).get("score_up_to_date") is not False}
    return sorted(best.items(), key=lambda x: -x[1])[:max_domains]


def append_batch(
    path: Path,
    run_id: str,
    batch_index: int,
    total_batches: int,
    source: Literal["cli", "telegram"],
    *,
    options: dict[str, Any],
    generated_domains: list[str],
    availability: list[dict[str, Any]],
    available: list[str],
    taken: list[str],
    domain_scores: dict[str, float] | None,
    cost_this_batch_usd: float | None,
    total_tracked_usd: float,
    score_type: Literal["ai", "heuristic"],
    scoring_model: str | None = None,
    time_to_complete_seconds: float | None = None,
    time_to_generate_seconds: float | None = None,
    run_exit_criteria: str | None = None,
    run_batches: int | None = None,
    run_max_spend_usd: float | None = None,
    run_llm_scores: bool | None = None,
) -> None:
    """Append one batch to a run in results.json. Creates run if batch_index==1, else appends to run with run_id."""
    data = _read_results(path)
    batch_entry: dict[str, Any] = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "options": options,
        "generated_domains": generated_domains,
        "availability": availability,
        "available": available,
        "taken": taken,
        "domain_scores": domain_scores or {},
        "cost_this_batch_usd": cost_this_batch_usd,
        "cost_this_run_usd": cost_this_batch_usd,
        "total_tracked_usd": total_tracked_usd,
        "score_type": score_type,
        "scoring_model": scoring_model,
        "time_to_complete_seconds": time_to_complete_seconds,
        "time_to_generate_seconds": time_to_generate_seconds,
    }
    run_options: dict[str, Any] = {}
    if run_exit_criteria is not None:
        run_options["exit_criteria"] = run_exit_criteria
    if run_batches is not None:
        run_options["batches"] = run_batches
    if run_max_spend_usd is not None:
        run_options["max_spend_usd"] = run_max_spend_usd
    if run_llm_scores is not None:
        run_options["llm_scores"] = run_llm_scores
    if batch_index == 1:
        run_entry: dict[str, Any] = {
            "id": run_id,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "source": source,
            "batches": [batch_entry],
        }
        if run_options:
            run_entry["run_options"] = run_options
        data.setdefault("runs", []).append(run_entry)
    else:
        runs = data.get("runs") or []
        for r in reversed(runs):
            if r.get("id") == run_id:
                r.setdefault("batches", []).append(batch_entry)
                break
        else:
            data.setdefault("runs", []).append({
                "id": run_id,
                "started_at": datetime.now(timezone.utc).isoformat(),
                "source": source,
                "batches": [batch_entry],
            })
    _write_results(path, data)


def append_run(
    path: Path,
    *,
    options: dict[str, Any],
    generated_domains: list[str],
    availability: list[dict[str, Any]],
    available: list[str],
    taken: list[str],
    domain_scores: dict[str, float] | None,
    cost_this_run_usd: float | None,
    total_tracked_usd: float,
    score_type: Literal["ai", "heuristic"],
    scoring_model: str | None = None,
    time_to_complete_seconds: float | None = None,
    time_to_generate_seconds: float | None = None,
) -> None:
    """Append one batch as a single-batch run (legacy helper). Creates file and directory if needed."""
    run_id = f"legacy-{uuid.uuid4().hex[:12]}"
    append_batch(
        path,
        run_id,
        batch_index=1,
        total_batches=1,
        source="cli",
        options=options,
        generated_domains=generated_domains,
        availability=availability,
        available=available,
        taken=taken,
        domain_scores=domain_scores,
        cost_this_batch_usd=cost_this_run_usd,
        total_tracked_usd=total_tracked_usd,
        score_type=score_type,
        scoring_model=scoring_model,
        time_to_complete_seconds=time_to_complete_seconds,
        time_to_generate_seconds=time_to_generate_seconds,
    )
