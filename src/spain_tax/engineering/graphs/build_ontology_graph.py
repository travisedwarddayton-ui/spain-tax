"""Build the :Deduction ontology + operationalise it as executable :Lever.

LangGraph topology — five phases, each is a barrier:

  PHASE A — Seed
      load_seed_yaml → persist_seed_catalog → snapshot_coverage_before

  PHASE B — Chunk PDFs and retrieve candidates per chunk
      select_source_pdfs ─┬─Send─► chunk_one_pdf (×N pdfs)
                          ↓
                   collect_chunks
                          ↓
                   retrieve_dispatch ─Send─► retrieve_one_chunk (×M chunks)
                          ↓
                   await_retrieval

  PHASE C — LLM enrichment (Qwen 14B via vLLM) — retrieval-augmented
      enrich_dispatch ─Send─► enrich_one_chunk (×M, capped concurrency)
                          ↓
                   validate_dispatch ─Send─► validate_one_decision (×K specs)
                          ↓
                   persist_decisions

  PHASE D — Operationalise
      operationalise_dispatch ─Send─► autogen_lever_for_one (×L deductions)
                          ↓
                   collect_levers

  PHASE E — Snapshot + report
      snapshot_coverage_after → write_report → END

Trust contracts (every spec gets each check; rejections are surfaced):
  - extract: schema-enforced via vLLM guided JSON (response_format)
  - validate: V1-V8 in deduction_validators (canonical_id grammar,
    enum membership, citations exist in :Norm, attribute slugs known,
    parent exists, scope vocab, duplicate flag)
  - persist: MERGE (idempotent) + CITES/EXTRACTED_FROM/SUBSUMES edges
  - operationalise: only emit :Lever when formula_template is complete
    (lever_autogen._is_template_complete)

Why this beats blind extraction:
  - LLM picks from a candidate list rather than inventing canonical_ids
    → near-zero slug hallucination
  - The seed YAML is the source of truth for the canonical universe;
    the LLM updates amounts/citations, doesn't reinvent taxonomy
  - Every persisted :Deduction whose formula is filled in gets a
    matching :Lever automatically, so the optimise_graph can score it
"""

from __future__ import annotations
import asyncio
import json
import os
import uuid
from datetime import datetime
from typing import Optional

from langgraph.graph import StateGraph, END
from langgraph.constants import Send

from spain_tax.graphs.state import (
    OntologyBuildState, ChunkRecord, RawSpec, ValidatedSpec,
    RejectedSpec, CoverageSnapshot, CandidateMatch, SeedRecord,
    OperationalisedLever,
)


# ── Concurrency bounds ────────────────────────────────────────────────
# Qwen 14B on a single GPU peaks around 6-10 concurrent requests; bound
# tighter than the LangGraph natural fan-out width.
_VLLM_SEM     = asyncio.Semaphore(int(os.environ.get("ONTOLOGY_VLLM_CONCURRENCY", "6")))
_VALIDATE_SEM = asyncio.Semaphore(int(os.environ.get("ONTOLOGY_VALIDATE_CONCURRENCY", "16")))
_PDF_SEM      = asyncio.Semaphore(int(os.environ.get("ONTOLOGY_PDF_CONCURRENCY", "4")))
_DEFAULT_TOP_K = int(os.environ.get("ONTOLOGY_RETRIEVAL_TOP_K", "12"))


# ═════════════════════════════════════════════════════════════════════
# PHASE A — Seed
# ═════════════════════════════════════════════════════════════════════
async def load_seed_yaml(state: OntologyBuildState) -> dict:
    """Parse the curated YAML into typed SeedRecord rows held on state."""
    from spain_tax.services.deduction_seed_loader import load_seed_yaml as _load

    seeds_raw, meta = _load(state.get("seed_yaml_path") or None)
    seeds: list[SeedRecord] = []
    for s in seeds_raw:
        seeds.append(SeedRecord(
            canonical_id=s["canonical_id"],
            name=s["name"],
            tax=s["tax"],
            scope=s["scope"],
            formula_type=s["formula_type"],
            formula_template=s.get("formula_template", {}),
            description_es_template=s.get("description_es_template", ""),
            citation_anchors=s.get("citation_anchors", []),
            regime_scope=s.get("regime_scope", []),
            entity_scope=s.get("entity_scope", []),
            ccaa_scope=s.get("ccaa_scope", ["*"]),
            requires_attributes=s.get("requires_attributes", []),
            keywords_es=s.get("keywords_es", []),
        ))
    return {"seeds_loaded": seeds}


async def persist_seed_catalog(state: OntologyBuildState) -> dict:
    """MERGE all seed nodes; create CITES edges to anchor :Norm."""
    from spain_tax.services.deduction_seed_loader import persist_seed_only

    result = await persist_seed_only(state.get("seed_yaml_path") or None)
    # result has: loaded, persisted, citation_edges, missing_norms, seed_version
    return {
        "seeds_persisted": [s["canonical_id"] for s in state.get("seeds_loaded", [])],
        "_seed_meta": result,  # type: ignore[typeddict-item]
    }


# ═════════════════════════════════════════════════════════════════════
# PHASE B — Coverage snapshot, source selection, chunking, retrieval
# ═════════════════════════════════════════════════════════════════════
async def _take_coverage() -> CoverageSnapshot:
    from spain_tax.services.falkor import query_corpus
    total = (await query_corpus(
        "MATCH (d:Deduction) RETURN count(d) AS n"))[0]["n"] or 0
    with_lever = (await query_corpus(
        "MATCH (d:Deduction)<-[:IMPLEMENTS]-(:Lever) RETURN count(DISTINCT d) AS n"
    ))[0]["n"] or 0
    by_tax_rows = await query_corpus(
        "MATCH (d:Deduction) RETURN d.tax AS tax, count(*) AS n")
    by_tax = {r["tax"]: r["n"] for r in by_tax_rows if r["tax"]}
    by_ccaa_rows = await query_corpus(
        """
        MATCH (d:Deduction)
        UNWIND coalesce(d.ccaa_scope, ['*']) AS c
        RETURN c AS ccaa, count(*) AS n
        """)
    by_ccaa = {r["ccaa"]: r["n"] for r in by_ccaa_rows if r["ccaa"]}
    return CoverageSnapshot(
        total_deductions=total,
        with_lever=with_lever,
        without_lever=total - with_lever,
        by_tax=by_tax,
        by_ccaa=by_ccaa,
    )


async def snapshot_coverage_before(state: OntologyBuildState) -> dict:
    return {"coverage_before": await _take_coverage()}


async def snapshot_coverage_after(state: OntologyBuildState) -> dict:
    return {"coverage_after": await _take_coverage()}


async def select_source_pdfs(state: OntologyBuildState) -> dict:
    """Resolve `source_filter` + `source_pdf_sha256s` → concrete PDFs."""
    from spain_tax.services.falkor import query_corpus

    explicit = state.get("source_pdf_sha256s") or []
    filt     = (state.get("source_filter") or "").strip()

    if explicit:
        rows = await query_corpus(
            """
            MATCH (p:PdfDoc) WHERE p.sha256 IN $shas
            RETURN p.sha256 AS sha, p.gs_uri AS uri, p.filename AS name
            """,
            {"shas": explicit},
        )
    elif filt:
        rows = await query_corpus(
            """
            MATCH (p:PdfDoc)
            WHERE  toLower(coalesce(p.filename,''))     CONTAINS toLower($f)
               OR  toLower(coalesce(p.source_label,'')) CONTAINS toLower($f)
               OR  toLower(coalesce(p.source_url,''))   CONTAINS toLower($f)
            RETURN p.sha256 AS sha, p.gs_uri AS uri, p.filename AS name
            """,
            {"f": filt},
        )
    else:
        rows = await query_corpus(
            """
            MATCH (p:PdfDoc) WHERE coalesce(p.body_chars, 0) > 1000
            RETURN p.sha256 AS sha, p.gs_uri AS uri, p.filename AS name
            """)
    pdfs = [{"sha256": r["sha"], "gs_uri": r["uri"], "filename": r["name"] or ""}
            for r in rows]
    return {"pdfs_to_process": pdfs}


def chunk_dispatch(state: OntologyBuildState) -> list[Send]:
    pdfs = state.get("pdfs_to_process", [])
    return [Send("chunk_one_pdf", {
        "sha256":        p["sha256"],
        "gs_uri":        p["gs_uri"],
        "filename":      p["filename"],
        "chunk_chars":   state.get("chunk_char_size") or 6000,
        "chunk_overlap": state.get("chunk_overlap")  or 400,
        "max_chunks":    int(os.environ.get("ONTOLOGY_MAX_CHUNKS_PER_PDF", "0")),
    }) for p in pdfs]


def _slice_chunks(text: str, size: int, overlap: int, max_chunks: int) -> list[tuple[int, int, str]]:
    if not text:
        return []
    out: list[tuple[int, int, str]] = []
    step = max(1, size - overlap)
    i = 0
    idx = 0
    n = len(text)
    while i < n:
        end = min(i + size, n)
        out.append((idx, i, text[i:end]))
        idx += 1
        i += step
        if max_chunks and idx >= max_chunks:
            break
    return out


def _extract_with_pymupdf(body: bytes) -> tuple[str, str]:
    """pymupdf (fitz) — 10-50× faster than pdfminer on the AEAT Manuales
    and far more robust on complex tables. Sync; called via to_thread.
    Returns (text, status) where status ∈ {'ok','empty','failed'}."""
    try:
        import pymupdf  # type: ignore
    except Exception:
        return "", "failed"
    try:
        doc = pymupdf.open(stream=body, filetype="pdf")
    except Exception:
        return "", "failed"
    parts: list[str] = []
    try:
        for page in doc:
            parts.append(page.get_text())
            if sum(len(p) for p in parts) > 600_000:  # 600K hard cap per PDF
                break
    finally:
        doc.close()
    text = "\n".join(parts)
    if not text or not text.strip():
        return "", "empty"
    return text, "ok"


async def chunk_one_pdf(payload: dict) -> dict:
    """Load full body text for one PDF and slice into ChunkRecord list.

    Fault-tolerant: any exception (timeout, parse error, GCS miss)
    returns empty chunks so a single bad PDF doesn't panic-abort the
    Pregel super-step.

    Caching: if :PdfDoc already has body_md_full stored (from a previous
    run), use it directly. Otherwise extract with pymupdf and CACHE the
    result on the node so the next run is instant."""
    from spain_tax.services.storage_gcs import get_blob_bytes
    from spain_tax.services.falkor import query_corpus

    sha = payload["sha256"]
    try:
        # 1. Try cache first
        rows = await query_corpus(
            "MATCH (p:PdfDoc {sha256: $sha}) RETURN p.body_md_full AS body, "
            "coalesce(p.body_chars_full, 0) AS chars",
            {"sha": sha},
        )
        cached = (rows[0].get("body") if rows else None) or ""
        if cached and len(cached) > 1000:
            text = cached
        else:
            # 2. Fetch + pymupdf extract under the PDF semaphore
            async with _PDF_SEM:
                body = await get_blob_bytes(payload["gs_uri"])
                if not body:
                    return {"chunks": []}
                try:
                    text, status = await asyncio.wait_for(
                        asyncio.to_thread(_extract_with_pymupdf, body),
                        timeout=90.0,
                    )
                except (asyncio.TimeoutError, Exception):
                    return {"chunks": []}
                if not text or status != "ok":
                    return {"chunks": []}

            # 3. Cache the body for next time (best-effort; not a blocker)
            try:
                await query_corpus(
                    """
                    MATCH (p:PdfDoc {sha256: $sha})
                    SET p.body_md_full   = $body,
                        p.body_chars_full = $chars,
                        p.body_md_full_extractor = 'pymupdf',
                        p.body_md_full_at = $ts
                    """,
                    {"sha": sha, "body": text[:600_000], "chars": len(text),
                     "ts": datetime.utcnow().isoformat(timespec="seconds")},
                )
            except Exception:
                pass

        slices = _slice_chunks(text, payload["chunk_chars"],
                                 payload["chunk_overlap"], payload["max_chunks"])
        return {"chunks": [
            ChunkRecord(
                pdf_sha256=sha,
                chunk_idx=idx,
                text=chunk_text,
                char_offset=off,
                source_url="",
                pdf_filename=payload["filename"],
            )
            for (idx, off, chunk_text) in slices
        ]}
    except Exception:
        # Belt-and-suspenders: nothing escapes this node
        return {"chunks": []}


# Barrier — just lets LangGraph collect the operator.add'd chunks
async def collect_chunks(state: OntologyBuildState) -> dict:
    return {}


# Retrieval — per-chunk Send fan-out, ranks seeds against chunk text
def retrieve_dispatch(state: OntologyBuildState) -> list[Send]:
    seeds = state.get("seeds_loaded", [])
    return [Send("retrieve_one_chunk", {"chunk": c, "seeds": seeds})
            for c in state.get("chunks", [])]


async def retrieve_one_chunk(payload: dict) -> dict:
    from spain_tax.services.deduction_retrieval import rank_candidates

    chunk: ChunkRecord = payload["chunk"]
    seeds = payload["seeds"]
    try:
        candidates, scores = rank_candidates(chunk["text"], seeds, top_k=_DEFAULT_TOP_K)
    except Exception:
        candidates, scores = [], {}
    return {"candidate_matches": [CandidateMatch(
        chunk_idx=chunk["chunk_idx"],
        pdf_sha256=chunk["pdf_sha256"],
        candidates=[c["canonical_id"] for c in candidates],
        candidate_scores=scores,
    )]}


async def await_retrieval(state: OntologyBuildState) -> dict:
    return {}


# ═════════════════════════════════════════════════════════════════════
# PHASE C — LLM enrichment (Qwen 14B vLLM, retrieval-augmented)
# ═════════════════════════════════════════════════════════════════════
def enrich_dispatch(state: OntologyBuildState) -> list[Send]:
    """One Send per chunk, carrying the chunk text + its candidate seeds."""
    seeds_by_id = {s["canonical_id"]: s for s in state.get("seeds_loaded", [])}
    candidate_index: dict[tuple[str, int], list[str]] = {}
    for cm in state.get("candidate_matches", []):
        candidate_index[(cm["pdf_sha256"], cm["chunk_idx"])] = cm["candidates"]

    sends: list[Send] = []
    for chunk in state.get("chunks", []):
        cand_ids = candidate_index.get((chunk["pdf_sha256"], chunk["chunk_idx"]), [])
        cands = [seeds_by_id[cid] for cid in cand_ids if cid in seeds_by_id]
        sends.append(Send("enrich_one_chunk", {
            "chunk": chunk, "candidates": cands, "run_id": state["run_id"],
        }))
    return sends


async def enrich_one_chunk(payload: dict) -> dict:
    """Single Qwen 14B call. Returns 0..N RawSpec records — one per
    decision the LLM emitted (match | discover; irrelevant is dropped)."""
    from spain_tax.services.vllm_extractor import enrich_against_seeds

    chunk: ChunkRecord = payload["chunk"]
    candidates: list[dict] = payload["candidates"]

    try:
        async with _VLLM_SEM:
            decisions, meta = await enrich_against_seeds(
                chunk["text"], candidates, chunk.get("pdf_filename", ""),
            )
    except Exception:
        # vLLM connection blip / timeout / 500 — drop this chunk; the
        # super-step continues with whatever the other ~1500 chunks emit.
        return {"raw_specs": []}

    if not decisions:
        return {"raw_specs": []}

    now = datetime.utcnow().isoformat(timespec="seconds")
    extractor_model = meta.get("model", "")
    raw_specs: list[RawSpec] = []

    # Build a lookup for match-deltas → resolve to a full spec
    seed_lookup = {c["canonical_id"]: c for c in candidates}

    for d in decisions:
        kind = d.get("kind")
        if kind == "irrelevant":
            continue
        if kind == "match":
            seed_cid = d.get("matched_seed_id")
            seed = seed_lookup.get(seed_cid)
            if not seed:
                continue
            spec_json = _materialise_match_spec(seed, d.get("deltas") or {})
            spec_json["_evidence_quote"] = d.get("evidence_quote", "")
            spec_json["_kind"] = "match"
            spec_json["_matched_seed_id"] = seed_cid
        elif kind == "discover":
            new_spec = d.get("new_spec") or {}
            if not new_spec:
                continue
            spec_json = dict(new_spec)
            spec_json["_evidence_quote"] = d.get("evidence_quote", "")
            spec_json["_kind"] = "discover"
        else:
            continue

        raw_specs.append(RawSpec(
            spec_json=spec_json,
            source_chunk_idx=chunk["chunk_idx"],
            source_pdf_sha256=chunk["pdf_sha256"],
            extractor_model=extractor_model,
            extracted_at=now,
        ))

    return {"raw_specs": raw_specs}


def _materialise_match_spec(seed: dict, deltas: dict) -> dict:
    """Convert a match decision (seed_id + deltas) into a full
    DeductionSpec-shaped dict, applying deltas onto the seed's defaults.

    Result is consumed by validate_one_decision as if it were a fresh
    LLM emission — same validators, same persistence path."""
    from spain_tax.services.deduction_seed_loader import merge_deltas_into_template

    merged_template = merge_deltas_into_template(
        seed.get("formula_template", {}) or {}, deltas,
    )

    # Citations: seed's anchors + any new citations the LLM emitted
    citations = list(seed.get("citation_anchors") or [])
    extra = deltas.get("citation_canonical_ids") or []
    for c in extra:
        if c and c not in citations:
            citations.append(c)

    return {
        "canonical_id":          seed["canonical_id"],
        "name":                  seed["name"],
        "tax":                   seed["tax"],
        "scope":                 seed["scope"],
        "formula_type":          seed["formula_type"],
        "description_es":        (deltas.get("notes_es") or
                                     seed.get("description_es_template", ""))[:600],
        "citation_canonical_ids": citations,
        "regime_scope":          seed.get("regime_scope") or [],
        "entity_scope":          seed.get("entity_scope") or [],
        "ccaa_scope":            seed.get("ccaa_scope") or ["*"],
        "requires_attributes":   seed.get("requires_attributes") or [],
        "max_amount_eur":        deltas.get("max_amount_eur") or
                                     merged_template.get("cap_eur"),
        "min_amount_eur":        deltas.get("min_amount_eur"),
        "parent_canonical_id":   None,
        "_merged_template":      merged_template,   # carried for persist
    }


# ═════════════════════════════════════════════════════════════════════
# PHASE C cont. — validation
# ═════════════════════════════════════════════════════════════════════
def validate_dispatch(state: OntologyBuildState) -> list[Send]:
    return [Send("validate_one_decision", {"raw": r}) for r in state.get("raw_specs", [])]


async def validate_one_decision(payload: dict) -> dict:
    from spain_tax.services.deduction_validators import validate_spec
    from spain_tax.schema.deduction import DeductionSpec, FormulaType, DeductionScope

    raw: RawSpec = payload["raw"]
    spec_json = raw["spec_json"]

    try:
        async with _VALIDATE_SEM:
            ok, reason, is_dup = await validate_spec(spec_json)
    except Exception as e:
        return {"rejected_specs": [RejectedSpec(
            spec_json=spec_json,
            reason=f"validator_crashed: {type(e).__name__}: {str(e)[:200]}",
            source_chunk_idx=raw["source_chunk_idx"],
            source_pdf_sha256=raw["source_pdf_sha256"],
        )]}

    if not ok:
        return {"rejected_specs": [RejectedSpec(
            spec_json=spec_json,
            reason=reason or "unknown",
            source_chunk_idx=raw["source_chunk_idx"],
            source_pdf_sha256=raw["source_pdf_sha256"],
        )]}

    try:
        spec = DeductionSpec(
            canonical_id=spec_json["canonical_id"],
            name=spec_json["name"],
            tax=spec_json["tax"],
            formula_type=FormulaType(spec_json["formula_type"]),
            scope=DeductionScope(spec_json["scope"]),
            description_es=spec_json["description_es"],
            citation_canonical_ids=spec_json.get("citation_canonical_ids", []),
            regime_scope=spec_json.get("regime_scope", []) or [],
            entity_scope=spec_json.get("entity_scope", []) or [],
            ccaa_scope=spec_json.get("ccaa_scope", []) or [],
            requires_attributes=spec_json.get("requires_attributes", []) or [],
            max_amount_eur=spec_json.get("max_amount_eur"),
            min_amount_eur=spec_json.get("min_amount_eur"),
            parent_canonical_id=spec_json.get("parent_canonical_id"),
            extracted_from_pdfdoc_sha256=raw["source_pdf_sha256"],
            extracted_at=raw["extracted_at"],
            extractor_model=raw["extractor_model"],
        )
    except Exception as e:
        return {"rejected_specs": [RejectedSpec(
            spec_json=spec_json,
            reason=f"dataclass_build: {type(e).__name__}: {e}",
            source_chunk_idx=raw["source_chunk_idx"],
            source_pdf_sha256=raw["source_pdf_sha256"],
        )]}

    props = spec.to_cypher_props()
    # Carry the merged template (set by _materialise_match_spec) onto the node
    merged = spec_json.get("_merged_template")
    if merged is not None:
        props["formula_template_json"] = json.dumps(merged, ensure_ascii=False)
    # Provenance: distinguish enriched-seed vs discovered
    kind = spec_json.get("_kind", "discover")
    props["seed_status"] = "enriched" if kind == "match" else "discovered"
    props["evidence_quote_last"] = spec_json.get("_evidence_quote", "")[:400]
    # V5 soft-flag pickup (patch 2026-05-17): unknown attr slugs carry
    # forward as a node property so the slug-mining job can auto-promote
    # the legitimate ones into _KNOWN_TAXPAYER_ATTRIBUTES later. Also
    # downgrades confidence so the missing_deductions / tax_review
    # graphs surface this as `confianza='media|baja'` to the user.
    unknown_attrs = spec_json.get("_unknown_attribute_slugs") or []
    if unknown_attrs:
        props["unknown_attribute_slugs"] = unknown_attrs
        props["confidence"] = "low"
    else:
        props["confidence"] = "high"

    return {"validated_specs": [ValidatedSpec(
        canonical_id=spec.canonical_id,
        props=props,
        citation_canonical_ids=spec.citation_canonical_ids,
        category_canonical_id=None,
        source_chunk_idx=raw["source_chunk_idx"],
        source_pdf_sha256=raw["source_pdf_sha256"],
    )]}


# ═════════════════════════════════════════════════════════════════════
# PHASE C end — persist
# ═════════════════════════════════════════════════════════════════════
async def _persist_one(spec: ValidatedSpec) -> tuple[Optional[str], str]:
    """Returns (canonical_id_on_success, status_tag).
    status_tag ∈ {'enriched', 'discovered', 'failed'}."""
    from spain_tax.services.falkor import query_corpus

    cid = spec["canonical_id"]
    props = spec["props"]
    status_tag = props.get("seed_status") or "discovered"

    try:
        # 1) MERGE the :Deduction node. SET overwrites updatable fields;
        # the seed_status field flips from 'seed' → 'enriched' on first
        # successful match.
        await query_corpus(
            """
            MERGE (d:Deduction {canonical_id: $cid})
            SET d += $props
            RETURN d.canonical_id AS id
            """,
            {"cid": cid, "props": props},
        )
        # 2) CITES edges (validator V4 already confirmed they exist)
        if spec["citation_canonical_ids"]:
            await query_corpus(
                """
                MATCH (d:Deduction {canonical_id: $cid})
                UNWIND $cites AS norm_cid
                MATCH (n:Norm {canonical_id: norm_cid})
                MERGE (d)-[r:CITES]->(n)
                SET r.from_extraction = true
                """,
                {"cid": cid, "cites": spec["citation_canonical_ids"]},
            )
        # 3) EXTRACTED_FROM edge to :PdfDoc
        await query_corpus(
            """
            MATCH (d:Deduction {canonical_id: $cid})
            MATCH (p:PdfDoc {sha256: $sha})
            MERGE (d)-[e:EXTRACTED_FROM]->(p)
            SET e.chunk_idx = $chunk
            """,
            {"cid": cid, "sha": spec["source_pdf_sha256"],
             "chunk": spec["source_chunk_idx"]},
        )
        # 4) Optional parent
        parent = props.get("parent_canonical_id")
        if parent:
            await query_corpus(
                """
                MATCH (child:Deduction  {canonical_id: $cid})
                MATCH (parent:Deduction {canonical_id: $p})
                MERGE (parent)-[:SUBSUMES]->(child)
                """,
                {"cid": cid, "p": parent},
            )
        return cid, status_tag
    except Exception:
        return None, "failed"


async def _persist_rejected_spec(rejected: RejectedSpec, run_id: str) -> bool:
    """Persist a rejected spec as a :RejectedSpec node — never silently
    discard. Lets future runs mine WHY discoveries got rejected (via
    Cypher) and decide whether to widen the whitelist / fix the seed."""
    from spain_tax.services.falkor import query_corpus
    import hashlib

    spec_json = rejected.get("spec_json") or {}
    # Stable finger-print so the same rejection across runs doesn't dup
    fp_src = (rejected.get("source_pdf_sha256", "") + "::" +
                str(rejected.get("source_chunk_idx", "")) + "::" +
                json.dumps(spec_json.get("canonical_id", ""), sort_keys=True) + "::" +
                rejected.get("reason", ""))
    fp = hashlib.sha256(fp_src.encode()).hexdigest()[:24]

    props = {
        "fingerprint":            fp,
        "run_id":                 run_id,
        "canonical_id_attempt":   spec_json.get("canonical_id", "")[:200],
        "reason":                 (rejected.get("reason") or "")[:600],
        "reason_class":           (rejected.get("reason") or "").split(":", 1)[0],
        "source_pdf_sha256":      rejected.get("source_pdf_sha256", ""),
        "source_chunk_idx":       int(rejected.get("source_chunk_idx") or 0),
        "spec_json":              json.dumps(spec_json, ensure_ascii=False)[:4000],
        "kind":                   spec_json.get("_kind", "discover"),
        "matched_seed_attempt":   spec_json.get("_matched_seed_id") or "",
        "evidence_quote":         (spec_json.get("_evidence_quote") or "")[:400],
        "rejected_at":            datetime.utcnow().isoformat(timespec="seconds"),
    }
    try:
        await query_corpus(
            """
            MERGE (r:RejectedSpec {fingerprint: $fp})
            SET r += $props
            """,
            {"fp": fp, "props": props},
        )
        return True
    except Exception:
        return False


async def persist_decisions(state: OntologyBuildState) -> dict:
    persisted: list[str] = []
    enriched:  list[str] = []
    discovered: list[str] = []
    for spec in state.get("validated_specs", []):
        cid, status = await _persist_one(spec)
        if cid is None:
            continue
        persisted.append(cid)
        if status == "enriched":
            enriched.append(cid)
        elif status == "discovered":
            discovered.append(cid)

    # 2026-05-17 patch: also persist :RejectedSpec so we never lose
    # discovery data again. Idempotent fingerprint-based MERGE.
    rejected_persisted = 0
    run_id = state.get("run_id", "unknown-run")
    for r in state.get("rejected_specs", []):
        if await _persist_rejected_spec(r, run_id):
            rejected_persisted += 1

    return {
        "persisted_canonical_ids":  persisted,
        "enriched_canonical_ids":   enriched,
        "discovered_canonical_ids": discovered,
        "_rejected_persisted":       rejected_persisted,  # type: ignore[typeddict-item]
    }


# ═════════════════════════════════════════════════════════════════════
# PHASE D — Operationalise → auto-generate :Lever for usable :Deduction
# ═════════════════════════════════════════════════════════════════════
async def _list_deductions_for_lever_gen() -> list[dict]:
    """Pull every :Deduction back from the graph (post-enrichment) so we
    operate on the source of truth, not in-flight state."""
    from spain_tax.services.falkor import query_corpus
    rows = await query_corpus(
        """
        MATCH (d:Deduction)
        RETURN d.canonical_id           AS canonical_id,
               d.name                   AS name,
               d.tax                    AS tax,
               d.scope                  AS scope,
               d.formula_type           AS formula_type,
               d.ccaa_scope             AS ccaa_scope,
               d.regime_scope           AS regime_scope,
               d.entity_scope           AS entity_scope,
               d.formula_template_json  AS formula_template_json,
               d.description_template   AS description_template,
               d.description_es         AS description_es
        """
    )
    out = []
    for r in rows:
        out.append({
            "canonical_id":          r["canonical_id"],
            "name":                  r.get("name") or r["canonical_id"],
            "tax":                   r.get("tax") or "",
            "scope":                 r.get("scope") or "",
            "formula_type":          r.get("formula_type") or "",
            "ccaa_scope":            r.get("ccaa_scope") or ["*"],
            "regime_scope":          r.get("regime_scope") or [],
            "entity_scope":          r.get("entity_scope") or [],
            "formula_template_json": r.get("formula_template_json") or "{}",
            "description_template":  (r.get("description_template")
                                        or r.get("description_es") or ""),
        })
    return out


async def operationalise_prepare(state: OntologyBuildState) -> dict:
    """Stage the list of :Deduction → :Lever candidates onto state for
    the dispatcher to fan out over."""
    ded = await _list_deductions_for_lever_gen()
    return {"deductions_for_levers": ded}


def operationalise_dispatch(state: OntologyBuildState) -> list[Send]:
    ded = state.get("deductions_for_levers", [])
    return [Send("autogen_lever_for_one", {"deduction": d}) for d in ded]


async def autogen_lever_for_one(payload: dict) -> dict:
    from spain_tax.services.lever_autogen import autogen_lever_for_deduction
    result = await autogen_lever_for_deduction(payload["deduction"])
    if result.get("emitted"):
        return {"levers_emitted": [OperationalisedLever(
            lever_canonical_id=result["lever_canonical_id"],
            deduction_canonical_id=result["deduction_canonical_id"],
            evaluator_fn="spain_tax.services.lever_evaluators_generic:evaluate_from_template",
            auto_generated=True,
            confidence=1.0,
        )]}
    return {"levers_skipped_reasons": [{
        "deduction_canonical_id": result.get("deduction_canonical_id"),
        "reason":                 result.get("skip_reason"),
    }]}


async def collect_levers(state: OntologyBuildState) -> dict:
    return {}


# ═════════════════════════════════════════════════════════════════════
# PHASE E — Report
# ═════════════════════════════════════════════════════════════════════
def _format_coverage_delta(before: Optional[CoverageSnapshot],
                              after: Optional[CoverageSnapshot]) -> str:
    if not before or not after:
        return "_(coverage snapshot missing)_\n"
    lines = [
        f"- total :Deduction: **{before['total_deductions']} → {after['total_deductions']}** "
        f"(Δ +{after['total_deductions'] - before['total_deductions']})",
        f"- with :Lever:     {before['with_lever']} → {after['with_lever']} "
        f"(Δ +{after['with_lever'] - before['with_lever']})",
        f"- without :Lever:  {before['without_lever']} → {after['without_lever']}",
        "",
        "**by tax:**",
    ]
    all_taxes = sorted(set(before.get("by_tax", {}).keys()) |
                          set(after.get("by_tax", {}).keys()))
    for t in all_taxes:
        b = before.get("by_tax", {}).get(t, 0)
        a = after.get("by_tax",  {}).get(t, 0)
        lines.append(f"  - {t}: {b} → {a} (Δ {a-b:+d})")
    lines.append("")
    lines.append("**by CCAA (top 10 by count):**")
    by_ccaa = sorted(after.get("by_ccaa", {}).items(), key=lambda x: -x[1])[:10]
    for ccaa, n in by_ccaa:
        lines.append(f"  - {ccaa}: {n}")
    return "\n".join(lines)


async def write_report(state: OntologyBuildState) -> dict:
    raw       = state.get("raw_specs", [])
    valid     = state.get("validated_specs", [])
    rejected  = state.get("rejected_specs", [])
    persisted = state.get("persisted_canonical_ids", [])
    enriched  = state.get("enriched_canonical_ids", [])
    discovered = state.get("discovered_canonical_ids", [])
    levers    = state.get("levers_emitted", [])
    skipped   = state.get("levers_skipped_reasons", [])
    seeds_pers = state.get("seeds_persisted", [])

    reject_counts: dict[str, int] = {}
    for r in rejected:
        key = (r.get("reason") or "").split(":", 1)[0] or "unknown"
        reject_counts[key] = reject_counts.get(key, 0) + 1
    reject_lines = "\n".join(
        f"  - `{k}` × {v}" for k, v in sorted(reject_counts.items(), key=lambda x: -x[1])
    ) or "  (none)"

    skip_counts: dict[str, int] = {}
    for s in skipped:
        key = (s.get("reason") or "").split(":", 1)[0] or "unknown"
        skip_counts[key] = skip_counts.get(key, 0) + 1
    skip_lines = "\n".join(
        f"  - `{k}` × {v}" for k, v in sorted(skip_counts.items(), key=lambda x: -x[1])
    ) or "  (none)"

    md = f"""# Ontology build report — run `{state['run_id']}`

**started:** {state['started_at'].isoformat()}
**extractor:** {state['extractor_model']} @ {state['extractor_endpoint']}
**prompt version:** {state['prompt_version']}
**source filter:** `{state.get('source_filter', '')}`
**seed YAML:** `{state.get('seed_yaml_path', '(default)')}`
**chunk size / overlap:** {state.get('chunk_char_size', 0)} / {state.get('chunk_overlap', 0)}

## phase A — seed
- seeds in YAML, persisted as :Deduction: **{len(seeds_pers)}**

## phase B — chunks + retrieval
- source PDFs: **{len({c['pdf_sha256'] for c in state.get('chunks', [])})}**
- chunks fed to LLM: **{len(state.get('chunks', []))}**
- retrieval shortlists built: **{len(state.get('candidate_matches', []))}**

## phase C — LLM enrichment (Qwen 14B)
| stage | count |
|---|---:|
| raw decisions emitted | {len(raw)} |
| validated specs       | {len(valid)} |
| rejected specs        | {len(rejected)} |
| persisted nodes       | {len(persisted)} |
| ↳ enriched (matched seed) | {len(enriched)} |
| ↳ discovered (new)        | {len(discovered)} |

### rejection breakdown
{reject_lines}

## phase D — operationalisation (auto-Lever)
- :Lever nodes emitted: **{len(levers)}**
- skipped: **{len(skipped)}**

### skip breakdown
{skip_lines}

## phase E — coverage delta
{_format_coverage_delta(state.get('coverage_before'), state.get('coverage_after'))}

## sample of enriched seeds
{chr(10).join(f"- `{c}`" for c in enriched[:15]) or "_(none)_"}

## sample of newly discovered
{chr(10).join(f"- `{c}`" for c in discovered[:15]) or "_(none)_"}

## sample of auto-Levers
{chr(10).join(f"- `{l['lever_canonical_id']}` ← `{l['deduction_canonical_id']}`" for l in levers[:15]) or "_(none)_"}
"""

    out_path = f"/tmp/ontology_build_{state['run_id']}.md"
    try:
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(md)
    except Exception:
        out_path = ""

    return {"report_md": md, "report_path": out_path}


# ═════════════════════════════════════════════════════════════════════
# Build the graph
# ═════════════════════════════════════════════════════════════════════
def build_ontology_graph():
    """Compile the five-phase ontology builder."""
    g = StateGraph(OntologyBuildState)

    # Phase A
    g.add_node("load_seed_yaml",             load_seed_yaml)
    g.add_node("persist_seed_catalog",       persist_seed_catalog)
    g.add_node("snapshot_coverage_before",   snapshot_coverage_before)

    # Phase B
    g.add_node("select_source_pdfs",         select_source_pdfs)
    g.add_node("chunk_one_pdf",              chunk_one_pdf)
    g.add_node("collect_chunks",             collect_chunks)
    g.add_node("retrieve_one_chunk",         retrieve_one_chunk)
    g.add_node("await_retrieval",            await_retrieval)

    # Phase C
    g.add_node("enrich_one_chunk",           enrich_one_chunk)
    g.add_node("validate_one_decision",      validate_one_decision)
    g.add_node("persist_decisions",          persist_decisions)

    # Phase D
    g.add_node("operationalise_prepare",     operationalise_prepare)
    g.add_node("autogen_lever_for_one",      autogen_lever_for_one)
    g.add_node("collect_levers",             collect_levers)

    # Phase E
    g.add_node("snapshot_coverage_after",    snapshot_coverage_after)
    g.add_node("write_report",               write_report)

    # Wiring — Phase A
    g.set_entry_point("load_seed_yaml")
    g.add_edge("load_seed_yaml",             "persist_seed_catalog")
    g.add_edge("persist_seed_catalog",       "snapshot_coverage_before")
    g.add_edge("snapshot_coverage_before",   "select_source_pdfs")

    # Phase B
    g.add_conditional_edges("select_source_pdfs", chunk_dispatch, ["chunk_one_pdf"])
    g.add_edge("chunk_one_pdf",              "collect_chunks")
    g.add_conditional_edges("collect_chunks", retrieve_dispatch, ["retrieve_one_chunk"])
    g.add_edge("retrieve_one_chunk",         "await_retrieval")

    # Phase C
    g.add_conditional_edges("await_retrieval", enrich_dispatch, ["enrich_one_chunk"])
    g.add_conditional_edges("enrich_one_chunk", validate_dispatch, ["validate_one_decision"])
    g.add_edge("validate_one_decision",      "persist_decisions")

    # Phase D
    g.add_edge("persist_decisions",          "operationalise_prepare")
    g.add_conditional_edges("operationalise_prepare", operationalise_dispatch,
                              ["autogen_lever_for_one"])
    g.add_edge("autogen_lever_for_one",      "collect_levers")

    # Phase E
    g.add_edge("collect_levers",             "snapshot_coverage_after")
    g.add_edge("snapshot_coverage_after",    "write_report")
    g.add_edge("write_report",               END)

    return g


# ═════════════════════════════════════════════════════════════════════
# Convenience launcher (also called from scripts/run_build_ontology.py)
# ═════════════════════════════════════════════════════════════════════
async def run_build_ontology(
    source_filter: str = "",
    source_pdf_sha256s: Optional[list[str]] = None,
    chunk_char_size: int = 6000,
    chunk_overlap: int = 400,
    seed_yaml_path: str = "",
) -> dict:
    """One-shot — compile, invoke, return final state."""
    from spain_tax.services.vllm_extractor import (
        VLLM_MODEL, VLLM_BASE_URL, PROMPT_VERSION,
    )

    graph = build_ontology_graph().compile()
    initial: OntologyBuildState = {
        "run_id":             f"ontology-{uuid.uuid4().hex[:8]}",
        "started_at":         datetime.utcnow(),
        "extractor_model":    VLLM_MODEL,
        "extractor_endpoint": VLLM_BASE_URL,
        "prompt_version":     PROMPT_VERSION,
        "source_pdf_sha256s": source_pdf_sha256s or [],
        "source_filter":      source_filter,
        "chunk_char_size":    chunk_char_size,
        "chunk_overlap":      chunk_overlap,
        "seed_yaml_path":     seed_yaml_path,
        "seeds_loaded":       [],
        "seeds_persisted":    [],
        "chunks":             [],
        "candidate_matches":  [],
        "raw_specs":          [],
        "validated_specs":    [],
        "rejected_specs":     [],
        "persisted_canonical_ids":  [],
        "enriched_canonical_ids":   [],
        "discovered_canonical_ids": [],
        "levers_emitted":           [],
        "levers_skipped_reasons":   [],
        "pdfs_to_process":          [],
        "deductions_for_levers":    [],
        "coverage_before":    None,
        "coverage_after":     None,
        "report_md":          None,
        "report_path":        None,
    }
    return await graph.ainvoke(initial, {"recursion_limit": 250})
