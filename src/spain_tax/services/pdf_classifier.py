"""Tax-PDF relevance classifier.

Two passes, in order:

  1. KEYWORD HEURISTIC (fast, deterministic, no LLM)
     - Filename + anchor text + parent page URL scanned for tax/contabilidad
       phrases. High-precision allow-list + a deny-list of clearly-non-tax
       (acta_consejo, convocatoria, concurso_personal, etc.).

  2. LOCAL LLM REFINEMENT (only on uncertain cases)
     - If the heuristic returns a borderline score (0.4..0.7), call the
       local Qwen via the existing llm_router config. The LLM gets the
       filename + anchor + parent URL + first 200 chars of any abstract
       text and answers SCOPE in [tax_pdf, related_pdf, skip].
     - Falls back to "include if borderline" when the LLM is unreachable
       (per `feedback_local_only` — never use a cloud LLM as fallback).

Output: a `Verdict` with score, decision (TAX / SKIP), method used, reason.
Pure function — caller persists the result.
"""

from __future__ import annotations
import os
import re
from dataclasses import dataclass
from typing import Optional


# ── Allow-list keywords (positive signal) ────────────────────────────
# Each (term, weight) — weights sum into a 0..1 score.
_ALLOW_KW: list[tuple[str, float]] = [
    # Impuestos
    ("irpf", 0.40),
    ("iva", 0.40),
    ("impuesto sobre sociedades", 0.40),
    (" is ", 0.20),                         # tighter pattern for IS
    ("impuestos especiales", 0.30),
    ("impuesto sobre el patrimonio", 0.30),
    ("itp", 0.25),
    ("ajd", 0.25),
    ("isd", 0.25),
    ("sucesiones", 0.25),
    ("donaciones", 0.20),
    ("renta de no residentes", 0.30),
    ("irnr", 0.25),
    # Cuerpos normativos
    ("ley general tributaria", 0.40),
    ("plan general de contabilidad", 0.40),
    ("pgc", 0.30),
    ("boicac", 0.40),
    # Procedimiento
    ("recargo de equivalencia", 0.35),
    ("criterio de caja", 0.35),
    ("estimación directa", 0.35),
    ("estimación objetiva", 0.35),
    ("módulos", 0.25),
    ("operaciones vinculadas", 0.30),
    # RETA / Seg.Social
    ("autónomo", 0.30),
    ("autónomos", 0.30),
    ("reta", 0.25),
    ("cotización", 0.25),
    ("tarifa plana", 0.30),
    ("trabajadores autónomos", 0.30),
    # Tipos de documento
    ("manual", 0.20),
    ("manual práctico", 0.40),
    ("folleto", 0.20),
    ("memoria", 0.20),
    ("consulta vinculante", 0.40),
    ("resolución", 0.15),
    ("instrucción", 0.15),
    ("circular", 0.15),
    # Modelos AEAT
    ("modelo 100", 0.30),
    ("modelo 130", 0.30),
    ("modelo 131", 0.30),
    ("modelo 200", 0.30),
    ("modelo 303", 0.30),
    ("modelo 390", 0.30),
    ("modelo 036", 0.25),
    ("modelo 037", 0.25),
    ("modelo 111", 0.25),
    ("modelo 190", 0.25),
    ("modelo 347", 0.25),
    ("modelo 349", 0.25),
    ("modelo 720", 0.30),
    # Aportaciones a planes / deducciones
    ("deducción", 0.20),
    ("planes de pensiones", 0.25),
    ("amortización", 0.20),
    # Infra
    ("hacienda", 0.20),
    ("tributos", 0.25),
    ("agencia tributaria", 0.30),
    ("AEAT", 0.30),
    ("DGT", 0.20),
    ("TEAC", 0.30),
    ("ICAC", 0.30),
    # CCAA / forales
    ("comunidad autónoma", 0.20),
    ("foral", 0.25),
    ("norma foral", 0.30),
    ("convenio económico", 0.25),
]

# ── Deny-list (negative signal — strong) ─────────────────────────────
# Any of these in the path/filename → forced SKIP regardless of score.
_DENY_PATTERNS: list[re.Pattern] = [
    re.compile(r"acta[_\-\s]+(consejo|junta|comision|reunion)", re.IGNORECASE),
    re.compile(r"convocatoria[_\-\s]+(empleo|oposicion|concurso|beca|subvencion)", re.IGNORECASE),
    re.compile(r"plantilla[_\-\s]+personal", re.IGNORECASE),
    re.compile(r"oferta[_\-\s]+empleo", re.IGNORECASE),
    re.compile(r"contratacion[_\-\s]+(menor|publica)", re.IGNORECASE),
    re.compile(r"licitacion", re.IGNORECASE),
    re.compile(r"perfil[_\-\s]+contratante", re.IGNORECASE),
    re.compile(r"organigrama", re.IGNORECASE),
    re.compile(r"calendario[_\-\s]+(festivos|laborable)", re.IGNORECASE),
    re.compile(r"firma[_\-\s]+digital", re.IGNORECASE),
    re.compile(r"cookies?[_\-\s]+pol[ií]tica", re.IGNORECASE),
    re.compile(r"prensa[_\-\s]+nota", re.IGNORECASE),
    re.compile(r"\b(curriculum|cv)\b", re.IGNORECASE),
    re.compile(r"premios[_\-\s]+concurso", re.IGNORECASE),
]

# Scoring thresholds
_SCORE_TAX = 0.70             # ≥ this → confidently TAX
_SCORE_BORDERLINE = 0.40      # ≥ this and < TAX → uncertain (route to LLM)
# else → SKIP


@dataclass(slots=True)
class Verdict:
    decision: str                # 'TAX' | 'SKIP'
    score: float                 # 0..1
    method: str                  # 'keyword' | 'llm' | 'denylist'
    reason: str
    matched_terms: list[str]


def classify_keyword(filename: str, anchor_text: str, parent_url: str) -> Verdict:
    """Pass-1 deterministic classifier."""
    haystack = " ".join([
        (filename or "").replace("_", " ").replace("-", " "),
        (anchor_text or ""),
        (parent_url or ""),
    ]).lower()

    # Deny first — strongest signal
    for pat in _DENY_PATTERNS:
        if pat.search(haystack):
            return Verdict(
                decision="SKIP",
                score=0.0,
                method="denylist",
                reason=f"matched deny pattern: {pat.pattern[:40]}",
                matched_terms=[],
            )

    # Score from allow-list
    score = 0.0
    matched: list[str] = []
    for term, weight in _ALLOW_KW:
        if term in haystack:
            score += weight
            matched.append(term)
    score = min(1.0, score)

    if score >= _SCORE_TAX:
        return Verdict("TAX", round(score, 3), "keyword",
                       f"strong tax signals ({len(matched)} terms)", matched[:5])
    if score >= _SCORE_BORDERLINE:
        return Verdict("TAX", round(score, 3), "keyword",
                       f"borderline-but-includes ({len(matched)} terms)", matched[:5])
    return Verdict("SKIP", round(score, 3), "keyword",
                   "no tax signals", matched[:5])


async def classify_with_llm_refinement(
    filename: str,
    anchor_text: str,
    parent_url: str,
    abstract: str = "",
) -> Verdict:
    """Pass-2: keyword first, then call local Qwen ONLY on borderline cases.

    Per ``feedback_local_only``: never fall back to a cloud LLM. If local
    Qwen is unreachable, default to including the borderline doc — better
    a false positive in download (we'll dedupe via sha256 in GCS) than a
    false negative (a missed manual we'll never know to look for).
    """
    v = classify_keyword(filename, anchor_text, parent_url)
    # Only LLM-refine the borderline band; clear cases pass through.
    if v.decision == "SKIP" and v.score < _SCORE_BORDERLINE:
        return v
    if v.decision == "TAX" and v.score >= _SCORE_TAX:
        return v

    # Borderline — try the local Qwen
    if not os.environ.get("SYNTH_BASE_URL"):
        return Verdict(
            v.decision, v.score, "keyword",
            f"{v.reason}; local LLM not configured, defaulting to keyword",
            v.matched_terms,
        )

    try:
        from spain_tax.services.llm_router import classify_pdf_relevance
        llm_verdict = await classify_pdf_relevance(filename, anchor_text, parent_url, abstract)
        if llm_verdict and llm_verdict in {"tax_pdf", "related_pdf"}:
            return Verdict(
                "TAX", max(v.score, 0.75), "llm",
                f"keyword score {v.score:.2f} + LLM verdict {llm_verdict}",
                v.matched_terms,
            )
        if llm_verdict == "skip":
            return Verdict(
                "SKIP", min(v.score, 0.30), "llm",
                f"keyword score {v.score:.2f} but LLM said skip",
                v.matched_terms,
            )
    except Exception as e:
        # Local LLM unreachable — keep the keyword verdict as-is, mark method
        return Verdict(
            v.decision, v.score, "keyword",
            f"{v.reason}; LLM call raised {type(e).__name__}",
            v.matched_terms,
        )

    return v


def looks_like_pdf_url(url: str) -> bool:
    """Quick filter — does this URL look like it might lead to a PDF?"""
    u = url.lower().split("?", 1)[0].split("#", 1)[0]
    return (u.endswith(".pdf")
            or "/pdf/" in u
            or "/manuales/" in u
            or "/folletos/" in u
            or "/memorias/" in u
            or "/publicaciones/" in u)


def looks_like_hub_url(url: str) -> bool:
    """Does this URL look like a hub / index page worth recursing into?"""
    u = url.lower()
    if u.endswith((".pdf", ".doc", ".docx", ".xls", ".xlsx", ".zip", ".jpg", ".png")):
        return False
    return ("/manuales" in u or "/folletos" in u or "/memoria" in u
            or "/publicaciones" in u or "/ayuda" in u or "/normativa" in u
            or "/consultas" in u or "/resoluciones" in u or "/normaforal" in u)
