"""Resurrection job — re-validate :RejectedSpec rows against the latest
validator stack and promote survivors to :Deduction.

Why:
  After a validator patch (e.g. the V4 normalisation patch on 2026-05-17),
  previously-rejected specs may now pass. This job avoids paying for a
  full LLM rebuild — it just replays the validation chain over the
  spec_json that was already captured at rejection time.

How:
  1. Pull all :RejectedSpec rows (optionally filtered by reason_class).
  2. Re-validate each spec_json through validate_spec().
  3. For survivors, persist as :Deduction with seed_status='resurrected'
     and extractor_model='resurrection-<reason_class>'.
  4. Optionally delete the :RejectedSpec row (default: keep — audit trail).
  5. Emit a JSON summary.

Idempotent: re-running is a no-op for already-promoted canonical_ids
because the persist uses MERGE on canonical_id.

Usage:
  python -m spain_tax.scripts.resurrect_rejected_specs
  python -m spain_tax.scripts.resurrect_rejected_specs --reason-class v4_citations_exist
  python -m spain_tax.scripts.resurrect_rejected_specs --reason-class v5_attributes_known
  python -m spain_tax.scripts.resurrect_rejected_specs --dry-run
  python -m spain_tax.scripts.resurrect_rejected_specs --delete-on-success
"""

from __future__ import annotations
import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone

from spain_tax.services.falkor import query_corpus
from spain_tax.services.deduction_validators import validate_spec
from spain_tax.schema.deduction import (
    DeductionSpec, FormulaType, DeductionScope,
)


async def _load_rejected(reason_class: str | None) -> list[dict]:
    """Pull RejectedSpec rows, parsing spec_json into a dict."""
    if reason_class:
        cypher = """
            MATCH (r:RejectedSpec) WHERE r.reason_class = $rc
            RETURN r.fingerprint AS fp,
                    r.canonical_id_attempt AS cid_attempt,
                    r.spec_json AS spec_json,
                    r.kind AS kind,
                    r.source_pdf_sha256 AS pdf_sha,
                    r.source_chunk_idx AS chunk_idx,
                    r.evidence_quote AS evidence,
                    r.reason_class AS reason_class,
                    r.run_id AS original_run_id
        """
        params = {"rc": reason_class}
    else:
        cypher = """
            MATCH (r:RejectedSpec)
            RETURN r.fingerprint AS fp,
                    r.canonical_id_attempt AS cid_attempt,
                    r.spec_json AS spec_json,
                    r.kind AS kind,
                    r.source_pdf_sha256 AS pdf_sha,
                    r.source_chunk_idx AS chunk_idx,
                    r.evidence_quote AS evidence,
                    r.reason_class AS reason_class,
                    r.run_id AS original_run_id
        """
        params = {}
    rows = await query_corpus(cypher, params)
    out = []
    for r in rows:
        try:
            spec = json.loads(r["spec_json"] or "{}")
        except json.JSONDecodeError:
            continue
        if not spec.get("canonical_id"):
            continue
        out.append({
            "fingerprint":   r.get("fp"),
            "cid_attempt":   r.get("cid_attempt"),
            "spec":          spec,
            "kind":          r.get("kind") or "discover",
            "pdf_sha":       r.get("pdf_sha"),
            "chunk_idx":     r.get("chunk_idx"),
            "evidence":      r.get("evidence") or "",
            "reason_class":  r.get("reason_class") or "?",
            "original_run_id": r.get("original_run_id") or "?",
        })
    return out


async def _persist_resurrected(item: dict, run_id: str) -> tuple[bool, str]:
    """MERGE the survivor as a :Deduction. Returns (ok, canonical_id)."""
    spec = item["spec"]
    cid = spec.get("canonical_id")
    if not cid:
        return False, ""
    try:
        FormulaType(spec.get("formula_type"))
        DeductionScope(spec.get("scope"))
    except ValueError as e:
        return False, f"{cid}:invalid_enum:{e}"
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    props: dict = {
        "canonical_id":   cid,
        "name":           spec.get("name") or cid.split(".")[-1],
        "tax":            spec.get("tax", ""),
        "scope":          spec.get("scope", ""),
        "formula_type":   spec.get("formula_type", ""),
        "description_es": (spec.get("description_es") or "")[:600],
        "regime_scope":   spec.get("regime_scope") or [],
        "entity_scope":   spec.get("entity_scope") or [],
        "ccaa_scope":     spec.get("ccaa_scope") or [],
        "requires_attributes": spec.get("requires_attributes") or [],
        "parent_canonical_id": spec.get("parent_canonical_id"),
        "seed_status":         "resurrected",
        "extractor_model":     f"resurrection-{item['reason_class']}",
        "extractor_prompt_version": "resurrection-v1",
        "extracted_at":        now,
        "resurrected_from_run_id": item["original_run_id"],
        "resurrection_run_id":     run_id,
        "evidence_quote_last":     (item.get("evidence") or "")[:400],
    }
    # Optional fields
    for k in ("max_amount_eur", "min_amount_eur"):
        if k in spec and spec[k] is not None:
            props[k] = spec[k]
    # Pull through merged template if present
    if isinstance(spec.get("formula_template"), dict):
        props["formula_template_json"] = json.dumps(spec["formula_template"],
                                                     ensure_ascii=False)
    # Mark confidence based on unknown_attribute_slugs and partial-valid citations
    unknown_attrs = spec.get("_unknown_attribute_slugs") or []
    partial_cites = spec.get("_partial_valid_citations") or []
    if unknown_attrs:
        props["unknown_attribute_slugs"] = unknown_attrs
    if partial_cites:
        props["unresolved_citations"] = partial_cites    # mark for future backfill
        props["confidence"] = "low"
    elif unknown_attrs:
        props["confidence"] = "low"
    else:
        props["confidence"] = "medium"   # resurrections are lower trust than fresh enrichments
    # Only CITES edges for the resolved subset
    resolved_only = spec.get("_resolved_citations") or spec.get("citation_canonical_ids") or []

    sha = item.get("pdf_sha")
    if sha:
        props["extracted_from_pdfdoc_sha256"] = sha
    await query_corpus(
        "MERGE (d:Deduction {canonical_id: $cid}) SET d += $props RETURN d.canonical_id AS id",
        {"cid": cid, "props": props},
    )
    # Create CITES edges. Use normalisation variants + multi-label match
    # so we link to :Articulo / :Apartado nodes too (V4 already validated
    # they resolve under some variant). Without this, deductions that
    # passed V4 via :Articulo would land with no CITES edges → V8 critical.
    from spain_tax.services.deduction_validators import _normalize_canonical_id
    for citation in resolved_only:
        variants = _normalize_canonical_id(citation)
        await query_corpus(
            """
            MATCH (d:Deduction {canonical_id: $cid})
            MATCH (n) WHERE (n:Norm OR n:Articulo OR n:Apartado)
                AND n.canonical_id IN $variants
            WITH d, n LIMIT 1
            MERGE (d)-[c:CITES]->(n)
            SET c.from_extraction = true, c.from_resurrection = true,
                c.original_cite = $original
            """, {"cid": cid, "variants": variants, "original": citation},
        )
    # EXTRACTED_FROM edge if PDF known
    if sha:
        await query_corpus(
            """
            MATCH (d:Deduction {canonical_id: $cid})
            MATCH (p:PdfDoc {sha256: $sha})
            MERGE (d)-[e:EXTRACTED_FROM]->(p)
            SET e.chunk_idx = $chunk_idx, e.from_resurrection = true
            """, {"cid": cid, "sha": sha, "chunk_idx": item.get("chunk_idx") or 0},
        )
    return True, cid


async def amain(reason_class: str | None, dry_run: bool, delete_on_success: bool) -> int:
    print(f"→ Resurrection job starting…", file=sys.stderr)
    if reason_class:
        print(f"  filter: reason_class = '{reason_class}'", file=sys.stderr)
    run_id = f"resurrection-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}"

    items = await _load_rejected(reason_class)
    print(f"  loaded {len(items):,} :RejectedSpec row(s)", file=sys.stderr)
    if not items:
        print(json.dumps({"run_id": run_id, "loaded": 0,
                          "resurrected": 0, "still_rejected": 0}))
        return 0

    resurrected = 0
    still_rejected = 0
    by_new_reason: dict[str, int] = {}
    sample_resurrected: list[str] = []
    sample_still_rejected: list[dict] = []

    for i, item in enumerate(items, 1):
        spec = item["spec"]
        ok, reason, is_dup = await validate_spec(spec)
        if not ok:
            still_rejected += 1
            by_new_reason[reason.split(":")[0] if reason else "?"] = \
                by_new_reason.get(reason.split(":")[0] if reason else "?", 0) + 1
            if len(sample_still_rejected) < 10:
                sample_still_rejected.append({
                    "cid": item["cid_attempt"],
                    "new_reason": (reason or "?")[:200],
                })
            continue
        if dry_run:
            resurrected += 1
            if len(sample_resurrected) < 10:
                sample_resurrected.append(item["cid_attempt"])
            continue
        persisted, cid = await _persist_resurrected(item, run_id)
        if persisted:
            resurrected += 1
            if len(sample_resurrected) < 10:
                sample_resurrected.append(cid)
            if delete_on_success:
                await query_corpus(
                    "MATCH (r:RejectedSpec {fingerprint: $fp}) DELETE r",
                    {"fp": item["fingerprint"]},
                )
        else:
            still_rejected += 1
        if i % 200 == 0:
            print(f"  …processed {i:,}/{len(items):,} "
                   f"(resurrected {resurrected:,}, rejected {still_rejected:,})",
                   file=sys.stderr)

    summary = {
        "run_id":           run_id,
        "filter":           reason_class,
        "dry_run":          dry_run,
        "delete_on_success":delete_on_success,
        "loaded":           len(items),
        "resurrected":      resurrected,
        "still_rejected":   still_rejected,
        "resurrection_rate":
            (resurrected / len(items)) if items else 0.0,
        "new_reason_classes": by_new_reason,
        "sample_resurrected": sample_resurrected,
        "sample_still_rejected": sample_still_rejected,
    }
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    print(f"\n  ✓ {resurrected:,} resurrected, {still_rejected:,} still rejected "
           f"(rate: {summary['resurrection_rate']*100:.1f}%)", file=sys.stderr)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="resurrect_rejected_specs", description=__doc__)
    ap.add_argument("--reason-class", type=str, default=None,
                     help="Filter to one reason_class (e.g. v4_citations_exist). "
                          "If omitted, re-validates ALL :RejectedSpec rows.")
    ap.add_argument("--dry-run", action="store_true",
                     help="Re-validate only; don't persist or delete anything")
    ap.add_argument("--delete-on-success", action="store_true",
                     help="Delete the :RejectedSpec row when its spec resurrects")
    args = ap.parse_args()
    return asyncio.run(amain(args.reason_class, args.dry_run, args.delete_on_success))


if __name__ == "__main__":
    sys.exit(main())
