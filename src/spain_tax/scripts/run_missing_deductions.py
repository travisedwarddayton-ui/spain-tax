"""CLI launcher for the missing_deductions_graph.

Usage:
    python -m spain_tax.scripts.run_missing_deductions --taxpayer DEMO123 --year 2024

    # JSON-only (for programmatic consumers):
    python -m spain_tax.scripts.run_missing_deductions \\
        --taxpayer DEMO123 --year 2024 --json-only

    # Tighter threshold + more results:
    python -m spain_tax.scripts.run_missing_deductions \\
        --taxpayer DEMO123 --year 2024 --threshold 100 --max 20
"""

from __future__ import annotations
import argparse
import asyncio
import json
import sys

from spain_tax.graphs.missing_deductions_graph import answer_missing_deductions


def _ap() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__,
                                   formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--taxpayer", required=True, help="taxpayer_id / NIF")
    ap.add_argument("--year", type=int, required=True, help="period_year")
    ap.add_argument("--quarter", type=int, default=None, help="period_quarter (optional)")
    ap.add_argument("--audience", default="autonomo", choices=["autonomo", "accountant"])
    ap.add_argument("--threshold", type=float, default=25.0,
                      help="drop deductions below €X Δquota (default 25)")
    ap.add_argument("--max", type=int, default=10, help="max results in answer")
    ap.add_argument("--json-only", action="store_true", help="emit only JSON to stdout")
    ap.add_argument("--md-only", action="store_true", help="emit only markdown to stdout")
    return ap


async def _amain(argv: list[str]) -> int:
    args = _ap().parse_args(argv)
    result = await answer_missing_deductions(
        taxpayer_id=args.taxpayer,
        period_year=args.year,
        period_quarter=args.quarter,
        audience=args.audience,
        delta_threshold_eur=args.threshold,
        max_results=args.max,
    )
    if args.json_only:
        print(json.dumps(result["answer_json"], indent=2, ensure_ascii=False))
        return 0
    if args.md_only:
        print(result["answer_md"] or "(no answer)")
        return 0
    # Default: markdown to stdout + JSON summary to stderr
    print(result["answer_md"] or "(no answer)")
    summary = {
        "missing_count":  (result["answer_json"] or {}).get("missing_deductions_count"),
        "potential_eur":  (result["answer_json"] or {}).get("potential_savings_eur"),
        "data_gaps":      len((result["answer_json"] or {}).get("data_gaps_to_unlock_more", [])),
    }
    print(f"\n→ summary: {json.dumps(summary, ensure_ascii=False)}", file=sys.stderr)
    return 0


def main() -> int:
    return asyncio.run(_amain(sys.argv[1:]))


if __name__ == "__main__":
    sys.exit(main())
