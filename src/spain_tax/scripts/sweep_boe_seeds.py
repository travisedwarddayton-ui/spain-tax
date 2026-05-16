"""Sweep all 21 BOE tax-law seeds end-to-end.

Drives the same node functions smoke_one_doc uses, but iterates the full
TAX_LAW_SEEDS_BOE_A list. For each seed:
  • fetch via /buscar/act.php (robots-permitted)
  • parse → :Norm with derived rango/kind/branch
  • upsert into FalkorDB
  • record :FetchEvent → :Norm

Skips embed + LLM classify (those need external services). The point is to
prove the BOE channel parses every rango correctly across the seed list.

Usage:
    python -m spain_tax.scripts.sweep_boe_seeds
    python -m spain_tax.scripts.sweep_boe_seeds --limit 5
"""

from __future__ import annotations
import argparse
import asyncio
import sys
import traceback
from datetime import datetime

from spain_tax.adapters.boe import TAX_LAW_SEEDS_BOE_A


async def _process_one(boe_id: str, run_id: str) -> tuple[bool, str]:
    """Returns (ok, summary_string)."""
    from spain_tax.graphs import doc_graph as DG

    url = f"https://www.boe.es/buscar/act.php?id={boe_id}"
    state = {
        "url": url,
        "actor_id": "ES.LEGISLATIVO.CORTES",
        "channel_id": "boe",
        "raw_bytes": None, "raw_sha": None, "raw_uri": None,
        "text": None, "norm": None,
        "parse_attempts": 0, "parser_version_used": "",
        "classification_done": False, "xrefs_resolved": 0,
        "chunks_embedded_law": 0, "chunks_embedded_acc": 0,
        "indexed": False, "audit_score": 0.0,
        "failure": None, "run_id": run_id,
    }
    try:
        upd = await DG.fetch_raw(state); state.update(upd)
        if state.get("failure"):
            return False, f"fetch FAIL {state['failure']['error']}"
        # store_blob_gcs may 404 (bucket not provisioned) — non-fatal.
        try:
            upd = await DG.store_blob_gcs(state); state.update(upd)
        except Exception:
            pass
        upd = await DG.extract_text(state); state.update(upd)
        upd = await DG.parse_structure(state); state.update(upd)
        if state.get("failure"):
            return False, f"parse FAIL {state['failure']['error']}"
        n = state.get("norm")
        upd = await DG.upsert_norm_falkordb(state); state.update(upd)
        return True, (f"{n.kind.value:11s} "
                       f"chars={n.body_chars:>7d} "
                       f"id={n.canonical_id:25s} "
                       f"title={(n.title[:60] + '…') if len(n.title) > 60 else n.title}")
    except Exception as e:
        return False, f"EXC {type(e).__name__}: {e}"


async def main_async(limit: int) -> int:
    seeds = TAX_LAW_SEEDS_BOE_A[:limit] if limit > 0 else TAX_LAW_SEEDS_BOE_A
    started = datetime.utcnow()
    run_id = f"sweep-{int(started.timestamp())}"
    print(f"=== sweep_boe_seeds: {len(seeds)} docs (run_id={run_id}) ===\n")

    passes = 0
    fails: list[tuple[str, str]] = []
    for i, boe_id in enumerate(seeds, 1):
        ok, summary = await _process_one(boe_id, run_id)
        marker = "✓" if ok else "✗"
        print(f"  [{i:2d}/{len(seeds):2d}] {marker} {boe_id:20s} {summary}")
        if ok:
            passes += 1
        else:
            fails.append((boe_id, summary))

    elapsed = (datetime.utcnow() - started).total_seconds()
    print(f"\n--- {passes}/{len(seeds)} ok in {elapsed:.1f}s ---")
    if fails:
        print("\nFailures:")
        for boe_id, msg in fails:
            print(f"  ✗ {boe_id}: {msg}")
    return 0 if not fails else 1


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--limit", type=int, default=0,
                   help="Process only the first N seeds (0 = all)")
    args = p.parse_args(argv)
    return asyncio.run(main_async(args.limit))


if __name__ == "__main__":
    sys.exit(main())
