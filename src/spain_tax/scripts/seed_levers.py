"""Seed levers loader — catalog/seed/levers_seed.yaml → :Lever nodes + edges.

Idempotent: re-running upserts by canonical_id. Edges (GROUNDED_IN /
DEFENDED_BY) are MERGEd against existing :Norm nodes by canonical_id;
references to as-yet-unindexed norms are tolerated (edge skipped, logged).

Usage:
    python -m spain_tax.scripts.seed_levers
    python -m spain_tax.scripts.seed_levers --dry-run
"""

from __future__ import annotations
import argparse
import asyncio
import sys
from pathlib import Path

import yaml


SEED_PATH = Path(__file__).resolve().parents[1] / "catalog" / "seed" / "levers_seed.yaml"


async def main_async(dry_run: bool = False):
    raw = yaml.safe_load(SEED_PATH.read_text(encoding="utf-8"))
    levers = raw.get("levers") or []

    if dry_run:
        print(f"[dry-run] {len(levers)} levers in seed file")
        for l in levers:
            grounded = len(l.get("grounded_in") or [])
            defended = len(l.get("defended_by") or [])
            print(f"  {l['canonical_id']:50s}  grounded={grounded} defended={defended}")
        return 0

    from spain_tax.services.falkor import upsert_lever, upsert_edges, query_corpus
    from spain_tax.schema.lever import Lever
    from spain_tax.schema.enums import (
        LeverEffect, LeverMagnitude, LeverRisk, LeverPrecondition,
        Tax, Regime, Entity,
    )

    upserted = 0
    edges_created = 0
    edges_skipped = 0
    edges_fallback = 0

    async def _resolve_target(target_id: str) -> tuple[str | None, bool]:
        """Find the indexed Norm closest to ``target_id``.

        Returns (resolved_id, used_fallback). Tries the exact id first, then
        progressively strips trailing apartado/article suffixes (``.art.29``,
        ``.5.b``) and retries — so a lever that references an article-level
        Apartado links to the parent Norm when the article splitter hasn't
        run yet. If nothing matches, returns (None, False).
        """
        # Exact match
        rows = await query_corpus(
            "MATCH (n:Norm {canonical_id: $cid}) RETURN n.canonical_id AS id LIMIT 1",
            {"cid": target_id},
        )
        if rows:
            return target_id, False
        # Walk the dotted path back, dropping segments until we find a parent.
        parts = target_id.split(".")
        while len(parts) > 3:                # keep at least ES.<KIND>.<num>.<year>-ish
            parts.pop()
            candidate = ".".join(parts)
            rows = await query_corpus(
                "MATCH (n:Norm {canonical_id: $cid}) RETURN n.canonical_id AS id LIMIT 1",
                {"cid": candidate},
            )
            if rows:
                return candidate, True
        return None, False

    for raw_lever in levers:
        # Coerce enum-typed fields
        lever = Lever(
            canonical_id=raw_lever["canonical_id"],
            name=raw_lever["name"],
            description_md=raw_lever.get("description_md", ""),
            effect=LeverEffect(raw_lever["effect"]),
            magnitude=LeverMagnitude(raw_lever.get("magnitude", "moderate")),
            risk=LeverRisk(raw_lever.get("risk", "medio")),
            precondition_fn=raw_lever.get("precondition_fn", ""),
            evaluator_fn=raw_lever.get("evaluator_fn", ""),
            precondition_kind=LeverPrecondition(raw_lever.get("precondition_kind", "composite")),
            prob_challenge_pct=float(raw_lever.get("prob_challenge_pct", 5.0)),
            prob_losing_if_challenged_pct=float(raw_lever.get("prob_losing_if_challenged_pct", 30.0)),
            cost_multiplier_if_lost=float(raw_lever.get("cost_multiplier_if_lost", 1.5)),
            taxes_touched=[Tax(t) for t in raw_lever.get("taxes_touched", [])],
            applicability_regimes=[Regime(r) for r in raw_lever.get("applicability_regimes", [])],
            applicability_entities=[Entity(e) for e in raw_lever.get("applicability_entities", [])],
            ccaa_scope=raw_lever.get("ccaa_scope", "todas"),
            foral_excluded=raw_lever.get("foral_excluded", False),
            requires_election=raw_lever.get("requires_election", False),
            election_deadline_rule=raw_lever.get("election_deadline_rule", ""),
            revocable=raw_lever.get("revocable", True),
            revocability_period_y=int(raw_lever.get("revocability_period_y", 0)),
            facturacion_min_eur=raw_lever.get("facturacion_min_eur"),
            facturacion_max_eur=raw_lever.get("facturacion_max_eur"),
            activity_codes_iae=raw_lever.get("activity_codes_iae", []),
            confidence=1.0,
        )
        await upsert_lever(lever)
        upserted += 1

        # GROUNDED_IN edges
        for g in raw_lever.get("grounded_in") or []:
            target_id = g["id"] if isinstance(g, dict) else g
            role = g.get("role", "creates") if isinstance(g, dict) else "creates"
            resolved, was_fallback = await _resolve_target(target_id)
            if not resolved:
                edges_skipped += 1
                print(f"  [skip] {lever.canonical_id} GROUNDED_IN {target_id}: target not yet indexed",
                      file=sys.stderr)
                continue
            edge_props = {"role": role, "ref_canonical_id": target_id}
            if was_fallback:
                edge_props["resolution"] = "parent_norm_fallback"
                edges_fallback += 1
            n = await upsert_edges(lever.canonical_id, [{
                "target": resolved,
                "type": "GROUNDED_IN",
                "props": edge_props,
                "target_label": "Norm",
                "target_key": "canonical_id",
            }])
            edges_created += n

        # DEFENDED_BY edges
        for d in raw_lever.get("defended_by") or []:
            target_id = d if isinstance(d, str) else d.get("id")
            resolved, was_fallback = await _resolve_target(target_id)
            if not resolved:
                edges_skipped += 1
                print(f"  [skip] {lever.canonical_id} DEFENDED_BY {target_id}: target not yet indexed",
                      file=sys.stderr)
                continue
            edge_props = {"ref_canonical_id": target_id}
            if was_fallback:
                edge_props["resolution"] = "parent_norm_fallback"
                edges_fallback += 1
            n = await upsert_edges(lever.canonical_id, [{
                "target": resolved,
                "type": "DEFENDED_BY",
                "props": edge_props,
                "target_label": "Norm",
                "target_key": "canonical_id",
            }])
            edges_created += n

    print(f"[ok] upserted {upserted} levers, {edges_created} edges created "
          f"({edges_fallback} via parent-norm fallback), "
          f"{edges_skipped} edges skipped (target not indexed)")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dry-run", action="store_true",
                   help="Print what would be loaded without connecting to FalkorDB")
    args = p.parse_args(argv)
    return asyncio.run(main_async(args.dry_run))


if __name__ == "__main__":
    sys.exit(main())
