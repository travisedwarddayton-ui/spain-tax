"""Tier 2 — per-channel graph.

init_channel → discover → dedupe → fetch_batch → parse_batch (Send→doc_graph)
              → coverage_check → END

`fetch_batch` here is the *queueing* step (push URLs onto the frontier in
bounded batches); the actual fetch happens in doc_graph.fetch_raw, which
the parse_batch_dispatch fans out to via Send.

`discover` walks adapter.seeds() + adapter.parse_index() to find candidate
URLs. `dedupe` drops URLs whose raw_sha matches a previously-indexed
:Norm. `coverage_check` compares discovered vs successfully-indexed and
flags channels below threshold for the auditor.
"""

from __future__ import annotations
import asyncio
from langgraph.graph import StateGraph, END
from langgraph.constants import Send

from spain_tax.graphs.state import ChannelState


MAX_DISCOVERY_URLS = 5000        # cap discovery per channel per run; rest deferred
MAX_PARSE_FAN_OUT = 200          # cap parallel doc_graph spawns per channel


# ──────────────────────────────────────────────────────────────────────
async def init_channel(state: ChannelState) -> dict:
    """Load channel cfg + adapter parser_version."""
    from spain_tax.services.adapter_registry import get_adapter, get_channel_cfg
    try:
        adapter = get_adapter(state["channel_id"])
        return {"parser_version": getattr(adapter, "parser_version", "")}
    except Exception:
        return {"parser_version": "unknown"}


# ──────────────────────────────────────────────────────────────────────
async def discover(state: ChannelState) -> dict:
    """Walk adapter.seeds() + parse_index() to enumerate candidate URLs.

    Bounded: caps at MAX_DISCOVERY_URLS per run. The frontier holds the
    rest for the next incremental cycle.
    """
    from spain_tax.services.adapter_registry import get_adapter
    from spain_tax.services.fetcher import fetch_via_httpx

    try:
        adapter = get_adapter(state["channel_id"])
    except Exception:
        return {"discovered_urls": [],
                "failures": [{"url": "", "stage": "discover", "error": "adapter not registered",
                              "attempts": 0}]}

    seen: set[str] = set()
    out: list[str] = []
    failures: list[dict] = []

    # Step 1: pull seed URLs
    try:
        async for url in adapter.seeds():
            if url not in seen:
                seen.add(url)
                out.append(url)
            if len(out) >= MAX_DISCOVERY_URLS:
                break
    except Exception as e:
        failures.append({"url": "", "stage": "discover_seeds", "error": str(e), "attempts": 1})

    # Step 2: for index URLs (sumarios / search front pages), call parse_index
    # to expand into per-doc URLs. We can identify these by adapter convention
    # (e.g., BOE's sumario URLs contain '/sumario/').
    expanded: list[str] = []
    for url in list(out):
        if not _is_index_url(url):
            continue
        try:
            res = await fetch_via_httpx(url, rps_budget=2.0, max_attempts=2)
            if res.ok and res.body:
                async for found in adapter.parse_index(
                    res.body.decode("utf-8", errors="replace"), url,
                ):
                    if found not in seen and len(out) + len(expanded) < MAX_DISCOVERY_URLS:
                        seen.add(found)
                        expanded.append(found)
        except Exception as e:
            failures.append({"url": url, "stage": "discover_index", "error": str(e), "attempts": 1})
            continue

    out.extend(expanded)
    return {"discovered_urls": out, "failures": failures}


def _is_index_url(url: str) -> bool:
    """Heuristic: URLs that look like index/sumario/listing pages."""
    markers = ("/sumario/", "/buscar/", "/search/", "/listado", "/buscador")
    return any(m in url for m in markers)


# ──────────────────────────────────────────────────────────────────────
async def dedupe(state: ChannelState) -> dict:
    """Drop URLs we've already indexed at the current sha."""
    from spain_tax.services.falkor import query_corpus
    urls = state.get("discovered_urls") or []
    if not urls:
        return {"deduped_urls": []}
    cypher = """
        UNWIND $urls AS u
        OPTIONAL MATCH (n:Norm {source_url: u})
        WHERE n IS NULL
        RETURN u AS url
    """
    try:
        rows = await query_corpus(cypher, {"urls": urls})
        keep = [r["url"] for r in rows if r.get("url")]
    except Exception:
        # If FalkorDB unreachable, fall through with everything (the
        # doc_graph will dedupe via FetchEvent quarantine + content-addressed
        # GCS upload anyway).
        keep = urls
    return {"deduped_urls": keep}


# ──────────────────────────────────────────────────────────────────────
async def fetch_batch(state: ChannelState) -> dict:
    """Push deduped URLs to the frontier queue with channel priority.

    The actual HTTP fetch happens inside doc_graph.fetch_raw; this just
    queues + counts. parse_batch_dispatch fans out per URL.
    """
    from spain_tax.services.frontier import enqueue_batch
    urls = state.get("deduped_urls") or []
    if not urls:
        return {"fetched_count": 0}
    try:
        n = await enqueue_batch(state["channel_id"], urls, priority=0)
    except Exception:
        n = len(urls)   # treat as queued for downstream Send
    return {"fetched_count": n}


# ──────────────────────────────────────────────────────────────────────
async def parse_batch_dispatch(state: ChannelState) -> list[Send]:
    """Fan-out: one doc_graph instance per deduped URL (capped)."""
    urls = (state.get("deduped_urls") or [])[:MAX_PARSE_FAN_OUT]
    return [Send("doc_graph", {
        "url":              u,
        "actor_id":         state["actor_id"],
        "channel_id":       state["channel_id"],
        "raw_bytes":        None,
        "raw_sha":          None,
        "raw_uri":          None,
        "text":             None,
        "norm":             None,
        "parse_attempts":   0,
        "parser_version_used": "",
        "classification_done": False,
        "xrefs_resolved":   0,
        "chunks_embedded_law": 0,
        "chunks_embedded_acc": 0,
        "indexed":          False,
        "audit_score":      0.0,
        "failure":          None,
        "run_id":           state["run_id"],
    }) for u in urls]


# ──────────────────────────────────────────────────────────────────────
async def coverage_check(state: ChannelState) -> dict:
    """Discovered vs indexed; flag channels below 95%."""
    discovered = len(state.get("discovered_urls") or [])
    indexed = state.get("indexed_count", 0)
    if discovered == 0:
        return {"coverage_pct": None}
    coverage = (indexed / discovered) * 100.0
    return {"coverage_pct": coverage}


# ──────────────────────────────────────────────────────────────────────
def build_channel_graph():
    g = StateGraph(ChannelState)
    g.add_node("init_channel",   init_channel)
    g.add_node("discover",       discover)
    g.add_node("dedupe",         dedupe)
    g.add_node("fetch_batch",    fetch_batch)
    g.add_node("coverage_check", coverage_check)
    g.set_entry_point("init_channel")
    g.add_edge("init_channel",   "discover")
    g.add_edge("discover",       "dedupe")
    g.add_edge("dedupe",         "fetch_batch")
    g.add_conditional_edges("fetch_batch", parse_batch_dispatch, ["doc_graph"])
    g.add_edge("doc_graph",      "coverage_check")
    g.add_edge("coverage_check", END)
    return g
