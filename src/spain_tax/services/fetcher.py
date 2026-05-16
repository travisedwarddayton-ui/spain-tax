"""HTTP fetcher — httpx pool with backoff, anti-bot detection, encoding sniffing.

The doc_graph's `fetch_raw` node delegates here. Returns a FetchResult that
the graph wraps into a :FetchEvent.

Concerns this module owns:
  - per-host connection pooling (limits.max_connections_per_host)
  - exponential backoff with jitter on 429/503 (Retry-After respected)
  - anti-bot pattern detection (cloudflare interstitial, captcha pages)
  - encoding sniffing (utf-8 → latin-1 → cp1252 fallback for old BOE)
  - content-type forking metadata (caller decides parser)
  - conditional GET via ETag / If-Modified-Since
  - robots.txt enforcement (per host, cached)
  - timeout policy (separate connect / read / write budgets)
"""

from __future__ import annotations
import asyncio
import random
import re
import time
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx


# ── module-level singletons ───────────────────────────────────────────
_CLIENTS: dict[str, httpx.AsyncClient] = {}        # one per host
_ROBOTS: dict[str, RobotFileParser] = {}            # cached per host
_ROBOTS_LOCK = asyncio.Lock()
_HOST_THROTTLES: dict[str, asyncio.Semaphore] = {}

DEFAULT_TIMEOUT = httpx.Timeout(connect=10.0, read=30.0, write=10.0, pool=5.0)
DEFAULT_HEADERS = {
    "User-Agent": "spain-tax-corpus/0.1 (research crawler; respects robots.txt)",
    "Accept": "text/html,application/xhtml+xml,application/xml,application/json,*/*;q=0.8",
    "Accept-Language": "es,en;q=0.7",
    "Accept-Encoding": "gzip, deflate, br",
}

# Anti-bot fingerprints — pages that are NOT the doc we asked for
ANTI_BOT_PATTERNS = [
    re.compile(r"cf-browser-verification|Just a moment\.\.\.|cf-error-details", re.I),
    re.compile(r"<title>\s*(Captcha|Verifica que eres humano|Access denied)", re.I),
    re.compile(r"Please enable JavaScript to continue", re.I),
    re.compile(r"Pardon Our Interruption|Distil Networks", re.I),
]


@dataclass
class FetchResult:
    url: str
    final_url: str                                  # after redirects
    status: Optional[int] = None
    body: bytes = b""
    content_type: str = ""
    response_ms: int = 0
    response_etag: str = ""
    response_last_modified: str = ""
    redirect_chain: list[str] = field(default_factory=list)

    # outcome flags
    ok: bool = False
    got_304: bool = False
    rate_limited: bool = False
    blocked_anti_bot: bool = False
    blocked_robots_txt: bool = False
    timed_out: bool = False
    network_error: bool = False
    error: str = ""


# ──────────────────────────────────────────────────────────────────────
# robots.txt enforcement
# ──────────────────────────────────────────────────────────────────────
async def _robots_for(host: str) -> RobotFileParser:
    async with _ROBOTS_LOCK:
        rp = _ROBOTS.get(host)
        if rp is not None:
            return rp
        rp = RobotFileParser()
        rp.set_url(f"https://{host}/robots.txt")
        try:
            client = await _client_for(host)
            r = await client.get(f"https://{host}/robots.txt", timeout=10.0)
            if r.status_code == 200:
                rp.parse(r.text.splitlines())
            else:
                # Permit by default if robots.txt is missing/unreadable
                rp.parse(["User-agent: *", "Allow: /"])
        except Exception:
            rp.parse(["User-agent: *", "Allow: /"])
        _ROBOTS[host] = rp
        return rp


async def can_fetch(url: str) -> bool:
    host = urlparse(url).hostname or ""
    if not host:
        return False
    rp = await _robots_for(host)
    return rp.can_fetch(DEFAULT_HEADERS["User-Agent"], url)


# ──────────────────────────────────────────────────────────────────────
# client pool — one AsyncClient per host
# ──────────────────────────────────────────────────────────────────────
async def _client_for(host: str) -> httpx.AsyncClient:
    c = _CLIENTS.get(host)
    if c is None:
        limits = httpx.Limits(max_connections=20, max_keepalive_connections=10)
        c = httpx.AsyncClient(
            http2=True,
            timeout=DEFAULT_TIMEOUT,
            headers=DEFAULT_HEADERS,
            limits=limits,
            follow_redirects=True,
        )
        _CLIENTS[host] = c
    return c


def host_throttle(host: str, max_concurrent: int = 8) -> asyncio.Semaphore:
    s = _HOST_THROTTLES.get(host)
    if s is None:
        s = asyncio.Semaphore(max_concurrent)
        _HOST_THROTTLES[host] = s
    return s


# ──────────────────────────────────────────────────────────────────────
# encoding sniff
# ──────────────────────────────────────────────────────────────────────
def _sniff_encoding(body: bytes, content_type: str) -> str:
    # 1. Content-Type charset
    m = re.search(r"charset=([\w\-]+)", content_type or "", re.I)
    if m:
        return m.group(1).lower()
    # 2. HTML meta tag (older BOE)
    head = body[:4096]
    m = re.search(rb'charset=["\']?([\w\-]+)', head, re.I)
    if m:
        return m.group(1).decode("ascii", errors="ignore").lower()
    # 3. XML prolog
    m = re.search(rb'<\?xml[^>]+encoding=["\']([\w\-]+)["\']', head, re.I)
    if m:
        return m.group(1).decode("ascii", errors="ignore").lower()
    # 4. byte-order heuristics (BOE pre-2010 was iso-8859-1)
    try:
        body.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError:
        return "iso-8859-1"


# ──────────────────────────────────────────────────────────────────────
# anti-bot
# ──────────────────────────────────────────────────────────────────────
def _is_anti_bot_page(body: bytes, content_type: str, status: int) -> bool:
    if status not in (200, 403, 503):
        return False
    if not content_type.startswith("text/"):
        return False
    text_head = body[:8192].decode("utf-8", errors="ignore")
    return any(p.search(text_head) for p in ANTI_BOT_PATTERNS)


# ──────────────────────────────────────────────────────────────────────
# the fetch
# ──────────────────────────────────────────────────────────────────────
async def fetch_via_httpx(
    url: str,
    *,
    if_none_match: str | None = None,
    if_modified_since: str | None = None,
    rps_budget: float = 5.0,
    max_attempts: int = 3,
    respect_robots: bool = True,
) -> FetchResult:
    """Polite fetch with retries, conditional GET, and outcome flags."""
    host = urlparse(url).hostname or ""
    result = FetchResult(url=url, final_url=url)

    # robots.txt check
    if respect_robots and not await can_fetch(url):
        result.blocked_robots_txt = True
        result.error = "robots.txt disallow"
        return result

    headers = dict(DEFAULT_HEADERS)
    if if_none_match:
        headers["If-None-Match"] = if_none_match
    if if_modified_since:
        headers["If-Modified-Since"] = if_modified_since

    sem = host_throttle(host)
    client = await _client_for(host)

    backoff_base = 1.0 / max(rps_budget, 0.1)

    for attempt in range(1, max_attempts + 1):
        async with sem:
            t0 = time.monotonic()
            try:
                r = await client.get(url, headers=headers)
            except httpx.TimeoutException:
                result.timed_out = True
                result.error = "timeout"
                if attempt < max_attempts:
                    await asyncio.sleep(backoff_base * (2 ** attempt) + random.random())
                    continue
                return result
            except httpx.HTTPError as e:
                result.network_error = True
                result.error = f"network: {e}"
                if attempt < max_attempts:
                    await asyncio.sleep(backoff_base * (2 ** attempt) + random.random())
                    continue
                return result

            result.response_ms = int((time.monotonic() - t0) * 1000)
            result.status = r.status_code
            result.final_url = str(r.url)
            result.redirect_chain = [str(h.url) for h in r.history]
            result.content_type = r.headers.get("content-type", "")
            result.response_etag = r.headers.get("etag", "")
            result.response_last_modified = r.headers.get("last-modified", "")

            # 304 — server says nothing changed
            if r.status_code == 304:
                result.got_304 = True
                result.ok = True       # not an error; caller can skip parse
                return result

            # 429 / 503 — back off and retry
            if r.status_code in (429, 503):
                result.rate_limited = True
                retry_after = r.headers.get("retry-after")
                wait = float(retry_after) if retry_after and retry_after.isdigit() else (
                    backoff_base * (2 ** attempt) + random.random() * 2.0
                )
                if attempt < max_attempts:
                    await asyncio.sleep(wait)
                    continue
                return result

            # other non-2xx
            if not (200 <= r.status_code < 300):
                result.error = f"http {r.status_code}"
                return result

            body = r.content
            if _is_anti_bot_page(body, result.content_type, r.status_code):
                result.blocked_anti_bot = True
                result.error = "anti-bot challenge detected"
                return result

            result.body = body
            result.ok = True
            return result

    return result


# ──────────────────────────────────────────────────────────────────────
# graceful shutdown
# ──────────────────────────────────────────────────────────────────────
async def close_all_clients():
    for c in _CLIENTS.values():
        await c.aclose()
    _CLIENTS.clear()
