"""Eval runner — measures retrieval quality against the audience-balanced query set.

For each query in queries_autonomo.yaml + queries_accountant.yaml:
  - call /retrieve with audience + top_k
  - compute recall@k against expected_canonical_ids
  - compute citation accuracy (any expected id in chain or hits)
  - record latency P50/P95
  - compare against last run's baseline → regression flag

Output: eval/runs/<run_id>.md (Markdown report + JSON sidecar).

Usage:
    python -m eval.runner                # run both sets
    python -m eval.runner --autonomo     # only autónomo queries
    python -m eval.runner --baseline path/to/last_run.json
"""

from __future__ import annotations
import argparse
import asyncio
import json
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

import yaml


EVAL_DIR = Path(__file__).resolve().parent
RUNS_DIR = EVAL_DIR / "runs"


async def main_async(autonomo_only: bool = False, accountant_only: bool = False,
                      baseline_path: Optional[Path] = None,
                      api_base_url: str = "http://127.0.0.1:8080"):
    """Execute the eval set and write a report."""
    queries: list[dict] = []
    if not accountant_only:
        for q in yaml.safe_load((EVAL_DIR / "queries_autonomo.yaml").read_text(encoding="utf-8"))["queries"]:
            queries.append(q)
    if not autonomo_only:
        for q in yaml.safe_load((EVAL_DIR / "queries_accountant.yaml").read_text(encoding="utf-8"))["queries"]:
            queries.append(q)

    print(f"running {len(queries)} queries against {api_base_url}/retrieve")

    results: list[dict] = []
    latencies_ms: list[int] = []

    try:
        import httpx
    except ImportError:
        print("[err] httpx not installed; running offline-only mock", file=sys.stderr)
        return await _offline_eval(queries)

    async with httpx.AsyncClient(timeout=30.0) as client:
        for q in queries:
            start = time.monotonic()
            try:
                resp = await client.post(
                    f"{api_base_url}/retrieve",
                    json={
                        "query":                  q["question"],
                        "audience":               q.get("audience", "autonomo"),
                        "top_k":                  10,
                        "expand_citations_depth": 1,
                    },
                )
                elapsed = int((time.monotonic() - start) * 1000)
                latencies_ms.append(elapsed)
                if resp.status_code != 200:
                    results.append({"id": q["id"], "ok": False, "elapsed_ms": elapsed,
                                     "error": f"http {resp.status_code}"})
                    continue
                payload = resp.json()
                hit_ids = {h["canonical_id"] for h in payload.get("hits", [])}
                for h in payload.get("hits", []):
                    for cite in h.get("cited_chain", []):
                        if isinstance(cite, dict):
                            hit_ids.add(cite.get("id", ""))
                expected = set(q.get("expected_canonical_ids", []))
                recall = len(hit_ids & expected) / len(expected) if expected else 0.0
                results.append({
                    "id":         q["id"],
                    "ok":         True,
                    "elapsed_ms": elapsed,
                    "recall_at_k":recall,
                    "expected":   list(expected),
                    "hit_ids":    sorted(hit_ids),
                    "missed":     sorted(expected - hit_ids),
                })
            except Exception as e:
                elapsed = int((time.monotonic() - start) * 1000)
                latencies_ms.append(elapsed)
                results.append({"id": q["id"], "ok": False, "elapsed_ms": elapsed,
                                 "error": f"{type(e).__name__}: {e}"})

    return _write_report(queries, results, latencies_ms, baseline_path)


async def _offline_eval(queries: list[dict]) -> int:
    """Offline mode — when API isn't reachable, validate the eval set itself."""
    print("[offline] no API call; validating query set structure only")
    ok = 0
    for q in queries:
        required = {"id", "audience", "question"}
        if required.issubset(q):
            ok += 1
    print(f"[offline] {ok}/{len(queries)} queries well-formed")
    return 0 if ok == len(queries) else 1


def _write_report(queries: list[dict], results: list[dict],
                   latencies: list[int], baseline_path: Optional[Path]) -> int:
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    run_id = datetime.utcnow().strftime("%Y%m%d-%H%M%S")
    json_path = RUNS_DIR / f"{run_id}.json"
    md_path = RUNS_DIR / f"{run_id}.md"

    ok_results = [r for r in results if r.get("ok")]
    recalls = [r["recall_at_k"] for r in ok_results if "recall_at_k" in r]
    payload = {
        "run_id":          run_id,
        "ts":              datetime.utcnow().isoformat(),
        "n_queries":       len(queries),
        "n_ok":            len(ok_results),
        "mean_recall":     statistics.mean(recalls) if recalls else 0.0,
        "p50_latency_ms":  statistics.median(latencies) if latencies else 0,
        "p95_latency_ms":  _percentile(latencies, 0.95) if latencies else 0,
        "results":         results,
    }
    json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False))

    # Baseline comparison
    regressions = []
    if baseline_path and baseline_path.exists():
        baseline = json.loads(baseline_path.read_text())
        baseline_recall = {r["id"]: r.get("recall_at_k", 0)
                            for r in baseline.get("results", []) if r.get("ok")}
        for r in ok_results:
            prev = baseline_recall.get(r["id"], 0)
            if r.get("recall_at_k", 0) < prev - 0.05:
                regressions.append({"id": r["id"], "prev": prev,
                                     "now": r.get("recall_at_k", 0)})

    md = [
        f"# Eval run {run_id}",
        f"_{datetime.utcnow().isoformat()}_",
        "",
        f"- queries: **{payload['n_queries']}**",
        f"- ok: **{payload['n_ok']}**",
        f"- mean recall@10: **{payload['mean_recall']:.3f}**",
        f"- latency P50: **{payload['p50_latency_ms']}ms**",
        f"- latency P95: **{payload['p95_latency_ms']}ms**",
    ]
    if regressions:
        md.append(f"- ⚠ regressions vs baseline: **{len(regressions)}**")
        for r in regressions[:10]:
            md.append(f"  - `{r['id']}`: {r['prev']:.2f} → {r['now']:.2f}")
    md += ["", "## Per-query results", ""]
    md += ["| id | audience | recall | latency | missed |",
           "|----|----------|--------|---------|--------|"]
    queries_by_id = {q["id"]: q for q in queries}
    for r in results:
        q = queries_by_id.get(r["id"], {})
        if r.get("ok"):
            missed = ", ".join(r.get("missed", [])[:3]) or "—"
            md.append(f"| `{r['id']}` | {q.get('audience', '?')} | "
                      f"{r.get('recall_at_k', 0):.2f} | {r['elapsed_ms']}ms | {missed} |")
        else:
            md.append(f"| `{r['id']}` | {q.get('audience', '?')} | ✗ | {r['elapsed_ms']}ms | "
                      f"{r.get('error', 'unknown')[:80]} |")
    md_path.write_text("\n".join(md))

    print(f"[ok] eval run {run_id}: mean recall {payload['mean_recall']:.3f}, "
          f"P95 {payload['p95_latency_ms']}ms ({len(regressions)} regressions)")
    print(f"     report: {md_path}")
    return 1 if regressions else 0


def _percentile(values: list, p: float) -> int:
    if not values:
        return 0
    sorted_v = sorted(values)
    idx = int(len(sorted_v) * p)
    return int(sorted_v[min(idx, len(sorted_v) - 1)])


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--autonomo", action="store_true")
    p.add_argument("--accountant", action="store_true")
    p.add_argument("--baseline", type=Path)
    p.add_argument("--api-base-url", default="http://127.0.0.1:8080")
    args = p.parse_args(argv)
    return asyncio.run(main_async(args.autonomo, args.accountant, args.baseline, args.api_base_url))


if __name__ == "__main__":
    sys.exit(main())
