"""Telemetry stream + run reports.

Events flow:
  runtime tier-3 doc_graph nodes → publish_event(...)  →
  in-process queue (or Redis pub/sub for multi-process) →
  engineering/corpus_collection_run monitor consumes →
  ALSO drained to a structured log sink (stdout JSONL, OTel optional)

Reports:
  At end of every collection run, write_run_report_to_hivemind writes a
  decision row to HiveMind workspace=spain-tax with the run's metrics.
  This is the audit trail of every collection that ever happened.
"""

from __future__ import annotations
import json
import sys
from datetime import datetime


async def publish_event(kind: str, channel_id: str, detail: dict) -> None:
    """One log line per event. JSONL to stdout for now; structured sink later."""
    print(json.dumps({
        "ts": datetime.utcnow().isoformat(),
        "kind": kind,
        "channel_id": channel_id,
        **detail,
    }), file=sys.stderr, flush=True)


async def write_run_report_to_hivemind(state: dict) -> None:
    """Append a decision row to HiveMind workspace=spain-tax with this run's
    summary: actors crawled, doc count, cost, coverage, errors, snapshot uri."""
    # TODO: import HiveMind client; record_decision with structured payload
    pass


async def write_delta_report(state: dict) -> None:
    """Compact delta-run summary to stdout + HiveMind."""
    pass


async def write_targeted_report(state: dict) -> None:
    pass
