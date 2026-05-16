"""Seed the Spain-tax taxonomy → :Category nodes + :HAS_CHILD edges.

Reads ``catalog/taxonomy.yaml`` and MERGEs each entry as a :Category node.
Each entry's ``parent`` field becomes a [:HAS_CHILD] edge from parent → child.

Idempotent: re-running upserts by canonical_id.

Usage:
    python -m spain_tax.scripts.seed_taxonomy
    python -m spain_tax.scripts.seed_taxonomy --dry-run
"""

from __future__ import annotations
import argparse
import asyncio
import sys
from pathlib import Path

import yaml


SEED_PATH = Path(__file__).resolve().parents[1] / "catalog" / "taxonomy.yaml"


async def main_async(dry_run: bool = False) -> int:
    raw = yaml.safe_load(SEED_PATH.read_text(encoding="utf-8"))
    cats = raw.get("categories") or []
    print(f"=== seed_taxonomy: {len(cats)} categories ===\n")

    if dry_run:
        roots = [c for c in cats if not c.get("parent")]
        leaves = [c for c in cats if c.get("parent") and not _has_children(c, cats)]
        print(f"  roots:  {len(roots)}")
        print(f"  leaves: {len(leaves)}")
        print(f"  branches: {len(cats) - len(roots) - len(leaves)}")
        for r in roots:
            child_count = sum(1 for c in cats if (c.get("parent") or "") == r["id"])
            print(f"    {r['id']:25s}  {child_count} direct children  ({r['name'][:50]})")
        return 0

    from spain_tax.services.falkor import query_corpus
    from spain_tax.schema.category import Category

    upserted = 0
    edges_created = 0
    for raw_cat in cats:
        cat = Category(
            canonical_id=raw_cat["id"],
            name=raw_cat["name"],
            parent_canonical_id=raw_cat.get("parent") or None,
            tax=raw_cat.get("tax") or "",
            scope=raw_cat.get("scope") or "both",
            keywords=list(raw_cat.get("keywords") or []),
            anchor_norms=list(raw_cat.get("anchor_norms") or []),
        )
        await query_corpus(
            "MERGE (c:Category {canonical_id: $cid}) SET c += $props",
            {"cid": cat.canonical_id, "props": cat.to_cypher_props()},
        )
        upserted += 1

        # parent → child edge
        if cat.parent_canonical_id:
            res = await query_corpus(
                """MATCH (p:Category {canonical_id: $pid})
                   MATCH (c:Category {canonical_id: $cid})
                   MERGE (p)-[:HAS_CHILD]->(c)
                   RETURN 1 AS ok""",
                {"pid": cat.parent_canonical_id, "cid": cat.canonical_id},
            )
            if res:
                edges_created += 1

    # Roll-up: leaves vs branches
    leaf_count = await query_corpus(
        """MATCH (c:Category)
           WHERE NOT (c)-[:HAS_CHILD]->()
           RETURN count(c) AS n"""
    )
    root_count = await query_corpus(
        """MATCH (c:Category)
           WHERE c.parent_canonical_id = '' OR c.parent_canonical_id IS NULL
           RETURN count(c) AS n"""
    )
    print(f"[ok] {upserted} :Category upserted, {edges_created} :HAS_CHILD edges, "
          f"{leaf_count[0]['n'] if leaf_count else '?'} leaves, "
          f"{root_count[0]['n'] if root_count else '?'} roots")
    return 0


def _has_children(cat: dict, all_cats: list[dict]) -> bool:
    cid = cat["id"]
    return any((c.get("parent") or "") == cid for c in all_cats)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args(argv)
    return asyncio.run(main_async(args.dry_run))


if __name__ == "__main__":
    sys.exit(main())
