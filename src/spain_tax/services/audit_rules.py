"""Pre-audit rule library — deterministic, KB-grounded, no LLM.

One pure function per Spanish tax obligation. Each takes (facts, taxpayer,
period, declared) and returns an AuditFinding dict. No I/O, no LLM, no
cloud calls — easy to unit-test and re-run identically.

The graph topology in ``graphs/optimise_graph.py`` decides which rules
fire for which (period, taxpayer profile). The rules themselves know
only the rule, not the orchestration.

Citations: every Finding carries a list of :Norm.canonical_id strings.
The graph layer adds the :Form linkage from the corpus's `form_code` →
canonical mapping (see ``OBLIGATION_TO_FORM`` below).

Severity vocabulary (single source of truth):
  - 'ok'           — declared matches computed within tolerance
  - 'warning'      — declared > computed (overpaid; recoverable)
  - 'deficit'      — declared < computed (underpaid; AEAT risk)
  - 'missing'      — obligation due but no declaration found
  - 'contradiction'— two facts contradict each other (CONTRADICTS edge)
  - 'inapplicable' — obligation doesn't apply to this taxpayer this period
  - 'opportunity'  — applicable :Lever the taxpayer didn't claim
"""

from __future__ import annotations
from dataclasses import dataclass, field
from datetime import date
from typing import Optional, TypedDict


# ── Tolerance thresholds (€) per modelo. AEAT publishes some of these,
# others are pragmatic defaults; can be overridden later via :Form.threshold.
_THRESHOLDS_EUR: dict[str, float] = {
    "303": 1.0,        # IVA quarterly
    "390": 1.0,        # IVA annual
    "130": 1.0,        # IRPF pago fraccionado dir
    "131": 1.0,        # IRPF pago fraccionado mod
    "100": 1.0,        # IRPF annual
    "111": 1.0,        # retenciones
    "347": 0.0,        # informativa — exact threshold matters
    "036": 0.0,        # censo
    "720": 0.0,        # bienes extranjero
    "RETA": 1.0,       # cotización RETA
}


# ── Obligation → :Form.form_code lookup (used by graph layer for citations) ──
OBLIGATION_TO_FORM: dict[str, str] = {
    "alta_036":           "036",
    "iva_quarterly":      "303",
    "iva_annual":         "390",
    "irpf_quarterly_dir": "130",
    "irpf_quarterly_mod": "131",
    "irpf_annual":        "100",
    "retenciones_111":    "111",
    "op_terceros_347":    "347",
    "intracom_349":       "349",
    "bienes_extranjero":  "720",
    "criptos_extranjero": "721",
    "reta_cotizacion":    "RETA",
    "op_vinculadas_232":  "232",
    "libros_registro":    "LIBROS",
    "sii_aplicabilidad":  "SII",
}


# ── Anchor :Norm canonical_ids per obligation (citation seed) ──────────────
# These are the foundational laws — the rule fires citations for the
# specific article PLUS its reglamento + the orden ministerial that issued
# the modelo. The graph layer enriches these with the actual canonical_ids
# present in the corpus via [:USES_FORM] and [:GOVERNED_BY] traversal.
_ANCHOR_NORMS: dict[str, list[str]] = {
    "alta_036":           ["ES.LEY.58.2003.art.29",                     # LGT obligaciones formales
                            "ES.RD.1065.2007.art.9"],                   # RGAT alta censal
    "iva_quarterly":      ["ES.LEY.37.1992.art.164",                    # LIVA — declaraciones
                            "ES.RD.1624.1992.art.71"],                  # RIVA — periodicidad
    "iva_annual":         ["ES.LEY.37.1992.art.164",
                            "ES.OM.HFP.modelo.390"],
    "irpf_quarterly_dir": ["ES.LEY.35.2006.art.99",                     # LIRPF — pagos fraccionados
                            "ES.RD.439.2007.art.109"],                  # RIRPF — modelo 130
    "irpf_quarterly_mod": ["ES.LEY.35.2006.art.99",
                            "ES.RD.439.2007.art.110"],                  # RIRPF — modelo 131
    "irpf_annual":        ["ES.LEY.35.2006.art.96",                     # LIRPF — declaración
                            "ES.LEY.35.2006.art.97"],                   # LIRPF — autoliquidación
    "retenciones_111":    ["ES.LEY.35.2006.art.99",
                            "ES.RD.439.2007.art.74"],                   # RIRPF — retenciones
    "op_terceros_347":    ["ES.RD.1065.2007.art.31",                    # RGAT — declaración informativa
                            "ES.OM.EHA.3012.2008"],                     # Orden 347
    "intracom_349":       ["ES.LEY.37.1992.art.164.5",
                            "ES.OM.EHA.modelo.349"],
    "bienes_extranjero":  ["ES.LEY.7.2012.art.1",                       # Ley 7/2012 — antifraude
                            "ES.RD.1065.2007.art.42bis"],               # RGAT — declaración informativa 720
    "criptos_extranjero": ["ES.LEY.11.2021.art.13",                     # Ley 11/2021 — antifraude
                            "ES.RD.249.2023"],                          # RD 249/2023 — declaración informativa 721
    "reta_cotizacion":    ["ES.LGSS.art.305",                           # LGSS — autónomos
                            "ES.RD-Ley.13.2022"],                       # RD-Ley 13/2022 — ingresos reales
    "op_vinculadas_232":  ["ES.LEY.27.2014.art.18",                     # LIS — operaciones vinculadas
                            "ES.RD.634.2015.art.13"],                   # RIS — documentación
    "libros_registro":    ["ES.RD.439.2007.art.68",                     # RIRPF — libros registro
                            "ES.RD.1624.1992.art.62"],                  # RIVA — libros IVA
    "sii_aplicabilidad":  ["ES.RD.596.2016",                            # RD 596/2016 — SII
                            "ES.LEY.37.1992.art.164.2"],                # LIVA — SII obligatorio
}


# ── Helper: standard severity rule ─────────────────────────────────────
def _severity(declared: Optional[float], computed: float, threshold: float) -> str:
    if declared is None:
        return "missing"
    delta = declared - computed
    if abs(delta) <= threshold:
        return "ok"
    if delta > 0:
        return "warning"      # over-declared = overpaid
    return "deficit"          # under-declared = AEAT risk


# ── Finding shape (mirrors state.AuditFinding TypedDict) ──────────────
class FindingTrustViolation(ValueError):
    """Raised when a Finding is constructed without citations OR with an
    obligation kind the rule library doesn't know about. Surfaces the lie
    at the source rather than letting a citation-less verdict propagate."""


def _finding(
    *,
    obligation: str,
    label: str,
    severity: str,
    declared: Optional[float],
    expected: float,
    period_year: int,
    period_quarter: Optional[int],
    deadline_iso: str,
    raw_evidence: list[str],
    extra_citations: Optional[list[str]] = None,
    note: str = "",
) -> dict:
    # Trust contract enforced HERE — not at consolidation. If a check
    # function tries to emit a finding for an unknown obligation, or if
    # the obligation has no anchor norms in the corpus, raise rather
    # than silently shipping an unattributed verdict.
    anchor = _ANCHOR_NORMS.get(obligation)
    if anchor is None:
        raise FindingTrustViolation(
            f"unknown obligation '{obligation}' — add an entry in _ANCHOR_NORMS"
        )
    citations = list(anchor)
    if extra_citations:
        citations.extend(extra_citations)
    if not citations:
        raise FindingTrustViolation(
            f"obligation '{obligation}' produced 0 citations — empty _ANCHOR_NORMS entry"
        )
    if obligation not in OBLIGATION_TO_FORM:
        raise FindingTrustViolation(
            f"obligation '{obligation}' has no entry in OBLIGATION_TO_FORM"
        )
    return {
        "obligation_id":    f"{obligation}_{period_year}"
                              + (f"_q{period_quarter}" if period_quarter else ""),
        "obligation_kind":  obligation,
        "obligation_label": label,
        "severity":         severity,
        "detected_value":   float(declared or 0.0),
        "expected_value":   float(expected),
        "delta_eur":        float((declared or 0.0) - expected),
        "form_code":        OBLIGATION_TO_FORM[obligation],
        "deadline":         deadline_iso,
        "period_year":      period_year,
        "period_quarter":   period_quarter,
        "citations":        citations,
        "raw_evidence":     raw_evidence,
        "note":             note,
        "explanation":      "",     # filled by render_report only
    }


# ────────────────────────────────────────────────────────────────────────
# RULES — one function per obligation
# ────────────────────────────────────────────────────────────────────────
def check_alta_036(*, taxpayer, period_year: int) -> dict:
    """Verify Modelo 036/037 alta exists. Pre-condition for everything else."""
    has_alta = bool(getattr(taxpayer, "nif", None)) and bool(
        getattr(taxpayer, "regimen_irpf", None) or getattr(taxpayer, "regimen_iva", None))
    severity = "ok" if has_alta else "missing"
    return _finding(
        obligation="alta_036",
        label=f"Censo / alta AEAT (Modelo 036) — {period_year}",
        severity=severity,
        declared=1.0 if has_alta else None,
        expected=1.0,
        period_year=period_year,
        period_quarter=None,
        deadline_iso=f"{period_year}-01-31",
        raw_evidence=[getattr(taxpayer, "taxpayer_id", "") or ""],
        note=("alta detected via Taxpayer.regimen + nif" if has_alta
              else "no Taxpayer node or régimen — assume no alta filed"),
    )


def check_iva_quarterly(*, facts, taxpayer, period_year: int, period_quarter: int,
                         declared_303: Optional[float] = None) -> dict:
    """Modelo 303 — IVA repercutido − soportado, restricted by régimen."""
    rep = sum(float(f.iva_amount_eur or 0)
              for f in facts
              if getattr(f, "kind", "") == "Ingreso"
              and getattr(f, "period_quarter", None) in (None, 0, period_quarter))
    sop = sum(float(f.iva_amount_eur or 0) * float(f.iva_recoverable_pct or 1.0)
              for f in facts
              if getattr(f, "kind", "") == "Gasto"
              and getattr(f, "period_quarter", None) in (None, 0, period_quarter))
    expected = round(rep - sop, 2)
    sev = _severity(declared_303, expected, _THRESHOLDS_EUR["303"])
    deadline_day = {1: "04-20", 2: "07-20", 3: "10-20", 4: f"{period_year+1}-01-30"}[period_quarter]
    deadline = (f"{period_year}-{deadline_day}" if period_quarter < 4
                else deadline_day)
    return _finding(
        obligation="iva_quarterly",
        label=f"IVA Modelo 303 — {period_year} Q{period_quarter}",
        severity=sev,
        declared=declared_303,
        expected=expected,
        period_year=period_year,
        period_quarter=period_quarter,
        deadline_iso=deadline,
        raw_evidence=[f.fact_id for f in facts
                       if getattr(f, "iva_amount_eur", 0)
                       and getattr(f, "period_quarter", None) in (None, 0, period_quarter)],
        note=f"rep={rep:.2f} sop={sop:.2f} (régimen={getattr(taxpayer, 'regimen_iva', '?')})",
    )


def check_iva_annual(*, quarterly_findings: list[dict], period_year: int,
                      declared_390: Optional[float] = None) -> dict:
    """Modelo 390 — annual IVA recap. Sums the 4 quarterly expected values
    (we don't recompute: 390 = Σ Q1..Q4 in non-prorrata case)."""
    qs = [f for f in quarterly_findings
          if f.get("obligation_kind") == "iva_quarterly"
          and f.get("period_year") == period_year]
    expected = round(sum(f["expected_value"] for f in qs), 2)
    sev = _severity(declared_390, expected, _THRESHOLDS_EUR["390"])
    return _finding(
        obligation="iva_annual",
        label=f"IVA Modelo 390 — {period_year}",
        severity=sev,
        declared=declared_390,
        expected=expected,
        period_year=period_year,
        period_quarter=None,
        deadline_iso=f"{period_year+1}-01-30",
        raw_evidence=[q["obligation_id"] for q in qs],
        note=f"sum of {len(qs)} quarterly findings",
    )


def check_irpf_quarterly(*, facts, taxpayer, period_year: int, period_quarter: int,
                          declared_130: Optional[float] = None) -> dict:
    """Modelo 130 (estim. directa) or 131 (estim. objetiva).

    Simplified: 20% of (ingresos − gastos) for the quarter, less retentions
    already withheld. Real calc has loss carry-forward + minimum quotas; v1
    uses the simplified base for the audit-comparison rule, with a note.
    """
    regimen = (getattr(taxpayer, "regimen_irpf", "") or "").lower()
    is_modulos = ("objetiva" in regimen or "modulos" in regimen
                  or "estim_objetiva" in regimen)
    obligation = "irpf_quarterly_mod" if is_modulos else "irpf_quarterly_dir"

    if is_modulos:
        # Módulos: pago fraccionado fixed by tabla, not by results. v1 just
        # records the obligation as needing manual review — emits 'inapplicable'
        # for the auto-rule but still produces a finding so the report shows it.
        return _finding(
            obligation=obligation,
            label=f"IRPF Modelo 131 — {period_year} Q{period_quarter}",
            severity="inapplicable",
            declared=declared_130,
            expected=0.0,
            period_year=period_year,
            period_quarter=period_quarter,
            deadline_iso=f"{period_year}-{['04-20','07-20','10-20','01-30'][period_quarter-1]}"
                          if period_quarter < 4 else f"{period_year+1}-01-30",
            raw_evidence=[],
            note="módulos: requires :Form.casillas + tabla módulos lookup (v1.1)",
        )

    ingresos = sum(float(f.amount_eur or 0)
                    for f in facts
                    if getattr(f, "kind", "") == "Ingreso"
                    and getattr(f, "period_quarter", None) in (None, 0, period_quarter))
    gastos   = sum(float(f.amount_eur or 0)
                    for f in facts
                    if getattr(f, "kind", "") == "Gasto"
                    and getattr(f, "period_quarter", None) in (None, 0, period_quarter))
    retenciones = sum(float(f.irpf_retention_eur or 0)
                       for f in facts
                       if getattr(f, "period_quarter", None) in (None, 0, period_quarter))
    rendimiento_neto = max(ingresos - gastos, 0.0)
    expected = round(max(0.20 * rendimiento_neto - retenciones, 0.0), 2)
    sev = _severity(declared_130, expected, _THRESHOLDS_EUR["130"])
    deadline_day = {1: "04-20", 2: "07-20", 3: "10-20", 4: f"{period_year+1}-01-30"}[period_quarter]
    deadline = (f"{period_year}-{deadline_day}" if period_quarter < 4
                else deadline_day)
    return _finding(
        obligation=obligation,
        label=f"IRPF Modelo 130 — {period_year} Q{period_quarter}",
        severity=sev,
        declared=declared_130,
        expected=expected,
        period_year=period_year,
        period_quarter=period_quarter,
        deadline_iso=deadline,
        raw_evidence=[f.fact_id for f in facts
                       if getattr(f, "period_quarter", None) in (None, 0, period_quarter)],
        note=f"ingresos={ingresos:.2f} gastos={gastos:.2f} ret={retenciones:.2f}",
    )


def check_irpf_annual(*, period_state, quarterly_findings: list[dict],
                       period_year: int, declared_100: Optional[float] = None) -> dict:
    """Modelo 100 — IRPF annual quota. Uses :PeriodState.irpf_quota_estimate
    (computed from Tarifa lookup) less sum of pagos fraccionados Q1..Q4."""
    pagos_fraccionados = sum(
        f.get("expected_value", 0.0) for f in quarterly_findings
        if f.get("obligation_kind") in ("irpf_quarterly_dir", "irpf_quarterly_mod")
        and f.get("period_year") == period_year
    )
    quota_anual = float(getattr(period_state, "irpf_quota_estimate_eur", 0.0) or 0.0)
    expected = round(quota_anual - pagos_fraccionados, 2)
    sev = _severity(declared_100, expected, _THRESHOLDS_EUR["100"])
    return _finding(
        obligation="irpf_annual",
        label=f"IRPF Modelo 100 — {period_year}",
        severity=sev,
        declared=declared_100,
        expected=expected,
        period_year=period_year,
        period_quarter=None,
        deadline_iso=f"{period_year+1}-06-30",
        raw_evidence=[q["obligation_id"] for q in quarterly_findings
                       if q.get("period_year") == period_year],
        note=f"quota_anual={quota_anual:.2f} pagos_fracc={pagos_fraccionados:.2f}",
    )


def check_retenciones_111(*, facts, period_year: int,
                           declared_111: Optional[float] = None) -> dict:
    """Modelo 111 — retenciones a profesionales y trabajadores."""
    total_retained = sum(float(f.irpf_retention_eur or 0) for f in facts)
    if total_retained == 0:
        return _finding(
            obligation="retenciones_111",
            label=f"Modelo 111 retenciones — {period_year}",
            severity="inapplicable",
            declared=declared_111,
            expected=0.0,
            period_year=period_year,
            period_quarter=None,
            deadline_iso=f"{period_year+1}-01-20",
            raw_evidence=[],
            note="no IRPF retentions in facts; obligation does not apply",
        )
    expected = round(total_retained, 2)
    sev = _severity(declared_111, expected, _THRESHOLDS_EUR["111"])
    return _finding(
        obligation="retenciones_111",
        label=f"Modelo 111 retenciones — {period_year}",
        severity=sev,
        declared=declared_111,
        expected=expected,
        period_year=period_year,
        period_quarter=None,
        deadline_iso=f"{period_year+1}-01-20",
        raw_evidence=[f.fact_id for f in facts if getattr(f, "irpf_retention_eur", 0)],
    )


def check_m347(*, facts, period_year: int) -> dict:
    """Modelo 347 — operaciones con terceros > €3,005.06.

    Aggregates by counterparty. v1 doesn't have counterparty NIF on facts
    yet, so this is a coarse total; v1.1 will group by counterparty_nif.
    """
    THRESHOLD_EUR = 3005.06
    by_counterparty_total = sum(float(f.amount_eur or 0) for f in facts
                                  if getattr(f, "kind", "") in ("Ingreso", "Gasto"))
    if by_counterparty_total < THRESHOLD_EUR:
        return _finding(
            obligation="op_terceros_347",
            label=f"Modelo 347 operaciones con terceros — {period_year}",
            severity="inapplicable",
            declared=None,
            expected=0.0,
            period_year=period_year,
            period_quarter=None,
            deadline_iso=f"{period_year+1}-02-28",
            raw_evidence=[],
            note=f"total {by_counterparty_total:.2f} < threshold {THRESHOLD_EUR}",
        )
    return _finding(
        obligation="op_terceros_347",
        label=f"Modelo 347 operaciones con terceros — {period_year}",
        severity="warning",
        declared=None,
        expected=by_counterparty_total,
        period_year=period_year,
        period_quarter=None,
        deadline_iso=f"{period_year+1}-02-28",
        raw_evidence=[f.fact_id for f in facts if getattr(f, "amount_eur", 0)],
        note="declaration likely required; v1 lacks counterparty grouping",
    )


def check_reta(*, period_state, period_year: int,
                declared_reta: Optional[float] = None) -> dict:
    """RETA cuota — RD-Ley 13/2022 ingresos reales tramo lookup.

    Compares paid (declared_reta) vs computed (period_state.reta_cuota_eur).
    """
    expected = float(getattr(period_state, "reta_cuota_eur", 0.0) or 0.0)
    if expected == 0.0:
        return _finding(
            obligation="reta_cotizacion",
            label=f"RETA cotización — {period_year}",
            severity="inapplicable",
            declared=declared_reta,
            expected=0.0,
            period_year=period_year,
            period_quarter=None,
            deadline_iso=f"{period_year+1}-01-31",
            raw_evidence=[],
            note="no PeriodState.reta_cuota_eur computed",
        )
    sev = _severity(declared_reta, expected, _THRESHOLDS_EUR["RETA"])
    return _finding(
        obligation="reta_cotizacion",
        label=f"RETA cotización — {period_year}",
        severity=sev,
        declared=declared_reta,
        expected=expected,
        period_year=period_year,
        period_quarter=None,
        deadline_iso=f"{period_year+1}-01-31",
        raw_evidence=[],
        note="from RD-Ley 13/2022 tramo table",
    )


def check_bienes_extranjero_720(*, facts, period_year: int) -> dict:
    """Modelo 720 — bienes en el extranjero > €50K por categoría.

    v1: flags any inmueble or cuenta with a 'pais' field other than ES; full
    threshold logic per category in v1.1.
    """
    foreign = [f for f in facts
               if getattr(f, "pais", "ES") not in ("ES", "", None)]
    if not foreign:
        return _finding(
            obligation="bienes_extranjero",
            label=f"Modelo 720 bienes en el extranjero — {period_year}",
            severity="inapplicable",
            declared=None,
            expected=0.0,
            period_year=period_year,
            period_quarter=None,
            deadline_iso=f"{period_year+1}-03-31",
            raw_evidence=[],
            note="no facts with pais != ES",
        )
    return _finding(
        obligation="bienes_extranjero",
        label=f"Modelo 720 bienes en el extranjero — {period_year}",
        severity="warning",
        declared=None,
        expected=sum(float(f.amount_eur or 0) for f in foreign),
        period_year=period_year,
        period_quarter=None,
        deadline_iso=f"{period_year+1}-03-31",
        raw_evidence=[f.fact_id for f in foreign],
        note="presence of foreign facts; check threshold per category",
    )


def check_op_vinculadas_232(*, facts, period_year: int) -> dict:
    """Modelo 232 — operaciones vinculadas. Required when transactions with
    related parties > €100K aggregate OR > €250K per single counterparty.

    v1: flag any fact with `counterparty_relationship='related'`.
    Full per-counterparty grouping in v1.1 when fact schema carries NIF.
    """
    related = [f for f in facts
               if getattr(f, "counterparty_relationship", "") == "related"]
    if not related:
        return _finding(
            obligation="op_vinculadas_232",
            label=f"Modelo 232 operaciones vinculadas — {period_year}",
            severity="inapplicable",
            declared=None, expected=0.0,
            period_year=period_year, period_quarter=None,
            deadline_iso=f"{period_year+1}-11-30",
            raw_evidence=[],
            note="no related-party facts in scope",
        )
    total = sum(float(f.amount_eur or 0) for f in related)
    sev = "warning" if total > 100_000 else "inapplicable"
    return _finding(
        obligation="op_vinculadas_232",
        label=f"Modelo 232 operaciones vinculadas — {period_year}",
        severity=sev,
        declared=None, expected=total,
        period_year=period_year, period_quarter=None,
        deadline_iso=f"{period_year+1}-11-30",
        raw_evidence=[f.fact_id for f in related],
        note=f"{len(related)} related-party facts totalling {total:.2f}",
    )


def check_libros_registro(*, facts, taxpayer, period_year: int) -> dict:
    """Libros registro IVA + IRPF — internal books that must be kept current.

    Estimación directa: libro de ventas + libro de compras + libro de bienes
    de inversión + libro de provisiones. v1 checks presence of facts in
    each kind; missing kinds → warning (book likely incomplete).
    """
    kinds_in_books = {
        "Ingreso":          "libro ventas",
        "Gasto":            "libro compras",
        "BienInversion":    "libro bienes de inversión",
    }
    present = {f.kind: 1 for f in facts}
    missing = [v for k, v in kinds_in_books.items() if k not in present]
    if missing:
        return _finding(
            obligation="libros_registro",
            label=f"Libros registro — {period_year}",
            severity="warning",
            declared=None, expected=float(len(kinds_in_books)),
            period_year=period_year, period_quarter=None,
            deadline_iso=f"{period_year+1}-06-30",  # kept on inspection demand
            raw_evidence=[f.fact_id for f in facts][:20],
            note=f"missing kinds: {', '.join(missing)}",
        )
    return _finding(
        obligation="libros_registro",
        label=f"Libros registro — {period_year}",
        severity="ok",
        declared=float(len(present)), expected=float(len(kinds_in_books)),
        period_year=period_year, period_quarter=None,
        deadline_iso=f"{period_year+1}-06-30",
        raw_evidence=[],
        note=f"all kinds present: {sorted(present.keys())}",
    )


def check_sii_aplicabilidad(*, facts, period_year: int) -> dict:
    """SII (Suministro Inmediato de Información) — obligatorio si facturación
    > €6.010.121,04. Voluntario por debajo.

    Returns 'warning' if facturación > threshold AND no SII opt-in flag set.
    """
    THRESHOLD = 6_010_121.04
    facturacion = sum(float(f.amount_eur or 0) for f in facts
                       if getattr(f, "kind", "") == "Ingreso")
    if facturacion < THRESHOLD:
        return _finding(
            obligation="sii_aplicabilidad",
            label=f"SII Suministro Inmediato — {period_year}",
            severity="inapplicable",
            declared=None, expected=0.0,
            period_year=period_year, period_quarter=None,
            deadline_iso=f"{period_year}-12-31",
            raw_evidence=[],
            note=f"facturación {facturacion:.0f} < threshold {THRESHOLD:.0f}",
        )
    # Above threshold — must be in SII unless explicitly excluded
    return _finding(
        obligation="sii_aplicabilidad",
        label=f"SII Suministro Inmediato — {period_year}",
        severity="warning",
        declared=None, expected=facturacion,
        period_year=period_year, period_quarter=None,
        deadline_iso=f"{period_year}-12-31",
        raw_evidence=[f.fact_id for f in facts if getattr(f, "kind", "") == "Ingreso"][:20],
        note=f"facturación {facturacion:.0f} ≥ threshold; SII probably required",
    )


# ── Lever-as-opportunity finding (the audit/optimise bridge) ───────────
def lever_to_opportunity_finding(lever_score: dict, taxpayer_id: str,
                                  period_year: int) -> dict:
    """Convert a LeverScore (from optimise side) into an audit-shaped Finding.

    Δquota < 0 means the lever saves money → severity 'opportunity'.
    Citations come from lever's [:DEFENDED_BY] edges (already in score.citations).
    """
    delta = float(lever_score.get("delta_quota_eur", 0.0))
    savings = max(-delta, 0.0)
    return {
        "obligation_id":    f"lever_{lever_score['lever_id']}_{period_year}",
        "obligation_kind":  "lever_opportunity",
        "obligation_label": f"Oportunidad: {lever_score['lever_id']}",
        "severity":         "opportunity" if savings > 1.0 else "inapplicable",
        "detected_value":   0.0,
        "expected_value":   savings,
        "delta_eur":        -savings,             # negative = savings
        "form_code":        "",
        "deadline":         lever_score.get("deadline_iso") or "",
        "period_year":      period_year,
        "period_quarter":   None,
        "citations":        list(lever_score.get("citations") or []),
        "raw_evidence":     [],
        "note":             f"lever risk={lever_score.get('risk','medio')} "
                              f"confidence={lever_score.get('confidence', 1.0)}",
        "explanation":      "",
    }
