"""Categorizer — assign one or more :Category to each :Norm.

Two-pass classifier:

  Pass 1: STRUCTURAL  (deterministic, no text scan)
    For each :Norm, look at:
      - parent_norm_canonical_id (e.g. ES.LEY.35.2006 → IRPF root)
      - canonical_id prefix match against each Category.anchor_norms
    Score: 1.0 (exact anchor match) or 0.7 (parent-norm match)

  Pass 2: KEYWORD  (Spanish phrase matching against body_md)
    For each Category with non-empty `keywords`, count how many of its
    phrases appear in the Norm body_md. Phrase hits are weighted by
    inverse phrase length (longer phrases = more discriminating) and
    summed. Score normalised 0-1.

The two passes are combined per (Norm, Category) pair; the union goes
out as [:CATEGORIZED_AS {score, method}] edges. A Norm typically gets
2-4 categories — its tax root, any structural sub-leaf its anchor
matches, and the keyword-density topical leaves it scored on.

Pure functions; the driver script persists the edges.
"""

from __future__ import annotations
import re
from collections import defaultdict
from dataclasses import dataclass
from typing import Optional


@dataclass(slots=True)
class CategoryAssignment:
    norm_canonical_id: str
    category_canonical_id: str
    score: float                 # 0..1
    method: str                  # 'structural' | 'keyword' | 'lever_anchor'
    matched_keywords: list[str]


# Pre-compiled per-category lookups built once per categorize() invocation.
@dataclass(slots=True)
class _IndexedCategory:
    canonical_id: str
    parent: str                  # immediate parent or '' for root
    tax: str
    anchor_set: set[str]         # exact canonical_ids that map here
    anchor_prefixes: list[str]   # parent-norm prefixes (no .art.* suffix)
    keyword_terms: list[tuple[str, float]]   # (lowercased phrase, weight)


def build_index(categories: list[dict]) -> list[_IndexedCategory]:
    """Pre-compile categories for fast per-norm classification."""
    out: list[_IndexedCategory] = []
    for c in categories:
        anchors = set(c.get("anchor_norms") or [])
        # Prefix index: any anchor without an .art.X suffix is a parent-norm
        # anchor; anchors WITH .art.X are exact.
        prefixes: list[str] = []
        for a in anchors:
            if ".art." not in a and ".disp." not in a:
                prefixes.append(a)
        keyword_terms: list[tuple[str, float]] = []
        for kw in (c.get("keywords") or []):
            if not kw or len(kw) < 3:
                continue
            # Weight = sqrt(len) so a 30-char phrase is ~3× a 10-char one
            weight = (len(kw) / 10.0) ** 0.5
            keyword_terms.append((kw.lower(), weight))
        out.append(_IndexedCategory(
            canonical_id=c["canonical_id"],
            parent=c.get("parent_canonical_id") or "",
            tax=c.get("tax") or "",
            anchor_set=anchors,
            anchor_prefixes=prefixes,
            keyword_terms=keyword_terms,
        ))
    return out


def categorize_norm(
    norm_canonical_id: str,
    body_md: str,
    parent_norm_canonical_id: str,
    indexed: list[_IndexedCategory],
    *,
    min_keyword_score: float = 0.5,
    max_categories: int = 6,
) -> list[CategoryAssignment]:
    """Return a sorted list of CategoryAssignments for one Norm.

    Strategy:
      - structural pass first (high confidence)
      - keyword pass second (additive)
      - dedupe by category, keep max score
      - cap at max_categories per norm
    """
    by_cat: dict[str, CategoryAssignment] = {}
    body_lc = (body_md or "").lower()

    # Pass 1: structural
    for ic in indexed:
        # Exact anchor match — strongest signal
        if norm_canonical_id in ic.anchor_set:
            _record(by_cat, ic.canonical_id, 1.0, "structural", [], norm_canonical_id)
            continue
        # Parent-norm match (e.g. ES.LEY.35.2006.art.30 → IRPF root via ES.LEY.35.2006)
        if parent_norm_canonical_id and parent_norm_canonical_id in ic.anchor_prefixes:
            _record(by_cat, ic.canonical_id, 0.7, "structural", [], norm_canonical_id)
            continue
        # The norm itself is a parent listed as anchor (covers the cases
        # where we ARE one of the seeded leaves' anchor norms)
        for prefix in ic.anchor_prefixes:
            if norm_canonical_id == prefix or norm_canonical_id.startswith(prefix + "."):
                _record(by_cat, ic.canonical_id, 0.85, "structural", [], norm_canonical_id)
                break

    # Pass 2: keyword
    if body_lc:
        for ic in indexed:
            if not ic.keyword_terms:
                continue
            matched: list[str] = []
            score_acc = 0.0
            for phrase_lc, weight in ic.keyword_terms:
                if phrase_lc in body_lc:
                    matched.append(phrase_lc)
                    score_acc += weight
            if matched:
                # Normalise to 0..1 — assume any single 10-char phrase = ~0.6
                normalised = min(1.0, score_acc / 3.0)
                if normalised >= min_keyword_score or ic.canonical_id in by_cat:
                    _record(by_cat, ic.canonical_id, normalised, "keyword", matched, norm_canonical_id)

    # Promote leaf categories' parents (if a leaf matched, its parent root must too)
    parents_to_add: dict[str, float] = {}
    for cid, assignment in list(by_cat.items()):
        # Walk up the parent chain — find the corresponding indexed entry
        cur_parent = next((ic.parent for ic in indexed if ic.canonical_id == cid), "")
        while cur_parent:
            if cur_parent not in by_cat and cur_parent not in parents_to_add:
                parents_to_add[cur_parent] = max(0.6, assignment.score - 0.2)
            cur_parent = next((ic.parent for ic in indexed if ic.canonical_id == cur_parent), "")
    for parent_id, sc in parents_to_add.items():
        _record(by_cat, parent_id, sc, "structural", [], norm_canonical_id)

    # Sort + cap
    out = sorted(by_cat.values(), key=lambda a: -a.score)
    return out[:max_categories]


def _record(
    by_cat: dict[str, CategoryAssignment],
    cid: str,
    score: float,
    method: str,
    matched: list[str],
    norm_id: str,
) -> None:
    """Update by_cat[cid] with the higher-scoring assignment."""
    existing = by_cat.get(cid)
    if existing is None or score > existing.score:
        by_cat[cid] = CategoryAssignment(
            norm_canonical_id=norm_id,
            category_canonical_id=cid,
            score=round(score, 3),
            method=method,
            matched_keywords=matched[:5],
        )
