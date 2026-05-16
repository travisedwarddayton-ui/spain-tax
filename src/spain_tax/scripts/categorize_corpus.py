"""Categorize every :Norm in the corpus → :Category via [:CATEGORIZED_AS] edges.

Walks the 11K-node :Norm space (parents + Articulos + Apartados), runs
``categorizer.categorize_norm`` against the seeded :Category index, and
MERGEs the resulting (Norm)-[:CATEGORIZED_AS]->(:Category) edges.

Reports per-category coverage at the end so we can see which leaves are
actually populated and which are dead weight.

Usage:
    python -m spain_tax.scripts.categorize_corpus
    python -m spain_tax.scripts.categorize_corpus --kind Apartado    # one kind only
    python -m spain_tax.scripts.categorize_corpus --dry-run
    python -m spain_tax.scripts.categorize_corpus --batch 500
"""

from __future__ import annotations
import argparse
import asyncio
import sys
from collections import Counter
from datetime import datetime


async def main_async(only_kind: str | None, dry_run: bool, batch: int) -> int:
    from spain_tax.services.falkor import query_corpus
    from spain_tax.services.categorizer import build_index, categorize_norm

    started = datetime.utcnow()

    # ── Load every :Category as a dict for the indexer ───────────────
    cat_rows = await query_corpus(
        """MATCH (c:Category)
           RETURN c.canonical_id AS canonical_id,
                  c.parent_canonical_id AS parent_canonical_id,
                  c.tax AS tax,
                  c.scope AS scope,
                  c.keywords AS keywords,
                  c.anchor_norms AS anchor_norms"""
    )
    print(f"=== categorize_corpus: {len(cat_rows)} categories indexed ===\n")
    indexed = build_index([dict(r) for r in cat_rows])

    # ── Pull Norms in batches ────────────────────────────────────────
    where_kind = f"AND n.kind = '{only_kind}'" if only_kind else ""
    count_rows = await query_corpus(
        f"""MATCH (n:Norm) WHERE coalesce(n.body_chars, 0) > 0 {where_kind}
            RETURN count(n) AS total"""
    )
    total = count_rows[0]["total"] if count_rows else 0
    print(f"  {total} norm bodies to categorize  (batch={batch})")
    print(f"  dry_run={dry_run}\n")

    coverage: Counter = Counter()
    method_counts: Counter = Counter()
    norms_processed = 0
    edges_persisted = 0
    skip_no_assign = 0

    offset = 0
    while offset < total:
        rows = await query_corpus(
            f"""MATCH (n:Norm) WHERE coalesce(n.body_chars, 0) > 0 {where_kind}
                RETURN n.canonical_id AS cid,
                       n.body_md AS body,
                       coalesce(n.parent_norm_canonical_id, n.canonical_id) AS parent
                ORDER BY n.canonical_id
                SKIP $skip LIMIT $limit""",
            {"skip": offset, "limit": batch},
        )
        if not rows:
            break

        # Collect edges to persist in this batch
        for r in rows:
            assignments = categorize_norm(
                norm_canonical_id=r["cid"],
                body_md=r.get("body") or "",
                parent_norm_canonical_id=r.get("parent") or r["cid"],
                indexed=indexed,
            )
            norms_processed += 1
            if not assignments:
                skip_no_assign += 1
                continue

            for a in assignments:
                coverage[a.category_canonical_id] += 1
                method_counts[a.method] += 1

            if dry_run:
                continue

            # Persist edges (one Cypher per norm — combines all assignments)
            for a in assignments:
                await query_corpus(
                    """MATCH (n:Norm {canonical_id: $nid})
                       MATCH (c:Category {canonical_id: $cid})
                       MERGE (n)-[r:CATEGORIZED_AS]->(c)
                       SET r.score = $score,
                           r.method = $method,
                           r.matched_keywords = $matched""",
                    {
                        "nid": a.norm_canonical_id,
                        "cid": a.category_canonical_id,
                        "score": a.score,
                        "method": a.method,
                        "matched": a.matched_keywords or [],
                    },
                )
                edges_persisted += 1

        offset += batch
        if offset % (batch * 10) == 0 or offset >= total:
            print(f"  [{min(offset,total):>6d}/{total}] processed  "
                  f"({edges_persisted} edges, "
                  f"{(datetime.utcnow()-started).total_seconds():.1f}s elapsed)")

    elapsed = (datetime.utcnow() - started).total_seconds()
    print(f"\n--- {norms_processed} norms classified in {elapsed:.1f}s ---")
    print(f"    {edges_persisted} :CATEGORIZED_AS edges persisted")
    print(f"    {skip_no_assign} norms got 0 assignments (no anchor + no keyword hit)")
    print(f"    methods: {dict(method_counts)}")
    print()

    # ── Coverage report ──────────────────────────────────────────────
    print("=== category coverage (top 30) ===")
    print(f"{'#':>3} {'category':45s} {'norms':>8s}")
    for i, (cid, n) in enumerate(coverage.most_common(30), 1):
        print(f"{i:>3} {cid:45s} {n:>8d}")
    print()

    # Empty leaves
    empty_leaves = []
    for cat in cat_rows:
        if cat["canonical_id"] not in coverage:
            empty_leaves.append(cat["canonical_id"])
    if empty_leaves:
        print(f"=== {len(empty_leaves)} categories with ZERO assignments ===")
        for cid in sorted(empty_leaves):
            print(f"  · {cid}")

    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--kind", default=None,
                   help="Only categorize Norms with this kind (e.g. Apartado, Articulo, Ley)")
    p.add_argument("--dry-run", action="store_true",
                   help="Compute assignments but don't persist edges")
    p.add_argument("--batch", type=int, default=300,
                   help="Read this many Norms per Cypher batch (default: %(default)d)")
    args = p.parse_args(argv)
    return asyncio.run(main_async(args.kind, args.dry_run, args.batch))


if __name__ == "__main__":
    sys.exit(main())
