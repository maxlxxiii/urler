"""MiniMax-based domain valuation: score domains in one API call. Always uses M2.5."""
import re
from typing import Any

import requests

from generate import CHAT_URL, Usage

SCORING_MODEL = "MiniMax-M2.5"

VALUATION_SYSTEM_PROMPT = """You are a domain valuation expert. You will be given a list of available domain names. Score each domain 0-100 for resale value and end-user appeal, using your own judgment.
Use the scale: a single-character .com (e.g. a.com) is 100; a long random string (e.g. j.lm.kjillj54345846.com) is 0. Score everything else between 0 and 100 accordingly.
Reply with exactly one line per domain in the form: domain.com 72.00 (domain followed by space and numeric score to 2 decimal places). No other text."""


def _parse_scores_from_content(content: str, valid_domains: set[str]) -> dict[str, float]:
    """Parse 'domain.com 72' or 'domain.com: 72' lines; only accept domains in valid_domains."""
    valid = {d.strip().lower() for d in valid_domains if d}
    result: dict[str, float] = {}
    # Match domain (non-whitespace) then optional colon, then whitespace, then number
    pattern = re.compile(r"^(\S+)\s*:\s*(\d+(?:\.\d+)?)\s*$|^(\S+)\s+(\d+(?:\.\d+)?)\s*$")
    for line in content.strip().splitlines():
        line = line.strip()
        if not line:
            continue
        m = pattern.match(line)
        if m:
            if m.group(1) is not None:
                domain, score_str = m.group(1).strip().lower(), m.group(2)
            else:
                domain, score_str = m.group(3).strip().lower(), m.group(4)
            if domain in valid:
                try:
                    score = float(score_str)
                    result[domain] = round(max(0.0, min(100.0, score)), 2)
                except ValueError:
                    pass
    return result


def score_domains_minimax(api_key: str, domains: list[str]) -> tuple[dict[str, float], Usage | None]:
    """Score available domains via one MiniMax request. Returns (domain -> score, usage or None on failure)."""
    if not domains:
        return ({}, None)
    valid_set = {d.strip().lower() for d in domains if d}
    user_content = "Score these domains, one per line:\n" + "\n".join(sorted(valid_set))

    payload: dict[str, Any] = {
        "model": SCORING_MODEL,
        "messages": [
            {"role": "system", "content": VALUATION_SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ],
        "temperature": 0.3,
        "max_completion_tokens": 1024,
    }
    try:
        resp = requests.post(
            CHAT_URL,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=60,
        )
        resp.raise_for_status()
        data = resp.json()
    except (requests.RequestException, ValueError) as _:
        return ({}, None)

    base_resp = data.get("base_resp", {})
    if base_resp.get("status_code", 0) != 0:
        return ({}, None)

    choices = data.get("choices") or []
    if not choices:
        return ({}, None)

    content = (choices[0].get("message") or {}).get("content") or ""
    scores = _parse_scores_from_content(content, valid_set)

    usage_data = data.get("usage") or {}
    usage = Usage(
        prompt_tokens=usage_data.get("prompt_tokens", 0),
        completion_tokens=usage_data.get("completion_tokens", 0),
        total_tokens=usage_data.get("total_tokens", 0),
    ) if usage_data else None

    return (scores, usage)
