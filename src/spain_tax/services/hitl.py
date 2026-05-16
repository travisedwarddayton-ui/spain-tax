"""Human-in-the-loop interrupt routing.

When a graph calls interrupt(), this service is responsible for:
  - publishing the interrupt to wherever the operator looks
  - persisting the pending interrupt in a queryable store
  - exposing a resume primitive

Default sinks:
  1. stderr structured log (always)
  2. /tmp/spain-tax-interrupts.jsonl  (file tail-able by operator)
  3. Optional: Telegram via telegram-bridge (if TELEGRAM_BRIDGE_URL set)
  4. Optional: claude-mcp tool surface so a Claude session can resolve

Per feedback_no_login_loops + escalate_care_with_stakes:
  - We do NOT auto-resolve interrupts.
  - We do NOT loop / retry.
  - The interrupt waits for a deliberate human resume.
"""

from __future__ import annotations
import json
import os
import sys
from datetime import datetime


INTERRUPT_FILE = "/tmp/spain-tax-interrupts.jsonl"


async def publish_interrupt(run_id: str, reason: str, state: dict) -> None:
    """Publish to all configured sinks. Never raises."""
    payload = {
        "ts": datetime.utcnow().isoformat(),
        "run_id": run_id,
        "reason": reason,
        "state_excerpt": _excerpt(state),
    }
    line = json.dumps(payload)

    # 1. stderr
    print(f"[INTERRUPT] {line}", file=sys.stderr, flush=True)

    # 2. file
    try:
        with open(INTERRUPT_FILE, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass

    # 3. telegram-bridge (if configured)
    bridge = os.environ.get("TELEGRAM_BRIDGE_URL")
    if bridge:
        # TODO: POST to bridge with markdown summary
        pass


async def route_interrupt(event: dict) -> None:
    """Called by monitor_loop when the runtime subgraph emits an interrupt event."""
    await publish_interrupt(event.get("run_id", "?"),
                             event.get("reason", "runtime_interrupt"),
                             event)


async def list_pending_interrupts() -> list[dict]:
    """Operator query: what's blocked waiting on me?"""
    if not os.path.exists(INTERRUPT_FILE):
        return []
    out = []
    with open(INTERRUPT_FILE, encoding="utf-8") as fh:
        for line in fh:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def _excerpt(state: dict) -> dict:
    """Pull only the keys an operator needs to make the decision."""
    keys = ("run_id", "intent", "preflight_results", "blocking_repairs_needed",
            "budget", "closure_pct", "closure_gaps", "abort_reason")
    return {k: state.get(k) for k in keys if k in state}
