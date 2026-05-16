"""Article splitter — promote per-Apartado :Norm sub-nodes from a Norm body.

BOE consolidated bodies have a deterministic structure:

    [Bloque 12: #a7]
    Artículo 7. Rentas exentas.
    Estarán exentas las siguientes rentas:
    a) Las prestaciones …
    b) Las ayudas …
    c) …

    [Bloque 13: #a8]
    Artículo 8. Contribuyentes.
    1. Son contribuyentes …
    2. …

This splitter walks those markers and emits:

  - one :Articulo sub-node per article (`ES.LEY.35.2006.art.7`)
  - one :Apartado sub-node per numbered item (`ES.LEY.35.2006.art.30.5`)
  - letras (`a)`, `b)`) become offsets in the apartado body, not separate nodes
    (per the locked schema decision — only article + apartado are nodes)

Returns a list of dicts ready for MERGE into FalkorDB. Pure function;
caller persists the result.
"""

from __future__ import annotations
import re
from dataclasses import dataclass, field
from typing import Optional


# ── Markers ────────────────────────────────────────────────────────────
# `[Bloque NN: #aN]` — BOE block delimiter; each article gets one.
_BLOQUE_RX = re.compile(r"\[Bloque\s+\d+:\s*#a(\d+(?:bis|ter|quater)?)\s*\]", re.IGNORECASE)

# `Artículo N[.]  Title.` — article header (Title is optional)
_ARTICULO_HEADER_RX = re.compile(
    r"^Art[íi]culo\s+(\d+(?:\s*bis|\s*ter|\s*quater)?)\s*\.?\s*(.*)$",
    re.MULTILINE | re.IGNORECASE,
)

# `1.` `2.` `12.` at line start — apartado number
_APARTADO_RX = re.compile(r"^(\d{1,2})\.\s+(.+)", re.MULTILINE)

# Disposiciones (adicional/transitoria/final/derogatoria) — different grammar
_DISP_RX = re.compile(
    r"^Disposici[óo]n\s+(adicional|transitoria|final|derogatoria)\s+(\w+)",
    re.MULTILINE | re.IGNORECASE,
)


@dataclass
class ApartadoChunk:
    canonical_id: str           # e.g. ES.LEY.35.2006.art.30.5
    parent_articulo_id: str     # ES.LEY.35.2006.art.30
    apartado_num: int
    body_md: str
    body_chars: int = 0

    def __post_init__(self):
        self.body_chars = len(self.body_md)


@dataclass
class ArticuloChunk:
    canonical_id: str           # e.g. ES.LEY.35.2006.art.30
    parent_norm_id: str         # ES.LEY.35.2006
    articulo_num: str           # "30" or "30bis"
    title: str
    body_md: str
    body_chars: int = 0
    apartados: list[ApartadoChunk] = field(default_factory=list)

    def __post_init__(self):
        self.body_chars = len(self.body_md)


def split_norm_body(parent_canonical_id: str, body_md: str) -> list[ArticuloChunk]:
    """Split a consolidated BOE Norm body into article + apartado chunks.

    Returns a flat list of ArticuloChunk; each chunk carries its apartados
    in `chunk.apartados`. Caller decides how to persist them.
    """
    if not body_md:
        return []

    chunks: list[ArticuloChunk] = []

    # Split on [Bloque N: #aXX] markers — each block is one article.
    block_split = list(_BLOQUE_RX.finditer(body_md))
    if not block_split:
        # Fallback: no block markers — try direct article-header split.
        return _split_by_articulo_header(parent_canonical_id, body_md)

    for i, m in enumerate(block_split):
        block_anchor = m.group(1)              # "7", "30bis", etc.
        start = m.end()
        end = block_split[i + 1].start() if i + 1 < len(block_split) else len(body_md)
        block_body = body_md[start:end].strip()
        if not block_body:
            continue

        # Some blocks are not articles (e.g. preambulo, dispos. adicionales).
        # Heuristic: anchor starting with "a<digit>" → article;
        # other anchors (preambulo, da1, dt1, df1, dd1) → skip article-shape
        # parsing but still create a node with the right canonical_id grammar.
        articulo_num = _normalise_articulo_num(block_anchor)
        if articulo_num is None:
            continue

        # Try to find the explicit "Artículo N. Title." line within the block
        title = ""
        body_after_header = block_body
        hm = _ARTICULO_HEADER_RX.search(block_body)
        if hm:
            # Use the article number from the header if it agrees, else trust the anchor
            header_num_normalised = _normalise_articulo_num(hm.group(1).replace(" ", ""))
            if header_num_normalised:
                articulo_num = header_num_normalised
            title = (hm.group(2) or "").strip().rstrip(".")
            body_after_header = block_body[hm.end():].strip()

        articulo_id = f"{parent_canonical_id}.art.{articulo_num}"
        apartados = _split_apartados(articulo_id, body_after_header)

        chunks.append(ArticuloChunk(
            canonical_id=articulo_id,
            parent_norm_id=parent_canonical_id,
            articulo_num=articulo_num,
            title=title[:300],
            body_md=body_after_header,
            apartados=apartados,
        ))

    return chunks


def _split_apartados(parent_articulo_id: str, body: str) -> list[ApartadoChunk]:
    """Split an article body on `1.` `2.` `3.` apartado markers."""
    if not body:
        return []
    matches = list(_APARTADO_RX.finditer(body))
    if not matches:
        # No numbered apartados — single implicit apartado covers the whole body
        return [ApartadoChunk(
            canonical_id=f"{parent_articulo_id}.1",
            parent_articulo_id=parent_articulo_id,
            apartado_num=1,
            body_md=body.strip(),
        )]

    apartados: list[ApartadoChunk] = []
    for i, m in enumerate(matches):
        try:
            num = int(m.group(1))
        except ValueError:
            continue
        # Skip false positives — apartados typically run 1..30 max
        if num < 1 or num > 50:
            continue
        start = m.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        chunk_body = body[start:end].strip()
        # Strip the leading "N. " from the apartado body
        chunk_body = re.sub(r"^\d{1,2}\.\s+", "", chunk_body, count=1)
        apartados.append(ApartadoChunk(
            canonical_id=f"{parent_articulo_id}.{num}",
            parent_articulo_id=parent_articulo_id,
            apartado_num=num,
            body_md=chunk_body,
        ))

    # If we ended up with nothing valid, fall back to single implicit apartado
    if not apartados:
        return [ApartadoChunk(
            canonical_id=f"{parent_articulo_id}.1",
            parent_articulo_id=parent_articulo_id,
            apartado_num=1,
            body_md=body.strip(),
        )]
    return apartados


def _split_by_articulo_header(parent_canonical_id: str, body: str) -> list[ArticuloChunk]:
    """Fallback when there are no [Bloque] markers — split on article headers alone."""
    matches = list(_ARTICULO_HEADER_RX.finditer(body))
    if not matches:
        return []
    chunks: list[ArticuloChunk] = []
    for i, m in enumerate(matches):
        articulo_num = _normalise_articulo_num(m.group(1).replace(" ", ""))
        if articulo_num is None:
            continue
        title = (m.group(2) or "").strip().rstrip(".")
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        body_text = body[start:end].strip()
        articulo_id = f"{parent_canonical_id}.art.{articulo_num}"
        apartados = _split_apartados(articulo_id, body_text)
        chunks.append(ArticuloChunk(
            canonical_id=articulo_id,
            parent_norm_id=parent_canonical_id,
            articulo_num=articulo_num,
            title=title[:300],
            body_md=body_text,
            apartados=apartados,
        ))
    return chunks


def _normalise_articulo_num(s: str) -> Optional[str]:
    """Normalise an article anchor to canonical form.

    "7"      → "7"
    "30bis"  → "30bis"
    "1ter"   → "1ter"
    Anchors that don't start with a digit (preambulo, da1, dt1, df1) → None.
    """
    s = (s or "").strip().lower()
    m = re.match(r"^(\d+)(bis|ter|quater)?$", s)
    if not m:
        return None
    n = m.group(1)
    suffix = m.group(2) or ""
    return f"{n}{suffix}"
