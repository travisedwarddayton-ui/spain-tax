"""Backfill `embedding_law` + `embedding_acc` for every :Norm with a body.

The corpus has ~11K :Norm nodes (Norm + Articulo + Apartado), ALL of which
were ingested before VOYAGE_API_KEY existed on this box, so none of them
have vectors. Every `vector_topk` call (in optimise, audit, runtime API)
has been returning empty results since the corpus was built — keyword and
structural retrieval still worked, semantic retrieval did not.

This script walks every :Norm with `body_chars > 0`, runs
``services.embeddings.embed_text_dual`` against the body text, and writes
``embedding_law`` (always) + ``embedding_acc`` (if accounting_topics
present) back onto the node.

Idempotent: skips norms that already have an embedding unless --reindex.

Domain logic mirrors `doc_graph.embed_dual`:
  - law vector when autonomo_relevance > 0.1 OR accountant_relevance > 0.5
  - acc vector when accounting_topics is non-empty
  - if both flags are False, default to embedding the law vector (better
    than skipping; we'd rather have a usable vector for retrieval)

Usage:
    FALKOR_PORT=6390 python -m spain_tax.scripts.backfill_norm_embeddings
    FALKOR_PORT=6390 python -m spain_tax.scripts.backfill_norm_embeddings --reindex
    FALKOR_PORT=6390 python -m spain_tax.scripts.backfill_norm_embeddings --kind Apartado
"""

from __future__ import annotations
import argparse
import asyncio
import sys
import time
from collections import Counter


async def main_async(reindex: bool, only_kind: str | None,
                      concurrency: int, batch: int) -> int:
    from spain_tax.services.falkor import query_corpus
    from spain_tax.services.embeddings import (
        embed_text_dual, LAW_MODEL, ACC_MODEL,
    )

    started = time.monotonic()
    print(f"=== backfill_norm_embeddings — model={LAW_MODEL} ===\n")

    where = "WHERE coalesce(n.body_chars, 0) > 0"
    if only_kind:
        where += f" AND n.kind = '{only_kind}'"
    if not reindex:
        where += " AND n.embedding_law IS NULL"

    rows = await query_corpus(
        f"""MATCH (n:Norm) {where}
            RETURN n.canonical_id AS cid,
                   n.body_md AS body,
                   coalesce(n.autonomo_relevance, 0.0) AS aut,
                   coalesce(n.accountant_relevance, 0.0) AS acc,
                   coalesce(n.accounting_topics, []) AS topics
            ORDER BY n.canonical_id"""
    )
    print(f"  {len(rows)} :Norm nodes to embed  (reindex={reindex} kind={only_kind})")
    if not rows:
        print("  nothing to do.")
        return 0

    sem = asyncio.Semaphore(concurrency)
    counts = Counter()
    total = len(rows)

    async def _embed_one(row) -> None:
        async with sem:
            cid = row["cid"]
            body = row.get("body") or ""
            if not body.strip():
                counts["empty_body"] += 1
                return
            aut = float(row.get("aut") or 0.0)
            acc = float(row.get("acc") or 0.0)
            topics = row.get("topics") or []
            has_law = aut > 0.1 or acc > 0.5
            has_acc = bool(topics)
            if not has_law and not has_acc:
                # Default to law — better a usable vector than no vector.
                has_law = True
            try:
                law_vec, acc_vec = await embed_text_dual(
                    text=body,
                    domains=("law" if has_law else None,
                             "acc" if has_acc else None),
                )
            except Exception as e:
                counts[f"embed_exc:{type(e).__name__}"] += 1
                return

            props_to_set: dict = {}
            if law_vec is not None:
                props_to_set["embedding_law"] = law_vec
                props_to_set["embedding_law_model"] = LAW_MODEL
            if acc_vec is not None:
                props_to_set["embedding_acc"] = acc_vec
                props_to_set["embedding_acc_model"] = ACC_MODEL
            if not props_to_set:
                counts["embed_returned_none"] += 1
                return

            try:
                await query_corpus(
                    "MATCH (n:Norm {canonical_id: $cid}) SET n += $props RETURN 1 AS ok",
                    {"cid": cid, "props": props_to_set},
                )
                counts["embedded"] += 1
                if law_vec is not None:
                    counts["with_law"] += 1
                if acc_vec is not None:
                    counts["with_acc"] += 1
            except Exception as e:
                counts[f"persist_exc:{type(e).__name__}"] += 1

            if counts["embedded"] % 100 == 0 and counts["embedded"] > 0:
                elapsed = time.monotonic() - started
                rate = counts["embedded"] / elapsed
                eta = (total - counts["embedded"]) / rate if rate > 0 else 0
                sys.stdout.write(
                    f"  [{int(elapsed):>4d}s]  "
                    f"embedded={counts['embedded']:>5d}/{total}  "
                    f"law={counts['with_law']:>5d}  acc={counts['with_acc']:>5d}  "
                    f"rate={rate:.2f}/s  ETA={int(eta)}s\n"
                )
                sys.stdout.flush()

    # Process in chunks of `batch` to bound the asyncio task list size.
    for start in range(0, total, batch):
        chunk = rows[start:start + batch]
        await asyncio.gather(*[_embed_one(r) for r in chunk],
                              return_exceptions=True)

    elapsed = time.monotonic() - started
    print()
    print(f"=== done in {elapsed:.1f}s ===")
    for k, v in sorted(counts.items(), key=lambda kv: -kv[1]):
        print(f"  {k:>30s}  {v:>5d}")

    final = await query_corpus(
        "MATCH (n:Norm) WHERE n.embedding_law IS NOT NULL RETURN count(n) AS n"
    )
    print(f"\n  total :Norm with embedding_law: {final[0]['n']}")
    final = await query_corpus(
        "MATCH (n:Norm) WHERE n.embedding_acc IS NOT NULL RETURN count(n) AS n"
    )
    print(f"  total :Norm with embedding_acc: {final[0]['n']}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--reindex", action="store_true",
                   help="Re-embed norms even if they already have a vector")
    p.add_argument("--kind", default=None,
                   help="Only embed one :Norm sub-label (Norm | Articulo | Apartado)")
    p.add_argument("--concurrency", type=int, default=24,
                   help="Concurrent producers (GPU access is serialized via "
                        "embeddings._GPU_SEM regardless)")
    p.add_argument("--batch", type=int, default=200,
                   help="Tasks per asyncio.gather batch (memory bound)")
    args = p.parse_args(argv)
    return asyncio.run(main_async(args.reindex, args.kind,
                                   args.concurrency, args.batch))


if __name__ == "__main__":
    sys.exit(main())
