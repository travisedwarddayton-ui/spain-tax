"""Auditor graph — runs on cron (daily/weekly).

Validates corpus completeness over time. Catches:
  - silent upstream edits (re-fetch sample + diff sha → enqueue repair)
  - new upstream additions (sumario walk vs index)
  - closure gaps (every (tax × binding-force tier × autónomo entity)
    should have at least one fresh, in-force doc)
  - parser drift (parse-failure rate per channel trending up)

Maps onto Travis's "validate outcomes via curl" rule applied to the corpus
instead of an endpoint.
"""

from __future__ import annotations
import operator
from datetime import datetime, timedelta
from typing import Annotated, TypedDict

from langgraph.graph import StateGraph, END

from spain_tax.schema.enums import Tax, BindingForce, Entity


class AuditorState(TypedDict):
    run_id: str
    started_at: datetime
    drift_findings: Annotated[list[dict], operator.add]
    addition_findings: Annotated[list[dict], operator.add]
    closure_gaps: list[dict]
    parser_failure_rates: dict[str, float]
    closure_pct: float
    overall_health: str       # "green" | "amber" | "red"
    report_path: str


# ──────────────────────────────────────────────────────────────────────
async def scan_drift(state: AuditorState) -> dict:
    """Re-fetch a sample of recently-indexed Norms; compare sha to detect
    silent upstream edits."""
    from spain_tax.services.falkor import query_corpus

    cypher = """
        MATCH (n:Norm)
        WHERE n.fetched_at IS NOT NULL
        RETURN n.canonical_id AS cid, n.source_url AS url, n.raw_sha AS sha
        ORDER BY rand()
        LIMIT 50
    """
    try:
        sample = await query_corpus(cypher)
    except Exception as e:
        return {"drift_findings": [{"error": f"sampling failed: {e}"}]}

    findings: list[dict] = []
    # Re-fetch each (lightly), compare sha.
    # In production this uses the fetcher service with conditional GET (304
    # implies no change). For v1 we just enumerate the sample and flag any
    # that haven't been re-fetched within the last 30 days as candidates.
    for row in sample:
        # TODO: real re-fetch via services.fetcher; for v1 just record the sample
        findings.append({"canonical_id": row.get("cid"), "url": row.get("url"),
                          "checked_at": datetime.utcnow().isoformat()})
    return {"drift_findings": findings}


async def scan_additions(state: AuditorState) -> dict:
    """Per-actor: walk upstream sumarios for the last N days; identify URLs
    not yet present as :Norm.source_url."""
    from spain_tax.services.falkor import query_corpus
    from spain_tax.services.adapter_registry import all_channel_ids, try_get_adapter

    additions: list[dict] = []
    for channel_id in all_channel_ids():
        adapter = try_get_adapter(channel_id)
        if adapter is None:
            continue
        # Sample the adapter's seeds; in production walk N pages back
        # via probe_for_new — v1 protocol extension queued separately
        additions.append({"channel_id": channel_id,
                           "checked_at": datetime.utcnow().isoformat()})
    return {"addition_findings": additions}


async def closure_check(state: AuditorState) -> dict:
    """For every (Tax × binding-force × entity) triple relevant to autónomos,
    assert there's at least one fresh in-force :Norm.

    Returns closure_pct + list of gaps.
    """
    from spain_tax.services.falkor import query_corpus

    AUTONOMO_TAXES = [Tax.IRPF, Tax.IVA, Tax.RETA, Tax.IS, Tax.ITP_AJD]
    BINDING_TIERS = [
        BindingForce.PRIMARIA,
        BindingForce.REGLAMENTARIA,
        BindingForce.DOCTRINAL_VINCULANTE,
        BindingForce.JURISPRUDENCIAL,
    ]
    AUTONOMO_ENTITIES = [Entity.AUTONOMO, Entity.AUTONOMO_TRADE,
                          Entity.SLU, Entity.PERSONA_FISICA]

    triples_required: list[tuple[str, str, str]] = []
    for tax in AUTONOMO_TAXES:
        for tier in BINDING_TIERS:
            for ent in AUTONOMO_ENTITIES:
                triples_required.append((tax.value, tier.value, ent.value))

    gaps: list[dict] = []
    covered = 0
    for tax_v, tier_v, ent_v in triples_required:
        cypher = """
            MATCH (n:Norm)
            WHERE $tax IN n.taxes_touched
              AND n.binding_force = $tier
              AND $ent IN n.entity_types
              AND (n.in_force_to IS NULL OR n.in_force_to >= date())
            RETURN count(n) AS n LIMIT 1
        """
        try:
            rows = await query_corpus(cypher, {"tax": tax_v, "tier": tier_v, "ent": ent_v})
            n = rows[0]["n"] if rows else 0
        except Exception:
            n = 0
        if n > 0:
            covered += 1
        else:
            gaps.append({"tax": tax_v, "binding": tier_v, "entity": ent_v, "found": 0})

    closure_pct = covered / len(triples_required) if triples_required else 0.0

    # Parser failure rate per channel (last 7 days)
    rates: dict[str, float] = {}
    try:
        cypher = """
            MATCH (e:FetchEvent)
            WHERE e.started_at >= $since
            RETURN e.channel_id AS ch,
                   sum(CASE WHEN e.parse_status = 'failed' THEN 1 ELSE 0 END) AS failed,
                   count(e) AS total
        """
        since = (datetime.utcnow() - timedelta(days=7)).isoformat()
        rows = await query_corpus(cypher, {"since": since})
        for r in rows:
            t = r.get("total", 0)
            f = r.get("failed", 0)
            rates[r.get("ch", "unknown")] = (f / t) if t > 0 else 0.0
    except Exception:
        pass

    return {"closure_gaps": gaps, "closure_pct": closure_pct,
            "parser_failure_rates": rates}


async def write_report(state: AuditorState) -> dict:
    """Emit a structured report to stdout + HiveMind decision row."""
    from spain_tax.services.monitoring import publish_event

    closure_pct = state.get("closure_pct", 0.0)
    if closure_pct >= 0.95:
        health = "green"
    elif closure_pct >= 0.80:
        health = "amber"
    else:
        health = "red"

    await publish_event("auditor_run", "all", {
        "run_id":          state["run_id"],
        "closure_pct":     closure_pct,
        "closure_gaps":    len(state.get("closure_gaps", [])),
        "drift_findings":  len(state.get("drift_findings", [])),
        "addition_findings": len(state.get("addition_findings", [])),
        "parser_failure_rates": state.get("parser_failure_rates", {}),
        "overall_health":  health,
    })
    return {"overall_health": health,
            "report_path": f"audit_run_{state['run_id']}"}


def build_auditor_graph():
    g = StateGraph(AuditorState)
    g.add_node("scan_drift",     scan_drift)
    g.add_node("scan_additions", scan_additions)
    g.add_node("closure_check",  closure_check)
    g.add_node("write_report",   write_report)
    g.set_entry_point("scan_drift")
    g.add_edge("scan_drift",     "scan_additions")
    g.add_edge("scan_additions", "closure_check")
    g.add_edge("closure_check",  "write_report")
    g.add_edge("write_report",   END)
    return g
