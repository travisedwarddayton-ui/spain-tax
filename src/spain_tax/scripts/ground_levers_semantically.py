"""Ground each :Lever in the top-K most-semantically-similar :Norm.

Now that all 11K :Norm nodes have Qwen3 embeddings, we can find each
Lever's most-relevant law by cosine similarity (rather than waiting for
human-curated grounding_norms YAML or DGT consulta crawls). The result
is :Lever-[:GROUNDED_IN {confidence}]->:Norm edges that the audit graph
emits as citations.

This is *semantic* grounding (vector similarity) not *legal* grounding
(human-checked anchor). It seeds the empty corpus with reasonable
defaults; a human or the DGT-consulta crawler will refine later.

Usage:
    FALKOR_PORT=6390 python -m spain_tax.scripts.ground_levers_semantically
    FALKOR_PORT=6390 python -m spain_tax.scripts.ground_levers_semantically --k 3 --min-score 0.55
"""

from __future__ import annotations
import argparse
import asyncio
import sys
from collections import Counter


async def main_async(top_k: int, min_score: float, dry_run: bool) -> int:
    from spain_tax.services.falkor import query_corpus, vector_topk
    from spain_tax.services.embeddings import embed_query

    rows = await query_corpus(
        """MATCH (l:Lever)
           RETURN l.canonical_id AS lid,
                  coalesce(l.name, '') AS name,
                  coalesce(l.description_md, '') AS desc,
                  coalesce(l.taxes_touched, []) AS taxes"""
    )
    print(f"=== ground_levers_semantically: {len(rows)} levers, k={top_k}, min_score={min_score} ===\n")

    counts = Counter()
    for r in rows:
        lid = r["lid"]
        text = f"{r['name']}. {r['desc']}"
        if not text.strip():
            counts["empty_text"] += 1
            continue

        # Embed the lever's combined name + description as a query vector
        vec = await embed_query(text, domain="law")
        if vec is None:
            counts["embed_failed"] += 1
            continue

        # Top-K against :Norm.embedding_law
        try:
            hits = await vector_topk(
                "Norm", "embedding_law", vec, k=top_k,
            )
        except Exception as e:
            counts[f"topk_exc:{type(e).__name__}"] += 1
            continue

        kept = [(h["canonical_id"], float(h["score"])) for h in hits
                if float(h["score"]) >= min_score]
        if not kept:
            counts["no_hits_above_threshold"] += 1
            continue

        if dry_run:
            print(f"  DRY {lid}:")
            for cid, score in kept[:5]:
                print(f"      {score:.3f}  {cid}")
            counts["would_ground"] += 1
            continue

        # Persist edges
        for cid, score in kept:
            try:
                await query_corpus(
                    """MATCH (l:Lever {canonical_id: $lid})
                       MATCH (n:Norm  {canonical_id: $cid})
                       MERGE (l)-[r:GROUNDED_IN]->(n)
                       SET r.confidence = $score,
                           r.method = 'semantic_topk'
                       RETURN 1 AS ok""",
                    {"lid": lid, "cid": cid, "score": score},
                )
                counts["edge_persisted"] += 1
            except Exception as e:
                counts[f"persist_exc:{type(e).__name__}"] += 1
        counts["lever_grounded"] += 1

    print()
    for k, v in sorted(counts.items(), key=lambda kv: -kv[1])[:15]:
        print(f"  {k:>40s}  {v:>4d}")

    final = await query_corpus(
        "MATCH (l:Lever)-[:GROUNDED_IN]->(:Norm) RETURN count(*) AS n"
    )
    print(f"\n  total :Lever-[:GROUNDED_IN]->:Norm edges now: {final[0]['n']}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--k", type=int, default=3, help="top-K norms per lever")
    p.add_argument("--min-score", type=float, default=0.55,
                   help="cosine similarity threshold (0..1)")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args(argv)
    return asyncio.run(main_async(args.k, args.min_score, args.dry_run))


if __name__ == "__main__":
    sys.exit(main())
