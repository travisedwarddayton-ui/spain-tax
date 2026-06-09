# spain-tax — the canonical model

**A knowledge system for Spanish *autónomos*, immigrants, and their accountants.**
It unifies three things that normally live in incompatible silos into one
per‑tenant graph:

1. **What the law says** — a bitemporal, citation‑aware corpus of Spanish tax &
   accounting *normativa* (EU → Constitución → Estado → CCAA → Foral).
2. **What you can legally do about it** — a first‑class catalog of optimisation
   **levers**, each grounded in specific norms and defended by doctrine, with
   *deterministic* euro‑impact arithmetic.
3. **Where you actually stand** — your real facts (from Holded / bank / manual)
   and your live standing across the **six Spanish administrative systems**
   (AEAT, DEHU, Seguridad Social, DGT, Extranjería, Padrón), every field carrying
   a **trust envelope** so the answer shows *confidence, not just values*.

Ships as a **single FalkorDB container** with an HTTP + MCP query surface.

> **Status.** Corpus + data model locked; RAG/retrieval + reranker live;
> per‑tenant optimise (Δ‑quota arithmetic) live; AEAT cross‑system capture live;
> the other five administrative systems authenticate and are in
> data‑extraction. See [System status](#system-status).

---

## Table of contents

- [The canonical model in one picture](#the-canonical-model-in-one-picture)
- [Layer 1 — The normative graph (the law)](#layer-1--the-normative-graph-the-law)
- [Layer 2 — The lever catalog (legal optimisation)](#layer-2--the-lever-catalog-legal-optimisation)
- [Layer 3 — Per‑tenant facts (the taxpayer)](#layer-3--per-tenant-facts-the-taxpayer)
- [Layer 4 — The unified admin profile (cross‑system standing)](#layer-4--the-unified-admin-profile-cross-system-standing)
- [The trust model](#the-trust-model)
- [The RAG / retrieval stack](#the-rag--retrieval-stack)
- [Architecture & data flow](#architecture--data-flow)
- [API surface](#api-surface)
- [System status](#system-status)
- [Tech stack & deployment](#tech-stack--deployment)
- [Engineering principles](#engineering-principles)
- [Repository layout](#repository-layout)
- [Quickstart](#quickstart)

---

## The canonical model in one picture

```
                        ┌──────────────────────────────────────────────┐
                        │            UNIFIED ADMIN PROFILE              │   Layer 4
                        │  identity spine (NIF/NIE)  ·  action queue    │   per-tenant,
                        │  6 systems × trust envelope  ·  cross-checks  │   DERIVED
                        └───────────────▲──────────────────────────────┘
                                        │ derived from
        ┌───────────────────────────────┼───────────────────────────────┐
        │                               │                               │
┌───────┴────────┐            ┌─────────┴─────────┐            ┌─────────┴─────────┐
│  PER-TENANT     │  applies   │   LEVER CATALOG   │  grounded  │  NORMATIVE GRAPH  │
│  FACTS          │◄──────────►│   :Lever          │◄──────────►│  :Norm            │   Layers
│  :TaxpayerFact  │  CLAIMED   │  precondition_fn  │  GROUNDED  │  bitemporal       │   3 · 2 · 1
│  :LineaFactura  │  _UNDER    │  evaluator_fn(Δ€) │  _IN       │  citation graph   │
│  :Deduction     │            │  EV / risk        │  DEFENDED  │  ~50 actors       │
│  spain_tax_<id> │            │                   │  _BY       │  EU→CCAA→Foral    │
└────────┬────────┘            └───────────────────┘            └─────────┬─────────┘
         │ ingested from                                                  │ retrieved via
   Holded · bank · manual                                          RAG (Qwen3 4096-d + reranker)
                                                                          │ captured from
                                          cert spine (FNMT .p12) ─► AEAT · DEHU · TGSS · DGT · Extranjería · Padrón
```

Everything is **per‑tenant** (FalkorDB graph `spain_tax_<taxpayer_id>`), every
side effect is a **LangGraph**, and every captured fact carries **provenance +
trust**.

---

## Layer 1 — The normative graph (the law)

A descriptive, citation‑aware, **bitemporal** corpus of Spanish + EU tax and
accounting law. This is the shared graph (`spain_tax_corpus`) every tenant reads.

**Super‑label `:Norm`** with sublabels by kind (`:Norm:Ley`, `:Norm:RD`,
`:Norm:Orden`, `:Norm:Sentencia`, `:Norm:Consulta`, `:Norm:ResolucionEA`, …) so a
single `embedding_law` vector index covers all law‑domain docs while sublabels
stay for filtering. ~50 normative **actors** span EU, Tribunal Constitucional,
Estado, the CCAA gazettes, and the Foral regimes (País Vasco + Navarra).

**Identity grammar** — every node has a canonical, round‑trippable id:

```
ES.LEY.35.2006[.art.27[.2[.b]]]    ES.RD.439.2007        ES.OM.HFP.1177.2024
ES.DGT.V0123.2024                  ES.TEAC.01234.2024    ES.STS.1234.2024.S3
PV.NF.BIZ.{num}.{year}             NAV.LF.{num}.{year}
EU.DIR.2006.112    EU.REG.952.2013    EU.STJUE.C.123.2024
LEVER.{tax}.{slug}
```

**Granularity & versioning.** Artículo + apartado are nodes (letras are offsets);
**bitemporal at the apartado level** (`text_valid_from/_to`, `[:VERSION_OF]` to
the logical apartado, `[:AMENDED_BY]` to the modifying instrument) so you can ask
"what did art. 27.2.b say *on the filing date of this period*."

**Edge taxonomy (families):** `STRUCTURAL` (HAS_LIBRO…HAS_APARTADO) · `CITATION`
(CITES{kind,strength,span}, RESOLVES) · `TEMPORAL` (MODIFIES, DEROGATES,
SUPERSEDES, VERSION_OF, AMENDED_BY) · `DOCTRINAL` (FOLLOWS, DISTINGUISHES,
OVERRULES, UNIFIES_CRITERION) · `CROSS_DOMAIN` (CONTABLE_PARA,
AFFECTS_BASE_IMPONIBLE, AFFECTS_REGIME, USES_FORM, IMPLEMENTS).

**Classification axis (closed vocab):** `taxes_touched`, `regimes_touched`,
`accounting_topics`, `entity_types`, `procedure_phases`, `forms_referenced`,
plus `autonomo_relevance` / `accountant_relevance` / `binding_force`.

**Sources & adapters** (`adapters/`, one per publication channel, protocol in
`_protocol.py`): BOE, AEAT *informa*, AECA, Catastro, CENDOJ, DGT, EUR‑Lex,
ICAC, ITSS, TC, TEAC, TJUE, the Foral gazettes, and the CCAA gazettes
(BOCM, BOPA, DOGC, DOGV, …).

---

## Layer 2 — The lever catalog (legal optimisation)

The optimisation index an agent actually queries: *"show me every legal lever an
autónomo in estimación directa can pull this fiscal year."*

`:Lever` is a **first‑class node**, not an edge — it composes with other levers
(`STACKS_WITH`, `CONFLICTS_WITH`, `ALTERNATIVE_TO`, `REQUIRES`), grounds in
multiple norms via `[:GROUNDED_IN {role}]`, and is `[:DEFENDED_BY]` doctrine
(DGT consultas, TEAC resolutions).

Each lever is **evaluable and deterministic**:

- `precondition_fn` — pure predicate `(taxpayer, period_state, facts, today) → PreconditionResult`
- `evaluator_fn` — pure Δ‑calculator `(taxpayer, period_state, facts, tarifa, today) → LeverImpact`
  — **counterfactual arithmetic, not simulation**: no Monte Carlo, no
  probabilistic inputs. "If you applied this lever to your *current* facts, here
  is the euro Δ under these explicit assumptions."
- **Risk decomposition** for ranking:
  `EV = Δquota × (1 − prob_challenge × prob_losing × cost_multiplier_if_lost / Δquota)`.

`optimise` is **fact‑driven**: it walks the tenant's facts → matches lever
preconditions → computes Δ‑quota → ranks by expected value, and surfaces the law
behind each move.

---

## Layer 3 — Per‑tenant facts (the taxpayer)

Each tenant gets an **isolated FalkorDB graph** `spain_tax_<taxpayer_id>`.

- **`:TaxpayerFact`** — invoices, expenses, assets, vehicles, inmuebles, with the
  fidelity optimisation actually needs: `payment_status/paid_at/paid_amount_eur`
  (so *criterio de caja* can be evaluated), multi‑currency
  (`currency/amount_original/fx_rate_at_date`), the full factura grammar
  (serie/número/rectificativa/recapitulativa/simplificada), `iva_treatment` +
  `iva_recoverable_pct` (prorrata), and `counterparty_relationship`.
- **`:LineaFactura`** — one node per invoice line (reclassifying a *single line*
  is a real optimisation move; whole‑invoice nodes lose this).
- **`:Deduction`**, **`:CategoryMapping`** (per‑tenant, override‑capable
  source→fiscal category mapping), **`:PeriodState`** (the per‑period running
  state the evaluators compute against).
- Fact edges: `OWNED_BY`, `IN_PERIOD`, `CLAIMED_UNDER`, `CLASSIFIED_AS`,
  `SUPPORTED_BY`, `CONTRADICTS`, `APPLIED{at,period}`.

Ingested from **Holded / bank feed / manual** (per‑tenant adapters, separate
protocol from the corpus channel adapters).

---

## Layer 4 — The unified admin profile (cross‑system standing)

The single‑page "primary point of contact" view — **derived** from raw per‑system
capture blocks. Canonical schema: `expat-admin-profile.schema.json v1.0.0`.

- **Identity spine** — the **NIF/NIE is the join key** across all six systems.
- **Six systems**, each a capture block + its own `pipelineHealth`:

  | System | Authority | Critical fields |
  |---|---|---|
  | **AEAT** | Hacienda | tax regime, next obligation, debt/aplazamiento, VIES, notifications, expedientes, fiscal address |
  | **DEHU** | electronic notifications | unread count, oldest‑unread date (a notification is *deemed delivered* after 10 days — high severity) |
  | **Seguridad Social** | TGSS / Import@ss | NUSS, RETA status, cuota mensual, al corriente, healthcare entitlement |
  | **DGT** | Tráfico | licence, categories/validity, points, vehicles+ITV, fines |
  | **Extranjería** | + Policía Nacional | permit type, authorisation status/validity, **TIE card expiry (separate portal)** |
  | **Padrón** | municipal | municipality, registered address, status, renewal due (non‑EU: every 2y) |

- **Action queue** — one unified, severity‑ranked list of everything
  time‑sensitive across all systems (filings, document expiries, unread legal
  notifications, debts, renewals). Items the pipeline *can't yet read* appear as
  `severity:"unknown"` **gaps** — never as "nothing due."
- **Cross‑checks** — NIF consistency, fiscal‑address vs padrón vs Extranjería
  address, surfacing silent data drift.
- **Auth spine** — one **FNMT‑RCM `.p12`** authenticates across systems; one cert
  failing at one authority does not invalidate it elsewhere.

---

## The trust model

Every captured field carries a trust envelope — the page renders *confidence*:

| Trust | Meaning |
|---|---|
| `confirmed` | read directly from an authenticated source |
| `inferred` | derived / proxied / cross‑checked (flag before acting) |
| `unparsed` | endpoint authenticated but the parser returned nothing |
| `failed` | fetch/auth error, or source not attempted |

This is load‑bearing: it is *why* the system can be honest about partial
coverage (e.g. "your certificate authenticates to Seguridad Social, but the
cuota figure is still `unparsed`") instead of asserting a flat value.

---

## The RAG / retrieval stack

The descriptive corpus is served by a small‑to‑big, reranked vector pipeline.

- **Chunking** — `:PdfDoc` → `:PdfChunk` (≈16 KB **parent** chunks, for context)
  → `:PdfSubChunk` (≈512‑token **children**, what gets embedded). Retrieve on the
  child, return the parent. (`services/chunking.py`, `scripts/etl_pdf_chunks.py`.)
- **Embeddings** — **Qwen3‑Embedding‑8B, 4096‑d** (Matryoshka‑native), GPU‑only,
  with an instruction‑prefixed asymmetric query path. (`services/embeddings.py`.)
  Legacy dual `voyage-law-2` / `voyage-finance-2` vectors remain supported per
  node for dual‑domain docs.
- **Reranking** — **Qwen3‑Reranker** cross‑encoder (yes/no logit softmax) over the
  vector candidates. (`services/reranker.py`.)
- **Synthesis** — `services/answer.py`: expand the query to Spanish for recall,
  detect the asker's language, and answer **in that language** with the law cited.
- FalkorDB vector indexes are declared in `schema/ddl.cypher`
  (`:Norm`, `:Lever`, `:PdfChunk`, `:PdfSubChunk`).

---

## Architecture & data flow

```
  CORPUS BUILD (workbench)                     PER-TENANT RUNTIME (container)
  ───────────────────────                      ─────────────────────────────
  LangGraph ETL                                FastAPI :8080
   catalog → channel → doc                       /retrieve /ask /chat
   ontology build → validate                     /optimise /revision-fiscal
   pdf crawler → chunk → embed                   /facts/ingest /tenants
   + auditor (cron)                             MCP :8081 (Claude)
                                               BYO synth LLM via env:
   raw  → GCS / local NVMe (CAS)                 default Qwen3 (local, GPU)
   structured → FalkorDB (baked)                 alt     Haiku 4.5 (cloud)

  CROSS-SYSTEM CAPTURE (per-tenant)
  ─────────────────────────────────
  cert spine (.p12, per-tenant) ─► cert mTLS / Cl@ve-SAML ─► headless render
        ─► LLM extraction (schema-driven) ─► MERGE into spain_tax_<id>
        ─► derive unified admin profile (trust-enveloped)
```

---

## API surface

FastAPI on `:8080` (full schema at `/` / OpenAPI):

| Method · Route | Purpose |
|---|---|
| `POST /retrieve` | vector + reranked retrieval over the corpus |
| `POST /ask` | retrieve → synthesise a cited answer (caller's language) |
| `GET  /chat` | minimal chat console |
| `POST /optimise` | fact‑driven lever enumeration → ranked Δ‑quota (header `X‑Taxpayer‑Id`) |
| `POST /revision-fiscal` | pre‑audit branch of optimise (find risk before AEAT does) |
| `POST /facts/ingest` | per‑tenant fact ingestion (Holded/manual/bank; `X‑Taxpayer‑Id`) |
| `POST /tenants` | provision a per‑taxpayer graph |
| `GET  /healthz` · `GET /manifest` | health + corpus manifest/provenance |

---

## System status

| Capability | State |
|---|---|
| Normative corpus + ontology + identity grammar | **locked** |
| RAG retrieval + Qwen3 4096‑d embeddings + reranker | **live** |
| Lever catalog + deterministic Δ‑quota optimise | **live** |
| Per‑tenant facts (Holded/manual/bank) + isolation | **live** |
| Unified admin profile (canonical schema) | **live** |
| **AEAT** capture (16 endpoints, cert mTLS, LLM extract) | **live — real data** |
| **SegSocial / Extranjería** | cert **authenticates**; data extraction in progress |
| **DEHU / DGT / Padrón** | wired; blocked on portal infra / interactive flows |

---

## Tech stack & deployment

- **Graph:** FalkorDB (single container is the deliverable; corpus baked in,
  per‑tenant graphs created at runtime).
- **API:** FastAPI (`:8080`) + stdio MCP server (`:8081`).
- **Embeddings/rerank:** Qwen3‑Embedding‑8B (4096‑d) + Qwen3‑Reranker, **GPU‑only**.
- **Synthesis LLM:** BYO via env — default local **Qwen3** (OpenAI‑compatible),
  alternative **Claude Haiku 4.5** cloud.
- **Storage:** content‑addressed raw store on GCS *or* local NVMe (`storage_gcs.py`).
- **Secrets:** per‑tenant, encrypted at rest; the cert spine is the auth root.

Build the deliverable:

```bash
python -m scripts.snapshot_corpus            # BGSAVE + tar → snapshot/
docker build -t spain-tax-rag:$(date +%Y.%m.%d) .
```

---

## Engineering principles

1. **Every value stream is a LangGraph** — ETL, eval, image bakes, *and* every
   gov‑system capture. Reusable, portable, idempotent artifacts (`engineering/graphs/`).
2. **Idempotent + per‑tenant** — `MERGE`/upsert everywhere; re‑runs converge
   (`entities_delta → 0`); `tenantId` threaded throughout; scales to thousands.
3. **Deterministic arithmetic, not simulation** — lever impacts are explicit
   counterfactual Δ‑quota, never Monte Carlo.
4. **Trust, not assertion** — every captured field carries provenance; gaps are
   surfaced, never faked.
5. **Generic, not bespoke** — identity comes from each tenant's cert; nothing is
   hardcoded to one user.

---

## Repository layout

```
schema/         canonical types — :Norm, :Lever, :TaxpayerFact, :Actor + ddl.cypher
catalog/        actors.yaml (~50), channels.yaml (~25), seed/levers_seed.yaml
adapters/       corpus channel adapters (BOE, AEAT, CCAA, foral, EU, courts…)
ingestion/      per-tenant fact adapters (Holded, bank, manual)
graphs/         runtime LangGraphs (catalog/channel/doc/auditor/optimise/eval…)
engineering/    engineering LangGraphs (corpus collection, ontology build/validate, crawlers)
services/       side-effect ports (falkor, gcs, embeddings, reranker, chunking, answer, llm_*)
api/            FastAPI runtime          mcp_server/  stdio MCP runtime
scripts/        operational entry points (apply_ddl, run_full_crawl, etl_pdf_chunks, snapshot)
docs/           ARCHITECTURE.md, DATA_MODEL.md, decisions/ (ADRs), methodology/
eval/           audience-balanced query set + harness
```

---

## Quickstart

```bash
docker compose up -d falkor redis-frontier
python -m scripts.apply_ddl       --graph spain_tax_corpus
python -m scripts.run_full_crawl  --intent incremental
python -m scripts.etl_pdf_chunks  --graph spain_tax_corpus   # small-to-big + embed
uvicorn spain_tax.api.main:app --port 8080
```

The data model is locked in [`docs/DATA_MODEL.md`](docs/DATA_MODEL.md); the
architecture in [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md); sourcing in
[`docs/SOURCES.md`](docs/SOURCES.md); design history in
[`docs/decisions/`](docs/decisions/).
