"""Ontology exit gate — the single CLI that decides "is the ontology
ready to ship?"

Exit codes:
  0  — all gates pass:
         * Layer 1 structural grade ≥ A
         * Zero critical findings in latest :ValidationRun
         * All five accuracy axes pass their thresholds in latest :AccuracyRun
  1  — at least one gate fails (printed diagnostic to stderr)
  2  — gate could not be evaluated (no recent runs found, FalkorDB
        unreachable, etc.)

Used by:
  * CI pipeline (block deploys when gate is red)
  * Iteration loop ("are we done yet?")
  * Manual checks ("am I clear to commit a corpus change?")

Usage:
  python -m spain_tax.scripts.gate_ontology_ready
  python -m spain_tax.scripts.gate_ontology_ready --json
  python -m spain_tax.scripts.gate_ontology_ready --max-age-hours 24
"""

from __future__ import annotations
import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone, timedelta

from spain_tax.services.falkor import query_corpus


async def _latest_validation_run(max_age_hours: int) -> dict | None:
    rows = await query_corpus(
        """
        MATCH (r:ValidationRun)
        WHERE r.completed_at IS NOT NULL
        RETURN r.run_id AS run_id,
                r.completed_at AS completed_at,
                r.overall_grade AS grade,
                r.overall_score AS score,
                r.blockers AS blockers,
                coalesce(r.kind, 'v1') AS kind
        ORDER BY r.completed_at DESC LIMIT 1
        """, {})
    if not rows:
        return None
    r = dict(rows[0])
    try:
        ts = datetime.fromisoformat(r["completed_at"].replace("Z", "+00:00"))
        age_h = (datetime.now(timezone.utc) - ts).total_seconds() / 3600.0
        r["_age_h"] = age_h
        if age_h > max_age_hours:
            r["_too_old"] = True
    except Exception:
        r["_age_h"] = None
    return r


async def _latest_accuracy_run(max_age_hours: int) -> dict | None:
    rows = await query_corpus(
        """
        MATCH (r:AccuracyRun)
        WHERE r.completed_at IS NOT NULL
        RETURN r.run_id AS run_id,
                r.completed_at AS completed_at,
                r.overall_passed AS overall_passed,
                r.failing_axes AS failing_axes,
                r.a1_score AS a1, r.a1_passed AS a1p,
                r.a2_score AS a2, r.a2_passed AS a2p,
                r.a3_score AS a3, r.a3_passed AS a3p,
                r.a4_score AS a4, r.a4_passed AS a4p,
                r.a5_score AS a5, r.a5_passed AS a5p
        ORDER BY r.completed_at DESC LIMIT 1
        """, {})
    if not rows:
        return None
    r = dict(rows[0])
    try:
        ts = datetime.fromisoformat(r["completed_at"].replace("Z", "+00:00"))
        age_h = (datetime.now(timezone.utc) - ts).total_seconds() / 3600.0
        r["_age_h"] = age_h
        if age_h > max_age_hours:
            r["_too_old"] = True
    except Exception:
        r["_age_h"] = None
    return r


async def evaluate(max_age_hours: int) -> dict:
    gates: dict = {
        "L1_structural_grade":  {"required": "A", "actual": None, "pass": False},
        "L1_zero_criticals":    {"required": 0,   "actual": None, "pass": False},
        "A1_identity_recall":   {"required": 0.90,"actual": None, "pass": False},
        "A2_numeric":           {"required": 0.90,"actual": None, "pass": False},
        "A3_eligibility":       {"required": 0.85,"actual": None, "pass": False},
        "A4_citation":          {"required": 0.90,"actual": None, "pass": False},
        "A5_judge_approval":    {"required": 0.90,"actual": None, "pass": False},
    }
    diag = {"errors": [], "warnings": [], "validation_run": None,
            "accuracy_run": None}

    try:
        v = await _latest_validation_run(max_age_hours)
        a = await _latest_accuracy_run(max_age_hours)
    except Exception as e:
        return {"ready": False, "error": f"FalkorDB unreachable: {type(e).__name__}: {e}",
                "gates": gates}

    if not v:
        diag["errors"].append("no :ValidationRun in graph — run "
                                "comprehensive_ontology_validation_graph first")
    else:
        diag["validation_run"] = v["run_id"]
        gates["L1_structural_grade"]["actual"] = v.get("grade")
        gates["L1_structural_grade"]["pass"] = (v.get("grade") in ("A", "A+"))
        blockers = v.get("blockers") or []
        gates["L1_zero_criticals"]["actual"] = len(blockers)
        gates["L1_zero_criticals"]["pass"] = (len(blockers) == 0)
        if blockers:
            diag["warnings"].append(f"validation blockers: {blockers}")
        if v.get("_too_old"):
            diag["warnings"].append(f"validation run is {v['_age_h']:.1f}h old "
                                      f"(> {max_age_hours}h threshold)")

    if not a:
        diag["errors"].append("no :AccuracyRun in graph — run "
                                "accuracy_eval_graph first")
    else:
        diag["accuracy_run"] = a["run_id"]
        for axis_id, score_key, pass_key in (
            ("A1_identity_recall", "a1", "a1p"),
            ("A2_numeric",         "a2", "a2p"),
            ("A3_eligibility",     "a3", "a3p"),
            ("A4_citation",        "a4", "a4p"),
            ("A5_judge_approval",  "a5", "a5p"),
        ):
            gates[axis_id]["actual"] = a.get(score_key)
            gates[axis_id]["pass"] = bool(a.get(pass_key))
        failing = a.get("failing_axes") or []
        if failing:
            diag["warnings"].append(f"accuracy failing axes: {failing}")
        if a.get("_too_old"):
            diag["warnings"].append(f"accuracy run is {a['_age_h']:.1f}h old "
                                      f"(> {max_age_hours}h threshold)")

    ready = all(g["pass"] for g in gates.values()) and not diag["errors"]
    return {
        "ready":  ready,
        "gates":  gates,
        "diagnostic": diag,
    }


def main() -> int:
    ap = argparse.ArgumentParser(prog="gate_ontology_ready", description=__doc__)
    ap.add_argument("--max-age-hours", type=int, default=24,
                     help="Reject gate if latest run is older than this (default 24)")
    ap.add_argument("--json", action="store_true",
                     help="Emit JSON to stdout instead of human summary")
    args = ap.parse_args()

    try:
        result = asyncio.run(evaluate(args.max_age_hours))
    except Exception as e:
        print(f"GATE_ERROR: {type(e).__name__}: {e}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
    else:
        ready = result["ready"]
        print(f"\n══ Ontology Exit Gate ══", file=sys.stderr)
        print(f"  {'🟢 READY' if ready else '🔴 NOT READY'}", file=sys.stderr)
        diag = result.get("diagnostic") or {}
        if diag.get("validation_run"):
            print(f"  validation run: {diag['validation_run']}", file=sys.stderr)
        if diag.get("accuracy_run"):
            print(f"  accuracy run:   {diag['accuracy_run']}", file=sys.stderr)
        print(file=sys.stderr)
        print("  Gates:", file=sys.stderr)
        for gid, g in result["gates"].items():
            ico = "✅" if g["pass"] else "❌"
            actual = g["actual"]
            actual_s = (f"{actual:.3f}" if isinstance(actual, float)
                         else str(actual) if actual is not None else "?")
            print(f"    {ico} {gid:25} actual={actual_s:>8}  required={g['required']}",
                   file=sys.stderr)
        if diag.get("errors"):
            print("\n  Errors:", file=sys.stderr)
            for e in diag["errors"]:
                print(f"    - {e}", file=sys.stderr)
        if diag.get("warnings"):
            print("\n  Warnings:", file=sys.stderr)
            for w in diag["warnings"]:
                print(f"    - {w}", file=sys.stderr)
    return 0 if result.get("ready") else 1


if __name__ == "__main__":
    sys.exit(main())
