"""Vertical proof-of-life: fetch + parse + classify + index ONE document.

Default target: BOE-A-2006-20764 (LIRPF — the foundation of autónomo IRPF).

What this exercises end-to-end:
  • adapter_registry → BOEAdapter
  • services/fetcher → polite httpx + conditional GET
  • services/storage_gcs → CAS upload (or skips if no GCS creds)
  • services/falkor → :FetchEvent + :Norm upsert via Cypher
  • services/embeddings → voyage-law-2 dual call (or skips if no VOYAGE_API_KEY)
  • services/llm_router → classify_norm against local Qwen (or skips if unreachable)
  • doc_graph → the whole flow as a compiled LangGraph

This is the integration test the schema-and-services contract was designed
to pass. Each missing dependency degrades gracefully with a warning.

Usage:
    python -m spain_tax.scripts.smoke_one_doc
    python -m spain_tax.scripts.smoke_one_doc --boe-id BOE-A-2003-23186
    python -m spain_tax.scripts.smoke_one_doc --skip-falkor   # parse-only
"""

from __future__ import annotations
import argparse
import asyncio
import sys
import traceback
from datetime import datetime


DEFAULT_BOE_ID = "BOE-A-2006-20764"   # LIRPF


async def main_async(boe_id: str, skip_falkor: bool = False, skip_embed: bool = False,
                      skip_classify: bool = False) -> int:
    print(f"=== smoke_one_doc: {boe_id} ===\n")
    started = datetime.utcnow()

    # ── 1. construct minimal DocState ────────────────────────────────
    # /buscar/act.php is the robots-permitted consolidated-text surface.
    # /diario_boe/xml.php is disallowed by BOE robots.txt for `*` UA.
    url = f"https://www.boe.es/buscar/act.php?id={boe_id}"
    state = {
        "url": url,
        "actor_id": "ES.LEGISLATIVO.CORTES",
        "channel_id": "boe",
        "raw_bytes": None,
        "raw_sha": None,
        "raw_uri": None,
        "text": None,
        "norm": None,
        "parse_attempts": 0,
        "parser_version_used": "",
        "classification_done": False,
        "xrefs_resolved": 0,
        "chunks_embedded_law": 0,
        "chunks_embedded_acc": 0,
        "indexed": False,
        "audit_score": 0.0,
        "failure": None,
        "run_id": f"smoke-{int(started.timestamp())}",
    }

    # ── 2. step-by-step (more legible than compiling the whole graph
    #      for a smoke test; same node functions invoked directly) ─────
    from spain_tax.graphs import doc_graph as DG
    summary: list[tuple[str, str]] = []

    try:
        upd = await DG.fetch_raw(state)
        state.update(upd)
        if state.get("failure"):
            summary.append(("fetch_raw", f"FAIL {state['failure']['error']}"))
            return _report(summary, started, exit=1)
        summary.append(("fetch_raw", f"ok {len(state.get('raw_bytes') or b'')} bytes "
                                       f"ct={state.get('content_type_hint','?')}"))
    except Exception as e:
        summary.append(("fetch_raw", f"EXC {type(e).__name__}: {e}"))
        traceback.print_exc()
        return _report(summary, started, exit=1)

    # store_blob_gcs — skip silently if no creds
    try:
        upd = await DG.store_blob_gcs(state)
        state.update(upd)
        summary.append(("store_blob_gcs", f"ok sha={(state.get('raw_sha') or '')[:12]}…"))
    except Exception as e:
        summary.append(("store_blob_gcs", f"WARN {type(e).__name__}: {e} (continuing)"))

    try:
        upd = await DG.extract_text(state)
        state.update(upd)
        summary.append(("extract_text", f"ok {len(state.get('text') or '')} chars"))
    except Exception as e:
        summary.append(("extract_text", f"WARN {type(e).__name__}: {e}"))

    try:
        upd = await DG.parse_structure(state)
        state.update(upd)
        if state.get("failure"):
            summary.append(("parse_structure", f"FAIL {state['failure']['error']}"))
            return _report(summary, started, exit=1)
        n = state.get("norm")
        summary.append(("parse_structure", f"ok canonical_id={n.canonical_id if n else '?'} "
                                            f"kind={n.kind.value if n else '?'} "
                                            f"chars={n.body_chars if n else 0}"))
    except Exception as e:
        summary.append(("parse_structure", f"EXC {type(e).__name__}: {e}"))
        traceback.print_exc()
        return _report(summary, started, exit=1)

    if not skip_classify:
        try:
            upd = await DG.classify_llm(state)
            state.update(upd)
            n = state.get("norm")
            summary.append(("classify_llm", f"ok taxes={[t.value for t in (n.taxes_touched or [])]} "
                                              f"autonomo_rel={n.autonomo_relevance:.2f}"))
        except Exception as e:
            summary.append(("classify_llm", f"WARN {type(e).__name__}: {e} (continuing)"))

    if not skip_embed:
        try:
            upd = await DG.embed_dual(state)
            state.update(upd)
            n = state.get("norm")
            law_dim = len(n.embedding_law) if n and n.embedding_law else 0
            acc_dim = len(n.embedding_acc) if n and n.embedding_acc else 0
            summary.append(("embed_dual", f"ok law_vec={law_dim}d acc_vec={acc_dim}d"))
        except Exception as e:
            summary.append(("embed_dual", f"WARN {type(e).__name__}: {e}"))

    if not skip_falkor:
        try:
            upd = await DG.upsert_norm_falkordb(state)
            state.update(upd)
            summary.append(("upsert_norm_falkordb", f"ok indexed={state.get('indexed', False)}"))
        except Exception as e:
            summary.append(("upsert_norm_falkordb", f"FAIL {type(e).__name__}: {e}"))
            traceback.print_exc()

    return _report(summary, started, exit=0)


def _report(summary, started, exit: int = 0) -> int:
    print("\n--- step-by-step ---")
    for name, status in summary:
        marker = "✓" if status.startswith("ok") else ("!" if status.startswith("WARN") else "✗")
        print(f"  {marker} {name:25s} {status}")
    elapsed = (datetime.utcnow() - started).total_seconds()
    print(f"\n--- {elapsed:.1f}s elapsed; exit={exit} ---")
    return exit


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--boe-id", default=DEFAULT_BOE_ID)
    p.add_argument("--skip-falkor", action="store_true",
                   help="Don't try to write to FalkorDB (parse-only smoke)")
    p.add_argument("--skip-embed", action="store_true",
                   help="Don't call Voyage embeddings")
    p.add_argument("--skip-classify", action="store_true",
                   help="Don't call the classification LLM")
    args = p.parse_args(argv)
    return asyncio.run(main_async(
        args.boe_id,
        skip_falkor=args.skip_falkor,
        skip_embed=args.skip_embed,
        skip_classify=args.skip_classify,
    ))


if __name__ == "__main__":
    sys.exit(main())
