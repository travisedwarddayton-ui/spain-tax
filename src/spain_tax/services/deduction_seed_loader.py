"""Load + persist the hand-curated :Deduction seed catalog.

The YAML at `catalog/seed/deductions_seed.yaml` is the bedrock — the
~50 deductions an expert tax accountant would name without thinking.
The LangGraph enriches them with current-period details from AEAT
Manuales and discovers the long tail.

Two persistence flavours:
  - `persist_seed_only()` — MERGE :Deduction nodes with seed_status='seed'.
    Idempotent: re-runs overwrite the same canonical_ids without dups.
  - `lookup_seed_by_canonical_id(cid)` — for the retrieval ranker.

The seed YAML is also the source of truth for the retrieval ranker
(keywords_es) and the auto-Lever generator (formula_template).
"""

from __future__ import annotations
import os
import yaml
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


_DEFAULT_SEED_PATH = (
    Path(__file__).resolve().parents[1] / "catalog" / "seed" / "deductions_seed.yaml"
)


def load_seed_yaml(path: str | Path | None = None) -> tuple[list[dict], dict]:
    """Returns (deductions_list, meta).

    Validates only the structural shape — invariant enforcement happens
    at persist time (so a single malformed entry doesn't fail the load)."""
    p = Path(path or _DEFAULT_SEED_PATH)
    text = p.read_text(encoding="utf-8")
    doc = yaml.safe_load(text)
    seeds = doc.get("deductions") or []
    # Defensive coercion: PyYAML auto-types bare numerics in flow-list
    # keywords (`5,2 recargo` → int 5 + str). Force every keyword to str
    # so the retrieval ranker can call .lower() without surprise.
    for s in seeds:
        kws = s.get("keywords_es") or []
        s["keywords_es"] = [str(k) for k in kws if k is not None]
    meta = {
        "seed_version":         doc.get("seed_version", ""),
        "period_year_assumed":  doc.get("period_year_assumed", 0),
        "seed_path":            str(p),
        "loaded_at":            datetime.utcnow().isoformat(timespec="seconds"),
        "count":                len(seeds),
    }
    return seeds, meta


def _seed_to_cypher_props(seed: dict, seed_meta: dict) -> dict:
    """Flatten a YAML seed entry into :Deduction node properties.

    Note: formula_template (nested dict) goes onto the node as a JSON
    string — FalkorDB Cypher doesn't accept nested-map properties.
    Same for keywords_es (list-of-string OK as native list)."""
    import json as _json
    return {
        "canonical_id":          seed["canonical_id"],
        "name":                  seed["name"],
        "tax":                   seed["tax"],
        "scope":                 seed["scope"],
        "formula_type":          seed["formula_type"],
        "description_es":        seed.get("description_es_template", "")[:600],
        "description_template":  seed.get("description_es_template", ""),
        "formula_template_json": _json.dumps(seed.get("formula_template", {}), ensure_ascii=False),
        "regime_scope":          seed.get("regime_scope") or [],
        "entity_scope":          seed.get("entity_scope") or [],
        "ccaa_scope":            seed.get("ccaa_scope") or ["*"],
        "requires_attributes":   seed.get("requires_attributes") or [],
        "keywords_es":           seed.get("keywords_es") or [],
        "max_amount_eur":        (seed.get("formula_template") or {}).get("cap_eur"),
        "seed_status":           "seed",
        "seed_version":          seed_meta.get("seed_version", ""),
        "seed_loaded_at":        seed_meta.get("loaded_at", ""),
        "extractor_model":       "seed_yaml",
        "extractor_prompt_version": seed_meta.get("seed_version", ""),
    }


async def persist_seed_only(path: str | Path | None = None) -> dict:
    """MERGE all seed entries as :Deduction nodes; create CITES edges to
    citation_anchors that exist as :Norm.

    Returns counts: {loaded, persisted, citation_edges, missing_norms}.
    A missing :Norm doesn't block persistence — the deduction node still
    lands; the citation edge just doesn't get created and the missing
    canonical_id is surfaced so the operator knows the corpus is short
    a specific norm.
    """
    from spain_tax.services.falkor import query_corpus

    seeds, seed_meta = load_seed_yaml(path)
    persisted: list[str] = []
    citation_edges = 0
    missing_norms: dict[str, list[str]] = {}    # ded_cid → [missing norm cids]

    for s in seeds:
        cid = s["canonical_id"]
        props = _seed_to_cypher_props(s, seed_meta)
        try:
            await query_corpus(
                """
                MERGE (d:Deduction {canonical_id: $cid})
                SET d += $props
                RETURN d.canonical_id AS id
                """,
                {"cid": cid, "props": props},
            )
            persisted.append(cid)
        except Exception:
            continue

        # CITES edges to anchor norms
        anchors = s.get("citation_anchors") or []
        if anchors:
            rows = await query_corpus(
                """
                MATCH (n:Norm) WHERE n.canonical_id IN $anchors
                RETURN n.canonical_id AS id
                """,
                {"anchors": anchors},
            )
            found = {r["id"] for r in rows}
            missing = [a for a in anchors if a not in found]
            if missing:
                missing_norms[cid] = missing
            for ok_cid in found:
                try:
                    await query_corpus(
                        """
                        MATCH (d:Deduction {canonical_id: $cid})
                        MATCH (n:Norm {canonical_id: $norm})
                        MERGE (d)-[r:CITES]->(n)
                        SET r.from_seed = true
                        """,
                        {"cid": cid, "norm": ok_cid},
                    )
                    citation_edges += 1
                except Exception:
                    continue

    return {
        "loaded":          len(seeds),
        "persisted":       len(persisted),
        "citation_edges":  citation_edges,
        "missing_norms":   missing_norms,
        "seed_version":    seed_meta.get("seed_version", ""),
    }


async def list_all_seeds_from_graph() -> list[dict]:
    """Read back the persisted seeds (for the retrieval ranker). Cypher
    is faster than re-parsing YAML when the graph already has them."""
    from spain_tax.services.falkor import query_corpus
    import json as _json

    rows = await query_corpus(
        """
        MATCH (d:Deduction) WHERE d.seed_status IS NOT NULL
        RETURN d.canonical_id          AS canonical_id,
               d.name                  AS name,
               d.tax                   AS tax,
               d.scope                 AS scope,
               d.formula_type          AS formula_type,
               d.ccaa_scope            AS ccaa_scope,
               d.regime_scope          AS regime_scope,
               d.entity_scope          AS entity_scope,
               d.keywords_es           AS keywords_es,
               d.requires_attributes   AS requires_attributes,
               d.formula_template_json AS formula_template_json,
               d.description_template  AS description_template
        """
    )
    out = []
    for r in rows:
        fmt_json = r.get("formula_template_json") or "{}"
        try:
            fmt = _json.loads(fmt_json)
        except Exception:
            fmt = {}
        out.append({
            "canonical_id":         r["canonical_id"],
            "name":                 r["name"],
            "tax":                  r["tax"],
            "scope":                r["scope"],
            "formula_type":         r["formula_type"],
            "ccaa_scope":           r.get("ccaa_scope") or [],
            "regime_scope":         r.get("regime_scope") or [],
            "entity_scope":         r.get("entity_scope") or [],
            "keywords_es":          r.get("keywords_es") or [],
            "requires_attributes":  r.get("requires_attributes") or [],
            "formula_template":     fmt,
            "description_template": r.get("description_template", ""),
        })
    return out


def merge_deltas_into_template(template: dict, deltas: dict) -> dict:
    """Apply LLM-emitted deltas onto a seed's formula_template.

    Strategy: shallow merge for scalar fields, append for lists, no-op
    for None values. Deltas may target the top-level template OR nest
    into 'tiers' (TODO: tier-level delta handling once that pattern
    actually appears in extractions)."""
    if not deltas:
        return template
    out = dict(template)
    for k, v in deltas.items():
        if v is None:
            continue
        if k == "citation_canonical_ids":
            # Append uniquely; never overwrite the anchor list
            existing = set(out.get("citation_anchors_runtime") or [])
            new = [c for c in v if c not in existing]
            out["citation_anchors_runtime"] = list(existing) + new
        elif k == "notes_es":
            existing = out.get("notes_es") or []
            if isinstance(existing, list):
                out["notes_es"] = existing + [v]
            else:
                out["notes_es"] = [existing, v]
        else:
            out[k] = v
    return out
