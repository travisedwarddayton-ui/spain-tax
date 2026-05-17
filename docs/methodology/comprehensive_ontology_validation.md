# Comprehensive Ontology Validation — Methodology

**Status:** active (2026-05-17)
**Module:** `src/spain_tax/graphs/comprehensive_ontology_validation_graph.py`
**Extended checks:** `src/spain_tax/services/ontology_validators_extended.py`
**CLI:** `python -m spain_tax.scripts.run_comprehensive_validation`
**Schema:** `:ValidationRun` + `:ValidationFinding` + `:PRODUCED` + `:EVALUATED`

---

## 1. What this graph is, and what it is not

This is the **second-generation** ontology validator for the spain-tax
:Deduction graph. The first-generation graph at
`engineering/graphs/validate_ontology_graph.py` runs V1–V14 + U1–U8 (22
checks across 7 dimensions). It is correct but partial — it grades each
deduction node against its declared spec, then runs eight universe-wide
sanity checks. The second-generation graph keeps every existing check
unchanged and **adds 28 new checks across 8 new dimensions** to grade
the *surrounding* graph: levers, forms, provenance lineage, rejection
patterns, citation-network health, per-PDF discovery yield, semantic
near-duplicates, and a sampled judge queue.

> **It is NOT a build pipeline.** It does not extract, persist, or
> mutate any `:Deduction`. It only reads the graph and writes
> `:ValidationRun` + `:ValidationFinding` nodes.
>
> **It is NOT an LLM grader.** Every check is deterministic Python. The
> `J*` triage checks sample specs and emit them as info-level findings
> for the Claude judge to grade out-of-band; the graph itself does not
> call an LLM during validation.
>
> **It is NOT an auditor.** `graphs/auditor_graph.py` covers corpus drift,
> upstream sumarios scan, and closure for the legal-text channel. This
> graph covers the ontology layer downstream of that.

---

## 2. The 15 dimensions, 50 checks

| Prefix | Dimension              | Count | Target          | Phase | Run cost |
|--------|------------------------|------:|-----------------|------:|----------|
| V1–V14 | schema, semantic, structure, operationalisation, lifecycle, citation | 14 | per :Deduction | 1 | bounded by Send fan-out (16 concurrent) |
| U1–U8  | coverage, structure, operationalisation | 8 | universe | 2 | seconds |
| **L1–L5** | **lever**              | **5** | **per :Lever**         | **3,4** | bounded async (8 concurrent for L4 roundtrip) |
| **F1–F4** | **form**               | **4** | **per :Form**          | **5** | O(forms × casillas) |
| **P1–P5** | **provenance**         | **5** | **per :Deduction**     | **6** | O(deductions); pure |
| **R1–R4** | **rejection**          | **4** | **universe**           | **7** | O(\|RejectedSpec\|) |
| **C1–C4** | **citation_network**   | **4** | **universe**           | **8** | O(\|Norm\| × \|Deduction\|) bounded |
| **D1–D3** | **discovery_quality**  | **3** | **universe / per-PdfDoc** | **9** | O(deductions + pdfs) |
| **S1–S3** | **semantic_near_dup**  | **3** | **universe**           | **10** | O(bucketed pairs); Jaccard |
| **J1–J3** | **triage**             | **3** | **universe (sample)**  | **11** | constant |
|       | **TOTAL**              | **50**| —               | —     | end-to-end <120s for ~10k deductions |

### 2.1 Lever integrity (L)

| ID | What it checks | Severity ladder |
|----|----------------|-----------------|
| L1 | `evaluator_fn` is the generic dispatcher OR a `spain_tax.*` dotted path | empty=critical; unknown=error; ok |
| L2 | `:Lever` has ≥1 `GROUNDED_IN` edge to an existing `:Norm` | 0 edges=error; missing target=error; ok |
| L3 | `applicability_*` and `ccaa_scope` are subsets of the IMPLEMENTS target's `:Deduction` scopes | over-claim=warning; orphan=error |
| L4 | Async roundtrip: evaluator called with **realistic synthetic facts** (not empty) returns the canonical `{delta_base_eur, delta_quota_eur, risk, citations, deadline_iso, explanation_es}` shape | exception=critical; missing key=error; non-numeric=error |
| L5 | `:Lever.confidence` matches its `:Deduction.confidence` | mismatch=warning |

L4 specifically extends the existing V11 dispatcher_roundtrip, which feeds
the evaluator an empty `{}` and only checks that the call doesn't raise.
L4 produces a real €Δ by injecting median values into the deduction's
`requires_attributes`, so subtle dispatcher bugs (off-by-one cap, missing
alias resolution, division-by-zero on degenerate facts) surface as
errors.

### 2.2 Form/Casilla integrity (F)

| ID | What it checks | Severity |
|----|----------------|----------|
| F1 | every `:Form` has ≥1 `:Casilla`             | warning if empty |
| F2 | every `:Casilla.tipo` ∈ {integer, decimal, date, boolean, enum, text, currency} | error if unknown |
| F3 | `:Casilla.casilla_code` is unique within a form | critical if duplicated |
| F4 | any `:Lever.output_casilla_id` references an existing casilla on the right form | error if dangling |

### 2.3 Provenance / lineage (P)

| ID | What it checks | Severity |
|----|----------------|----------|
| P1 | `:Deduction.extracted_from_pdfdoc_sha256` resolves to an existing `:PdfDoc` (seeds exempted) | error if dangling |
| P2 | source `:PdfDoc.body_chars_full ≥ 2 000` so the extraction is replayable | warning if thinner |
| P3 | `extractor_model` is in the known registry (or matches qwen/claude regex) | info if novel |
| P4 | `extracted_at` parses, isn't in the future, isn't >730 days stale | error if invalid; warning if stale |
| P5 | `seed_status` aligns with `extractor_model` (seed↔seed_yaml; discovered↔non-seed) | warning if mis-tagged |

P-checks anchor the audit story: every deduction must trace back to a
real, replayable source. Without them, the corpus drifts silently after
re-runs against new model versions.

### 2.4 :RejectedSpec analytics (R)

| ID | What it checks | Severity |
|----|----------------|----------|
| R1 | histogram of `reason_class`; one class dominating >70% = signal | warning if dominated |
| R2 | V5-only rejections (pre 2026-05-17) → resurrection candidates | info |
| R3 | rejected `canonical_id_attempt` that ALSO exists as a persisted `:Deduction` | info |
| R4 | per-PdfDoc rejection rate; >90% with ≥20 attempts = bad source | warning |

R-checks turn the quarantine pile (`:RejectedSpec`) into a feedback loop.
After a patch like the V5 demotion (2026-05-17), R2's count will be a
direct read of "how many discoveries can we resurrect with the new
validator settings?" R4 surfaces PDFs that should not have been in the
corpus at all.

### 2.5 Citation network health (C)

| ID | What it checks | Severity |
|----|----------------|----------|
| C1 | no `:Deduction` cites a `:Norm` with `vigencia_status='derogada'` | error |
| C2 | tax-coherence: an IRPF deduction shouldn't cite an IS-only norm | warning |
| C3 | no `:Deduction` cites a `:Norm` with `body_chars < 2 000` (stub) | warning |
| C4 | `:Norm` with `body_chars ≥ 10 000` and zero CITES inbound — high-value norms no deduction grounds in | info |

C-checks treat the legal corpus and the deduction layer as a coupled
graph. They catch the moment a norm gets derogated, the moment we stub-
ingest a citation target, and the moment we have rich legal text that
nobody is using.

### 2.6 Discovery quality per :PdfDoc (D)

| ID | What it checks | Severity |
|----|----------------|----------|
| D1 | large PDF (≥20k chars) with **zero** deductions emitted → silent extraction failure | warning |
| D2 | per-PDF deductions/100k-chars distribution; outliers >5× corpus avg | info |
| D3 | per PDF *family* (filename prefix): seed-only with no discoveries/enrichments | info |

D-checks ask "where is the LLM under- or over-producing?" — the answer
points the next targeted re-pass at a specific PDF subset rather than
re-running everything.

### 2.7 Semantic near-dup (S)

| ID | What it checks | Severity |
|----|----------------|----------|
| S1 | within (tax, scope) bucket, Jaccard-over-description tokens ≥0.75 | warning |
| S2 | canonical_id stem collisions in same tax across different scopes | warning |
| S3 | same name root + different `requires_attributes` set | info |

S1 complements the existing U6 (which already gates on name + ccaa
overlap); S1 is specifically about descriptions. S2 catches the
"same concept in wrong scope" bug. S3 surfaces naming collisions that
need disambiguating qualifiers.

### 2.8 Triage queue for judge (J)

| ID | What it checks | Severity |
|----|----------------|----------|
| J1 | random sample of 20 `confidence='low'` specs | info |
| J2 | `confidence='high'` specs with ≥2 V-warnings | info |
| J3 | up to 15 orphan deductions sharing a (tax, scope, ccaa) bucket | info |

J-checks NEVER auto-fail. They emit `info` findings whose `evidence`
carries the sample. The Claude judge (operator: me) reads them, returns
gradings out-of-band, and those land as separate `:JudgeRuling` nodes
(handled outside this module — separate slash command pending).

---

## 3. Score + grade

Same severity ladder as V/U checks:

| Severity  | Penalty per finding |
|-----------|---------------------|
| ok        | 0                   |
| info      | 0                   |
| warning   | -1                  |
| error     | -3                  |
| critical  | -10                 |

Score = `max(0, min(100, 100 + Σ penalties))`.

Grade:
- A: ≥95
- B: ≥85
- C: ≥70
- D: ≥50
- F: <50

`blockers` = unique `check_id` set that produced ≥1 critical finding.

### 3.1 Delta vs prior run

Phase 12 fetches the most recent prior `:ValidationRun` (or the explicit
one named via `--rerun-of <id>`) and computes:

```
delta_score = current_score - prior_score
```

The Markdown report and the persisted `:ValidationRun.delta_score`
property carry the delta so future runs can chart trend.

---

## 4. Persistence

**`:ValidationRun`** — one per invocation. Keyed by `run_id`. Properties:

- `started_at`, `completed_at` (ISO 8601 UTC)
- `total_targets` (int)
- `overall_score` (float 0–100)
- `overall_grade` (A|B|C|D|F)
- `nodes_fully_passing`, `nodes_with_critical` (int)
- `blockers` (array[string], `check_id` list)
- `findings_count` (int)
- `by_severity_json`, `by_check_json`, `by_dimension_json` (stringified JSON)
- `kind` = `'comprehensive'` (distinguishes v2 runs from v1)
- `prior_score`, `delta_score` (float, optional)

**`:ValidationFinding`** — batched 200 per UNWIND. Properties as documented
in `graphs/state.py::ValidationFinding`. Linked back to the run via
`(run)-[:PRODUCED]->(finding)`. Per-target findings also get
`(finding)-[:EVALUATED]->(target)` to whichever `:Deduction` or `:Lever`
matches their `target_id`.

Idempotency: re-running the same `run_id` would overwrite via MERGE, but
each invocation generates a fresh `validate-comp-<10hex>` ID, so reruns
are additive in audit history.

---

## 5. Invocation

```bash
# Full run, all checks, persist findings
python -m spain_tax.scripts.run_comprehensive_validation

# Add the slow V13 vector check (cosine sim against cited :Norm)
python -m spain_tax.scripts.run_comprehensive_validation --vector

# Dry-run (don't write :ValidationRun/:ValidationFinding)
python -m spain_tax.scripts.run_comprehensive_validation --no-persist

# Quick sample of 50 random deductions (for fast iteration)
python -m spain_tax.scripts.run_comprehensive_validation --sample 50

# Delta against an explicit prior run
python -m spain_tax.scripts.run_comprehensive_validation \
    --rerun-of validate-comp-abc1234567

# JSON output for scripting
python -m spain_tax.scripts.run_comprehensive_validation --json

# Print the Markdown report to stdout instead of summary
python -m spain_tax.scripts.run_comprehensive_validation --report-only
```

Required env: `FALKOR_HOST` + `FALKOR_PORT` pointing at the corpus
FalkorDB. Optional: `VALIDATION_TARGET_CONCURRENCY` (default 16) and
`VALIDATION_LEVER_CONCURRENCY` (default 8) tune the Send fan-out caps.

---

## 6. Operational cadence

The recommended cadence after the spain-tax repo settles:

| Trigger              | What runs              | Cost     |
|----------------------|------------------------|----------|
| After every ontology build | `comprehensive` (full)   | <2 min   |
| Pre-commit (CI gate)       | `comprehensive --sample 100 --no-persist` | <20 s |
| Nightly                    | `comprehensive` + `auditor_graph`       | <5 min |
| Pre-release                | `comprehensive --vector`                | <10 min |

The comprehensive run is cheap because all per-target checks are
pure-Python over a pre-loaded snapshot — the only Cypher I/O is the
initial snapshot fetch and the final persist batch.

---

## 7. Versioning + change log

- **v2.0 (2026-05-17)** — initial release. 50 checks across 15
  dimensions. Supersets v1's V1–V14 + U1–U8. Idempotent re-runs, delta
  vs prior. Reuses `:ValidationRun` + `:ValidationFinding` schema (no
  DDL changes required — existing indexes cover the new dimension
  values).

Future additions go here; each addition is a `:Decision` row in HiveMind
workspace `spain-tax` with tags `["ontology","validation","v2"]`.
