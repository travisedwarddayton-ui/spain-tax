"""OpenClaw Playwright crawler — dedicated agent for JS-rendered sources.

Sources covered: DGT petete, TEAC DYCTEA, CENDOJ (TS/AN/TSJ), TC,
AEAT INFORMA, and Hacienda Foral consultas (Bizkaia/Navarra/Álava/
Gipuzkoa). These all have ASP.NET WebForms or React/JS search portals
that the plain HTTP crawler can't drive.

Architecture (mirrors pdf_crawler_agent shape):

    ┌─────────────────────────────────────────────────────────────┐
    │ Browser pool: N shared Chromium BrowserContexts             │
    └─────────────────────────────────────────────────────────────┘
              │                              │
              ▼                              ▼
    drive_dgt (year sweep)         drive_teac (year sweep)
    drive_cendoj_ts/an/tsj         drive_aeat_informa (topic sweep)
    drive_tc                       drive_hf_bizkaia/navarra/alava/gipuzkoa
              │                              │
              │  (each driver async-yields detail URL dicts)
              └──────────────┬───────────────┘
                             ▼
                       detail_url_queue (asyncio.Queue)
                             │
                             ▼
           N httpx detail fetchers (parallel)
                  │
                  ├─→ fetch HTML/PDF (no JS needed once URL known)
                  ├─→ parse via channel-specific extractor
                  ├─→ embed via local Qwen3 (semaphore-serialized)
                  └─→ persist :Norm or :PdfDoc via existing wrappers

Termination:
  - all drivers exhausted AND all detail workers idle AND queue empty
  - OR run_budget_minutes wall-clock kill switch
  - per-source error budget exceeded (don't kill the rest)
"""

from __future__ import annotations
import asyncio
import hashlib
import re
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional, Awaitable, Callable
from urllib.parse import urlparse

import httpx


@dataclass
class PlaywrightCrawlerConfig:
    # Source selection
    sources: list[str]                              # e.g. ['dgt','teac','aeat_informa']
    # Browser pool
    browser_pool_size: int = 16
    headless: bool = True
    # Detail fetchers (httpx)
    detail_fetcher_workers: int = 32
    detail_timeout_s: float = 60.0
    # Indexer
    index_to_graph: bool = True
    max_concurrent_indexers: int = 8
    # Year window (forwarded to drivers)
    year_start: int = 2018
    year_end: Optional[int] = None
    # Budget
    run_budget_minutes: int = 240
    max_docs_per_source: int = 0                    # 0 = unlimited
    # GCS (for any PDF detail blobs)
    gcs_bucket: str = "spain-tax-corpus-eu"
    gcs_prefix_raw: str = "raw/sha256"


@dataclass
class PlaywrightStats:
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    urls_discovered: int = 0
    details_fetched: int = 0
    details_failed: int = 0
    norms_persisted: int = 0
    pdfs_persisted: int = 0
    captcha_hits: int = 0
    bytes_downloaded: int = 0
    indexers_active: int = 0
    detail_workers_active: int = 0
    by_source_discovered: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    by_source_persisted: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    errors: list[dict] = field(default_factory=list)

    def elapsed_s(self) -> float:
        return (datetime.now(timezone.utc) - self.started_at).total_seconds()


# ── Driver wrapper — runs one source's driver, pushes URLs onto queue ─
async def _run_driver(
    source: str,
    driver_fn: Callable,
    detail_q: asyncio.Queue,
    stats: PlaywrightStats,
    cfg: PlaywrightCrawlerConfig,
) -> None:
    """One driver per source. Runs the async-generator driver to exhaustion."""
    print(f"[playwright] driver {source}: starting", flush=True)
    n = 0
    try:
        # Drivers may take year_start/year_end or take no args
        try:
            agen = driver_fn(year_start=cfg.year_start, year_end=cfg.year_end)
        except TypeError:
            agen = driver_fn()
        async for record in agen:
            if record.get("captcha"):
                stats.captcha_hits += 1
                continue
            url = record.get("url")
            if not url:
                continue
            await detail_q.put({**record, "source": source})
            stats.urls_discovered += 1
            stats.by_source_discovered[source] += 1
            n += 1
            if cfg.max_docs_per_source and n >= cfg.max_docs_per_source:
                break
    except Exception as e:
        msg = f"{type(e).__name__}: {str(e)[:200]}"
        stats.errors.append({"source": source, "stage": "driver", "error": msg})
        print(f"[playwright] driver {source}: EXCEPTION {msg}", flush=True)
    finally:
        print(f"[playwright] driver {source}: done, {n} URLs discovered", flush=True)


# ── Detail fetcher worker (httpx) ─────────────────────────────────────
async def _detail_fetcher(
    cfg: PlaywrightCrawlerConfig,
    detail_q: asyncio.Queue,
    index_q: Optional[asyncio.Queue],
    client: httpx.AsyncClient,
    stats: PlaywrightStats,
    fetcher_done: asyncio.Event,
    seen_urls: set[str],
    seen_lock: asyncio.Lock,
) -> None:
    while True:
        try:
            item = await asyncio.wait_for(detail_q.get(), timeout=3.0)
        except asyncio.TimeoutError:
            if fetcher_done.is_set():
                return
            continue

        url = item["url"]
        stats.detail_workers_active += 1
        try:
            async with seen_lock:
                if url in seen_urls:
                    continue
                seen_urls.add(url)

            try:
                resp = await client.get(url, timeout=cfg.detail_timeout_s,
                                          follow_redirects=True)
            except Exception as e:
                stats.details_failed += 1
                stats.errors.append({"source": item.get("source"), "stage": "fetch",
                                      "url": url[:100],
                                      "error": f"{type(e).__name__}: {str(e)[:100]}"})
                continue

            if resp.status_code >= 400:
                stats.details_failed += 1
                continue

            body = resp.content
            stats.details_fetched += 1
            stats.bytes_downloaded += len(body)

            ct = resp.headers.get("content-type", "").lower()
            is_pdf = "pdf" in ct or url.lower().split("?")[0].endswith(".pdf")

            if index_q is not None:
                await index_q.put({
                    "is_pdf": is_pdf,
                    "url": url,
                    "body": body,
                    "source": item.get("source"),
                    "canonical_id": item.get("canonical_id"),
                    "year": item.get("year"),
                    "topic": item.get("topic"),
                })
        finally:
            stats.detail_workers_active -= 1
            detail_q.task_done()


# ── Indexer worker — persist :Norm or :PdfDoc ─────────────────────────
async def _indexer(
    cfg: PlaywrightCrawlerConfig,
    index_q: asyncio.Queue,
    stats: PlaywrightStats,
    index_done: asyncio.Event,
    indexed_categories,
) -> None:
    from spain_tax.services.pdf_indexer import index_pdf_to_graph
    from spain_tax.services.embeddings import persist_norm_embedding
    from spain_tax.services.falkor import query_corpus

    while True:
        try:
            item = await asyncio.wait_for(index_q.get(), timeout=3.0)
        except asyncio.TimeoutError:
            if index_done.is_set():
                return
            continue

        stats.indexers_active += 1
        try:
            body = item["body"]
            src = item.get("source", "?")

            if item.get("is_pdf"):
                # Magic-byte sanity
                if not body.startswith(b"%PDF"):
                    continue
                sha = hashlib.sha256(body).hexdigest()
                # Upload to GCS (idempotent — pdf_indexer doesn't upload, only indexes)
                try:
                    from google.cloud import storage
                    bucket = storage.Client().bucket(cfg.gcs_bucket)
                    blob = bucket.blob(f"{cfg.gcs_prefix_raw}/{sha}.pdf")
                    existed = await asyncio.to_thread(blob.exists)
                    if not existed:
                        await asyncio.to_thread(blob.upload_from_string, body,
                                                  content_type="application/pdf")
                    gs_uri = f"gs://{cfg.gcs_bucket}/{cfg.gcs_prefix_raw}/{sha}.pdf"
                    result = await index_pdf_to_graph(
                        sha256=sha, body=body, gs_uri=gs_uri,
                        source_url=item["url"],
                        filename=item["url"].rsplit("/", 1)[-1].split("?", 1)[0] or f"{sha[:12]}.pdf",
                        tier=2, source_label=src,
                        verdict={"decision": "TAX", "score": 0.7,
                                  "method": "playwright_driver",
                                  "matched_terms": [src]},
                        indexed_categories=indexed_categories,
                    )
                    if result.decision == "indexed":
                        stats.pdfs_persisted += 1
                        stats.by_source_persisted[src] += 1
                except Exception as e:
                    stats.errors.append({"source": src, "stage": "pdf_persist",
                                          "error": f"{type(e).__name__}: {str(e)[:100]}"})
            else:
                # HTML — extract visible text, persist as :Norm
                text = _extract_text_from_html(body)
                if len(text.strip()) < 200:
                    continue
                cid = item.get("canonical_id") or f"PW.{abs(hash(item['url'])) % 10**10}"
                title = _extract_title_from_html(body) or cid

                # MERGE :Norm node with body + provenance
                try:
                    await query_corpus(
                        """MERGE (n:Norm {canonical_id: $cid})
                           SET n += $props
                           SET n:`Consulta`
                           RETURN n.canonical_id AS id""",
                        {"cid": cid, "props": {
                            "canonical_id": cid,
                            "title": title[:500],
                            "body_md": text[:200_000],
                            "body_chars": len(text),
                            "source_url": item["url"],
                            "actor_organism": src,
                            "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        }},
                    )
                    # Embed via the truth-preserving wrapper (writes vecf32)
                    await persist_norm_embedding(
                        canonical_id=cid, body_md=text,
                        has_law=True, has_acc=False,
                    )
                    stats.norms_persisted += 1
                    stats.by_source_persisted[src] += 1
                except Exception as e:
                    stats.errors.append({"source": src, "stage": "norm_persist",
                                          "error": f"{type(e).__name__}: {str(e)[:100]}"})
        finally:
            stats.indexers_active -= 1
            index_q.task_done()


def _extract_text_from_html(html_bytes: bytes) -> str:
    """Cheap visible-text extraction. Strip script/style + tags."""
    try:
        from selectolax.parser import HTMLParser
        tree = HTMLParser(html_bytes)
        for tag in tree.css("script, style, nav, header, footer"):
            tag.decompose()
        body = tree.body
        return body.text(strip=True, separator=" ") if body else ""
    except Exception:
        # Fallback: regex strip
        s = html_bytes.decode("utf-8", errors="ignore")
        s = re.sub(r"<(script|style)\b.*?</\1>", "", s, flags=re.S | re.I)
        s = re.sub(r"<[^>]+>", " ", s)
        return re.sub(r"\s+", " ", s).strip()


def _extract_title_from_html(html_bytes: bytes) -> str:
    try:
        from selectolax.parser import HTMLParser
        tree = HTMLParser(html_bytes)
        h1 = tree.css_first("h1")
        if h1:
            return h1.text(strip=True)
        t = tree.css_first("title")
        if t:
            return t.text(strip=True)
    except Exception:
        pass
    return ""


# ── Throughput monitor ─────────────────────────────────────────────────
async def _monitor(stats: PlaywrightStats, stop_event: asyncio.Event,
                    detail_q: asyncio.Queue, index_q: asyncio.Queue) -> None:
    last_bytes = 0
    last_t = stats.elapsed_s()
    await asyncio.sleep(2.0)
    while not stop_event.is_set():
        try:
            now_t = stats.elapsed_s()
            dt = max(now_t - last_t, 0.1)
            mbps = (stats.bytes_downloaded - last_bytes) * 8 / 1_000_000 / dt
            last_bytes = stats.bytes_downloaded
            last_t = now_t
            sys.stdout.write(
                f"  [{int(now_t):>5d}s]  "
                f"disc={stats.urls_discovered:>6d}  "
                f"fetched={stats.details_fetched:>6d}  "
                f"norms={stats.norms_persisted:>5d}  "
                f"pdfs={stats.pdfs_persisted:>4d}  "
                f"fail={stats.details_failed:>4d}  "
                f"cap={stats.captcha_hits:>3d}  "
                f"q[d={detail_q.qsize():>5d} ix={index_q.qsize():>4d}]  "
                f"act[d={stats.detail_workers_active:>3d} ix={stats.indexers_active:>2d}]  "
                f"{stats.bytes_downloaded/1_000_000:>7.1f}MB  == {mbps:>6.1f} Mbps\n"
            )
            sys.stdout.flush()
        except Exception:
            pass
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=5.0)
            return
        except asyncio.TimeoutError:
            continue


# ── Public entrypoint ──────────────────────────────────────────────────
async def run_playwright_crawler(cfg: PlaywrightCrawlerConfig
                                   ) -> tuple[PlaywrightStats, list[dict]]:
    from spain_tax.services import browser_pool, playwright_drivers
    from spain_tax.services.pdf_indexer import load_indexed_categories

    # Init browser pool + taxonomy
    await browser_pool.init_pool(size=cfg.browser_pool_size, headless=cfg.headless)
    indexed_categories = []
    if cfg.index_to_graph:
        try:
            indexed_categories = await load_indexed_categories()
            print(f"[playwright] indexer ON — {len(indexed_categories)} categories", flush=True)
        except Exception as e:
            print(f"[playwright] indexer DISABLED: {e}", flush=True)
            cfg.index_to_graph = False

    detail_q: asyncio.Queue = asyncio.Queue(maxsize=10_000)
    index_q: asyncio.Queue = asyncio.Queue(maxsize=1_000)

    fetcher_done = asyncio.Event()
    index_done = asyncio.Event()
    monitor_stop = asyncio.Event()

    stats = PlaywrightStats()
    seen_urls: set[str] = set()
    seen_lock = asyncio.Lock()

    # HTTP client for detail fetch
    client = httpx.AsyncClient(
        http2=True,
        limits=httpx.Limits(max_keepalive_connections=200, max_connections=500),
        headers={"User-Agent": "spain-tax-playwright/0.1 (+research)"},
        follow_redirects=True,
        timeout=httpx.Timeout(connect=15.0, read=cfg.detail_timeout_s, write=15.0, pool=30.0),
    )

    # Spawn drivers (one per requested source)
    selected = [s for s in cfg.sources if s in playwright_drivers.DRIVERS]
    if not selected:
        print(f"[playwright] no valid sources in {cfg.sources}", flush=True)
        return stats, []
    print(f"[playwright] running {len(selected)} drivers: {selected}", flush=True)
    print(f"[playwright] browser pool size={cfg.browser_pool_size}  "
          f"detail workers={cfg.detail_fetcher_workers}  "
          f"indexers={cfg.max_concurrent_indexers}", flush=True)

    drivers = [
        asyncio.create_task(_run_driver(s, playwright_drivers.DRIVERS[s],
                                         detail_q, stats, cfg))
        for s in selected
    ]
    fetchers = [
        asyncio.create_task(_detail_fetcher(cfg, detail_q, index_q, client,
                                              stats, fetcher_done,
                                              seen_urls, seen_lock))
        for _ in range(cfg.detail_fetcher_workers)
    ]
    indexers = [
        asyncio.create_task(_indexer(cfg, index_q, stats, index_done,
                                       indexed_categories))
        for _ in range(cfg.max_concurrent_indexers)
    ]
    monitor = asyncio.create_task(_monitor(stats, monitor_stop, detail_q, index_q))

    # Wait for drivers (URL discovery) to finish OR budget
    deadline = time.monotonic() + cfg.run_budget_minutes * 60
    while True:
        if time.monotonic() > deadline:
            print(f"[playwright] budget {cfg.run_budget_minutes}min exceeded", flush=True)
            break
        # All drivers done?
        if all(d.done() for d in drivers):
            print("[playwright] all drivers complete", flush=True)
            break
        await asyncio.sleep(5)

    # Cancel any still-running drivers
    for d in drivers:
        if not d.done():
            d.cancel()
    await asyncio.gather(*drivers, return_exceptions=True)

    # Drain detail_q + index_q
    print("[playwright] draining detail queue…", flush=True)
    drain_deadline = time.monotonic() + 600  # 10 min drain
    while ((detail_q.qsize() > 0 or index_q.qsize() > 0
             or stats.detail_workers_active > 0 or stats.indexers_active > 0)
            and time.monotonic() < drain_deadline):
        await asyncio.sleep(5)

    fetcher_done.set()
    index_done.set()
    monitor_stop.set()
    print("[playwright] shutting down workers…", flush=True)
    try:
        await asyncio.wait_for(
            asyncio.gather(*fetchers, *indexers, monitor,
                            return_exceptions=True),
            timeout=30.0,
        )
    except asyncio.TimeoutError:
        for t in (*fetchers, *indexers, monitor):
            t.cancel()
        await asyncio.gather(*fetchers, *indexers, monitor, return_exceptions=True)

    await client.aclose()
    await browser_pool.shutdown()

    return stats, []
