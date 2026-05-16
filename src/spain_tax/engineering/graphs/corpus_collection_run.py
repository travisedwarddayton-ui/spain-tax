"""Corpus collection run — engineering wrapper around the runtime catalog_graph.

This is what an operator runs to collect (or refresh) the corpus. It does NOT
do the fetching itself — it invokes `graphs.catalog_graph` as a subgraph and
adds the operational concerns the runtime shouldn't know about: preflight,
budget, monitoring, HITL routing, closure_check, snapshot decision.

Multi-day. PostgresSaver checkpoint so any operator on any machine can rejoin.

Pattern (per feedback_langgraph_for_value_streams):
  preflight_checks → adapter_readiness_check → estimate_budget →
  decide_resume_or_fresh → invoke_runtime_catalog_graph (subgraph, streamed) →
  monitor (concurrent via stream consumption) → closure_check →
  bgsave_decision → emit_run_report → END

HITL interrupt points (per feedback_no_login_loops + escalate_care_with_stakes):
  - preflight_check fails
  - blocking adapter drift detected
  - budget cap exceeded mid-run
  - closure_check below target
  - snapshot decision when corpus state is degraded
"""

from __future__ import annotations
from datetime import datetime
from langgraph.graph import StateGraph, END
from langgraph.constants import Send

from spain_tax.graphs.state import CollectionRunState, PreflightResult, AdapterReadiness
# Subgraph import deferred to runtime to avoid circular import at module load
# from spain_tax.graphs.catalog_graph import build_catalog_graph


# ──────────────────────────────────────────────────────────────────────
# Preflight — Send fan-out to independent infra checks
# ──────────────────────────────────────────────────────────────────────
async def preflight_dispatch(state: CollectionRunState) -> list[Send]:
    checks = [
        "gcs_bucket_writable",
        "falkor_up_with_headroom",
        "postgres_checkpoint_reachable",
        "voyage_quota_sufficient",
        "redis_frontier_reachable",
        "catalog_freshness_vs_hivemind",
        "robots_txt_compliance",          # NEW — was missing
        "ssl_certs_valid",                 # NEW
    ]
    return [Send("preflight_one", {"check": c, "run_id": state["run_id"]}) for c in checks]


async def preflight_one(payload: dict) -> dict:
    """Run a single preflight check; pure failure → never raises, always returns."""
    from spain_tax.services.preflight import run_check
    started = datetime.utcnow()
    try:
        passed, detail = await run_check(payload["check"])
    except Exception as e:
        passed, detail = False, f"check raised: {e}"
    elapsed = int((datetime.utcnow() - started).total_seconds() * 1000)
    return {"preflight_results": [{"check": payload["check"], "passed": passed,
                                    "detail": detail, "elapsed_ms": elapsed}]}


async def preflight_aggregate(state: CollectionRunState) -> dict:
    all_passed = all(r["passed"] for r in state["preflight_results"])
    return {"preflight_passed": all_passed}


def _after_preflight(state: CollectionRunState) -> str:
    return "adapter_readiness_dispatch" if state["preflight_passed"] else "interrupt_preflight"


# ──────────────────────────────────────────────────────────────────────
# Adapter readiness — quick fixture parse before committing to multi-day run
# Catches drift BEFORE we spend hours fetching
# ──────────────────────────────────────────────────────────────────────
async def adapter_readiness_dispatch(state: CollectionRunState) -> list[Send]:
    from spain_tax.services.preflight import actors_in_scope
    targets = await actors_in_scope(state["intent"])
    return [Send("adapter_readiness_one", {"actor_id": a, "run_id": state["run_id"]})
            for a in targets]


async def adapter_readiness_one(payload: dict) -> dict:
    """Quick 3-doc fixture parse against current parser_version."""
    from spain_tax.services.preflight import quick_drift_check
    result = await quick_drift_check(payload["actor_id"])
    return {"adapter_readiness": [result]}


async def adapter_readiness_aggregate(state: CollectionRunState) -> dict:
    blocking = [r["actor_id"] for r in state["adapter_readiness"] if r["blocking"]]
    return {"blocking_repairs_needed": blocking}


def _after_readiness(state: CollectionRunState) -> str:
    if state["blocking_repairs_needed"]:
        return "interrupt_drift"
    return "estimate_budget"


# ──────────────────────────────────────────────────────────────────────
# Budget estimation
# ──────────────────────────────────────────────────────────────────────
async def estimate_budget(state: CollectionRunState) -> dict:
    from spain_tax.services.budget import estimate
    budget = await estimate(state["intent"], [r["actor_id"] for r in state["adapter_readiness"]])
    return {"budget": budget}


# ──────────────────────────────────────────────────────────────────────
# Resume decision
# ──────────────────────────────────────────────────────────────────────
async def decide_resume_or_fresh(state: CollectionRunState) -> dict:
    """If a previous run thread for this intent has incomplete state, ask."""
    from spain_tax.services.preflight import find_resumable_thread
    thread_id = await find_resumable_thread(state["intent"])
    if thread_id is None:
        return {"resume_decision": "fresh"}
    # HITL interrupt: ask operator
    return {"resume_from_thread_id": thread_id, "resume_decision": "pending"}


def _after_resume(state: CollectionRunState) -> str:
    if state["resume_decision"] == "pending":
        return "interrupt_resume"
    return "invoke_runtime_catalog"


# ──────────────────────────────────────────────────────────────────────
# Invoke the runtime — STREAM events for monitoring
# ──────────────────────────────────────────────────────────────────────
async def invoke_runtime_catalog(state: CollectionRunState) -> dict:
    """Compile + invoke the runtime catalog_graph as a subgraph.

    We use astream_events() so the monitor_loop can consume progress,
    cost-tick, and interrupt events in real time. The subgraph carries the
    runtime checkpoint; this engineering wrapper carries the operational
    checkpoint.
    """
    from spain_tax.graphs.catalog_graph import build_catalog_graph
    from spain_tax.services.monitoring import publish_event
    from spain_tax.services.budget import increment_cost, exceeded
    from spain_tax.services.hitl import route_interrupt

    sub = build_catalog_graph()       # runtime tier-1
    sub_state = {"run_id": state["run_id"], "intent": state["intent"]}

    channels_completed: list[str] = []
    interrupts_pending: list[dict] = []
    error_rate: dict[str, float] = {}

    # NOTE: real implementation uses sub.astream_events(sub_state)
    # and routes events to publish_event, increment_cost, route_interrupt.
    # Stub returns the structure the rest of the graph expects.
    aborted = False
    abort_reason = None

    return {
        "runtime_thread_id":      f"runtime-{state['run_id']}",
        "channels_completed":     channels_completed,
        "interrupts_pending":     interrupts_pending,
        "error_rate_per_channel": error_rate,
        "abort_reason":           abort_reason,
        "budget_exceeded":        aborted,
    }


def _after_runtime(state: CollectionRunState) -> str:
    if state.get("abort_reason"):
        return "emit_run_report"
    if state.get("budget_exceeded"):
        return "interrupt_budget"
    return "closure_check"


# ──────────────────────────────────────────────────────────────────────
# Post-run validation
# ──────────────────────────────────────────────────────────────────────
async def closure_check(state: CollectionRunState) -> dict:
    """Reuses the auditor_graph's closure-check node, run as a release gate."""
    from spain_tax.services.preflight import closure_check as do_closure
    pct, gaps = await do_closure(state["run_id"])
    return {"closure_pct": pct, "closure_gaps": gaps}


def _after_closure(state: CollectionRunState) -> str:
    target = 0.95
    if (state.get("closure_pct") or 0.0) < target:
        return "interrupt_closure"
    return "bgsave_decision"


async def bgsave_decision(state: CollectionRunState) -> dict:
    """Only snapshot if closure target met AND error rate within budget."""
    from spain_tax.services.preflight import worst_error_rate
    err = worst_error_rate(state.get("error_rate_per_channel", {}))
    if (state.get("closure_pct") or 0.0) >= 0.95 and err <= 0.05:
        from spain_tax.services.falkor import bgsave_and_archive
        uri = await bgsave_and_archive(state["run_id"])
        return {"snapshot_decision": "snapshot", "snapshot_uri": uri}
    return {"snapshot_decision": "deferred"}


async def emit_run_report(state: CollectionRunState) -> dict:
    from spain_tax.services.monitoring import write_run_report_to_hivemind
    await write_run_report_to_hivemind(state)
    return {"completed_at": datetime.utcnow()}


# ──────────────────────────────────────────────────────────────────────
# Interrupt nodes — simply set a reason; LangGraph interrupt() wires HITL
# ──────────────────────────────────────────────────────────────────────
def _interrupt(reason: str):
    async def node(state: CollectionRunState) -> dict:
        from spain_tax.services.hitl import publish_interrupt
        await publish_interrupt(state["run_id"], reason, state)
        return {"abort_reason": reason}
    return node


# ──────────────────────────────────────────────────────────────────────
# Build
# ──────────────────────────────────────────────────────────────────────
def build_corpus_collection_run():
    g = StateGraph(CollectionRunState)

    g.add_node("preflight_one",                preflight_one)
    g.add_node("preflight_aggregate",          preflight_aggregate)
    g.add_node("adapter_readiness_one",        adapter_readiness_one)
    g.add_node("adapter_readiness_aggregate",  adapter_readiness_aggregate)
    g.add_node("estimate_budget",              estimate_budget)
    g.add_node("decide_resume_or_fresh",       decide_resume_or_fresh)
    g.add_node("invoke_runtime_catalog",       invoke_runtime_catalog)
    g.add_node("closure_check",                closure_check)
    g.add_node("bgsave_decision",              bgsave_decision)
    g.add_node("emit_run_report",              emit_run_report)

    g.add_node("interrupt_preflight",  _interrupt("preflight_failed"))
    g.add_node("interrupt_drift",      _interrupt("blocking_adapter_drift"))
    g.add_node("interrupt_resume",     _interrupt("resume_decision_required"))
    g.add_node("interrupt_budget",     _interrupt("budget_exceeded_mid_run"))
    g.add_node("interrupt_closure",    _interrupt("closure_below_target"))

    # entry: dispatch preflight checks in parallel
    g.set_conditional_entry_point(preflight_dispatch, ["preflight_one"])
    g.add_edge("preflight_one",        "preflight_aggregate")
    g.add_conditional_edges("preflight_aggregate", _after_preflight, {
        "adapter_readiness_dispatch": "adapter_readiness_one",   # via dispatcher
        "interrupt_preflight":        "interrupt_preflight",
    })

    g.add_conditional_edges("adapter_readiness_one", lambda s: "adapter_readiness_aggregate",
                            {"adapter_readiness_aggregate": "adapter_readiness_aggregate"})
    g.add_conditional_edges("adapter_readiness_aggregate", _after_readiness, {
        "estimate_budget":   "estimate_budget",
        "interrupt_drift":   "interrupt_drift",
    })

    g.add_edge("estimate_budget",        "decide_resume_or_fresh")
    g.add_conditional_edges("decide_resume_or_fresh", _after_resume, {
        "invoke_runtime_catalog": "invoke_runtime_catalog",
        "interrupt_resume":       "interrupt_resume",
    })

    g.add_conditional_edges("invoke_runtime_catalog", _after_runtime, {
        "closure_check":     "closure_check",
        "interrupt_budget":  "interrupt_budget",
        "emit_run_report":   "emit_run_report",
    })

    g.add_conditional_edges("closure_check", _after_closure, {
        "bgsave_decision":   "bgsave_decision",
        "interrupt_closure": "interrupt_closure",
    })

    g.add_edge("bgsave_decision",      "emit_run_report")
    g.add_edge("interrupt_preflight",  "emit_run_report")
    g.add_edge("interrupt_drift",      "emit_run_report")
    g.add_edge("interrupt_resume",     "emit_run_report")
    g.add_edge("interrupt_budget",     "emit_run_report")
    g.add_edge("interrupt_closure",    "emit_run_report")
    g.add_edge("emit_run_report",      END)

    return g
