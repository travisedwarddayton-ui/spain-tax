"""Runtime FastAPI surface — :8080.

Endpoints:
  POST /retrieve        — RAG over corpus (vector top-k + citation expand + optional synth)
  POST /optimise        — invoke optimise_graph for a taxpayer
  POST /facts/ingest    — push :TaxpayerFact subgraph (per-tenant)
  POST /tenants         — provision a new tenant graph (clone corpus + DDL)
  GET  /healthz         — liveness
  GET  /manifest        — what this container was built with

Exceptions are surfaced as JSON; never raise to the framework.
"""

from __future__ import annotations
import asyncio
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, Field


app = FastAPI(
    title="Spain Tax/Accounting RAG",
    version="0.1.0",
    description=(
        "Endpoint surface for the Spanish tax/accounting deduction ontology "
        "(46 :Deduction · 11,474 :Norm · 62 :Lever · REAF/AECE/AEAT-anchored "
        "fiscal review)."
    ),
    docs_url="/docs",         # Swagger UI — clickable explorer
    redoc_url="/redoc",       # alternative renderer
    openapi_url="/openapi.json",
)


@app.get("/", include_in_schema=False)
async def root():
    """Friendly landing — sends browsers to the docs explorer."""
    return RedirectResponse(url="/docs", status_code=307)


# ──────────────────────────────────────────────────────────────────────
# /retrieve
# ──────────────────────────────────────────────────────────────────────
class RetrieveRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)
    audience: str = Field("autonomo", description="'autonomo' | 'accountant'")
    top_k: int = Field(5, ge=1, le=50)
    expand_citations_depth: int = Field(1, ge=0, le=3)
    embedding_space: str = Field("auto", description="'auto' | 'law' | 'acc' | 'fused'")
    autonomo_relevance_min: float = Field(0.0, ge=0.0, le=1.0)
    binding_force_filter: Optional[list[str]] = None
    taxes_filter: Optional[list[str]] = None
    synthesize: bool = False                # call /v1/chat synth on results


class RetrieveHit(BaseModel):
    canonical_id: str
    title: str = ""
    binding_force: str = ""    # empty for :Articulo / :Apartado sub-nodes
    actor_organism: str = ""   # only present on parent :Norm
    snippet: str = ""
    score: float = 0.0
    cited_chain: list[dict] = []


class RetrieveResponse(BaseModel):
    query: str
    domain_routed: str                       # which embedding space the router picked
    hits: list[RetrieveHit]
    audience_summary: Optional[str] = None
    elapsed_ms: int = 0


@app.post("/retrieve", response_model=RetrieveResponse)
async def retrieve(req: RetrieveRequest):
    """RAG: route → embed → top-k → expand citations → (optional) synth."""
    from spain_tax.services.llm_router import route_query_domain
    from spain_tax.services.embeddings import embed_query
    from spain_tax.services.falkor import vector_topk, query_corpus
    from spain_tax.services.llm_synth import synthesize as synth_call

    started = datetime.utcnow()

    # 1. Route domain
    if req.embedding_space == "auto":
        domain = await route_query_domain(req.query)
    else:
        domain = req.embedding_space

    # 2. Embed query in chosen space (or both for 'fused')
    spaces = ["law", "acc"] if domain in ("both", "fused") else [domain]
    candidate_hits: dict[str, dict] = {}        # canonical_id → best hit

    for space in spaces:
        vec = await embed_query(req.query, domain=space)
        if vec is None:
            continue

        # Build filters
        filters: dict = {}
        if req.binding_force_filter:
            filters["binding_force"] = req.binding_force_filter[0]   # FalkorDB equality
        # autonomo_relevance and taxes need WHERE-side filtering — handled below.

        embedding_field = "embedding_law" if space == "law" else "embedding_acc"
        rows = await vector_topk(
            label="Norm",
            embedding_field=embedding_field,
            query_vec=vec,
            k=req.top_k * 2,                 # over-fetch for post-filtering
            filters=filters,
        )
        for r in rows:
            cid = r.get("canonical_id")
            if not cid:
                continue
            existing = candidate_hits.get(cid)
            if existing is None or r.get("score", 0) > existing.get("score", 0):
                candidate_hits[cid] = r

    # 3. Post-filter (taxes + autonomo_relevance) and expand citations
    final_hits: list[dict] = []
    for cid, hit in candidate_hits.items():
        meta = await _fetch_norm_meta(cid)
        if not meta:
            continue
        if req.autonomo_relevance_min > 0 and meta.get("autonomo_relevance", 0) < req.autonomo_relevance_min:
            continue
        if req.taxes_filter:
            tt = set(meta.get("taxes_touched") or [])
            if not (set(req.taxes_filter) & tt):
                continue

        chain = []
        if req.expand_citations_depth > 0:
            chain = await _expand_citations(cid, req.expand_citations_depth)

        # Coerce None → "" defensively. Article sub-nodes (:Articulo,
        # :Apartado) don't carry binding_force/actor_organism — those are
        # on the parent :Norm. Pydantic str fields don't accept None.
        final_hits.append({
            "canonical_id":    cid,
            "title":           meta.get("title") or "",
            "binding_force":   meta.get("binding_force") or "",
            "actor_organism":  meta.get("actor_organism") or "",
            "snippet":         (meta.get("body_md") or "")[:600],
            "score":           hit.get("score", 0.0),
            "cited_chain":     chain,
        })

    final_hits.sort(key=lambda h: h["score"], reverse=True)
    final_hits = final_hits[:req.top_k]

    # 4. Optional synthesis
    audience_summary = None
    if req.synthesize and final_hits:
        try:
            audience_summary = await synth_call(
                ranked=[{
                    "lever_id": h["canonical_id"],
                    "delta_quota_eur": 0.0,
                    "citations": [h["canonical_id"]],
                } for h in final_hits],
                audience=req.audience,
                period_year=datetime.utcnow().year,
            )
        except Exception as e:
            audience_summary = f"[synth failed: {type(e).__name__}]"

    elapsed_ms = int((datetime.utcnow() - started).total_seconds() * 1000)
    return RetrieveResponse(
        query=req.query,
        domain_routed=domain,
        hits=[RetrieveHit(**h) for h in final_hits],
        audience_summary=audience_summary,
        elapsed_ms=elapsed_ms,
    )


async def _fetch_norm_meta(canonical_id: str) -> dict:
    from spain_tax.services.falkor import query_corpus
    cypher = """
        MATCH (n:Norm {canonical_id: $cid})
        RETURN n.title AS title, n.body_md AS body_md, n.binding_force AS binding_force,
               n.actor_organism AS actor_organism, n.taxes_touched AS taxes_touched,
               n.autonomo_relevance AS autonomo_relevance,
               n.accountant_relevance AS accountant_relevance
        LIMIT 1
    """
    rows = await query_corpus(cypher, {"cid": canonical_id})
    return rows[0] if rows else {}


async def _expand_citations(canonical_id: str, depth: int) -> list[dict]:
    """Walk [:CITES|:MODIFIES|:RESOLVES|:IMPLEMENTS] outward N hops."""
    from spain_tax.services.falkor import query_corpus
    cypher = f"""
        MATCH (n:Norm {{canonical_id: $cid}})-[r:CITES|MODIFIES|RESOLVES|IMPLEMENTS|CONTABLE_PARA*1..{depth}]->(m:Norm)
        RETURN DISTINCT m.canonical_id AS id, type(last(r)) AS rel, m.title AS title
        LIMIT 20
    """
    try:
        return await query_corpus(cypher, {"cid": canonical_id})
    except Exception:
        return []


# ──────────────────────────────────────────────────────────────────────
# /optimise
# ──────────────────────────────────────────────────────────────────────
class OptimiseRequest(BaseModel):
    period_year: int = Field(..., ge=2018, le=2100)
    period_quarter: Optional[int] = Field(None, ge=1, le=4)
    audience: str = Field("accountant", description="'autonomo' | 'accountant'")


@app.post("/optimise")
async def optimise(req: OptimiseRequest, x_taxpayer_id: str = Header(...)):
    """Run optimise_graph against the tenant's graph, return ranked levers."""
    if not x_taxpayer_id:
        raise HTTPException(status_code=401, detail="X-Taxpayer-Id required")
    try:
        from spain_tax.graphs.optimise_graph import build_optimise_graph
        graph = build_optimise_graph()
        # 60s hard timeout so a stuck node (e.g. vLLM downtime, embedding
        # load contention) doesn't hang the request indefinitely.
        result = await asyncio.wait_for(
            graph.ainvoke({
                "taxpayer_id":     x_taxpayer_id,
                "period_year":     req.period_year,
                "period_quarter":  req.period_quarter,
                "audience":        req.audience,
                "facts_loaded":    0,
                "facts_classified":0,
                "levers_candidate":[],
                "levers_evaluated":[],
                "ranked":          [],
                "answer_md":       None,
            }),
            timeout=60.0,
        )
        return {
            "taxpayer_id": x_taxpayer_id,
            "ranked": result.get("ranked", []),
            "answer_md": result.get("answer_md"),
        }
    except asyncio.TimeoutError:
        raise HTTPException(status_code=504, detail="optimise exceeded 60s timeout")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"optimise failed: {type(e).__name__}: {e}")


# ──────────────────────────────────────────────────────────────────────
# /revision-fiscal — full 7-phase methodology review
# Anchors: REAF + AECE + AEAT Manual Práctico.
# Replaces the earlier /missing-deductions endpoint (deprecated).
# ──────────────────────────────────────────────────────────────────────
class RevisionFiscalRequest(BaseModel):
    period_year: int = Field(..., ge=2018, le=2100)
    period_quarter: Optional[int] = Field(None, ge=1, le=4)
    audience: str = Field("autonomo", description="'autonomo' | 'accountant'")
    materiality_threshold_eur: float = Field(25.0, ge=0)
    language: str = Field("es", description="'es' | 'ca' | 'en'")


@app.post("/revision-fiscal")
async def revision_fiscal(req: RevisionFiscalRequest,
                            x_taxpayer_id: str = Header(...)):
    """Realiza una revisión fiscal completa siguiendo las 7 fases
    estándar: cierre contable → ajustes → modelos → conceptos REAF →
    cruce informativas → análisis CNAE → informe. Returns
    {informe_md, informe_json} ready for rendering."""
    if not x_taxpayer_id:
        raise HTTPException(status_code=401, detail="X-Taxpayer-Id required")
    try:
        from spain_tax.graphs.tax_review_graph import run_tax_review
        result = await run_tax_review(
            taxpayer_id=x_taxpayer_id,
            period_year=req.period_year,
            period_quarter=req.period_quarter,
            audience=req.audience,
            materiality_threshold_eur=req.materiality_threshold_eur,
            language=req.language,
        )
        return result
    except Exception as e:
        raise HTTPException(status_code=500,
                              detail=f"revision-fiscal failed: {type(e).__name__}: {e}")


# ──────────────────────────────────────────────────────────────────────
# /facts/ingest
# ──────────────────────────────────────────────────────────────────────
@app.post("/facts/ingest")
async def facts_ingest(facts: list[dict], x_taxpayer_id: str = Header(...)):
    """Push :TaxpayerFact subgraph for a taxpayer; runs ingest_facts_graph."""
    if not x_taxpayer_id:
        raise HTTPException(status_code=401, detail="X-Taxpayer-Id required")
    try:
        from spain_tax.graphs.ingest_facts_graph import build_ingest_facts_graph
        graph = build_ingest_facts_graph()
        # Determine source from first fact (or default to manual)
        source = facts[0].get("source", "manual") if facts else "manual"
        result = await graph.ainvoke({
            "taxpayer_id":          x_taxpayer_id,
            "source":               source,
            "payload_facts":        facts,
            "payload_count":        len(facts),
            "validated_facts":      [],
            "validation_failures":  [],
            "mapping_lookups":      0,
            "mapping_lookups_missing": 0,
            "enriched_facts":       [],
            "upsert_results":       [],
            "upserted_count":       0,
            "classified_count":     0,
            "eligible_for_edges_emitted": 0,
            "claimed_under_edges_emitted": 0,
            "period_state_recomputed": False,
            "missed_deductions_detected": [],
            "risks_flagged":        [],
            "report":               None,
        })
        return result.get("report") or {"accepted": len(facts)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"ingest failed: {type(e).__name__}: {e}")


# ──────────────────────────────────────────────────────────────────────
# /tenants
# ──────────────────────────────────────────────────────────────────────
class TenantRequest(BaseModel):
    taxpayer_id: str = Field(..., min_length=1, max_length=128)
    nif: str = Field("", max_length=20)
    display_name: str = Field("")
    fiscal_residence_ccaa: str = Field("MAD")
    entity_type: str = Field("autonomo")
    iae_codes: list[str] = []
    regimen_irpf: str = "estim_directa"
    regimen_iva: str = "general"
    autonomo_relevance_min: float = 0.4


@app.post("/tenants")
async def provision_tenant(req: TenantRequest):
    """Create a new tenant graph: apply DDL + clone autónomo-relevant slice."""
    try:
        from spain_tax.services.falkor import provision_tenant_graph, query
        from spain_tax.services.falkor import tenant_graph_name
        from spain_tax.schema.taxpayer_fact import Taxpayer

        result = await provision_tenant_graph(req.taxpayer_id, req.autonomo_relevance_min)

        taxpayer = Taxpayer(
            taxpayer_id=req.taxpayer_id,
            nif=req.nif,
            display_name=req.display_name,
            fiscal_residence_ccaa=req.fiscal_residence_ccaa,
            entity_type=req.entity_type,
            iae_codes=tuple(req.iae_codes),
            regimen_irpf=req.regimen_irpf,
            regimen_iva=req.regimen_iva,
            onboarded_at=datetime.utcnow(),
        )
        await query(tenant_graph_name(req.taxpayer_id),
                    "MERGE (t:Taxpayer {taxpayer_id: $tid}) SET t += $props",
                    {"tid": req.taxpayer_id, "props": taxpayer.to_cypher_props()})

        return {"taxpayer_id": req.taxpayer_id, "provisioning": result}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"provision failed: {type(e).__name__}: {e}")


# ──────────────────────────────────────────────────────────────────────
# /healthz
# ──────────────────────────────────────────────────────────────────────
@app.get("/healthz")
async def healthz():
    """Returns ok if FalkorDB reachable."""
    from spain_tax.services.falkor import query_corpus
    try:
        await query_corpus("MATCH (n) RETURN count(n) AS n LIMIT 1")
        return {"status": "ok", "ts": datetime.utcnow().isoformat()}
    except Exception as e:
        return {"status": "degraded", "ts": datetime.utcnow().isoformat(),
                "detail": f"{type(e).__name__}: {e}"}


# ──────────────────────────────────────────────────────────────────────
# /manifest
# ──────────────────────────────────────────────────────────────────────
MANIFEST_PATH = "/opt/spain-tax/manifest.json"


@app.get("/manifest")
async def manifest():
    """What this container was built with: actors crawled, doc count,
    parser versions, build timestamp."""
    try:
        if Path(MANIFEST_PATH).exists():
            return json.loads(Path(MANIFEST_PATH).read_text(encoding="utf-8"))
    except Exception:
        pass
    # Fallback: inspect FalkorDB for the live state
    try:
        from spain_tax.services.falkor import query_corpus
        rows = await query_corpus(
            "MATCH (n:Norm) RETURN count(n) AS n, "
            "collect(DISTINCT n.actor_organism)[0..10] AS actors LIMIT 1"
        )
        if rows:
            return {"built_at": None, "doc_count": rows[0].get("n", 0),
                    "actors_sample": rows[0].get("actors", []),
                    "parser_versions": {}, "live": True}
    except Exception as e:
        return {"error": f"{type(e).__name__}: {e}"}
    return {"built_at": None, "doc_count": 0, "actors": [], "parser_versions": {}}
