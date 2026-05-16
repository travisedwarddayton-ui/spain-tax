"""Drive the OpenClaw PDF crawler agent against the seed catalog.

Reads ``catalog/pdf_crawler_seeds.yaml``, builds a CrawlerConfig
filtered by --tier, runs the agent, then:

  1. Writes the manifest to ``gs://<bucket>/manifest/<run_id>.jsonl``
  2. Also writes a local copy to ``data/crawler-runs/<run_id>.jsonl``
  3. Prints per-tier + per-host counts, top 20 PDFs by size, and
     average / peak Mbps.

Usage:
    python -m spain_tax.scripts.run_pdf_crawler                # all tiers, no PDF cap
    python -m spain_tax.scripts.run_pdf_crawler --tier 1
    python -m spain_tax.scripts.run_pdf_crawler --max-pdfs 20  # cap for smoke test
    python -m spain_tax.scripts.run_pdf_crawler --budget-min 90
"""

from __future__ import annotations
import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import yaml


DEFAULT_SEED_PATH = Path(__file__).resolve().parents[1] / "catalog" / "pdf_crawler_seeds.yaml"


async def main_async(
    tiers: list[int] | None,
    max_pdfs: int,
    budget_min: int,
    concurrent_pages: int,
    concurrent_downloads: int,
    concurrent_uploads: int,
    per_host_concurrent: int,
    per_host_qps: float,
    out_dir: Path,
    seeds_file: Path | None = None,
) -> int:
    from spain_tax.engineering.graphs.pdf_crawler_agent import (
        CrawlerConfig, run_crawler,
    )

    seed_path = seeds_file or DEFAULT_SEED_PATH
    raw = yaml.safe_load(seed_path.read_text(encoding="utf-8"))
    domain_whitelist = set(raw.get("domain_whitelist") or [])

    seeds: list[dict] = []
    tiers_seen: list[int] = []
    for entry in raw.get("tiers") or []:
        t = entry.get("tier", 0)
        if tiers and t not in tiers:
            continue
        tiers_seen.append(t)
        for s in entry.get("seeds") or []:
            seeds.append({
                "url": s["url"],
                "tier": t,
                "label": entry.get("label", ""),
                "max_depth": s.get("max_depth", 3),
            })

    if not seeds:
        print("[run_pdf_crawler] no seeds matched the tier filter", file=sys.stderr)
        return 1

    cfg = CrawlerConfig(
        domain_whitelist=domain_whitelist,
        seeds=seeds,
        max_concurrent_downloads=concurrent_downloads,
        max_concurrent_pages=concurrent_pages,
        max_concurrent_uploads=concurrent_uploads,
        per_host_max_concurrent=per_host_concurrent,
        per_host_qps=per_host_qps,
        max_pdfs=max_pdfs,
        run_budget_minutes=budget_min,
    )

    run_id = f"pdf-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}"
    print(f"=== PDF crawler run {run_id} ===")
    print(f"  tiers={sorted(set(tiers_seen))}  seeds={len(seeds)}  hosts={len(domain_whitelist)}")
    print(f"  bucket=gs://{cfg.gcs_bucket}/{cfg.gcs_prefix_raw}/")
    print(f"  budget={budget_min}min  max_pdfs={max_pdfs or '∞'}")
    print()

    stats, manifest = await run_crawler(cfg)

    # ── Write manifest locally + to GCS ──────────────────────────────
    out_dir.mkdir(parents=True, exist_ok=True)
    local_manifest = out_dir / f"{run_id}.jsonl"
    with local_manifest.open("w", encoding="utf-8") as f:
        for line in manifest:
            f.write(json.dumps(line, ensure_ascii=False) + "\n")
    print(f"\n[manifest] wrote {len(manifest)} lines → {local_manifest}")

    try:
        from google.cloud import storage
        bucket = storage.Client().bucket(cfg.gcs_bucket)
        blob = bucket.blob(f"{cfg.gcs_prefix_manifest}/{run_id}.jsonl")
        await asyncio.to_thread(blob.upload_from_filename, str(local_manifest),
                                content_type="application/json")
        print(f"[manifest] uploaded → gs://{cfg.gcs_bucket}/{cfg.gcs_prefix_manifest}/{run_id}.jsonl")
    except Exception as e:
        print(f"[manifest] GCS upload FAILED: {type(e).__name__}: {e}", file=sys.stderr)

    # ── Final report ─────────────────────────────────────────────────
    print(f"\n=== final report ({stats.elapsed_s():.0f}s elapsed) ===")
    print(f"  pages visited:     {stats.pages_visited:>6d}  ({stats.pages_failed} failed)")
    print(f"  PDFs discovered:   {stats.pdfs_discovered:>6d}")
    print(f"  PDFs downloaded:   {stats.pdfs_downloaded:>6d}")
    print(f"  PDFs uploaded:     {stats.pdfs_uploaded:>6d}  ({stats.pdfs_skipped_dedupe} deduped at GCS)")
    print(f"  PDFs skipped clf:  {stats.pdfs_skipped_classifier:>6d}")
    print(f"  PDFs failed:       {stats.pdfs_failed:>6d}")
    print(f"  bytes downloaded:  {stats.bytes_downloaded/1_000_000:>8.1f} MB")
    print(f"  bytes uploaded:    {stats.bytes_uploaded/1_000_000:>8.1f} MB (after dedupe)")
    avg_mbps = stats.bytes_downloaded * 8 / 1_000_000 / max(stats.elapsed_s(), 1.0)
    print(f"  avg download:      {avg_mbps:>8.1f} Mbps  ({avg_mbps/1000:.2f} Gbps)")
    print()

    print("  per-tier PDFs:")
    for t in sorted(stats.by_tier_pdfs.keys()):
        print(f"    tier {t}: {stats.by_tier_pdfs[t]:>5d}")

    print()
    print("  top 12 hosts by PDFs:")
    for host, n in sorted(stats.by_host_pdfs.items(), key=lambda kv: -kv[1])[:12]:
        pages = stats.by_host_pages.get(host, 0)
        print(f"    {host:45s} {n:>5d} pdfs  ({pages} pages)")

    if manifest:
        print()
        print("  largest 8 PDFs:")
        for line in sorted(manifest, key=lambda m: -m["size_bytes"])[:8]:
            print(f"    {line['size_bytes']/1_000_000:>7.2f} MB  {line['filename'][:60]}  → {line['gs_uri'][:80]}")

    if stats.errors:
        print()
        print(f"  {len(stats.errors)} error(s) (first 5):")
        for e in stats.errors[:5]:
            print(f"    · {e.get('url','')[:70]}  {e.get('error','')[:80]}")

    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--tier", action="append", type=int, default=None,
                   help="Tier(s) to run (1, 2, 3). Repeat for multiple. Default: all.")
    p.add_argument("--max-pdfs", type=int, default=0,
                   help="Hard cap on PDFs uploaded (0 = unlimited)")
    p.add_argument("--budget-min", type=int, default=60,
                   help="Wall-clock budget in minutes (default: %(default)d)")
    p.add_argument("--pages", type=int, default=30,
                   help="Concurrent page-discovery workers")
    p.add_argument("--downloads", type=int, default=50,
                   help="Concurrent PDF download workers")
    p.add_argument("--uploads", type=int, default=20,
                   help="Concurrent GCS upload workers")
    p.add_argument("--per-host-concurrent", type=int, default=4,
                   help="Per-host max concurrent fetches (politeness)")
    p.add_argument("--per-host-qps", type=float, default=5.0,
                   help="Per-host token-bucket QPS")
    p.add_argument("--out-dir", default="data/crawler-runs",
                   help="Local manifest output directory")
    p.add_argument("--seeds-file", default=None,
                   help="Override the default seed YAML path")
    args = p.parse_args(argv)

    return asyncio.run(main_async(
        tiers=args.tier,
        max_pdfs=args.max_pdfs,
        budget_min=args.budget_min,
        concurrent_pages=args.pages,
        concurrent_downloads=args.downloads,
        concurrent_uploads=args.uploads,
        per_host_concurrent=args.per_host_concurrent,
        per_host_qps=args.per_host_qps,
        out_dir=Path(args.out_dir),
        seeds_file=Path(args.seeds_file) if args.seeds_file else None,
    ))


if __name__ == "__main__":
    sys.exit(main())
