# Architecture

## Data flow

```
┌─ FETCH ──────────┐  ┌─ TRANSFORM ────────┐  ┌─ LOAD ──────────┐
│ httpx /          │  │ extract_text +     │  │ FalkorDB        │
│ Playwright       ├─►│ parse_structure +  ├─►│ (Cypher MERGE)  │
│ pool             │  │ classify + embed   │  │                 │
└────────┬─────────┘  └────────┬───────────┘  └─────────────────┘
         │                     │
         ▼ stream upload       ▼ stream upload (optional)
┌──────────────────────────────────────────────────────────────┐
│  gs://spain-tax-corpus-eu/  (europe-southwest1)              │
│   raw/<sha256>.{html,pdf,xml}                                │
│   clean/<canonical_id>.md                                    │
│   manifest/<run_id>.jsonl                                    │
│   parsers/<channel>/<version>.py                             │
└──────────────────────────────────────────────────────────────┘
```

Workbench writes ~zero to its own SSD. Stream from socket → BytesIO →
GCS upload → in-memory parse → Cypher MERGE. Tempfiles only for PDFs
larger than threshold (e.g. AEAT Manuales) and they go to /tmp.

## LangGraph topology

Three runtime tiers + cross-cutting auditor + per-tenant optimise:

| Tier | Graph | Checkpointer | Concurrency | LLM use |
|---|---|---|---|---|
| 1 | `catalog_graph` | PostgresSaver | sequential waves | select_targets |
| 2 | `channel_graph` | PostgresSaver | per-channel | none |
| 3 | `doc_graph` | SqliteSaver | per-doc | classify, repair |
| — | `auditor_graph` | PostgresSaver | cron | drift detect |
| — | `optimise_graph` | per-request | per-tenant | synthesize |

`Send` API for fan-out at every tier boundary. `interrupt()` for HITL on
parser-repair exhaustion or anti-bot challenges.

## Multi-tenancy

Per-taxpayer FalkorDB graph: `spain_tax_<taxpayer_id>`. Provisioning
clones the corpus graph (which is shared content) and applies the DDL,
then inserts the `:Taxpayer` root node. Runtime API requires
`X-Taxpayer-Id` header for any endpoint that touches `:TaxpayerFact`.

## LLM split

| Job | Model | Where |
|---|---|---|
| Query domain router | tiny local (Qwen 0.5B / embedding fast-path) | in container |
| Parser repair | Qwen3.6 27B local | workbench (build-time only) |
| Classify (per-norm) | Qwen3.6 27B local | workbench (build-time only) |
| Synthesize (per-query) | OpenAI-compat client; default Qwen3.6 local, alt Haiku 4.5 | configured via env |

Per `feedback_local_only`, the default ships pointing at Travis's Qwen3.6.
Cloud option (Haiku) is documented for downstream deployers.

## Single-container shape

```
spain-tax-rag (one image, ~7-9 GB)
├─ FalkorDB on :6379 (corpus baked into /data/dump.rdb)
├─ FastAPI on :8080 (/retrieve /optimise /facts/ingest /tenants /healthz /manifest)
└─ MCP stdio on :8081 (Claude tools)
```

Build is seconds: COPY the BGSAVE'd dump.rdb that the workbench produced.
The crawl itself is multi-day and lives on the workbench, not in
`docker build`.
