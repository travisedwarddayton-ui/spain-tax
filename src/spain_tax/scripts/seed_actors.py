"""Seed normative actor catalog → :Actor nodes.

Loads catalog/actors.yaml, materialises Actor dataclasses, MERGE into corpus.
Run after apply_ddl, before any crawl.

Usage:
    python -m spain_tax.scripts.seed_actors
    python -m spain_tax.scripts.seed_actors --dry-run
"""

from __future__ import annotations
import argparse
import asyncio
import sys
from pathlib import Path

import yaml


CATALOG_PATH = Path(__file__).resolve().parents[1] / "catalog" / "actors.yaml"


async def main_async(dry_run: bool = False):
    raw = yaml.safe_load(CATALOG_PATH.read_text(encoding="utf-8"))
    actors_raw = raw.get("actors") or []

    if dry_run:
        print(f"[dry-run] {len(actors_raw)} :Actor nodes would be upserted")
        for a in actors_raw:
            print(f"  {a['actor_id']:38s}  {a['short_name']}")
        return 0

    from spain_tax.services.falkor import upsert_actor
    from spain_tax.schema.actor import Actor
    from spain_tax.schema.enums import Jurisdiction, Branch, BindingForce

    upserted = 0
    skipped = 0
    for a in actors_raw:
        try:
            actor = Actor(
                actor_id=a["actor_id"],
                jurisdiction=Jurisdiction(a["jurisdiction"]),
                branch=Branch(a["branch"]),
                organism=a["organism"],
                short_name=a["short_name"],
                binding_force=BindingForce(a["binding_force"]),
                channel_id=a["channel_id"],
                autonomo_relevance=float(a.get("autonomo_relevance", 0.5)),
                accountant_relevance=float(a.get("accountant_relevance", 0.5)),
                notes=a.get("notes", ""),
                license=a.get("license", "public_domain"),
            )
            await upsert_actor(actor)
            upserted += 1
        except Exception as e:
            print(f"[skip] {a.get('actor_id','?')}: {type(e).__name__}: {e}", file=sys.stderr)
            skipped += 1

    print(f"[ok] {upserted} :Actor upserted, {skipped} skipped")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args(argv)
    return asyncio.run(main_async(args.dry_run))


if __name__ == "__main__":
    sys.exit(main())
