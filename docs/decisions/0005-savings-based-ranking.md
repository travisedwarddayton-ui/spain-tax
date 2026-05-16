# DEC-0005: rank_with_defense ranks by max-savings, not raw-Δquota

**Date:** 2026-05-15
**Status:** accepted

## Context

`LeverImpact.delta_quota_eur` is signed: a **negative** value means the
lever **reduces** the quota — i.e. saves the taxpayer money. Positive
values are rare (a lever that increases this year's quota in exchange for
a future-year offset, e.g. anticipating revenue to use up a deduction).

The original `rank_with_defense` sorted with:

    scored.sort(key=lambda s: s["delta_quota_eur"] *
                              (1 - risk_penalty[s["risk"]]),
                reverse=True)

With negative Δquota and `reverse=True`, the **least-negative** levers
landed at the top of the list. Result: `criterio_caja_actividad_economica`
(Δquota ≈ −€18,000) was ranked **#10**, while `criterio_caja_opt_in`
(Δquota = €0) was ranked **#1**.

## Decision

The ranker computes a positive `savings_eur` and sorts descending:

    def _score(s):
        savings = max(-s["delta_quota_eur"], 0.0)            # never negative
        rp      = risk_penalty[s["risk"]]
        conf    = float(s.get("confidence", 1.0))
        return savings * (1 - rp) * conf

`max(-Δquota, 0)` clamps quota-increasing levers to zero so they don't
poison the rank — they're still in the result set, but at the bottom.

## Consequences

- The synthesizer's tabular output now leads with the largest-impact
  recommendations.
- Confidence is folded into the score, so a low-confidence lever with
  paper-perfect Δquota is dampened — "if I don't trust this number,
  don't lead with it" is the right default.
- The risk_penalty bucket (bajo: 0%, medio: 15%, alto: 35%) survives
  unchanged. Future evolution: replace it with the
  `prob_challenge × prob_losing × cost_multiplier` decomposition that
  already lives on the `:Lever` node — gives the ranker a continuous
  expected-value calculation instead of a 3-bucket coarse grain.

## Verification

`scripts/demo_optimise.py` against the 12-fact synthetic profile now
ranks `criterio_caja_actividad_economica` at #1 (Δquota = −€18,021.80,
risk=bajo, conf=0.90) — matching what an expert tax advisor would
prioritise.
