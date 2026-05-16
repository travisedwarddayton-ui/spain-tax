"""Create stub :Norm nodes for citation anchors referenced by the
:Deduction seed catalog that don't yet exist in the corpus.

WHY stubs (and not fake content):
  - The build_ontology graph's V8 trust contract requires that every
    citation_canonical_id exist as a :Norm. A missing :Norm fails V8 →
    the deduction is critical.
  - But we don't HAVE the full body text for these citations yet (CCAA
    laws aren't ingested; disp.trans/adic articles weren't split out by
    the v1 splitter).
  - A stub :Norm is a node with the right canonical_id and full
    metadata (jurisdiction, actor_organism, kind, expected body
    location) but `body_chars=0` and `status='stub_awaiting_body'`.
  - Downstream validators learn to tell stubs from full norms via the
    status property. V8 passes (the node exists). V13 (vector relevance)
    will skip when status='stub'. The audit report shows the percentage
    of citations backed by full vs stub norms.
  - Honest provenance > silent omission > fabrication.

Usage:
    python -m spain_tax.scripts.backfill_norm_stubs
"""

from __future__ import annotations
import asyncio
import re
import sys
from datetime import datetime, timezone

from spain_tax.services.deduction_seed_loader import load_seed_yaml
from spain_tax.services.falkor import query_corpus


# Map citation prefix → metadata template for the stub :Norm.
# Inferred from the canonical_id slug; richer if we recognise the law.
_LAW_METADATA: dict[str, dict] = {
    "ES.LEY.35.2006": {
        "kind": "law", "actor_organism": "BOE",
        "title": "Ley 35/2006, de 28 de noviembre, del Impuesto sobre la Renta de las Personas Físicas",
        "branch": "fiscal", "taxes_touched": ["IRPF"],
        "binding_force": "ley", "in_force_from": "2007-01-01",
    },
    "ES.LEY.37.1992": {
        "kind": "law", "actor_organism": "BOE",
        "title": "Ley 37/1992, de 28 de diciembre, del Impuesto sobre el Valor Añadido",
        "branch": "fiscal", "taxes_touched": ["IVA"],
        "binding_force": "ley", "in_force_from": "1993-01-01",
    },
    "ES.LEY.27.2014": {
        "kind": "law", "actor_organism": "BOE",
        "title": "Ley 27/2014, de 27 de noviembre, del Impuesto sobre Sociedades",
        "branch": "fiscal", "taxes_touched": ["IS"],
        "binding_force": "ley", "in_force_from": "2015-01-01",
    },
    "ES.LEY.19.1991": {
        "kind": "law", "actor_organism": "BOE",
        "title": "Ley 19/1991, de 6 de junio, del Impuesto sobre el Patrimonio",
        "branch": "fiscal", "taxes_touched": ["Patrimonio"],
        "binding_force": "ley", "in_force_from": "1991-06-07",
    },
    "ES.LEY.20.2007": {
        "kind": "law", "actor_organism": "BOE",
        "title": "Ley 20/2007, del Estatuto del Trabajo Autónomo",
        "branch": "social", "taxes_touched": ["RETA"],
        "binding_force": "ley", "in_force_from": "2007-10-12",
    },
    "ES.LEY.49.2002": {
        "kind": "law", "actor_organism": "BOE",
        "title": "Ley 49/2002, de régimen fiscal de las entidades sin fines lucrativos y de los incentivos fiscales al mecenazgo",
        "branch": "fiscal", "taxes_touched": ["IRPF","IS"],
        "binding_force": "ley", "in_force_from": "2003-01-01",
    },
    "ES.LEY.29.1987": {
        "kind": "law", "actor_organism": "BOE",
        "title": "Ley 29/1987, del Impuesto sobre Sucesiones y Donaciones",
        "branch": "fiscal", "taxes_touched": ["ISD"],
        "binding_force": "ley", "in_force_from": "1988-01-01",
    },
    "ES.LEY.58.2003": {
        "kind": "law", "actor_organism": "BOE",
        "title": "Ley 58/2003, General Tributaria",
        "branch": "fiscal",
        "binding_force": "ley", "in_force_from": "2004-07-01",
    },
    "ES.LEY.CAM.5.2018": {
        "kind": "law_autonomico", "actor_organism": "BOCM",
        "title": "Ley 5/2018, de 17 de octubre, de la Comunidad de Madrid (medidas tributarias)",
        "branch": "fiscal_autonomico", "taxes_touched": ["IRPF"],
        "binding_force": "ley_autonomica", "ccaa": "MAD",
    },
    "ES.LEY.CAM.3.2008": {
        "kind": "law_autonomico", "actor_organism": "BOCM",
        "title": "Ley 3/2008, de la Comunidad de Madrid (medidas fiscales)",
        "branch": "fiscal_autonomico", "taxes_touched": ["IRPF","ISD","Patrimonio"],
        "binding_force": "ley_autonomica", "ccaa": "MAD",
    },
    "ES.LEY.CAT.21.2005": {
        "kind": "law_autonomico", "actor_organism": "DOGC",
        "title": "Ley 21/2005, de Cataluña (medidas tributarias)",
        "branch": "fiscal_autonomico", "taxes_touched": ["IRPF"],
        "binding_force": "ley_autonomica", "ccaa": "CAT",
    },
    "ES.LEY.AND.5.2021": {
        "kind": "law_autonomico", "actor_organism": "BOJA",
        "title": "Ley 5/2021, de Andalucía (tributos cedidos)",
        "branch": "fiscal_autonomico", "taxes_touched": ["IRPF","ISD"],
        "binding_force": "ley_autonomica", "ccaa": "AND",
    },
    "ES.LEY.VAL.13.1997": {
        "kind": "law_autonomico", "actor_organism": "DOGV",
        "title": "Ley 13/1997, de la Comunidad Valenciana (tramo autonómico IRPF)",
        "branch": "fiscal_autonomico", "taxes_touched": ["IRPF"],
        "binding_force": "ley_autonomica", "ccaa": "VAL",
    },
    "ES.RDL.13.2022": {
        "kind": "real_decreto_ley", "actor_organism": "BOE",
        "title": "Real Decreto-ley 13/2022, por el que se establece el nuevo sistema de cotización de los trabajadores por cuenta propia",
        "branch": "social", "taxes_touched": ["RETA"],
        "binding_force": "real_decreto_ley", "in_force_from": "2023-01-01",
    },
    "ES.RD.439.2007": {
        "kind": "real_decreto", "actor_organism": "BOE",
        "title": "Real Decreto 439/2007, Reglamento del Impuesto sobre la Renta de las Personas Físicas",
        "branch": "fiscal", "taxes_touched": ["IRPF"],
        "binding_force": "reglamento", "in_force_from": "2007-04-04",
    },
    "ES.RD.1624.1992": {
        "kind": "real_decreto", "actor_organism": "BOE",
        "title": "Real Decreto 1624/1992, Reglamento del Impuesto sobre el Valor Añadido",
        "branch": "fiscal", "taxes_touched": ["IVA"],
        "binding_force": "reglamento", "in_force_from": "1993-01-01",
    },
    "ES.RD.634.2015": {
        "kind": "real_decreto", "actor_organism": "BOE",
        "title": "Real Decreto 634/2015, Reglamento del Impuesto sobre Sociedades",
        "branch": "fiscal", "taxes_touched": ["IS"],
        "binding_force": "reglamento", "in_force_from": "2015-07-12",
    },
}


def _infer_law_prefix(canonical_id: str) -> str:
    """Strip article/disposición suffix to get the law prefix."""
    parts = canonical_id.split(".")
    # CCAA: ES.LEY.<TLA>.X.YYYY
    if len(parts) >= 5 and parts[0] == "ES" and parts[1] == "LEY" and parts[2].isupper() and len(parts[2]) == 3:
        return ".".join(parts[:5])
    # State law: ES.LEY.X.YYYY
    if len(parts) >= 4 and parts[0] == "ES" and parts[1] in ("LEY", "RDL", "RDLEG", "RD"):
        return ".".join(parts[:4])
    return canonical_id


def _stub_metadata_for(canonical_id: str) -> dict:
    prefix = _infer_law_prefix(canonical_id)
    meta = dict(_LAW_METADATA.get(prefix, {}))
    if not meta:
        meta = {
            "kind": "unknown",
            "actor_organism": "BOE",
            "title": f"Stub for {canonical_id}",
            "binding_force": "unknown",
        }
    # Subsection-specific suffix → into the title for readability
    suffix = canonical_id[len(prefix):].lstrip(".")
    if suffix:
        meta["title"] = f"{meta['title']} — {suffix}"
    return meta


async def list_missing_anchors() -> list[str]:
    """Walk the seed catalog; intersect citation_anchors with existing
    :Norm.canonical_id; return the missing ones."""
    seeds, _ = load_seed_yaml()
    anchors: set[str] = set()
    for s in seeds:
        for c in (s.get("citation_anchors") or []):
            if c:
                anchors.add(c)
    if not anchors:
        return []
    rows = await query_corpus(
        "MATCH (n:Norm) WHERE n.canonical_id IN $a RETURN n.canonical_id AS id",
        {"a": sorted(anchors)},
    )
    have = {r["id"] for r in rows}
    return sorted(anchors - have)


async def create_stub(canonical_id: str) -> bool:
    """MERGE a stub :Norm node + the requisite CITES edges from each
    deduction that references it. Returns True on success."""
    meta = _stub_metadata_for(canonical_id)
    props = {
        "canonical_id":      canonical_id,
        "title":             meta.get("title", canonical_id)[:300],
        "kind":              meta.get("kind", "unknown"),
        "actor_organism":    meta.get("actor_organism", "BOE"),
        "branch":            meta.get("branch", ""),
        "binding_force":     meta.get("binding_force", "unknown"),
        "taxes_touched":     meta.get("taxes_touched") or [],
        "ccaa":              meta.get("ccaa", ""),
        "in_force_from":     meta.get("in_force_from", ""),
        "body_md":           "",
        "body_chars":        0,
        "status":            "stub_awaiting_body",
        "stub_created_at":   datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "stub_source":       "deduction_seed_catalog",
    }
    try:
        await query_corpus(
            """
            MERGE (n:Norm {canonical_id: $cid})
            SET n += $props
            RETURN n.canonical_id AS id
            """,
            {"cid": canonical_id, "props": props},
        )
        return True
    except Exception as e:
        print(f"  ✗ stub {canonical_id}: {type(e).__name__}: {e}", file=sys.stderr)
        return False


async def link_seed_to_stubs() -> dict:
    """For every seed whose citation_anchors now have :Norm (incl. stubs),
    re-create the CITES edges that didn't exist before. Re-uses the seed
    loader's persist path; idempotent."""
    from spain_tax.services.deduction_seed_loader import persist_seed_only
    return await persist_seed_only(None)


async def amain() -> int:
    print("→ scanning seed catalog for missing citation anchors…", file=sys.stderr)
    missing = await list_missing_anchors()
    print(f"  missing: {len(missing)}", file=sys.stderr)
    if not missing:
        print("✓ nothing to backfill", file=sys.stderr)
        return 0

    created = 0
    for cid in missing:
        if await create_stub(cid):
            created += 1
    print(f"✓ created {created}/{len(missing)} stub :Norm nodes", file=sys.stderr)

    print("→ re-linking seed CITES edges (idempotent)…", file=sys.stderr)
    result = await link_seed_to_stubs()
    print(f"  re-link: persisted={result['persisted']}, "
          f"citation_edges={result['citation_edges']}, "
          f"still_missing_norms={len(result['missing_norms'])}", file=sys.stderr)
    return 0


def main() -> int:
    return asyncio.run(amain())


if __name__ == "__main__":
    sys.exit(main())
