"""Retroactive scan: run v15_self_consistency over the existing :Deduction
set, mark violators for quarantine (confidence=low + quarantine_reason).

v15 is new (2026-05-17) so pre-existing :Deduction nodes never went through
it. Wave 5 judging revealed 40% of random discoveries fail v15 patterns
(canonical_id ↔ description jurisdiction mismatch; self-denying descriptions).
This script catches them post-hoc without re-running the build.

Defaults to dry-run; use --apply to write quarantine flags.

Usage:
  python -m spain_tax.scripts.scan_self_consistency             # dry-run
  python -m spain_tax.scripts.scan_self_consistency --apply
  python -m spain_tax.scripts.scan_self_consistency --apply --delete
                                                    # hard-delete (not quarantine)
"""

from __future__ import annotations
import argparse
import asyncio
import json
import sys
from collections import Counter
from datetime import datetime, timezone

from spain_tax.services.falkor import query_corpus
from spain_tax.services.deduction_validators import v15_self_consistency


async def amain(apply: bool, delete: bool) -> int:
    rows = await query_corpus(
        """MATCH (d:Deduction)
           RETURN d.canonical_id AS canonical_id,
                  coalesce(d.tax, '') AS tax,
                  coalesce(d.scope, '') AS scope,
                  coalesce(d.description_es, '') AS description_es,
                  coalesce(d.ccaa_scope, []) AS ccaa_scope,
                  coalesce(d.seed_status, '') AS seed_status""", {})
    total = len(rows)
    violators: list[dict] = []
    for r in rows:
        spec = {
            "canonical_id":   r["canonical_id"],
            "tax":            r["tax"],
            "scope":          r["scope"],
            "description_es": r["description_es"],
            "ccaa_scope":     r["ccaa_scope"],
        }
        reason = v15_self_consistency(spec)
        if reason:
            violators.append({
                "cid":          r["canonical_id"],
                "seed_status":  r["seed_status"],
                "tax":          r["tax"],
                "reason":       reason,
                "desc_excerpt": (r["description_es"] or "")[:120],
            })

    by_reason_cls = Counter()
    for v in violators:
        # bucket by leading word of the reason
        key = v["reason"].split()[0] if v["reason"] else "?"
        by_reason_cls[key] += 1

    print(f"\n══ Self-consistency scan ══", file=sys.stderr)
    print(f"  total :Deduction: {total:,}", file=sys.stderr)
    print(f"  violators:        {len(violators):,}  "
           f"({100*len(violators)/max(1,total):.1f}%)", file=sys.stderr)
    print(f"  by reason class:", file=sys.stderr)
    for k, n in by_reason_cls.most_common():
        print(f"    {n:4} × {k}", file=sys.stderr)
    print(f"  sample violators:", file=sys.stderr)
    for v in violators[:10]:
        print(f"    {v['cid']}", file=sys.stderr)
        print(f"      reason: {v['reason'][:140]}", file=sys.stderr)
        print(f"      seed:   {v['seed_status']}", file=sys.stderr)

    if not apply:
        print(f"\n  (dry-run — no graph writes)", file=sys.stderr)
        print(json.dumps({"violators": len(violators),
                          "total": total,
                          "by_reason_class": dict(by_reason_cls)},
                         ensure_ascii=False))
        return 0

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if delete:
        for v in violators:
            await query_corpus(
                "MATCH (d:Deduction {canonical_id: $cid}) DETACH DELETE d",
                {"cid": v["cid"]})
        print(f"\n  ✓ deleted {len(violators):,} violators", file=sys.stderr)
    else:
        for v in violators:
            await query_corpus(
                """MATCH (d:Deduction {canonical_id: $cid})
                   SET d.confidence = 'low',
                       d.quarantine_reason = $reason,
                       d.quarantined_at = $ts,
                       d.quarantined_by = 'v15_self_consistency'""",
                {"cid": v["cid"], "reason": v["reason"][:600], "ts": now})
        print(f"\n  ✓ quarantined {len(violators):,} violators "
               f"(confidence=low + quarantine_reason)", file=sys.stderr)

    print(json.dumps({
        "violators":       len(violators),
        "total":           total,
        "applied":         True,
        "delete":          delete,
        "by_reason_class": dict(by_reason_cls),
    }, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="scan_self_consistency", description=__doc__)
    ap.add_argument("--apply", action="store_true",
                     help="Write quarantine flags to graph (default: dry-run)")
    ap.add_argument("--delete", action="store_true",
                     help="With --apply: hard-delete violators instead of quarantining")
    args = ap.parse_args()
    return asyncio.run(amain(args.apply, args.delete))


if __name__ == "__main__":
    sys.exit(main())
