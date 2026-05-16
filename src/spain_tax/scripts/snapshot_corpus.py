"""Snapshot the live FalkorDB corpus to ./snapshot/ for the container bake.

Pipeline:
  1. BGSAVE the running FalkorDB
  2. Wait for LASTSAVE to advance
  3. docker cp the dump.rdb → ./snapshot/dump.rdb
  4. Rebuild ./snapshot/manifest.json from a live node/edge tally

Run this on the workbench after a corpus crawl and before `docker build`.

Usage:
    python -m spain_tax.scripts.snapshot_corpus
    python -m spain_tax.scripts.snapshot_corpus --container my-falkor --out path/
"""

from __future__ import annotations
import argparse
import asyncio
import json
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


async def main_async(container: str, out_dir: Path) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    started = datetime.now(timezone.utc)

    # ── 1. BGSAVE + wait for the dump to land ────────────────────────────
    print(f"[1/4] BGSAVE → {container}")
    before = int(_redis_cli(container, "LASTSAVE").strip() or "0")
    _redis_cli(container, "BGSAVE")

    deadline = time.time() + 60
    while time.time() < deadline:
        after = int(_redis_cli(container, "LASTSAVE").strip() or "0")
        if after > before:
            print(f"      LASTSAVE advanced {before} → {after}")
            break
        time.sleep(0.5)
    else:
        print("      WARN: LASTSAVE did not advance within 60s", file=sys.stderr)

    # ── 2. Copy dump.rdb out of the container ────────────────────────────
    print(f"[2/4] docker cp {container}:/var/lib/falkordb/data/dump.rdb")
    target = out_dir / "dump.rdb"
    subprocess.check_call([
        "docker", "cp",
        f"{container}:/var/lib/falkordb/data/dump.rdb",
        str(target),
    ])
    print(f"      → {target} ({target.stat().st_size / 1024 / 1024:.1f} MB)")

    # ── 3. Rebuild manifest.json from live counts ────────────────────────
    print("[3/4] tallying live corpus state")
    from spain_tax.services.falkor import query_corpus
    node_rows = await query_corpus(
        "MATCH (n) RETURN labels(n)[0] AS lbl, count(*) AS c"
    )
    edge_rows = await query_corpus(
        "MATCH ()-[r]->() RETURN type(r) AS t, count(*) AS c"
    )
    nodes = {r["lbl"]: int(r["c"]) for r in node_rows if r.get("lbl")}
    edges = {r["t"]:   int(r["c"]) for r in edge_rows if r.get("t")}

    chan_rows = await query_corpus(
        """MATCH (e:FetchEvent) WHERE e.parse_status = 'ok'
           RETURN e.channel_id AS ch, count(distinct e.url) AS docs
           ORDER BY ch"""
    )
    channels = [{"channel_id": r["ch"], "docs": int(r["docs"])} for r in chan_rows]

    manifest_path = out_dir / "manifest.json"
    existing = {}
    if manifest_path.exists():
        try:
            existing = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            existing = {}

    manifest = {
        **existing,
        "corpus_version": existing.get("corpus_version", "v1.0"),
        "generated_at":   started.isoformat(timespec="seconds"),
        "schema_version": existing.get("schema_version", "0.2"),
        "graphs": {
            "spain_tax_corpus": {"nodes": nodes, "edges": edges},
        },
        "channels_validated": channels,
        "snapshot_size_bytes": target.stat().st_size,
    }
    manifest_path.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(f"      → {manifest_path}")

    # ── 4. Summary ───────────────────────────────────────────────────────
    print("[4/4] snapshot ready for `docker build`")
    print(f"      nodes: {sum(nodes.values())}  edges: {sum(edges.values())}")
    elapsed = (datetime.now(timezone.utc) - started).total_seconds()
    print(f"      ({elapsed:.1f}s elapsed)")
    return 0


def _redis_cli(container: str, *cmd: str) -> str:
    out = subprocess.check_output(
        ["docker", "exec", container, "redis-cli", *cmd],
        text=True,
    )
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--container", default="spain-tax-falkor",
                   help="FalkorDB container name (default: %(default)s)")
    p.add_argument("--out", default="snapshot",
                   help="Output directory for dump.rdb + manifest.json")
    args = p.parse_args(argv)
    return asyncio.run(main_async(args.container, Path(args.out)))


if __name__ == "__main__":
    sys.exit(main())
