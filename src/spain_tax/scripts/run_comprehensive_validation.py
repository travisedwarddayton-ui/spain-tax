"""CLI launcher for the comprehensive ontology validation LangGraph.

Usage:
  python -m spain_tax.scripts.run_comprehensive_validation
  python -m spain_tax.scripts.run_comprehensive_validation --vector
  python -m spain_tax.scripts.run_comprehensive_validation --no-persist
  python -m spain_tax.scripts.run_comprehensive_validation --sample 50
  python -m spain_tax.scripts.run_comprehensive_validation --rerun-of validate-comp-abc123
  python -m spain_tax.scripts.run_comprehensive_validation --report-only

Required env:
  FALKOR_HOST, FALKOR_PORT — points at the corpus FalkorDB
  (Optionally HIVEMIND on PYTHONPATH for the HiveMind decision row)
"""

from __future__ import annotations
import argparse
import asyncio
import json
import sys

from spain_tax.graphs.comprehensive_ontology_validation_graph import (
    run_comprehensive_validation,
)


def main() -> int:
    ap = argparse.ArgumentParser(prog="run_comprehensive_validation",
                                  description=__doc__)
    ap.add_argument("--vector", action="store_true",
                     help="Enable V13 vector citation-relevance check (slow)")
    ap.add_argument("--no-persist", action="store_true",
                     help="Skip :ValidationRun + :ValidationFinding persistence")
    ap.add_argument("--sample", type=int, default=0,
                     help="Validate only N random :Deduction (0 = all)")
    ap.add_argument("--rerun-of", type=str, default=None,
                     help="Prior :ValidationRun id to delta against (default: most recent)")
    ap.add_argument("--report-only", action="store_true",
                     help="Print the markdown report to stdout and exit")
    ap.add_argument("--json", action="store_true",
                     help="Print verdict as JSON to stdout (default: human summary)")
    args = ap.parse_args()

    result = asyncio.run(run_comprehensive_validation(
        use_vector_citation_check=bool(args.vector),
        persist_findings_to_graph=not args.no_persist,
        sample_size=args.sample,
        rerun_of=args.rerun_of,
    ))

    v = result.get("verdict") or {}

    if args.report_only:
        print(result.get("report_md") or "(no report)")
        return 0

    if args.json:
        print(json.dumps({
            "run_id": result["run_id"],
            "grade":  v.get("overall_grade"),
            "score":  v.get("overall_score"),
            "delta_score": result.get("delta_score"),
            "prior_score": result.get("prior_score"),
            "total_targets": v.get("total_targets"),
            "total_findings": result.get("total_findings"),
            "by_severity": v.get("findings_by_severity"),
            "by_dimension": v.get("findings_by_dimension"),
            "blockers": v.get("blockers"),
            "report_md_path": result.get("report_md_path"),
        }, indent=2, ensure_ascii=False))
        return 0

    # Human summary
    print(f"\n══ Comprehensive Ontology Validation ══", file=sys.stderr)
    print(f"  run_id:   {result['run_id']}", file=sys.stderr)
    print(f"  grade:    {v.get('overall_grade', '?')}   "
           f"score: {v.get('overall_score', 0):.1f}/100", file=sys.stderr)
    if result.get("delta_score") is not None:
        sign = "+" if result["delta_score"] >= 0 else ""
        print(f"  Δ score:  {sign}{result['delta_score']:.1f}  "
               f"(prior {result['prior_score']:.1f})", file=sys.stderr)
    print(f"  targets:  {v.get('total_targets', 0):,} :Deduction", file=sys.stderr)
    print(f"  findings: {result.get('total_findings', 0):,}  "
           f"({v.get('findings_persisted', 0):,} persisted)", file=sys.stderr)
    sev = v.get("findings_by_severity") or {}
    print(f"  severity: ok={sev.get('ok',0):,} info={sev.get('info',0):,} "
           f"warn={sev.get('warning',0):,} err={sev.get('error',0):,} "
           f"crit={sev.get('critical',0):,}", file=sys.stderr)
    if v.get("blockers"):
        print(f"  blockers: {v['blockers']}", file=sys.stderr)
    if result.get("report_md_path"):
        print(f"  report:   {result['report_md_path']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
