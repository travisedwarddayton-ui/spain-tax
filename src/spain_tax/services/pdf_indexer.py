"""PDF → :PdfDoc indexer — text extract + taxonomy edges + (optional) Voyage vectors.

Runs as the terminal stage of the PDF crawler LangGraph: every blob that
lands in GCS also lands in FalkorDB as a :PdfDoc node, immediately
queryable + already wired to the 71-leaf :Category taxonomy via
[:CATEGORIZED_AS] edges.

Pipeline per PDF:

    bytes ──► extract_text (pdfminer.six, capped to TEXT_BUDGET_CHARS)
            │
            ├──► MERGE :PdfDoc {sha256}  (idempotent — re-runs are no-ops)
            │      sets gs_uri, source_url, filename, tier, source_label,
            │      classifier verdict, body_chars, text_preview, fetched_at
            │
            ├──► categorize_norm()  → list[:Category canonical_id]
            │      MERGE [:CATEGORIZED_AS {score, method}] edges
            │
            └──► embed (only if VOYAGE_API_KEY set)
                   embedding_law, embedding_acc → set on :PdfDoc
                   else: embed_status='no_key', backfill later

Per `feedback_local_only`: no cloud LLM. Voyage is the project's approved
embedding stack (per project_spain_tax_rag.md), so it's not in the
local-only ban — but if its key is missing, we degrade gracefully and
write the node without vectors so the graph is still useful right away.
"""

from __future__ import annotations
import asyncio
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from io import BytesIO
from typing import Optional


TEXT_BUDGET_CHARS = 200_000          # cap text per PDF; long manuals get truncated tail
TEXT_PREVIEW_CHARS = 4_000           # what we actually persist on the node
EMBED_BUDGET_CHARS = 30_000          # what we send to Voyage (matches embeddings.MAX_CHARS_PER_CHUNK)
PDFMINER_PAGE_TIMEOUT_S = 60         # bail on any single PDF that takes >60s to parse


@dataclass(slots=True)
class IndexResult:
    sha256: str
    decision: str                # 'indexed' | 'skipped_empty_text' | 'parse_failed' | 'graph_failed'
    body_chars: int
    categories: list[str]
    embed_status: str            # 'done' | 'no_key' | 'voyage_failed' | 'skipped'
    elapsed_ms: int


# ── Text extraction (pdfminer.six in a thread to avoid blocking) ────────
def _extract_text_sync(body: bytes) -> tuple[str, str]:
    """Returns (text, parse_status). parse_status in {'ok','empty','failed'}."""
    try:
        from pdfminer.high_level import extract_text
        from pdfminer.pdfparser import PDFSyntaxError
    except Exception:
        return "", "failed"

    try:
        # extract_text accepts a file-like object; cap by reading its return
        text = extract_text(BytesIO(body), maxpages=200)  # 200 pages is plenty for tax PDFs
    except (PDFSyntaxError, Exception):
        return "", "failed"

    if not text or not text.strip():
        return "", "empty"
    if len(text) > TEXT_BUDGET_CHARS:
        text = text[:TEXT_BUDGET_CHARS]
    return text, "ok"


async def extract_text(body: bytes) -> tuple[str, str]:
    return await asyncio.wait_for(
        asyncio.to_thread(_extract_text_sync, body),
        timeout=PDFMINER_PAGE_TIMEOUT_S,
    )


# ── Local Qwen3-Embedding-8B (Matryoshka 1024d, GPU) ────────────────────
async def _maybe_embed(text: str) -> tuple[Optional[list[float]], Optional[list[float]], str]:
    """Returns (law_vec, acc_vec, status).

    Embedding stack switched 2026-05-15 from Voyage cloud to local
    Qwen3-Embedding-8B (top of MTEB Multilingual; runs on the box; no
    cloud dependency). The dual signature is preserved for legacy callers
    — both slots receive the same vector.
    """
    try:
        from spain_tax.services.embeddings import embed_text_dual
        snippet = text[:EMBED_BUDGET_CHARS] if len(text) > EMBED_BUDGET_CHARS else text
        law_vec, acc_vec = await embed_text_dual(snippet, domains=("law", "acc"))
        if law_vec is None and acc_vec is None:
            return None, None, "embed_failed"
        return law_vec, acc_vec, "done"
    except Exception:
        return None, None, "embed_failed"


# ── :PdfDoc upsert + :Category edges ────────────────────────────────────
async def _upsert_pdf_doc(
    *,
    sha256: str,
    gs_uri: str,
    source_url: str,
    filename: str,
    tier: int,
    source_label: str,
    verdict: dict,
    body_chars: int,
    text_preview: str,
    embed_status: str,
    embedding_law: Optional[list[int]],
    embedding_acc: Optional[list[int]],
) -> None:
    from spain_tax.services.falkor import query_corpus

    props: dict = {
        "sha256": sha256,
        "gs_uri": gs_uri,
        "source_url": source_url,
        "filename": filename,
        "tier": int(tier),
        "source_label": source_label or "",
        "classifier_decision": verdict.get("decision", ""),
        "classifier_score": float(verdict.get("score", 0.0)),
        "classifier_method": verdict.get("method", ""),
        "classifier_terms": verdict.get("matched_terms", []) or [],
        "body_chars": int(body_chars),
        "text_preview": text_preview[:TEXT_PREVIEW_CHARS],
        "embed_status": embed_status,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    if embedding_law:
        props["embedding_law"] = embedding_law
    if embedding_acc:
        props["embedding_acc"] = embedding_acc

    await query_corpus(
        """
        MERGE (p:PdfDoc {sha256: $sha})
        SET p += $props
        RETURN p.sha256 AS id
        """,
        {"sha": sha256, "props": props},
    )


async def _link_categories(
    sha256: str,
    text: str,
    indexed_categories,             # list[_IndexedCategory] from categorizer.build_index
) -> list[str]:
    """Run the same keyword categorizer used on :Norm bodies; persist edges.

    PDFs don't have a parent_norm anchor, so we get pure keyword matches.
    Returns the list of category canonical_ids that got an edge.
    """
    from spain_tax.services.categorizer import categorize_norm
    from spain_tax.services.falkor import query_corpus

    # Pseudo-norm id keeps categorize_norm's signature happy; not persisted.
    pseudo_id = f"PDF.{sha256[:12]}"
    assignments = categorize_norm(
        norm_canonical_id=pseudo_id,
        body_md=text,
        parent_norm_canonical_id="",
        indexed=indexed_categories,
        min_keyword_score=0.4,
        max_categories=5,
    )

    if not assignments:
        return []

    # Single batched MERGE per assignment (FalkorDB Cypher doesn't support
    # UNWIND-based edge MERGE on different src/tgt pairs cleanly — N small
    # queries is fine, indexer is not the bottleneck).
    out: list[str] = []
    for a in assignments:
        try:
            await query_corpus(
                """
                MATCH (p:PdfDoc {sha256: $sha})
                MATCH (c:Category {canonical_id: $cid})
                MERGE (p)-[r:CATEGORIZED_AS]->(c)
                SET r.score = $score, r.method = $method, r.matched = $matched
                """,
                {
                    "sha": sha256,
                    "cid": a.category_canonical_id,
                    "score": float(a.score),
                    "method": a.method,
                    "matched": a.matched_keywords[:8],
                },
            )
            out.append(a.category_canonical_id)
        except Exception:
            continue
    return out


# ── Public entry point ──────────────────────────────────────────────────
async def index_pdf_to_graph(
    *,
    sha256: str,
    body: bytes,
    gs_uri: str,
    source_url: str,
    filename: str,
    tier: int,
    source_label: str,
    verdict: dict,
    indexed_categories,
) -> IndexResult:
    """Idempotent full-pipeline index of one PDF onto the corpus graph."""
    t0 = datetime.now()

    # 1. Extract text
    try:
        text, parse_status = await extract_text(body)
    except asyncio.TimeoutError:
        text, parse_status = "", "failed"

    body_chars = len(text)

    if parse_status != "ok":
        # Persist a stub so we know we tried and failed — prevents re-parse
        # loops on the same broken PDF.
        try:
            await _upsert_pdf_doc(
                sha256=sha256, gs_uri=gs_uri, source_url=source_url,
                filename=filename, tier=tier, source_label=source_label,
                verdict=verdict, body_chars=0, text_preview="",
                embed_status="skipped", embedding_law=None, embedding_acc=None,
            )
        except Exception:
            pass
        elapsed_ms = int((datetime.now() - t0).total_seconds() * 1000)
        return IndexResult(sha256, f"parse_{parse_status}", 0, [], "skipped", elapsed_ms)

    # 2. Embed (best-effort, gated on key)
    law_vec, acc_vec, embed_status = await _maybe_embed(text)

    # 3. Persist :PdfDoc
    try:
        await _upsert_pdf_doc(
            sha256=sha256, gs_uri=gs_uri, source_url=source_url,
            filename=filename, tier=tier, source_label=source_label,
            verdict=verdict, body_chars=body_chars,
            text_preview=text[:TEXT_PREVIEW_CHARS],
            embed_status=embed_status,
            embedding_law=law_vec, embedding_acc=acc_vec,
        )
    except Exception as e:
        elapsed_ms = int((datetime.now() - t0).total_seconds() * 1000)
        return IndexResult(sha256, f"graph_failed:{type(e).__name__}", body_chars, [], embed_status, elapsed_ms)

    # 4. Link to taxonomy (uses only the extracted text — keyword pass)
    try:
        cats = await _link_categories(sha256, text, indexed_categories)
    except Exception:
        cats = []

    elapsed_ms = int((datetime.now() - t0).total_seconds() * 1000)
    return IndexResult(sha256, "indexed", body_chars, cats, embed_status, elapsed_ms)


# ── Helper: load taxonomy once at crawler startup ───────────────────────
async def load_indexed_categories():
    """Pull every :Category and pre-compile via categorizer.build_index."""
    from spain_tax.services.falkor import query_corpus
    from spain_tax.services.categorizer import build_index

    rows = await query_corpus(
        """
        MATCH (c:Category)
        RETURN c.canonical_id AS canonical_id,
               c.parent_canonical_id AS parent_canonical_id,
               c.tax AS tax,
               c.scope AS scope,
               c.keywords AS keywords,
               c.anchor_norms AS anchor_norms
        """
    )
    return build_index([dict(r) for r in rows])
