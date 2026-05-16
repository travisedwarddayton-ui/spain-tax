# spain-tax

Spanish tax + accounting RAG corpus for **autónomos** and **accountants**.
Ships as a **single FalkorDB container** with an HTTP + MCP query surface.

> Status: scaffold (data model locked, ETL graphs scaffolded, adapters in
> progress).

## What's in the box

- **Normativa graph** — ~50 normative actors across EU / Constitucional /
  Estado / CCAA / Foral PV+Navarra. Every doc carries provenance, binding
  force, taxes/regimes/accounting topics touched, and audience scores.
- **Lever catalog** — first-class `:Lever` nodes ground in `:Norm` and
  defended by `:Consulta` / `:ResolucionEA`. The optimisation index that an
  agent actually queries: "show me every legal lever an autónomo in
  estim_directa can pull this fiscal year."
- **Per-tenant facts** — `:TaxpayerFact` label space, ingested at runtime
  from Holded / manual / bank feed. Multi-tenancy via per-taxpayer
  FalkorDB graph (`spain_tax_<taxpayer_id>`).
- **Dual embeddings** — `voyage-law-2` (legal) + `voyage-finance-2`
  (accounting). Same node may carry both vectors when dual-domain.

## Architecture

```
Crawler (workbench)                  Container (deliverable)
─────────────────────                ──────────────────────
LangGraph ETL                        FalkorDB (corpus baked)
  catalog → channel → doc            FastAPI :8080
  + auditor (cron)                     /retrieve  /optimise
  + optimise (per-tenant)              /facts/ingest /tenants
                                     MCP :8081 (Claude)
   raw → GCS                         BYO synth LLM via env
   structured → FalkorDB               default Qwen3.6 local
   parsers/manifest → GCS              alt    Haiku 4.5 cloud
```

## Data model

7 + 1 locked decisions — see [`docs/DATA_MODEL.md`](docs/DATA_MODEL.md).

## Engineering rule

Per `feedback_langgraph_for_value_streams`, every value stream — including
engineering work like scaffolding, eval runs, and image bakes — is a
LangGraph. See `engineering/graphs/`.

## Layout

```
schema/         canonical types — :Norm, :Lever, :TaxpayerFact, :Actor + DDL
catalog/        actors.yaml (~50), channels.yaml (~25), seed/levers_seed.yaml (~30)
adapters/       channel adapters (one per publication channel; protocol in _protocol.py)
ingestion/      per-tenant fact adapters (Holded, manual, bank — separate protocol)
graphs/         runtime LangGraphs (catalog/channel/doc/auditor/optimise)
engineering/    engineering LangGraphs (scaffold, eval, release)
services/       side-effect ports (falkor, gcs, embeddings, frontier, browser, llm_*)
api/            FastAPI runtime
mcp_server/     stdio MCP runtime
scripts/        operational entry points (apply_ddl, run_full_crawl, snapshot)
docs/           ARCHITECTURE.md, DATA_MODEL.md, DEPLOYMENT.md
eval/           audience-balanced query set + harness
```

## Quickstart (dev)

```bash
docker compose up -d falkor redis-frontier
python -m scripts.apply_ddl --graph spain_tax_corpus
python -m scripts.run_full_crawl --intent incremental
```

## Build the deliverable

```bash
python -m scripts.snapshot_corpus     # BGSAVE + tar → snapshot/
docker build -t spain-tax-rag:$(date +%Y.%m.%d) .
```
