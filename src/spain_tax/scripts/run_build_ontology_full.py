"""Full ontology build — every AEAT Manual PDF (filename starts with 'Manual'),
no chunk cap. Designed to be launched in background; emits structured
progress to stderr so a watcher can tail it.

Usage:
    python -m spain_tax.scripts.run_build_ontology_full
"""

from __future__ import annotations
import asyncio
import json
import os
import sys
import time
from datetime import datetime

from spain_tax.engineering.graphs.build_ontology_graph import run_build_ontology
from spain_tax.services.falkor import query_corpus
from spain_tax.services.vllm_extractor import healthcheck


async def amain() -> int:
    print(f"[{datetime.utcnow().isoformat()}] healthcheck…", file=sys.stderr)
    h = await healthcheck()
    if not h.get("ok") or not h.get("model_loaded"):
        print(f"vLLM not ready: {h}", file=sys.stderr)
        return 2
    print(f"  ✓ vLLM model={h['configured_model']}", file=sys.stderr)

    # Resolve the Manual PDF set
    rows = await query_corpus(
        """
        MATCH (p:PdfDoc)
        WHERE toLower(coalesce(p.filename, '')) STARTS WITH 'manual'
          AND coalesce(p.body_chars, 0) >= 10000
        RETURN p.sha256 AS sha, p.filename AS name, p.body_chars AS chars
        ORDER BY p.filename
        """
    )
    shas = [r["sha"] for r in rows]
    total_chars = sum(r["chars"] or 0 for r in rows)
    print(f"  selected {len(shas)} Manual PDFs, total {total_chars:,} chars",
          file=sys.stderr)

    chunk_chars = int(os.environ.get("ONTOLOGY_CHUNK_CHARS", "6000"))
    overlap = int(os.environ.get("ONTOLOGY_CHUNK_OVERLAP", "400"))
    expected_chunks = sum(max(1, (r["chars"] or 0) // (chunk_chars - overlap) + 1)
                           for r in rows)
    print(f"  expected chunks: {expected_chunks}", file=sys.stderr)

    started = time.monotonic()
    final = await run_build_ontology(
        source_pdf_sha256s=shas,
        chunk_char_size=chunk_chars,
        chunk_overlap=overlap,
    )
    elapsed = time.monotonic() - started

    summary = {
        "run_id":                       final.get("run_id"),
        "elapsed_min":                  round(elapsed / 60, 1),
        "source_pdfs":                  len(shas),
        "chunks":                       len(final.get("chunks") or []),
        "raw_specs":                    len(final.get("raw_specs") or []),
        "validated_specs":              len(final.get("validated_specs") or []),
        "rejected_specs":               len(final.get("rejected_specs") or []),
        "persisted":                    len(final.get("persisted_canonical_ids") or []),
        "enriched":                     len(final.get("enriched_canonical_ids") or []),
        "discovered":                   len(final.get("discovered_canonical_ids") or []),
        "levers_emitted":               len(final.get("levers_emitted") or []),
        "levers_skipped":               len(final.get("levers_skipped_reasons") or []),
        "coverage_before_total":        (final.get("coverage_before") or {}).get("total_deductions"),
        "coverage_after_total":         (final.get("coverage_after")  or {}).get("total_deductions"),
        "coverage_before_with_lever":   (final.get("coverage_before") or {}).get("with_lever"),
        "coverage_after_with_lever":    (final.get("coverage_after")  or {}).get("with_lever"),
        "report_path":                  final.get("report_path"),
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


def main() -> int:
    return asyncio.run(amain())


if __name__ == "__main__":
    sys.exit(main())
