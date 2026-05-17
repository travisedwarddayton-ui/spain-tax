# Spain-Tax Ontology — FalkorDB DDL (live, complete-inspection view)

**Snapshot:** 2026-05-17, FalkorDB graph `spain_tax_corpus`
**Source of truth:** `src/spain_tax/schema/ddl.cypher` (applied via `scripts/apply_ddl.py`)
**Live verification:** `CALL db.indexes() / db.labels()` queried at snapshot time

The ontology has **3 layers**:

```
LEGAL LAYER  ──►  :Norm + sub-articles  +  citation graph
                  (the law itself)

ONTOLOGY LAYER  ──►  :Deduction + :Category + :TaxpayerAttribute
                     (claimable items, their grouping, what triggers them)

OPERATIONAL LAYER  ──►  :Lever + evaluator dispatcher
                        (executable code that computes Δ€)
```

Plus a runtime layer (`:TaxpayerFact`, `:LineaFactura`, `:PeriodState`)
that's per-tenant — separate database namespace, not part of the
ontology proper.

Plus an audit layer (`:ValidationRun`, `:ValidationFinding`, `:FetchEvent`)
that records system behaviour over time.

---

## Node label inventory (live in graph)

| Label | Layer | Index count | Purpose |
|---|---|---:|---|
| `Norm` | legal | 19 (incl. 3 vector + 2 fulltext) | The atomic legal unit — a law, article, disposición, reglamento |
| `Apartado` `Articulo` `Ley` `Orden` `RDLeg` `Reglamento` `Resolucion` `Consulta` | legal | (sub-labels of :Norm) | Sub-typing of :Norm by kind |
| `Deduction` | ontology | 10 (incl. 2 fulltext) | Claimable items (this is THE ontology) |
| `TaxpayerAttribute` | ontology | 1 | Wizard-collected slugs that trigger eligibility |
| `Category` | ontology | 3 | Hierarchical taxonomy grouping for retrieval |
| `Lever` | operational | 12 (incl. 2 fulltext + 1 vector) | Auto-generated executable evaluators |
| `Form` | operational | 3 | Tax forms (modelos) with casillas |
| `Tarifa` | operational | 3 | IRPF tarifa schedules per year + CCAA |
| `PGCAccount` | operational | 3 | Plan General Contable chart |
| `PdfDoc` | corpus | 9 (incl. 2 fulltext + 2 vector) | Source PDFs ingested by crawler |
| `Actor` | corpus | — | Publishers (BOE, AEAT, DGT, …) |
| `TaxpayerFact` `LineaFactura` `PeriodState` `CategoryMapping` | runtime | 11 + 4 + 1 + 2 | Per-tenant facts; separate DB per tenant |
| `FetchEvent` | audit | 9 | Crawler provenance |
| `ValidationRun` `ValidationFinding` | audit | 3 + 5 | Validation harness output (graded F→A trajectory) |

---

## :Deduction — the heart of the ontology

```cypher
// ── Indexes ─────────────────────────────────────────────────────
CREATE INDEX FOR (d:Deduction) ON (d.canonical_id);
CREATE INDEX FOR (d:Deduction) ON (d.tax);
CREATE INDEX FOR (d:Deduction) ON (d.scope);
CREATE INDEX FOR (d:Deduction) ON (d.formula_type);
CREATE INDEX FOR (d:Deduction) ON (d.parent_canonical_id);
CREATE INDEX FOR (d:Deduction) ON (d.ccaa_scope);
CREATE INDEX FOR (d:Deduction) ON (d.seed_status);
CREATE INDEX FOR (d:Deduction) ON (d.extractor_model);
CALL db.idx.fulltext.createNodeIndex(
    {label: 'Deduction', stopwords: ['the','a','of']},
    'name', 'description_es');
```

### Property schema (with controlled vocabularies)

| Property | Type | Constraint | Source |
|---|---|---|---|
| `canonical_id` | string | regex `^Deduction\.(IRPF\|IVA\|IS\|ISD\|ITPAJD\|Patrimonio\|RETA\|IRNR)\.[A-Z][A-Za-z0-9_]*(?:\.Estatal\|\.Autonomica\.[A-Z]{2,4}\|\.[A-Z]{2,4})?\.[a-z][a-z0-9_]*$` | seed YAML or LLM emission |
| `name` | string ≤200 | required | seed / LLM |
| `tax` | enum | `IRPF`,`IVA`,`IS`,`ISD`,`ITPAJD`,`Patrimonio`,`RETA`,`IRNR` | required |
| `formula_type` | enum | `flat`,`percent`,`tiered`,`brackets`,`cap`,`percent_of_bi`,`deferral`,`regime_choice` | required |
| `scope` | enum | `base_imponible`,`cuota_integra`,`cuota_liquida`,`base_liquidable`,`pagos_cuenta`,`regime`,`timing` | required |
| `description_es` | string ≤600 | required, non-empty | LLM-synth in Spanish |
| `description_template` | string | (seed only) the parameterised version | seed |
| `formula_template_json` | string (JSON) | scope-specific shape: `{type, percent?, cap_eur?, flat_amount?, tiers?, ...}` | seed + LLM deltas |
| `regime_scope` | list[enum] | values from `_KNOWN_REGIME` | seed |
| `entity_scope` | list[enum] | values from `_KNOWN_ENTITY` | seed |
| `ccaa_scope` | list[enum] | 22 codes incl. `*` (estatal) — `MAD`,`CAT`,`AND`,`VAL`,`ARA`,`AST`,`BAL`,`CAN`,`CNT`,`CYL`,`CLM`,`EXT`,`GAL`,`LRJ`,`MUR`,`CEU`,`MEL`,`VIZ`,`ALV`,`GIP`,`NAV` | seed |
| `requires_attributes` | list[string] | every slug must be in `_KNOWN_TAXPAYER_ATTRIBUTES` | seed |
| `keywords_es` | list[string] | used by retrieval ranker | seed |
| `max_amount_eur` | float? | nullable | seed |
| `min_amount_eur` | float? | nullable | seed |
| `parent_canonical_id` | string? | references another :Deduction (hierarchy) | seed |
| `seed_status` | enum | `seed`, `enriched`, `discovered` | lifecycle |
| `extractor_model` | string | e.g. `qwen`, `seed_yaml` | provenance |
| `extracted_at` | iso8601 string | when LLM produced this | provenance |
| `extracted_from_pdfdoc_sha256` | string | which PDF (FK to :PdfDoc) | provenance |
| `extractor_prompt_version` | string | versioning the prompt | provenance |
| `evidence_quote_last` | string ≤400 | verbatim chunk text the LLM cited | provenance |

### Outgoing edges from :Deduction

```cypher
// ── Trust / defensive citation chain ────────────────────────────
(d:Deduction)-[:CITES {from_seed?, from_extraction?}]->(n:Norm)
                              // every :Deduction MUST have ≥1 CITES
                              // (V8 validator enforces)

// ── Hierarchy (optional) ────────────────────────────────────────
(parent:Deduction)-[:SUBSUMES]->(child:Deduction)

// ── Categorisation (optional, retrieval grouping) ───────────────
(d:Deduction)-[:CATEGORIZED_AS]->(c:Category)

// ── Provenance back to the source PDF ───────────────────────────
(d:Deduction)-[:EXTRACTED_FROM {chunk_idx}]->(p:PdfDoc)

// ── Operationalisation ──────────────────────────────────────────
(l:Lever)-[:IMPLEMENTS {auto}]->(d:Deduction)
                              // 1:1 for auto-generated; 1:N possible
                              // for hand-written levers offering alternate
                              // strategies for the same deduction
```

---

## :TaxpayerAttribute — the wizard slot ontology

```cypher
CREATE INDEX FOR (a:TaxpayerAttribute) ON (a.canonical_id);
```

`canonical_id` is the slug name (e.g. `descendants_under_3_count`,
`fiscal_residence_ccaa`, `regimen_irpf`). The complete list of ~35 slugs
is enforced as a **closed vocabulary** in code:

```python
# services/deduction_validators.py
_KNOWN_TAXPAYER_ATTRIBUTES = {
    "nif", "fiscal_residence_ccaa", "age", "is_disabled", "disability_pct",
    "civil_status", "spouse_nif", "spouse_works",
    "descendants_count", "descendants_under_3_count",
    "descendants_with_disability_count",
    "ascendants_in_household_count", "ascendants_with_disability_count",
    "family_numerosa_category",
    "regimen_irpf", "regimen_iva", "entity_type", "cnae_code",
    "activity_started_date", "facturacion_anual_eur",
    "uses_vivienda_for_actividad", "has_employees", "employee_count",
    "kids_in_private_school", "private_school_expense_eur",
    "is_renting_vivienda_habitual", "rent_eur_annual",
    "plan_pensiones_contribution_eur",
    "donativo_acreditado_eur", "donativo_recipient_type",
    "inversion_empresa_nueva_eur",
    "expat_status", "double_taxation_paid_eur",
    "has_vehicle_for_actividad", "vehicle_actividad_pct",
    "vivienda_habitual_cadastral_ref",
    # … extended as the wizard grows
}
```

Validator V6 rejects any :Deduction whose `requires_attributes` contains
a slug outside this set.

---

## :Lever — the executable layer

```cypher
CREATE INDEX FOR (l:Lever) ON (l.effect);
CREATE INDEX FOR (l:Lever) ON (l.taxes_touched);
CREATE INDEX FOR (l:Lever) ON (l.applicability_regimes);
CREATE INDEX FOR (l:Lever) ON (l.applicability_entities);
CREATE INDEX FOR (l:Lever) ON (l.magnitude);
CREATE INDEX FOR (l:Lever) ON (l.risk);
CREATE INDEX FOR (l:Lever) ON (l.election_deadline_rule);
CREATE INDEX FOR (l:Lever) ON (l.precondition_kind);
CREATE INDEX FOR (l:Lever) ON (l.precondition_fn);
CALL db.idx.fulltext.createNodeIndex(
    {label: 'Lever', stopwords: ['the','a','of']},
    'name', 'description_md');
CREATE VECTOR INDEX FOR (l:Lever) ON (l.embedding_law)
    OPTIONS {dimension: 1024, similarityFunction: 'cosine'};
```

### Key properties for auto-generated levers
| Property | Value pattern |
|---|---|
| `canonical_id` | `LEVER.<deduction_canonical_id_tail>` (e.g. `LEVER.IRPF.Cuota.Estatal.maternidad`) |
| `evaluator_fn` | dotted path; for auto-generated: `spain_tax.services.lever_evaluators_generic:evaluate_from_template` |
| `auto_generated` | bool |
| `auto_generated_from` | the :Deduction.canonical_id this was forged from |
| `effect` | `reduce_base` \| `reduce_quota` \| `reduce_pagos` \| `shift_regime` \| `defer` |
| `formula_template_json` | mirror of the parent :Deduction's template |

### Outgoing edges from :Lever
```cypher
(l:Lever)-[:IMPLEMENTS {auto}]->(d:Deduction)            // back to the catalog item
(l:Lever)-[:GROUNDED_IN {role, auto}]->(n:Norm)          // creates / develops / limits / interprets
(l:Lever)-[:DEFENDED_BY]->(n:Norm)                       // DGT consulta / TEAC resolución
(l:Lever)-[:CONFLICTS_WITH]->(l2:Lever)                  // stacking exclusion
(l:Lever)-[:REQUIRES]->(l2:Lever)                        // depends on another lever
(l:Lever)-[:ALTERNATIVE_TO]->(l2:Lever)                  // mutually-exclusive options
(l:Lever)-[:STACKS_WITH]->(l2:Lever)                     // explicit combinability
```

---

## :Norm (legal corpus — the cite targets)

```cypher
CREATE INDEX FOR (n:Norm) ON (n.actor_organism);
CREATE INDEX FOR (n:Norm) ON (n.binding_force);
CREATE INDEX FOR (n:Norm) ON (n.kind);
CREATE INDEX FOR (n:Norm) ON (n.in_force_from, n.in_force_to);
CREATE INDEX FOR (n:Norm) ON (n.text_valid_from, n.text_valid_to);
CREATE INDEX FOR (n:Norm) ON (n.taxes_touched);
CREATE INDEX FOR (n:Norm) ON (n.regimes_touched);
CREATE INDEX FOR (n:Norm) ON (n.accounting_topics);
CREATE INDEX FOR (n:Norm) ON (n.entity_types);
CREATE INDEX FOR (n:Norm) ON (n.forms_referenced);
CREATE INDEX FOR (n:Norm) ON (n.autonomo_relevance);
CREATE INDEX FOR (n:Norm) ON (n.accountant_relevance);
CALL db.idx.fulltext.createNodeIndex(
    {label: 'Norm', stopwords: ['the','a','of']},
    'title', 'body_md');
CREATE VECTOR INDEX FOR (n:Norm) ON (n.embedding_law)
    OPTIONS {dimension: 1024, similarityFunction: 'cosine'};
CREATE VECTOR INDEX FOR (n:Norm) ON (n.embedding_acc)
    OPTIONS {dimension: 1024, similarityFunction: 'cosine'};
CREATE VECTOR INDEX FOR (n:Norm) ON (n.embedding_facts)
    OPTIONS {dimension: 1024, similarityFunction: 'cosine'};
```

### canonical_id pattern (the citation grammar)
```
ES.LEY.<num>.<year>(.art.<N>(.<bis|ter|...>)?(.<apartado>)?)?
ES.LEY.<num>.<year>.disp.(trans|adic|final|derog).<ord>ª
ES.RD.<num>.<year>.art.<N>
ES.RDL.<num>.<year>.art.<unico|N>
ES.RDLEG.<num>.<year>.art.<N>
ES.LEY.<TLA>.<num>.<year>(.art.<N>)?           ← CCAA: e.g. ES.LEY.CAM.5.2018
ES.NF.<TLA>.<num>.<year>(.art.<N>)?            ← Foral: e.g. ES.NF.VIZ.13.2013
ES.LF.NAV.<num>.<year>(.art.<N>)?              ← Navarra: Ley Foral
ES.OM.<dept>.<num>.<year>(.art.<N>)?           ← Orden Ministerial
ES.DGT.<V?><id>.<year>                          ← DGT consulta
ES.TEAC.<id>.<year>                              ← TEAC resolución
```

Validators V4 / V8 enforce: every cite from `:Deduction` MUST resolve
to a live `:Norm` (or its stub status `stub_awaiting_body`).

### :Norm provenance status field
| `status` | meaning |
|---|---|
| `full` | body_md populated, indexed, embedded |
| `stub_awaiting_body` | canonical_id + metadata only; body fetch pending |
| `extracted_from_parent` | sub-article created by article splitter from a parent law body |

---

## :ValidationRun + :ValidationFinding (audit layer)

```cypher
CREATE INDEX FOR (r:ValidationRun) ON (r.run_id);
CREATE INDEX FOR (r:ValidationRun) ON (r.completed_at);
CREATE INDEX FOR (r:ValidationRun) ON (r.overall_grade);
CREATE INDEX FOR (f:ValidationFinding) ON (f.run_id);
CREATE INDEX FOR (f:ValidationFinding) ON (f.check_id);
CREATE INDEX FOR (f:ValidationFinding) ON (f.severity);
CREATE INDEX FOR (f:ValidationFinding) ON (f.target_id);
CREATE INDEX FOR (f:ValidationFinding) ON (f.dimension);
```

### Edges
```cypher
(r:ValidationRun)-[:PRODUCED]->(f:ValidationFinding)
(f:ValidationFinding)-[:EVALUATED]->(d:Deduction)        // for Deduction-targeted findings
```

### Per-run :ValidationRun properties
`run_id`, `started_at`, `completed_at`, `total_targets`, `overall_score` (0-100), `overall_grade` (A-F), `nodes_fully_passing`, `nodes_with_critical`, `blockers` (list), `findings_count`, `by_severity_json`, `by_check_json`, `by_dimension_json`.

### Per-finding :ValidationFinding properties
`finding_id`, `run_id`, `check_id` (V1…V14 or U1…U8), `dimension` (schema/structure/semantic/citation/operationalisation/coverage/lifecycle), `target_kind`, `target_id`, `severity` (ok|info|warning|error|critical), `passed` (bool), `reason` (≤600), `metric` (float?), `evidence_json` (≤800).

---

## Complete edge taxonomy (live in graph)

| Edge type | Source label | Target label | Properties | Meaning |
|---|---|---|---|---|
| `CITES` | Deduction \| Norm | Norm | `from_seed`,`from_extraction`,`kind`,`strength`,`span_start`,`span_end` | defensive citation |
| `IMPLEMENTS` | Lever | Deduction | `auto` | lever realises this deduction |
| `GROUNDED_IN` | Lever | Norm | `role` (creates/develops/limits/interprets), `auto` | lever's legal basis |
| `EXTRACTED_FROM` | Deduction | PdfDoc | `chunk_idx` | provenance back to source |
| `SUBSUMES` | Deduction | Deduction | — | hierarchy parent → child |
| `CATEGORIZED_AS` | Deduction \| Norm \| PdfDoc | Category | `score`, `method`, `matched` | taxonomy classification |
| `HAS_ARTICULO` | Norm | Norm | — | parent law → article child |
| `HAS_APARTADO` | Norm | Norm | — | article → apartado child |
| `HAS_CHILD` | Category | Category | — | taxonomy hierarchy |
| `DEDUCTIBLE_UNDER` | LineaFactura | Norm | — | tenant-graph: line item's legal basis |
| `CREATED_BY` | Form | Norm | — | form's enabling Orden Ministerial |
| `PRODUCED` | ValidationRun | ValidationFinding | — | audit trail |
| `EVALUATED` | ValidationFinding | Deduction | — | which target was checked |
| `DEFENDED_BY` | Lever | Norm | — | doctrinal support (DGT/TEAC) |
| `CONFLICTS_WITH`,`REQUIRES`,`ALTERNATIVE_TO`,`STACKS_WITH` | Lever | Lever | — | stacking semantics (defined in DDL, not yet populated at scale) |

---

## Sample inspection queries

### 1. Walk a deduction's full provenance + executability
```cypher
MATCH (d:Deduction {canonical_id: 'Deduction.IRPF.Cuota.Estatal.maternidad'})
OPTIONAL MATCH (d)-[:CITES]->(n:Norm)
OPTIONAL MATCH (d)-[:EXTRACTED_FROM]->(p:PdfDoc)
OPTIONAL MATCH (l:Lever)-[:IMPLEMENTS]->(d)
OPTIONAL MATCH (l)-[:GROUNDED_IN]->(gn:Norm)
RETURN d.name AS deduction,
       d.formula_type AS shape,
       d.formula_template_json AS template,
       collect(DISTINCT n.canonical_id) AS cites,
       collect(DISTINCT p.filename) AS extracted_from_pdfs,
       l.canonical_id AS lever,
       l.evaluator_fn AS evaluator,
       collect(DISTINCT gn.canonical_id) AS lever_grounded_in;
```

### 2. Find every deduction missing a defensive citation (should be zero)
```cypher
MATCH (d:Deduction)
WHERE NOT (d)-[:CITES]->(:Norm)
RETURN d.canonical_id, d.seed_status, d.tax;
```

### 3. Validation grade trend across all runs
```cypher
MATCH (r:ValidationRun)
RETURN r.run_id, r.overall_grade, r.overall_score,
       r.nodes_fully_passing, r.nodes_with_critical,
       r.completed_at
ORDER BY r.completed_at;
```

### 4. Deductions by CCAA + tax (coverage by region)
```cypher
MATCH (d:Deduction)
UNWIND d.ccaa_scope AS ccaa
RETURN ccaa, d.tax, count(*) AS n
ORDER BY ccaa, n DESC;
```

### 5. Find :Norm stubs awaiting body backfill
```cypher
MATCH (n:Norm) WHERE n.status = 'stub_awaiting_body'
RETURN n.canonical_id, n.title, n.kind, n.actor_organism
ORDER BY n.canonical_id;
```

### 6. Which deductions hit on a chunk text? (retrieval simulation)
```cypher
CALL db.idx.fulltext.queryNodes('Deduction', 'maternidad cuota')
YIELD node, score
RETURN node.canonical_id, node.name, score
ORDER BY score DESC
LIMIT 10;
```

### 7. Vector-search :Norm by topic similarity
```cypher
MATCH (n:Norm)
WITH n, vec.cosineDistance(n.embedding_law, vecf32($query_vec)) AS distance
WHERE n.embedding_law IS NOT NULL
RETURN n.canonical_id, n.title, 1.0 - distance AS similarity
ORDER BY distance ASC
LIMIT 10;
```

---

## Live counts at snapshot (2026-05-17)

| Node label | Count |
|---|---:|
| `Norm` | **11,469** (+305 backfilled this session) |
| `Deduction` | 46 (seed; build still running) |
| `Lever` (auto-generated) | 46 |
| `Form` | 18 |
| `PdfDoc` | 941 |
| `Tarifa` | (seeded) |
| `PGCAccount` | (seeded) |
| `ValidationRun` | 4 |
| `ValidationFinding` | ~1,890 |

---

## Where the DDL lives

- **Authoritative** — `src/spain_tax/schema/ddl.cypher`
  Applied to every graph at provision time via
  `scripts/apply_ddl.py spain_tax_corpus`.

- **Per-node dataclass schemas** — `src/spain_tax/schema/*.py`
  (`deduction.py`, `norm.py`, `lever.py`, `form.py`, `taxpayer_fact.py`)
  hold the property-name + type contract that gets serialised into
  Cypher via `.to_cypher_props()`.

- **Vocabulary closures** — `src/spain_tax/services/deduction_validators.py`
  (slug regex, known enums, known taxpayer attributes); applied at
  every persistence path.

## Architectural invariants

1. **Every `:Deduction` must have ≥1 `[:CITES]->[:Norm]`.** V8 enforces.
2. **Every `:Deduction.canonical_id` must match the slug regex.** V1 enforces.
3. **Every `:Deduction.requires_attributes` slug must be in `_KNOWN_TAXPAYER_ATTRIBUTES`.** V6 enforces.
4. **Every `:Lever.canonical_id` starts with `LEVER.`** and references a real `:Deduction` via `[:IMPLEMENTS]`. U4 catches orphans.
5. **No `:Norm.embedding_law` is written as a raw list.** Must use `vecf32()` cast at SET time (FalkorDB vector-index requirement).
6. **Tenant data lives in a separate FalkorDB graph** (`tenant_<taxpayer_id>`) — corpus graph is read-only from tenant queries.
