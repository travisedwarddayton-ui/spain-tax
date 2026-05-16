"""Seed `:Lever-[:GROUNDED_IN]->:Norm` edges from lever description_md.

Each :Lever has a `description_md` field that often references the
articles it's grounded in (e.g. "art. 14.1 d) LIVA", "art. 18.2 LIS").
We regex-extract those references, map them to canonical_ids that exist
in the corpus, and MERGE the edges.

This is a pragmatic v1 — perfect mapping requires DGT consultas (the
DEFENDED_BY edges). But GROUNDED_IN to the law itself is mostly mechanical
and gets every Lever at least 1-2 cites so the audit output has something
defensive to cite.

Idempotent: MERGE on the edge, so re-running just no-ops.

Usage:
    FALKOR_PORT=6390 python -m spain_tax.scripts.seed_lever_grounding
"""

from __future__ import annotations
import argparse
import asyncio
import re
import sys
from collections import Counter


# Common lever description patterns:
#   "art. 32.2 LIRPF"  →  canonical_id contains LEY.35.2006 + art.32
#   "art. 14 LIVA"     →  canonical_id contains LEY.37.1992 + art.14
#   "art. 18 LIS"      →  canonical_id contains LEY.27.2014 + art.18
#   "DGT V-1234-22"    →  canonical_id contains DGT.V.1234.2022
_LAW_ALIAS_TO_PREFIX: dict[str, str] = {
    "LIRPF":   "ES.LEY.35.2006",
    "LIVA":    "ES.LEY.37.1992",
    "LIS":     "ES.LEY.27.2014",
    "LGT":     "ES.LEY.58.2003",
    "LGSS":    "ES.LGSS",
    "RIRPF":   "ES.RD.439.2007",
    "RIVA":    "ES.RD.1624.1992",
    "RIS":     "ES.RD.634.2015",
    "PGC":     "ES.RD.1514.2007",
    "PGCPYME": "ES.RD.1515.2007",
}
_ART_PATTERN = re.compile(
    r"art(?:\.|ículo|s\.?)\s*(\d+(?:\.\d+)?(?:\s*bis|\s*ter|\s*quater)?)"
    r"[\s,\.;]*([A-Z]{3,8})",
    re.IGNORECASE,
)


async def main_async(dry_run: bool) -> int:
    from spain_tax.services.falkor import query_corpus

    rows = await query_corpus(
        """MATCH (l:Lever)
           RETURN l.canonical_id AS lid,
                  coalesce(l.description_md, '') AS desc,
                  coalesce(l.name, '') AS name"""
    )
    print(f"=== seed_lever_grounding: {len(rows)} levers ===\n")

    counts = Counter()
    edges_to_create: list[tuple[str, str]] = []

    for r in rows:
        lid = r["lid"]
        text = f"{r['name']} {r['desc']}"
        seen_targets: set[str] = set()

        for m in _ART_PATTERN.finditer(text):
            art = m.group(1).strip().replace(" ", "")
            alias = m.group(2).upper()
            prefix = _LAW_ALIAS_TO_PREFIX.get(alias)
            if not prefix:
                counts[f"unknown_alias:{alias}"] += 1
                continue
            # Match canonical_ids that contain this prefix + .art.N
            # (FalkorDB Cypher: just LIKE/STARTS WITH on canonical_id pattern)
            target_pattern = f"{prefix}.art.{art}"
            try:
                hits = await query_corpus(
                    "MATCH (n:Norm) WHERE n.canonical_id = $cid OR "
                    "n.canonical_id STARTS WITH $prefix RETURN n.canonical_id AS cid LIMIT 1",
                    {"cid": target_pattern, "prefix": target_pattern + "."},
                )
            except Exception:
                hits = []
            if not hits:
                counts[f"no_norm_for:{target_pattern}"] += 1
                continue
            target = hits[0]["cid"]
            if target in seen_targets:
                continue
            seen_targets.add(target)
            edges_to_create.append((lid, target))
            counts[f"matched_{alias}"] += 1

    print(f"  {len(edges_to_create)} candidate edges to create\n")
    if dry_run:
        for lid, tgt in edges_to_create[:10]:
            print(f"  DRY: {lid} -[:GROUNDED_IN]-> {tgt}")
        return 0

    persisted = 0
    for lid, tgt in edges_to_create:
        try:
            await query_corpus(
                """MATCH (l:Lever {canonical_id: $lid})
                   MATCH (n:Norm  {canonical_id: $tgt})
                   MERGE (l)-[:GROUNDED_IN]->(n)
                   RETURN 1 AS ok""",
                {"lid": lid, "tgt": tgt},
            )
            persisted += 1
        except Exception as e:
            counts[f"persist_exc:{type(e).__name__}"] += 1

    print(f"  persisted {persisted} edges\n")
    for k, v in sorted(counts.items(), key=lambda kv: -kv[1])[:15]:
        print(f"  {k:>40s}  {v:>4d}")

    # Final count
    final = await query_corpus(
        "MATCH (l:Lever)-[:GROUNDED_IN]->(:Norm) RETURN count(*) AS n"
    )
    print(f"\n  total :Lever-[:GROUNDED_IN]->:Norm edges now: {final[0]['n']}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args(argv)
    return asyncio.run(main_async(args.dry_run))


if __name__ == "__main__":
    sys.exit(main())
