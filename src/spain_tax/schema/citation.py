"""Citation parsing — round-trips between human form and `canonical_id`.

Examples:
    "art. 27.2.b LIRPF"           → ES.LEY.35.2006.art.27.2.b
    "consulta V0123-24"           → ES.DGT.V0123.2024
    "STS 1234/2024 Sala 3ª"       → ES.STS.1234.2024.S3
    "RD 439/2007"                 → ES.RD.439.2007
    "DGT V1234-2023"              → ES.DGT.V1234.2023
    "TEAC 00/01234/2018"          → ES.TEAC.01234.2018
    "Directiva 2006/112/CE"       → EU.DIR.2006.112

The `parse_citation` function is the input to the cross-ref resolver in the
doc graph; `render_canonical_id` builds ids when an adapter has structured
fields. Both must agree — round-trip tests live in tests/unit/test_citation.py.
"""

from __future__ import annotations
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Optional


class CitationKind(StrEnum):
    INVOCATION = "invocation"      # "de conformidad con el art. X" — decisional
    REFERENCE = "reference"         # "el art. X establece que" — explanatory
    SEE_ALSO = "see_also"           # "v. también art. X" — tangential
    ANALOGY = "analogy"             # "por analogía con art. X"


@dataclass(frozen=True, slots=True)
class Citation:
    canonical_id: str
    kind: CitationKind
    strength: float                 # 0..1
    span_start: int                 # offset into source body
    span_end: int
    raw_text: str                   # the text as it appeared


# ────────────────────────────────────────────────────────────────────────
# Common ley shorthand → BOE-A id table.
# Extend as adapters discover more shorthand forms.
# ────────────────────────────────────────────────────────────────────────
LEY_SHORTHAND: dict[str, str] = {
    "LIRPF":   "ES.LEY.35.2006",
    "LIS":     "ES.LEY.27.2014",
    "LIVA":    "ES.LEY.37.1992",
    "LGT":     "ES.LEY.58.2003",
    "LISD":    "ES.LEY.29.1987",
    "LITPAJD": "ES.RDLEG.1.1993",
    "LIIEE":   "ES.LEY.38.1992",
    "LIP":     "ES.LEY.19.1991",
    "LIRNR":   "ES.RDLEG.5.2004",
    "LRHL":    "ES.RDLEG.2.2004",
    "TRLGSS":  "ES.RDLEG.8.2015",
    "LETA":    "ES.LEY.20.2007",
    "LSC":     "ES.RDLEG.1.2010",
    "PGC":     "ES.RD.1514.2007",
    "PGC_PYMES": "ES.RD.1515.2007",
    "RIRPF":   "ES.RD.439.2007",
    "RIS":     "ES.RD.634.2015",
    "RIVA":    "ES.RD.1624.1992",
    "RGAT":    "ES.RD.1065.2007",
    "RGRVA":   "ES.RD.520.2005",
    "RGR":     "ES.RD.939.2005",
    "RSAN":    "ES.RD.2063.2004",
}


# ────────────────────────────────────────────────────────────────────────
# Patterns. Each captures a citation form; the resolver tries them in order.
# ────────────────────────────────────────────────────────────────────────
_PATTERNS: list[tuple[str, re.Pattern]] = [
    # "art. 27.2.b LIRPF" / "artículo 30 LIS"
    ("ley_article", re.compile(
        r"art(?:\.|ículo|iculo)?\s*(?P<art>\d+)"
        r"(?:\.(?P<ap>\d+))?"
        r"(?:\.(?P<letra>[a-z]))?"
        r"\s+(?P<ley>LIRPF|LIS|LIVA|LGT|LISD|LITPAJD|LIIEE|LIP|LIRNR|LRHL|TRLGSS|LETA|LSC|PGC|RIRPF|RIS|RIVA|RGAT|RGRVA|RGR|RSAN)\b",
        re.IGNORECASE)),

    # ── ORDER MATTERS — more specific BEFORE more generic ───────────────
    # "RDLeg 1/2010" / "Real Decreto Legislativo 8/2015"
    ("rdleg_numbered", re.compile(
        r"\b(?:R\.?D\.?Leg\.?|real\s+decreto\s+legislativo)\s+(?P<num>\d+)/(?P<year>\d{4})", re.IGNORECASE)),

    # "RD-Ley 13/2010" / "RDL 13/2010" / "RD Ley 13/2010" — must precede
    # plain ley_numbered (which would otherwise match embedded "Ley 13/2010")
    ("rdl_numbered", re.compile(
        r"\b(?:RDL|RD[-\s]Ley|R\.?D\.?L\.?|real\s+decreto[-\s]ley)\s+(?P<num>\d+)/(?P<year>\d{4})", re.IGNORECASE)),

    # "Ley 35/2006" / "Ley orgánica 8/1980"
    ("ley_numbered", re.compile(
        r"(?<![-A-Za-z])ley\s+(?:org[áa]nica\s+)?(?P<num>\d+)/(?P<year>\d{4})", re.IGNORECASE)),

    # "RD 439/2007" / "Real Decreto 1065/2007" — match LAST
    ("rd_numbered", re.compile(
        r"\b(?:R\.?D\.?|real\s+decreto)\s+(?P<num>\d+)/(?P<year>\d{4})", re.IGNORECASE)),

    # "DGT V1234-23" or "consulta V1234-2023"
    ("dgt_consulta", re.compile(
        r"\b(?:DGT\s+)?V\s*(?P<num>\d{3,5})-(?P<year>\d{2,4})", re.IGNORECASE)),

    # "TEAC 00/01234/2018" / "TEAC 01234/2018"
    ("teac", re.compile(
        r"\bTEAC\s+(?:\d+/)?(?P<num>\d{3,6})/(?P<year>\d{4})", re.IGNORECASE)),

    # "STS 1234/2024" / "STS 1234/2024 Sala 3ª"
    ("sts", re.compile(
        r"\bSTS\s+(?P<num>\d{1,5})/(?P<year>\d{4})(?:\s*Sala\s*(?P<sala>\d))?", re.IGNORECASE)),

    # "Directiva 2006/112/CE"
    ("eu_directive", re.compile(
        r"\bdirectiva\s+(?P<year>\d{4})/(?P<num>\d{1,4})/(?:CE|UE)", re.IGNORECASE)),
]


def _norm_year(y: str) -> str:
    """'23' → '2023'; '2024' unchanged. Spanish citations often abbreviate."""
    if len(y) == 2:
        i = int(y)
        return f"20{y}" if i < 70 else f"19{y}"
    return y


def parse_citation(text: str, span_start: int = 0) -> Optional[Citation]:
    """Parse the first citation found in `text`. Returns None if none match.

    The doc-graph cross-ref resolver iterates over the body, calling this
    repeatedly to extract every citation.
    """
    for kind, pat in _PATTERNS:
        m = pat.search(text)
        if not m:
            continue
        cid = _build_canonical_id(kind, m.groupdict())
        if cid is None:
            continue
        return Citation(
            canonical_id=cid,
            kind=CitationKind.REFERENCE,    # default; LLM upgrades to INVOCATION
            strength=0.5,                    # default; LLM refines
            span_start=span_start + m.start(),
            span_end=span_start + m.end(),
            raw_text=m.group(0),
        )
    return None


def _build_canonical_id(kind: str, g: dict) -> Optional[str]:
    if kind == "ley_article":
        ley_id = LEY_SHORTHAND.get(g["ley"].upper())
        if not ley_id:
            return None
        cid = f"{ley_id}.art.{g['art']}"
        if g.get("ap"):
            cid += f".{g['ap']}"
        if g.get("letra"):
            cid += f".{g['letra']}"
        return cid
    if kind == "ley_numbered":
        return f"ES.LEY.{g['num']}.{g['year']}"
    if kind == "rd_numbered":
        return f"ES.RD.{g['num']}.{g['year']}"
    if kind == "rdl_numbered":
        return f"ES.RDL.{g['num']}.{g['year']}"
    if kind == "rdleg_numbered":
        return f"ES.RDLEG.{g['num']}.{g['year']}"
    if kind == "dgt_consulta":
        return f"ES.DGT.V{int(g['num']):04d}.{_norm_year(g['year'])}"
    if kind == "teac":
        return f"ES.TEAC.{int(g['num']):05d}.{g['year']}"
    if kind == "sts":
        sala = g.get("sala") or "3"
        return f"ES.STS.{int(g['num']):04d}.{g['year']}.S{sala}"
    if kind == "eu_directive":
        return f"EU.DIR.{g['year']}.{int(g['num'])}"
    return None


def render_canonical_id(**fields) -> str:
    """Inverse of parse_citation when adapters have structured fields.

    Each adapter calls this with whatever the upstream channel gave it.
    Examples:
        render_canonical_id(kind='ley', num=35, year=2006)
        render_canonical_id(kind='dgt_consulta', num=1234, year=2023)
        render_canonical_id(kind='ley', num=35, year=2006, art=27, ap=2)
    """
    k = fields["kind"]
    if k == "ley":
        cid = f"ES.LEY.{fields['num']}.{fields['year']}"
    elif k == "rd":
        cid = f"ES.RD.{fields['num']}.{fields['year']}"
    elif k == "rdl":
        cid = f"ES.RDL.{fields['num']}.{fields['year']}"
    elif k == "rdleg":
        cid = f"ES.RDLEG.{fields['num']}.{fields['year']}"
    elif k == "dgt_consulta":
        cid = f"ES.DGT.V{int(fields['num']):04d}.{fields['year']}"
    elif k == "teac":
        cid = f"ES.TEAC.{int(fields['num']):05d}.{fields['year']}"
    elif k == "sts":
        sala = fields.get("sala", 3)
        cid = f"ES.STS.{int(fields['num']):04d}.{fields['year']}.S{sala}"
    elif k == "stsj":
        cid = f"ES.STSJ.{fields['region']}.{int(fields['num']):04d}.{fields['year']}"
    elif k == "stc":
        cid = f"ES.STC.{int(fields['num']):04d}.{fields['year']}"
    elif k == "icac_consulta":
        cid = f"ES.ICAC.CONS.BOICAC.{fields['boicac']}.{fields['num']}"
    elif k == "informa":
        cid = f"ES.INFORMA.{fields['id']}"
    elif k == "manual":
        cid = f"ES.MAN.AEAT.{fields['name']}.{fields['year']}"
    elif k == "norma_foral":
        cid = f"PV.NF.{fields['territorio']}.{fields['num']}.{fields['year']}"
    elif k == "ley_foral_navarra":
        cid = f"NAV.LF.{fields['num']}.{fields['year']}"
    elif k == "eu_directive":
        cid = f"EU.DIR.{fields['year']}.{fields['num']}"
    elif k == "eu_regulation":
        cid = f"EU.REG.{fields['num']}.{fields['year']}"
    else:
        raise ValueError(f"unknown canonical_id kind: {k}")
    # article/apartado/letra suffixes
    if "art" in fields:
        cid += f".art.{fields['art']}"
        if "ap" in fields:
            cid += f".{fields['ap']}"
        if "letra" in fields:
            cid += f".{fields['letra']}"
    return cid
