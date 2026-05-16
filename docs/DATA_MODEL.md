# Data model

**v0.1 locked 2026-05-14** (8 decisions) — descriptive corpus + lever +
taxpayer-fact label spaces.

**v0.2 patched 2026-05-14** (3 additions) — fitness for the actual goal:
ingest Holded + automatically find best deductions.

Change requires `record_decision(supersedes=...)` in HiveMind workspace=spain-tax.

---

## v0.1 lock — 8 decisions

### 1. Label hierarchy: super-label `:Norm` with sublabels by kind
Vector indexes attach to one label; we want one `embedding_law` index over
all law-domain docs regardless of kind. Sublabels (`:Norm:Ley`,
`:Norm:Sentencia`, etc.) stay for filtering.

### 2. Identity grammar (canonical_id keystone)

```
ES.LEY.35.2006[.art.27[.2[.b]]]   ES.RD.439.2007    ES.OM.HFP.1177.2024
ES.DGT.V0123.2024                  ES.TEAC.01234.2024
ES.STS.1234.2024.S3                ES.STSJ.MAD.0345.2024     ES.STC.0089.2024
ES.ICAC.CONS.BOICAC.123.4          ES.PGC.NV.4               ES.MAN.AEAT.RENTA.2024
ES.INFORMA.131234
PV.NF.{AVA|BIZ|GIP}.{num}.{year}   NAV.LF.{num}.{year}
EU.DIR.2006.112    EU.REG.952.2013    EU.STJUE.C.123.2024
LEVER.{tax}.{slug}
```

Cross-ref resolver: `schema/citation.py::parse_citation` round-trips.

### 3. Article granularity: artículo + apartado as nodes; letras as offsets
~3-5x more nodes than article-only, ~3x fewer than every-letra-is-a-node.

### 4. Bitemporal versioning at apartado level
- Stable id at law / article level
- **Versioned** at apartado level via `text_valid_from / text_valid_to`,
  `[:VERSION_OF]` to logical apartado, `[:AMENDED_BY]` to modifying instrument

### 5. Edge taxonomy (5 families + 2 in v0.1)
```
STRUCTURAL    HAS_LIBRO HAS_TITULO HAS_CAPITULO HAS_SECCION HAS_ARTICULO HAS_APARTADO
CITATION      CITES{kind,strength,span} RESOLVES
TEMPORAL      MODIFIES DEROGATES SUPERSEDES VERSION_OF AMENDED_BY
DOCTRINAL     FOLLOWS DISTINGUISHES OVERRULES UNIFIES_CRITERION
CROSS-DOMAIN  CONTABLE_PARA AFFECTS_BASE_IMPONIBLE AFFECTS_REGIME USES_FORM IMPLEMENTS
LEVER         GROUNDED_IN{role} DEFENDED_BY CONFLICTS_WITH REQUIRES ALTERNATIVE_TO STACKS_WITH
FACT          OWNED_BY IN_PERIOD CLAIMED_UNDER CLASSIFIED_AS SUPPORTED_BY CONTRADICTS APPLIED{at,period}
```

### 6. Classification axis (closed vocab)
taxes_touched / regimes_touched / accounting_topics / entity_types /
procedure_phases / forms_referenced + autonomo_relevance + accountant_relevance + binding_force.

### 7. Body storage in nodes (with int8 quantized embeddings)
Full `body_md` lives in the `:Norm` node; raw HTML/PDF stays in GCS at
`raw_uri`. Container ~7-9 GB at int8.

### 8. Two new label spaces — :Lever and :TaxpayerFact
- `:Lever` as node, not edge. Composes via lever-to-lever edges. Grounds
  in multiple :Norm via `[:GROUNDED_IN {role}]`. Defended by doctrine via
  `[:DEFENDED_BY]`.
- `:TaxpayerFact` per-tenant via FalkorDB graph isolation
  (`spain_tax_<taxpayer_id>`).

---

## v0.2 patch — 3 additions for goal fitness

The goal: **ingest Holded → automatically find best deductions**. The audit
identified seven gap clusters; addressed by the additions below.

### 9. Ingest fidelity: line-level + payment + asset/vehicle/inmueble subfields

**New label space `:LineaFactura`** — one per invoice line. Holded invoices
carry multiple lines, each with its own VAT, category, quantity. Reclassifying
a single line is a real optimisation move; whole-invoice nodes lose this.

**Added to `:TaxpayerFact`:**
- `payment_status`, `paid_at`, `paid_amount_eur`, `payment_method` —
  **without these, criterio_caja cannot be simulated**
- `currency`, `amount_original`, `fx_rate_at_date` — multi-currency
- `serie_factura`, `numero_factura`, `factura_rectificativa`,
  `factura_recapitulativa`, `factura_simplificada`, `rectifies_factura_id`
- `iva_treatment` enum (PRORRATA_GENERAL | REVERSE_CHARGE | EXPORT | etc.)
  + `iva_recoverable_pct` for prorrata
- `counterparty_relationship` (independent | related_individual | related_entity | group)
  for operaciones vinculadas
- Asset-specific (`:Activo`): `valor_adquisicion`, `valor_residual`,
  `useful_life_years`, `amortization_method`, `accumulated_amortization_eur`,
  `in_service_at`, `disposed_at` — **without these, amortización acelerada
  PYMES cannot be simulated**
- Vehicle-specific (`:Vehiculo`): `matricula`, `tipo`, `combustible`,
  `uso_declarado_pct`, `co2_g_km`, `fecha_matriculacion`
- Inmueble-specific (`:Inmueble`): `referencia_catastral`, `m2_totales`,
  `m2_afectos`, `pct_afectacion`, `es_vivienda_habitual`, `uso_alquiler` —
  **without these, the 30% suministros lever cannot be simulated**
- Employee-specific (`:Empleado`): RETA-relevant fields

**Added to `:Taxpayer`:** `moved_to_ccaa_at`, `previous_ccaa` — mid-year
moves trigger pro-rata jurisdictional rules.

### 10. Lever evaluability + risk decomposition

**Added to `:Lever`:**
- `precondition_fn: str` — module-path to a pure predicate
  `(taxpayer, period_state, facts, today) -> PreconditionResult`. Lives in
  `services/lever_preconditions.py`. Property-tested.
- `evaluator_fn: str` — module-path to a pure Δ-calculator
  `(taxpayer, period_state, facts, tarifa, today) -> LeverImpact`.
  Lives in `services/lever_evaluators.py`. Property-tested.
  **Deterministic counterfactual arithmetic, NOT simulation** (per
  feedback_no_fake_simulation): no Monte Carlo, no probabilistic inputs,
  no sensitivity analysis. Just "if you applied this lever to your current
  facts, here's the Δ under these explicit assumptions."
- `precondition_kind` enum — UI grouping hint
- **Risk decomposition** (supersedes coarse `risk` enum for ranking):
  - `prob_challenge_pct`
  - `prob_losing_if_challenged_pct`
  - `cost_multiplier_if_lost`
  Expected value: `EV = Δquota × (1 - prob_challenge × prob_losing × cost_multiplier_if_lost / Δquota)`
  Coarse `risk` enum kept for UI labels.

**enumerate_levers in optimise_graph becomes fact-driven**: no longer just
filter by taxpayer-meta; walk facts → which levers' preconditions match.

### 11. Reference tables + period state + missed-deduction detection

**Five new node types:**

- **`:PeriodState`** — incrementally-maintained per (taxpayer, year, quarter).
  Carries totals, IVA position, IRPF marginal rate estimate, RETA tramo.
  Updated on fact ingest. Read by every lever evaluator.

- **`:CategoryMapping`** — per-tenant, override-capable mapping from source
  categories (Holded's `marketing` → PGC `627`). Confidence + `overridden_by_user`.

- **`:PGCAccount`** — Spanish chart of accounts reference table. Edges to
  `:Norm:Apartado` via `[:DEDUCTIBLE_UNDER]` make "is account 629 deductible
  under IRPF art 30?" a one-hop query. Loaded once into corpus from RD 1514/2007.

- **`:Tarifa`** — IRPF tramos per (year, ccaa). Statal half + autonómico half.
  Without this, evaluators can't translate Δbase → Δquota. Sourced from BOE
  (statal) + each CCAA boletín (autonómico).

- **`:Form`** — modelo (036/100/130/303/720/etc.) per year, with `:Casilla`
  sub-records edged to governing `:Norm:Apartado`. Lets the synthesizer
  surface "report this in casilla 187 of modelo 130 for 2024".

**New edge `[:ELIGIBLE_FOR]`** (fact|linea → norm) — what it COULD be
claimed under. `[:CLAIMED_UNDER]` becomes a subset. Missed-deduction
detection is then one Cypher query:
```cypher
MATCH (f:TaxpayerFact)-[:ELIGIBLE_FOR]->(n)
WHERE NOT (f)-[:CLAIMED_UNDER]->(n)
  AND f.taxpayer_id = $tid AND f.period_year = $year
RETURN n, count(f) AS unclaimed_facts
```

**Added to `:Norm` (for :Consulta / :Sentencia)**:
- `factual_summary` — extracted Hechos / Antecedentes section
- `embedding_facts` (1024 int8) — separate vector index for fact-to-doctrine
  matching. Given a taxpayer's facts, find the consulta whose questioner had
  the most similar facts.

**New vector index** `:Norm.embedding_facts` (cosine) added to DDL.

---

## Per-goal-step fitness after v0.2

| # | Step | Before patch | After v0.2 |
|---|---|---|---|
| 1 | Ingest Holded | partial | **fit** (line-level, payment, asset/vehicle/inmueble) |
| 2 | Translate | gap | **fit** (CategoryMapping per-tenant, IVA treatment vocab, related-party flag) |
| 3 | Find levers | partial | **fit** (precondition_fn, fact-driven enumeration) |
| 4 | Find missed deductions | gap | **fit** (`[:ELIGIBLE_FOR]` edge) |
| 5 | Quantify Δ | gap | **fit** (PeriodState, Tarifa, evaluator_fn) |
| 6 | Defend | partial | **fit** (factual_summary + embedding_facts → precedent similarity) |
| 7 | Surface | partial | **fit** (Form/Casilla mapping + deadlines service) |

---

## Appendix: example MERGE

See `schema/ddl.cypher` for the runtime DDL and the new constraints +
indexes for `:LineaFactura`, `:PeriodState`, `:CategoryMapping`,
`:PGCAccount`, `:Tarifa`, `:Form`.
