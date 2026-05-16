"""Async Playwright browser-context pool.

One shared Chromium instance, N parallel BrowserContexts (each with its
own cookie jar). Workers `acquire()` a context, drive it, `release()`
when done. Contexts are reused — startup cost (~2 s per context) is
paid once at boot.

Used by:
  - engineering/graphs/playwright_crawler_agent.py
  - services/playwright_drivers.py
"""

from __future__ import annotations
import asyncio
from contextlib import asynccontextmanager
from typing import Optional


_BROWSER = None
_PLAYWRIGHT = None
_POOL: Optional[asyncio.Queue] = None
_POOL_SIZE = 0
_INIT_LOCK = asyncio.Lock()


async def init_pool(size: int = 16, headless: bool = True) -> None:
    """Idempotent. First call boots Chromium + N contexts; subsequent are no-ops."""
    global _BROWSER, _PLAYWRIGHT, _POOL, _POOL_SIZE
    async with _INIT_LOCK:
        if _POOL is not None:
            return
        from playwright.async_api import async_playwright
        _PLAYWRIGHT = await async_playwright().start()
        _BROWSER = await _PLAYWRIGHT.chromium.launch(
            headless=headless,
            args=["--disable-blink-features=AutomationControlled",
                  "--disable-dev-shm-usage", "--no-sandbox"],
        )
        _POOL = asyncio.Queue(maxsize=size)
        _POOL_SIZE = size
        for _ in range(size):
            ctx = await _BROWSER.new_context(
                user_agent=("Mozilla/5.0 (X11; Linux x86_64) "
                              "AppleWebKit/537.36 (KHTML, like Gecko) "
                              "Chrome/127.0.0.0 Safari/537.36"),
                viewport={"width": 1280, "height": 800},
                locale="es-ES",
            )
            # Block heavy resources we don't need — images/fonts/css speed up scrape
            await ctx.route("**/*.{png,jpg,jpeg,gif,svg,woff,woff2,ttf}",
                              lambda route: route.abort())
            await _POOL.put(ctx)


@asynccontextmanager
async def acquire():
    """async with browser_pool.acquire() as ctx: ..."""
    if _POOL is None:
        raise RuntimeError("call init_pool() first")
    ctx = await _POOL.get()
    try:
        yield ctx
    finally:
        await _POOL.put(ctx)


async def shutdown() -> None:
    global _BROWSER, _PLAYWRIGHT, _POOL
    if _BROWSER:
        await _BROWSER.close()
    if _PLAYWRIGHT:
        await _PLAYWRIGHT.stop()
    _BROWSER = None
    _PLAYWRIGHT = None
    _POOL = None


def pool_size() -> int:
    return _POOL_SIZE
