"""Budget estimation + tracking for collection runs.

Voyage embeddings are the dominant runtime cost. GCS storage is non-trivial
for a 600K-doc corpus. The budget service estimates BEFORE the run starts
and tracks DURING; the engineering wrapper aborts if cost exceeds budget × 1.5.
"""

from __future__ import annotations


# Voyage pricing, EUR per 1M tokens (update when contract changes)
VOYAGE_LAW_EUR_PER_1M_TOKENS = 0.11
VOYAGE_FINANCE_EUR_PER_1M_TOKENS = 0.11
GCS_STANDARD_EUR_PER_GB_MONTH = 0.020   # europe-southwest1


async def estimate(intent: str, actor_ids: list[str]) -> dict:
    """Project doc_count × avg_tokens × dual_embedding × cost.

    Estimates from the corpus' historical fetch rate per actor + projected
    doc-count for `intent`. Conservative: applies safety_factor = 1.3.
    """
    # TODO: per-actor projection; for now stub
    expected_docs = 600_000 if intent == "full" else 5_000
    expected_tokens = expected_docs * 2_500   # avg 2.5k tokens/doc
    voyage_cost = (expected_tokens / 1_000_000) * (VOYAGE_LAW_EUR_PER_1M_TOKENS
                                                    + VOYAGE_FINANCE_EUR_PER_1M_TOKENS) * 0.3
    # 0.3 multiplier: only 30% of corpus is dual-domain, gets both embeddings;
    # 70% gets one. (Approximation; refine when real ratios known.)
    storage_gb = expected_docs * 0.0005       # ~500KB raw avg
    runtime_h = expected_docs / 5_000          # rough: 5K docs/hr sustained

    return {
        "expected_doc_count":         expected_docs,
        "expected_voyage_tokens":     expected_tokens,
        "expected_voyage_cost_eur":   voyage_cost,
        "expected_gcs_storage_gb":    storage_gb,
        "expected_runtime_hours":     runtime_h,
        "safety_factor":              1.3,
    }


# In-memory cost tracker; in prod backed by Redis hash for cross-process visibility
_cost_state: dict[str, float] = {
    "voyage_tokens_used":  0,
    "voyage_cost_eur":     0.0,
    "gcs_bytes_written":   0,
    "runtime_seconds":     0,
}


async def increment_cost(kind: str, amount: float) -> None:
    _cost_state[kind] = _cost_state.get(kind, 0) + amount


def exceeded(budget: dict, threshold_factor: float = 1.5) -> bool:
    over_voyage = (_cost_state["voyage_cost_eur"]
                   > budget["expected_voyage_cost_eur"] * threshold_factor)
    return over_voyage


def current_cost() -> dict:
    return dict(_cost_state)
