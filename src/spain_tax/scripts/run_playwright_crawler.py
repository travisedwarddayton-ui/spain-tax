"""Launch the OpenClaw Playwright crawler against JS-rendered sources.

All 11 portals run in parallel by default:
  DGT petete, TEAC DYCTEA, CENDOJ (TS/AN/TSJ ×3), TC, AEAT INFORMA,
  Hacienda Foral Bizkaia / Navarra / Álava / Gipuzkoa.

Usage:
    FALKOR_PORT=6390 python -m spain_tax.scripts.run_playwright_crawler
    FALKOR_PORT=6390 python -m spain_tax.scripts.run_playwright_crawler \\
        --sources dgt,teac --browsers 24 --budget-min 240
"""

from __future__ import annotations
import argparse
import asyncio
import sys
from datetime import datetime, timezone


ALL_SOURCES = [
    "dgt", "teac", "cendoj_ts", "cendoj_an", "cendoj_tsj", "tc",
    "aeat_informa", "hf_bizkaia", "hf_navarra", "hf_alava", "hf_gipuzkoa",
]


async def main_async(sources: list[str], browsers: int, fetchers: int,
                       indexers: int, budget_min: int, year_start: int,
                       max_per_source: int) -> int:
    from spain_tax.engineering.graphs.playwright_crawler_agent import (
        PlaywrightCrawlerConfig, run_playwright_crawler,
    )
    from spain_tax.services.falkor import query_corpus

    print(f"=== Playwright crawler === {datetime.now(timezone.utc).isoformat(timespec='seconds')}\n")
    before = await query_corpus("MATCH (n:Norm) RETURN count(n) AS n")
    norms_before = before[0]["n"]
    before = await query_corpus("MATCH (p:PdfDoc) RETURN count(p) AS n")
    pdfs_before = before[0]["n"]
    print(f"  before:  :Norm={norms_before:>6d}   :PdfDoc={pdfs_before:>5d}\n")

    cfg = PlaywrightCrawlerConfig(
        sources=sources,
        browser_pool_size=browsers,
        detail_fetcher_workers=fetchers,
        max_concurrent_indexers=indexers,
        run_budget_minutes=budget_min,
        year_start=year_start,
        max_docs_per_source=max_per_source,
    )

    stats, _ = await run_playwright_crawler(cfg)

    after = await query_corpus("MATCH (n:Norm) RETURN count(n) AS n")
    norms_after = after[0]["n"]
    after = await query_corpus("MATCH (p:PdfDoc) RETURN count(p) AS n")
    pdfs_after = after[0]["n"]

    print()
    print(f"=== final ({stats.elapsed_s():.0f}s) ===")
    print(f"  URLs discovered:   {stats.urls_discovered:>6d}")
    print(f"  Details fetched:   {stats.details_fetched:>6d}")
    print(f"  Details failed:    {stats.details_failed:>6d}")
    print(f"  Captcha hits:      {stats.captcha_hits:>6d}")
    print(f"  :Norm persisted:   {stats.norms_persisted:>6d}")
    print(f"  :PdfDoc persisted: {stats.pdfs_persisted:>6d}")
    print(f"  Bytes downloaded:  {stats.bytes_downloaded/1_000_000:>9.1f} MB")
    print()
    print(f"  :Norm    {norms_before:>6d} → {norms_after:>6d}  (Δ +{norms_after-norms_before})")
    print(f"  :PdfDoc  {pdfs_before:>6d} → {pdfs_after:>6d}  (Δ +{pdfs_after-pdfs_before})")
    print()
    print("  per source:")
    for s in sorted(set(list(stats.by_source_discovered) + list(stats.by_source_persisted))):
        d = stats.by_source_discovered.get(s, 0)
        p = stats.by_source_persisted.get(s, 0)
        print(f"    {s:>14s}  disc={d:>5d}  persisted={p:>5d}")

    if stats.errors:
        print(f"\n  first 10 errors of {len(stats.errors)}:")
        for e in stats.errors[:10]:
            print(f"    {e.get('source','?'):>14s} {e.get('stage','?'):>10s}  {e.get('error','')[:100]}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sources", default=",".join(ALL_SOURCES),
                   help="Comma-separated source ids (default: all 11)")
    p.add_argument("--browsers", type=int, default=16,
                   help="Browser context pool size")
    p.add_argument("--fetchers", type=int, default=32,
                   help="httpx detail-fetcher worker count")
    p.add_argument("--indexers", type=int, default=8,
                   help="Indexer worker count (persistence)")
    p.add_argument("--budget-min", type=int, default=240,
                   help="Total wall-clock budget in minutes")
    p.add_argument("--year-start", type=int, default=2018,
                   help="Earliest year to crawl per source")
    p.add_argument("--max-per-source", type=int, default=0,
                   help="0 = unlimited; positive = cap docs per source")
    args = p.parse_args(argv)

    sources = [s.strip() for s in args.sources.split(",") if s.strip()]
    return asyncio.run(main_async(
        sources=sources, browsers=args.browsers, fetchers=args.fetchers,
        indexers=args.indexers, budget_min=args.budget_min,
        year_start=args.year_start, max_per_source=args.max_per_source,
    ))


if __name__ == "__main__":
    sys.exit(main())
