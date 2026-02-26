"""Generate domain ideas using MiniMax API."""
import re
import time
from dataclasses import dataclass
from typing import Any

import requests

MINIMAX_BASE = "https://api.minimax.io"
CHAT_URL = f"{MINIMAX_BASE}/v1/text/chatcompletion_v2"
MODEL = "MiniMax-M2.5"
MODEL_M2_HER = "M2-her"

MIN_DOMAINS = 5
MAX_DOMAINS = 100
# When cap_output is False, we ask the model for this many (prompt only); we then take all parsed output.
PROMPT_COUNT_UNCAPPED = 500

# Spectrum 1-5: 1 = most niche (favor available), 5 = most obvious (likely taken).
_SYSTEM_BODIES = {
    1: """You are a domain name expert. Your task is to suggest domain names that are likely to still be available.

Strongly favor less obvious ideas: creative word combinations, niche topics, compound or invented words, specific rather than generic. Prioritize names that are more likely unregistered. Avoid common one-word or ultra-short .com names. Still aim for brandable and memorable.""",
    2: """You are a domain name expert. Your task is to suggest domain names that are valuable and brandable, leaning toward names that might still be available.

Favor creative combinations, niche angles, and compound or invented words. Prefer slightly less obvious choices over the most obvious one-word names. Still aim for brandable and valuable.""",
    3: """You are a domain name expert. Your task is to suggest domain names that are valuable and brandable but slightly less obvious, so that many might still be available.

Favor ideas that are more likely to still be available: creative word combinations, niche topics, compound or invented words, specific rather than generic. Still aim for brandable and valuable. Avoid the most obvious one-word or ultra-short names that are almost certainly already registered.""",
    4: """You are a domain name expert. Your task is to suggest domain names that are high-value and brandable, with a slight lean toward more obvious, desirable names.

Include a mix of creative combinations and stronger, more obvious keywords. Favor short, memorable, and keyword-rich names that might be taken but are highly valuable.""",
    5: """You are a domain name expert. Your task is to suggest the most valuable, brandable domain names—short, keyword-rich, and likely to attract interest.

Prioritize high-value: short, brandable, or keyword-rich for resale. Topic-based, memorable, or trend-oriented. These names are often already registered but are the best ideas.""",
}

_USER_FRAGMENTS = {
    1: "Suggest exactly {prompt_count} domain names that are creative and niche so many might still be available.",
    2: "Suggest exactly {prompt_count} domain names that are valuable but lean toward less obvious, so many might still be available.",
    3: "Suggest exactly {prompt_count} domain names that are valuable and brandable but less obvious, so that many might still be available.",
    4: "Suggest exactly {prompt_count} domain names that are valuable and brandable, with a mix of niche and more obvious ideas.",
    5: "Suggest exactly {prompt_count} domain names that might be valuable or get organic traffic—short, brandable, keyword-rich.",
}


def _system_prompt(tlds: list[str], spectrum: int) -> str:
    spectrum = max(1, min(5, spectrum))
    tld_list = ", ".join(f".{t}" for t in tlds)
    body = _SYSTEM_BODIES.get(spectrum, _SYSTEM_BODIES[3])
    return f"""{body}

Output ONLY a plain list of domain names. One domain per line. Use only lowercase letters, numbers, and hyphens. Every domain MUST end with one of: {tld_list}. Do not include any explanation, numbering, or other text—just the domains.
Example format:
example-name.com
coolbrand.com
keyword-tool.com
"""


@dataclass
class Usage:
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


@dataclass
class GenerateResult:
    domains: list[str]
    usage: Usage | None


def _parse_domains_from_content(
    content: str,
    *,
    exclude_hyphens: bool = False,
    allowed_tlds: list[str] | None = None,
) -> list[str]:
    """Extract domain names from model output (one per line). Only domains ending with an allowed TLD are kept.
    If exclude_hyphens is True, domains containing '-' are dropped.
    allowed_tlds: e.g. ['com', 'ai']; default ['com'].
    """
    tlds_normalized = [t.strip().lower().lstrip(".") for t in (allowed_tlds or ["com"]) if t]
    if not tlds_normalized:
        tlds_normalized = ["com"]
    domains: list[str] = []
    domain_re = re.compile(
        r"^[a-z0-9]([a-z0-9\-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9\-]*[a-z0-9])?)+$"
    )

    def parse_candidate(s: str) -> None:
        s = s.strip().lower()
        if not s:
            return
        if domain_re.match(s) and any(
            s.endswith("." + t) for t in tlds_normalized
        ) and (not exclude_hyphens or "-" not in s):
            domains.append(s)

    for line in content.strip().splitlines():
        line = line.strip()
        line = re.sub(r"^[\d\.\)\-\*\s]+", "", line).strip()
        if not line:
            continue
        n_before = len(domains)
        parse_candidate(line)
        # If whole line didn't match, try splitting (e.g. model output one long line)
        if len(domains) == n_before:
            for part in re.split(r"[\s,;]+", line):
                parse_candidate(part)
    return domains


def generate_domains(
    api_key: str,
    *,
    keywords: str | None = None,
    count: int = 30,
    no_hyphens: bool = False,
    cap_output: bool = True,
    tlds: list[str] | None = None,
    generation_spectrum: int = 3,
    model: str | None = None,
) -> GenerateResult:
    """Call MiniMax to generate domain ideas. Returns domains and token usage.
    count is clamped to MIN_DOMAINS..MAX_DOMAINS (used for prompt and, if cap_output, for slicing).
    If cap_output is False, the prompt asks for PROMPT_COUNT_UNCAPPED and all parsed domains are returned.
    If no_hyphens is True, only domains without hyphens are requested and kept.
    tlds: list of TLDs without dot (e.g. ['com', 'ai']); default ['com'].
    generation_spectrum: 1-5 (1=most niche, 5=most obvious). Clamped to 1-5.
    """
    spectrum = max(1, min(5, generation_spectrum))
    tld_list = [t.strip().lower().lstrip(".") for t in (tlds or ["com"]) if t]
    if not tld_list:
        tld_list = ["com"]
    prompt_count = PROMPT_COUNT_UNCAPPED if not cap_output else max(MIN_DOMAINS, min(MAX_DOMAINS, count))
    tld_str = ", ".join("." + t for t in tld_list)
    user_frag = _USER_FRAGMENTS.get(spectrum, _USER_FRAGMENTS[3]).format(prompt_count=prompt_count)
    user_content = f"{user_frag} Every suggestion must end with one of: {tld_str}."
    if no_hyphens:
        user_content += " Do not use hyphens in any domain—use only lowercase letters and numbers (e.g. coolbrand.com, not cool-brand.com)."
    if keywords:
        user_content += f" Focus on or include ideas related to: {keywords}"

    system_prompt = _system_prompt(tld_list, spectrum)
    if no_hyphens:
        system_prompt = (
            system_prompt.replace(
                "Use only lowercase letters, numbers, and hyphens.",
                "Use only lowercase letters and numbers—no hyphens.",
            )
            .replace("example-name.com", "examplename.com")
            .replace("keyword-tool.com", "keywordtool.com")
        )

    payload: dict[str, Any] = {
        "model": model or MODEL,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
        "temperature": 0.8,
        "max_completion_tokens": 2048,
    }

    read_timeout_sec = 120
    max_attempts = 3
    retry_backoff_sec = 5
    resp = None
    for attempt in range(1, max_attempts + 1):
        try:
            resp = requests.post(
                CHAT_URL,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=read_timeout_sec,
            )
            break
        except requests.exceptions.ReadTimeout:
            if attempt < max_attempts:
                time.sleep(retry_backoff_sec)
            else:
                raise
    assert resp is not None
    resp.raise_for_status()
    data = resp.json()

    # Error from API (e.g. status_code in base_resp)
    base_resp = data.get("base_resp", {})
    if base_resp.get("status_code", 0) != 0:
        raise RuntimeError(
            f"MiniMax API error: {base_resp.get('status_msg', 'Unknown')} (code {base_resp.get('status_code')})"
        )

    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("MiniMax API returned no choices")

    content = (choices[0].get("message") or {}).get("content") or ""
    domains = _parse_domains_from_content(
        content, exclude_hyphens=no_hyphens, allowed_tlds=tld_list
    )
    if cap_output:
        domains = domains[:count]

    usage_data = data.get("usage") or {}
    usage = Usage(
        prompt_tokens=usage_data.get("prompt_tokens", 0),
        completion_tokens=usage_data.get("completion_tokens", 0),
        total_tokens=usage_data.get("total_tokens", 0),
    ) if usage_data else None

    return GenerateResult(domains=domains, usage=usage)
