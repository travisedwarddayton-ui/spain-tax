"""Apply schema/ddl.cypher to a FalkorDB graph (corpus or tenant).

Usage:
    python -m scripts.apply_ddl --graph spain_tax_corpus
    python -m scripts.apply_ddl --graph spain_tax_<tid> --provision-tenant <tid>
    python -m scripts.apply_ddl --graph spain_tax_corpus --dry-run
"""

from __future__ import annotations
import argparse
import asyncio
import sys
from pathlib import Path


async def main_async(args):
    if args.dry_run:
        text = Path(args.ddl).read_text(encoding="utf-8")
        statements = [s.strip() for s in text.split(";")
                       if s.strip() and not s.strip().startswith("//")]
        print(f"[dry-run] would apply {len(statements)} statements to graph={args.graph}")
        for i, s in enumerate(statements):
            print(f"  [{i+1:02d}] {s[:100]}")
        return 0

    # Late-import to avoid requiring falkordb in dry-run
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    try:
        from services.falkor import apply_ddl, provision_tenant_graph
    except ImportError:
        # Fallback for in-package import style
        from spain_tax.services.falkor import apply_ddl, provision_tenant_graph  # type: ignore

    if args.provision_tenant:
        result = await provision_tenant_graph(args.provision_tenant)
        print(f"[ok] tenant provisioned: {result}")
        return 0

    result = await apply_ddl(args.graph, args.ddl)
    print(f"[ok] applied={result['applied']} skipped={result['skipped']} "
          f"failed={len(result['failed'])} of {result['total']} stmts to graph={result['graph']}")
    if result["failed"]:
        print("[warn] failed statements:", file=sys.stderr)
        for f in result["failed"]:
            print(f"  {f['stmt']!r}: {f['error']}", file=sys.stderr)
        return 1
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--graph", required=True,
                   help="FalkorDB graph name (e.g. spain_tax_corpus or spain_tax_<tid>)")
    # Default to the package-relative DDL path, regardless of CWD.
    default_ddl = str(Path(__file__).resolve().parents[1] / "schema" / "ddl.cypher")
    p.add_argument("--ddl", default=default_ddl,
                   help=f"Path to DDL file (default: {default_ddl})")
    p.add_argument("--dry-run", action="store_true",
                   help="Print the statements that would be executed; do not connect")
    p.add_argument("--provision-tenant", metavar="TAXPAYER_ID",
                   help="Provision a new tenant graph: apply DDL + clone autónomo-relevant slice")
    args = p.parse_args(argv)
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    sys.exit(main())
