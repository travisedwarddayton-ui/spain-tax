"""Retrieval ranker — given a chunk of Manual text, which seeds plausibly
appear there?

The LLM extracts in retrieval-augmented mode: it sees only a shortlist
of candidate seeds. This avoids canonical_id hallucination and keeps the
prompt under control. The ranker has to be CHEAP (runs per-chunk) and
HIGH-RECALL (we'd rather give the LLM 12 candidates including 2
irrelevant ones than miss the right seed).

Score = 0.6 * keyword_jaccard + 0.4 * normalized_phrase_hit_count

Vector similarity over chunk-text↔seed-description was tested but
adds ~80ms latency for marginal precision; lexical is enough at this
scale (50 seeds × 200 chunks = 10K comparisons, all in-memory).
"""

from __future__ import annotations
import re
import unicodedata
from typing import Iterable


_WORD_RE = re.compile(r"[a-záéíóúñü0-9]{3,}", re.IGNORECASE)


def _normalize(text: str) -> str:
    """Lowercase + strip accents — Spanish keyword matching is robust
    against accent variation in OCR'd PDFs."""
    text = text.lower()
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return text


def _tokens(text: str) -> set[str]:
    return set(_WORD_RE.findall(_normalize(text)))


def score_seed_against_chunk(seed: dict, chunk_tokens: set[str], chunk_normalized: str) -> float:
    """Returns a float in [0, 1]. Two signals:

      - keyword_jaccard: |seed_kw ∩ chunk_tokens| / |seed_kw|
        (recall over seed keywords, not Jaccard symmetric — we want to
         know "did the chunk hit my keywords", not "are we similar")
      - phrase_hits: count of multi-word keywords found verbatim in
        the chunk text, normalised by total multi-word keywords

    The seed's `name` and `description_template` words also count as
    bonus keywords (lighter weight)."""
    kw = seed.get("keywords_es") or []
    if not kw:
        # Fall back to seed name words only
        kw = [seed.get("name", "")]
    kw_tokens: set[str] = set()
    phrases: list[str] = []
    for k in kw:
        norm = _normalize(k)
        toks = set(_WORD_RE.findall(norm))
        kw_tokens |= toks
        if " " in norm and len(norm) > 8:
            phrases.append(norm)
    if not kw_tokens:
        return 0.0

    hit = kw_tokens & chunk_tokens
    keyword_recall = len(hit) / max(1, len(kw_tokens))

    phrase_score = 0.0
    if phrases:
        phrase_score = sum(1 for p in phrases if p in chunk_normalized) / len(phrases)

    # Tax-specific bonus: if "iva"/"irpf"/etc appears in chunk AND it
    # matches the seed's tax, +0.05. Prevents IRPF seeds from matching
    # an IVA chunk on generic words.
    tax = (seed.get("tax") or "").lower()
    tax_bonus = 0.05 if tax and tax in chunk_normalized else 0.0

    # CCAA-specific bonus: if the chunk mentions a CCAA name and the
    # seed is for that CCAA, big boost.
    ccaa_bonus = 0.0
    seed_ccaa = seed.get("ccaa_scope") or []
    if seed_ccaa and seed_ccaa != ["*"]:
        _ccaa_words = {
            "MAD": ["madrid"], "CAT": ["cataluna", "catalunya"], "AND": ["andalucia"],
            "VAL": ["valencia", "comunitat valenciana"], "ARA": ["aragon"],
            "AST": ["asturias", "principado de asturias"], "BAL": ["baleares", "illes balears"],
            "CAN": ["canarias"], "CNT": ["cantabria"], "CYL": ["castilla y leon"],
            "CLM": ["castilla-la mancha", "castilla la mancha"], "EXT": ["extremadura"],
            "GAL": ["galicia"], "LRJ": ["la rioja"], "MUR": ["murcia"],
            "CEU": ["ceuta"], "MEL": ["melilla"],
            "VIZ": ["vizcaya", "bizkaia"], "ALV": ["alava", "araba"],
            "GIP": ["guipuzcoa", "gipuzkoa"], "NAV": ["navarra"],
        }
        for code in seed_ccaa:
            for w in _ccaa_words.get(code, []):
                if w in chunk_normalized:
                    ccaa_bonus = 0.15
                    break

    return min(1.0, 0.6 * keyword_recall + 0.4 * phrase_score + tax_bonus + ccaa_bonus)


def rank_candidates(
    chunk_text: str,
    seeds: list[dict],
    top_k: int = 12,
    min_score: float = 0.05,
) -> tuple[list[dict], dict[str, float]]:
    """Returns (candidates, scores_by_canonical_id).

    `candidates` is a list of seed dicts (the full record, not just IDs),
    capped at top_k, sorted by descending score, filtered by min_score.

    Edge cases:
      - empty chunk → empty result
      - no seeds match above min_score → return top 3 anyway so the LLM
        has *something* to consider (better recall, the LLM can mark
        them irrelevant)
    """
    if not chunk_text or not seeds:
        return [], {}
    chunk_norm = _normalize(chunk_text)
    chunk_tokens = _tokens(chunk_text)

    scored: list[tuple[float, dict]] = []
    for s in seeds:
        score = score_seed_against_chunk(s, chunk_tokens, chunk_norm)
        scored.append((score, s))

    scored.sort(key=lambda x: -x[0])
    above = [(sc, s) for sc, s in scored if sc >= min_score][:top_k]
    if not above:
        # Recall floor — give the LLM the top 3 even if nothing scored
        above = scored[:3]

    candidates = [s for _, s in above]
    score_map = {s["canonical_id"]: sc for sc, s in above}
    return candidates, score_map
