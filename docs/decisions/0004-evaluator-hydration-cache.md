# DEC-0004: evaluate_lever hydrates inputs once per optimise run, memoised

**Date:** 2026-05-15
**Status:** accepted

## Context

`optimise_graph.evaluate_lever` is invoked via LangGraph `Send` fan-out —
one task per candidate lever. With 16 levers and a 4-step hydration
(Taxpayer, facts, Tarifa, PeriodState), naïve hydration would issue
**4 × 16 = 64 graph reads** for a single optimisation request, three of
which (taxpayer, tarifa, period_state) return identical data each time.

PeriodState in particular is non-trivial — it iterates every fact in the
period to compute aggregates (ingresos, gastos, IVA prorrata, base
imponible, marginal rate, RETA tramo). Re-running it 16× is 16× the work
for the same answer.

## Decision

`_hydrate_inputs(taxpayer_id, period_year, period_quarter)` is a single
async helper, memoised in a process-local dict keyed on those three
arguments. It returns a tuple `(Taxpayer, list[TaxpayerFact], Tarifa,
PeriodState)` constructed once per optimise invocation:

1. Read the Taxpayer node (single Cypher).
2. Read TaxpayerFact rows for the period (single Cypher).
3. Look up Tarifa for `(year, taxpayer.ccaa)` from the **corpus** graph
   (Tarifa is reference data, not per-tenant).
4. Compute PeriodState by calling `recompute_period_state` with the
   already-loaded facts + tarifa (no extra reads).

`evaluate_lever` calls `_hydrate_inputs` and passes its results to the
evaluator. The cache lives until the Python process restarts; a future
optimise run for the same `(taxpayer_id, year, quarter)` reuses it.

## Consequences

- 4 reads + 1 PeriodState compute per optimise run, regardless of lever
  count.
- Evaluator functions are **pure** — they receive plain dataclass values,
  not graph handles. Easy to unit-test.
- Cache is process-local, so multi-worker FastAPI deployments don't
  share state — that's by design, since the cache key already includes
  `taxpayer_id` and the optimise call is short-lived.
- A future `cache.invalidate(taxpayer_id, year)` call would let the API
  drop a tenant's cache after a fact-ingest webhook so the next optimise
  sees fresh data without restarting workers.

## Verification

`scripts/demo_optimise.py` — synthesises 12 facts (4 ingresos + 4 gastos +
1 activo + 1 vehículo + 1 inmueble + 1 alta RETA) and runs optimise. The
1.5s end-to-end runtime includes provisioning + 12 fact inserts + 16-lever
fan-out evaluation. Without the cache, the same run would re-fetch
taxpayer + tarifa + facts 16 times each.
