"""Cleanup pass — autogen :Lever for any :Deduction with a complete
formula_template but no IMPLEMENTS edge.

The build_ontology graph's `operationalise_*` phase only runs at the
end of a build. After a seed-YAML edit (changing formula_template),
the new templates need autogen run against them WITHOUT re-running the
full build. This script does exactly that.

Idempotent: skips Deductions that already have a Lever.
"""

from __future__ import annotations
import asyncio
import json
import sys

from spain_tax.services.deduction_seed_loader import persist_seed_only
from spain_tax.services.falkor import query_corpus
from spain_tax.services.lever_autogen import autogen_lever_for_deduction


async def amain() -> int:
    # 1. Re-load seed YAML so any template edits land on the :Deduction nodes
    print("→ re-persisting seed YAML (any template edits)…", file=sys.stderr)
    r = await persist_seed_only(None)
    print(f"  persisted={r['persisted']}, citation_edges={r['citation_edges']}",
          file=sys.stderr)

    # 2. List Deductions that have no Lever
    rows = await query_corpus(
        """
        MATCH (d:Deduction)
        OPTIONAL MATCH (l:Lever)-[:IMPLEMENTS]->(d)
        WITH d, l
        WHERE l IS NULL
        RETURN d.canonical_id           AS canonical_id,
               coalesce(d.name, '')     AS name,
               coalesce(d.tax, '')      AS tax,
               coalesce(d.scope, '')    AS scope,
               coalesce(d.formula_type, '') AS formula_type,
               coalesce(d.ccaa_scope, [])   AS ccaa_scope,
               coalesce(d.regime_scope, []) AS regime_scope,
               coalesce(d.entity_scope, []) AS entity_scope,
               coalesce(d.formula_template_json, '{}') AS formula_template_json,
               coalesce(d.description_template, d.description_es, '') AS description_template
        """
    )
    print(f"→ {len(rows)} :Deduction without :Lever", file=sys.stderr)

    emitted, skipped = [], []
    for r in rows:
        result = await autogen_lever_for_deduction(dict(r))
        (emitted if result.get("emitted") else skipped).append(result)
    print(f"✓ emitted {len(emitted)}, skipped {len(skipped)}", file=sys.stderr)

    if skipped:
        print("\nskip-reason histogram:", file=sys.stderr)
        from collections import Counter
        reasons = Counter((s.get("skip_reason") or "").split(":", 1)[0] for s in skipped)
        for k, n in reasons.most_common():
            print(f"  {k}: {n}", file=sys.stderr)

    return 0


def main() -> int:
    return asyncio.run(amain())


if __name__ == "__main__":
    sys.exit(main())
