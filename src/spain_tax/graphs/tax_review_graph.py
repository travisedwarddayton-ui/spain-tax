"""Spanish-methodology Tax Review LangGraph.

Replaces `missing_deductions_graph.py` (which was ad-hoc). This graph
follows the canonical 7-phase procedure used by Spanish tax economists:

    PHASE 1 — Cierre contable                   (PGC reconciliation)
    PHASE 2 — Ajustes fiscales                  (book → tax adjustments)
    PHASE 3 — Revisión por modelo               (Form-by-Form casilla walk)
    PHASE 4 — Checklist por concepto fiscal     (REAF standard order)
    PHASE 5 — Cruce con informativas terceros   (third-party reconcile)
    PHASE 6 — Análisis sectorial CNAE           (sector-specific deductions)
    PHASE 7 — Informe de revisión               (CGCEE template output)

Methodology anchors (see services/tax_review_methodology.py):
  - REAF (Registro de Economistas Asesores Fiscales) procedure
  - AECE (Asociación Contables y Tributarios) checklist
  - AEAT Manual Práctico structure

Every node maps 1:1 to a step a human accountant performs. Output is
an `Informe de revisión` recognisable to any Spanish tax professional.

Tool-callable: when Qwen sees "qué deducciones me faltan", "revisa mi
declaración", "qué puedo optimizar", it dispatches here with the
taxpayer_id + period.
"""

from __future__ import annotations
import asyncio
import json
import os
import uuid
from datetime import datetime
from typing import Optional

from langgraph.graph import StateGraph, END
from langgraph.constants import Send

from spain_tax.graphs.state import (
    TaxReviewState, PgcReconciliationRow, AjusteFiscal,
    ModeloCasillaCheck, Hallazgo, CnaeIncentive,
)
from spain_tax.services.tax_review_methodology import (
    REAF_CONCEPTOS_IRPF, REAF_CONCEPTOS_IS, REAF_CONCEPTOS_IVA,
    AJUSTES_POSITIVOS_REGLAS, AJUSTES_NEGATIVOS_REGLAS,
    obligaciones_for_profile, CNAE_DEDUCTION_HINTS,
    severidad_for, MATERIALITY,
)


_CONCEPTO_SEM = asyncio.Semaphore(int(os.environ.get("TAX_REVIEW_CONCURRENCY", "8")))


# ═════════════════════════════════════════════════════════════════════
# PHASE 1 — Cierre contable
# ═════════════════════════════════════════════════════════════════════
async def fase1_cierre_contable(state: TaxReviewState) -> dict:
    """Aggregate :LineaFactura by PGC account → balance sheet."""
    from spain_tax.services.falkor import query_tenant_graph

    tid = state["taxpayer_id"]
    year = state["period_year"]

    rows = await query_tenant_graph(
        tid,
        """
        MATCH (l:LineaFactura)
        WHERE l.taxpayer_id = $tid AND l.period_year = $year
        WITH coalesce(l.pgc_account, '___unmapped') AS acct,
             sum(coalesce(l.debe_eur, 0))  AS debe,
             sum(coalesce(l.haber_eur, 0)) AS haber,
             count(l) AS n
        RETURN acct AS pgc_account, debe, haber, n
        ORDER BY (haber - debe) DESC
        """,
        {"tid": tid, "year": year},
    )

    # Look up PGC names from corpus
    accounts = [r["pgc_account"] for r in rows if r["pgc_account"] != "___unmapped"]
    name_map: dict[str, str] = {}
    if accounts:
        from spain_tax.services.falkor import query_corpus
        name_rows = await query_corpus(
            "MATCH (a:PGCAccount) WHERE a.code IN $codes RETURN a.code AS code, a.nombre AS nombre",
            {"codes": accounts},
        )
        name_map = {r["code"]: r["nombre"] for r in name_rows if r.get("nombre")}

    recon: list[PgcReconciliationRow] = []
    for r in rows:
        recon.append(PgcReconciliationRow(
            pgc_account=r["pgc_account"],
            pgc_name=name_map.get(r["pgc_account"], "(sin nombre)"),
            debe_eur=float(r["debe"] or 0),
            haber_eur=float(r["haber"] or 0),
            saldo_eur=float((r["haber"] or 0) - (r["debe"] or 0)),
            line_count=int(r["n"]),
        ))

    # Resultado contable = sum of ingresos (grupo 7) − sum of gastos (grupo 6)
    ingresos = sum(r["saldo_eur"] for r in recon
                     if r["pgc_account"].startswith("7"))
    gastos = sum(-r["saldo_eur"] for r in recon
                   if r["pgc_account"].startswith("6"))
    resultado = ingresos - gastos

    return {
        "pgc_reconciliation":    recon,
        "resultado_contable_eur": round(resultado, 2),
    }


# ═════════════════════════════════════════════════════════════════════
# PHASE 2 — Ajustes fiscales (art. 10.3 LIS / art. 28 LIRPF)
# ═════════════════════════════════════════════════════════════════════
async def fase2_ajustes_dispatch(state: TaxReviewState) -> list[Send]:
    """Fan out one Send per ajuste rule (positivo + negativo)."""
    sends: list[Send] = []
    for rule in AJUSTES_POSITIVOS_REGLAS:
        sends.append(Send("evaluate_ajuste_positivo", {"rule": rule, "state": state}))
    for rule in AJUSTES_NEGATIVOS_REGLAS:
        sends.append(Send("evaluate_ajuste_negativo", {"rule": rule, "state": state}))
    return sends


async def evaluate_ajuste_positivo(payload: dict) -> dict:
    """Check the rule against PGC reconciliation; emit AjusteFiscal if
    triggered."""
    rule = payload["rule"]
    state = payload["state"]
    triggered_eur = 0.0
    evidence: list[str] = []
    for row in state.get("pgc_reconciliation", []):
        if row["pgc_account"] in rule.get("trigger_pgc_accounts", []):
            # Optionally narrow by keyword (we'd need raw line descriptions;
            # for now flag the entire account balance as candidate)
            triggered_eur += abs(row["debe_eur"])
            evidence.append(f"PGC {row['pgc_account']}: €{row['debe_eur']:,.2f}")
    if triggered_eur < 0.01:
        return {"ajustes_positivos": []}
    ajuste = AjusteFiscal(
        canonical_id=rule["canonical_id"],
        signo="positivo",
        tipo=rule["tipo"],
        importe_eur=round(triggered_eur, 2),
        descripcion_es=rule["descripcion_es"],
        base_legal=rule["base_legal"],
        evidencia=evidence[:5],
        concepto_fiscal=rule["concepto_fiscal"],
    )
    return {"ajustes_positivos": [ajuste]}


async def evaluate_ajuste_negativo(payload: dict) -> dict:
    """Evaluate negative adjustment (book reduction) — most refer to a
    :Deduction; we surface them as opportunities, not auto-apply."""
    rule = payload["rule"]
    state = payload["state"]
    profile = state.get("_profile") or {}    # populated in fase4_load_profile

    # Entity-eligibility check
    if rule.get("applies_to_entities"):
        et = profile.get("entity_type")
        if et and et not in rule["applies_to_entities"]:
            return {"ajustes_negativos": []}

    # Attribute pre-check
    for attr in rule.get("requires_attrs", []):
        if not profile.get(attr):
            # Surface as oportunidad with confianza='baja'
            pass

    # Negative adjustments are *opt-in* — surface them as opportunities,
    # don't auto-compute Δ. The user (via the informe) decides.
    ajuste = AjusteFiscal(
        canonical_id=rule["canonical_id"],
        signo="negativo",
        tipo=rule["tipo"],
        importe_eur=0.0,                # to be quantified by user / next pass
        descripcion_es=rule["descripcion_es"],
        base_legal=rule["base_legal"],
        evidencia=[],
        concepto_fiscal=rule["concepto_fiscal"],
    )
    return {"ajustes_negativos": [ajuste]}


async def fase2_consolidate_ajustes(state: TaxReviewState) -> dict:
    """Compute base_imponible_previa = resultado + Σpositivos - Σnegativos."""
    pos = sum(a["importe_eur"] for a in state.get("ajustes_positivos", []))
    neg = sum(a["importe_eur"] for a in state.get("ajustes_negativos", []))
    bi_previa = state.get("resultado_contable_eur", 0.0) + pos - neg
    return {"base_imponible_previa_eur": round(bi_previa, 2)}


# ═════════════════════════════════════════════════════════════════════
# PHASE 3 — Revisión por modelo (Form-by-Form)
# ═════════════════════════════════════════════════════════════════════
async def fase3_load_obligaciones(state: TaxReviewState) -> dict:
    """Determine which Form codes the taxpayer must file."""
    profile = state.get("_profile") or {}
    forms = obligaciones_for_profile(profile)
    return {"obligaciones_aplicables": forms}


def fase3_modelo_dispatch(state: TaxReviewState) -> list[Send]:
    """One Send per Form code applicable."""
    return [Send("check_modelo_casillas", {
        "form_code": fc,
        "taxpayer_id": state["taxpayer_id"],
        "period_year": state["period_year"],
    }) for fc in state.get("obligaciones_aplicables", [])]


async def check_modelo_casillas(payload: dict) -> dict:
    """For the form, list casillas the taxpayer should have filed based on
    their eligible :Deduction set, vs what they actually filed.

    Casillas are stored on :Form as a JSON-serialised list under
    `casillas_json` (FalkorDB can't store nested dicts as native props).
    Each casilla has number, label, governing_norm, section, etc.

    NOTE: per-casilla declared values come from prior return ingestion.
    For taxpayers with no prior data, this surfaces ALL eligible
    casillas as 'eligible_no_filed' (the audit value)."""
    import json
    from spain_tax.services.falkor import query_corpus, query_tenant_graph

    form_code = payload["form_code"]
    tid = payload["taxpayer_id"]
    year = payload["period_year"]

    form_rows = await query_corpus(
        """
        MATCH (f:Form {form_code: $fc})
        RETURN coalesce(f.casillas_json, '[]') AS casillas_json,
               coalesce(f.title, $fc)          AS title
        ORDER BY f.year DESC
        LIMIT 1
        """,
        {"fc": form_code},
    )
    if not form_rows:
        return {"casilla_checks": []}

    try:
        casillas = json.loads(form_rows[0].get("casillas_json") or "[]")
    except Exception:
        casillas = []

    # Declared values for this form/period from tenant graph
    try:
        declared_rows = await query_tenant_graph(
            tid,
            """
            MATCH (f:TaxpayerFact)
            WHERE f.taxpayer_id = $tid AND f.period_year = $year
              AND f.form_code = $fc
            RETURN coalesce(toString(f.casilla), '') AS casilla,
                   coalesce(f.value_eur, 0)         AS value
            """,
            {"tid": tid, "year": year, "fc": form_code},
        )
        declared = {r["casilla"]: float(r["value"]) for r in declared_rows
                      if r.get("casilla")}
    except Exception:
        declared = {}

    out: list[ModeloCasillaCheck] = []
    for c in casillas[:80]:                     # cap per-form
        cnum = str(c.get("number", ""))
        clabel = c.get("label", "")
        gov_norm = c.get("governing_norm", "")
        declared_value = declared.get(cnum)
        out.append(ModeloCasillaCheck(
            form_code=form_code,
            casilla=cnum,
            casilla_name=clabel,
            estado=("filed_ok" if declared_value is not None
                    else "eligible_no_filed"),
            declared_value=declared_value,
            expected_value=None,
            delta_eur=None,
            related_deduction_canonical_id=gov_norm or None,
        ))
    return {"casilla_checks": out}


# ═════════════════════════════════════════════════════════════════════
# PHASE 4 — Checklist por concepto fiscal (REAF order)
# ═════════════════════════════════════════════════════════════════════
async def fase4_load_profile(state: TaxReviewState) -> dict:
    """Pull TaxpayerAttribute slice into a flat dict for downstream
    concept-walking nodes. Kept on a private state field so we don't
    repeat the query in each concept-Send."""
    from spain_tax.services.falkor import query_tenant_graph

    tid = state["taxpayer_id"]; year = state["period_year"]
    rows = await query_tenant_graph(
        tid,
        """
        MATCH (a:TaxpayerAttribute)
        WHERE a.taxpayer_id = $tid
          AND (a.period_year IS NULL OR a.period_year = $year)
        RETURN a.slug AS slug, a.value AS value
        """,
        {"tid": tid, "year": year},
    )
    profile = {r["slug"]: r["value"] for r in rows}
    profile["taxpayer_id"] = tid
    profile["period_year"] = year
    return {"_profile": profile}      # type: ignore[typeddict-item]


def fase4_concepto_dispatch(state: TaxReviewState) -> list[Send]:
    """Walk REAF order per tributo applicable. Each (phase,concepto)
    becomes a Send that emits Hallazgo(s)."""
    profile = state.get("_profile") or {}
    sends: list[Send] = []

    # IRPF — everyone
    for fase, concepto, descripcion in REAF_CONCEPTOS_IRPF:
        sends.append(Send("review_concepto", {
            "tributo":     "IRPF",
            "fase":        fase,
            "concepto":    concepto,
            "descripcion": descripcion,
            "profile":     profile,
            "state":       {
                "taxpayer_id": state["taxpayer_id"],
                "period_year": state["period_year"],
                "audience":    state.get("audience") or "autonomo",
            },
        }))

    # IS — if entity is sociedad
    if profile.get("entity_type") in {"sl", "slu", "sa"}:
        for fase, concepto, descripcion in REAF_CONCEPTOS_IS:
            sends.append(Send("review_concepto", {
                "tributo": "IS", "fase": fase, "concepto": concepto,
                "descripcion": descripcion, "profile": profile,
                "state": {"taxpayer_id": state["taxpayer_id"],
                          "period_year": state["period_year"],
                          "audience": state.get("audience") or "autonomo"},
            }))

    # IVA — if régimen IVA applies
    if profile.get("regimen_iva"):
        for fase, concepto, descripcion in REAF_CONCEPTOS_IVA:
            sends.append(Send("review_concepto", {
                "tributo": "IVA", "fase": fase, "concepto": concepto,
                "descripcion": descripcion, "profile": profile,
                "state": {"taxpayer_id": state["taxpayer_id"],
                          "period_year": state["period_year"],
                          "audience": state.get("audience") or "autonomo"},
            }))

    return sends


async def review_concepto(payload: dict) -> dict:
    """For a (tributo, concepto), find :Deduction nodes whose tax matches
    and whose scope falls under this concepto. Compute Δ via the evaluator
    dispatcher; emit Hallazgo for each material missing deduction."""
    from spain_tax.services.falkor import query_corpus
    from spain_tax.services.lever_evaluators_generic import evaluate_from_template
    from spain_tax.services.deduction_eligibility import evaluate_eligibility

    tributo  = payload["tributo"]
    concepto = payload["concepto"]
    fase     = payload["fase"]
    descripcion = payload["descripcion"]
    profile  = payload["profile"]
    state    = payload["state"]
    audience = state["audience"]

    # Map concepto → scope filter for ontology query
    scope_filter = {
        "rendimientos_trabajo":               ["base_imponible", "base_liquidable"],
        "rendimientos_capital_mobiliario":    ["base_imponible"],
        "rendimientos_capital_inmobiliario":  ["base_imponible"],
        "rendimientos_actividades_economicas":["base_imponible"],
        "ganancias_perdidas_patrimoniales":   ["base_imponible"],
        "reducciones_base_imponible":         ["base_liquidable", "base_imponible"],
        "minimo_personal_familiar":           ["base_liquidable"],
        "cuota_integra":                      ["cuota_integra"],
        "deducciones_cuota_estatal":          ["cuota_integra", "cuota_liquida"],
        "deducciones_cuota_autonomica":       ["cuota_integra", "cuota_liquida"],
        "doble_imposicion_internacional":     ["cuota_integra"],
        "pagos_a_cuenta":                     ["pagos_cuenta"],
        # IS
        "reserva_capitalizacion":             ["base_imponible"],
        "reserva_nivelacion_pymes":           ["base_imponible"],
        "libertad_amortizacion":              ["base_imponible"],
        "tipo_impositivo":                    ["cuota_integra"],
        "deducciones_cuota_idi":              ["cuota_integra"],
        "bonificaciones_cuota":               ["cuota_liquida"],
        "pagos_fraccionados":                 ["pagos_cuenta"],
        # IVA
        "iva_repercutido":                    ["cuota_integra"],
        "iva_soportado_deducible":            ["cuota_integra"],
        "regimen_aplicable":                  ["regime", "timing"],
    }.get(concepto, [])

    if not scope_filter:
        # Concepto has no matching scope (some are pure procedural checks)
        return {"concepto_findings": []}

    async with _CONCEPTO_SEM:
        rows = await query_corpus(
            """
            MATCH (d:Deduction)
            WHERE d.tax = $tax AND d.scope IN $scopes
            OPTIONAL MATCH (l:Lever)-[:IMPLEMENTS]->(d)
            OPTIONAL MATCH (d)-[:CITES]->(n:Norm)
            WITH d, l, collect(DISTINCT n.canonical_id) AS cites
            RETURN d.canonical_id                       AS cid,
                   coalesce(d.name, d.canonical_id)     AS name,
                   coalesce(d.scope, '')                AS scope,
                   coalesce(d.formula_type, '')         AS formula_type,
                   coalesce(d.formula_template_json, '{}') AS template_json,
                   coalesce(d.regime_scope, [])          AS regime_scope,
                   coalesce(d.entity_scope, [])          AS entity_scope,
                   coalesce(d.ccaa_scope, ['*'])         AS ccaa_scope,
                   coalesce(d.requires_attributes, [])   AS requires_attributes,
                   coalesce(d.description_es, '')        AS description_es,
                   coalesce(l.canonical_id, '')          AS lever_cid,
                   cites                                  AS citations
            """,
            {"tax": tributo, "scopes": scope_filter},
        )

    findings: list[Hallazgo] = []
    for r in rows:
        cid = r["cid"]
        # Eligibility check
        from spain_tax.graphs.state import TaxpayerProfile
        # build a profile shape evaluate_eligibility expects
        tp: dict = {
            "taxpayer_id": profile.get("taxpayer_id"),
            "period_year": profile.get("period_year"),
            "fiscal_residence_ccaa": profile.get("fiscal_residence_ccaa"),
            "regimen_irpf":          profile.get("regimen_irpf"),
            "regimen_iva":           profile.get("regimen_iva"),
            "entity_type":           profile.get("entity_type"),
            "cnae_code":             profile.get("cnae_code"),
            "extra_attrs":           {k: v for k, v in profile.items()
                                       if k not in {"taxpayer_id","period_year",
                                                    "fiscal_residence_ccaa","regimen_irpf",
                                                    "regimen_iva","entity_type","cnae_code"}},
        }
        for slug in ("age","civil_status","is_disabled","disability_pct",
                       "facturacion_anual_eur","descendants_count","descendants_under_3_count",
                       "descendants_with_disability_count","ascendants_in_household_count",
                       "family_numerosa_category"):
            tp[slug] = profile.get(slug)

        verdict = evaluate_eligibility(tp, {
            "canonical_id":        cid,
            "ccaa_scope":          r["ccaa_scope"],
            "regime_scope":        r["regime_scope"],
            "entity_scope":        r["entity_scope"],
            "requires_attributes": r["requires_attributes"],
        })
        if not verdict["eligible"]:
            continue

        citations = [c for c in (r["citations"] or []) if c]
        eval_result = {"delta_quota_eur": 0.0, "delta_base_eur": 0.0,
                          "risk": "bajo", "explanation_es": ""}
        if r["lever_cid"]:
            try:
                facts = {**tp, **(tp.get("extra_attrs") or {})}
                eval_result = await evaluate_from_template(
                    lever_canonical_id=r["lever_cid"],
                    formula_template_json=r["template_json"] or "{}",
                    formula_type=r["formula_type"] or "",
                    citations=citations,
                    taxpayer_facts=facts,
                )
            except Exception as e:
                eval_result["explanation_es"] = f"evaluator error: {type(e).__name__}"

        impacto = float(eval_result.get("delta_quota_eur") or 0.0)
        if abs(impacto) < 0.01 and float(eval_result.get("delta_base_eur") or 0.0) < 0.01:
            # nothing material; skip
            continue

        sev = severidad_for(impacto, audience, concepto)
        if sev == "info":
            continue

        findings.append(Hallazgo(
            finding_id=f"{fase}::{concepto}::{cid}",
            severidad=sev,
            fase=f"4_concepto_{fase}",
            concepto=concepto,
            titulo_es=r["name"],
            descripcion_es=(r["description_es"] or descripcion)[:600],
            impacto_eur=round(impacto, 2),
            riesgo=str(eval_result.get("risk") or "bajo"),
            base_legal=citations,
            doctrina=[],
            accion_recomendada=("opt_in" if r["formula_type"] == "regime_choice"
                                  else "claim_in_next_return"),
            modelo_referencia={"IRPF": "100", "IS": "200", "IVA": "303",
                                "RETA": "RETA", "Patrimonio": "714",
                                "ISD": "650"}.get(tributo, ""),
            casilla_referencia=None,
            plazo_iso=None,
            related_canonical_ids=[cid],
            confianza=verdict["confidence"],
        ))

    return {"concepto_findings": findings}


# ═════════════════════════════════════════════════════════════════════
# PHASE 5 — Cruce con informativas de terceros
# ═════════════════════════════════════════════════════════════════════
async def fase5_cruce_informativas(state: TaxReviewState) -> dict:
    """For each informativa filed by third parties (190 retenciones,
    184 atribución rentas, 347 ops>€3K, 349 intracom), reconcile against
    declared facts; emit Hallazgo for omisiones automáticas.

    HONEST STUB: we don't yet ingest informativas. The graph node is
    structured + documented so the moment we wire the AEAT-pre200
    feed, this fills in without topology changes."""
    from spain_tax.services.falkor import query_tenant_graph

    tid = state["taxpayer_id"]; year = state["period_year"]
    try:
        rows = await query_tenant_graph(
            tid,
            """
            MATCH (i:Informativa)
            WHERE i.taxpayer_id = $tid AND i.period_year = $year
            RETURN i.modelo AS modelo, i.payload AS payload
            """,
            {"tid": tid, "year": year},
        )
    except Exception:
        rows = []

    if not rows:
        # No informativas ingested → emit a single info-level hallazgo
        # so the report shows we *attempted* the check.
        return {
            "informativas_loaded": [],
            "cruce_findings": [Hallazgo(
                finding_id="5_cruce::no_data",
                severidad="info",
                fase="5_cruce_informativas",
                concepto="cruce_informativas",
                titulo_es="Cruce con informativas no disponible",
                descripcion_es=("No se han ingestado informativas de terceros para "
                                f"el período {year}. Cuando se conecte el feed AEAT "
                                "(modelos 190/184/347/349), este paso identificará "
                                "automáticamente omisiones reconciliables con datos de terceros."),
                impacto_eur=0.0, riesgo="bajo",
                base_legal=[], doctrina=[],
                accion_recomendada="document",
                modelo_referencia="",
                casilla_referencia=None,
                plazo_iso=None, related_canonical_ids=[],
                confianza="alta",
            )]
        }

    # Real implementation (placeholder for when informativas data lands)
    findings: list[Hallazgo] = []
    for r in rows:
        # ... per-informativa reconciliation logic per its modelo
        pass
    return {"informativas_loaded": [dict(r) for r in rows],
              "cruce_findings": findings}


# ═════════════════════════════════════════════════════════════════════
# PHASE 6 — Análisis sectorial (CNAE)
# ═════════════════════════════════════════════════════════════════════
async def fase6_analisis_sectorial(state: TaxReviewState) -> dict:
    """Look up CNAE-specific deduction hints; for each, check if already
    surfaced in concepto_findings — if not, add as 'oportunidad'."""
    profile = state.get("_profile") or {}
    cnae = profile.get("cnae_code")
    if not cnae:
        return {"cnae_incentives": [], "sectorial_findings": []}

    # CNAE often given as 4-digit code; try 4, 3, 2-digit family lookup
    candidates: list[tuple[str, str]] = []
    for k in (cnae, cnae[:3], cnae[:2]):
        for item in CNAE_DEDUCTION_HINTS.get(k, []):
            candidates.append(item)

    already_surfaced = {h["related_canonical_ids"][0]
                          for h in state.get("concepto_findings", [])
                          if h["related_canonical_ids"]}
    incentives: list[CnaeIncentive] = []
    findings: list[Hallazgo] = []
    for dcid, reason in candidates:
        incentives.append(CnaeIncentive(
            cnae_code=cnae,
            deduction_canonical_id=dcid,
            applicability="aplica_con_condicion",
            reason=reason,
        ))
        if dcid in already_surfaced:
            continue
        findings.append(Hallazgo(
            finding_id=f"6_cnae::{cnae}::{dcid}",
            severidad="oportunidad",
            fase="6_analisis_sectorial",
            concepto="cnae_specific",
            titulo_es=f"Posible deducción sectorial: {dcid}",
            descripcion_es=f"Tu actividad (CNAE {cnae}) sugiere considerar esta deducción. "
                              f"Motivo: {reason}",
            impacto_eur=0.0, riesgo="medio",
            base_legal=[], doctrina=[],
            accion_recomendada="document",
            modelo_referencia="",
            casilla_referencia=None,
            plazo_iso=None,
            related_canonical_ids=[dcid],
            confianza="media",
        ))

    return {"cnae_incentives": incentives, "sectorial_findings": findings}


# ═════════════════════════════════════════════════════════════════════
# PHASE 7 — Informe de revisión (CGCEE template)
# ═════════════════════════════════════════════════════════════════════
SEV_ORDER = {"oportunidad": 0, "error": 1, "omision": 2, "riesgo": 3, "info": 4}


async def fase7_consolidar(state: TaxReviewState) -> dict:
    """Merge findings from phases 2/4/5/6, dedupe, sort by severity + €."""
    all_h: list[Hallazgo] = []
    all_h.extend(state.get("concepto_findings", []))
    all_h.extend(state.get("cruce_findings", []))
    all_h.extend(state.get("sectorial_findings", []))

    # Ajustes positivos surface as 'error' / 'riesgo' if material
    audience = state.get("audience") or "autonomo"
    for aj in state.get("ajustes_positivos", []):
        sev = severidad_for(aj["importe_eur"], audience, aj["concepto_fiscal"])
        if sev == "info":
            continue
        all_h.append(Hallazgo(
            finding_id=f"2_ajuste_pos::{aj['canonical_id']}",
            severidad=sev,
            fase="2_ajustes_fiscales",
            concepto=aj["concepto_fiscal"],
            titulo_es=aj["descripcion_es"][:200],
            descripcion_es=aj["descripcion_es"],
            impacto_eur=-aj["importe_eur"],     # negative = increases base
            riesgo="alto" if aj["tipo"] == "permanente" else "medio",
            base_legal=aj["base_legal"], doctrina=[],
            accion_recomendada="amend",
            modelo_referencia="200" if "27.2014" in (aj["base_legal"][:1] or [""])[0] else "100",
            casilla_referencia=None,
            plazo_iso=None, related_canonical_ids=[],
            confianza="alta",
        ))

    # Dedupe by (concepto + related_canonical_ids) — same finding from
    # multiple phases is one item
    seen: dict[str, Hallazgo] = {}
    for h in all_h:
        key = f"{h['concepto']}::{','.join(h['related_canonical_ids'][:1])}"
        if key in seen:
            # keep higher-impact one
            if abs(h["impacto_eur"]) > abs(seen[key]["impacto_eur"]):
                seen[key] = h
        else:
            seen[key] = h
    consolidated = sorted(seen.values(),
                              key=lambda h: (SEV_ORDER.get(h["severidad"], 9),
                                              -abs(h["impacto_eur"])))

    # Drop below materiality
    threshold = float(state.get("materiality_threshold_eur") or 25.0)
    final = [h for h in consolidated
                if abs(h["impacto_eur"]) >= threshold or h["severidad"] == "info"]

    by_sev: dict[str, int] = {}
    for h in final:
        by_sev[h["severidad"]] = by_sev.get(h["severidad"], 0) + 1
    impacto_total = sum(h["impacto_eur"] for h in final)

    return {
        "all_findings": final,
        "findings_by_severidad": by_sev,
        "impacto_total_eur": round(impacto_total, 2),
    }


async def fase7_render_informe(state: TaxReviewState) -> dict:
    """Render CGCEE-template informe de revisión + JSON."""
    findings = state.get("all_findings", [])
    by_sev = state.get("findings_by_severidad", {})
    impacto = state.get("impacto_total_eur", 0.0)
    profile = state.get("_profile") or {}
    year = state["period_year"]

    informe_json = {
        "informe_id":               f"rev-{state['taxpayer_id']}-{year}-{uuid.uuid4().hex[:6]}",
        "taxpayer_id":              state["taxpayer_id"],
        "period_year":              year,
        "period_quarter":           state.get("period_quarter"),
        "audience":                 state.get("audience"),
        "methodology_anchors":      ["REAF", "AECE", "AEAT Manual Práctico"],
        "perfil_resumen": {
            "ccaa":         profile.get("fiscal_residence_ccaa"),
            "regimen_irpf": profile.get("regimen_irpf"),
            "regimen_iva":  profile.get("regimen_iva"),
            "entity_type":  profile.get("entity_type"),
            "cnae_code":    profile.get("cnae_code"),
        },
        "fase_1_cierre": {
            "resultado_contable_eur": state.get("resultado_contable_eur", 0.0),
            "pgc_lineas":             len(state.get("pgc_reconciliation", [])),
        },
        "fase_2_ajustes": {
            "ajustes_positivos":      state.get("ajustes_positivos", []),
            "ajustes_negativos":      state.get("ajustes_negativos", []),
            "base_imponible_previa":  state.get("base_imponible_previa_eur", 0.0),
        },
        "fase_3_modelos": {
            "obligaciones":           state.get("obligaciones_aplicables", []),
            "casilla_checks":         state.get("casilla_checks", []),
        },
        "hallazgos":                  findings,
        "resumen_hallazgos": {
            "by_severidad":           by_sev,
            "impacto_total_eur":      impacto,
            "count":                  len(findings),
        },
    }

    # Markdown — CGCEE-style template
    lines = [
        f"# Informe de Revisión Fiscal — período {year}",
        "",
        f"**Contribuyente:** {state['taxpayer_id']}",
        f"**Perfil:** CCAA `{profile.get('fiscal_residence_ccaa','?')}` · "
        f"régimen IRPF `{profile.get('regimen_irpf','?')}` · "
        f"entidad `{profile.get('entity_type','?')}` · "
        f"CNAE `{profile.get('cnae_code','?')}`",
        f"**Metodología:** REAF · AECE · AEAT Manual Práctico",
        "",
        "## Resumen ejecutivo",
        "",
        f"- Hallazgos totales: **{len(findings)}**",
        f"- Impacto fiscal estimado: **€{impacto:,.2f}**",
        f"- Distribución: " + ", ".join(f"`{k}`={v}" for k, v in sorted(by_sev.items())),
        "",
        "## Fase 1 — Cierre contable",
        "",
        f"- Resultado contable del ejercicio: €{state.get('resultado_contable_eur',0):,.2f}",
        f"- Líneas conciliadas con PGC: {len(state.get('pgc_reconciliation', []))}",
        "",
        "## Fase 2 — Ajustes fiscales",
        "",
        f"- Ajustes positivos detectados: {len(state.get('ajustes_positivos', []))} "
        f"(€{sum(a['importe_eur'] for a in state.get('ajustes_positivos', [])):,.2f})",
        f"- Ajustes negativos disponibles: {len(state.get('ajustes_negativos', []))}",
        f"- **Base imponible previa estimada: €{state.get('base_imponible_previa_eur',0):,.2f}**",
        "",
        "## Fase 3 — Revisión por modelo",
        "",
        f"- Obligaciones aplicables: {', '.join(state.get('obligaciones_aplicables', []))}",
        f"- Casillas revisadas: {len(state.get('casilla_checks', []))}",
        "",
        "## Fase 4-6 — Hallazgos (por severidad)",
        "",
    ]
    if not findings:
        lines.append("_(no se han identificado hallazgos por encima del umbral de materialidad)_")
    for h in findings[:30]:
        sev_emoji = {"oportunidad":"💡","error":"❌","omision":"⚠️",
                      "riesgo":"🔴","info":"ℹ️"}.get(h["severidad"], "•")
        lines.append(f"### {sev_emoji} `{h['severidad'].upper()}` · {h['titulo_es']}")
        lines.append(f"- **fase:** {h['fase']}  · **concepto:** {h['concepto']}  "
                       f"· **confianza:** {h['confianza']}  · **riesgo:** {h['riesgo']}")
        lines.append(f"- **impacto:** €{h['impacto_eur']:,.2f}")
        if h["base_legal"]:
            lines.append(f"- **base legal:** " + ", ".join(f"`{b}`" for b in h["base_legal"][:4]))
        if h["modelo_referencia"]:
            lines.append(f"- **modelo:** {h['modelo_referencia']}  "
                           f"· **acción:** `{h['accion_recomendada']}`")
        lines.append(f"- {h['descripcion_es'][:400]}")
        lines.append("")

    return {"informe_json": informe_json, "informe_md": "\n".join(lines)}


# ═════════════════════════════════════════════════════════════════════
# Build the graph
# ═════════════════════════════════════════════════════════════════════
def build_tax_review_graph():
    g = StateGraph(TaxReviewState)

    # Phase 1
    g.add_node("fase1_cierre_contable",         fase1_cierre_contable)
    # Phase 2
    g.add_node("evaluate_ajuste_positivo",      evaluate_ajuste_positivo)
    g.add_node("evaluate_ajuste_negativo",      evaluate_ajuste_negativo)
    g.add_node("fase2_consolidate_ajustes",     fase2_consolidate_ajustes)
    # Phase 3
    g.add_node("fase4_load_profile",            fase4_load_profile)
    g.add_node("fase3_load_obligaciones",       fase3_load_obligaciones)
    g.add_node("check_modelo_casillas",         check_modelo_casillas)
    # Phase 4
    g.add_node("review_concepto",               review_concepto)
    # Phase 5
    g.add_node("fase5_cruce_informativas",      fase5_cruce_informativas)
    # Phase 6
    g.add_node("fase6_analisis_sectorial",      fase6_analisis_sectorial)
    # Phase 7
    g.add_node("fase7_consolidar",              fase7_consolidar)
    g.add_node("fase7_render_informe",          fase7_render_informe)

    g.set_entry_point("fase1_cierre_contable")
    # 1 → load profile → 2 (fanned)
    g.add_edge("fase1_cierre_contable", "fase4_load_profile")
    g.add_conditional_edges("fase4_load_profile", fase2_ajustes_dispatch,
                              ["evaluate_ajuste_positivo", "evaluate_ajuste_negativo"])
    g.add_edge("evaluate_ajuste_positivo", "fase2_consolidate_ajustes")
    g.add_edge("evaluate_ajuste_negativo", "fase2_consolidate_ajustes")

    # 2 → 3
    g.add_edge("fase2_consolidate_ajustes", "fase3_load_obligaciones")
    g.add_conditional_edges("fase3_load_obligaciones", fase3_modelo_dispatch,
                              ["check_modelo_casillas"])

    # 3 → 4 (fanned)
    g.add_conditional_edges("check_modelo_casillas", fase4_concepto_dispatch,
                              ["review_concepto"])

    # 4 → 5 → 6 → 7 (each is a barrier)
    g.add_edge("review_concepto", "fase5_cruce_informativas")
    g.add_edge("fase5_cruce_informativas", "fase6_analisis_sectorial")
    g.add_edge("fase6_analisis_sectorial", "fase7_consolidar")
    g.add_edge("fase7_consolidar", "fase7_render_informe")
    g.add_edge("fase7_render_informe", END)

    return g


# ═════════════════════════════════════════════════════════════════════
# Tool entry — single call from Qwen / API / MCP
# ═════════════════════════════════════════════════════════════════════
async def run_tax_review(
    taxpayer_id: str,
    period_year: int,
    period_quarter: Optional[int] = None,
    audience: str = "autonomo",
    materiality_threshold_eur: float = 25.0,
    language: str = "es",
) -> dict:
    """Run the full 7-phase review. Returns {informe_md, informe_json}."""
    graph = build_tax_review_graph().compile()
    initial: TaxReviewState = {
        "taxpayer_id":              taxpayer_id,
        "period_year":              period_year,
        "period_quarter":           period_quarter,
        "audience":                 audience,
        "materiality_threshold_eur": materiality_threshold_eur,
        "language":                 language,
        "pgc_reconciliation":       [],
        "resultado_contable_eur":   0.0,
        "ajustes_positivos":        [],
        "ajustes_negativos":        [],
        "base_imponible_previa_eur": 0.0,
        "obligaciones_aplicables":  [],
        "casilla_checks":           [],
        "concepto_findings":        [],
        "informativas_loaded":      [],
        "cruce_findings":           [],
        "cnae_incentives":          [],
        "sectorial_findings":       [],
        "all_findings":             [],
        "findings_by_severidad":    {},
        "impacto_total_eur":        0.0,
        "informe_md":               None,
        "informe_json":             None,
    }
    final = await graph.ainvoke(initial, {"recursion_limit": 400})
    return {
        "informe_md":   final.get("informe_md"),
        "informe_json": final.get("informe_json"),
    }
