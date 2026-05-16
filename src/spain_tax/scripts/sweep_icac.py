"""Sweep ICAC consultas — second channel after BOE.

Discovers BOICAC consulta PDFs from the official hub
``https://www.icac.gob.es/contabilidad/consultas-boicac`` and parses
each into a :Norm node in ``spain_tax_corpus``.

Each consulta is one short PDF (~50-200 KB, 1-3 pages). The full
historical archive runs to ~145 BOICAC bulletins × ~5 consultas =
~700 docs. This script accepts ``--limit N`` to cap; default 30 to
keep the bulletin sample wide while bounding fetch cost.

Usage:
    python -m spain_tax.scripts.sweep_icac
    python -m spain_tax.scripts.sweep_icac --limit 50
"""

from __future__ import annotations
import argparse
import asyncio
import re
import sys
from datetime import datetime
from urllib.parse import unquote

import httpx


HUB_URL = "https://www.icac.gob.es/contabilidad/consultas-boicac"
UA = "spain-tax-corpus/0.1 (research crawler; respects robots.txt)"


async def _discover_consulta_pdfs(client: httpx.AsyncClient) -> list[str]:
    """Walk the hub page, return de-duplicated absolute PDF URLs."""
    r = await client.get(HUB_URL, timeout=30.0)
    r.raise_for_status()
    rx = re.compile(r'href="(https://www\.icac\.gob\.es/sites/default/files/[^"]+\.pdf)"', re.IGNORECASE)
    urls: list[str] = []
    seen: set[str] = set()
    for m in rx.finditer(r.text):
        u = m.group(1)
        # Filter to only consulta-shaped filenames (BOICAC, Consulta, B143…)
        fname = unquote(u.rsplit("/", 1)[-1]).lower()
        if "boicac" in fname or "consulta" in fname:
            if u not in seen:
                seen.add(u)
                urls.append(u)
    return urls


async def _process_one(boicac_url: str, run_id: str) -> tuple[bool, str]:
    """Returns (ok, summary)."""
    from spain_tax.graphs import doc_graph as DG

    state = {
        "url": boicac_url,
        "actor_id": "ES.REG.ICAC",
        "channel_id": "icac",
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
        # Conditional GET hit — doc already in corpus; idempotent re-pull, no parse needed.
        if state.get("skipped_304"):
            return True, "cached (304 Not Modified)"
        try:
            upd = await DG.store_blob_gcs(state); state.update(upd)
        except Exception:
            pass
        upd = await DG.parse_structure(state); state.update(upd)
        if state.get("failure"):
            return False, f"parse FAIL {state['failure']['error']}"
        n = state.get("norm")
        if n is None:
            return False, "parse produced no Norm (unexpected empty body?)"
        upd = await DG.upsert_norm_falkordb(state); state.update(upd)
        return True, (f"chars={n.body_chars:>6d} id={n.canonical_id:30s}  "
                       f"title={(n.title[:55] + '…') if len(n.title) > 55 else n.title}")
    except Exception as e:
        return False, f"EXC {type(e).__name__}: {e}"


async def main_async(limit: int) -> int:
    started = datetime.utcnow()
    run_id = f"icac-sweep-{int(started.timestamp())}"
    print(f"=== sweep_icac: discover via {HUB_URL} ===\n")

    async with httpx.AsyncClient(headers={"User-Agent": UA}) as client:
        all_urls = await _discover_consulta_pdfs(client)
    print(f"  discovered {len(all_urls)} consulta PDFs")
    urls = all_urls[:limit] if limit > 0 else all_urls
    print(f"  processing {len(urls)} (limit={limit or 'none'})\n")

    passes = 0
    fails: list[tuple[str, str]] = []
    for i, url in enumerate(urls, 1):
        fname = unquote(url.rsplit("/", 1)[-1])[:40]
        ok, summary = await _process_one(url, run_id)
        marker = "✓" if ok else "✗"
        print(f"  [{i:3d}/{len(urls):3d}] {marker} {fname:42s}  {summary}")
        if ok:
            passes += 1
        else:
            fails.append((fname, summary))

    elapsed = (datetime.utcnow() - started).total_seconds()
    print(f"\n--- {passes}/{len(urls)} ok in {elapsed:.1f}s ---")
    if fails:
        print(f"\n{len(fails)} failure(s):")
        for fname, msg in fails[:10]:
            print(f"  ✗ {fname}: {msg}")
    return 0 if not fails else 1


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--limit", type=int, default=30,
                   help="Process only the first N consultas (0 = all)")
    args = p.parse_args(argv)
    return asyncio.run(main_async(args.limit))


if __name__ == "__main__":
    sys.exit(main())
