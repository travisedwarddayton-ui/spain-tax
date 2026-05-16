"""Split every BOE :Norm in the corpus into per-Articulo + per-Apartado sub-nodes.

Reads each :Norm from ``spain_tax_corpus``, runs ``article_splitter.split_norm_body``,
MERGEs the resulting :Articulo + :Apartado nodes (also labelled :Norm so existing
queries still match), and creates [:HAS_ARTICULO] + [:HAS_APARTADO] edges.

After this runs, the lever / PGC seed YAMLs that reference precise apartados
(e.g. ``ES.LEY.35.2006.art.30.5.b``) resolve to **exact** matches instead of
the parent-norm fallback. Re-run ``seed_levers.py`` and ``seed_pgc.py``
afterwards so their edges rewire from `parent_norm_fallback` → `exact`.

Usage:
    python -m spain_tax.scripts.split_articles
    python -m spain_tax.scripts.split_articles --norm-id ES.LEY.35.2006   # one only
    python -m spain_tax.scripts.split_articles --dry-run
"""

from __future__ import annotations
import argparse
import asyncio
import sys
from datetime import datetime


async def main_async(only_norm_id: str | None, dry_run: bool) -> int:
    from spain_tax.services.falkor import query_corpus
    from spain_tax.services.article_splitter import split_norm_body

    started = datetime.utcnow()

    # Pull every consolidated :Norm with body content; skip already-split sub-nodes
    # (Articulo/Apartado kinds are products of *this* script).
    where = ["coalesce(n.body_chars, 0) > 1000"]
    where.append("NOT n.kind IN ['Articulo', 'Apartado']")
    if only_norm_id:
        where.append("n.canonical_id = $cid")
    cypher_read = (
        "MATCH (n:Norm) WHERE " + " AND ".join(where) +
        " RETURN n.canonical_id AS cid, n.body_md AS body, n.kind AS kind"
    )
    rows = await query_corpus(cypher_read, {"cid": only_norm_id} if only_norm_id else None)
    print(f"=== split_articles: {len(rows)} parent Norms to process ===\n")

    total_articulos = 0
    total_apartados = 0
    per_norm: list[tuple[str, int, int]] = []

    for r in rows:
        parent_id = r["cid"]
        body = r.get("body") or ""
        chunks = split_norm_body(parent_id, body)
        n_art = len(chunks)
        n_apt = sum(len(c.apartados) for c in chunks)
        per_norm.append((parent_id, n_art, n_apt))

        if dry_run:
            continue

        # Persist
        for art in chunks:
            await query_corpus(
                """MERGE (a:Norm {canonical_id: $cid})
                   SET a.kind = 'Articulo',
                       a:Articulo,
                       a.title = $title,
                       a.body_md = $body,
                       a.body_chars = $bc,
                       a.parent_norm_canonical_id = $parent,
                       a.articulo_num = $num
                   WITH a
                   MATCH (p:Norm {canonical_id: $parent})
                   MERGE (p)-[:HAS_ARTICULO]->(a)""",
                {
                    "cid": art.canonical_id,
                    "title": art.title,
                    "body": art.body_md[:50000],   # cap article bodies at 50K
                    "bc": art.body_chars,
                    "parent": art.parent_norm_id,
                    "num": art.articulo_num,
                },
            )
            for apt in art.apartados:
                await query_corpus(
                    """MERGE (ap:Norm {canonical_id: $cid})
                       SET ap.kind = 'Apartado',
                           ap:Apartado,
                           ap.body_md = $body,
                           ap.body_chars = $bc,
                           ap.parent_articulo_canonical_id = $parent_art,
                           ap.parent_norm_canonical_id = $parent_norm,
                           ap.apartado_num = $num
                       WITH ap
                       MATCH (a:Norm {canonical_id: $parent_art})
                       MERGE (a)-[:HAS_APARTADO]->(ap)""",
                    {
                        "cid": apt.canonical_id,
                        "body": apt.body_md[:10000],
                        "bc": apt.body_chars,
                        "parent_art": apt.parent_articulo_id,
                        "parent_norm": parent_id,
                        "num": apt.apartado_num,
                    },
                )
        total_articulos += n_art
        total_apartados += n_apt

    elapsed = (datetime.utcnow() - started).total_seconds()
    print(f"--- per-Norm summary ({len(per_norm)} processed in {elapsed:.1f}s) ---")
    for cid, n_art, n_apt in per_norm:
        print(f"  {cid:30s}  arts={n_art:>3d}  apartados={n_apt:>4d}")
    print(f"\n--- totals: {total_articulos} :Articulo nodes, {total_apartados} :Apartado nodes ---")
    if dry_run:
        print("(dry-run: nothing persisted)")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--norm-id", default=None,
                   help="Only split this one canonical_id (default: all)")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args(argv)
    return asyncio.run(main_async(args.norm_id, args.dry_run))


if __name__ == "__main__":
    sys.exit(main())
