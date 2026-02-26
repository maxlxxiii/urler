#!/usr/bin/env python3
"""CLI entrypoint: generate → check availability → notify via Telegram. Progress to terminal only."""
import argparse
import signal
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

# Ensure project root is on path
sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import (
    APP_NAME,
    CACHE_AVAILABILITY,
    CACHE_DB_PATH,
    CACHE_TTL_DAYS,
    CLOUDFLARE_ACCOUNT_ID,
    CLOUDFLARE_API_TOKEN,
    COST_DB_PATH,
    LOOP_MAX_COST_USD,
    LOOP_MAX_HOURS,
    MINIMAX_API_KEY,
    REGISTRY_PATH,
    RESULTS_JSON_PATH,
    TELEGRAM_BOT_TOKEN,
    TELEGRAM_CHAT_ID,
)
from domain_registry import (
    clear_score_up_to_date_for_all,
    get_rescore_candidates,
    update_domains_scores as registry_update_domains_scores,
)
from generate import generate_domains, MAX_DOMAINS, MIN_DOMAINS
from availability import check_domains, dedupe_domains, ProgressAborted
from telegram_notify import (
    answer_callback_query,
    get_updates,
    keyboard_confirm,
    keyboard_confirm_last_config,
    keyboard_count,
    keyboard_generation_model,
    keyboard_generation_spectrum,
    keyboard_keywords,
    keyboard_no_hyphens,
    keyboard_rescore_confirm,
    keyboard_rescore_stop,
    keyboard_results_count,
    keyboard_results_tld,
    keyboard_batches,
    keyboard_run_options_exit_criteria,
    keyboard_run_options_spend,
    keyboard_start_run_count,
    keyboard_start_run_exit_criteria,
    keyboard_start_run_spend,
    keyboard_tlds,
    main_menu_keyboard,
    notify as telegram_notify,
    run_started_keyboard,
    send_cost_message,
    send_results_message,
    send_run_results_message,
    send_telegram,
)
from valuation_llm import score_domains_minimax, SCORING_MODEL
from cost import record_batch, total_tracked, show_cost_history
from preferences import get_generation_spectrum, set_generation_spectrum
import messages
from messages import (
    CANCELLED,
    ERROR_TELEGRAM_REQUIRED,
    FILTER_BY_TLD,
    GENERATION_MODEL_PROMPT,
    GENERATION_STYLE_PROMPT,
    HOW_MANY_BATCHES,
    HOW_MANY_DOMAINS_PER_BATCH,
    HOW_MANY_TO_SHOW,
    KEYWORDS_PROMPT,
    LISTENING_TELEGRAM,
    MAX_SPEND_PROMPT,
    NO_HYPHENS_PROMPT,
    NO_PREVIOUS_RUN,
    NO_RUN_IN_PROGRESS,
    RUN_COMPLETED,
    RUN_COMPLETED_STOPPED,
    RUN_STARTED,
    SESSION_EXPIRED,
    START_RUN_CONFIRM,
    TLDS_PROMPT,
    USE_MENU_BELOW,
    USE_START_OR_MENU,
    WHEN_SHOULD_RUN_STOP,
    EXIT_CRITERIA_PROMPT,
    SUMMARY_EXIT_UNTIL_STOPPED,
    SUMMARY_SPEC_2,
    SUMMARY_SPEC_4,
    SUMMARY_SPEC_BALANCED,
    SUMMARY_SPEC_NICHE,
    SUMMARY_SPEC_OBVIOUS,
    ENTER_NUMBER,
    ENTER_POSITIVE_NUMBER,
    MUST_CHOOSE_MODEL,
    RESCORE_INTRO,
    ALL_MARKED_RESCORE,
    RESCORE_IN_PROGRESS,
    NO_DOMAINS_TO_RESCORE,
    rescore_complete,
    rescore_progress,
    rescore_running,
    rescore_stopped,
    run_completed_batches,
    run_completed_cost_limit,
    run_completed_hours_limit,
    run_completed_spend_limit,
    down_at,
    up_at,
    welcome,
)
from results import (
    append_batch as results_append_batch,
    append_run as results_append_run,
    get_last_run_options as results_get_last_run_options,
    get_total_available_count as results_get_total_available_count,
    load_known_domains as results_load_known_domains,
)


RESCORE_BATCH_SIZE = 30


def run_rescore(
    *,
    stop_check: Callable[[], bool] | None = None,
    progress_cb: Callable[[int, int], None] | None = None,
) -> int:
    """Re-score all domains that are not marked up to date. progress_cb(scored_so_far, total) after each batch. Returns number of domains scored this run."""
    candidates = get_rescore_candidates(RESULTS_JSON_PATH, REGISTRY_PATH)
    if not candidates:
        return 0
    total = len(candidates)
    scored_count = 0
    for i in range(0, len(candidates), RESCORE_BATCH_SIZE):
        if stop_check and stop_check():
            break
        batch_domains = [c[0] for c in candidates[i : i + RESCORE_BATCH_SIZE]]
        llm_scores, usage = score_domains_minimax(MINIMAX_API_KEY, batch_domains)
        now_iso = datetime.now(timezone.utc).isoformat()
        if usage is not None:
            record_batch(COST_DB_PATH, usage.prompt_tokens, usage.completion_tokens, run_id="rescored")
        if llm_scores:
            domain_to_info = {
                d: {
                    "score": llm_scores[d],
                    "last_scored_at": now_iso,
                    "score_type": "ai",
                    "scoring_model": SCORING_MODEL,
                }
                for d in batch_domains
                if d in llm_scores
            }
            if domain_to_info:
                registry_update_domains_scores(REGISTRY_PATH, domain_to_info, score_type="ai", scoring_model=SCORING_MODEL)
            scored_count += len(domain_to_info)
        if progress_cb:
            progress_cb(scored_count, total)
    return scored_count


def cmd_cost() -> None:
    """Print cost history and total."""
    total = total_tracked(COST_DB_PATH)
    print(f"Total tracked: ${total:.4f}")
    history = show_cost_history(COST_DB_PATH)
    if history:
        print("Recent batches:")
        for batch_id, batch_total in history[:10]:
            print(f"  batch {batch_id}: ${batch_total:.4f}")


def run_pipeline(
    *,
    keywords: str | None = None,
    count: int = MAX_DOMAINS,
    no_hyphens: bool = False,
    tlds: list[str] | None = None,
    run_id: str | None = None,
    batch_index: int = 1,
    total_batches: int = 1,
    source: str = "cli",
    from_telegram: bool = False,
    stop_check: Callable[[], bool] | None = None,
    run_exit_criteria: str | None = None,
    run_batches: int | None = None,
    run_max_spend_usd: float | None = None,
    generation_spectrum: int | None = None,
    generation_model: str | None = None,
) -> None:
    """Run the full pipeline once (generate → check → score → notify). Used by CLI and Telegram."""
    if run_id is None:
        run_id = f"single-{uuid.uuid4().hex[:12]}"
    if stop_check and stop_check():
        if from_telegram and TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
            pass  # loop sends single "Run completed. Stopped by user." after we return
        return
    if tlds is None:
        tlds = ["com"]
    batch_start = time.perf_counter()
    use_cf = bool(CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID)
    cache_path = CACHE_DB_PATH if CACHE_AVAILABILITY else None
    cache_ttl = CACHE_TTL_DAYS if CACHE_AVAILABILITY else 0
    method = "WHOIS"
    if use_cf:
        method = "Cloudflare"
    if CACHE_AVAILABILITY:
        method = f"{method} + cache"
    no_cap = False  # Always cap; max domains per batch is MAX_DOMAINS (100)

    def progress(domain: str, available: bool, backend: str) -> None:
        status = "available" if available else "taken"
        print(f"  {domain} ... {status} ({backend})")

    if generation_spectrum is None:
        generation_spectrum = get_generation_spectrum()
    if no_cap:
        print("Generating domain ideas (no cap on output)...")
    else:
        print("Generating domain ideas...")
    gen_start = time.perf_counter()
    result = generate_domains(
        MINIMAX_API_KEY,
        keywords=keywords,
        count=count,
        no_hyphens=no_hyphens,
        cap_output=not no_cap,
        tlds=tlds,
        generation_spectrum=generation_spectrum,
        model=generation_model,
    )
    time_to_generate_seconds = time.perf_counter() - gen_start
    print(f"Time to generate: {time_to_generate_seconds:.1f}s")
    # Dedupe so "generated" and "checked" counts align (model often repeats domains)
    generated_domains = dedupe_domains(result.domains)
    known = results_load_known_domains(RESULTS_JSON_PATH)  # includes taken → skip redundant availability checks
    generated_count = len(generated_domains)
    domains = [d for d in generated_domains if d.strip().lower() not in known]
    duplicates_removed = generated_count - len(domains)
    if duplicates_removed > 0:
        print(f"Screened out {duplicates_removed} duplicate(s) already in results.json (incl. taken). {len(domains)} domains to check.")
    else:
        print(f"Generated {len(domains)} domains.")

    prompt_tokens = result.usage.prompt_tokens if result.usage else 0
    completion_tokens = result.usage.completion_tokens if result.usage else 0

    if not domains:
        print("No domains to check. Skipping to next batch.")
        batch_cost = record_batch(COST_DB_PATH, prompt_tokens, completion_tokens, run_id=run_id)
        total = total_tracked(COST_DB_PATH)
        time_to_complete_seconds = time.perf_counter() - batch_start
        results_append_batch(
            RESULTS_JSON_PATH,
            run_id=run_id,
            batch_index=batch_index,
            total_batches=total_batches,
            source=source,
            options={
                "keywords": keywords,
                "count": count,
                "no_hyphens": no_hyphens,
                "tlds": tlds,
                "generation_spectrum": generation_spectrum,
                "generation_model": generation_model,
            },
            generated_domains=generated_domains,
            availability=[],
            available=[],
            taken=[],
            domain_scores=None,
            cost_this_batch_usd=batch_cost.total_usd,
            total_tracked_usd=total,
            score_type="ai",
            scoring_model=None,
            time_to_complete_seconds=time_to_complete_seconds,
            time_to_generate_seconds=time_to_generate_seconds,
            run_exit_criteria=run_exit_criteria,
            run_batches=run_batches,
            run_max_spend_usd=run_max_spend_usd,
        )
        return

    print(f"Checking availability ({method})...")

    stopped_early_ref: list[bool] = [False]

    def progress_with_stop(domain: str, available: bool, backend: str) -> None:
        progress(domain, available, backend)
        if stop_check and stop_check():
            stopped_early_ref[0] = True
            raise ProgressAborted

    progress_cb = progress_with_stop if stop_check else progress
    availability_results = check_domains(
        domains,
        progress_cb=progress_cb,
        use_cloudflare=use_cf,
        cloudflare_token=CLOUDFLARE_API_TOKEN,
        cloudflare_account_id=CLOUDFLARE_ACCOUNT_ID,
        cache_path=cache_path,
        cache_ttl_days=cache_ttl,
    )
    stopped_early = stopped_early_ref[0]

    available = [r.domain for r in availability_results if r.available]
    taken = [r.domain for r in availability_results if not r.available]
    print(f"Availability: {len(available)} available, {len(taken)} taken.")

    score_type: str = "ai"
    scoring_model: str | None = None
    if available:
        llm_scores, valuation_usage = score_domains_minimax(MINIMAX_API_KEY, available)
        if valuation_usage is not None:
            prompt_tokens += valuation_usage.prompt_tokens
            completion_tokens += valuation_usage.completion_tokens
        if llm_scores:
            scoring_model = SCORING_MODEL
            domain_scores = llm_scores
        else:
            domain_scores = None
    else:
        domain_scores = None

    batch_cost = record_batch(COST_DB_PATH, prompt_tokens, completion_tokens, run_id=run_id)
    top_20_available = (
        sorted(available, key=lambda d: domain_scores.get(d, 0.0), reverse=True)[:20]
        if available and domain_scores
        else available[:20] if available else []
    )
    time_to_complete_seconds = time.perf_counter() - batch_start
    total = total_tracked(COST_DB_PATH)
    total_available_before = results_get_total_available_count(RESULTS_JSON_PATH)
    new_available_this_batch = len(available)
    total_available_after = total_available_before + new_available_this_batch

    if TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
        print("Sending Telegram notification...")
        reply_markup = run_started_keyboard() if from_telegram else None
        telegram_notify(
            TELEGRAM_BOT_TOKEN,
            TELEGRAM_CHAT_ID,
            top_20_available,
            len(taken),
            total_available=len(available),
            domain_scores=domain_scores,
            cost_this_batch=batch_cost.total_usd,
            batch_num=batch_index,
            total_batches=total_batches if total_batches > 1 else None,
            generated_count=generated_count,
            duplicates_removed=duplicates_removed,
            time_to_complete_seconds=time_to_complete_seconds,
            time_to_generate_seconds=time_to_generate_seconds,
            new_available_added=new_available_this_batch,
            total_available_in_db=total_available_after,
            reply_markup=reply_markup,
        )
        print("Done.")
    else:
        print("Telegram not configured (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID). Skipping notification.")
    if available:
        print("Available domains:", ", ".join(top_20_available[:20]), "..." if len(available) > 20 else "")

    print(f"Cost this batch: ${batch_cost.total_usd:.4f} | Total tracked: ${total:.4f}")
    print(f"Database: +{new_available_this_batch} new available this batch | {total_available_after} total available")

    if available and domain_scores is not None:
        now_iso = datetime.now(timezone.utc).isoformat()
        registry_update_domains_scores(
            REGISTRY_PATH,
            {
                d: {
                    "score": domain_scores.get(d, 0.0),
                    "last_scored_at": now_iso,
                    "score_type": score_type,
                    "scoring_model": scoring_model or None,
                }
                for d in available
            },
        )

    results_append_batch(
        RESULTS_JSON_PATH,
        run_id=run_id,
        batch_index=batch_index,
        total_batches=total_batches,
        source=source,
        options={
            "keywords": keywords,
            "count": count,
            "no_hyphens": no_hyphens,
            "tlds": tlds,
            "generation_spectrum": generation_spectrum,
            "generation_model": generation_model,
        },
        generated_domains=generated_domains,
        availability=[{"domain": r.domain, "available": r.available, "backend": r.backend} for r in availability_results],
        available=available,
        taken=taken,
        domain_scores=domain_scores,
        cost_this_batch_usd=batch_cost.total_usd,
        total_tracked_usd=total,
        score_type=score_type,
        scoring_model=scoring_model,
        time_to_complete_seconds=time_to_complete_seconds,
        time_to_generate_seconds=time_to_generate_seconds,
        run_exit_criteria=run_exit_criteria,
        run_batches=run_batches,
        run_max_spend_usd=run_max_spend_usd,
    )
    if stopped_early and from_telegram and TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
        pass  # loop sends single "Run completed. Stopped by user." after we return


def _run_poller_thread(
    initial_offset: int | None,
    stop_flag: threading.Event,
    run_finished: threading.Event,
    next_offset_list: list,
    get_run_info_message: Callable[[str], str | None] | None = None,
) -> None:
    """Background thread: poll getUpdates; on /stop or callback stop set stop_flag; on run_info send run details. Exits when run_finished is set."""
    offset = initial_offset
    while not run_finished.is_set():
        updates, offset = get_updates(TELEGRAM_BOT_TOKEN, offset=offset, timeout_sec=2)
        next_offset_list[0] = offset
        for u in updates:
            msg = u.get("message") or {}
            callback = u.get("callback_query") or {}
            chat_id = str(msg.get("chat", {}).get("id") or callback.get("message", {}).get("chat", {}).get("id") or "")
            if chat_id != str(TELEGRAM_CHAT_ID):
                continue
            if msg and (msg.get("text") or "").strip() == "/stop":
                stop_flag.set()
                return
            data = (callback.get("data") or "").strip()
            if callback and data == "stop":
                answer_callback_query(TELEGRAM_BOT_TOKEN, callback.get("id"))
                stop_flag.set()
                return
            if callback and data == "run_info" and get_run_info_message:
                answer_callback_query(TELEGRAM_BOT_TOKEN, callback.get("id"))
                body = get_run_info_message(chat_id)
                if body and TELEGRAM_BOT_TOKEN and chat_id:
                    send_telegram(TELEGRAM_BOT_TOKEN, chat_id, body)
        if stop_flag.is_set():
            return
    return


def _run_loop_from_telegram(
    initial_offset: int | None,
    max_batches: int | None = None,
    max_spend_usd: float | None = None,
    chat_id: str | None = None,
    run_options: dict | None = None,
    get_run_info_message: Callable[[str], str | None] | None = None,
) -> tuple[bool, int | None]:
    """Run pipeline repeatedly (defaults or from run_options). Stops on /stop, max_batches, max_spend_usd, or 24h/$5. Returns (stop_requested, next_offset)."""
    offset = initial_offset
    run_id = f"tg-{uuid.uuid4().hex[:12]}"
    batch_index = 0
    start_time = time.time()
    opts = run_options or {}
    count_val = opts.get("count", "100")
    count = int(count_val) if str(count_val).isdigit() else MAX_DOMAINS
    while True:
        batch_index += 1
        total_batches_display = max_batches if max_batches else 1
        print(f"\n--- Batch {batch_index}" + (f"/{max_batches}" if max_batches else "") + " ---")
        stop_flag = threading.Event()
        run_finished = threading.Event()
        next_offset_list = [offset]
        poller = threading.Thread(
            target=_run_poller_thread,
            args=(offset, stop_flag, run_finished, next_offset_list, get_run_info_message),
            daemon=True,
        )
        poller.start()
        run_pipeline(
            keywords=opts.get("keywords"),
            count=count,
            no_hyphens=opts.get("no_hyphens", False),
            tlds=opts.get("tlds"),
            run_id=run_id,
            batch_index=batch_index,
            total_batches=total_batches_display,
            source="telegram",
            from_telegram=True,
            stop_check=stop_flag.is_set,
            run_exit_criteria=opts.get("exit_criteria"),
            run_batches=opts.get("batches"),
            run_max_spend_usd=opts.get("max_spend_usd"),
            generation_spectrum=opts.get("generation_spectrum", get_generation_spectrum()),
            generation_model=opts.get("generation_model"),
        )
        # Drain pending updates so we see Stop pressed on the batch result message
        drain_updates, offset = get_updates(TELEGRAM_BOT_TOKEN, offset=next_offset_list[0], timeout_sec=2)
        next_offset_list[0] = offset
        for u in drain_updates:
            msg = u.get("message") or {}
            callback = u.get("callback_query") or {}
            cid = str(msg.get("chat", {}).get("id") or callback.get("message", {}).get("chat", {}).get("id") or "")
            if cid != str(TELEGRAM_CHAT_ID):
                continue
            if msg and (msg.get("text") or "").strip() == "/stop":
                stop_flag.set()
                break
            data = (callback.get("data") or "").strip()
            if callback and data == "stop":
                answer_callback_query(TELEGRAM_BOT_TOKEN, callback.get("id"))
                stop_flag.set()
                break
        run_finished.set()
        poller.join(timeout=5)
        offset = next_offset_list[0]
        if stop_flag.is_set():
            if chat_id and TELEGRAM_BOT_TOKEN:
                send_telegram(TELEGRAM_BOT_TOKEN, chat_id, RUN_COMPLETED_STOPPED)
                send_run_results_message(TELEGRAM_BOT_TOKEN, chat_id, RESULTS_JSON_PATH, run_id, max_domains=50, registry_path=REGISTRY_PATH)
            return True, offset
        if max_batches and batch_index >= max_batches:
            if chat_id and TELEGRAM_BOT_TOKEN:
                send_telegram(TELEGRAM_BOT_TOKEN, chat_id, run_completed_batches(max_batches))
                send_run_results_message(TELEGRAM_BOT_TOKEN, chat_id, RESULTS_JSON_PATH, run_id, max_domains=50, registry_path=REGISTRY_PATH)
            return False, offset
        if max_spend_usd is not None and total_tracked(COST_DB_PATH) >= max_spend_usd:
            if chat_id and TELEGRAM_BOT_TOKEN:
                send_telegram(TELEGRAM_BOT_TOKEN, chat_id, run_completed_spend_limit(max_spend_usd))
                send_run_results_message(TELEGRAM_BOT_TOKEN, chat_id, RESULTS_JSON_PATH, run_id, max_domains=50, registry_path=REGISTRY_PATH)
            return False, offset
        if time.time() - start_time >= LOOP_MAX_HOURS * 3600:
            print(f"\nKill switch: {LOOP_MAX_HOURS}h limit reached.")
            if chat_id and TELEGRAM_BOT_TOKEN:
                send_telegram(TELEGRAM_BOT_TOKEN, chat_id, run_completed_hours_limit(LOOP_MAX_HOURS))
                send_run_results_message(TELEGRAM_BOT_TOKEN, chat_id, RESULTS_JSON_PATH, run_id, max_domains=50, registry_path=REGISTRY_PATH)
            return False, offset
        if total_tracked(COST_DB_PATH) >= LOOP_MAX_COST_USD:
            print(f"\nKill switch: total cost >= ${LOOP_MAX_COST_USD}. Exiting.")
            if chat_id and TELEGRAM_BOT_TOKEN:
                send_telegram(TELEGRAM_BOT_TOKEN, chat_id, run_completed_cost_limit(LOOP_MAX_COST_USD))
                send_run_results_message(TELEGRAM_BOT_TOKEN, chat_id, RESULTS_JSON_PATH, run_id, max_domains=50, registry_path=REGISTRY_PATH)
            return False, offset
        updates, offset = get_updates(TELEGRAM_BOT_TOKEN, offset=offset, timeout_sec=5)
        for u in updates:
            msg = u.get("message") or {}
            callback = u.get("callback_query") or {}
            cid = str(msg.get("chat", {}).get("id") or callback.get("message", {}).get("chat", {}).get("id") or "")
            if cid != str(TELEGRAM_CHAT_ID):
                continue
            if msg and (msg.get("text") or "").strip() == "/stop":
                return True, offset
            if callback and (callback.get("data") or "").strip() == "stop":
                return True, offset
    return False, offset


def cmd_listen() -> None:
    """Listen to Telegram: /start, callbacks (Run, Results, Start run, Cost, Stop)."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print(ERROR_TELEGRAM_REQUIRED, file=sys.stderr)
        sys.exit(1)
    print(LISTENING_TELEGRAM)
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    send_telegram(TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, up_at(APP_NAME, ts))
    send_telegram(
        TELEGRAM_BOT_TOKEN,
        TELEGRAM_CHAT_ID,
        USE_MENU_BELOW,
        reply_markup=main_menu_keyboard(),
    )
    telegram_offset: int | None = None
    run_options_state: dict[str, dict] = {}
    start_run_state: dict[str, dict] = {}
    results_state: dict[str, dict] = {}
    rescore_state: dict[str, dict] = {}
    run_last_config_state: dict[str, dict] = {}
    run_default_state: dict[str, dict] = {}
    current_run_options_by_chat: dict[str, dict] = {}
    stop_requested = False

    def get_run_info_message(chat_id: str) -> str | None:
        """Return run options summary for this chat if a run is active, else None."""
        if chat_id not in current_run_options_by_chat:
            return None
        return build_run_options_confirm_summary(current_run_options_by_chat[chat_id])

    def send_welcome(chat_id: str) -> None:
        send_telegram(
            TELEGRAM_BOT_TOKEN,
            chat_id,
            welcome(APP_NAME),
            reply_markup=main_menu_keyboard(),
        )

    def build_run_options_confirm_summary(state: dict) -> str:
        """Format run options for the confirm step, one detail per line."""
        s = state
        ec = s.get("exit_criteria", "batches")
        if ec == "batches":
            exit_line = f"{s.get('batches', 1)} batches"
        elif ec == "spend_limit":
            exit_line = f"${s.get('max_spend_usd', 0):.0f} spend"
        else:
            exit_line = SUMMARY_EXIT_UNTIL_STOPPED
        tlds = s.get("tlds", ["com"])
        tld_str = ", ".join(tlds) if tlds else "com"
        spec = s.get("generation_spectrum", get_generation_spectrum())
        spec_labels = {
            1: SUMMARY_SPEC_NICHE,
            2: SUMMARY_SPEC_2,
            3: SUMMARY_SPEC_BALANCED,
            4: SUMMARY_SPEC_4,
            5: SUMMARY_SPEC_OBVIOUS,
        }
        spec_str = spec_labels.get(spec, str(spec))
        model = s.get("generation_model") or "M2.5"
        model_display = "M2-her" if model == "M2-her" else "M2.5"
        return (
            f"Keywords: {s.get('keywords') or '(none)'}\n"
            f"Count: {s.get('count', '100')}\n"
            f"No hyphens: {s.get('no_hyphens', False)}\n"
            f"TLDs: {tld_str}\n"
            f"Model: {model_display}\n"
            f"Spectrum: {spec_str}\n"
            f"Exit: {exit_line}\n"
            f"LLM scores: {s.get('llm_scores', False)}"
        )

    def apply_run_options_state(
        state: dict, chat_id: str, next_offset_ref: list | None = None
    ) -> None:
        """Run pipeline from collected run-options state. Exit by batches, spend limit, or until stopped. state must have generation_model."""
        count_val = state.get("count", "100")
        count = int(count_val) if str(count_val).isdigit() else MAX_DOMAINS
        tlds = state.get("tlds", ["com"])
        exit_criteria = state.get("exit_criteria", "batches")
        current_run_options_by_chat[chat_id] = state
        send_telegram(TELEGRAM_BOT_TOKEN, chat_id, RUN_STARTED, reply_markup=run_started_keyboard())
        stop_flag = threading.Event()
        run_finished = threading.Event()
        poller = None
        if next_offset_ref is not None and exit_criteria == "batches":
            poller = threading.Thread(
                target=_run_poller_thread,
                args=(next_offset_ref[0], stop_flag, run_finished, next_offset_ref, get_run_info_message),
                daemon=True,
            )
            poller.start()
        try:
            if exit_criteria == "batches":
                batches = state.get("batches", 1)
                run_id = f"tg-{uuid.uuid4().hex[:12]}"
                for i in range(1, batches + 1):
                    run_pipeline(
                        keywords=state.get("keywords"),
                        count=count,
                        no_hyphens=state.get("no_hyphens", False),
                        tlds=tlds,
                        run_id=run_id,
                        batch_index=i,
                        total_batches=batches,
                        source="telegram",
                        from_telegram=True,
                        stop_check=stop_flag.is_set if next_offset_ref is not None else None,
                        run_exit_criteria=state.get("exit_criteria"),
                        run_batches=state.get("batches"),
                        run_max_spend_usd=state.get("max_spend_usd"),
                        generation_spectrum=state.get("generation_spectrum", get_generation_spectrum()),
                        generation_model=state.get("generation_model"),
                    )
                    if next_offset_ref is not None and stop_flag.is_set():
                        break
                if not stop_flag.is_set():
                    send_telegram(TELEGRAM_BOT_TOKEN, chat_id, RUN_COMPLETED)
                    send_run_results_message(TELEGRAM_BOT_TOKEN, chat_id, RESULTS_JSON_PATH, run_id, max_domains=50, registry_path=REGISTRY_PATH)
            else:
                max_batches = None
                max_spend_usd = state.get("max_spend_usd") if exit_criteria == "spend_limit" else None
                stop_requested, new_offset = _run_loop_from_telegram(
                    next_offset_ref[0] if next_offset_ref else None,
                    max_batches=max_batches,
                    max_spend_usd=max_spend_usd,
                    chat_id=chat_id,
                    run_options=state,
                    get_run_info_message=get_run_info_message,
                )
                if next_offset_ref is not None:
                    next_offset_ref[0] = new_offset
        finally:
            current_run_options_by_chat.pop(chat_id, None)
            if poller is not None:
                run_finished.set()
                poller.join(timeout=5)

    while not stop_requested:
        updates, telegram_offset = get_updates(TELEGRAM_BOT_TOKEN, offset=telegram_offset)
        for u in updates:
            chat_id = None
            msg = u.get("message")
            callback = u.get("callback_query")
            if msg:
                chat_id = str(msg.get("chat", {}).get("id"))
            elif callback:
                chat_id = str(callback.get("message", {}).get("chat", {}).get("id"))
            if not chat_id or chat_id != str(TELEGRAM_CHAT_ID):
                continue

            if msg:
                text = (msg.get("text") or "").strip()
                if text in ("/start", "/help"):
                    send_welcome(chat_id)
                elif text == "/stop":
                    send_telegram(TELEGRAM_BOT_TOKEN, chat_id, NO_RUN_IN_PROGRESS)
                elif text == "/cost":
                    send_cost_message(TELEGRAM_BOT_TOKEN, chat_id, COST_DB_PATH, reply_markup=main_menu_keyboard())
                elif chat_id in start_run_state and start_run_state[chat_id].get("step") == "spend":
                    try:
                        max_spend_usd = float(text)
                        if max_spend_usd > 0:
                            pending = {
                                "keywords": None,
                                "count": "100",
                                "no_hyphens": False,
                                "tlds": ["com"],
                                "generation_spectrum": get_generation_spectrum(),
                                "exit_criteria": "spend_limit",
                                "max_spend_usd": max_spend_usd,
                                "llm_scores": False,
                            }
                            start_run_state[chat_id] = {"step": "model", "pending": pending}
                            send_telegram(
                                TELEGRAM_BOT_TOKEN,
                                chat_id,
                                GENERATION_MODEL_PROMPT,
                                reply_markup=keyboard_generation_model(),
                            )
                        else:
                            send_telegram(TELEGRAM_BOT_TOKEN, chat_id, ENTER_POSITIVE_NUMBER)
                    except ValueError:
                        send_telegram(TELEGRAM_BOT_TOKEN, chat_id, ENTER_NUMBER)
                    continue
                elif chat_id in run_options_state and run_options_state[chat_id].get("step") == "spend":
                    try:
                        max_spend_usd = float(text)
                        if max_spend_usd > 0:
                            run_options_state[chat_id]["max_spend_usd"] = max_spend_usd
                            run_options_state[chat_id]["step"] = "confirm"
                            summary = build_run_options_confirm_summary(run_options_state[chat_id])
                            send_telegram(
                                TELEGRAM_BOT_TOKEN,
                                chat_id,
                                summary + "\n\n" + START_RUN_CONFIRM,
                                reply_markup=keyboard_confirm(),
                            )
                        else:
                            send_telegram(TELEGRAM_BOT_TOKEN, chat_id, ENTER_POSITIVE_NUMBER)
                    except ValueError:
                        send_telegram(TELEGRAM_BOT_TOKEN, chat_id, ENTER_NUMBER)
                    continue
                elif chat_id in run_options_state and run_options_state[chat_id].get("step") == "keywords":
                    run_options_state[chat_id]["keywords"] = text or None
                    run_options_state[chat_id]["step"] = "no_hyphens"
                    send_telegram(
                        TELEGRAM_BOT_TOKEN,
                        chat_id,
                        NO_HYPHENS_PROMPT,
                        reply_markup=keyboard_no_hyphens(),
                    )
                else:
                    send_telegram(
                        TELEGRAM_BOT_TOKEN,
                        chat_id,
                        USE_START_OR_MENU,
                        reply_markup=main_menu_keyboard(),
                    )
                continue

            if callback:
                cq_id = callback.get("id")
                data = (callback.get("data") or "").strip()
                callback_answered = (
                    answer_callback_query(TELEGRAM_BOT_TOKEN, cq_id) if cq_id else True
                )

                # Stop is only on "Run started" message; from main menu we don't show it
                if data == "stop":
                    send_telegram(TELEGRAM_BOT_TOKEN, chat_id, NO_RUN_IN_PROGRESS)
                    continue
                if data == "run_info":
                    body = get_run_info_message(chat_id)
                    if body:
                        send_telegram(TELEGRAM_BOT_TOKEN, chat_id, body)
                    else:
                        send_telegram(TELEGRAM_BOT_TOKEN, chat_id, NO_RUN_IN_PROGRESS)
                    continue
                # Only resend main menu for stale callbacks (expired while bot was offline)
                main_menu_callbacks = {"run_options", "results", "cost", "rescore", "run_last_config"}
                if not callback_answered and data not in main_menu_callbacks:
                    send_welcome(chat_id)
                    continue

                if data == "rescore":
                    send_telegram(
                        TELEGRAM_BOT_TOKEN,
                        chat_id,
                        RESCORE_INTRO,
                        reply_markup=keyboard_rescore_confirm(),
                    )
                    continue
                if data == "rescore_clear_all":
                    clear_score_up_to_date_for_all(REGISTRY_PATH)
                    send_telegram(
                        TELEGRAM_BOT_TOKEN,
                        chat_id,
                        ALL_MARKED_RESCORE,
                        reply_markup=keyboard_rescore_confirm(),
                    )
                    continue
                if data == "rescore_cancel":
                    rescore_state.pop(chat_id, None)
                    send_telegram(TELEGRAM_BOT_TOKEN, chat_id, CANCELLED, reply_markup=main_menu_keyboard())
                    continue
                if data == "rescore_stop":
                    if chat_id in rescore_state and rescore_state[chat_id].get("stop_flag"):
                        rescore_state[chat_id]["stop_flag"].set()
                    continue
                if data == "rescore_start":
                    if chat_id in rescore_state and rescore_state[chat_id].get("step") == "running":
                        send_telegram(
                            TELEGRAM_BOT_TOKEN,
                            chat_id,
                            RESCORE_IN_PROGRESS,
                        )
                        continue
                    candidates_list = get_rescore_candidates(RESULTS_JSON_PATH, REGISTRY_PATH)
                    total_candidates = len(candidates_list)
                    if total_candidates == 0:
                        send_telegram(
                            TELEGRAM_BOT_TOKEN,
                            chat_id,
                            NO_DOMAINS_TO_RESCORE,
                            reply_markup=main_menu_keyboard(),
                        )
                        continue
                    stop_flag = threading.Event()
                    rescore_state[chat_id] = {"step": "running", "stop_flag": stop_flag}

                    def _run_rescore_thread(cid: str, flag: threading.Event, total: int) -> None:
                        last_progress_at = [0]  # mutable so closure can update

                        def progress_cb(scored: int, tot: int) -> None:
                            if scored <= 0:
                                return
                            if last_progress_at[0] == 0 and scored >= min(RESCORE_BATCH_SIZE, tot):
                                last_progress_at[0] = scored
                                send_telegram(
                                    TELEGRAM_BOT_TOKEN,
                                    cid,
                                    f"Re-scored {scored}/{tot} so far…",
                                )
                            elif scored >= last_progress_at[0] + 90:
                                last_progress_at[0] = scored
                                send_telegram(
                                    TELEGRAM_BOT_TOKEN,
                                    cid,
                                    rescore_progress(scored, tot),
                                )

                        n = run_rescore(stop_check=flag.is_set, progress_cb=progress_cb)
                        if flag.is_set():
                            send_telegram(
                                TELEGRAM_BOT_TOKEN,
                                cid,
                                rescore_stopped(n),
                                reply_markup=main_menu_keyboard(),
                            )
                        else:
                            send_telegram(
                                TELEGRAM_BOT_TOKEN,
                                cid,
                                rescore_complete(n),
                                reply_markup=main_menu_keyboard(),
                            )
                        rescore_state.pop(cid, None)

                    send_telegram(
                        TELEGRAM_BOT_TOKEN,
                        chat_id,
                        rescore_running(total_candidates, RESCORE_BATCH_SIZE),
                        reply_markup=keyboard_rescore_stop(),
                    )
                    t = threading.Thread(
                        target=_run_rescore_thread,
                        args=(chat_id, stop_flag, total_candidates),
                        daemon=True,
                    )
                    t.start()
                    continue

                if data == "run_default":
                    run_default_state[chat_id] = {"step": "model"}
                    send_telegram(
                        TELEGRAM_BOT_TOKEN,
                        chat_id,
                        GENERATION_MODEL_PROMPT,
                        reply_markup=keyboard_generation_model(),
                    )
                elif data == "run_last_config":
                    opts = results_get_last_run_options(RESULTS_JSON_PATH)
                    if opts is None:
                        send_telegram(
                            TELEGRAM_BOT_TOKEN,
                            chat_id,
                            NO_PREVIOUS_RUN,
                            reply_markup=main_menu_keyboard(),
                        )
                    else:
                        state = {
                            "keywords": opts["keywords"],
                            "count": str(opts["count"]),
                            "no_hyphens": opts["no_hyphens"],
                            "tlds": opts["tlds"],
                            "generation_spectrum": opts.get("generation_spectrum", get_generation_spectrum()),
                            "exit_criteria": opts.get("exit_criteria", "batches"),
                            "batches": opts.get("batches", 1),
                            "max_spend_usd": opts.get("max_spend_usd"),
                            "llm_scores": opts["llm_scores"],
                            "generation_model": opts.get("generation_model"),
                        }
                        run_last_config_state[chat_id] = state
                        if not state.get("generation_model"):
                            state["step"] = "model"
                            send_telegram(
                                TELEGRAM_BOT_TOKEN,
                                chat_id,
                                GENERATION_MODEL_PROMPT,
                                reply_markup=keyboard_generation_model(),
                            )
                        else:
                            summary = build_run_options_confirm_summary(state)
                            send_telegram(
                                TELEGRAM_BOT_TOKEN,
                                chat_id,
                                summary + "\n\n" + START_RUN_CONFIRM,
                                reply_markup=keyboard_confirm_last_config(),
                            )
                elif data == "run_last_config_go":
                    state = run_last_config_state.pop(chat_id, None)
                    if state is not None:
                        next_offset_list = [telegram_offset]
                        apply_run_options_state(state, chat_id, next_offset_list)
                        telegram_offset = next_offset_list[0]
                    else:
                        send_telegram(
                            TELEGRAM_BOT_TOKEN,
                            chat_id,
                            SESSION_EXPIRED,
                            reply_markup=main_menu_keyboard(),
                        )
                elif data == "run_last_config_cancel":
                    run_last_config_state.pop(chat_id, None)
                    send_telegram(
                        TELEGRAM_BOT_TOKEN,
                        chat_id,
                        "Cancelled.",
                        reply_markup=main_menu_keyboard(),
                    )
                elif data == "start_run":
                    start_run_state[chat_id] = {"step": "exit_criteria"}
                    send_telegram(
                        TELEGRAM_BOT_TOKEN,
                        chat_id,
                        WHEN_SHOULD_RUN_STOP,
                        reply_markup=keyboard_start_run_exit_criteria(),
                    )
                elif data == "start_run_exit_count":
                    if chat_id not in start_run_state or start_run_state[chat_id].get("step") != "exit_criteria":
                        continue
                    start_run_state[chat_id]["exit_criteria"] = "count"
                    start_run_state[chat_id]["step"] = "count"
                    send_telegram(
                        TELEGRAM_BOT_TOKEN,
                        chat_id,
                        HOW_MANY_BATCHES,
                        reply_markup=keyboard_start_run_count(),
                    )
                elif data == "start_run_exit_spend":
                    if chat_id not in start_run_state or start_run_state[chat_id].get("step") != "exit_criteria":
                        continue
                    start_run_state[chat_id]["exit_criteria"] = "spend_limit"
                    start_run_state[chat_id]["step"] = "spend"
                    send_telegram(
                        TELEGRAM_BOT_TOKEN,
                        chat_id,
                        MAX_SPEND_PROMPT,
                        reply_markup=keyboard_start_run_spend(),
                    )
                elif data == "start_run_exit_until_stopped":
                    if chat_id not in start_run_state or start_run_state[chat_id].get("step") != "exit_criteria":
                        continue
                    pending = {
                        "keywords": None,
                        "count": "100",
                        "no_hyphens": False,
                        "tlds": ["com"],
                        "generation_spectrum": get_generation_spectrum(),
                        "exit_criteria": "until_stopped",
                        "llm_scores": False,
                    }
                    start_run_state[chat_id] = {"step": "model", "pending": pending}
                    send_telegram(
                        TELEGRAM_BOT_TOKEN,
                        chat_id,
                        GENERATION_MODEL_PROMPT,
                        reply_markup=keyboard_generation_model(),
                    )
                elif data.startswith("start_run_count_"):
                    if chat_id not in start_run_state or start_run_state[chat_id].get("step") != "count":
                        continue
                    max_batches = int(data.replace("start_run_count_", ""))
                    pending = {
                        "keywords": None,
                        "count": "100",
                        "no_hyphens": False,
                        "tlds": ["com"],
                        "generation_spectrum": get_generation_spectrum(),
                        "exit_criteria": "batches",
                        "batches": max_batches,
                        "llm_scores": False,
                    }
                    start_run_state[chat_id] = {"step": "model", "pending": pending}
                    send_telegram(
                        TELEGRAM_BOT_TOKEN,
                        chat_id,
                        GENERATION_MODEL_PROMPT,
                        reply_markup=keyboard_generation_model(),
                    )
                elif data.startswith("start_run_spend_"):
                    if chat_id not in start_run_state or start_run_state[chat_id].get("step") != "spend":
                        continue
                    max_spend_usd = float(data.replace("start_run_spend_", ""))
                    pending = {
                        "keywords": None,
                        "count": "100",
                        "no_hyphens": False,
                        "tlds": ["com"],
                        "generation_spectrum": get_generation_spectrum(),
                        "exit_criteria": "spend_limit",
                        "max_spend_usd": max_spend_usd,
                        "llm_scores": False,
                    }
                    start_run_state[chat_id] = {"step": "model", "pending": pending}
                    send_telegram(
                        TELEGRAM_BOT_TOKEN,
                        chat_id,
                        GENERATION_MODEL_PROMPT,
                        reply_markup=keyboard_generation_model(),
                    )
                elif data == "start_run_cancel":
                    start_run_state.pop(chat_id, None)
                    send_telegram(TELEGRAM_BOT_TOKEN, chat_id, CANCELLED, reply_markup=main_menu_keyboard())
                elif data == "cost":
                    send_cost_message(TELEGRAM_BOT_TOKEN, chat_id, COST_DB_PATH, reply_markup=main_menu_keyboard())
                elif data == "run_options":
                    run_options_state[chat_id] = {"step": "keywords"}
                    send_telegram(
                        TELEGRAM_BOT_TOKEN,
                        chat_id,
                        KEYWORDS_PROMPT,
                        reply_markup=keyboard_keywords(),
                    )
                elif data == "opt_skip":
                    if chat_id in run_options_state and run_options_state[chat_id].get("step") == "keywords":
                        run_options_state[chat_id]["keywords"] = None
                        run_options_state[chat_id]["step"] = "no_hyphens"
                        send_telegram(
                            TELEGRAM_BOT_TOKEN,
                            chat_id,
                            NO_HYPHENS_PROMPT,
                            reply_markup=keyboard_no_hyphens(),
                        )
                elif data.startswith("opt_count_"):
                    if chat_id not in run_options_state:
                        continue
                    count_choice = data.replace("opt_count_", "")
                    run_options_state[chat_id]["count"] = "100" if count_choice == "max" else count_choice
                    run_options_state[chat_id]["step"] = "exit_criteria"
                    send_telegram(
                        TELEGRAM_BOT_TOKEN,
                        chat_id,
                        EXIT_CRITERIA_PROMPT,
                        reply_markup=keyboard_run_options_exit_criteria(),
                    )
                elif data in ("opt_hyphens_yes", "opt_hyphens_no"):
                    if chat_id not in run_options_state:
                        continue
                    run_options_state[chat_id]["no_hyphens"] = data == "opt_hyphens_yes"
                    run_options_state[chat_id]["step"] = "tlds"
                    send_telegram(
                        TELEGRAM_BOT_TOKEN,
                        chat_id,
                        TLDS_PROMPT,
                        reply_markup=keyboard_tlds(),
                    )
                elif data.startswith("opt_tld_"):
                    if chat_id not in run_options_state:
                        continue
                    tld_map = {"opt_tld_com": ["com"], "opt_tld_ai": ["ai"], "opt_tld_com_ai": ["com", "ai"]}
                    run_options_state[chat_id]["tlds"] = tld_map.get(data, ["com"])
                    run_options_state[chat_id]["step"] = "model"
                    run_options_state[chat_id]["generation_spectrum"] = get_generation_spectrum()
                    run_options_state[chat_id]["llm_scores"] = True  # scoring always uses MiniMax
                    send_telegram(
                        TELEGRAM_BOT_TOKEN,
                        chat_id,
                        GENERATION_MODEL_PROMPT,
                        reply_markup=keyboard_generation_model(),
                    )
                elif data in ("opt_model_m25", "opt_model_m2her"):
                    model_val = "MiniMax-M2.5" if data == "opt_model_m25" else "M2-her"
                    if chat_id in run_last_config_state and run_last_config_state[chat_id].get("step") == "model":
                        run_last_config_state[chat_id]["generation_model"] = model_val
                        run_last_config_state[chat_id]["step"] = "confirm"
                        summary = build_run_options_confirm_summary(run_last_config_state[chat_id])
                        send_telegram(
                            TELEGRAM_BOT_TOKEN,
                            chat_id,
                            summary + "\n\n" + START_RUN_CONFIRM,
                            reply_markup=keyboard_confirm_last_config(),
                        )
                    elif chat_id in run_default_state and run_default_state[chat_id].get("step") == "model":
                        run_default_state.pop(chat_id, None)
                        default_run_options = {
                            "keywords": None,
                            "count": "100",
                            "no_hyphens": False,
                            "tlds": ["com"],
                            "generation_spectrum": get_generation_spectrum(),
                            "exit_criteria": "until_stopped",
                            "llm_scores": False,
                            "generation_model": model_val,
                        }
                        current_run_options_by_chat[chat_id] = default_run_options
                        send_telegram(TELEGRAM_BOT_TOKEN, chat_id, RUN_STARTED, reply_markup=run_started_keyboard())
                        stop_flag = threading.Event()
                        run_finished = threading.Event()
                        next_offset_list = [telegram_offset]
                        poller = threading.Thread(
                            target=_run_poller_thread,
                            args=(telegram_offset, stop_flag, run_finished, next_offset_list, get_run_info_message),
                            daemon=True,
                        )
                        poller.start()
                        run_id = f"tg-{uuid.uuid4().hex[:12]}"
                        try:
                            run_pipeline(
                                run_id=run_id,
                                batch_index=1,
                                total_batches=1,
                                source="telegram",
                                from_telegram=True,
                                stop_check=stop_flag.is_set,
                                generation_model=model_val,
                            )
                        finally:
                            current_run_options_by_chat.pop(chat_id, None)
                        run_finished.set()
                        poller.join(timeout=5)
                        if next_offset_list:
                            telegram_offset = next_offset_list[0]
                        if not stop_flag.is_set():
                            send_telegram(TELEGRAM_BOT_TOKEN, chat_id, RUN_COMPLETED)
                            send_run_results_message(TELEGRAM_BOT_TOKEN, chat_id, RESULTS_JSON_PATH, run_id, max_domains=50, registry_path=REGISTRY_PATH)
                    elif chat_id in start_run_state and start_run_state[chat_id].get("step") == "model":
                        pending = start_run_state[chat_id].get("pending")
                        start_run_state.pop(chat_id, None)
                        if pending:
                            run_info_state = {**pending, "generation_model": model_val}
                            current_run_options_by_chat[chat_id] = run_info_state
                            send_telegram(TELEGRAM_BOT_TOKEN, chat_id, RUN_STARTED, reply_markup=run_started_keyboard())
                            try:
                                if pending.get("exit_criteria") == "until_stopped":
                                    stop_requested, telegram_offset = _run_loop_from_telegram(
                                        telegram_offset, chat_id=chat_id, run_options=run_info_state, get_run_info_message=get_run_info_message
                                    )
                                elif pending.get("exit_criteria") == "batches":
                                    stop_requested, telegram_offset = _run_loop_from_telegram(
                                        telegram_offset,
                                        max_batches=pending.get("batches", 1),
                                        chat_id=chat_id,
                                        run_options=run_info_state,
                                        get_run_info_message=get_run_info_message,
                                    )
                                else:
                                    stop_requested, telegram_offset = _run_loop_from_telegram(
                                        telegram_offset,
                                        max_spend_usd=pending.get("max_spend_usd"),
                                        chat_id=chat_id,
                                        run_options=run_info_state,
                                        get_run_info_message=get_run_info_message,
                                    )
                            finally:
                                current_run_options_by_chat.pop(chat_id, None)
                    elif chat_id in run_options_state and run_options_state[chat_id].get("step") == "model":
                        run_options_state[chat_id]["generation_model"] = model_val
                        if run_options_state[chat_id].pop("model_after_confirm", False):
                            run_options_state[chat_id]["step"] = "confirm"
                            summary = build_run_options_confirm_summary(run_options_state[chat_id])
                            send_telegram(
                                TELEGRAM_BOT_TOKEN,
                                chat_id,
                                summary + "\n\n" + START_RUN_CONFIRM,
                                reply_markup=keyboard_confirm(),
                            )
                        else:
                            run_options_state[chat_id]["step"] = "generation_style"
                            send_telegram(
                                TELEGRAM_BOT_TOKEN,
                                chat_id,
                                GENERATION_STYLE_PROMPT,
                                reply_markup=keyboard_generation_spectrum(),
                            )
                    continue
                elif data.startswith("opt_spectrum_"):
                    if chat_id not in run_options_state:
                        continue
                    try:
                        n = int(data.replace("opt_spectrum_", ""))
                        if 1 <= n <= 5:
                            run_options_state[chat_id]["generation_spectrum"] = n
                            set_generation_spectrum(n)
                            run_options_state[chat_id]["step"] = "count"
                            send_telegram(
                                TELEGRAM_BOT_TOKEN,
                                chat_id,
                                HOW_MANY_DOMAINS_PER_BATCH,
                                reply_markup=keyboard_count(),
                            )
                    except ValueError:
                        pass
                elif data == "opt_exit_batches":
                    if chat_id not in run_options_state:
                        continue
                    run_options_state[chat_id]["exit_criteria"] = "batches"
                    run_options_state[chat_id]["step"] = "batches"
                    send_telegram(
                        TELEGRAM_BOT_TOKEN,
                        chat_id,
                        HOW_MANY_BATCHES,
                        reply_markup=keyboard_batches(),
                    )
                elif data == "opt_exit_spend":
                    if chat_id not in run_options_state:
                        continue
                    run_options_state[chat_id]["exit_criteria"] = "spend_limit"
                    run_options_state[chat_id]["step"] = "spend"
                    send_telegram(
                        TELEGRAM_BOT_TOKEN,
                        chat_id,
                        MAX_SPEND_PROMPT,
                        reply_markup=keyboard_run_options_spend(),
                    )
                elif data == "opt_exit_until_stopped":
                    if chat_id not in run_options_state:
                        continue
                    run_options_state[chat_id]["exit_criteria"] = "until_stopped"
                    run_options_state[chat_id]["step"] = "confirm"
                    summary = build_run_options_confirm_summary(run_options_state[chat_id])
                    send_telegram(
                        TELEGRAM_BOT_TOKEN,
                        chat_id,
                        summary + "\n\n" + START_RUN_CONFIRM,
                        reply_markup=keyboard_confirm(),
                    )
                elif data.startswith("opt_batches_"):
                    if chat_id not in run_options_state:
                        continue
                    run_options_state[chat_id]["batches"] = int(data.replace("opt_batches_", ""))
                    run_options_state[chat_id]["step"] = "confirm"
                    summary = build_run_options_confirm_summary(run_options_state[chat_id])
                    send_telegram(
                        TELEGRAM_BOT_TOKEN,
                        chat_id,
                        summary + "\n\n" + START_RUN_CONFIRM,
                        reply_markup=keyboard_confirm(),
                    )
                elif data.startswith("opt_run_spend_"):
                    if chat_id not in run_options_state:
                        continue
                    run_options_state[chat_id]["max_spend_usd"] = float(data.replace("opt_run_spend_", ""))
                    run_options_state[chat_id]["step"] = "confirm"
                    summary = build_run_options_confirm_summary(run_options_state[chat_id])
                    send_telegram(
                        TELEGRAM_BOT_TOKEN,
                        chat_id,
                        summary + "\n\n" + START_RUN_CONFIRM,
                        reply_markup=keyboard_confirm(),
                    )
                elif data == "opt_go":
                    if chat_id not in run_options_state:
                        continue
                    state = run_options_state[chat_id]
                    if not state.get("generation_model"):
                        send_telegram(
                            TELEGRAM_BOT_TOKEN,
                            chat_id,
                            MUST_CHOOSE_MODEL,
                            reply_markup=keyboard_generation_model(),
                        )
                        state["step"] = "model"
                        state["model_after_confirm"] = True
                        continue
                    state = run_options_state.pop(chat_id)
                    next_offset_list = [telegram_offset]
                    apply_run_options_state(state, chat_id, next_offset_list)
                    telegram_offset = next_offset_list[0]
                elif data == "opt_cancel":
                    run_options_state.pop(chat_id, None)
                    send_telegram(TELEGRAM_BOT_TOKEN, chat_id, CANCELLED, reply_markup=main_menu_keyboard())
                elif data == "results":
                    results_state[chat_id] = {"step": "tld"}
                    send_telegram(
                        TELEGRAM_BOT_TOKEN,
                        chat_id,
                        FILTER_BY_TLD,
                        reply_markup=keyboard_results_tld(),
                    )
                elif data.startswith("res_tld_"):
                    if chat_id not in results_state or results_state[chat_id].get("step") != "tld":
                        continue
                    tld_map = {
                        "res_tld_any": None,
                        "res_tld_com": ["com"],
                        "res_tld_ai": ["ai"],
                        "res_tld_com_ai": ["com", "ai"],
                    }
                    results_state[chat_id]["tlds"] = tld_map.get(data)
                    results_state[chat_id]["step"] = "count"
                    send_telegram(
                        TELEGRAM_BOT_TOKEN,
                        chat_id,
                        HOW_MANY_TO_SHOW,
                        reply_markup=keyboard_results_count(),
                    )
                elif data.startswith("res_count_"):
                    if chat_id not in results_state:
                        continue
                    state = results_state.pop(chat_id)
                    max_domains = int(data.replace("res_count_", ""))
                    send_results_message(
                        TELEGRAM_BOT_TOKEN,
                        chat_id,
                        RESULTS_JSON_PATH,
                        last_n_batches=None,
                        score_type_filter=state.get("score_type_filter"),
                        tlds=state.get("tlds"),
                        max_domains=max_domains,
                        reply_markup=main_menu_keyboard(),
                        registry_path=REGISTRY_PATH,
                    )
                elif data == "res_cancel":
                    results_state.pop(chat_id, None)
                    send_telegram(TELEGRAM_BOT_TOKEN, chat_id, CANCELLED, reply_markup=main_menu_keyboard())


def main() -> None:
    parser = argparse.ArgumentParser(description="Domain discovery pipeline")
    parser.add_argument(
        "command",
        nargs="?",
        default="run",
        choices=["run", "cost", "listen", "rescore"],
        help="run: full pipeline (default); cost: show cost history; listen: watch Telegram; rescore: re-score domains that aren't up to date",
    )
    parser.add_argument(
        "--keywords",
        type=str,
        default="",
        help="optional keywords/niche to steer domain ideas (e.g. tech, finance)",
    )
    parser.add_argument(
        "--count",
        type=str,
        default="100",
        metavar="N",
        help=f"number of domain names to generate per batch (default: 100, min: {MIN_DOMAINS}, max: {MAX_DOMAINS})",
    )
    parser.add_argument(
        "--no-hyphens",
        action="store_true",
        help="only suggest and keep domains without hyphens (e.g. coolbrand.com not cool-brand.com)",
    )
    parser.add_argument(
        "--batches",
        type=int,
        default=1,
        metavar="N",
        help="number of batches in this run (default: 1, min: 1, max: 50)",
    )
    parser.add_argument(
        "--loop",
        action="store_true",
        help=f"never-ending mode: run until you send /stop in Telegram or {LOOP_MAX_HOURS}h / ${LOOP_MAX_COST_USD} limit (then finish current run and exit)",
    )
    parser.add_argument(
        "--tld",
        nargs="*",
        default=None,
        metavar="TLD",
        help="TLD(s) to generate and check, e.g. --tld com ai (default: com)",
    )
    parser.add_argument(
        "--repeat",
        action="store_true",
        help="use configuration from the most recent run (keywords, count, no-hyphens, tlds); --batches still applies",
    )
    parser.add_argument(
        "--generation-style",
        type=int,
        default=None,
        metavar="1-5",
        help="generation spectrum 1-5 (1=most niche, 5=most obvious). Default: saved preference or 3. Saves choice for next run.",
    )
    parser.add_argument(
        "--clear-all",
        action="store_true",
        help="for rescore: un-mark all domains as up to date so every domain is eligible for re-score",
    )
    args = parser.parse_args()

    if args.command == "rescore":
        if args.clear_all:
            clear_score_up_to_date_for_all(REGISTRY_PATH)
            print(messages.RESCORE_ALL_MARKED)
        if not MINIMAX_API_KEY:
            print(messages.ERROR_MINIMAX_NOT_SET, file=sys.stderr)
            sys.exit(1)
        candidates = get_rescore_candidates(RESULTS_JSON_PATH, REGISTRY_PATH)
        if not candidates:
            print(messages.RESCORE_NO_DOMAINS_CLI)
            return
        total = len(candidates)
        print(messages.rescore_start_cli(total, RESCORE_BATCH_SIZE))
        stop_flag: list[bool] = [False]
        def _on_sigint(_sig: object, _frame: object) -> None:
            stop_flag[0] = True
        try:
            old = signal.signal(signal.SIGINT, _on_sigint)
        except (ValueError, OSError):
            old = None
        def _progress(scored: int, tot: int) -> None:
            print(messages.RESCORE_PROGRESS_CLI.format(scored=scored, total=tot))
        try:
            n = run_rescore(
                stop_check=lambda: stop_flag[0],
                progress_cb=_progress,
            )
            if stop_flag[0]:
                print(messages.RESCORE_STOPPED_CLI.format(n=n))
            else:
                print(messages.RESCORE_COMPLETE_CLI.format(n=n))
        finally:
            if old is not None:
                try:
                    signal.signal(signal.SIGINT, old)
                except (ValueError, OSError):
                    pass
        return

    if args.command == "cost":
        cmd_cost()
        return

    if args.command == "listen":
        try:
            cmd_listen()
        finally:
            if TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
                ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
                send_telegram(TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, down_at(APP_NAME, ts))
        return

    # Full pipeline
    if not MINIMAX_API_KEY:
        print(messages.ERROR_MINIMAX_NOT_SET, file=sys.stderr)
        sys.exit(1)

    batches = max(1, min(50, args.batches))
    if getattr(args, "repeat", False):
        opts = results_get_last_run_options(RESULTS_JSON_PATH)
        if opts is None:
            print(messages.NO_PREVIOUS_RUN_CLI, file=sys.stderr)
            sys.exit(1)
        keywords = opts["keywords"]
        count = opts["count"]
        no_hyphens = opts["no_hyphens"]
        tlds = opts["tlds"]
        generation_spectrum = opts.get("generation_spectrum", get_generation_spectrum())
    else:
        count_arg = args.count.strip().lower()
        if count_arg == "max":
            count = MAX_DOMAINS  # legacy: treat "max" as 100
        else:
            try:
                count = int(args.count)
            except ValueError:
                print(f"Error: --count must be an integer (min: {MIN_DOMAINS}, max: {MAX_DOMAINS}).", file=sys.stderr)
                sys.exit(1)
            count = max(MIN_DOMAINS, min(MAX_DOMAINS, count))
        tlds_raw = args.tld if args.tld is not None else ["com"]
        tlds = [t.strip().lower().lstrip(".") for t in tlds_raw if t and str(t).strip()]
        if not tlds:
            tlds = ["com"]
        keywords = args.keywords or None
        no_hyphens = args.no_hyphens
        generation_spectrum = getattr(args, "generation_style", None)
        if generation_spectrum is not None:
            generation_spectrum = max(1, min(5, generation_spectrum))
            set_generation_spectrum(generation_spectrum)
        else:
            generation_spectrum = get_generation_spectrum()

    if args.loop:
        print(messages.LOOP_MODE_CLI.format(hours=LOOP_MAX_HOURS, cost=LOOP_MAX_COST_USD))
        stop_requested, _ = _run_loop_from_telegram(None)
        if stop_requested:
            print("\n" + messages.STOP_RECEIVED)
        print(f"Total tracked: ${total_tracked(COST_DB_PATH):.4f}")
        return

    run_id = f"cli-{uuid.uuid4().hex[:12]}"
    for batch_index in range(1, batches + 1):
        if batches > 1:
            print(f"\n--- Batch {batch_index}/{batches} ---")
        run_pipeline(
            keywords=keywords,
            count=count,
            no_hyphens=no_hyphens,
            tlds=tlds,
            run_id=run_id,
            batch_index=batch_index,
            total_batches=batches,
            source="cli",
            generation_spectrum=generation_spectrum,
        )

    if batches > 1:
        print(f"\nRun completed ({batches} batch(es)). Total tracked: ${total_tracked(COST_DB_PATH):.4f}")


if __name__ == "__main__":
    main()
