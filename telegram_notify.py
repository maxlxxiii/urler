"""Send results to Telegram via Bot API."""
from pathlib import Path
from urllib.parse import quote

import requests

from messages import (
    AVAILABLE_TAKEN_LINE,
    BATCH_COST,
    BATCH_HEADER,
    BATCH_HEADER_SINGLE,
    DATABASE_LINE,
    DOMAIN_CHECK_COMPLETE,
    DUPLICATES_REMOVED,
    GENERATED_LINE,
    NO_AVAILABLE_THIS_BATCH,
    NO_DOMAINS_FOUND,
    RESULTS_HEADER_ALL,
    RESULTS_HEADER_LAST,
    RESULTS_RUN_HEADER,
    TIME_LINE,
    TOP_AVAILABLE_HEADER,
    TOTAL_TRACKED,
    RECENT_BATCHES,
    NO_BATCHES_YET,
    BATCH_LINE,
)

TELEGRAM_SEND_URL = "https://api.telegram.org/bot{token}/sendMessage"
TELEGRAM_GET_UPDATES_URL = "https://api.telegram.org/bot{token}/getUpdates"
TELEGRAM_ANSWER_CALLBACK_URL = "https://api.telegram.org/bot{token}/answerCallbackQuery"


def _escape_html(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _format_duration(seconds: float) -> str:
    """Format seconds as e.g. 45s, 1m 30s, 1h 5m."""
    s = int(round(seconds))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        m, s = divmod(s, 60)
        return f"{m}m {s}s" if s else f"{m}m"
    h, rest = divmod(s, 3600)
    m, s = divmod(rest, 60)
    parts = [f"{h}h"]
    if m or s:
        parts.append(f"{m}m" if m else "")
        if s:
            parts.append(f"{s}s")
    return " ".join(p for p in parts if p).strip()


def build_message(
    available: list[str],
    taken_count: int,
    *,
    total_available: int | None = None,
    include_valuation: bool = False,
    domain_scores: dict[str, float] | None = None,
    cost_this_batch: float | None = None,
    batch_num: int | None = None,
    total_batches: int | None = None,
    generated_count: int | None = None,
    duplicates_removed: int | None = None,
    time_to_complete_seconds: float | None = None,
    time_to_generate_seconds: float | None = None,
    new_available_added: int | None = None,
    total_available_in_db: int | None = None,
) -> str:
    """Build an HTML message for Telegram. available is top 20 (or fewer) by score."""
    avail_total = total_available if total_available is not None else len(available)
    lines: list[str] = []
    if batch_num is not None and (total_batches is None or total_batches > 1):
        if total_batches is not None:
            lines.append("<b>" + BATCH_HEADER.format(batch_num=batch_num, total_batches=total_batches) + "</b>")
        else:
            lines.append("<b>" + BATCH_HEADER_SINGLE.format(batch_num=batch_num) + "</b>")
        lines.append("")
    lines.append("<b>" + DOMAIN_CHECK_COMPLETE + "</b>")
    if generated_count is not None and generated_count >= 0:
        gen_parts = [GENERATED_LINE.format(count=generated_count)]
        if duplicates_removed is not None and duplicates_removed > 0 and generated_count > 0:
            gen_parts.append(DUPLICATES_REMOVED.format(count=duplicates_removed))
        lines.append(" | ".join(gen_parts))
    lines.append(AVAILABLE_TAKEN_LINE.format(avail=avail_total, taken=taken_count))
    if new_available_added is not None and total_available_in_db is not None:
        lines.append(DATABASE_LINE.format(new=new_available_added, total=total_available_in_db))
    time_parts = []
    if time_to_generate_seconds is not None:
        time_parts.append(f"Gen: {_format_duration(time_to_generate_seconds)}")
    if time_to_complete_seconds is not None:
        time_parts.append(f"Total: {_format_duration(time_to_complete_seconds)}")
    if time_parts:
        lines.append(TIME_LINE.format(parts=" | ".join(time_parts)))
    lines.append("")
    if available:
        lines.append("<b>" + TOP_AVAILABLE_HEADER + "</b>")
        for d in available:
            whois_url = f"https://www.whois.com/whois/{quote(d)}"
            safe_d = _escape_html(d)
            score_str = ""
            if include_valuation and domain_scores and d in domain_scores:
                score_str = f" (score: {domain_scores[d]:.2f})"
            lines.append(f'• <a href="{whois_url}">{safe_d}</a>{score_str}')
    else:
        lines.append(NO_AVAILABLE_THIS_BATCH)
    if cost_this_batch is not None:
        lines.append("")
        lines.append(f"<b>{BATCH_COST}</b>: ${cost_this_batch:.4f}")
    return "\n".join(lines)


def send_telegram(
    bot_token: str,
    chat_id: str,
    text: str,
    *,
    parse_mode: str = "HTML",
    reply_markup: dict | None = None,
) -> None:
    """Send a message to the given chat."""
    url = TELEGRAM_SEND_URL.format(token=bot_token)
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": parse_mode,
        "disable_web_page_preview": True,
    }
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    resp = requests.post(url, json=payload, timeout=30)
    resp.raise_for_status()
    data = resp.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram API error: {data}")


def answer_callback_query(
    bot_token: str,
    callback_query_id: str,
    *,
    text: str | None = None,
    show_alert: bool = False,
) -> bool:
    """Answer a callback query (clears loading state on the button). Returns False if callback expired (400), True otherwise."""
    url = TELEGRAM_ANSWER_CALLBACK_URL.format(token=bot_token)
    payload = {"callback_query_id": str(callback_query_id), "show_alert": show_alert}
    if text:
        payload["text"] = text
    resp = requests.post(url, json=payload, timeout=10)
    if resp.status_code == 400:
        return False
    resp.raise_for_status()
    data = resp.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram API error: {data}")
    return True


def get_updates(
    bot_token: str,
    offset: int | None = None,
    timeout_sec: int = 30,
) -> tuple[list[dict], int]:
    """Poll getUpdates. Returns (list of update dicts, next_offset)."""
    url = TELEGRAM_GET_UPDATES_URL.format(token=bot_token)
    params = {"timeout": timeout_sec}
    if offset is not None:
        params["offset"] = offset
    try:
        resp = requests.get(url, params=params, timeout=timeout_sec + 5)
        resp.raise_for_status()
        data = resp.json()
        if not data.get("ok"):
            return [], offset or 0
        updates = data.get("result") or []
        next_offset = offset or 0
        for u in updates:
            next_offset = max(next_offset, u.get("update_id", 0) + 1)
        return updates, next_offset
    except Exception:
        return [], offset or 0


def main_menu_keyboard() -> dict:
    """Inline keyboard: Run | Results; Cost; Re-score; Run again (last config at bottom)."""
    return {
        "inline_keyboard": [
            [
                {"text": "Run", "callback_data": "run_options"},
                {"text": "Results", "callback_data": "results"},
            ],
            [{"text": "Cost", "callback_data": "cost"}],
            [{"text": "Re-score", "callback_data": "rescore"}],
            [{"text": "Run again", "callback_data": "run_last_config"}],
        ]
    }


def keyboard_rescore_confirm() -> dict:
    """Re-score flow: Start re-score | Mark all for re-score | Cancel."""
    return {
        "inline_keyboard": [
            [{"text": "Start re-score", "callback_data": "rescore_start"}],
            [{"text": "Mark all for re-score", "callback_data": "rescore_clear_all"}],
            [{"text": "Cancel", "callback_data": "rescore_cancel"}],
        ]
    }


def keyboard_rescore_stop() -> dict:
    """Re-score running: Stop button."""
    return {"inline_keyboard": [[{"text": "Stop", "callback_data": "rescore_stop"}]]}


def run_started_keyboard() -> dict:
    """Inline keyboard for 'Run started' and batch result messages: Stop | Run info."""
    return {
        "inline_keyboard": [
            [
                {"text": "Stop", "callback_data": "stop"},
                {"text": "Run info", "callback_data": "run_info"},
            ],
        ]
    }


def digest_menu_keyboard() -> dict:
    """Inline keyboard for message after each run: Run again | Cost; Run again (last config at bottom)."""
    return {
        "inline_keyboard": [
            [
                {"text": "Run again", "callback_data": "run_default"},
                {"text": "Cost", "callback_data": "cost"},
            ],
            [{"text": "Run again", "callback_data": "run_last_config"}],
        ]
    }


def keyboard_keywords() -> dict:
    """Run with options: Keywords step - Skip."""
    return {"inline_keyboard": [[{"text": "Skip", "callback_data": "opt_skip"}]]}


def keyboard_count() -> dict:
    """Run with options: Count step (domains per batch) - 10, 25, 50, 100."""
    return {
        "inline_keyboard": [
            [
                {"text": "10", "callback_data": "opt_count_10"},
                {"text": "25", "callback_data": "opt_count_25"},
                {"text": "50", "callback_data": "opt_count_50"},
                {"text": "100", "callback_data": "opt_count_100"},
            ],
        ]
    }


def keyboard_no_hyphens() -> dict:
    """Run with options: No hyphens step."""
    return {
        "inline_keyboard": [
            [
                {"text": "Yes", "callback_data": "opt_hyphens_yes"},
                {"text": "No", "callback_data": "opt_hyphens_no"},
            ],
        ]
    }


def keyboard_tlds() -> dict:
    """Run with options: TLDs step - .com, .ai, .com + .ai."""
    return {
        "inline_keyboard": [
            [
                {"text": ".com", "callback_data": "opt_tld_com"},
                {"text": ".ai", "callback_data": "opt_tld_ai"},
                {"text": ".com + .ai", "callback_data": "opt_tld_com_ai"},
            ],
        ]
    }


def keyboard_generation_model() -> dict:
    """Run with options: Generation model - M2.5 or M2-her (required to start run)."""
    return {
        "inline_keyboard": [
            [
                {"text": "M2.5", "callback_data": "opt_model_m25"},
                {"text": "M2-her", "callback_data": "opt_model_m2her"},
            ],
        ]
    }


def keyboard_generation_spectrum() -> dict:
    """Run with options: Generation style (spectrum 1-5). 1 = most niche, 5 = most obvious."""
    return {
        "inline_keyboard": [
            [
                {"text": "1", "callback_data": "opt_spectrum_1"},
                {"text": "2", "callback_data": "opt_spectrum_2"},
                {"text": "3", "callback_data": "opt_spectrum_3"},
                {"text": "4", "callback_data": "opt_spectrum_4"},
                {"text": "5", "callback_data": "opt_spectrum_5"},
            ],
        ]
    }


def keyboard_run_options_exit_criteria() -> dict:
    """Run with options: End after N batches | Spend limit | Run until stopped."""
    return {
        "inline_keyboard": [
            [
                {"text": "End after N batches", "callback_data": "opt_exit_batches"},
                {"text": "Spend limit", "callback_data": "opt_exit_spend"},
            ],
            [{"text": "Run until stopped", "callback_data": "opt_exit_until_stopped"}],
        ]
    }


def keyboard_run_options_spend() -> dict:
    """Run with options: Max spend ($) - 1, 5, 10, 25 | Cancel."""
    return {
        "inline_keyboard": [
            [
                {"text": "$1", "callback_data": "opt_run_spend_1"},
                {"text": "$5", "callback_data": "opt_run_spend_5"},
                {"text": "$10", "callback_data": "opt_run_spend_10"},
                {"text": "$25", "callback_data": "opt_run_spend_25"},
            ],
            [{"text": "Cancel", "callback_data": "opt_cancel"}],
        ]
    }


def keyboard_batches() -> dict:
    """Run with options: Batches step - 1, 5, 10, 20, 50."""
    return {
        "inline_keyboard": [
            [
                {"text": "1", "callback_data": "opt_batches_1"},
                {"text": "5", "callback_data": "opt_batches_5"},
                {"text": "10", "callback_data": "opt_batches_10"},
                {"text": "20", "callback_data": "opt_batches_20"},
                {"text": "50", "callback_data": "opt_batches_50"},
            ],
        ]
    }


def keyboard_llm_scores() -> dict:
    """Run with options: LLM scores step."""
    return {
        "inline_keyboard": [
            [
                {"text": "Yes", "callback_data": "opt_llm_yes"},
                {"text": "No", "callback_data": "opt_llm_no"},
            ],
        ]
    }


def keyboard_confirm() -> dict:
    """Run with options: Confirm step - Start run | Cancel."""
    return {
        "inline_keyboard": [
            [
                {"text": "Start run", "callback_data": "opt_go"},
                {"text": "Cancel", "callback_data": "opt_cancel"},
            ],
        ]
    }


def keyboard_confirm_last_config() -> dict:
    """Run again (last config) confirm step - Start run | Cancel."""
    return {
        "inline_keyboard": [
            [
                {"text": "Start run", "callback_data": "run_last_config_go"},
                {"text": "Cancel", "callback_data": "run_last_config_cancel"},
            ],
        ]
    }


def keyboard_start_run_exit_criteria() -> dict:
    """Start run: Exit when? - Count | Spend limit | Until stopped | Cancel."""
    return {
        "inline_keyboard": [
            [
                {"text": "Count", "callback_data": "start_run_exit_count"},
                {"text": "Spend limit", "callback_data": "start_run_exit_spend"},
            ],
            [{"text": "Until stopped", "callback_data": "start_run_exit_until_stopped"}],
            [{"text": "Cancel", "callback_data": "start_run_cancel"}],
        ]
    }


def keyboard_start_run_count() -> dict:
    """Start run: How many batches? - 1, 5, 10, 20, 50 | Cancel."""
    return {
        "inline_keyboard": [
            [
                {"text": "1", "callback_data": "start_run_count_1"},
                {"text": "5", "callback_data": "start_run_count_5"},
                {"text": "10", "callback_data": "start_run_count_10"},
                {"text": "20", "callback_data": "start_run_count_20"},
                {"text": "50", "callback_data": "start_run_count_50"},
            ],
            [{"text": "Cancel", "callback_data": "start_run_cancel"}],
        ]
    }


def keyboard_start_run_spend() -> dict:
    """Start run: Max spend ($) - 1, 5, 10, 25 | Cancel."""
    return {
        "inline_keyboard": [
            [
                {"text": "$1", "callback_data": "start_run_spend_1"},
                {"text": "$5", "callback_data": "start_run_spend_5"},
                {"text": "$10", "callback_data": "start_run_spend_10"},
                {"text": "$25", "callback_data": "start_run_spend_25"},
            ],
            [{"text": "Cancel", "callback_data": "start_run_cancel"}],
        ]
    }


def keyboard_results_tld() -> dict:
    """Results flow: TLD step - Any | .com | .ai | .com + .ai."""
    return {
        "inline_keyboard": [
            [
                {"text": "Any", "callback_data": "res_tld_any"},
                {"text": ".com", "callback_data": "res_tld_com"},
                {"text": ".ai", "callback_data": "res_tld_ai"},
                {"text": ".com + .ai", "callback_data": "res_tld_com_ai"},
            ],
            [{"text": "Cancel", "callback_data": "res_cancel"}],
        ]
    }


def keyboard_results_count() -> dict:
    """Results flow: How many to show — 10, 25, 50, 100."""
    return {
        "inline_keyboard": [
            [
                {"text": "10", "callback_data": "res_count_10"},
                {"text": "25", "callback_data": "res_count_25"},
                {"text": "50", "callback_data": "res_count_50"},
                {"text": "100", "callback_data": "res_count_100"},
            ],
            [{"text": "Cancel", "callback_data": "res_cancel"}],
        ]
    }


def send_results_message(
    bot_token: str,
    chat_id: str,
    results_path: Path,
    *,
    last_n_batches: int | None = 10,
    score_type_filter: str | None = None,
    tlds: list[str] | None = None,
    max_domains: int = 20,
    reply_markup: dict | None = None,
    registry_path: Path | None = None,
) -> None:
    """Fetch top domains by score and send a formatted table (domain + score). Domains with score not up to date are excluded if registry_path is set."""
    from results import get_recent_domains_ranked

    ranked = get_recent_domains_ranked(
        results_path,
        last_n_batches=last_n_batches,
        score_type_filter=score_type_filter or None,
        tlds=tlds,
        max_domains=max_domains,
        registry_path=registry_path,
    )
    score_desc = {"ai": "AI scored"}.get(score_type_filter or "", "any score type")
    tld_desc = f", TLDs: {', '.join('.' + t for t in (tlds or []))}" if tlds else ", any TLD"
    if last_n_batches is None:
        header = "<b>" + RESULTS_HEADER_ALL.format(score_desc=score_desc, tld_desc=tld_desc, max_domains=max_domains)
    else:
        header = "<b>" + RESULTS_HEADER_LAST.format(n=last_n_batches, score_desc=score_desc, tld_desc=tld_desc, max_domains=max_domains)
    if not ranked:
        body = header + "\n\n" + NO_DOMAINS_FOUND
        send_telegram(bot_token, chat_id, body, reply_markup=reply_markup)
        return
    # Neat table: fixed-width columns (domain left, score right); escape domains for HTML
    escaped_domains = [_escape_html(d) for d, _ in ranked]
    max_domain_len = max(len(ed) for ed in escaped_domains)
    lines = [f"{ed:<{max_domain_len}}  {s:.3f}" for ed, (_, s) in zip(escaped_domains, ranked)]
    table = "\n".join(lines)
    body = header + "\n\n<pre>" + table + "</pre>"
    send_telegram(bot_token, chat_id, body, reply_markup=reply_markup)


def send_run_results_message(
    bot_token: str,
    chat_id: str,
    results_path: Path,
    run_id: str,
    *,
    max_domains: int = 50,
    registry_path: Path | None = None,
) -> None:
    """Fetch top domains for the given run and send a formatted table (domain + score). Domains with score not up to date are excluded if registry_path is set."""
    from results import get_run_domains_ranked

    ranked = get_run_domains_ranked(
        results_path, run_id, max_domains=max_domains, registry_path=registry_path
    )
    n = len(ranked)
    header = "<b>" + RESULTS_RUN_HEADER.format(run_id=_escape_html(run_id), n=n)
    if not ranked:
        body = header + "\n\n" + NO_DOMAINS_FOUND
        send_telegram(bot_token, chat_id, body)
        return
    escaped_domains = [_escape_html(d) for d, _ in ranked]
    max_domain_len = max(len(ed) for ed in escaped_domains)
    lines = [f"{ed:<{max_domain_len}}  {s:.3f}" for ed, (_, s) in zip(escaped_domains, ranked)]
    table = "\n".join(lines)
    body = header + "\n\n<pre>" + table + "</pre>"
    send_telegram(bot_token, chat_id, body)


def send_cost_message(
    bot_token: str, chat_id: str, cost_db_path: Path, *, reply_markup: dict | None = None
) -> None:
    """Format and send cost total + recent history to the chat."""
    from cost import show_cost_history, total_tracked

    total = total_tracked(cost_db_path)
    history = show_cost_history(cost_db_path, limit=10)
    lines = [f"<b>{TOTAL_TRACKED}</b>: ${total:.4f}", ""]
    if history:
        lines.append("<b>" + RECENT_BATCHES + ":</b>")
        for batch_id, batch_total in history:
            lines.append(BATCH_LINE.format(batch_id=batch_id, batch_total=batch_total))
    else:
        lines.append(NO_BATCHES_YET)
    send_telegram(bot_token, chat_id, "\n".join(lines), reply_markup=reply_markup)


def notify(
    bot_token: str,
    chat_id: str,
    available: list[str],
    taken_count: int,
    *,
    total_available: int | None = None,
    domain_scores: dict[str, float] | None = None,
    cost_this_batch: float | None = None,
    batch_num: int | None = None,
    total_batches: int | None = None,
    generated_count: int | None = None,
    duplicates_removed: int | None = None,
    time_to_complete_seconds: float | None = None,
    time_to_generate_seconds: float | None = None,
    new_available_added: int | None = None,
    total_available_in_db: int | None = None,
    reply_markup: dict | None = None,
) -> None:
    """Build and send the digest. available should be top N (e.g. top 20) by score."""
    body = build_message(
        available,
        taken_count,
        total_available=total_available,
        include_valuation=bool(domain_scores),
        domain_scores=domain_scores,
        cost_this_batch=cost_this_batch,
        batch_num=batch_num,
        total_batches=total_batches,
        generated_count=generated_count,
        duplicates_removed=duplicates_removed,
        time_to_complete_seconds=time_to_complete_seconds,
        time_to_generate_seconds=time_to_generate_seconds,
        new_available_added=new_available_added,
        total_available_in_db=total_available_in_db,
    )
    send_telegram(bot_token, chat_id, body, reply_markup=reply_markup)
