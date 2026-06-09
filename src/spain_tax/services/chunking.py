"""Structure-aware, token-sized, contextual chunking for the embedding layer.

WHY this exists
---------------
A single 4096-d vector over a 16 KB block averages ~8 subtopics together, so
even a genuinely relevant query only partially aligns → cosine ~0.32-0.45.
Retrieval quality is dominated by chunk *focus*: one idea per vector.

This module produces the EMBEDDING unit (small, focused). The 16 KB block is
kept as the *parent* for context return (small-to-big retrieval): you rank on
precise sub-chunk vectors, then hand the LLM the whole parent block.

The strategy, in order of what moves the needle:

1. TOKEN-SIZED, not byte-sized. We size against the embedder's own tokenizer
   (Qwen3-Embedding-8B), targeting ~`target_tokens` (default 512 — the dense-
   retrieval sweet spot) with a small token overlap so a concept that straddles
   a boundary is embedded on both sides.

2. STRUCTURE-AWARE recursive splitting. We split on the STRONGEST natural
   boundary that exists before falling back to weaker ones:
       Artículo N  >  Capítulo/Título/Disposición  >  headings  >
       paragraphs  >  sentences  >  words
   Spanish tax law and AEAT manuals are heavily structured; cutting on
   "Artículo 30" keeps a rule intact instead of slicing it mid-clause.

3. CONTEXTUAL PREFIX (Anthropic "contextual retrieval"). Each chunk is embedded
   as "<doc title> › <section>: <text>" so its vector encodes WHAT it is about
   even when the body uses pronouns/back-references ("dicho apartado", "el
   mismo"). The STORED body stays clean; only the embedded text is prefixed.

4. BOILERPLATE strip. Page numbers, form-feeds and repeated whitespace are
   pure dilution; we drop them before sizing.

Query side: queries get an instruction prefix (see embeddings.embed_query) —
the asymmetric other half of the match. Together: focused-pair cosine ~0.80.
"""

from __future__ import annotations
import os
import re
from typing import Optional

_TOK = None


def _tokenizer():
    """Lazy-load the embedder's tokenizer (CPU, ~1s, cached). Token counts then
    mean what the model actually sees, not character bytes."""
    global _TOK
    if _TOK is None:
        from transformers import AutoTokenizer
        _TOK = AutoTokenizer.from_pretrained(
            os.environ.get("EMBED_MODEL", "Qwen/Qwen3-Embedding-8B")
        )
    return _TOK


def count_tokens(s: str) -> int:
    if not s:
        return 0
    return len(_tokenizer().encode(s, add_special_tokens=False))


def clean_text(text: str) -> str:
    """Strip the boilerplate that dilutes vectors without adding meaning."""
    if not text:
        return ""
    text = text.replace("\x0c", "\n")                       # form-feed → newline
    text = re.sub(r"[ \t]+", " ", text)
    # lone page-number / "página N" lines
    text = re.sub(r"\n\s*(?:p[áa]g(?:ina)?\.?\s*)?\d{1,4}\s*(?=\n)", "\n", text, flags=re.I)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


# Strongest → weakest structural boundaries for Spanish legal/tax prose.
# Lookahead separators keep the delimiter (the heading) with the following unit.
_SEPARATORS = [
    re.compile(r"(?=\n(?:Art[íi]culo|ARTÍCULO)\s+\d+)"),
    re.compile(r"(?=\n(?:CAP[ÍI]TULO|T[ÍI]TULO|LIBRO|SECCI[ÓO]N|SUBSECCI[ÓO]N|Disposici[óo]n)\b)"),
    re.compile(r"(?=\n#{1,6}\s)"),
    re.compile(r"\n\s*\n"),
    re.compile(r"(?<=[.;:])\s+(?=[A-ZÁÉÍÓÚ¿¡0-9])"),
    re.compile(r"\s+"),
]


def _split_keep(text: str, sep: re.Pattern) -> list[str]:
    return [p for p in sep.split(text) if p and p.strip()]


def _atomize(text: str, hard_max: int) -> list[str]:
    """Recursively break text into units each ≤ hard_max tokens, always using
    the strongest separator that actually subdivides this span."""
    if count_tokens(text) <= hard_max:
        return [text]
    for sep in _SEPARATORS:
        parts = _split_keep(text, sep)
        if len(parts) > 1:
            out: list[str] = []
            for p in parts:
                out.extend(_atomize(p, hard_max) if count_tokens(p) > hard_max else [p])
            return out
    # nothing split it (one giant token run) — hard slice on tokens
    tok = _tokenizer()
    ids = tok.encode(text, add_special_tokens=False)
    return [tok.decode(ids[i:i + hard_max]) for i in range(0, len(ids), hard_max)]


def split_structure_aware(
    text: str,
    target_tokens: int = 512,
    overlap_tokens: int = 64,
    hard_max_tokens: int = 700,
) -> list[str]:
    """Return focused chunks of ~`target_tokens`, split on natural structure,
    with `overlap_tokens` of carried context between neighbours."""
    text = clean_text(text)
    if not text:
        return []
    units = _atomize(text, hard_max_tokens)
    tok = _tokenizer()
    chunks: list[str] = []
    cur: list[str] = []
    cur_tok = 0
    for u in units:
        ut = count_tokens(u)
        if cur and cur_tok + ut > target_tokens:
            chunk = "\n".join(cur).strip()
            chunks.append(chunk)
            if overlap_tokens > 0:
                tail = tok.decode(tok.encode(chunk, add_special_tokens=False)[-overlap_tokens:])
                cur, cur_tok = [tail], count_tokens(tail)
            else:
                cur, cur_tok = [], 0
        cur.append(u)
        cur_tok += ut
    if cur:
        chunks.append("\n".join(cur).strip())
    return chunks


def contextual_prefix(chunk_text: str, doc_title: str = "", section: str = "") -> str:
    """Embed-time prefix that situates the chunk. Apply ONLY to the text sent to
    the embedder — never to the stored body."""
    crumbs = " › ".join(c for c in (doc_title.strip(), section.strip()) if c)
    return f"{crumbs}:\n{chunk_text}" if crumbs else chunk_text
