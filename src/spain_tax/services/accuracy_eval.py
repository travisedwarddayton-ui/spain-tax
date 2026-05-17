"""Accuracy evaluation primitives — pure-Python comparison helpers.

Used by `graphs/accuracy_eval_graph.py`. No graph I/O here; the graph
loads the snapshot and passes data in. Keeps the comparison logic
unit-testable and runnable without a live FalkorDB.

Five axes, one helper per axis:

    A1 score_a1_identity      — recall: golden items matched by some extracted
    A2 score_a2_numeric       — accuracy: matched items have correct numerics within tolerance
    A3 score_a3_eligibility   — Jaccard: requires_attributes overlap
    A4 score_a4_citation      — citation overlap (recall)
    A5 score_a5_judge         — graded out-of-band by Claude judge; reads :JudgeRuling rows

The orchestrator graph fan-outs to these, aggregates axis scores, and
gates against thresholds from the golden deck YAML.
"""

from __future__ import annotations
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import yaml


# ─────────────────────────────────────────────────────────────────────
# Data types
# ─────────────────────────────────────────────────────────────────────
@dataclass
class GoldenSpec:
    canonical_id: str
    expected_name_regex: str
    expected_tax: str
    expected_scope: str
    expected_formula_type: str
    expected_numeric: dict[str, float]
    expected_attributes: list[str]
    expected_citations: list[str]
    source_tier: str
    source_quote: str = ""
    source_norm: str = ""
    notes: str = ""


@dataclass
class GoldenDeck:
    period_year: int
    deductions: list[GoldenSpec]
    threshold: dict[str, float]
    gates: dict[str, float]


@dataclass
class IdentityMatch:
    golden_cid: str
    extracted_cid: Optional[str]
    kind: str                              # 'exact' | 'fuzzy' | 'missing'
    extracted: Optional[dict] = None       # the matched :Deduction props


@dataclass
class AxisResult:
    axis_id: str                           # 'A1' | 'A2' | ...
    score: float                           # 0.0 - 1.0
    threshold: float
    passed: bool
    detail: dict[str, Any] = field(default_factory=dict)


# ─────────────────────────────────────────────────────────────────────
# Loader
# ─────────────────────────────────────────────────────────────────────
def load_golden_deck(path: str | Path) -> GoldenDeck:
    """Read golden_deductions.yaml and return a GoldenDeck."""
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    items = []
    for d in data.get("deductions", []):
        items.append(GoldenSpec(
            canonical_id=d["canonical_id"],
            expected_name_regex=d.get("expected_name_regex", ""),
            expected_tax=d.get("expected_tax", ""),
            expected_scope=d.get("expected_scope", ""),
            expected_formula_type=d.get("expected_formula_type", ""),
            expected_numeric=d.get("expected_numeric") or {},
            expected_attributes=d.get("expected_attributes") or [],
            expected_citations=d.get("expected_citations") or [],
            source_tier=d.get("source_tier", "?"),
            source_quote=d.get("source_quote", ""),
            source_norm=d.get("source_norm", ""),
            notes=d.get("notes", ""),
        ))
    return GoldenDeck(
        period_year=int(data.get("period_year") or 2024),
        deductions=items,
        threshold=data.get("threshold") or {},
        gates=data.get("gates") or {},
    )


# ─────────────────────────────────────────────────────────────────────
# Identity matching (A1)
# ─────────────────────────────────────────────────────────────────────
def match_golden(golden: GoldenSpec,
                  extracted_by_cid: dict[str, dict]) -> IdentityMatch:
    """For one golden spec, find a corresponding extracted :Deduction.

    Strategy:
      1. Exact canonical_id match → 'exact'
      2. Fuzzy: same tax + same scope + name regex matches → 'fuzzy'
      3. None of the above → 'missing'
    """
    # 1) exact
    if golden.canonical_id in extracted_by_cid:
        return IdentityMatch(
            golden_cid=golden.canonical_id,
            extracted_cid=golden.canonical_id,
            kind="exact",
            extracted=extracted_by_cid[golden.canonical_id],
        )
    # 2) fuzzy
    if golden.expected_name_regex:
        try:
            pat = re.compile(golden.expected_name_regex)
        except re.error:
            pat = None
    else:
        pat = None
    candidates: list[dict] = []
    for d in extracted_by_cid.values():
        if d.get("tax") != golden.expected_tax:
            continue
        if d.get("scope") != golden.expected_scope:
            continue
        name = d.get("name") or ""
        if pat and pat.search(name):
            candidates.append(d)
    if candidates:
        # Prefer the one whose canonical_id shares the most stem with golden's
        golden_stem = golden.canonical_id.rsplit(".", 1)[-1]
        candidates.sort(key=lambda d: 0 if golden_stem in d.get("canonical_id", "") else 1)
        c = candidates[0]
        return IdentityMatch(
            golden_cid=golden.canonical_id,
            extracted_cid=c.get("canonical_id"),
            kind="fuzzy",
            extracted=c,
        )
    return IdentityMatch(
        golden_cid=golden.canonical_id,
        extracted_cid=None, kind="missing", extracted=None,
    )


def score_a1_identity(deck: GoldenDeck,
                       matches: list[IdentityMatch]) -> AxisResult:
    total = len(deck.deductions)
    if total == 0:
        return AxisResult("A1", 0.0,
                           deck.gates.get("A1_identity_recall", 0.90),
                           False, {"reason": "empty golden deck"})
    matched = sum(1 for m in matches if m.kind in ("exact", "fuzzy"))
    score = matched / total
    threshold = deck.gates.get("A1_identity_recall", 0.90)
    return AxisResult(
        axis_id="A1", score=score, threshold=threshold,
        passed=(score >= threshold),
        detail={
            "matched_exact": sum(1 for m in matches if m.kind == "exact"),
            "matched_fuzzy": sum(1 for m in matches if m.kind == "fuzzy"),
            "missing":       sum(1 for m in matches if m.kind == "missing"),
            "missing_ids":   [m.golden_cid for m in matches if m.kind == "missing"][:25],
        },
    )


# ─────────────────────────────────────────────────────────────────────
# Numeric accuracy (A2)
# ─────────────────────────────────────────────────────────────────────
def _within_tolerance(expected: float, actual: float, tol_pct: float) -> bool:
    if expected == 0:
        return abs(actual) <= 1e-9
    return abs(actual - expected) / abs(expected) * 100 <= tol_pct


def score_a2_numeric(deck: GoldenDeck,
                       matches: list[IdentityMatch]) -> AxisResult:
    tol = float(deck.threshold.get("numeric_tolerance_pct", 2.0))
    threshold = deck.gates.get("A2_numeric", 0.90)
    matched = [m for m in matches if m.kind in ("exact", "fuzzy") and m.extracted]
    if not matched:
        return AxisResult("A2", 0.0, threshold, False,
                           {"reason": "no matched items to score"})
    deck_by_cid = {g.canonical_id: g for g in deck.deductions}
    correct = 0
    examined = 0
    diffs: list[dict] = []
    for m in matched:
        g = deck_by_cid.get(m.golden_cid)
        if not g or not g.expected_numeric:
            continue
        tpl = m.extracted.get("formula_template_json") or "{}"
        try:
            tpl_d = json.loads(tpl) if isinstance(tpl, str) else tpl
        except json.JSONDecodeError:
            tpl_d = {}
        for k, exp in g.expected_numeric.items():
            # Resolve from extracted template with alias awareness
            actual = _resolve_numeric(tpl_d, k)
            examined += 1
            if actual is None:
                diffs.append({"cid": m.golden_cid, "field": k,
                              "expected": exp, "actual": None,
                              "ok": False})
                continue
            ok = _within_tolerance(float(exp), float(actual), tol)
            if ok:
                correct += 1
            else:
                diffs.append({"cid": m.golden_cid, "field": k,
                              "expected": exp, "actual": actual,
                              "ok": False})
    if examined == 0:
        return AxisResult("A2", 1.0, threshold, True,
                           {"note": "no golden items have expected_numeric"})
    score = correct / examined
    return AxisResult(
        axis_id="A2", score=score, threshold=threshold,
        passed=(score >= threshold),
        detail={"examined_fields": examined,
                "correct_fields": correct,
                "tolerance_pct": tol,
                "sample_diffs": diffs[:25]},
    )


_NUMERIC_ALIASES = {
    "flat_amount":  ["flat_amount", "flat_amount_general", "amount", "fixed_amount",
                      "cuota_eur_mes", "cuota_mes_eur", "monthly_amount"],
    "percent":      ["percent", "percentage", "rate", "porcentaje", "tipo"],
    "cap_eur":      ["cap_eur", "cap_eur_anual", "cap_eur_total",
                      "cap_acumulado_eur", "limit_eur", "limite_eur",
                      "facturacion_max_eur", "max_eur", "umbral_eur"],
    "per_unit":     ["per_unit", "per_hijo", "per_descendiente"],
}


def _resolve_numeric(template: dict, expected_key: str) -> Optional[float]:
    """Pull a numeric value from a formula_template with alias awareness.

    Searches three places:
      1. Top-level template keys (or their aliases)
      2. Inside `tiers[]` — for tiered/brackets formulas, takes the
         FIRST tier's value (typically the headline rate/amount, e.g.
         the 80% donativos rate or the €80 tarifa-plana monthly cuota)
      3. Inside any nested dict under known config keys
    """
    if not isinstance(template, dict):
        return None
    aliases = _NUMERIC_ALIASES.get(expected_key, [expected_key])
    # 1) top-level
    for alias in aliases:
        if alias in template:
            v = template[alias]
            try:
                return float(v)
            except (TypeError, ValueError):
                continue
    # 2) tiers[] — first tier wins (headline rate)
    tiers = template.get("tiers")
    if isinstance(tiers, list):
        for tier in tiers:
            if not isinstance(tier, dict):
                continue
            for alias in aliases:
                if alias in tier:
                    v = tier[alias]
                    try:
                        return float(v)
                    except (TypeError, ValueError):
                        continue
    # 3) nested config dicts
    for key, val in template.items():
        if isinstance(val, dict):
            for alias in aliases:
                if alias in val:
                    v = val[alias]
                    try:
                        return float(v)
                    except (TypeError, ValueError):
                        continue
    return None


# ─────────────────────────────────────────────────────────────────────
# Eligibility accuracy (A3)
# ─────────────────────────────────────────────────────────────────────
def _jaccard(a: set, b: set) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def score_a3_eligibility(deck: GoldenDeck,
                          matches: list[IdentityMatch]) -> AxisResult:
    threshold = deck.gates.get("A3_eligibility", 0.85)
    matched = [m for m in matches if m.kind in ("exact", "fuzzy") and m.extracted]
    if not matched:
        return AxisResult("A3", 0.0, threshold, False,
                           {"reason": "no matched items to score"})
    deck_by_cid = {g.canonical_id: g for g in deck.deductions}
    similarities: list[float] = []
    per_item: list[dict] = []
    for m in matched:
        g = deck_by_cid.get(m.golden_cid)
        if not g:
            continue
        exp = set(g.expected_attributes or [])
        actual = set(m.extracted.get("requires_attributes") or [])
        sim = _jaccard(exp, actual)
        similarities.append(sim)
        per_item.append({"cid": m.golden_cid, "jaccard": round(sim, 3),
                          "expected": sorted(exp),
                          "actual":   sorted(actual),
                          "missing":  sorted(exp - actual),
                          "extra":    sorted(actual - exp)})
    mean = sum(similarities) / len(similarities) if similarities else 0.0
    return AxisResult(
        axis_id="A3", score=mean, threshold=threshold,
        passed=(mean >= threshold),
        detail={"n_items": len(similarities),
                "mean_jaccard": round(mean, 3),
                "min_jaccard": round(min(similarities), 3) if similarities else 0,
                "max_jaccard": round(max(similarities), 3) if similarities else 0,
                "worst_items": sorted(per_item, key=lambda p: p["jaccard"])[:15]},
    )


# ─────────────────────────────────────────────────────────────────────
# Citation accuracy (A4)
# ─────────────────────────────────────────────────────────────────────
def score_a4_citation(deck: GoldenDeck,
                       matches: list[IdentityMatch]) -> AxisResult:
    threshold = deck.gates.get("A4_citation", 0.90)
    min_recall = int(deck.threshold.get("citation_recall_min", 1))
    matched = [m for m in matches if m.kind in ("exact", "fuzzy") and m.extracted]
    if not matched:
        return AxisResult("A4", 0.0, threshold, False,
                           {"reason": "no matched items to score"})
    deck_by_cid = {g.canonical_id: g for g in deck.deductions}
    correct = 0
    examined = 0
    diffs: list[dict] = []
    for m in matched:
        g = deck_by_cid.get(m.golden_cid)
        if not g or not g.expected_citations:
            continue
        examined += 1
        expected = set(g.expected_citations)
        # Allow article-suffix tolerance: match if extracted has citation
        # whose canonical_id STARTS WITH an expected (e.g. golden expects
        # ES.LEY.35.2006.art.81 and extracted has ES.LEY.35.2006.art.81.bis)
        extracted = set(m.extracted.get("citations") or [])
        match_count = 0
        for e in expected:
            if e in extracted:
                match_count += 1
            else:
                # prefix-stem match
                for x in extracted:
                    if x.startswith(e) or e.startswith(x):
                        match_count += 1
                        break
        if match_count >= min_recall:
            correct += 1
        else:
            diffs.append({"cid": m.golden_cid,
                          "expected": sorted(expected),
                          "actual":   sorted(extracted)[:8]})
    if examined == 0:
        return AxisResult("A4", 1.0, threshold, True,
                           {"note": "no golden items have expected_citations"})
    score = correct / examined
    return AxisResult(
        axis_id="A4", score=score, threshold=threshold,
        passed=(score >= threshold),
        detail={"examined": examined, "correct": correct,
                "min_recall_per_item": min_recall,
                "failures": diffs[:25]},
    )


# ─────────────────────────────────────────────────────────────────────
# Judge sampling (A5 setup) — actual grading happens out-of-band
# ─────────────────────────────────────────────────────────────────────
def select_judge_samples(extracted_list: list[dict],
                          deck: GoldenDeck,
                          n: int = 30,
                          seed: int = 0) -> list[dict]:
    """Pick `n` random extracted :Deduction NOT in the golden deck. Each
    sample carries everything the judge needs to grade it:
        - canonical_id
        - tax, scope, formula_type
        - description_es
        - formula_template_json
        - requires_attributes
        - citations
        - source_pdf_sha256 (for excerpt fetch)
    """
    import random
    golden_cids = {g.canonical_id for g in deck.deductions}
    pool = [d for d in extracted_list if d.get("canonical_id") not in golden_cids]
    if not pool:
        return []
    rng = random.Random(seed)
    chosen = rng.sample(pool, min(n, len(pool)))
    out = []
    for d in chosen:
        out.append({
            "canonical_id": d.get("canonical_id"),
            "tax":          d.get("tax"),
            "scope":        d.get("scope"),
            "formula_type": d.get("formula_type"),
            "name":         d.get("name"),
            "description_es": d.get("description_es"),
            "formula_template_json": d.get("formula_template_json"),
            "requires_attributes":   d.get("requires_attributes") or [],
            "citations":             d.get("citations") or [],
            "extracted_from_sha":    d.get("extracted_from_sha"),
        })
    return out


def score_a5_judge(deck: GoldenDeck,
                    rulings: list[dict]) -> AxisResult:
    """Score from previously-persisted :JudgeRuling rows.
    rulings: list of dicts with keys: canonical_id, verdict ('approve'|'weak'|'reject'),
             reason, judged_at, judged_by.

    `approve` and `weak` both count as ≥ pass; only `reject` counts as failure.
    A5 requires at least 5 rulings to produce a score (else returns 0.0 with
    'pending' status)."""
    threshold = deck.gates.get("A5_judge_approval", 0.90)
    if len(rulings) < 5:
        return AxisResult("A5", 0.0, threshold, False, {
            "status": "pending",
            "rulings_received": len(rulings),
            "rulings_required": 5,
            "reason": "need ≥5 rulings to compute A5 — Claude judge has not graded enough",
        })
    approved = sum(1 for r in rulings
                    if (r.get("verdict") or "").lower() in ("approve", "weak"))
    score = approved / len(rulings)
    return AxisResult(
        axis_id="A5", score=score, threshold=threshold,
        passed=(score >= threshold),
        detail={"total_rulings": len(rulings),
                "approved": approved,
                "rejected": sum(1 for r in rulings
                                 if (r.get("verdict") or "").lower() == "reject"),
                "recent_rejects": [r.get("canonical_id") for r in rulings
                                    if (r.get("verdict") or "").lower() == "reject"][:10]},
    )


# ─────────────────────────────────────────────────────────────────────
# Aggregate gate
# ─────────────────────────────────────────────────────────────────────
def overall_gate(axes: list[AxisResult]) -> tuple[bool, list[str]]:
    """All-axes-must-pass gate. Returns (passed, failing_axis_ids)."""
    failing = [a.axis_id for a in axes if not a.passed]
    return (len(failing) == 0, failing)
