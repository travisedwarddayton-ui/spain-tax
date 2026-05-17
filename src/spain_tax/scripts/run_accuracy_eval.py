"""CLI launcher for the accuracy evaluation graph (Layer 2 + 3).

Usage:
  python -m spain_tax.scripts.run_accuracy_eval
  python -m spain_tax.scripts.run_accuracy_eval --golden spec/golden_deductions.yaml
  python -m spain_tax.scripts.run_accuracy_eval --judge-n 50 --judge-seed 7
  python -m spain_tax.scripts.run_accuracy_eval --no-persist
  python -m spain_tax.scripts.run_accuracy_eval --json
  python -m spain_tax.scripts.run_accuracy_eval --report-only

Required env:
  FALKOR_HOST, FALKOR_PORT — points at the corpus FalkorDB
"""

from __future__ import annotations
import argparse
import asyncio
import json
import sys

from spain_tax.graphs.accuracy_eval_graph import run_accuracy_eval


def main() -> int:
    ap = argparse.ArgumentParser(prog="run_accuracy_eval", description=__doc__)
    ap.add_argument("--golden", type=str, default="spec/golden_deductions.yaml",
                     help="Path to golden deduction deck YAML")
    ap.add_argument("--judge-n", type=int, default=30,
                     help="Number of random non-golden specs to queue for Claude judge")
    ap.add_argument("--judge-seed", type=int, default=0,
                     help="RNG seed for judge sample selection (for reproducibility)")
    ap.add_argument("--no-persist", action="store_true",
                     help="Skip :AccuracyRun/:AccuracyAxis/:JudgeQueueItem writes")
    ap.add_argument("--json", action="store_true",
                     help="Print result as JSON to stdout (default: human summary)")
    ap.add_argument("--report-only", action="store_true",
                     help="Print the Markdown report to stdout and exit")
    args = ap.parse_args()

    result = asyncio.run(run_accuracy_eval(
        golden_yaml_path=args.golden,
        n_judge_samples=args.judge_n,
        judge_sample_seed=args.judge_seed,
        persist_to_graph=not args.no_persist,
    ))

    if args.report_only:
        print(result.get("report_md") or "(no report)")
        return 0

    if args.json:
        # axes detail can be verbose; drop the long lists
        slim = {}
        for aid, a in (result.get("axes") or {}).items():
            d = {k: v for k, v in a.items() if k != "detail"}
            d["detail_keys"] = list((a.get("detail") or {}).keys())
            slim[aid] = d
        print(json.dumps({
            "run_id":         result["run_id"],
            "overall_passed": result["overall_passed"],
            "failing_axes":   result["failing_axes"],
            "axes":           slim,
            "judge_queue_size": result["judge_queue_size"],
            "rulings_loaded":   result["rulings_loaded"],
            "report_md_path":   result["report_md_path"],
        }, indent=2, ensure_ascii=False))
        return 0 if result.get("overall_passed") else 1

    print(f"\n══ Ontology Accuracy ══", file=sys.stderr)
    print(f"  run_id: {result['run_id']}", file=sys.stderr)
    print(f"  overall: {'✅ PASS' if result.get('overall_passed') else '❌ FAIL'}",
           file=sys.stderr)
    if result.get("failing_axes"):
        print(f"  failing axes: {result['failing_axes']}", file=sys.stderr)
    for aid in ("A1", "A2", "A3", "A4", "A5"):
        a = (result.get("axes") or {}).get(aid)
        if not a:
            print(f"  {aid}: (not run)", file=sys.stderr)
            continue
        ico = "✅" if a["passed"] else "❌"
        print(f"  {aid} {ico}: {a['score']:.3f} / threshold {a['threshold']:.2f}",
               file=sys.stderr)
    print(f"  judge queue: {result['judge_queue_size']} item(s) queued for Claude",
           file=sys.stderr)
    print(f"  rulings loaded: {result['rulings_loaded']}", file=sys.stderr)
    if result.get("report_md_path"):
        print(f"  report: {result['report_md_path']}", file=sys.stderr)
    return 0 if result.get("overall_passed") else 1


if __name__ == "__main__":
    sys.exit(main())
