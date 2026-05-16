# 0006 — Pre-audit as a parallel branch inside `optimise_graph`

**Date:** 2026-05-15
**Status:** accepted
**Supersedes:** none

## Context

User asked for a LangGraph that walks the official Spanish autónomo tax
process — every obligation checked, every finding cited from the
knowledge base, no LLM in the decision path. This is the "trust-first
LangGraph" pattern from `project_rt_trust_first_langgraph` applied to
Spanish tax.

There was no canonical "Manual del Autónomo" PDF to turn into a Python
state machine. The procedure is **derived from**:

- `:Form` (10 nodes — modelos 036/100/130/131/303/347/349/390/720/721)
- `:Norm` (~11K nodes — the underlying laws)
- `:Lever` (16 — the optimisation choices)
- `:TaxpayerFact` per-tenant (the actual invoices/payments)

## Decision

1. **Single graph, two branches.** Extend `graphs/optimise_graph.py`
   rather than creating a separate `audit_graph.py`. After
   `classify_facts`, fan out to both `enumerate_levers` (existing) and
   `select_obligations` (new). They run in parallel; converge at
   `synthesize_answer`. One endpoint, one walk, unified report.

2. **Rule library = single source of truth.** Each obligation is a pure
   function in `services/audit_rules.py` taking
   `(facts, taxpayer, period, declared)` → `AuditFinding`. No I/O, no
   LLM, easy to unit-test. Severity is rule-based:
   `ok | warning | deficit | missing | contradiction | inapplicable | opportunity`.

3. **Trust contract enforced in code.** Every `AuditFinding` MUST carry
   at least one entry in `citations: list[:Norm.canonical_id]`.
   `consolidate_findings` drops uncited findings before the report —
   no citation, no verdict.

4. **LLM only renders.** `synthesize_answer` takes the consolidated
   findings and renders a Spanish narrative tuned to audience (autónomo
   / accountant / inspector). It is instructed not to invent numbers,
   not to omit citations, not to add findings.

5. **Severities are deterministic.** A `_severity()` helper applies
   per-modelo `_THRESHOLDS_EUR` to the (declared − computed) delta.
   Same inputs always produce the same severity.

6. **Lever-as-opportunity bridge.** The optimise side's ranked
   `LeverScore` items get wrapped as `severity='opportunity'` findings
   so the unified report contains both compliance gaps and missed
   savings in one ordered list.

## Topology

```
load_facts → classify_facts ┬─→ enumerate_levers → evaluate_lever (×N)
                            │                              ↓
                            │                       rank_with_defense
                            │                              ↓
                            └─→ select_obligations → audit_check_quarterly (×4Q × N modelos)
                                                  → audit_check_annual    (× M modelos)
                                                  → audit_check_alta
                                                  → audit_check_reta
                                                              ↓
                                                  consolidate_findings
                                                              ↓
                                                  synthesize_answer → END
```

Both branches must complete before `synthesize_answer` fires; LangGraph's
super-step semantics handle this via the converging edges.

## Out of scope (v1)

- Inspección defense (when AEAT actually opens an inspection)
- Foral régimen (Vizcaya / Álava / Guipúzcoa / Navarra) — state régimen only for now
- SII real-time per-invoice transmission verification
- SL / IS audit (v2; same pattern but Modelo 200/202/232 + libros PGC)
- Counterparty NIF grouping for Modelo 347 (v1 emits coarse total)

## Why not a separate `audit_graph.py`

- Rejected: shared hydration layer (`_hydrate_inputs`) would either get
  duplicated or imported across graph modules. Single graph keeps the
  cache hot for one walk.
- Single endpoint matches user need: callers want one "give me the
  pre-audit dossier" call, not two endpoints they then have to merge.

## Acceptance check

```python
from spain_tax.graphs.optimise_graph import build_optimise_graph
g = build_optimise_graph()
# Compiles, has 13 nodes including the 6 new audit nodes:
#   audit_check_alta, audit_check_reta, audit_check_quarterly,
#   audit_check_annual, select_obligations, consolidate_findings
```

Trust contract verified: 0 findings without citations across all check
functions in the rule library smoke test (2026-05-15).
