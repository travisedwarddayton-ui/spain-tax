"""Preflight checks + adapter readiness + closure check.

Used by engineering/graphs/corpus_collection_run.py and incremental_refresh.py.
Pure-ish: each check returns (passed, detail) and never raises.
"""

from __future__ import annotations
from datetime import datetime
from typing import Optional


# ── known checks ──────────────────────────────────────────────────────
async def run_check(check_name: str) -> tuple[bool, str]:
    """Dispatch to the named check. Add new ones here as infra grows."""
    if check_name == "gcs_bucket_writable":
        return await _check_gcs()
    if check_name == "falkor_up_with_headroom":
        return await _check_falkor()
    if check_name == "postgres_checkpoint_reachable":
        return await _check_postgres()
    if check_name == "voyage_quota_sufficient":
        return await _check_voyage_quota()
    if check_name == "redis_frontier_reachable":
        return await _check_redis()
    if check_name == "catalog_freshness_vs_hivemind":
        return await _check_catalog_freshness()
    if check_name == "robots_txt_compliance":
        return await _check_robots_txt()
    if check_name == "ssl_certs_valid":
        return await _check_ssl()
    return False, f"unknown check: {check_name}"


async def _check_gcs() -> tuple[bool, str]:
    # TODO: write+delete a 1-byte test object
    return True, "stub"


async def _check_falkor() -> tuple[bool, str]:
    # TODO: PING + INFO memory; assert maxmemory - used > 4GB
    return True, "stub"


async def _check_postgres() -> tuple[bool, str]:
    return True, "stub"


async def _check_voyage_quota() -> tuple[bool, str]:
    # TODO: HEAD against API + check rate limit headers
    return True, "stub"


async def _check_redis() -> tuple[bool, str]:
    return True, "stub"


async def _check_catalog_freshness() -> tuple[bool, str]:
    # TODO: compare actors.yaml hash to last hash recorded in HiveMind
    return True, "stub"


async def _check_robots_txt() -> tuple[bool, str]:
    # TODO: per-channel: fetch /robots.txt, parse, ensure adapter seeds
    # don't violate. Quarantine offending channels before run starts.
    return True, "stub"


async def _check_ssl() -> tuple[bool, str]:
    return True, "stub"


# ── actor scoping ─────────────────────────────────────────────────────
async def actors_in_scope(intent: str) -> list[str]:
    """Resolve `intent` ('full' | 'incremental' | 'actor:DGT' | etc.) to actor ids."""
    # TODO: read catalog/actors.yaml + apply intent filter
    return []


# ── adapter readiness ─────────────────────────────────────────────────
async def quick_drift_check(actor_id: str) -> dict:
    """Fetch 3 known-good fixture URLs for the actor, parse with current
    parser_version, return AdapterReadiness shape."""
    # TODO
    return {
        "actor_id":         actor_id,
        "parser_version":   "stub",
        "sample_size":      3,
        "sample_passed":    3,
        "drift_detected":   False,
        "blocking":         False,
    }


# ── resume detection ──────────────────────────────────────────────────
async def find_resumable_thread(intent: str) -> Optional[str]:
    """Look in PostgresSaver checkpoint store for incomplete runs matching intent."""
    # TODO
    return None


# ── closure check ─────────────────────────────────────────────────────
async def closure_check(run_id: str) -> tuple[float, list[dict]]:
    """For every (Tax × binding_force × autónomo entity) triple, assert there's
    at least one fresh in-force :Norm. Return (closure_pct, gaps)."""
    # TODO: enumerate the matrix from enums + query corpus graph
    return 1.0, []


def worst_error_rate(per_channel: dict[str, float]) -> float:
    return max(per_channel.values()) if per_channel else 0.0
