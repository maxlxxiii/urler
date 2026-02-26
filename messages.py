"""Centralized user-facing strings for Telegram and CLI. Use with config.APP_NAME, config.LOOP_MAX_* for parameterized text."""


def welcome(app_name: str) -> str:
    return (
        f"Welcome to <b>{app_name}</b>. I generate domain name ideas, check availability, "
        "and send you the best available ones with scores and WHOIS links. "
        "Use the menu below to run a search, view results, see cost, or stop an active run."
    )


def up_at(app_name: str, ts: str) -> str:
    return f"🟢 {app_name} is up at {ts}"


def down_at(app_name: str, ts: str) -> str:
    return f"🔴 {app_name} went down at {ts}"


# Run status
RUN_STARTED = "Run started."
RUN_COMPLETED = "Run completed."
RUN_COMPLETED_STOPPED = "Run completed. Stopped by user."


def run_completed_batches(n: int) -> str:
    return f"Run completed. Reached {n} batch(es)."


def run_completed_spend_limit(amount: float) -> str:
    return f"Run completed. Reached ${amount:.0f} spend limit."


def run_completed_hours_limit(hours: int) -> str:
    return f"Run completed. {hours}h limit reached."


def run_completed_cost_limit(amount: float) -> str:
    return f"Run completed. ${amount:.2f} cost limit reached."


# Menu / prompts
USE_MENU_BELOW = "Use the menu below."
USE_START_OR_MENU = "Use /start or the menu below."

# No run
NO_RUN_IN_PROGRESS = "No run in progress."

# Session / cancel
SESSION_EXPIRED = "Session expired."
CANCELLED = "Cancelled."

# Run options flow
KEYWORDS_PROMPT = "Keywords? (e.g. tech, finance). Type and send, or tap Skip."
NO_HYPHENS_PROMPT = "Only domains without hyphens (e.g. coolbrand.com)?"
TLDS_PROMPT = "TLDs?"
GENERATION_MODEL_PROMPT = "Generation model? (required to start run)"
GENERATION_STYLE_PROMPT = "Generation style (1 = niche, 5 = obvious)?"
HOW_MANY_DOMAINS_PER_BATCH = "How many domains to generate per batch?"
EXIT_CRITERIA_PROMPT = "End after a number of batches, set a spending limit, or run until you stop it?"
WHEN_SHOULD_RUN_STOP = "When should the run stop?"
HOW_MANY_BATCHES = "How many batches?"
MAX_SPEND_PROMPT = "Max spend ($)?"
ENTER_POSITIVE_NUMBER = "Enter a positive number (e.g. 5 for $5)."
ENTER_NUMBER = "Enter a number (e.g. 5 for $5)."
START_RUN_CONFIRM = "Start run?"
MUST_CHOOSE_MODEL = "You must choose a generation model to start the run."

# Results flow
NO_PREVIOUS_RUN = "No previous run found. Use Run to start with options."
FILTER_BY_TLD = "Filter by TLD?"
HOW_MANY_TO_SHOW = "How many to show?"

# Re-score flow
RESCORE_INTRO = "Re-score domains that aren't up to date."
ALL_MARKED_RESCORE = "All domains marked for re-score."
RESCORE_IN_PROGRESS = "Re-score already in progress. Tap Stop to cancel."
NO_DOMAINS_TO_RESCORE = "No domains to re-score (all are up to date)."


def rescore_progress(scored: int, total: int) -> str:
    return f"Re-scored {scored}/{total} so far…"


def rescore_running(total: int, batch_size: int) -> str:
    return f"Re-scoring {total} domains in batches of {batch_size}. This may take a while — I'll update you every few batches. Tap Stop to cancel."


def rescore_stopped(n: int) -> str:
    return f"Re-score stopped. Scored {n} domains this session."


def rescore_complete(n: int) -> str:
    return f"Re-score complete. Scored {n} domains."


# Confirm summary labels (for build_run_options_confirm_summary)
SUMMARY_EXIT_UNTIL_STOPPED = "Until stopped"
SUMMARY_SPEC_NICHE = "1 (most niche)"
SUMMARY_SPEC_2 = "2 (niche)"
SUMMARY_SPEC_BALANCED = "3 (balanced)"
SUMMARY_SPEC_4 = "4 (obvious)"
SUMMARY_SPEC_OBVIOUS = "5 (most obvious)"

# --- telegram_notify.py: digest / batch message building ---
DOMAIN_CHECK_COMPLETE = "Domain check complete"
BATCH_HEADER = "Batch {batch_num}/{total_batches}"
BATCH_HEADER_SINGLE = "Batch {batch_num}"
GENERATED_LINE = "Generated: {count}"
DUPLICATES_REMOVED = "Duplicates removed: {count}"
AVAILABLE_TAKEN_LINE = "Available: {avail} | Taken: {taken}"
DATABASE_LINE = "Database: +{new} new available this batch | {total} total available"
TIME_LINE = "Time: {parts}"
TOP_AVAILABLE_HEADER = "Top available domains (up to 20):"
NO_AVAILABLE_THIS_BATCH = "No available domains this batch."
BATCH_COST = "Batch cost"

# Results / cost
RESULTS_HEADER_ALL = "Results — all time, {score_desc}{tld_desc}, top {max_domains}:"
RESULTS_HEADER_LAST = "Results — last {n} batch(es), {score_desc}{tld_desc}, top {max_domains}:"
NO_DOMAINS_FOUND = "No domains found."
RESULTS_RUN_HEADER = "Results — run {run_id}, top {n}:"
TOTAL_TRACKED = "Total tracked"
RECENT_BATCHES = "Recent batches"
NO_BATCHES_YET = "No batches yet."
BATCH_LINE = "  batch {batch_id}: ${batch_total:.4f}"

# CLI
ERROR_TELEGRAM_REQUIRED = "Error: TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID required for listen."
ERROR_MINIMAX_NOT_SET = "Error: MINIMAX_API_KEY not set. Copy .env.example to .env and set your key."
LISTENING_TELEGRAM = "Listening for Telegram. Use /start in the bot. Ctrl+C to exit."
NO_PREVIOUS_RUN_CLI = "No previous run found."
RESCORE_ALL_MARKED = "All domains marked for re-score (up-to-date flags cleared)."
RESCORE_NO_DOMAINS_CLI = "No domains to re-score (all are up to date)."


def rescore_start_cli(total: int, batch_size: int) -> str:
    return f"Re-scoring {total} domains (batches of {batch_size}). This may take a while. Ctrl+C to stop."


RESCORE_PROGRESS_CLI = "  Scored {scored}/{total} so far…"
RESCORE_STOPPED_CLI = "Re-score stopped. Scored {n} domains this session."
RESCORE_COMPLETE_CLI = "Re-score complete. Scored {n} domains."
LOOP_MODE_CLI = "Never-ending mode: send /stop in Telegram to stop, or {hours}h / ${cost} limit (kill switches)."
STOP_RECEIVED = "/stop received. Exiting."
