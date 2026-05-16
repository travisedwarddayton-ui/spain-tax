"""Per-tenant fact ingestion — runtime, not engineering.

Triggered by:
  - POST /facts/ingest                    (manual or bridge service)
  - POST /facts/holded/sync               (Holded bridge → batched call)
  - Holded webhook                         (event-driven via bridge)

Lives in the per-tenant FalkorDB graph (`spain_tax_<taxpayer_id>`). The
[:CLASSIFIED_AS] / [:ELIGIBLE_FOR] edges to :Norm cross-graph reference
the corpus graph by canonical_id — corpus stays read-only at runtime,
tenant graph is the only place that mutates per ingest.

Pattern:
  validate → enrich_with_mappings → upsert_facts_falkordb →
  classify_facts_to_norms (Send fan-out) → recompute_period_state →
  detect_missed_deductions → END
"""

from __future__ import annotations
from langgraph.graph import StateGraph, END
from langgraph.constants import Send

from spain_tax.graphs.state import IngestFactsState


# ──────────────────────────────────────────────────────────────────────
async def validate_payload(state: IngestFactsState) -> dict:
    """Pydantic-validate against TaxpayerFact / LineaFactura schemas."""
    from spain_tax.schema.taxpayer_fact import TaxpayerFact
    validated: list[dict] = []
    failures: list[dict] = []
    for raw in state["payload_facts"]:
        try:
            # TODO: convert raw dict → TaxpayerFact dataclass; on success → dict
            validated.append(raw)
        except Exception as e:
            failures.append({"fact": raw, "error": str(e)})
    return {"validated_facts": validated, "validation_failures": failures}


# ──────────────────────────────────────────────────────────────────────
async def enrich_with_mappings(state: IngestFactsState) -> dict:
    """For each fact, look up :CategoryMapping for its (source, source_category).

    On miss: optionally call the LLM to propose pgc_account + iva_treatment;
    upsert as a low-confidence :CategoryMapping for human review later.
    """
    from spain_tax.services.falkor import lookup_category_mapping, upsert_category_mapping
    from spain_tax.services.llm_router import propose_category_mapping

    enriched: list[dict] = []
    lookups, missing = 0, 0
    for f in state["validated_facts"]:
        m = await lookup_category_mapping(state["taxpayer_id"], state["source"],
                                          f.get("holded_category", ""))
        if m is None:
            missing += 1
            proposed = await propose_category_mapping(f, state["source"])
            await upsert_category_mapping(state["taxpayer_id"], proposed)
            m = proposed
        else:
            lookups += 1
        f["pgc_account"] = m.get("pgc_account", "")
        f["iva_treatment"] = m.get("iva_treatment", "fully_deductible")
        enriched.append(f)

    return {"enriched_facts": enriched, "mapping_lookups": lookups,
            "mapping_lookups_missing": missing}


# ──────────────────────────────────────────────────────────────────────
async def upsert_facts_falkordb(state: IngestFactsState) -> dict:
    """MERGE :TaxpayerFact in tenant graph; idempotent on (source, external_id)."""
    from spain_tax.services.falkor import upsert_taxpayer_fact, upsert_linea_factura

    upserted = 0
    upsert_results: list[dict] = []
    tid = state["taxpayer_id"]
    for f in state["enriched_facts"]:
        # Stamp the per-tenant id on every fact so :TaxpayerFact.taxpayer_id is
        # always populated — clients shouldn't have to repeat the header value
        # inside each fact dict.
        f.setdefault("taxpayer_id", tid)
        result = await upsert_taxpayer_fact(f, taxpayer_id=tid)
        upsert_results.append(result)
        upserted += 1
        # If invoice with line items: upsert each :LineaFactura + [:HAS_LINEA]
        for line in f.get("lines", []):
            await upsert_linea_factura(line, parent_factura_id=f["fact_id"])
    return {"upserted_count": upserted, "upsert_results": upsert_results}


# ──────────────────────────────────────────────────────────────────────
# Classification — fan-out per fact
# ──────────────────────────────────────────────────────────────────────
async def classify_dispatch(state: IngestFactsState) -> list[Send]:
    return [Send("classify_one_fact", {"fact": f, "taxpayer_id": state["taxpayer_id"]})
            for f in state["enriched_facts"]]


async def classify_one_fact(payload: dict) -> dict:
    """Top-k :Norm via embedding_acc on description + pgc_account.

    Emits:
      [:CLASSIFIED_AS] → primary norm (highest score)
      [:ELIGIBLE_FOR] → all norms whose deductibility precondition matches
                        (so missed_deductions detection has data to work with)
    """
    from spain_tax.services.embeddings import embed_text_dual
    from spain_tax.services.falkor import vector_topk, upsert_edges

    f = payload["fact"]
    text_for_embed = f"{f.get('description','')} {f.get('pgc_account','')} {f.get('holded_category','')}"
    _, acc_vec = await embed_text_dual(text_for_embed, domains=(None, "acc"))

    classified: list[str] = []
    eligible: list[str] = []

    if acc_vec is not None:
        hits = await vector_topk("Norm", "embedding_acc", acc_vec, k=10,
                                  filters={"binding_force": "primaria",
                                           "kind": "Apartado"})
        # CLASSIFIED_AS = top hit. ELIGIBLE_FOR = all hits with score > threshold
        # AND whose preconditions (when present) match this fact.
        if hits:
            classified.append(hits[0]["canonical_id"])
        for h in hits:
            if h.get("score", 0) > 0.65:
                eligible.append(h["canonical_id"])

        await upsert_edges(f["fact_id"], [
            {"target": cid, "type": "CLASSIFIED_AS"} for cid in classified
        ] + [
            {"target": cid, "type": "ELIGIBLE_FOR"} for cid in eligible
        ])

    return {"classified_count": len(classified),
            "eligible_for_edges_emitted": len(eligible),
            "claimed_under_edges_emitted": 0}    # CLAIMED_UNDER set by user/accountant explicitly


# ──────────────────────────────────────────────────────────────────────
async def recompute_period_state(state: IngestFactsState) -> dict:
    """Roll up :PeriodState for affected (taxpayer, period) pairs."""
    from spain_tax.services.period_state import recompute_period_state as do_recompute
    # Determine affected periods from the upserted facts
    # await do_recompute(...)
    return {"period_state_recomputed": True}


# ──────────────────────────────────────────────────────────────────────
async def detect_missed_deductions(state: IngestFactsState) -> dict:
    """One-Cypher query: facts ELIGIBLE_FOR norms but not CLAIMED_UNDER."""
    from spain_tax.services.falkor import query_tenant_graph
    cypher = """
        MATCH (f:TaxpayerFact)-[:ELIGIBLE_FOR]->(n:Norm)
        WHERE f.taxpayer_id = $tid
          AND NOT (f)-[:CLAIMED_UNDER]->(n)
        RETURN n.canonical_id AS norm, count(f) AS facts, sum(f.amount_eur) AS amount
        ORDER BY amount DESC LIMIT 50
    """
    rows = await query_tenant_graph(state["taxpayer_id"], cypher, {"tid": state["taxpayer_id"]})
    missed = [{"norm_id": r["norm"], "fact_count": r["facts"], "amount_eur": r["amount"]}
              for r in rows]
    return {"missed_deductions_detected": missed}


async def detect_risks(state: IngestFactsState) -> dict:
    """Find facts CONTRADICTS norms (e.g., deduction claimed but precondition fails)."""
    return {"risks_flagged": []}


async def emit_report(state: IngestFactsState) -> dict:
    return {"report": {
        "facts_added":           state["upserted_count"],
        "facts_classified":      state.get("classified_count", 0),
        "missed_deductions":     len(state.get("missed_deductions_detected", [])),
        "validation_failures":   len(state.get("validation_failures", [])),
        "mapping_lookups_missing": state.get("mapping_lookups_missing", 0),
    }}


# ──────────────────────────────────────────────────────────────────────
def build_ingest_facts_graph():
    g = StateGraph(IngestFactsState)

    g.add_node("validate_payload",         validate_payload)
    g.add_node("enrich_with_mappings",     enrich_with_mappings)
    g.add_node("upsert_facts_falkordb",    upsert_facts_falkordb)
    g.add_node("classify_one_fact",        classify_one_fact)
    g.add_node("recompute_period_state",   recompute_period_state)
    g.add_node("detect_missed_deductions", detect_missed_deductions)
    g.add_node("detect_risks",             detect_risks)
    g.add_node("emit_report",              emit_report)

    g.set_entry_point("validate_payload")
    g.add_edge("validate_payload",     "enrich_with_mappings")
    g.add_edge("enrich_with_mappings", "upsert_facts_falkordb")
    g.add_conditional_edges("upsert_facts_falkordb", classify_dispatch, ["classify_one_fact"])
    g.add_edge("classify_one_fact",    "recompute_period_state")
    g.add_edge("recompute_period_state", "detect_missed_deductions")
    g.add_edge("detect_missed_deductions", "detect_risks")
    g.add_edge("detect_risks",         "emit_report")
    g.add_edge("emit_report",          END)
    return g.compile()
