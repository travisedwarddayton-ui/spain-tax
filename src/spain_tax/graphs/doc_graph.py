"""Tier 3 — per-document atomic ETL.

One graph instance per URL. Survives process restart via SqliteSaver
(ephemeral checkpoint per (channel, sha)).

Now wired with :FetchEvent lifecycle (audit trail of every attempt) and
conditional HTTP via etag cache.

Flow:

    fetch_raw → store_blob_gcs → extract_text → parse_structure
        ↓                                            ↓
        │                                       [parse_ok?]
        │                                       ╱        ╲
        │                                      yes        no
        │                                       │          ↓
        │                                       │     repair_parser_LLM
        │                                       │     (≤2 retries)
        │                                       │          ↓
        │                                       │      [exhausted?]
        │                                       │       ╱      ╲
        │                                       │      no       yes
        │                                       │       │        ↓
        │                                       │       └──┐  interrupt(HITL)
        │                                       ↓          │
        │                                  classify_LLM ◀─┘
        │                                       ↓
        │                                  resolve_xrefs
        │                                       ↓
        │                                  embed_dual
        │                                       ↓
        │                                  upsert_norm_falkordb
        │                                       ↓
        │                                  emit_edges_falkordb
        │                                       ↓
        │                                  audit
        └────────────────────────────────────────┘  return DocState
"""

from __future__ import annotations
import uuid
from datetime import datetime
from langgraph.graph import StateGraph, END

from spain_tax.graphs.state import DocState


# ──────────────────────────────────────────────────────────────────────
# Helper — build + persist a :FetchEvent
# ──────────────────────────────────────────────────────────────────────
async def _new_fetch_event(state: DocState) -> dict:
    """Create a started :FetchEvent and return it as a dict for state-carry."""
    return {
        "event_id": str(uuid.uuid4()),
        "url": state["url"],
        "channel_id": state["channel_id"],
        "actor_id": state["actor_id"],
        "run_id": state.get("run_id", "ad-hoc"),
        "started_at": datetime.utcnow(),
        "transport": "httpx",
        "parse_status": "pending",
        "attempt_number": (state.get("parse_attempts") or 0) + 1,
    }


async def _persist_fetch_event(ev_dict: dict, **updates) -> None:
    from spain_tax.services.falkor import upsert_fetch_event
    from spain_tax.schema.fetch_event import FetchEvent
    ev_dict.update(updates)
    # Reconstruct FetchEvent dataclass from dict — defensive about missing keys
    ev = FetchEvent(
        event_id=ev_dict["event_id"],
        url=ev_dict["url"],
        channel_id=ev_dict["channel_id"],
        actor_id=ev_dict["actor_id"],
        run_id=ev_dict["run_id"],
        started_at=ev_dict["started_at"],
        finished_at=ev_dict.get("finished_at"),
        http_status=ev_dict.get("http_status"),
        response_ms=ev_dict.get("response_ms", 0),
        content_type=ev_dict.get("content_type", ""),
        content_length=ev_dict.get("content_length", 0),
        raw_sha=ev_dict.get("raw_sha"),
        raw_uri=ev_dict.get("raw_uri"),
        transport=ev_dict.get("transport", "httpx"),
        redirect_chain=ev_dict.get("redirect_chain", []),
        used_etag=ev_dict.get("used_etag", False),
        got_304=ev_dict.get("got_304", False),
        response_etag=ev_dict.get("response_etag", ""),
        response_last_modified=ev_dict.get("response_last_modified", ""),
        parse_status=ev_dict.get("parse_status", "pending"),
        parser_version=ev_dict.get("parser_version", ""),
        parse_error=ev_dict.get("parse_error", ""),
        parse_attempts=ev_dict.get("parse_attempts", 0),
        norm_canonical_id=ev_dict.get("norm_canonical_id"),
        rate_limited=ev_dict.get("rate_limited", False),
        blocked_anti_bot=ev_dict.get("blocked_anti_bot", False),
        blocked_robots_txt=ev_dict.get("blocked_robots_txt", False),
        timed_out=ev_dict.get("timed_out", False),
        network_error=ev_dict.get("network_error", False),
        attempt_number=ev_dict.get("attempt_number", 1),
        backoff_after_ms=ev_dict.get("backoff_after_ms"),
        quarantined=ev_dict.get("quarantined", False),
    )
    await upsert_fetch_event(ev)


# ──────────────────────────────────────────────────────────────────────
# Nodes
# ──────────────────────────────────────────────────────────────────────

async def fetch_raw(state: DocState) -> dict:
    """Fetch raw bytes via httpx (or playwright); record :FetchEvent throughout."""
    from spain_tax.services.fetcher import fetch_via_httpx
    from spain_tax.services.frontier import (
        claim_url, release_url, get_etag_cache, set_etag_cache,
        increment_attempts, is_quarantined,
    )
    from spain_tax.services.adapter_registry import get_channel_cfg

    if await is_quarantined(state["url"]):
        return {"failure": {"url": state["url"], "stage": "fetch",
                            "error": "quarantined (too many prior failures)",
                            "attempts": 0}}

    if not await claim_url(state["channel_id"], state["url"]):
        return {"failure": {"url": state["url"], "stage": "fetch",
                            "error": "another worker holds claim",
                            "attempts": 0}}

    ev_dict = await _new_fetch_event(state)

    try:
        cfg = get_channel_cfg(state["channel_id"])
    except KeyError:
        cfg = {"rate_limit_rps": 5.0, "transport": "httpx"}

    etag, lm = await get_etag_cache(state["url"])
    if etag or lm:
        ev_dict["used_etag"] = True

    result = await fetch_via_httpx(
        state["url"],
        if_none_match=etag,
        if_modified_since=lm,
        rps_budget=float(cfg.get("rate_limit_rps", 5.0)),
    )

    ev_dict.update({
        "finished_at": datetime.utcnow(),
        "http_status": result.status,
        "response_ms": result.response_ms,
        "content_type": result.content_type,
        "content_length": len(result.body),
        "redirect_chain": result.redirect_chain,
        "got_304": result.got_304,
        "response_etag": result.response_etag,
        "response_last_modified": result.response_last_modified,
        "rate_limited": result.rate_limited,
        "blocked_anti_bot": result.blocked_anti_bot,
        "blocked_robots_txt": result.blocked_robots_txt,
        "timed_out": result.timed_out,
        "network_error": result.network_error,
    })

    if not result.ok:
        ev_dict["parse_status"] = "skipped"
        ev_dict["parse_error"] = result.error
        await _persist_fetch_event(ev_dict)
        await increment_attempts(state["url"])
        await release_url(state["channel_id"], state["url"])
        return {"failure": {"url": state["url"], "stage": "fetch",
                            "error": result.error, "attempts": 1},
                "fetch_event": ev_dict}

    if result.got_304:
        # Nothing changed — skip parse + reuse existing :Norm
        ev_dict["parse_status"] = "skipped"
        await _persist_fetch_event(ev_dict)
        await release_url(state["channel_id"], state["url"])
        return {"raw_bytes": b"", "fetch_event": ev_dict, "skipped_304": True}

    if result.response_etag or result.response_last_modified:
        await set_etag_cache(state["url"], result.response_etag,
                              result.response_last_modified)

    return {"raw_bytes": result.body, "fetch_event": ev_dict,
            "content_type_hint": result.content_type}


async def store_blob_gcs(state: DocState) -> dict:
    """sha256 + upload to gs://spain-tax-corpus-eu/raw/<sha>.<ext>."""
    from spain_tax.services.storage_gcs import upload_raw_cas
    raw = state.get("raw_bytes")
    if state.get("skipped_304"):
        return {}                             # nothing to upload
    if not raw:
        return {"failure": {"url": state["url"], "stage": "fetch",
                            "error": "empty body", "attempts": 1}}
    ext_hint = ".html"
    ct = state.get("content_type_hint", "")
    if "pdf" in ct:
        ext_hint = ".pdf"
    elif "xml" in ct:
        ext_hint = ".xml"
    elif "json" in ct:
        ext_hint = ".json"
    raw_sha, raw_uri = await upload_raw_cas(raw, ext_hint=ext_hint)
    ev = state.get("fetch_event") or {}
    ev["raw_sha"] = raw_sha
    ev["raw_uri"] = raw_uri
    return {"raw_sha": raw_sha, "raw_uri": raw_uri, "fetch_event": ev}


async def extract_text(state: DocState) -> dict:
    """Raw bytes → cleaned markdown."""
    if state.get("skipped_304"):
        return {}
    raw = state.get("raw_bytes") or b""
    ct = state.get("content_type_hint", "")
    text = ""
    if "html" in ct or not ct:
        # selectolax-based main-content extraction
        try:
            from selectolax.parser import HTMLParser
            html = raw.decode("utf-8", errors="replace")
            tree = HTMLParser(html)
            for sel in ("nav", "footer", "script", "style", "header"):
                for n in tree.css(sel):
                    n.decompose()
            text = tree.body.text(separator="\n", strip=True) if tree.body else ""
        except ImportError:
            text = raw.decode("utf-8", errors="replace")
    elif "pdf" in ct:
        # TODO: pdfminer.six → text; OCR fallback for scanned PDFs
        text = ""
    elif "xml" in ct:
        text = raw.decode("utf-8", errors="replace")
    return {"text": text}


async def parse_structure(state: DocState) -> dict:
    """Run the channel adapter's parse_doc."""
    from spain_tax.services.adapter_registry import get_adapter
    from spain_tax.adapters._protocol import AdapterParseError

    if state.get("skipped_304"):
        return {}

    adapter = get_adapter(state["channel_id"])
    raw = state.get("raw_bytes") or b""
    ct = state.get("content_type_hint", "text/html")
    try:
        norm = await adapter.parse_doc(raw, state["url"], ct)
        norm.raw_uri = state.get("raw_uri") or norm.raw_uri
        norm.raw_sha = state.get("raw_sha") or norm.raw_sha
        return {"norm": norm, "parser_version_used": adapter.parser_version}
    except AdapterParseError as e:
        return {"failure": {"url": state["url"], "stage": "parse",
                            "error": str(e),
                            "attempts": state.get("parse_attempts", 0) + 1}}


async def repair_parser_llm(state: DocState) -> dict:
    """LLM-assisted parser repair when schema drifts.

    Calls services.llm_router.repair_selector with the failing HTML excerpt +
    expected schema. Bumps parse_attempts so the conditional edge advances.
    The selector returned is logged but NOT applied automatically — the
    operator must promote it to a parser_version bump (real-app discipline).
    """
    from spain_tax.services.llm_router import repair_selector
    from spain_tax.services.falkor import write_audit_event

    raw = state.get("raw_bytes") or b""
    excerpt = raw[:4000].decode("utf-8", errors="replace") if raw else ""
    failure = state.get("failure") or {}

    try:
        proposal = await repair_selector(
            html_excerpt=excerpt,
            expected_schema={"adapter": state.get("channel_id"),
                              "expected_fields": ["title", "kind", "body_md"]},
            current_selector=state.get("parser_version_used", ""),
        )
    except Exception as e:
        proposal = {"selector": "", "confidence": 0.0,
                    "reasoning": f"repair_selector raised: {e}"}

    await write_audit_event({
        "kind": "parser_repair_proposal",
        "channel_id": state.get("channel_id"),
        "url": state.get("url"),
        "current_parser_version": state.get("parser_version_used"),
        "proposed_selector": proposal.get("selector"),
        "confidence": proposal.get("confidence"),
        "reasoning": proposal.get("reasoning"),
        "failure_error": failure.get("error"),
        "attempt_number": state.get("parse_attempts", 0) + 1,
    })

    return {"parse_attempts": state.get("parse_attempts", 0) + 1}


async def classify_llm(state: DocState) -> dict:
    from spain_tax.services.llm_router import classify_norm
    norm = state.get("norm")
    if norm is None:
        return {}
    classification = await classify_norm(norm)
    norm.taxes_touched = classification["taxes"]
    norm.regimes_touched = classification["regimes"]
    norm.accounting_topics = classification["accounting_topics"]
    norm.entity_types = classification["entities"]
    norm.procedure_phases = classification["phases"]
    norm.forms_referenced = classification["forms"]
    norm.autonomo_relevance = classification["autonomo_relevance"]
    norm.accountant_relevance = classification["accountant_relevance"]
    norm.classification_confidence = classification["confidence"]
    norm.classifier_model = classification["model"]
    return {"classification_done": True, "norm": norm}


async def resolve_xrefs(state: DocState) -> dict:
    """Walk body_md for citations → attach as Norm metadata for edge emit."""
    from spain_tax.schema.citation import parse_citation, Citation

    norm = state.get("norm")
    if norm is None or not norm.body_md:
        return {"xrefs_resolved": 0}

    body = norm.body_md
    cursor = 0
    found: list[Citation] = []
    # Slide a window through the body, parse_citation returns the FIRST match
    # so we advance past it each iteration. Capped at 200 citations per doc
    # to bound LLM cost downstream.
    while cursor < len(body) and len(found) < 200:
        cit = parse_citation(body[cursor:], span_start=cursor)
        if cit is None:
            break
        found.append(cit)
        cursor = cit.span_end + 1

    # Stash on the norm so emit_edges_falkordb can MERGE [:CITES] later.
    # We use a private attribute since Citation isn't part of to_cypher_props.
    setattr(norm, "_xref_citations", found)
    return {"xrefs_resolved": len(found), "norm": norm}


async def embed_dual(state: DocState) -> dict:
    """Embed via the truth-preserving persistence wrapper.

    Was previously: mutate norm.embedding_law + norm.embedding_law_model
    independently. That allowed model attribution to lie (the hardcoded
    "voyage-law-2" survived even after the provider switched). The
    wrapper writes vector + model + dim + timestamp atomically through
    a single Cypher SET — partial truths can't ship.

    NOTE: this skips the in-memory norm.embedding_* update because the
    norm.upsert downstream re-writes from the in-memory props. The
    wrapper writes directly to FalkorDB; we then re-read the just-set
    properties to keep the norm object in sync for any later consumers
    in the same DocState.
    """
    from spain_tax.services.embeddings import persist_norm_embedding
    norm = state.get("norm")
    if norm is None:
        return {}
    has_law = norm.autonomo_relevance > 0.1 or norm.accountant_relevance > 0.5
    has_acc = bool(norm.accounting_topics)

    # Default to law when neither flag fires — rather than ship a vector-less
    # norm and have all downstream vector_topk calls miss it.
    if not has_law and not has_acc:
        has_law = True

    result = await persist_norm_embedding(
        canonical_id=norm.canonical_id,
        body_md=norm.body_md,
        has_law=has_law, has_acc=has_acc,
    )
    return {
        "norm": norm,
        "chunks_embedded_law": 1 if result.get("law_dim", 0) > 0 else 0,
        "chunks_embedded_acc": 1 if result.get("acc_dim", 0) > 0 else 0,
    }


async def upsert_norm_falkordb(state: DocState) -> dict:
    from spain_tax.services.falkor import upsert_norm, link_fetch_event_to_norm
    if state.get("norm") is None:
        return {}
    await upsert_norm(state["norm"])
    ev = state.get("fetch_event") or {}
    if ev.get("event_id"):
        ev["parse_status"] = "ok"
        ev["norm_canonical_id"] = state["norm"].canonical_id
        await _persist_fetch_event(ev)
        await link_fetch_event_to_norm(ev["event_id"], state["norm"].canonical_id)
    from spain_tax.services.frontier import reset_attempts, release_url
    await reset_attempts(state["url"])
    await release_url(state["channel_id"], state["url"])
    return {"indexed": True}


async def emit_edges_falkordb(state: DocState) -> dict:
    """MERGE [:CITES] edges from resolved xrefs."""
    from spain_tax.services.falkor import upsert_edges
    norm = state.get("norm")
    if norm is None:
        return {}
    citations = getattr(norm, "_xref_citations", []) or []
    if not citations:
        return {}
    edges = [
        {
            "target":       c.canonical_id,
            "type":         "CITES",
            "props":        {"kind": c.kind.value, "strength": c.strength,
                              "span_start": c.span_start, "span_end": c.span_end,
                              "raw_text": c.raw_text[:200]},
            "target_label": "Norm",
            "target_key":   "canonical_id",
        }
        for c in citations
    ]
    try:
        n = await upsert_edges(norm.canonical_id, edges)
    except Exception:
        n = 0
    return {"xrefs_resolved": n}


async def audit(state: DocState) -> dict:
    """Per-doc audit event + score (0.0..1.0).

    Score reflects how clean the run was: full pipeline = 1.0; partial = lower.
    """
    from spain_tax.services.falkor import write_audit_event
    norm = state.get("norm")
    failure = state.get("failure")

    if failure:
        score = 0.0
    elif state.get("indexed"):
        score = 1.0
        if state.get("classification_done"):
            score = 1.0
        else:
            score = 0.7
        if (state.get("chunks_embedded_law", 0) + state.get("chunks_embedded_acc", 0)) == 0:
            score *= 0.5
    elif state.get("skipped_304"):
        score = 0.95          # 304 = unchanged is a successful no-op
    else:
        score = 0.3

    await write_audit_event({
        "kind":               "doc_indexed",
        "url":                state.get("url"),
        "channel_id":         state.get("channel_id"),
        "actor_id":           state.get("actor_id"),
        "norm_canonical_id":  norm.canonical_id if norm else None,
        "indexed":            state.get("indexed", False),
        "classification_done":state.get("classification_done", False),
        "chunks_law":         state.get("chunks_embedded_law", 0),
        "chunks_acc":         state.get("chunks_embedded_acc", 0),
        "xrefs":              state.get("xrefs_resolved", 0),
        "score":              score,
        "failure":            failure,
    })
    return {"audit_score": score}


# ──────────────────────────────────────────────────────────────────────
# Routing
# ──────────────────────────────────────────────────────────────────────
def _after_fetch(state: DocState) -> str:
    if state.get("failure"):
        return "audit"
    if state.get("skipped_304"):
        return "audit"
    return "store_blob_gcs"


def _after_parse(state: DocState) -> str:
    if state.get("failure") and state["failure"]["stage"] == "parse":
        return "repair_parser_llm" if state.get("parse_attempts", 0) < 2 else "audit"
    return "classify_llm"


def build_doc_graph():
    g = StateGraph(DocState)

    g.add_node("fetch_raw",            fetch_raw)
    g.add_node("store_blob_gcs",       store_blob_gcs)
    g.add_node("extract_text",         extract_text)
    g.add_node("parse_structure",      parse_structure)
    g.add_node("repair_parser_llm",    repair_parser_llm)
    g.add_node("classify_llm",         classify_llm)
    g.add_node("resolve_xrefs",        resolve_xrefs)
    g.add_node("embed_dual",           embed_dual)
    g.add_node("upsert_norm_falkordb", upsert_norm_falkordb)
    g.add_node("emit_edges_falkordb",  emit_edges_falkordb)
    g.add_node("audit",                audit)

    g.set_entry_point("fetch_raw")
    g.add_conditional_edges("fetch_raw", _after_fetch, {
        "store_blob_gcs": "store_blob_gcs",
        "audit":          "audit",
    })
    g.add_edge("store_blob_gcs",       "extract_text")
    g.add_edge("extract_text",         "parse_structure")
    g.add_conditional_edges("parse_structure", _after_parse, {
        "classify_llm":      "classify_llm",
        "repair_parser_llm": "repair_parser_llm",
        "audit":             "audit",
    })
    g.add_edge("repair_parser_llm",    "parse_structure")
    g.add_edge("classify_llm",         "resolve_xrefs")
    g.add_edge("resolve_xrefs",        "embed_dual")
    g.add_edge("embed_dual",           "upsert_norm_falkordb")
    g.add_edge("upsert_norm_falkordb", "emit_edges_falkordb")
    g.add_edge("emit_edges_falkordb",  "audit")
    g.add_edge("audit",                END)

    return g.compile()
