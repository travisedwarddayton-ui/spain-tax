"""Launcher — invoke the build_ontology LangGraph end-to-end.

Usage:

    # Run on every Manual Práctico already in :PdfDoc (vLLM at default port):
    python -m spain_tax.scripts.run_build_ontology --source-filter "manual"

    # Single PDF by sha (smoke test):
    python -m spain_tax.scripts.run_build_ontology --sha 1a2b3c…

    # Constrain chunks per PDF (for cost-bounded dry runs):
    ONTOLOGY_MAX_CHUNKS_PER_PDF=10 python -m spain_tax.scripts.run_build_ontology \\
        --source-filter "renta"

    # Apply DDL first (one-shot, after schema bump):
    python -m spain_tax.scripts.apply_ddl

ENV that affects this run:
    VLLM_EXTRACTOR_BASE_URL     default http://127.0.0.1:8084/v1
    VLLM_EXTRACTOR_MODEL        default qwen3.6-14b
    ONTOLOGY_VLLM_CONCURRENCY   default 6
    ONTOLOGY_RETRIEVAL_TOP_K    default 12
    ONTOLOGY_CHUNK_CHARS        default 6000
    ONTOLOGY_CHUNK_OVERLAP      default 400
    ONTOLOGY_MAX_CHUNKS_PER_PDF default 0 (unlimited)
"""

from __future__ import annotations
import argparse
import asyncio
import json
import sys
from datetime import datetime

from spain_tax.engineering.graphs.build_ontology_graph import run_build_ontology
from spain_tax.services.vllm_extractor import healthcheck as vllm_health


def _arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__,
                                   formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source-filter", default="",
                      help="Substring match against PdfDoc.filename/source_label/source_url")
    ap.add_argument("--sha", action="append", default=[],
                      help="Explicit :PdfDoc.sha256 to process (repeatable)")
    ap.add_argument("--chunk-chars", type=int, default=6000)
    ap.add_argument("--chunk-overlap", type=int, default=400)
    ap.add_argument("--seed-yaml", default="",
                      help="Override path to the seed YAML (default: src/spain_tax/catalog/seed/deductions_seed.yaml)")
    ap.add_argument("--no-preflight", action="store_true",
                      help="Skip vLLM healthcheck before launching")
    ap.add_argument("--report-only", action="store_true",
                      help="Print the markdown report to stdout and exit (no JSON state dump)")
    return ap


async def _amain(argv: list[str]) -> int:
    args = _arg_parser().parse_args(argv)

    if not args.no_preflight:
        h = await vllm_health()
        if not h.get("ok"):
            print(f"✗ vLLM preflight failed: {h}", file=sys.stderr)
            return 2
        if not h.get("model_loaded"):
            print(f"✗ vLLM healthy but configured_model '{h.get('configured_model')}' "
                  f"is not in the loaded list {h.get('models')}", file=sys.stderr)
            return 2
        print(f"✓ vLLM healthy: {h.get('configured_model')} @ "
              f"{h.get('models')}", file=sys.stderr)

    started = datetime.utcnow()
    print(f"→ launching ontology build "
          f"(filter='{args.source_filter}', shas={len(args.sha)}, "
          f"chunk={args.chunk_chars}/{args.chunk_overlap}) @ {started.isoformat()}",
          file=sys.stderr)

    final = await run_build_ontology(
        source_filter=args.source_filter,
        source_pdf_sha256s=args.sha or None,
        chunk_char_size=args.chunk_chars,
        chunk_overlap=args.chunk_overlap,
        seed_yaml_path=args.seed_yaml,
    )

    elapsed = (datetime.utcnow() - started).total_seconds()

    if args.report_only:
        print(final.get("report_md") or "(no report)")
        return 0

    # Stdout = compact JSON summary; the full markdown lives on disk
    summary = {
        "run_id":                    final.get("run_id"),
        "elapsed_s":                 round(elapsed, 1),
        "seeds_persisted":           len(final.get("seeds_persisted") or []),
        "chunks":                    len(final.get("chunks") or []),
        "raw_specs":                 len(final.get("raw_specs") or []),
        "validated_specs":           len(final.get("validated_specs") or []),
        "rejected_specs":            len(final.get("rejected_specs") or []),
        "persisted":                 len(final.get("persisted_canonical_ids") or []),
        "enriched":                  len(final.get("enriched_canonical_ids") or []),
        "discovered":                len(final.get("discovered_canonical_ids") or []),
        "levers_emitted":            len(final.get("levers_emitted") or []),
        "levers_skipped":            len(final.get("levers_skipped_reasons") or []),
        "coverage_before_total":     (final.get("coverage_before") or {}).get("total_deductions"),
        "coverage_after_total":      (final.get("coverage_after")  or {}).get("total_deductions"),
        "coverage_before_with_lever": (final.get("coverage_before") or {}).get("with_lever"),
        "coverage_after_with_lever":  (final.get("coverage_after")  or {}).get("with_lever"),
        "report_path":               final.get("report_path"),
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    print(f"\nFull markdown report: {final.get('report_path')}", file=sys.stderr)
    return 0


def main() -> int:
    return asyncio.run(_amain(sys.argv[1:]))


if __name__ == "__main__":
    sys.exit(main())
