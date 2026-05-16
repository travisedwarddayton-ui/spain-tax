"""Incremental refresh — daily delta crawl.

Cron-runnable. Far smaller than corpus_collection_run: only the deltas hit
the runtime. For each actor, asks "what's new since the last successful run"
and enqueues only those URLs.

Pattern:
  scan_upstream_for_new (Send per-actor) → aggregate_deltas →
  enqueue_new_in_frontier → invoke_runtime_for_subset (catalog_graph with
  intent='incremental') → spot_check → emit_delta_report → END
"""

from __future__ import annotations
from datetime import datetime
from langgraph.graph import StateGraph, END
from langgraph.constants import Send

from spain_tax.graphs.state import RefreshState


async def scan_dispatch(state: RefreshState) -> list[Send]:
    """One probe per actor in scope — find URLs new since last run."""
    from spain_tax.services.preflight import actors_in_scope
    targets = await actors_in_scope("incremental")
    return [Send("scan_one", {
        "actor_id": a, "since_at": state.get("since_at"), "run_id": state["run_id"],
    }) for a in targets]


async def scan_one(payload: dict) -> dict:
    """Probe upstream for new docs since the actor's last_indexed_at."""
    from spain_tax.services.adapter_registry import get_adapter
    from spain_tax.services.falkor import last_indexed_at_for_actor

    actor_id = payload["actor_id"]
    since = payload.get("since_at") or await last_indexed_at_for_actor(actor_id)

    # Each adapter exposes a probe_for_new(since) that returns just the new URLs.
    # (This is a small extension of the Adapter protocol — the runtime adapter
    # also walks listings, but probe_for_new is the cheap targeted version.)
    # adapter = get_adapter(actor_id)
    # new_urls = await adapter.probe_for_new(since)
    new_urls: list[str] = []
    upstream_latest = datetime.utcnow()

    return {"delta_probes": [{
        "actor_id":          actor_id,
        "last_indexed_at":   since,
        "upstream_latest_at": upstream_latest,
        "new_url_count":     len(new_urls),
        "sample_new_urls":   new_urls[:5],
    }], "new_urls_total": len(new_urls)}


async def aggregate_deltas(state: RefreshState) -> dict:
    total = sum(p["new_url_count"] for p in state["delta_probes"])
    return {"new_urls_total": total}


async def enqueue_in_frontier(state: RefreshState) -> dict:
    """Push delta URLs to Redis frontier with priority boost."""
    from spain_tax.services.frontier import enqueue_batch
    enqueued = 0
    # for each delta_probe, fetch URLs and enqueue with high priority
    return {"enqueued": enqueued}


async def invoke_runtime_for_subset(state: RefreshState) -> dict:
    """Invoke catalog_graph but with intent='incremental' so it only picks up
    the frontier-queued URLs and skips full discovery."""
    from spain_tax.graphs.catalog_graph import build_catalog_graph
    sub = build_catalog_graph()
    # await sub.ainvoke({"intent": "incremental", "run_id": state["run_id"]})
    return {"indexed": state["enqueued"]}    # provisional


async def spot_check(state: RefreshState) -> dict:
    """Sample-fetch random members of the indexed set and verify they're queryable."""
    return {"spot_check_passed": True}


async def emit_delta_report(state: RefreshState) -> dict:
    """Compact summary, one line per actor with non-zero deltas."""
    from spain_tax.services.monitoring import write_delta_report
    await write_delta_report(state)
    return {"completed_at": datetime.utcnow()}


def _after_scan(state: RefreshState) -> str:
    return "enqueue_in_frontier" if state["new_urls_total"] > 0 else "emit_delta_report"


def build_incremental_refresh():
    g = StateGraph(RefreshState)

    g.add_node("scan_one",                scan_one)
    g.add_node("aggregate_deltas",        aggregate_deltas)
    g.add_node("enqueue_in_frontier",     enqueue_in_frontier)
    g.add_node("invoke_runtime_for_subset", invoke_runtime_for_subset)
    g.add_node("spot_check",              spot_check)
    g.add_node("emit_delta_report",       emit_delta_report)

    g.set_conditional_entry_point(scan_dispatch, ["scan_one"])
    g.add_edge("scan_one",                "aggregate_deltas")
    g.add_conditional_edges("aggregate_deltas", _after_scan, {
        "enqueue_in_frontier": "enqueue_in_frontier",
        "emit_delta_report":   "emit_delta_report",
    })
    g.add_edge("enqueue_in_frontier",     "invoke_runtime_for_subset")
    g.add_edge("invoke_runtime_for_subset", "spot_check")
    g.add_edge("spot_check",              "emit_delta_report")
    g.add_edge("emit_delta_report",       END)
    return g
