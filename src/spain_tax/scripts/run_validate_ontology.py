"""Launcher — run the validation LangGraph against the live :Deduction set.

Usage:

    # Full deterministic pass over every persisted :Deduction:
    python -m spain_tax.scripts.run_validate_ontology

    # With vector citation-relevance (slow; needs Voyage / local embeddings):
    python -m spain_tax.scripts.run_validate_ontology --vector

    # Sample 20 for quick smoke during iteration:
    python -m spain_tax.scripts.run_validate_ontology --sample 20

    # Don't persist findings to graph (dry run):
    python -m spain_tax.scripts.run_validate_ontology --no-persist

Architecture reminder:
  - This script triggers the deterministic validation graph (no LLM).
  - The verdict + per-finding evidence land in /tmp + as :ValidationRun
    + :ValidationFinding subgraph for queryable history.
  - Claude (the orchestrator) is the SEMANTIC judge — it reads the
    verdict and decides what to fix.
"""

from __future__ import annotations
import argparse
import asyncio
import json
import sys
from datetime import datetime

from spain_tax.engineering.graphs.validate_ontology_graph import run_validate_ontology


def _arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__,
                                   formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--vector", action="store_true",
                      help="Enable V13 vector citation-relevance check (requires embeddings)")
    ap.add_argument("--no-persist", action="store_true",
                      help="Skip persisting :ValidationRun + :ValidationFinding to graph")
    ap.add_argument("--sample", type=int, default=0,
                      help="Validate only N random :Deduction (0 = all)")
    ap.add_argument("--report-only", action="store_true",
                      help="Print the markdown report to stdout and exit")
    return ap


async def _amain(argv: list[str]) -> int:
    args = _arg_parser().parse_args(argv)

    started = datetime.utcnow()
    print(f"→ launching ontology validation @ {started.isoformat()}", file=sys.stderr)

    final = await run_validate_ontology(
        use_llm_judge=False,           # locked off — judge is Claude
        use_vector_citation_check=args.vector,
        persist_findings_to_graph=not args.no_persist,
        sample_size=args.sample,
    )

    elapsed = (datetime.utcnow() - started).total_seconds()
    verdict = final.get("verdict") or {}

    if args.report_only:
        print(final.get("report_md") or "(no report)")
        return 0

    # Compact summary on stdout
    summary = {
        "run_id":              verdict.get("run_id"),
        "elapsed_s":           round(elapsed, 1),
        "total_targets":       verdict.get("total_targets"),
        "overall_score":       verdict.get("overall_score"),
        "overall_grade":       verdict.get("overall_grade"),
        "findings_by_severity": verdict.get("findings_by_severity"),
        "findings_by_dimension": verdict.get("findings_by_dimension"),
        "nodes_fully_passing": verdict.get("nodes_fully_passing"),
        "nodes_with_critical": verdict.get("nodes_with_critical"),
        "blockers":            verdict.get("blockers"),
        "findings_persisted":  verdict.get("findings_persisted"),
        "report_md_path":      verdict.get("report_md_path"),
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    print(f"\nFull markdown report: {verdict.get('report_md_path')}", file=sys.stderr)
    return 0


def main() -> int:
    return asyncio.run(_amain(sys.argv[1:]))


if __name__ == "__main__":
    sys.exit(main())
