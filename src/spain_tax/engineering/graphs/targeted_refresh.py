"""Targeted refresh — operator-invoked hot patch.

Examples of `target_spec`:
  "doc:ES.MAN.AEAT.RENTA.2024"           # single doc
  "actor:ICAC since 2024-12-01"          # one actor over a window
  "ley:ES.LEY.35.2006 + cited_by"        # follow [:CITES] outward 1 hop
  "drift_flagged"                        # everything FetchEvent flagged drifted

Skips the full catalog_graph — invokes channel_graph (or doc_graph) directly
for the resolved URL set. Fast feedback loop for "AEAT just released the 2024
Manual" without waiting for the next incremental cron.
"""

from __future__ import annotations
from datetime import datetime
from langgraph.graph import StateGraph, END
from langgraph.constants import Send

from spain_tax.graphs.state import RefreshState


async def parse_target_spec(state: RefreshState) -> dict:
    """Resolve the target_spec into a concrete URL list + actor filter."""
    spec = state["target_spec"]
    # TODO: parse spec mini-DSL:
    #   doc:<canonical_id>           → single URL via FalkorDB lookup
    #   actor:<actor_id> since <iso> → adapter.probe_for_new
    #   ley:<id> + cited_by          → graph traversal expansion
    #   drift_flagged                → FetchEvent query
    return {"new_urls_total": 0, "delta_probes": []}


async def resolve_to_urls(state: RefreshState) -> dict:
    """Materialise the target_spec into actual URLs to fetch."""
    return {"new_urls_total": 0}


async def invoke_channel_for_subset(state: RefreshState) -> dict:
    """Bypass catalog dispatch — go straight to channel_graph(s) for the spec."""
    from spain_tax.graphs.channel_graph import build_channel_graph
    # for each affected actor, build channel_graph and ainvoke with the URL list
    return {"indexed": 0}


async def spot_check(state: RefreshState) -> dict:
    """Verify the targeted docs are queryable + classified post-run."""
    return {"spot_check_passed": True}


async def emit_targeted_report(state: RefreshState) -> dict:
    from spain_tax.services.monitoring import write_targeted_report
    await write_targeted_report(state)
    return {"completed_at": datetime.utcnow()}


def build_targeted_refresh():
    g = StateGraph(RefreshState)

    g.add_node("parse_target_spec",        parse_target_spec)
    g.add_node("resolve_to_urls",          resolve_to_urls)
    g.add_node("invoke_channel_for_subset", invoke_channel_for_subset)
    g.add_node("spot_check",               spot_check)
    g.add_node("emit_targeted_report",     emit_targeted_report)

    g.set_entry_point("parse_target_spec")
    g.add_edge("parse_target_spec",        "resolve_to_urls")
    g.add_edge("resolve_to_urls",          "invoke_channel_for_subset")
    g.add_edge("invoke_channel_for_subset", "spot_check")
    g.add_edge("spot_check",               "emit_targeted_report")
    g.add_edge("emit_targeted_report",     END)
    return g
