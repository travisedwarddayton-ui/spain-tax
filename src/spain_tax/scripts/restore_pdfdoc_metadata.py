"""Restore :PdfDoc filename + source_url from crawler manifest jsonl.

The backfill script set ``filename = sha256.pdf`` and
``source_url = backfill://<sha12>`` for every node because the GCS blob
name IS the sha. The original human-readable filename + source URL only
existed in the live-crawler manifest jsonl files.

This script reads every ``data/crawler-runs/pdf-*.jsonl``, builds a
``sha256 → {filename, source_url, source_label, tier, verdict}`` map, and
overwrites those properties on the matching :PdfDoc node — but only when
the current value is the sha-hash placeholder (or empty), so a real value
written by the live crawler isn't clobbered.

Usage:
    FALKOR_PORT=6390 python -m spain_tax.scripts.restore_pdfdoc_metadata
"""

from __future__ import annotations
import argparse
import asyncio
import json
import sys
from collections import Counter
from pathlib import Path


async def main_async(manifest_dir: Path, dry_run: bool) -> int:
    from spain_tax.services.falkor import query_corpus

    # 1. Build sha → metadata map from all manifests (newest wins)
    by_sha: dict[str, dict] = {}
    manifest_files = sorted(manifest_dir.glob("pdf-*.jsonl"))
    print(f"=== restore_pdfdoc_metadata: walking {len(manifest_files)} manifests ===\n")
    for p in manifest_files:
        n = 0
        for line in p.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            sha = row.get("sha256")
            if not sha:
                continue
            # Last write wins (later manifests are more authoritative)
            by_sha[sha] = {
                "filename":     row.get("filename") or "",
                "source_url":   row.get("url") or "",
                "source_label": row.get("source_label") or "",
                "tier":         int(row.get("tier") or 0),
                "size_bytes":   int(row.get("size_bytes") or 0),
            }
            n += 1
        print(f"  {p.name:>40s}  {n:>6d} entries")
    print(f"  -> {len(by_sha)} unique shas across manifests\n")

    # 2. For each :PdfDoc, see if its filename is a sha-placeholder
    rows = await query_corpus(
        """MATCH (p:PdfDoc) RETURN p.sha256 AS sha, p.filename AS fn,
                                   p.source_url AS url, p.source_label AS lab"""
    )
    print(f"  {len(rows)} :PdfDoc nodes in graph\n")

    counts = Counter()
    for r in rows:
        sha = r["sha"]
        meta = by_sha.get(sha)
        if not meta:
            counts["no_manifest_match"] += 1
            continue
        current_fn = r.get("fn") or ""
        current_url = r.get("url") or ""

        is_sha_placeholder_fn = (current_fn == f"{sha}.pdf" or not current_fn)
        is_backfill_placeholder_url = (current_url.startswith("backfill://")
                                         or not current_url)

        updates: dict = {}
        if is_sha_placeholder_fn and meta["filename"]:
            updates["filename"] = meta["filename"]
        if is_backfill_placeholder_url and meta["source_url"]:
            updates["source_url"] = meta["source_url"]
        if meta["source_label"] and r.get("lab") in ("", "backfill", None):
            updates["source_label"] = meta["source_label"]
        if meta["tier"] and meta["tier"] > 0:
            updates["tier"] = meta["tier"]

        if not updates:
            counts["no_change_needed"] += 1
            continue

        counts["would_update" if dry_run else "updated"] += 1
        if dry_run:
            if counts["would_update"] <= 5:
                print(f"  DRY: {sha[:8]}  fn={meta['filename'][:50]}")
            continue
        try:
            await query_corpus(
                "MATCH (p:PdfDoc {sha256: $sha}) SET p += $props RETURN 1 AS ok",
                {"sha": sha, "props": updates},
            )
        except Exception as e:
            counts[f"falkor_exc:{type(e).__name__}"] += 1

    print()
    for k, v in sorted(counts.items(), key=lambda kv: -kv[1]):
        print(f"  {k:>30s}  {v:>5d}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--manifest-dir", default="data/crawler-runs")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args(argv)
    return asyncio.run(main_async(Path(args.manifest_dir), args.dry_run))


if __name__ == "__main__":
    sys.exit(main())
