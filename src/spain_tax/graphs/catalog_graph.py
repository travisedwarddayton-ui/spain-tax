"""Tier 1 — catalog graph (the orchestrator).

Drives a full crawl run. Reads `catalog/actors.yaml`, picks targets per
intent ("full" | "incremental" | "actor:DGT" | "backfill 2018-2020"),
topo-sorts by dependency (state laws first, then anything that cites them),
dispatches channel sub-graphs in parallel, aggregates reports, snapshots
FalkorDB.

Runs against the corpus graph (not per-tenant). PostgresSaver checkpointer
for multi-day resumability.
"""

from __future__ import annotations
import asyncio
from datetime import datetime
from pathlib import Path

from langgraph.graph import StateGraph, END
from langgraph.constants import Send

from spain_tax.graphs.state import CatalogState


# ──────────────────────────────────────────────────────────────────────
# Wave plan — actors run in waves so dependencies are honoured.
# Wave 0 must complete before wave 1, etc. Within a wave, full parallelism.
# ──────────────────────────────────────────────────────────────────────
WAVE_PLAN: list[list[str]] = [
    # Wave 0: state primary law (everything else cites this)
    [
        "ES.LEGISLATIVO.CORTES",
        "ES.EJECUTIVO.GOBIERNO_RDL",
        "ES.EJECUTIVO.GOBIERNO_RD",
        "ES.EJECUTIVO.HFP_OM",
    ],
    # Wave 1: regulators that depend on state primary
    [
        "ES.REGULADOR.ICAC_RES",
        "ES.REGULADOR.ICAC_CONS",
        "ES.REGULADOR.ICAC_NTA",
        "ES.REGULADOR.CATASTRO",
        "ES.REGULADOR.DGSJFP",
        "EU.LEGISLATIVO.CONSEJO",
        "EU.EJECUTIVO.COMISION",
    ],
    # Wave 2: doctrine + jurisprudence (cite waves 0+1)
    [
        "ES.DOCTRINAL.DGT",
        "ES.DOCTRINAL.AEAT_MANUALES",
        "ES.DOCTRINAL.AEAT_INFORMA",
        "ES.DOCTRINAL.AEAT_PLAN_CONTROL",
        "ES.ECON_ADMIN.TEAC",
        "ES.ECON_ADMIN.TEAR",
        "ES.JUDICIAL.TS_S3",
        "ES.JUDICIAL.AN_S3",
        "ES.JUDICIAL.TSJ",
        "ES.JUDICIAL.TC",
        "EU.JUDICIAL.TJUE",
    ],
    # Wave 3: regional + adjacent regulators
    [
        "ES.CCAA.MAD", "ES.CCAA.CAT",
        "PV.LEGISLATIVO.JJGG_AVA", "PV.LEGISLATIVO.JJGG_BIZ", "PV.LEGISLATIVO.JJGG_GIP",
        "PV.DOCTRINAL.HF_AVA",
        "NAV.LEGISLATIVO.PARLAMENTO", "NAV.DOCTRINAL.HF",
        "ES.SEG_SOC.TGSS", "ES.SEG_SOC.ITSS", "ES.SEG_SOC.SEPE",
        "ES.PARA_FISCAL.MUT_ABOGACIA", "ES.PARA_FISCAL.HNA",
        "ES.ADUANAS.AEAT_DEPT",
    ],
    # Wave 4: soft / persuasive
    [
        "ES.SOFT.AECA",
        "OECD.SOFT.MTC",
    ],
]


# ──────────────────────────────────────────────────────────────────────
async def load_catalog(state: CatalogState) -> dict:
    """Load actors.yaml + channels.yaml; materialise into Actor objects."""
    import yaml
    from spain_tax.schema.actor import Actor
    from spain_tax.schema.enums import Jurisdiction, Branch, BindingForce

    actors_path = Path(__file__).resolve().parents[1] / "catalog" / "actors.yaml"
    raw = yaml.safe_load(actors_path.read_text(encoding="utf-8"))
    actors = []
    for a in raw.get("actors") or []:
        try:
            actors.append(Actor(
                actor_id=a["actor_id"],
                jurisdiction=Jurisdiction(a["jurisdiction"]),
                branch=Branch(a["branch"]),
                organism=a["organism"],
                short_name=a["short_name"],
                binding_force=BindingForce(a["binding_force"]),
                channel_id=a["channel_id"],
                autonomo_relevance=float(a.get("autonomo_relevance", 0.5)),
                accountant_relevance=float(a.get("accountant_relevance", 0.5)),
                notes=a.get("notes", ""),
                license=a.get("license", "public_domain"),
            ))
        except (KeyError, ValueError):
            continue   # skip malformed; auditor surfaces gaps
    return {"catalog": actors, "started_at": datetime.utcnow()}


async def select_targets(state: CatalogState) -> dict:
    """Resolve `intent` → list of actor_ids to crawl this run.

    Intents:
      'full'                        → every actor in catalog
      'incremental'                 → every actor (delta-walk inside channel_graph)
      'actor:<actor_id>'            → exactly one actor
      'wave:<n>'                    → only that wave
      'backfill <year_from>-<year_to>' → handled by targeted_refresh, not here
    """
    intent = state.get("intent", "full")
    catalog_ids = {a.actor_id for a in state["catalog"]}

    if intent == "full" or intent == "incremental":
        targets = [a.actor_id for a in state["catalog"]]
    elif intent.startswith("actor:"):
        wanted = intent.split(":", 1)[1]
        targets = [wanted] if wanted in catalog_ids else []
    elif intent.startswith("wave:"):
        try:
            wi = int(intent.split(":", 1)[1])
            targets = [a for a in WAVE_PLAN[wi] if a in catalog_ids]
        except (ValueError, IndexError):
            targets = []
    else:
        targets = [a.actor_id for a in state["catalog"]]

    return {"targets": targets}


async def compute_dep_waves(state: CatalogState) -> dict:
    """Filter the WAVE_PLAN to selected targets; preserve wave structure."""
    targets = set(state["targets"])
    waves = [[a for a in wave if a in targets] for wave in WAVE_PLAN]
    waves = [w for w in waves if w]   # drop empty
    return {"dep_waves": waves, "current_wave": 0}


async def dispatch_channels(state: CatalogState) -> list[Send]:
    """Send the current wave's actors to channel_graph in parallel."""
    waves = state["dep_waves"]
    wi = state["current_wave"]
    if wi >= len(waves):
        return []

    # Resolve actor → channel via the catalog
    actor_to_channel = {a.actor_id: a.channel_id for a in state["catalog"]}
    sends: list[Send] = []
    for actor_id in waves[wi]:
        channel_id = actor_to_channel.get(actor_id)
        if not channel_id:
            continue
        sends.append(Send("channel_graph", {
            "actor_id":         actor_id,
            "channel_id":       channel_id,
            "run_id":           state["run_id"],
            "parser_version":   "",                # adapter sets on init
            "discovered_urls":  [],
            "deduped_urls":     [],
            "fetched_count":    0,
            "parsed_count":     0,
            "indexed_count":    0,
            "failures":         [],
            "coverage_pct":     None,
        }))
    return sends


async def aggregate(state: CatalogState) -> dict:
    """Wave complete; advance to next."""
    return {"current_wave": state["current_wave"] + 1}


async def snapshot_falkordb(state: CatalogState) -> dict:
    """BGSAVE the corpus graph + emit run report."""
    from spain_tax.services.falkor import bgsave_and_archive
    try:
        snapshot_uri = await bgsave_and_archive(state["run_id"])
    except Exception:
        snapshot_uri = None
    return {"snapshot_uri": snapshot_uri} if snapshot_uri else {}


def _next(state: CatalogState) -> str:
    return "dispatch_channels" if state["current_wave"] < len(state["dep_waves"]) else "snapshot_falkordb"


def build_catalog_graph():
    g = StateGraph(CatalogState)
    g.add_node("load_catalog",       load_catalog)
    g.add_node("select_targets",     select_targets)
    g.add_node("compute_dep_waves",  compute_dep_waves)
    g.add_node("aggregate",          aggregate)
    g.add_node("snapshot_falkordb",  snapshot_falkordb)
    g.set_entry_point("load_catalog")
    g.add_edge("load_catalog",       "select_targets")
    g.add_edge("select_targets",     "compute_dep_waves")
    g.add_conditional_edges("compute_dep_waves", dispatch_channels, ["channel_graph"])
    g.add_edge("channel_graph",      "aggregate")
    g.add_conditional_edges("aggregate", _next, {
        "dispatch_channels": "compute_dep_waves",
        "snapshot_falkordb": "snapshot_falkordb",
    })
    g.add_edge("snapshot_falkordb",  END)
    return g
