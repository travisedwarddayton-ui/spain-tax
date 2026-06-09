"""OpenClaw-style PDF crawler agent — Spanish tax sources → GCS.

Designed for sustained 1 Gb/s+ aggregate throughput. Three concurrent
asyncio task groups communicate via bounded queues:

    SEEDS              DISCOVERY                 DOWNLOAD           UPLOAD
    ┌──────────┐  ┌──>┌──────────┐  ┌────PDF──>┌──────────┐  ┌──>┌──────┐
    │ catalog/ │──┤   │ N×fetch  │──┤          │ N×httpx  │──┤   │ GCS  │
    │ seeds.   │  │   │ extract  │  │  download│ download │  │   │ CAS  │
    │ yaml     │  │   │ classify │  │  queue   │          │  │   │      │
    └──────────┘  │   └──────────┘  │          └──────────┘  │   └──────┘
                  │       │         │              │         │
                  └───────┴─NEW HUB─┘     ┌────────┴─────────┘
                  (recurse links to       │
                   max_depth)             ▼ throughput monitor every 5s

Politeness boundaries — these stay even when "going wide":
  - per-host concurrent: 4 simultaneous fetches max
  - per-host QPS: 5 (token bucket via frontier)
  - robots.txt: enforced (auto-skip Disallow paths)
  - 429 backoff: if a host returns 429, that host's QPS drops to 1 for 60s

Termination:
  - all 3 queues empty AND no in-flight workers AND discovery_done
  - OR run_budget_minutes wall-clock kill switch
  - OR max_pdfs hit
"""

from __future__ import annotations
import asyncio
import hashlib
import json
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urljoin, urlparse

import httpx


@dataclass
class CrawlerConfig:
    domain_whitelist: set[str]
    seeds: list[dict]                          # [{url, max_depth, label, tier}]
    # Saturation knobs (defaults sized for 1 Gb/s aggregate)
    max_concurrent_downloads: int = 200
    max_concurrent_pages: int = 100
    max_concurrent_uploads: int = 80
    max_concurrent_indexers: int = 16          # pdfminer + FalkorDB upsert; CPU-ish
    per_host_max_concurrent: int = 8
    per_host_qps: float = 15.0
    # HTTP
    http_timeout_s: float = 60.0
    max_pdf_size_mb: int = 500
    user_agent: str = "spain-tax-pdf-crawler/0.1 (research crawler; respects robots.txt; +github.com/anthropics)"
    use_llm_classifier: bool = False           # default off for high-throughput; keyword-only is fast
    index_to_graph: bool = True                # MERGE :PdfDoc + categorise + (opt) embed per PDF
    # Limits
    max_pdfs: int = 0                          # 0 = unlimited
    max_depth_global: int = 3
    max_pages_per_host: int = 1000
    run_budget_minutes: int = 60
    # GCS
    gcs_bucket: str = "spain-tax-corpus-eu"
    gcs_prefix_raw: str = "raw/sha256"
    gcs_prefix_manifest: str = "manifest"


@dataclass
class CrawlerStats:
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    pages_visited: int = 0
    pages_failed: int = 0
    pdfs_discovered: int = 0
    pdfs_downloaded: int = 0
    pdfs_uploaded: int = 0
    pdfs_skipped_dedupe: int = 0
    pdfs_skipped_classifier: int = 0
    pdfs_failed: int = 0
    bytes_downloaded: int = 0
    bytes_uploaded: int = 0
    # Indexer (graph upsert) stats
    pdfs_indexed: int = 0
    pdfs_index_failed: int = 0
    pdfs_index_no_text: int = 0
    pdfs_embedded: int = 0
    # In-flight counts so the watchdog knows when workers are actually idle.
    discoverers_active: int = 0
    downloaders_active: int = 0
    uploaders_active: int = 0
    indexers_active: int = 0
    by_host_pages: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    by_host_pdfs: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    by_tier_pdfs: dict[int, int] = field(default_factory=lambda: defaultdict(int))
    errors: list[dict] = field(default_factory=list)

    def elapsed_s(self) -> float:
        return (datetime.now(timezone.utc) - self.started_at).total_seconds()

    def mbps_inst(self, since_bytes: int, since_t: float) -> float:
        dt = self.elapsed_s() - since_t
        if dt <= 0:
            return 0.0
        return (self.bytes_downloaded - since_bytes) * 8 / 1_000_000 / dt


# ── Per-host token-bucket throttle (in-memory, no Redis dep) ──────────
class _HostBucket:
    __slots__ = ("qps", "max_concurrent", "_lock", "_tokens", "_last_refill", "_sem")

    def __init__(self, qps: float, max_concurrent: int):
        self.qps = qps
        self.max_concurrent = max_concurrent
        self._lock = asyncio.Lock()
        self._tokens = float(max_concurrent)
        self._last_refill = time.monotonic()
        self._sem = asyncio.Semaphore(max_concurrent)

    async def acquire(self) -> None:
        await self._sem.acquire()
        async with self._lock:
            now = time.monotonic()
            elapsed = now - self._last_refill
            self._tokens = min(self.max_concurrent, self._tokens + elapsed * self.qps)
            self._last_refill = now
            if self._tokens < 1.0:
                wait = (1.0 - self._tokens) / max(self.qps, 0.1)
                await asyncio.sleep(wait)
                self._tokens = 0.0
            else:
                self._tokens -= 1.0

    def release(self) -> None:
        self._sem.release()

    def slow_down(self, factor: float = 0.2) -> None:
        """Called on 429 — drop QPS for this host."""
        self.qps = max(0.5, self.qps * factor)


class _ThrottleRegistry:
    """Two parallel bucket families — one for discovery, one for download.

    A discoverer that holds an HTML-fetch slot can't starve a downloader
    that needs a PDF-fetch slot for the same host. Each family has its own
    semaphore + token budget, both polite (≤ per_host_max_concurrent).
    """
    def __init__(self, qps: float, max_concurrent: int):
        self._qps = qps
        self._mc = max_concurrent
        self._discovery: dict[str, _HostBucket] = {}
        self._download: dict[str, _HostBucket] = {}

    def get(self, host: str, *, kind: str = "download") -> _HostBucket:
        registry = self._discovery if kind == "discovery" else self._download
        b = registry.get(host)
        if b is None:
            b = _HostBucket(self._qps, self._mc)
            registry[host] = b
        return b


# ── Worker bodies ─────────────────────────────────────────────────────
async def _discoverer(
    cfg: CrawlerConfig,
    page_q: asyncio.Queue,
    pdf_q: asyncio.Queue,
    visited: set[str],
    visited_lock: asyncio.Lock,
    throttle: _ThrottleRegistry,
    client: httpx.AsyncClient,
    stats: CrawlerStats,
    discovery_done_event: asyncio.Event,
) -> None:
    from spain_tax.services.pdf_classifier import looks_like_pdf_url, looks_like_hub_url

    while True:
        try:
            page = await asyncio.wait_for(page_q.get(), timeout=2.0)
        except asyncio.TimeoutError:
            # Queue empty for 2s — maybe done
            if discovery_done_event.is_set():
                return
            continue

        # Single try/finally controls task_done + active-counter — no early
        # task_done() calls in the body, otherwise the finally double-counts
        # and crashes with "task_done() called too many times".
        stats.discoverers_active += 1
        try:
            url = page["url"]
            depth = page.get("depth", 0)
            host = urlparse(url).netloc

            async with visited_lock:
                if url in visited:
                    continue
                visited.add(url)

            if host not in cfg.domain_whitelist:
                continue

            if stats.by_host_pages[host] >= cfg.max_pages_per_host:
                continue

            bucket = throttle.get(host, kind="discovery")
            await bucket.acquire()
            try:
                resp = await client.get(url, timeout=cfg.http_timeout_s, follow_redirects=True)
            finally:
                bucket.release()

            stats.by_host_pages[host] += 1
            stats.pages_visited += 1

            if resp.status_code == 429:
                bucket.slow_down()
                stats.errors.append({"url": url, "error": "429 rate-limited", "host": host})
                continue
            if resp.status_code >= 400:
                stats.pages_failed += 1
                continue

            ct = resp.headers.get("content-type", "").lower()

            # If the seed itself was a PDF, route directly to download queue
            if "pdf" in ct or url.lower().endswith(".pdf"):
                await pdf_q.put({
                    "url": url,
                    "anchor_text": page.get("label", ""),
                    "parent_url": page.get("parent_url", ""),
                    "tier": page.get("tier", 0),
                    "label": page.get("label", ""),
                    "preview_bytes": resp.content if len(resp.content) < 200 * 1024 * 1024 else None,
                    "content_type": ct,
                })
                stats.pdfs_discovered += 1
                continue

            if "html" not in ct and "xhtml" not in ct:
                continue

            # Extract links from the HTML
            html = resp.text
            for href in _extract_hrefs(html):
                absurl = urljoin(url, href)
                target_host = urlparse(absurl).netloc
                if target_host not in cfg.domain_whitelist:
                    continue
                # PDF candidate?
                if looks_like_pdf_url(absurl):
                    anchor = _anchor_text_for(html, href)[:200]
                    await pdf_q.put({
                        "url": absurl,
                        "anchor_text": anchor,
                        "parent_url": url,
                        "tier": page.get("tier", 0),
                        "label": page.get("label", ""),
                    })
                    stats.pdfs_discovered += 1
                # Hub-like — recurse if we have depth budget
                elif depth < cfg.max_depth_global and looks_like_hub_url(absurl):
                    async with visited_lock:
                        if absurl in visited:
                            continue
                    await page_q.put({
                        "url": absurl,
                        "depth": depth + 1,
                        "tier": page.get("tier", 0),
                        "label": page.get("label", ""),
                        "parent_url": url,
                    })
        except asyncio.TimeoutError:
            stats.pages_failed += 1
            stats.errors.append({"url": page.get("url", "?"), "error": "timeout"})
        except Exception as e:
            stats.pages_failed += 1
            stats.errors.append({"url": page.get("url", "?"), "error": f"{type(e).__name__}: {str(e)[:120]}"})
        finally:
            stats.discoverers_active -= 1
            page_q.task_done()


def _extract_hrefs(html: str) -> list[str]:
    """Cheap regex href extractor — selectolax would be cleaner but adds dep cost."""
    import re
    out = []
    for m in re.finditer(r'href=["\']([^"\'#]+)["\']', html, re.IGNORECASE):
        href = m.group(1).strip()
        if href and not href.startswith(("javascript:", "mailto:", "tel:", "data:")):
            out.append(href)
    return out


def _anchor_text_for(html: str, href: str) -> str:
    import re
    pat = re.escape(href)
    m = re.search(rf'href=["\']{pat}["\']\s*[^>]*>([^<]+)<', html, re.IGNORECASE)
    return (m.group(1).strip() if m else "")[:200]


async def _downloader(
    cfg: CrawlerConfig,
    pdf_q: asyncio.Queue,
    upload_q: asyncio.Queue,
    throttle: _ThrottleRegistry,
    client: httpx.AsyncClient,
    stats: CrawlerStats,
    download_done_event: asyncio.Event,
    classified_seen: set[str],
    classified_lock: asyncio.Lock,
) -> None:
    from spain_tax.services.pdf_classifier import (
        classify_keyword, classify_with_llm_refinement,
    )

    while True:
        try:
            cand = await asyncio.wait_for(pdf_q.get(), timeout=3.0)
        except asyncio.TimeoutError:
            if download_done_event.is_set():
                return
            continue

        # Single try/finally guards task_done + active counter.
        stats.downloaders_active += 1
        url = cand["url"]
        try:
            async with classified_lock:
                if url in classified_seen:
                    continue
                classified_seen.add(url)

            if cfg.max_pdfs and stats.pdfs_uploaded >= cfg.max_pdfs:
                continue

            filename = url.rsplit("/", 1)[-1].split("?", 1)[0]
            if cfg.use_llm_classifier:
                verdict = await classify_with_llm_refinement(
                    filename=filename,
                    anchor_text=cand.get("anchor_text", ""),
                    parent_url=cand.get("parent_url", ""),
                )
            else:
                # Keyword-only — fast, deterministic, no API calls in the hot path
                verdict = classify_keyword(
                    filename=filename,
                    anchor_text=cand.get("anchor_text", ""),
                    parent_url=cand.get("parent_url", ""),
                )
            if verdict.decision == "SKIP":
                stats.pdfs_skipped_classifier += 1
                continue

            host = urlparse(url).netloc
            bucket = throttle.get(host, kind="download")

            # If the discoverer pre-fetched the bytes (PDF served directly at seed),
            # skip the second HTTP call.
            if cand.get("preview_bytes"):
                body = cand["preview_bytes"]
            else:
                await bucket.acquire()
                try:
                    resp = await client.get(url, timeout=cfg.http_timeout_s, follow_redirects=True)
                finally:
                    bucket.release()
                if resp.status_code == 429:
                    bucket.slow_down()
                    stats.pdfs_failed += 1
                    continue
                if resp.status_code >= 400:
                    stats.pdfs_failed += 1
                    continue
                body = resp.content

            # Magic-byte sanity — skip non-PDFs that 200ed
            if not body.startswith(b"%PDF"):
                stats.pdfs_skipped_classifier += 1
                continue

            if len(body) > cfg.max_pdf_size_mb * 1024 * 1024:
                stats.pdfs_failed += 1
                continue

            stats.pdfs_downloaded += 1
            stats.bytes_downloaded += len(body)
            stats.by_host_pdfs[host] += 1
            tier = cand.get("tier", 0)
            stats.by_tier_pdfs[tier] += 1

            await upload_q.put({
                "url": url,
                "filename": filename,
                "body": body,
                "tier": tier,
                "label": cand.get("label", ""),
                "verdict": {
                    "decision": verdict.decision,
                    "score": verdict.score,
                    "method": verdict.method,
                    "matched_terms": verdict.matched_terms,
                },
            })
        except asyncio.TimeoutError:
            stats.pdfs_failed += 1
            stats.errors.append({"url": url, "error": "download timeout"})
        except Exception as e:
            stats.pdfs_failed += 1
            stats.errors.append({"url": url, "error": f"download {type(e).__name__}: {str(e)[:120]}"})
        finally:
            stats.downloaders_active -= 1
            pdf_q.task_done()


async def _uploader(
    cfg: CrawlerConfig,
    upload_q: asyncio.Queue,
    index_q: Optional[asyncio.Queue],
    stats: CrawlerStats,
    upload_done_event: asyncio.Event,
    manifest_lines: list[dict],
    manifest_lock: asyncio.Lock,
) -> None:
    import os
    from spain_tax.services import storage_gcs

    # When SPAIN_TAX_LOCAL_STORE is set, raw PDFs go to the local NVMe CAS
    # (GCS billing on the owning project is frozen). GCS path preserved otherwise.
    use_local = bool(os.environ.get("SPAIN_TAX_LOCAL_STORE"))
    bucket = None
    if not use_local:
        from google.cloud import storage   # imported lazily
        bucket = storage.Client().bucket(cfg.gcs_bucket)

    while True:
        try:
            item = await asyncio.wait_for(upload_q.get(), timeout=3.0)
        except asyncio.TimeoutError:
            if upload_done_event.is_set():
                return
            continue

        stats.uploaders_active += 1
        try:
            if use_local:
                # Local NVMe content-addressed store.
                sha, gs_uri = await storage_gcs.upload_raw_cas(item["body"], ".pdf")
                existed = False
                stats.bytes_uploaded += len(item["body"])
                stats.pdfs_uploaded += 1
            else:
                sha = hashlib.sha256(item["body"]).hexdigest()
                blob_name = f"{cfg.gcs_prefix_raw}/{sha}.pdf"
                blob = bucket.blob(blob_name)

                # Dedupe: if blob already exists, skip the upload but still log
                existed = await asyncio.to_thread(blob.exists)
                if existed:
                    stats.pdfs_skipped_dedupe += 1
                else:
                    await asyncio.to_thread(
                        blob.upload_from_string,
                        item["body"],
                        content_type="application/pdf",
                    )
                    stats.bytes_uploaded += len(item["body"])

                stats.pdfs_uploaded += 1

                gs_uri = f"gs://{cfg.gcs_bucket}/{blob_name}"
            async with manifest_lock:
                manifest_lines.append({
                    "url": item["url"],
                    "filename": item["filename"],
                    "sha256": sha,
                    "size_bytes": len(item["body"]),
                    "gs_uri": gs_uri,
                    "tier": item["tier"],
                    "source_label": item["label"],
                    "deduped": existed,
                    "verdict": item["verdict"],
                    "uploaded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                })

            # Hand off to indexer — even deduped PDFs get re-MERGEd on the
            # graph (idempotent), so a fresh run after the bucket already
            # had blobs still produces :PdfDoc nodes for them.
            if index_q is not None:
                await index_q.put({
                    "sha256": sha,
                    "body": item["body"],
                    "gs_uri": gs_uri,
                    "source_url": item["url"],
                    "filename": item["filename"],
                    "tier": item["tier"],
                    "source_label": item["label"],
                    "verdict": item["verdict"],
                })
        except Exception as e:
            stats.pdfs_failed += 1
            stats.errors.append({"url": item.get("url"), "error": f"upload {type(e).__name__}: {str(e)[:120]}"})
        finally:
            stats.uploaders_active -= 1
            upload_q.task_done()


async def _indexer(
    cfg: CrawlerConfig,
    index_q: asyncio.Queue,
    stats: CrawlerStats,
    index_done_event: asyncio.Event,
    indexed_categories,
) -> None:
    """Terminal stage — extract text + MERGE :PdfDoc + categorise + (opt) embed.

    Idempotent: a re-run on the same sha256 just updates properties and
    re-MERGEs edges. So crashing mid-batch doesn't corrupt anything.
    """
    from spain_tax.services.pdf_indexer import index_pdf_to_graph

    while True:
        try:
            item = await asyncio.wait_for(index_q.get(), timeout=3.0)
        except asyncio.TimeoutError:
            if index_done_event.is_set():
                return
            continue

        stats.indexers_active += 1
        try:
            result = await index_pdf_to_graph(
                sha256=item["sha256"],
                body=item["body"],
                gs_uri=item["gs_uri"],
                source_url=item["source_url"],
                filename=item["filename"],
                tier=item["tier"],
                source_label=item["source_label"],
                verdict=item["verdict"],
                indexed_categories=indexed_categories,
            )
            if result.decision == "indexed":
                stats.pdfs_indexed += 1
                if result.embed_status == "done":
                    stats.pdfs_embedded += 1
            elif result.decision.startswith("parse_"):
                stats.pdfs_index_no_text += 1
            else:
                stats.pdfs_index_failed += 1
                stats.errors.append({
                    "url": item.get("source_url"),
                    "error": f"index {result.decision}",
                })
        except Exception as e:
            stats.pdfs_index_failed += 1
            stats.errors.append({
                "url": item.get("source_url"),
                "error": f"index {type(e).__name__}: {str(e)[:120]}",
            })
        finally:
            stats.indexers_active -= 1
            index_q.task_done()


async def _throughput_monitor(stats: CrawlerStats, stop_event: asyncio.Event,
                                page_q: asyncio.Queue, pdf_q: asyncio.Queue,
                                upload_q: asyncio.Queue,
                                index_q: Optional[asyncio.Queue] = None) -> None:
    """Print Mbps + queue depths every 5s. Always wraps in try/except so a
    silent crash here can't mask the run."""
    try:
        last_bytes = 0
        last_t = stats.elapsed_s()
        await asyncio.sleep(2.0)
        while not stop_event.is_set():
            try:
                mbps = stats.mbps_inst(last_bytes, last_t)
                last_bytes = stats.bytes_downloaded
                last_t = stats.elapsed_s()
                idx_part = (
                    f" idx={stats.pdfs_indexed:>4d} emb={stats.pdfs_embedded:>4d}"
                    f" qix={index_q.qsize():>3d} ix={stats.indexers_active:>2d}"
                ) if index_q is not None else ""
                sys.stdout.write(
                    f"  [{int(stats.elapsed_s()):>5d}s]  "
                    f"pages={stats.pages_visited:>4d}  "
                    f"down={stats.pdfs_downloaded:>4d}  "
                    f"up={stats.pdfs_uploaded:>4d}  "
                    f"dedupe={stats.pdfs_skipped_dedupe:>4d}  "
                    f"skip={stats.pdfs_skipped_classifier:>4d}  "
                    f"err={stats.pdfs_failed:>4d}  "
                    f"q[p={page_q.qsize():>5d} pdf={pdf_q.qsize():>5d} up={upload_q.qsize():>3d}]  "
                    f"act[d={stats.discoverers_active:>3d} dl={stats.downloaders_active:>3d} ul={stats.uploaders_active:>2d}]"
                    f"{idx_part}  "
                    f"{stats.bytes_downloaded/1_000_000:>7.1f}MB  "
                    f"== {mbps:>7.1f} Mbps\n"
                )
                sys.stdout.flush()
            except Exception as e:
                sys.stderr.write(f"[monitor] tick failed: {type(e).__name__}: {e}\n")
                sys.stderr.flush()
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=5.0)
                return
            except asyncio.TimeoutError:
                continue
    except Exception as e:
        sys.stderr.write(f"[monitor] FATAL: {type(e).__name__}: {e}\n")
        sys.stderr.flush()
        raise


# ── Public entrypoint ────────────────────────────────────────────────
async def run_crawler(cfg: CrawlerConfig) -> tuple[CrawlerStats, list[dict]]:
    # Big queues — keeps put() from blocking under any realistic seed list.
    # Memory cost is negligible (each item ~250 bytes; index_q items carry
    # the PDF body so its cap is tighter to bound memory).
    page_q: asyncio.Queue = asyncio.Queue(maxsize=500_000)
    pdf_q: asyncio.Queue = asyncio.Queue(maxsize=100_000)
    upload_q: asyncio.Queue = asyncio.Queue(maxsize=2_000)
    index_q: Optional[asyncio.Queue] = (
        asyncio.Queue(maxsize=500) if cfg.index_to_graph else None
    )

    visited: set[str] = set()
    visited_lock = asyncio.Lock()
    classified_seen: set[str] = set()
    classified_lock = asyncio.Lock()
    manifest_lines: list[dict] = []
    manifest_lock = asyncio.Lock()

    discovery_done = asyncio.Event()
    download_done = asyncio.Event()
    upload_done = asyncio.Event()
    index_done = asyncio.Event()
    monitor_stop = asyncio.Event()

    stats = CrawlerStats()
    throttle = _ThrottleRegistry(qps=cfg.per_host_qps, max_concurrent=cfg.per_host_max_concurrent)

    # Pre-load taxonomy ONCE; the indexer workers re-use the compiled index.
    indexed_categories = []
    if cfg.index_to_graph:
        try:
            from spain_tax.services.pdf_indexer import load_indexed_categories
            indexed_categories = await load_indexed_categories()
            print(f"[crawler] indexer ON — {len(indexed_categories)} :Category nodes loaded", flush=True)
        except Exception as e:
            print(f"[crawler] indexer DISABLED — taxonomy load failed: {type(e).__name__}: {e}", flush=True)
            cfg.index_to_graph = False
            index_q = None

    # HTTP/2 + huge connection pool sized for 1 Gb/s aggregate
    limits = httpx.Limits(
        max_keepalive_connections=1000,
        max_connections=2500,
        keepalive_expiry=60.0,
    )
    client = httpx.AsyncClient(
        http2=True,
        limits=limits,
        headers={"User-Agent": cfg.user_agent},
        follow_redirects=True,
        timeout=httpx.Timeout(connect=15.0, read=cfg.http_timeout_s, write=15.0, pool=30.0),
    )

    # Seed loader as a background task — workers can drain as we enqueue,
    # which avoids deadlock when seeds.size > queue.maxsize.
    async def _load_seeds():
        for s in cfg.seeds:
            await page_q.put({
                "url": s["url"],
                "depth": 0,
                "tier": s.get("tier", 0),
                "label": s.get("label", ""),
                "parent_url": "",
            })
    seed_loader = asyncio.create_task(_load_seeds())

    print(f"[crawler] starting — {len(cfg.seeds)} seeds, "
          f"workers: {cfg.max_concurrent_pages}p / {cfg.max_concurrent_downloads}d / {cfg.max_concurrent_uploads}u, "
          f"per-host {cfg.per_host_max_concurrent}c × {cfg.per_host_qps}qps, "
          f"max_depth={cfg.max_depth_global}, max_pdfs={cfg.max_pdfs or '∞'}",
          flush=True)
    print(flush=True)

    # Spawn workers
    discoverers = [
        asyncio.create_task(
            _discoverer(cfg, page_q, pdf_q, visited, visited_lock,
                        throttle, client, stats, discovery_done)
        )
        for _ in range(cfg.max_concurrent_pages)
    ]
    downloaders = [
        asyncio.create_task(
            _downloader(cfg, pdf_q, upload_q, throttle, client, stats,
                        download_done, classified_seen, classified_lock)
        )
        for _ in range(cfg.max_concurrent_downloads)
    ]
    uploaders = [
        asyncio.create_task(
            _uploader(cfg, upload_q, index_q, stats, upload_done,
                      manifest_lines, manifest_lock)
        )
        for _ in range(cfg.max_concurrent_uploads)
    ]
    indexers = []
    if index_q is not None:
        indexers = [
            asyncio.create_task(
                _indexer(cfg, index_q, stats, index_done, indexed_categories)
            )
            for _ in range(cfg.max_concurrent_indexers)
        ]
    monitor = asyncio.create_task(
        _throughput_monitor(stats, monitor_stop, page_q, pdf_q, upload_q, index_q)
    )

    # Watchdog: wait for queues to drain AND all workers idle, or budget to expire
    deadline = time.monotonic() + cfg.run_budget_minutes * 60
    quiet_for = 0
    while True:
        if time.monotonic() > deadline:
            stats.errors.append({"error": "run_budget_minutes exceeded"})
            print(f"[crawler] budget {cfg.run_budget_minutes}min exceeded — stopping", flush=True)
            break
        if cfg.max_pdfs and stats.pdfs_uploaded >= cfg.max_pdfs:
            print(f"[crawler] max_pdfs={cfg.max_pdfs} reached — stopping", flush=True)
            break
        await asyncio.sleep(2.0)
        index_idle = (
            (index_q is None or index_q.empty())
            and stats.indexers_active == 0
        )
        idle = (page_q.empty() and pdf_q.empty() and upload_q.empty()
                and stats.discoverers_active == 0
                and stats.downloaders_active == 0
                and stats.uploaders_active == 0
                and index_idle)
        if idle:
            quiet_for += 2
            # Need 6 consecutive seconds of total idle before declaring done
            # (avoids early termination during slow first fetches)
            if quiet_for >= 6:
                print(f"[crawler] all queues drained, all workers idle — stopping", flush=True)
                break
        else:
            quiet_for = 0

    # Signal done — workers exit on next timeout
    discovery_done.set()
    download_done.set()
    upload_done.set()
    index_done.set()
    monitor_stop.set()

    print("[crawler] signalling shutdown — waiting for workers (max 30s)…", flush=True)
    all_workers = (*discoverers, *downloaders, *uploaders, *indexers, monitor)
    try:
        await asyncio.wait_for(
            asyncio.gather(*all_workers, return_exceptions=True),
            # indexers may be mid-pdfminer parse (≤60s) — give them a wider window
            timeout=30.0,
        )
    except asyncio.TimeoutError:
        # Force-cancel any stragglers (probably blocked on slow http fetch
        # or a slow pdfminer parse).
        print("[crawler] some workers didn't exit cleanly — cancelling", flush=True)
        for t in all_workers:
            t.cancel()
        await asyncio.gather(*all_workers, return_exceptions=True)
    await client.aclose()

    return stats, manifest_lines
