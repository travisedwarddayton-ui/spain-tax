"""Frontier — Redis-backed in-flight queue + per-host throttle + ETag cache + quarantine.

Durable record of "what's been crawled" lives in FalkorDB :Norm + :FetchEvent.
Redis is the hot queue: in-flight URLs (claim/release with TTL), per-host
sliding-window rate budgets, ETag cache, and quarantine flags.

ENV:
  FRONTIER_REDIS_URL  default redis://127.0.0.1:6380/0
"""

from __future__ import annotations
import asyncio
import os
import time
from typing import Optional
from urllib.parse import urlparse

import redis.asyncio as aioredis

REDIS_URL = os.environ.get("FRONTIER_REDIS_URL", "redis://127.0.0.1:6380/0")

CLAIM_TTL_SECONDS = 300                                # if a worker crashes, URL re-eligible after 5min
ETAG_CACHE_TTL_SECONDS = 7 * 24 * 3600                 # 1 week
QUARANTINE_THRESHOLD_ATTEMPTS = 5                       # after N failures, stop trying

_R: Optional[aioredis.Redis] = None


def _r() -> aioredis.Redis:
    global _R
    if _R is None:
        _R = aioredis.from_url(REDIS_URL, decode_responses=True)
    return _R


# ──────────────────────────────────────────────────────────────────────
# in-flight claim
# ──────────────────────────────────────────────────────────────────────
async def claim_url(channel_id: str, url: str) -> bool:
    """SETNX with TTL — returns True if this worker now owns the URL."""
    key = f"frontier:claim:{channel_id}:{url}"
    return bool(await _r().set(key, "1", nx=True, ex=CLAIM_TTL_SECONDS))


async def release_url(channel_id: str, url: str) -> None:
    key = f"frontier:claim:{channel_id}:{url}"
    await _r().delete(key)


async def heartbeat_claim(channel_id: str, url: str) -> None:
    """Long-running fetch — extend the claim TTL."""
    key = f"frontier:claim:{channel_id}:{url}"
    await _r().expire(key, CLAIM_TTL_SECONDS)


# ──────────────────────────────────────────────────────────────────────
# per-host token-bucket throttle
# ──────────────────────────────────────────────────────────────────────
async def per_host_throttle(host: str, rps_budget: float) -> None:
    """Block until rps_budget allows the next request for `host`.

    Lua script implements an atomic token bucket. Bucket capacity = rps_budget,
    refill rate = rps_budget tokens/sec.
    """
    if rps_budget <= 0:
        return
    key = f"frontier:rate:{host}"
    now_ms = int(time.monotonic() * 1000)
    capacity = max(1, int(rps_budget))
    refill_per_sec = rps_budget

    # Simple Python loop fallback; in production, a proper Lua script.
    # Cost: one Redis HMGET + HMSET per fetch.
    state = await _r().hmget(key, "tokens", "ts")
    tokens = float(state[0]) if state[0] else float(capacity)
    last_ts = int(state[1]) if state[1] else now_ms
    elapsed_s = max(0, (now_ms - last_ts) / 1000.0)
    tokens = min(capacity, tokens + elapsed_s * refill_per_sec)

    if tokens < 1.0:
        # need to wait for tokens
        wait_s = (1.0 - tokens) / refill_per_sec
        await asyncio.sleep(wait_s)
        tokens = 1.0

    tokens -= 1.0
    pipe = _r().pipeline()
    pipe.hset(key, mapping={"tokens": tokens, "ts": int(time.monotonic() * 1000)})
    pipe.expire(key, 3600)
    await pipe.execute()


# ──────────────────────────────────────────────────────────────────────
# ETag cache (mirrors FalkorDB :FetchEvent.response_etag for fast lookup)
# ──────────────────────────────────────────────────────────────────────
async def get_etag_cache(url: str) -> tuple[Optional[str], Optional[str]]:
    key = f"frontier:etag:{url}"
    res = await _r().hmget(key, "etag", "last_modified")
    return (res[0] or None, res[1] or None)


async def set_etag_cache(url: str, etag: str | None, last_modified: str | None) -> None:
    if not etag and not last_modified:
        return
    key = f"frontier:etag:{url}"
    pipe = _r().pipeline()
    pipe.hset(key, mapping={"etag": etag or "", "last_modified": last_modified or ""})
    pipe.expire(key, ETAG_CACHE_TTL_SECONDS)
    await pipe.execute()


# ──────────────────────────────────────────────────────────────────────
# quarantine
# ──────────────────────────────────────────────────────────────────────
async def increment_attempts(url: str) -> int:
    key = f"frontier:attempts:{url}"
    n = await _r().incr(key)
    await _r().expire(key, 7 * 24 * 3600)
    return int(n)


async def is_quarantined(url: str) -> bool:
    """True if the URL has been attempted N times without success."""
    key = f"frontier:attempts:{url}"
    n = await _r().get(key)
    return n is not None and int(n) >= QUARANTINE_THRESHOLD_ATTEMPTS


async def reset_attempts(url: str) -> None:
    """Call after a successful fetch."""
    key = f"frontier:attempts:{url}"
    await _r().delete(key)


async def should_attempt(url: str) -> bool:
    return not await is_quarantined(url)


# ──────────────────────────────────────────────────────────────────────
# enqueue (used by incremental refresh and channel discovery)
# ──────────────────────────────────────────────────────────────────────
async def enqueue_batch(channel_id: str, urls: list[str], priority: int = 0) -> int:
    """Push URLs onto a per-channel sorted set. Higher priority = lower score."""
    key = f"frontier:queue:{channel_id}"
    if not urls:
        return 0
    mapping = {u: -priority for u in urls}
    return int(await _r().zadd(key, mapping, nx=True))


async def pop_next(channel_id: str) -> Optional[str]:
    key = f"frontier:queue:{channel_id}"
    res = await _r().zpopmin(key, count=1)
    if not res:
        return None
    return res[0][0]


async def queue_depth(channel_id: str) -> int:
    key = f"frontier:queue:{channel_id}"
    return int(await _r().zcard(key))


# ──────────────────────────────────────────────────────────────────────
# graceful shutdown
# ──────────────────────────────────────────────────────────────────────
async def close():
    global _R
    if _R is not None:
        await _R.close()
        _R = None
