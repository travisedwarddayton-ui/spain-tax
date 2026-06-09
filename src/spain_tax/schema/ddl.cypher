// ──────────────────────────────────────────────────────────────────────
// Spain Tax/Accounting RAG — FalkorDB DDL
// Locked 2026-05-14
// Applied by scripts/apply_ddl.py to every tenant graph at provision time.
// ──────────────────────────────────────────────────────────────────────

// ── Uniqueness ────────────────────────────────────────────────────────
// FalkorDB unique constraints are issued via the Redis GRAPH.CONSTRAINT
// command, not Cypher CREATE CONSTRAINT. Application code uses MERGE on
// the canonical key for idempotency, which gives equivalent guarantees
// without needing graph-level constraint enforcement.

// ── :Norm secondary indexes ───────────────────────────────────────────
CREATE INDEX FOR (n:Norm) ON (n.actor_organism);
CREATE INDEX FOR (n:Norm) ON (n.binding_force);
CREATE INDEX FOR (n:Norm) ON (n.kind);
CREATE INDEX FOR (n:Norm) ON (n.in_force_from, n.in_force_to);
CREATE INDEX FOR (n:Norm) ON (n.text_valid_from, n.text_valid_to);
CREATE INDEX FOR (n:Norm) ON (n.taxes_touched);
CREATE INDEX FOR (n:Norm) ON (n.regimes_touched);
CREATE INDEX FOR (n:Norm) ON (n.accounting_topics);
CREATE INDEX FOR (n:Norm) ON (n.entity_types);
CREATE INDEX FOR (n:Norm) ON (n.forms_referenced);
CREATE INDEX FOR (n:Norm) ON (n.autonomo_relevance);
CREATE INDEX FOR (n:Norm) ON (n.accountant_relevance);

// ── :Lever secondary indexes ──────────────────────────────────────────
CREATE INDEX FOR (l:Lever) ON (l.effect);
CREATE INDEX FOR (l:Lever) ON (l.taxes_touched);
CREATE INDEX FOR (l:Lever) ON (l.applicability_regimes);
CREATE INDEX FOR (l:Lever) ON (l.applicability_entities);
CREATE INDEX FOR (l:Lever) ON (l.magnitude);
CREATE INDEX FOR (l:Lever) ON (l.risk);
CREATE INDEX FOR (l:Lever) ON (l.election_deadline_rule);

// ── :TaxpayerFact secondary indexes (per-tenant graph) ────────────────
CREATE INDEX FOR (f:TaxpayerFact) ON (f.taxpayer_id);
CREATE INDEX FOR (f:TaxpayerFact) ON (f.taxpayer_id, f.period_year);
CREATE INDEX FOR (f:TaxpayerFact) ON (f.taxpayer_id, f.period_year, f.period_quarter);
CREATE INDEX FOR (f:TaxpayerFact) ON (f.kind);
CREATE INDEX FOR (f:TaxpayerFact) ON (f.source, f.external_id);
CREATE INDEX FOR (f:TaxpayerFact) ON (f.pgc_account);

// ── Full-text indexes ─────────────────────────────────────────────────
CALL db.idx.fulltext.createNodeIndex({label: 'Norm',  stopwords: ['the','a','of']}, 'title', 'body_md');
CALL db.idx.fulltext.createNodeIndex({label: 'Lever', stopwords: ['the','a','of']}, 'name', 'description_md');

// ── Vector indexes (FalkorDB ≥ 4.0 syntax, full Qwen3-Embedding-8B 4096d) ──────
CREATE VECTOR INDEX FOR (n:Norm)  ON (n.embedding_law)   OPTIONS {dimension: 4096, similarityFunction: 'cosine'};
CREATE VECTOR INDEX FOR (n:Norm)  ON (n.embedding_acc)   OPTIONS {dimension: 4096, similarityFunction: 'cosine'};
CREATE VECTOR INDEX FOR (n:Norm)  ON (n.embedding_facts) OPTIONS {dimension: 4096, similarityFunction: 'cosine'};
CREATE VECTOR INDEX FOR (l:Lever) ON (l.embedding_law)   OPTIONS {dimension: 4096, similarityFunction: 'cosine'};

// ── :PdfDoc (2026-05-15): every PDF the crawler lands gets a node here. ─
//   Lookup keys for the indexer + the runtime retriever.
CREATE INDEX FOR (p:PdfDoc) ON (p.sha256);
CREATE INDEX FOR (p:PdfDoc) ON (p.source_url);
CREATE INDEX FOR (p:PdfDoc) ON (p.tier);
CREATE INDEX FOR (p:PdfDoc) ON (p.classifier_decision);
CREATE INDEX FOR (p:PdfDoc) ON (p.embed_status);
CALL db.idx.fulltext.createNodeIndex({label: 'PdfDoc', stopwords: ['the','a','of']}, 'filename', 'text_preview');
CREATE VECTOR INDEX FOR (p:PdfDoc) ON (p.embedding_law) OPTIONS {dimension: 4096, similarityFunction: 'cosine'};
CREATE VECTOR INDEX FOR (p:PdfDoc) ON (p.embedding_acc) OPTIONS {dimension: 4096, similarityFunction: 'cosine'};

// ── Small-to-big PDF chunking (2026-06-08) ───────────────────────────────────
//   :PdfChunk     = ~16 KB PARENT context block; stores full text, NO vector.
//                   This is what the retriever RETURNS to the LLM (info fit).
//   :PdfSubChunk  = ~512-token focused unit; structure-aware split, embedded
//                   with a contextual prefix → ONE 4096-d Qwen vector each.
//                   This is what the retriever RANKS on (high cosine).
//   :PdfDoc -[:HAS_CHUNK]-> :PdfChunk <-[:PART_OF]- :PdfSubChunk
CREATE INDEX FOR (c:PdfChunk) ON (c.chunk_id);
CREATE INDEX FOR (c:PdfChunk) ON (c.sha256);
CREATE INDEX FOR (c:PdfChunk) ON (c.seq);
CALL db.idx.fulltext.createNodeIndex({label: 'PdfChunk', stopwords: ['the','a','of']}, 'body_md');

CREATE INDEX FOR (s:PdfSubChunk) ON (s.subchunk_id);
CREATE INDEX FOR (s:PdfSubChunk) ON (s.chunk_id);
CREATE INDEX FOR (s:PdfSubChunk) ON (s.sha256);
CREATE INDEX FOR (s:PdfSubChunk) ON (s.embed_status);
CALL db.idx.fulltext.createNodeIndex({label: 'PdfSubChunk', stopwords: ['the','a','of']}, 'body_md');
CREATE VECTOR INDEX FOR (s:PdfSubChunk) ON (s.embedding_law) OPTIONS {dimension: 4096, similarityFunction: 'cosine'};

// ── v0.2 patch (2026-05-14): ingest fidelity, lever evaluability, ─────
// ── period state, reference tables (PGC / Tarifa / Form), category   ──
// ── mapping per tenant.                                              ──

// Uniqueness for new label spaces — same MERGE-idempotent strategy as above.

// Indexes — :LineaFactura
CREATE INDEX FOR (l:LineaFactura) ON (l.taxpayer_id);
CREATE INDEX FOR (l:LineaFactura) ON (l.factura_id);
CREATE INDEX FOR (l:LineaFactura) ON (l.pgc_account);
CREATE INDEX FOR (l:LineaFactura) ON (l.iva_treatment);

// Indexes — :PeriodState
CREATE INDEX FOR (p:PeriodState) ON (p.taxpayer_id);
CREATE INDEX FOR (p:PeriodState) ON (p.taxpayer_id, p.period_year);
CREATE INDEX FOR (p:PeriodState) ON (p.taxpayer_id, p.period_year, p.period_quarter);

// Indexes — :CategoryMapping
CREATE INDEX FOR (m:CategoryMapping) ON (m.taxpayer_id);
CREATE INDEX FOR (m:CategoryMapping) ON (m.taxpayer_id, m.source, m.source_category);
CREATE INDEX FOR (m:CategoryMapping) ON (m.overridden_by_user);

// Indexes — :PGCAccount
CREATE INDEX FOR (a:PGCAccount) ON (a.code);
CREATE INDEX FOR (a:PGCAccount) ON (a.pgc_version);
CREATE INDEX FOR (a:PGCAccount) ON (a.grupo);

// Indexes — :Tarifa
CREATE INDEX FOR (t:Tarifa) ON (t.year, t.ccaa);
CREATE INDEX FOR (t:Tarifa) ON (t.tax);

// Indexes — :Form
CREATE INDEX FOR (f:Form) ON (f.form_code);
CREATE INDEX FOR (f:Form) ON (f.year);
CREATE INDEX FOR (f:Form) ON (f.autonomo_relevant);

// Additional :TaxpayerFact indexes for v0.2 fields (per-tenant graph)
CREATE INDEX FOR (f:TaxpayerFact) ON (f.payment_status);
CREATE INDEX FOR (f:TaxpayerFact) ON (f.iva_treatment);
CREATE INDEX FOR (f:TaxpayerFact) ON (f.counterparty_relationship);
CREATE INDEX FOR (f:TaxpayerFact) ON (f.eligible_for);
CREATE INDEX FOR (f:TaxpayerFact) ON (f.vehicle_tipo);
CREATE INDEX FOR (f:TaxpayerFact) ON (f.inmueble_referencia_catastral);

// Additional :Lever indexes for the v0.2 evaluability fields
CREATE INDEX FOR (l:Lever) ON (l.precondition_kind);
CREATE INDEX FOR (l:Lever) ON (l.precondition_fn);

// ── :Category indexes (v0.3 taxonomy layer, 2026-05-15 PM) ────────────
// Hierarchical Spanish tax taxonomy. ~60 nodes loaded from
// catalog/taxonomy.yaml; each :Norm carries one or more
// [:CATEGORIZED_AS] edges placing it in the topic tree.
CREATE INDEX FOR (c:Category) ON (c.parent_canonical_id);
CREATE INDEX FOR (c:Category) ON (c.tax);
CREATE INDEX FOR (c:Category) ON (c.scope);

// ── :Deduction indexes (v0.4 ontology layer, 2026-05-16) ──────────────
// Claimable-item ontology. Seeds in catalog/seed/deductions_seed.yaml;
// long tail extracted by build_ontology_graph (Qwen 14B vLLM, retrieval-
// augmented). Every :Deduction whose formula is complete is implemented
// by exactly one auto-generated :Lever (IMPLEMENTS edge); the
// optimise_graph traverses Lever → Deduction → CITES → Norm.
CREATE INDEX FOR (d:Deduction) ON (d.canonical_id);
CREATE INDEX FOR (d:Deduction) ON (d.tax);
CREATE INDEX FOR (d:Deduction) ON (d.scope);
CREATE INDEX FOR (d:Deduction) ON (d.formula_type);
CREATE INDEX FOR (d:Deduction) ON (d.parent_canonical_id);
CREATE INDEX FOR (d:Deduction) ON (d.ccaa_scope);
CREATE INDEX FOR (d:Deduction) ON (d.seed_status);
CREATE INDEX FOR (d:Deduction) ON (d.extractor_model);
CALL db.idx.fulltext.createNodeIndex({label: 'Deduction', stopwords: ['the','a','of']}, 'name', 'description_es');

// ── :TaxpayerAttribute (declarative wizard slots used by :Deduction) ──
CREATE INDEX FOR (a:TaxpayerAttribute) ON (a.canonical_id);

// Edge taxonomy additions for v0.4:
//   [:CITES         {from_seed, from_extraction}]   deduction → norm
//   [:EXTRACTED_FROM {chunk_idx}]                    deduction → pdfdoc
//   [:SUBSUMES]                                       deduction → deduction (hierarchy)
//   [:IMPLEMENTS    {auto}]                           lever → deduction
//   [:CATEGORIZED_AS]                                 deduction → category (optional)

// ── :ValidationRun / :ValidationFinding (v0.5 audit trail, 2026-05-16) ─
// Output of engineering/graphs/validate_ontology_graph. The graph
// itself is a deterministic harness; Claude (the orchestrator) reads
// the verdict and applies semantic judgement. Findings live in-graph
// so historical trends are queryable.
CREATE INDEX FOR (r:ValidationRun) ON (r.run_id);
CREATE INDEX FOR (r:ValidationRun) ON (r.completed_at);
CREATE INDEX FOR (r:ValidationRun) ON (r.overall_grade);
CREATE INDEX FOR (f:ValidationFinding) ON (f.run_id);
CREATE INDEX FOR (f:ValidationFinding) ON (f.check_id);
CREATE INDEX FOR (f:ValidationFinding) ON (f.severity);
CREATE INDEX FOR (f:ValidationFinding) ON (f.target_id);
CREATE INDEX FOR (f:ValidationFinding) ON (f.dimension);

// Edge taxonomy additions for v0.5:
//   [:PRODUCED]   validation_run → validation_finding
//   [:EVALUATED]  validation_finding → deduction

// ── :RejectedSpec — never silently drop discoveries (v0.6, 2026-05-17) ─
// Every rejected_specs entry from build_ontology_graph now lands here
// as a node. Lets the slug-mining script + future analysis query why
// discoveries failed without re-running the whole build. Fingerprint
// MERGE key prevents duplicates across re-runs.
CREATE INDEX FOR (r:RejectedSpec) ON (r.fingerprint);
CREATE INDEX FOR (r:RejectedSpec) ON (r.run_id);
CREATE INDEX FOR (r:RejectedSpec) ON (r.reason_class);
CREATE INDEX FOR (r:RejectedSpec) ON (r.canonical_id_attempt);
CREATE INDEX FOR (r:RejectedSpec) ON (r.source_pdf_sha256);
CREATE INDEX FOR (r:RejectedSpec) ON (r.kind);

// Edge taxonomy additions for v0.3:
//   [:HAS_CHILD]              category → category   (taxonomy hierarchy)
//   [:CATEGORIZED_AS          norm → category       (classifier output)
//      {score, method, ref_keywords[]}]
//
// `method` enum: 'structural'|'keyword'|'lever_anchor'|'manual'

// ──────────────────────────────────────────────────────────────────────
// Edge taxonomy (additions for v0.2)
// ──────────────────────────────────────────────────────────────────────
//
// FACTURA ↔ LINE
//   [:HAS_LINEA]               factura → linea
//
// FACT ↔ NORM (eligibility)
//   [:ELIGIBLE_FOR]            fact|linea → norm    // what it COULD be claimed under
//                                                    // [:CLAIMED_UNDER] is a subset of these
//
// PGC ↔ NORM
//   [:DEDUCTIBLE_UNDER]        pgc_account → norm:Apartado   // IRPF/IS articles governing
//   [:GOVERNED_BY]             pgc_account → norm            // ICAC consultas + PGC valoración
//   [:MAPS_TO_FORM_LINE]       pgc_account → form (via casilla.aggregates_pgc_accounts)
//
// FORM ↔ NORM
//   [:CREATED_BY]              form → norm:Orden             // OM HFP creating the form-year
//   [:CASILLA_GOVERNED_BY]     form → norm:Apartado          // (modelled via casilla.governing_norm)
//
// TARIFA ↔ NORM
//   [:SOURCED_FROM]            tarifa → norm                 // leyes de PGE / leyes forales
//
// PERIOD STATE ↔ TAXPAYER ↔ LEVER
//   [:STATE_OF]                period_state → taxpayer
//   [:LEVER_APPLIES_TO_STATE]  lever → period_state          // computed at simulate-time
//
// CATEGORY MAPPING
//   [:MAPS_TO_PGC]             category_mapping → pgc_account
//   [:USED_BY]                 category_mapping → taxpayer

// ──────────────────────────────────────────────────────────────────────
// :FetchEvent — every fetch attempt is recorded (added 2026-05-14)
// Audit trail for the auditor + drift detection + quarantine policy.
// ──────────────────────────────────────────────────────────────────────
// :FetchEvent uniqueness via MERGE on event_id (UUID).

CREATE INDEX FOR (e:FetchEvent) ON (e.url);
CREATE INDEX FOR (e:FetchEvent) ON (e.channel_id);
CREATE INDEX FOR (e:FetchEvent) ON (e.run_id);
CREATE INDEX FOR (e:FetchEvent) ON (e.parse_status);
CREATE INDEX FOR (e:FetchEvent) ON (e.http_status);
CREATE INDEX FOR (e:FetchEvent) ON (e.started_at);
CREATE INDEX FOR (e:FetchEvent) ON (e.rate_limited);
CREATE INDEX FOR (e:FetchEvent) ON (e.blocked_anti_bot);
CREATE INDEX FOR (e:FetchEvent) ON (e.quarantined);
CREATE INDEX FOR (e:FetchEvent) ON (e.url, e.attempt_number);
CREATE INDEX FOR (e:FetchEvent) ON (e.url, e.parse_status, e.finished_at);

// FetchEvent edges
//   [:PRODUCED]                fetch_event → norm    (only if parse_status='ok')
//   [:RETRY_OF]                fetch_event → fetch_event   (chain of attempts)
//   [:DURING_RUN]              fetch_event → run     (engineering CollectionRun)

// ──────────────────────────────────────────────────────────────────────
// Edge taxonomy (informational — Cypher creates edges on demand, but the
// closed set below is what adapters and graphs are allowed to emit).
// ──────────────────────────────────────────────────────────────────────
//
// STRUCTURAL  (the document tree)
//   [:HAS_LIBRO] [:HAS_TITULO] [:HAS_CAPITULO] [:HAS_SECCION]
//   [:HAS_ARTICULO] [:HAS_APARTADO]
//
// CITATION  (with edge properties)
//   [:CITES   {kind, strength, span_start, span_end}]
//   [:RESOLVES]
//
// TEMPORAL
//   [:MODIFIES] [:DEROGATES] [:SUPERSEDES] [:VERSION_OF] [:AMENDED_BY]
//
// DOCTRINAL
//   [:FOLLOWS] [:DISTINGUISHES] [:OVERRULES] [:UNIFIES_CRITERION]
//
// CROSS-DOMAIN  (law ↔ accounting bridge)
//   [:CONTABLE_PARA] [:AFFECTS_BASE_IMPONIBLE]
//   [:AFFECTS_REGIME] [:USES_FORM] [:IMPLEMENTS]
//
// LEVER
//   [:GROUNDED_IN  {role: 'creates'|'develops'|'limits'|'interprets'}]
//   [:DEFENDED_BY]
//   [:CONFLICTS_WITH] [:REQUIRES] [:ALTERNATIVE_TO] [:STACKS_WITH]
//
// FACT  (per-tenant; only populated in tenant graph)
//   [:OWNED_BY]      fact → taxpayer
//   [:IN_PERIOD]     fact → period (or properties on fact)
//   [:CLAIMED_UNDER] fact → norm
//   [:CLASSIFIED_AS] fact → norm
//   [:SUPPORTED_BY]  fact → consulta|teac
//   [:CONTRADICTS]   fact → norm    (risk flag)
//   [:APPLIED        {applied_at, period}] taxpayer → lever
