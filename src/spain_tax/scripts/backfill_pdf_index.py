"""Backfill :PdfDoc nodes for every PDF already in the GCS bucket.

The crawler now indexes PDFs onto FalkorDB as it downloads, but the bucket
already contains 700+ blobs from earlier runs that predate the indexer.
This script walks the ``raw/sha256/`` prefix, downloads each blob, and
runs ``pdf_indexer.index_pdf_to_graph`` against it — same idempotent
pipeline the live crawler uses.

Skipped:
  - Blobs whose sha256 already has a :PdfDoc node with body_chars > 0
    (set --reindex to force re-parse + re-embed)

Usage:
    FALKOR_PORT=6390 python -m spain_tax.scripts.backfill_pdf_index
    FALKOR_PORT=6390 python -m spain_tax.scripts.backfill_pdf_index --concurrency 16
    FALKOR_PORT=6390 python -m spain_tax.scripts.backfill_pdf_index --reindex
"""

from __future__ import annotations
import argparse
import asyncio
import sys
import time
from collections import Counter


async def main_async(concurrency: int, reindex: bool, max_blobs: int, bucket_name: str, prefix: str) -> int:
    from google.cloud import storage
    from spain_tax.services.pdf_indexer import (
        index_pdf_to_graph, load_indexed_categories,
    )
    from spain_tax.services.falkor import query_corpus

    indexed_categories = await load_indexed_categories()
    print(f"=== backfill_pdf_index: {len(indexed_categories)} categories loaded ===\n")

    # Snapshot which sha256s already have a populated node — saves a Falkor
    # round-trip per blob.
    existing_rows = await query_corpus(
        "MATCH (p:PdfDoc) WHERE coalesce(p.body_chars, 0) > 0 RETURN p.sha256 AS sha"
    )
    already_indexed = {r["sha"] for r in existing_rows}
    print(f"  {len(already_indexed)} :PdfDoc nodes already indexed in graph")

    bucket = storage.Client().bucket(bucket_name)
    print(f"  walking gs://{bucket_name}/{prefix}…")
    blob_iter = bucket.list_blobs(prefix=prefix)

    sem = asyncio.Semaphore(concurrency)
    counts = Counter()
    started = time.monotonic()
    tasks: list[asyncio.Task] = []

    async def _process(b) -> None:
        async with sem:
            try:
                sha = b.name.rsplit("/", 1)[-1].replace(".pdf", "")
                if not reindex and sha in already_indexed:
                    counts["skipped_already_indexed"] += 1
                    return
                body = await asyncio.to_thread(b.download_as_bytes)
                result = await index_pdf_to_graph(
                    sha256=sha,
                    body=body,
                    gs_uri=f"gs://{bucket_name}/{b.name}",
                    source_url=f"backfill://{sha[:12]}",
                    filename=b.name.rsplit("/", 1)[-1],
                    tier=0,
                    source_label="backfill",
                    verdict={"decision": "TAX", "score": 0.5, "method": "backfill", "matched_terms": []},
                    indexed_categories=indexed_categories,
                )
                counts[result.decision] += 1
                if result.embed_status == "done":
                    counts["embedded"] += 1
                if counts[result.decision] % 50 == 0:
                    elapsed = time.monotonic() - started
                    sys.stdout.write(
                        f"  [{int(elapsed):>4d}s]  "
                        f"indexed={counts['indexed']:>4d}  "
                        f"skipped={counts['skipped_already_indexed']:>4d}  "
                        f"parse_failed={counts['parse_failed']:>3d}  "
                        f"parse_empty={counts['parse_empty']:>3d}  "
                        f"embedded={counts['embedded']:>4d}\n"
                    )
                    sys.stdout.flush()
            except Exception as e:
                counts["exception"] += 1
                print(f"  EXC {b.name}: {type(e).__name__}: {str(e)[:80]}", flush=True)

    n_seen = 0
    for b in blob_iter:
        n_seen += 1
        if max_blobs and n_seen > max_blobs:
            break
        if not b.name.endswith(".pdf"):
            continue
        tasks.append(asyncio.create_task(_process(b)))
        # Cap pending task list — back-pressure on the producer
        if len(tasks) >= concurrency * 4:
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            tasks = list(pending)

    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)

    elapsed = time.monotonic() - started
    print()
    print(f"=== done in {elapsed:.1f}s ===")
    for k, v in sorted(counts.items(), key=lambda kv: -kv[1]):
        print(f"  {k:>30s}  {v:>5d}")

    # Final graph counts
    rows = await query_corpus("MATCH (p:PdfDoc) RETURN count(p) AS n")
    print(f"\n  total :PdfDoc nodes in graph: {rows[0]['n']}")
    rows = await query_corpus(
        "MATCH (p:PdfDoc)-[r:CATEGORIZED_AS]->(:Category) RETURN count(r) AS n"
    )
    print(f"  total [:CATEGORIZED_AS] edges: {rows[0]['n']}")
    rows = await query_corpus(
        "MATCH (p:PdfDoc) WHERE p.embedding_law IS NOT NULL RETURN count(p) AS n"
    )
    print(f"  PDFs with embedding_law:      {rows[0]['n']}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--concurrency", type=int, default=8,
                   help="How many PDFs to parse + upsert in parallel")
    p.add_argument("--reindex", action="store_true",
                   help="Re-parse + re-embed PDFs that already have :PdfDoc nodes")
    p.add_argument("--max-blobs", type=int, default=0,
                   help="Cap blobs walked (0 = unlimited)")
    p.add_argument("--bucket", default="spain-tax-corpus-eu")
    p.add_argument("--prefix", default="raw/sha256/")
    args = p.parse_args(argv)
    return asyncio.run(main_async(args.concurrency, args.reindex,
                                   args.max_blobs, args.bucket, args.prefix))


if __name__ == "__main__":
    sys.exit(main())
