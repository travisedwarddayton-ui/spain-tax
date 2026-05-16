"""Spanish tax-review methodology encoded as executable rules.

Three anchors, layered:

  REAF (Registro de Economistas Asesores Fiscales)
      → review_order_concepto_fiscal — the textbook walking order
      → ajustes_fiscales_reglas — the canonical positive/negative adjustments

  AECE (Asociación de Contables y Tributarios)
      → checklist_per_concepto — the per-concept must-check items
      → materiality_thresholds — what counts as a finding vs noise

  AEAT Manual Práctico
      → modelo_casillas — for each Form, which casillas the review
        must walk

This module is DATA + pure FUNCTIONS — no graph I/O. The
tax_review_graph nodes invoke these functions; output goes into
TaxReviewState. Keeps the methodology auditable as code that maps
1:1 to documented practice.
"""

from __future__ import annotations
from typing import Optional


# ─────────────────────────────────────────────────────────────────────
# REAF — checklist order for IRPF review
# Reference: REAF "Guía Profesional del IRPF — temporada de Renta"
# Each concept is the title of a chapter in the textbook walk.
# ─────────────────────────────────────────────────────────────────────
REAF_CONCEPTOS_IRPF = [
    # phase, concepto, AEAT-manual chapter (rough)
    ("rendimientos",       "rendimientos_trabajo",
        "Rendimientos del trabajo (art. 17 LIRPF) — incluye reducciones art. 18, 19, 20"),
    ("rendimientos",       "rendimientos_capital_mobiliario",
        "Rendimientos del capital mobiliario (art. 25-26 LIRPF)"),
    ("rendimientos",       "rendimientos_capital_inmobiliario",
        "Rendimientos del capital inmobiliario (art. 22-24 LIRPF)"),
    ("rendimientos",       "rendimientos_actividades_economicas",
        "Rendimientos de actividades económicas (art. 27-32 LIRPF) — estimación directa, simplif., objetiva"),
    ("rendimientos",       "imputaciones_de_renta",
        "Imputaciones de renta (art. 85-91 LIRPF)"),
    ("rendimientos",       "ganancias_perdidas_patrimoniales",
        "Ganancias y pérdidas patrimoniales (art. 33-37 LIRPF)"),
    ("base",               "reducciones_base_imponible",
        "Reducciones en base imponible — planes pensiones (art. 51-53), pensión compensatoria (art. 55), mutualidad alternativa"),
    ("base",               "minimo_personal_familiar",
        "Mínimos personales y familiares (art. 56-61 LIRPF)"),
    ("cuota",              "cuota_integra",
        "Cuota íntegra estatal y autonómica — escalas art. 63-65"),
    ("cuota",              "deducciones_cuota_estatal",
        "Deducciones en cuota estatal (art. 67-81bis LIRPF + L 49/2002 donativos)"),
    ("cuota",              "deducciones_cuota_autonomica",
        "Deducciones autonómicas (cada CCAA su normativa)"),
    ("cuota",              "doble_imposicion_internacional",
        "Deducción por doble imposición internacional (art. 80 LIRPF)"),
    ("pagos",              "pagos_a_cuenta",
        "Retenciones, ingresos a cuenta y pagos fraccionados (modelos 111/115/130/131)"),
]


REAF_CONCEPTOS_IS = [
    ("rendimientos",       "resultado_contable",
        "Resultado contable como punto de partida (art. 10.3 LIS)"),
    ("ajustes",            "ajustes_permanentes",
        "Ajustes permanentes positivos (gastos no deducibles art. 15 LIS)"),
    ("ajustes",            "ajustes_temporarios",
        "Ajustes temporarios (amortizaciones, provisiones)"),
    ("ajustes",            "libertad_amortizacion",
        "Libertad de amortización (art. 102 LIS, disp. adic. 17ª)"),
    ("base",               "reserva_capitalizacion",
        "Reserva de capitalización (art. 25 LIS)"),
    ("base",               "reserva_nivelacion_pymes",
        "Reserva de nivelación PYMES (art. 105 LIS)"),
    ("base",               "compensacion_bases_negativas",
        "Compensación de bases imponibles negativas (art. 26 LIS)"),
    ("cuota",              "tipo_impositivo",
        "Tipo impositivo aplicable (art. 29 LIS) — incl. tipo reducido nueva creación"),
    ("cuota",              "deducciones_cuota_idi",
        "Deducciones I+D+i (art. 35 LIS) y otras de cuota (art. 36-39)"),
    ("cuota",              "bonificaciones_cuota",
        "Bonificaciones en cuota (art. 33-34 LIS)"),
    ("pagos",              "pagos_fraccionados",
        "Pagos fraccionados (art. 40 LIS — modelo 202)"),
]


REAF_CONCEPTOS_IVA = [
    ("regimen",            "regimen_aplicable",
        "Régimen aplicable (general | simplificado | criterio caja | recargo equiv. | REBU)"),
    ("repercutido",        "iva_repercutido",
        "Cuotas devengadas — verificar tipo aplicado (4%, 10%, 21%)"),
    ("soportado",          "iva_soportado_deducible",
        "Deducción de cuotas soportadas (art. 92-114 LIVA) — prorrata"),
    ("regularizacion",     "regularizacion_bienes_inversion",
        "Regularización de bienes de inversión (art. 107-110 LIVA)"),
    ("regularizacion",     "regularizacion_prorrata",
        "Regularización por prorrata definitiva (art. 105 LIVA)"),
    ("modelos",            "modelo_303_390",
        "Conciliación 303 trimestrales con resumen anual 390"),
    ("intracom",           "operaciones_intracom_349",
        "Operaciones intracomunitarias (modelo 349)"),
]


# ─────────────────────────────────────────────────────────────────────
# Ajustes fiscales canonical rules
# Reference: art. 15 LIS (gastos no deducibles) + art. 28 LIRPF
# Each rule: detect from PGC reconciliation; emit AjusteFiscal
# ─────────────────────────────────────────────────────────────────────
AJUSTES_POSITIVOS_REGLAS: list[dict] = [
    {
        "canonical_id": "ajuste.gasto_no_deducible.multas_sanciones",
        "trigger_pgc_accounts": ["678"],                  # gastos excepcionales
        "trigger_keywords":     ["multa", "sanción", "sancion", "recargo"],
        "descripcion_es":       "Multas y sanciones tributarias o penales (art. 15.c LIS)",
        "base_legal":           ["ES.LEY.27.2014.art.15"],
        "concepto_fiscal":      "gasto_no_deducible",
        "tipo":                 "permanente",
    },
    {
        "canonical_id": "ajuste.gasto_no_deducible.is_satisfecho",
        "trigger_pgc_accounts": ["630", "6300"],
        "trigger_keywords":     ["impuesto sociedades", "IS satisfecho"],
        "descripcion_es":       "Impuesto sobre Sociedades satisfecho (art. 15.b LIS)",
        "base_legal":           ["ES.LEY.27.2014.art.15"],
        "concepto_fiscal":      "gasto_no_deducible",
        "tipo":                 "permanente",
    },
    {
        "canonical_id": "ajuste.gasto_no_deducible.donativos_excesivos",
        "trigger_pgc_accounts": ["678", "658"],
        "trigger_keywords":     ["donativo", "donación", "donacion"],
        "descripcion_es":       "Donativos por encima del límite L 49/2002 (no deducibles, sólo elegibles para deducción cuota)",
        "base_legal":           ["ES.LEY.27.2014.art.15", "ES.LEY.49.2002.art.20"],
        "concepto_fiscal":      "gasto_no_deducible",
        "tipo":                 "permanente",
    },
    {
        "canonical_id": "ajuste.gasto_no_deducible.atenciones_clientes_exceso",
        "trigger_pgc_accounts": ["627"],
        "trigger_keywords":     ["atención", "atencion", "regalo"],
        "descripcion_es":       "Atenciones a clientes por encima del 1% de la cifra de negocios (art. 15.e LIS)",
        "base_legal":           ["ES.LEY.27.2014.art.15"],
        "concepto_fiscal":      "gasto_no_deducible_parcial",
        "tipo":                 "permanente",
    },
]


AJUSTES_NEGATIVOS_REGLAS: list[dict] = [
    {
        "canonical_id":   "ajuste.libertad_amortizacion.creacion_empleo",
        "deduction_ref":  "Deduction.IRPF.Actividad.Estatal.libertad_amortizacion_pymes",
        "descripcion_es": "Libertad de amortización vinculada a creación de empleo (PYMES) — art. 102 LIS",
        "base_legal":     ["ES.LEY.27.2014.art.102"],
        "concepto_fiscal": "libertad_amortizacion",
        "tipo":           "temporario",
        "requires_attrs": ["has_employees", "employee_count"],
    },
    {
        "canonical_id":   "ajuste.libertad_amortizacion.renovables",
        "deduction_ref":  "Deduction.IS.Cuota.libertad_amortizacion_inversiones_renovables",
        "descripcion_es": "Libertad de amortización inversiones renovables (disp. adic. 17ª LIS, 2023-24)",
        "base_legal":     ["ES.LEY.27.2014.disp.adic.17ª"],
        "concepto_fiscal": "libertad_amortizacion",
        "tipo":           "temporario",
        "requires_attrs": [],
    },
    {
        "canonical_id":   "ajuste.reserva_capitalizacion",
        "deduction_ref":  "Deduction.IS.Base.reserva_capitalizacion",
        "descripcion_es": "Reserva de capitalización — 10% incremento FFPP (art. 25 LIS)",
        "base_legal":     ["ES.LEY.27.2014.art.25"],
        "concepto_fiscal": "reduccion_base_imponible",
        "tipo":           "permanente",
        "requires_attrs": ["entity_type"],
        "applies_to_entities": ["sl", "slu", "sa"],
    },
    {
        "canonical_id":   "ajuste.reserva_nivelacion_pymes",
        "deduction_ref":  "Deduction.IS.Base.reserva_nivelacion_pymes",
        "descripcion_es": "Reserva de nivelación PYMES — 10% BI hasta €1M (art. 105 LIS)",
        "base_legal":     ["ES.LEY.27.2014.art.105"],
        "concepto_fiscal": "reduccion_base_imponible",
        "tipo":           "temporario",
        "requires_attrs": ["entity_type", "facturacion_anual_eur"],
        "applies_to_entities": ["sl", "slu", "sa"],
    },
]


# ─────────────────────────────────────────────────────────────────────
# Obligaciones tributarias — which forms apply per perfil
# Reference: AEAT obligaciones tributarias por modalidad
# ─────────────────────────────────────────────────────────────────────
def obligaciones_for_profile(profile: dict) -> list[str]:
    """Return the list of Form codes the taxpayer must file given their
    profile (regimen + entity)."""
    forms: set[str] = set()
    regimen_irpf = profile.get("regimen_irpf")
    regimen_iva  = profile.get("regimen_iva")
    entity       = profile.get("entity_type")

    # IRPF — everyone files 100 (anual)
    forms.add("100")
    # Pagos fraccionados
    if regimen_irpf in {"estim_directa", "estim_directa_simplif"}:
        forms.add("130")
    elif regimen_irpf == "estim_objetiva":
        forms.add("131")

    # IVA — depends on régimen
    if regimen_iva in {"general", "criterio_caja"}:
        forms.add("303"); forms.add("390")
    elif regimen_iva == "simplificado":
        forms.add("303"); forms.add("390")
    # recargo_equivalencia → no 303 filing required

    # Retenciones a terceros (autónomos con empleados o pagos profesionales)
    if profile.get("has_employees"):
        forms.add("111"); forms.add("190")
    # Alquiler local de negocio
    if profile.get("paga_alquiler_local_negocio"):
        forms.add("115"); forms.add("180")

    # Operaciones intracomunitarias
    if profile.get("hace_operaciones_intracom"):
        forms.add("349")

    # Operaciones >€3K terceros
    if profile.get("facturacion_anual_eur") and profile["facturacion_anual_eur"] > 3000:
        forms.add("347")

    # IS — sociedades
    if entity in {"sl", "slu", "sa"}:
        forms.add("200")     # IS anual
        forms.add("202")     # pagos fraccionados

    return sorted(forms)


# ─────────────────────────────────────────────────────────────────────
# CNAE-specific deductions (a starting bedrock; the build graph can
# discover more)
# ─────────────────────────────────────────────────────────────────────
CNAE_DEDUCTION_HINTS: dict[str, list[tuple[str, str]]] = {
    # (deduction_canonical_id, applicability_reason)
    "5829": [                                # software publishing
        ("Deduction.IS.Cuota.id_i",
            "I+D+i típico para desarrollo software"),
        ("Deduction.IRPF.Actividad.Estatal.libertad_amortizacion_pymes",
            "Inmovilizado nuevo (servidores, equipos)"),
    ],
    "4711": [                                # comercio minorista alimentación
        ("Deduction.IVA.Regimen.recargo_equivalencia",
            "Régimen obligatorio para minoristas persona física"),
    ],
    "6201": [                                # programación informática
        ("Deduction.IS.Cuota.id_i",
            "I+D+i típico para servicios software"),
        ("Deduction.IRPF.Actividad.Estatal.vivienda_afecta_suministros",
            "Trabajo desde casa común en el sector"),
    ],
    "8690": [                                # actividades sanitarias
        ("Deduction.IRPF.Base.Estatal.mutualidad_alternativa_reta",
            "Médicos pueden optar por Mutual Médica vs RETA"),
    ],
    "6910": [                                # actividades jurídicas
        ("Deduction.IRPF.Base.Estatal.mutualidad_alternativa_reta",
            "Abogados pueden optar por Mutualidad Abogacía vs RETA"),
    ],
    "7111": [                                # arquitectos
        ("Deduction.IRPF.Base.Estatal.mutualidad_alternativa_reta",
            "Arquitectos pueden optar por HNA Mutualidad vs RETA"),
    ],
    # ... extend per sector. The build_ontology graph's discovery pass
    # can also add CNAE-specific items by reading the Manuales' sector
    # examples.
}


# ─────────────────────────────────────────────────────────────────────
# Materiality thresholds (AECE compliance manual)
# ─────────────────────────────────────────────────────────────────────
MATERIALITY = {
    "autonomo":   {"omision": 25.0,  "error": 50.0,   "oportunidad": 100.0},
    "pyme":       {"omision": 100.0, "error": 500.0,  "oportunidad": 1000.0},
    "accountant": {"omision": 10.0,  "error": 25.0,   "oportunidad": 50.0},
}


def severidad_for(impacto_eur: float, audience: str,
                     concepto: str) -> str:
    """Map € impact to a REAF severity bucket given audience.
    accountants want sharper thresholds; autónomos want the user-friendly version."""
    tier = MATERIALITY.get(audience, MATERIALITY["autonomo"])
    abs_i = abs(impacto_eur)
    if abs_i < tier["omision"]:
        return "info"
    if abs_i < tier["error"]:
        return "omision"
    if abs_i < tier["oportunidad"]:
        return "error"
    return "oportunidad"
