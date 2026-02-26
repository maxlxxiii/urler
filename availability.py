"""Check domain availability: Cloudflare (when configured) or WHOIS fallback."""
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


class ProgressAborted(Exception):
    """Raised by progress_cb to abort check_domains and return partial results."""

# WHOIS: optional dependency; we handle missing gracefully for Cloudflare-only builds
try:
    import whois
    WHOIS_AVAILABLE = True
except ImportError:
    WHOIS_AVAILABLE = False


@dataclass
class AvailabilityResult:
    domain: str
    available: bool
    backend: str  # "whois" | "cloudflare"


def normalize_domain(raw: str) -> str:
    """Lowercase, strip whitespace and optional www."""
    s = raw.strip().lower()
    if s.startswith("www."):
        s = s[4:]
    return s


def dedupe_domains(domains: list[str]) -> list[str]:
    """Normalize and deduplicate preserving order."""
    seen: set[str] = set()
    out: list[str] = []
    for d in domains:
        n = normalize_domain(d)
        if not n or n in seen:
            continue
        # Basic sanity: at least one dot
        if "." in n and re.match(r"^[a-z0-9]([a-z0-9\-.]*[a-z0-9])?$", n):
            seen.add(n)
            out.append(n)
    return out


def _check_whois(domain: str) -> bool:
    """True if domain appears available (not registered)."""
    if not WHOIS_AVAILABLE:
        raise RuntimeError("python-whois is not installed; run: pip install python-whois")
    try:
        w = whois.whois(domain)
        # If we get a result with creation_date or name, it's registered
        if w.domain_name is None:
            return True
        # Sometimes domain_name is a list
        names = w.domain_name if isinstance(w.domain_name, list) else [w.domain_name]
        if not names or all(n is None for n in names):
            return True
        return False
    except Exception as e:
        msg = str(e).lower()
        # "No match" / "not found" typically means available
        if "no match" in msg or "not found" in msg:
            return True
        # Timeout, connection error, etc. -> treat as unavailable to be safe
        return False


def _check_cloudflare(domain: str, api_token: str, account_id: str) -> bool:
    """Check availability via Cloudflare Registrar API if an endpoint exists.
    As of implementation, Cloudflare's public API docs do not clearly expose a
    domain availability check; this is a placeholder that falls back to WHOIS
    when the endpoint is not available. Set CLOUDFLARE_API_TOKEN and
    CLOUDFLARE_ACCOUNT_ID to use when/if Cloudflare adds the endpoint.
    """
    # Cloudflare Registrar API: list/get domain is for domains you already own.
    # No documented "check availability" endpoint. So we do not call CF here;
    # caller should use WHOIS when Cloudflare is not actually available.
    raise NotImplementedError(
        "Cloudflare domain availability endpoint not in public API; use WHOIS backend."
    )


def check_availability(
    domain: str,
    *,
    use_cloudflare: bool = False,
    cloudflare_token: str = "",
    cloudflare_account_id: str = "",
    cache_path: Path | None = None,
    cache_ttl_days: float = 0,
) -> AvailabilityResult:
    """Check one domain. Prefer Cloudflare when use_cloudflare and credentials set.
    If cache_path and cache_ttl_days > 0, use store for cache lookup/write.
    """
    domain = normalize_domain(domain)
    if cache_path and cache_ttl_days > 0:
        from store import get_cached_availability, set_cached_availability
        cached = get_cached_availability(cache_path, domain, cache_ttl_days)
        if cached is not None:
            return AvailabilityResult(domain=domain, available=cached, backend="cache")
    if use_cloudflare and cloudflare_token and cloudflare_account_id:
        try:
            avail = _check_cloudflare(domain, cloudflare_token, cloudflare_account_id)
            return AvailabilityResult(domain=domain, available=avail, backend="cloudflare")
        except NotImplementedError:
            pass
    avail = _check_whois(domain)
    if cache_path and cache_ttl_days > 0:
        set_cached_availability(cache_path, domain, avail)
    return AvailabilityResult(domain=domain, available=avail, backend="whois")


def check_domains(
    domains: list[str],
    progress_cb: Callable[[str, bool, str], None] | None = None,
    *,
    use_cloudflare: bool = False,
    cloudflare_token: str = "",
    cloudflare_account_id: str = "",
    cache_path: Path | None = None,
    cache_ttl_days: float = 0,
) -> list[AvailabilityResult]:
    """Check multiple domains (normalized and deduplicated). Optionally report progress."""
    normalized = dedupe_domains(domains)
    results: list[AvailabilityResult] = []
    for d in normalized:
        r = check_availability(
            d,
            use_cloudflare=use_cloudflare,
            cloudflare_token=cloudflare_token,
            cloudflare_account_id=cloudflare_account_id,
            cache_path=cache_path,
            cache_ttl_days=cache_ttl_days,
        )
        results.append(r)
        if progress_cb:
            try:
                progress_cb(r.domain, r.available, r.backend)
            except ProgressAborted:
                return results
    return results
