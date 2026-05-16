"""Backfill missing :Norm sub-articles by extracting them from the
parent law's body_md that we already have in the corpus.

WHY this is cheap:
  - The corpus has LEY 35/2006 (LIRPF), 37/1992 (LIVA), 27/2014 (LIS),
    19/1991 (Patrimonio), 20/2007 (Estatuto Autónomo) loaded with full
    body text. We have ~472 + 364 + 630 articles already split.
  - But the original article splitter (task #42) only handled the
    pattern `Artículo N` — it skipped:
        Artículo N bis | ter | quater | quinquies | sexies | septies |
                    octies | nonies | decies | undecies
        Disposición transitoria primera|segunda|...|vigésima
        Disposición adicional primera|segunda|...|vigésima
        Disposición final primera|...|vigésima
        Disposición derogatoria
  - Our :Deduction seeds + Qwen's extractions DO cite these formats.
  - This script re-splits each parent law for these patterns, MERGE's
    the missing sub-articles as :Norm children with proper canonical_id.

Inputs: canonical_ids to backfill (auto-detected from V8 failures or
specified manually).

Output: persists missing :Norm + parent HAS_ARTICULO/HAS_APARTADO edges,
with status='extracted_from_parent' provenance.
"""

from __future__ import annotations
import asyncio
import re
import sys
from datetime import datetime, timezone

from spain_tax.services.falkor import query_corpus


# ─────────────────────────────────────────────────────────────────────
# Subsection extractors — one per "exotic" article shape
# ─────────────────────────────────────────────────────────────────────

# Roman/ordinal Spanish ordinals → integer (for disp.trans/adic naming)
_ORD_ES = {
    "primera": 1, "segunda": 2, "tercera": 3, "cuarta": 4, "quinta": 5,
    "sexta": 6, "séptima": 7, "septima": 7, "octava": 8, "novena": 9,
    "décima": 10, "decima": 10, "undécima": 11, "undecima": 11,
    "duodécima": 12, "duodecima": 12, "decimotercera": 13,
    "decimocuarta": 14, "decimoquinta": 15, "decimosexta": 16,
    "decimoséptima": 17, "decimoseptima": 17, "decimoctava": 18,
    "decimonovena": 19, "vigésima": 20, "vigesima": 20,
}
# Reverse map for canonical_id formation (we keep the numeric ordinal in slug)
_ORD_INT_TO_ROMAN_FEM = {
    1: "1ª", 2: "2ª", 3: "3ª", 4: "4ª", 5: "5ª",
    6: "6ª", 7: "7ª", 8: "8ª", 9: "9ª", 10: "10ª",
    11: "11ª", 12: "12ª", 13: "13ª", 14: "14ª", 15: "15ª",
    16: "16ª", 17: "17ª", 18: "18ª", 19: "19ª", 20: "20ª",
}

# Subsection-suffix words (Spanish legal "bis" tradition)
_BIS_SUFFIX = ["bis", "ter", "quater", "quinquies", "sexies",
                "septies", "octies", "nonies", "decies",
                "undecies", "duodecies"]


def _norm_text(s: str) -> str:
    """Light whitespace normalisation; preserves case."""
    return re.sub(r"\s+", " ", s).strip()


def extract_disposiciones(parent_law_cid: str, body: str,
                            kind: str) -> list[tuple[str, str, str]]:
    """Returns list of (canonical_id, title, body_excerpt) for each
    `Disposición {kind} {ordinal_es}` found in the parent body.

    kind ∈ {'transitoria', 'adicional', 'final', 'derogatoria'}.
    canonical_id format: <parent>.disp.<kind_short>.<n>ª"""
    kind_short = {"transitoria": "trans", "adicional": "adic",
                    "final": "final", "derogatoria": "derog"}[kind]
    # Match: "Disposición {kind} <ordinal>"  (case-insensitive, Spanish accents)
    ordinals_pat = "|".join(sorted(_ORD_ES.keys(), key=len, reverse=True))
    pattern = re.compile(
        rf"\bDisposici[oó]n\s+{kind}\s+({ordinals_pat})\b",
        re.IGNORECASE,
    )
    matches = list(pattern.finditer(body))
    out: list[tuple[str, str, str]] = []
    for i, m in enumerate(matches):
        ord_word = m.group(1).lower()
        ord_num = _ORD_ES.get(ord_word)
        if ord_num is None:
            continue
        start = m.start()
        # Section body ends at the next disposición or article header,
        # OR end of parent body.
        next_start = matches[i+1].start() if i+1 < len(matches) else len(body)
        # Also stop at next "Artículo N" header to be safe
        next_art = re.search(r"\n\s*(Artículo\s+\d+|Art[ií]culo\s+\d+|TÍTULO\s+|CAPÍTULO\s+)",
                              body[start:next_start])
        if next_art:
            next_start = start + next_art.start()
        excerpt = _norm_text(body[start:next_start])[:6000]
        if len(excerpt) < 40:
            continue
        slug_ord = f"{ord_num}ª"
        cid = f"{parent_law_cid}.disp.{kind_short}.{slug_ord}"
        title = f"{parent_law_cid} — Disposición {kind} {ord_word}"
        out.append((cid, title, excerpt))
    return out


def extract_bis_articles(parent_law_cid: str, body: str) -> list[tuple[str, str, str]]:
    """Returns list of (canonical_id, title, body_excerpt) for each
    `Artículo N bis/ter/quater/...` in the parent body.

    canonical_id format: <parent>.art.<N>.<suffix>  (lowercase suffix)"""
    suffix_alt = "|".join(_BIS_SUFFIX)
    pattern = re.compile(
        rf"\bArt[ií]culo\s+(\d+)\s+({suffix_alt})\b\.?",
        re.IGNORECASE,
    )
    matches = list(pattern.finditer(body))
    out: list[tuple[str, str, str]] = []
    for i, m in enumerate(matches):
        art_num = m.group(1)
        suffix = m.group(2).lower()
        start = m.start()
        # Next article boundary
        next_pat = re.compile(
            r"\n\s*(Artículo\s+\d+(?:\s+(?:bis|ter|quater|quinquies|sexies|septies|"
            r"octies|nonies|decies|undecies|duodecies))?|"
            r"Disposici[oó]n\s+(?:transitoria|adicional|final|derogatoria)|"
            r"TÍTULO\s+|CAPÍTULO\s+)",
            re.IGNORECASE,
        )
        m2 = next_pat.search(body, m.end() + 5)
        next_start = m2.start() if m2 else len(body)
        # cap at 8000 chars per article
        excerpt = _norm_text(body[start:min(next_start, start + 8000)])
        if len(excerpt) < 40:
            continue
        cid = f"{parent_law_cid}.art.{art_num}.{suffix}"
        title = f"{parent_law_cid} — Artículo {art_num} {suffix}"
        out.append((cid, title, excerpt))
    return out


# ─────────────────────────────────────────────────────────────────────
# Backfill driver
# ─────────────────────────────────────────────────────────────────────
async def get_parent_body(canonical_id: str) -> str:
    """Fetch body_md / body_md_full for a parent law :Norm."""
    rows = await query_corpus(
        """
        MATCH (n:Norm {canonical_id: $cid})
        RETURN coalesce(n.body_md_full, n.body_md, '') AS body
        """,
        {"cid": canonical_id},
    )
    if not rows:
        return ""
    return rows[0].get("body") or ""


async def upsert_subnorm(canonical_id: str, title: str, body: str,
                            parent_cid: str, kind: str) -> bool:
    """MERGE a :Norm node for the extracted sub-article + parent edge."""
    props = {
        "canonical_id":     canonical_id,
        "title":            title[:300],
        "kind":             "article" if kind == "art" else f"disposicion_{kind}",
        "body_md":          body,
        "body_chars":       len(body),
        "status":           "extracted_from_parent",
        "parent_canonical_id": parent_cid,
        "extracted_at":     datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "extractor":        "backfill_norm_from_local_body",
        "actor_organism":   "BOE",
    }
    try:
        await query_corpus(
            """
            MERGE (n:Norm {canonical_id: $cid})
            SET n += $props
            """,
            {"cid": canonical_id, "props": props},
        )
        # Edge to parent
        await query_corpus(
            """
            MATCH (p:Norm {canonical_id: $p})
            MATCH (c:Norm {canonical_id: $c})
            MERGE (p)-[:HAS_ARTICULO]->(c)
            """,
            {"p": parent_cid, "c": canonical_id},
        )
        return True
    except Exception as e:
        print(f"  ✗ upsert {canonical_id}: {type(e).__name__}: {e}",
              file=sys.stderr)
        return False


PARENT_LAWS = [
    "ES.LEY.35.2006",   # LIRPF
    "ES.LEY.37.1992",   # LIVA
    "ES.LEY.27.2014",   # LIS
    "ES.LEY.19.1991",   # Patrimonio
    "ES.LEY.20.2007",   # Estatuto Autónomo
    "ES.LEY.29.1987",   # ISD
    "ES.LEY.58.2003",   # LGT
]


async def amain() -> int:
    print(f"→ backfilling sub-articles from {len(PARENT_LAWS)} parent laws",
          file=sys.stderr)
    total_created = 0
    per_law: dict[str, int] = {}
    for parent in PARENT_LAWS:
        body = await get_parent_body(parent)
        if not body or len(body) < 5000:
            print(f"  - {parent}: parent body missing or too short "
                  f"({len(body)} chars), skipping", file=sys.stderr)
            per_law[parent] = 0
            continue

        created = 0
        # disp.trans + disp.adic + disp.final + disp.derog
        for kind in ("transitoria", "adicional", "final", "derogatoria"):
            for cid, title, excerpt in extract_disposiciones(parent, body, kind):
                if await upsert_subnorm(cid, title, excerpt,
                                            parent_cid=parent, kind=kind):
                    created += 1
        # bis/ter/quater articles
        for cid, title, excerpt in extract_bis_articles(parent, body):
            if await upsert_subnorm(cid, title, excerpt,
                                        parent_cid=parent, kind="art"):
                created += 1

        per_law[parent] = created
        total_created += created
        print(f"  ✓ {parent}: +{created} sub-norms", file=sys.stderr)

    print(f"\n✓ total: {total_created} new :Norm nodes", file=sys.stderr)

    # Stat: how many of the previously-stub citation anchors are now real?
    print("\n→ checking which V8 stubs are now backed by real bodies…",
          file=sys.stderr)
    rows = await query_corpus(
        """
        MATCH (n:Norm)
        WHERE n.status = 'stub_awaiting_body'
        RETURN count(n) AS stubs
        """
    )
    print(f"  remaining stubs: {rows[0]['stubs']}", file=sys.stderr)

    return 0


def main() -> int:
    return asyncio.run(amain())


if __name__ == "__main__":
    sys.exit(main())
