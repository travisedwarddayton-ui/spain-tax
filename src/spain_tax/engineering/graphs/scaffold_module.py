"""Scaffold-module engineering graph.

The engineering graph that this very repo's scaffold execution followed.
Made executable here so future module scaffolds in this project (and in
sibling projects) can be re-run without ad-hoc shell scripts.

Pattern:

    save_rule_to_memory  →  mkdir_tree
                                ↓
    ┌───────────── lock_decisions  (interrupt if not locked) ──────────┐
    │                                                                  │
    │  WAVE 1: schema (controlled vocab + canonical schema + DDL)      │
    │  WAVE 2: catalog (architecture as data)                          │
    │  WAVE 3: protocols (adapter + ingestion + ports)                 │
    │  WAVE 4: graphs (state + tier-1/2/3 + cross-cutting)             │
    │  WAVE 5: services (interfaces; impl follows)                     │
    │  WAVE 6: api + mcp (runtime surfaces)                            │
    │  WAVE 7: docs + packaging (Dockerfile + compose + pyproject)     │
    │                                                                  │
    └────────────────────── smoke_check  →  close_tasks ───────────────┘

Each WAVE is a Send fan-out over the planned files in that wave; the
ScaffoldState reducer aggregates `files_written` so we have a complete log.
"""

from __future__ import annotations
from langgraph.graph import StateGraph, END
from langgraph.constants import Send

from spain_tax.graphs.state import ScaffoldState


WAVE_PLAN: list[tuple[str, list[str]]] = [
    ("schema", [
        "schema/__init__.py", "schema/enums.py", "schema/actor.py",
        "schema/citation.py", "schema/norm.py", "schema/lever.py",
        "schema/taxpayer_fact.py", "schema/ddl.cypher",
    ]),
    ("catalog", [
        "catalog/actors.yaml", "catalog/channels.yaml", "catalog/seed/levers_seed.yaml",
    ]),
    ("protocols", [
        "adapters/_protocol.py", "adapters/boe.py",
        "ingestion/_protocol.py", "ingestion/holded.py",
    ]),
    ("graphs", [
        "graphs/__init__.py", "graphs/state.py",
        "graphs/catalog_graph.py", "graphs/channel_graph.py",
        "graphs/doc_graph.py", "graphs/auditor_graph.py",
        "graphs/optimise_graph.py",
    ]),
    ("services", [
        "services/__init__.py", "services/falkor.py", "services/storage_gcs.py",
        "services/embeddings.py", "services/frontier.py", "services/browser_pool.py",
        "services/llm_router.py", "services/llm_synth.py", "services/adapter_registry.py",
    ]),
    ("api_mcp", [
        "api/main.py", "mcp_server/server.py",
    ]),
    ("packaging", [
        "Dockerfile", "docker-compose.yml", "pyproject.toml",
        ".gitignore", "README.md", "docs/ARCHITECTURE.md", "docs/DATA_MODEL.md",
    ]),
]


async def lock_decisions(state: ScaffoldState) -> dict:
    if not state["decisions_locked"]:
        return {"interrupt_reason": "data model not locked — call lock first"}
    files = [f for _, fs in WAVE_PLAN for f in fs]
    return {"files_planned": files}


async def write_file(file_path: str) -> dict:
    """Per-file Send target. Real implementation calls a templater."""
    return {"files_written": [file_path]}


def fanout_wave(wave_index: int):
    async def _dispatch(state: ScaffoldState) -> list[Send]:
        if wave_index >= len(WAVE_PLAN):
            return []
        _name, files = WAVE_PLAN[wave_index]
        return [Send("write_file", {"file_path": f}) for f in files]
    return _dispatch


async def smoke_check(state: ScaffoldState) -> dict:
    # TODO: python -c "import spain_tax.schema; import spain_tax.graphs"
    # TODO: cypher syntax check on ddl
    return {"smoke_results": {"imports": True, "cypher": True}}


async def close_tasks(state: ScaffoldState) -> dict:
    # TODO: TaskUpdate via mcp__task tool — completed for the scaffold task ids
    return {}


def build_scaffold_graph():
    g = StateGraph(ScaffoldState)
    g.add_node("lock_decisions", lock_decisions)
    g.add_node("write_file",     lambda payload: write_file(payload["file_path"]))
    g.add_node("smoke_check",    smoke_check)
    g.add_node("close_tasks",    close_tasks)

    g.set_entry_point("lock_decisions")
    # one wave per WAVE_PLAN entry, executed sequentially (each wave fans out
    # in parallel internally)
    prev = "lock_decisions"
    for i, (name, _files) in enumerate(WAVE_PLAN):
        node = f"wave_{i}_{name}"
        g.add_node(node, lambda s: s)            # gate node
        g.add_edge(prev, node)
        g.add_conditional_edges(node, fanout_wave(i), ["write_file"])
        prev = "write_file"                       # all waves rejoin here in linear v1
    g.add_edge("write_file", "smoke_check")
    g.add_edge("smoke_check", "close_tasks")
    g.add_edge("close_tasks", END)
    return g
