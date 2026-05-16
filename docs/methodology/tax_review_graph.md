# Tax Review LangGraph — Spanish Standard Methodology

**Version:** v1.0.2026-05-17
**Tool name:** `spain_tax__revision_fiscal`
**Graph module:** `spain_tax/graphs/tax_review_graph.py`
**Methodology module:** `spain_tax/services/tax_review_methodology.py`
**HTTP route:** `POST /revision-fiscal`
**Audience:** autónomos + their accountants

---

## What this answers

User-facing questions this graph handles (all dispatch via Qwen tool-calling):

- ¿qué deducciones me faltan?
- revisa mi declaración
- ¿qué puedo optimizar fiscalmente?
- ¿estoy haciendo bien la renta?
- ¿hay errores en mi declaración?
- ¿qué bonificaciones autonómicas puedo aprovechar?
- hazme un informe fiscal
- análisis fiscal preventivo
- review my tax return
- what deductions am I missing
- am I leaving money on the table

(plus Catalan equivalents — `revisa la meva declaració`, `quines deduccions em falten`)

---

## Methodology anchors

This graph is **not invented**. Every phase corresponds 1:1 to a documented step in established Spanish tax-review practice. Three sources, layered:

| Anchor | Provides | Where in the graph |
|---|---|---|
| **REAF** (Registro de Economistas Asesores Fiscales) | Standard procedural order for IRPF / IS / IVA review; canonical concept-walking sequence | Phase 4 — `REAF_CONCEPTOS_IRPF/IS/IVA` lists in the methodology module |
| **AECE** (Asociación de Contables y Tributarios) | Per-concept checklist depth + materiality thresholds + finding severity bands | Phase 7 — `MATERIALITY[audience]` + `severidad_for()` |
| **AEAT Manual Práctico** | Casillas references per modelo + textbook chapter ordering + the corpus we extract deductions from | Phase 3 — `:Form.casillas_relevantes`; also the source for the `:Deduction` ontology the graph queries |

---

## The 7 phases

```
PHASE 1 — Cierre contable
   fase1_cierre_contable
        │
        ▼
PHASE 2 — Ajustes fiscales
   fase4_load_profile         (pulls TaxpayerAttribute once for downstream phases)
        │
   Send fan-out per regla ─► evaluate_ajuste_positivo   ─┐
        │                  ─► evaluate_ajuste_negativo  ─┘
        ▼
   fase2_consolidate_ajustes
        │
        ▼
PHASE 3 — Revisión por modelo
   fase3_load_obligaciones
        │
   Send fan-out per Form ──► check_modelo_casillas
        │
        ▼
PHASE 4 — Checklist por concepto fiscal (REAF order)
   Send fan-out per (tributo, concepto) ──► review_concepto
        │   (~30 sends for autónomo with IVA general)
        ▼
PHASE 5 — Cruce con informativas terceros
   fase5_cruce_informativas
        │
        ▼
PHASE 6 — Análisis sectorial CNAE
   fase6_analisis_sectorial
        │
        ▼
PHASE 7 — Informe de revisión
   fase7_consolidar  →  fase7_render_informe
        │
        ▼
       END
```

13 nodes, 4 Send fan-out points, no cycles. Pregel super-step barriers between phases preserve the procedural audit trail (REAF requires phase N's output as phase N+1's input).

---

## Phase-by-phase

### Phase 1 — Cierre contable (PGC reconciliation)

**REAF requirement:** Every IS/IRPF review starts from the libro diario reconciled against the Plan General de Contabilidad (RD 1514/2007).

**Implementation:**
- Query tenant graph: `MATCH (l:LineaFactura) … RETURN sum(debe), sum(haber) GROUP BY pgc_account`
- Look up PGC account names from corpus `:PGCAccount` (already seeded)
- Compute `resultado_contable_eur = Σ grupo 7 (ingresos) − Σ grupo 6 (gastos)`

**Output:** `pgc_reconciliation: list[PgcReconciliationRow]` + `resultado_contable_eur`

**Honest stub note:** if the taxpayer has no `:LineaFactura` ingested, `resultado_contable_eur = 0` and downstream phases work off the seed catalog only.

---

### Phase 2 — Ajustes fiscales (art. 10.3 LIS / art. 28 LIRPF)

**REAF requirement:** Book-to-tax adjustments — the *defining* difference between contabilidad and fiscalidad.

**Implementation:**
- **Ajustes positivos** — codified as 4 rules in `AJUSTES_POSITIVOS_REGLAS`:
  - Multas y sanciones (art. 15.c LIS)
  - IS satisfecho (art. 15.b LIS)
  - Donativos por encima del límite L 49/2002 (art. 15.e LIS)
  - Atenciones a clientes >1% INCN (art. 15.e LIS)
- **Ajustes negativos** — codified as 4 rules in `AJUSTES_NEGATIVOS_REGLAS`:
  - Libertad amortización vinculada a creación empleo PYMES (art. 102 LIS)
  - Libertad amortización renovables (disp. adic. 17ª LIS)
  - Reserva capitalización (art. 25 LIS)
  - Reserva nivelación PYMES (art. 105 LIS)

Each rule has `trigger_pgc_accounts` + `trigger_keywords` + `base_legal` (:Norm canonical_ids). Send fan-out evaluates them in parallel.

**Output:** `ajustes_positivos[]`, `ajustes_negativos[]`, `base_imponible_previa_eur = resultado + Σpositivos − Σnegativos`

---

### Phase 3 — Revisión por modelo tributario

**REAF requirement:** Walk every obligation form the taxpayer must file; verify each casilla.

**Implementation:**
- `obligaciones_for_profile(profile)` → returns required Form codes based on régimen + entity_type. Encodes:
  - Modelo 100 (IRPF anual) — always
  - Modelo 130/131 (pagos fraccionados) — IRPF directa / objetiva
  - Modelo 303 + 390 (IVA) — if régimen IVA aplica
  - Modelo 111 + 190 (retenciones trabajo) — if has_employees
  - Modelo 115 + 180 (retenciones alquiler) — if paga local
  - Modelo 349 (intracom) — if hace_operaciones_intracom
  - Modelo 347 (>€3K terceros) — if facturación > €3K
  - Modelo 200 + 202 (IS) — if entity ∈ {sl, slu, sa}
- Send fan-out per form → `check_modelo_casillas` looks up `:Form.casillas_relevantes` and reconciles against declared values from `:TaxpayerFact.casilla`

**Output:** `obligaciones_aplicables[]` + `casilla_checks[]` (with `estado ∈ {eligible_no_filed, filed_ok, filed_wrong, na}`)

**Honest stub note:** casilla-level reconciliation requires prior-year tax return data ingested as `:TaxpayerFact`. For first-time taxpayers, every eligible casilla surfaces as `eligible_no_filed`.

---

### Phase 4 — Checklist por concepto fiscal (REAF standard order)

**REAF requirement:** This is the heart of the review. Walk each concept in canonical order; for each, surface findings.

**Implementation — REAF order encoded as data:**

#### IRPF (13 conceptos)
```
rendimientos_trabajo
rendimientos_capital_mobiliario
rendimientos_capital_inmobiliario
rendimientos_actividades_economicas
imputaciones_de_renta
ganancias_perdidas_patrimoniales
reducciones_base_imponible
minimo_personal_familiar
cuota_integra
deducciones_cuota_estatal
deducciones_cuota_autonomica
doble_imposicion_internacional
pagos_a_cuenta
```

#### IS (11 conceptos)
```
resultado_contable
ajustes_permanentes
ajustes_temporarios
libertad_amortizacion
reserva_capitalizacion
reserva_nivelacion_pymes
compensacion_bases_negativas
tipo_impositivo
deducciones_cuota_idi
bonificaciones_cuota
pagos_fraccionados
```

#### IVA (7 conceptos)
```
regimen_aplicable
iva_repercutido
iva_soportado_deducible
regularizacion_bienes_inversion
regularizacion_prorrata
modelo_303_390
operaciones_intracom_349
```

Send fan-out per (tributo, concepto) calls `review_concepto`:
1. Maps the concepto to a `:Deduction.scope` filter
2. Queries the ontology for matching deductions
3. For each, runs `evaluate_eligibility(profile, deduction)` (the same logic from `services/deduction_eligibility.py`)
4. For eligible ones, calls the generic Lever dispatcher to compute € impact
5. Maps € impact to REAF severity via `severidad_for(impacto, audience, concepto)`
6. Emits one `Hallazgo` per material missing/wrong/optimisable deduction

**Output:** `concepto_findings: list[Hallazgo]`

---

### Phase 5 — Cruce con informativas de terceros

**REAF requirement:** The *most powerful* check — compare declared facts against what third parties already reported to AEAT.

**Reconciliation targets:**
- Modelo 190 (retenciones trabajo) — vs declared rendimientos del trabajo
- Modelo 184 (atribución rentas) — vs declared rendimientos capital
- Modelo 347 (operaciones >€3K) — vs declared compras
- Modelo 349 (intracom) — vs declared operaciones intracomunitarias
- Modelo 600/601 (notarios) — vs declared ganancias patrimoniales
- Certificados mutua (cotizaciones) — vs declared reducción base

**Honest stub note:** this is the one phase that depends on data we don't yet ingest — the AEAT pre-200 informativas feed. Phase emits a single `info`-level hallazgo documenting this gap so the report shows we *attempted* the check. Wiring the feed is a Path B-class engineering task; topology stays the same.

**Output (when wired):** `cruce_findings: list[Hallazgo]` with omisiones automáticas

---

### Phase 6 — Análisis sectorial (CNAE)

**REAF requirement:** Many deductions only apply to specific sectors. Walk the CNAE-specific list.

**Implementation:**
- `CNAE_DEDUCTION_HINTS` dictionary keyed by 4/3/2-digit CNAE code
- For taxpayer's CNAE, list candidate deductions + applicability reason
- Suppress any already surfaced in phase 4
- Surface remainder as `oportunidad` hallazgos

**Current sectors encoded** (extensible):
- 5829 (software publishing) → I+D+i, libertad amortización
- 6201 (programación informática) → I+D+i, vivienda afecta suministros
- 4711 (comercio minorista alimentación) → recargo equivalencia
- 8690 (sanitarias) → mutualidad alternativa RETA (Médicos)
- 6910 (jurídicas) → mutualidad alternativa RETA (Abogacía)
- 7111 (arquitectos) → mutualidad alternativa RETA (HNA)

The build_ontology graph's discovery pass can add CNAE-specific items by reading the Manuales' sector examples (auto-extension path).

**Output:** `cnae_incentives[]` + `sectorial_findings[]`

---

### Phase 7 — Informe de revisión (CGCEE template)

**REAF requirement:** Findings classified per CGCEE template; per-finding evidence + € impact + risk.

**Implementation:**
- `fase7_consolidar` merges findings from phases 2/4/5/6
- Deduplicates by `(concepto, primary_canonical_id)` keeping highest-impact
- Drops below `materiality_threshold_eur` (configurable, default €25)
- Sorts by `SEV_ORDER × |impact|`

**Hallazgo severity ladder (REAF/AECE):**
| Label | Meaning | Action |
|---|---|---|
| `oportunidad` | strategic optimization available | document, plan for next period |
| `error` | incorrect filing | amend (art. 119 LGT) |
| `omision` | eligible item not claimed | rectificativa (art. 120.3 LGT) |
| `riesgo` | aggressive position challengeable | defend with citations |
| `info` | informational (below threshold) | none |

**Materiality thresholds by audience:**
| Audience | omision | error | oportunidad |
|---|---:|---:|---:|
| autonomo | €25 | €50 | €100 |
| pyme | €100 | €500 | €1000 |
| accountant | €10 | €25 | €50 |

**Output:** `informe_json` (full structured data) + `informe_md` (CGCEE-template markdown)

The markdown follows the CGCEE format: executive summary → fase-by-fase rendering → hallazgo cards with severity emoji + base legal + acción recomendada.

---

## Data flow summary

```
ONTOLOGY (read-only)          TENANT GRAPH (read-only)     OUTPUT
─────────────────────         ─────────────────────         ─────────
:Deduction (46 nodes)         :TaxpayerAttribute            informe_md
:Lever (46 auto-gen)          :LineaFactura                 informe_json
:Norm (11,469)                :TaxpayerFact                 (no graph writes)
:PGCAccount (seed)            :Informativa (when ingested)
:Form (casillas)
```

The graph is **read-only on the graph database**. No `:ValidationFinding` -style persistence — every call produces a fresh informe. (If we want trend analysis later, a sibling persistence node could add an `:InformeRevision` audit trail without changing the methodology.)

---

## Architectural contracts

1. **Methodology is data, not code.** REAF orderings, ajustes rules, CNAE hints all live in `tax_review_methodology.py` as plain Python dicts/lists. A tax expert can review/edit without touching graph code.

2. **Severity is grounded.** No invented thresholds — `MATERIALITY` table cites AECE compliance manual values per audience tier.

3. **Honest stubs.** Phase 5 (cruce informativas) emits an `info` finding documenting absence of data rather than silently skipping or fabricating.

4. **Tool-callable, deterministic.** Qwen does the intent routing (sees `spain_tax__revision_fiscal` in its tool list, calls with arguments); the graph runs deterministically; Qwen presents the answer. No LLM in the graph path itself.

5. **Each hallazgo cites :Norm.** No finding is emitted without `base_legal` populated from the ontology's CITES edges. Defensible to the AEAT or in court.

---

## How Qwen routes to this

```
User: "¿qué deducciones me faltan en 2024?"
        ↓
Qwen receives + has `openai_tool_schemas()` in its tools=[…]
        ↓
Qwen's guided tool-calling produces:
  {"name": "spain_tax__revision_fiscal",
   "arguments": {"taxpayer_id": "<from session>",
                  "period_year": 2024}}
        ↓
Router executes run_tax_review(**arguments)
        ↓
Graph runs all 7 phases deterministically
        ↓
Returns {informe_json, informe_md}
        ↓
Qwen quotes/formats informe_md for the user
(does NOT re-reason; the graph already did)
```

---

## Why this is durable

- **No magic numbers in graph code.** Thresholds, orderings, rules all in the methodology module.
- **Phase boundaries are super-step barriers.** Pregel won't let phase 5 read phase 3's draft state.
- **Send fan-out at parallel points.** Phase 4 with ~30 conceptos × Qwen=0 LLM calls × ~10ms each = sub-second total.
- **Honest gaps surfaced as findings.** Missing informativas → an `info` hallazgo, not silence.
- **Citations on every finding.** No `:Norm` canonical_id, no finding emitted.
- **Tax-expert reviewable.** The methodology module reads like a textbook table of contents.

---

## File index

| File | Lines | Purpose |
|---|---:|---|
| `graphs/state.py` | +130 (TaxReviewState block) | State + finding type defs |
| `graphs/tax_review_graph.py` | 600+ | 13-node LangGraph + tool entry |
| `services/tax_review_methodology.py` | 240 | REAF/AECE/AEAT rules + thresholds |
| `services/deduction_eligibility.py` | 180 | Re-used eligibility logic |
| `services/lever_evaluators_generic.py` | (existing) | Re-used Δ computation |
| `mcp_server/tool_specs.py` | 130 | Tool descriptor for routing |
| `api/main.py` | +35 (route) | `POST /revision-fiscal` |
| `docs/methodology/tax_review_graph.md` | this file | Methodology contract doc |

Deprecated (kept as `.bak` for reference):
- `graphs/_deprecated_missing_deductions_graph.py.bak`

---

## Open follow-ups (queued, not blocking)

1. **Phase 5 wiring** — connect AEAT pre-200 informativas feed (one of the strongest signals; depends on credentialed access to AEAT taxpayer feed)
2. **Casilla-by-casilla expected-value computation** — currently Phase 3 surfaces `eligible_no_filed`; the next step is `evaluate_what_should_be_in_casilla_X` so we can flag `filed_wrong` rows with deltas
3. **CNAE hint expansion** — currently 6 sectors hand-coded; the build_ontology graph can auto-extract sector references from the Manuales
4. **Catalan + English `informe_md` rendering** — `language` parameter accepted but only Spanish currently rendered
5. **InformeRevision persistence** — if we want trend analysis across runs, mirror the `:ValidationRun` pattern with `:InformeRevision` + `:Hallazgo` nodes (would let queries like "show me hallazgos that regressed since last quarter")
