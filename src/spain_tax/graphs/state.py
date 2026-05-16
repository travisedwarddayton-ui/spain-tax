"""TypedDict state schemas — one per tier.

Each graph has its own state shape. No cross-tier writes — sub-graphs report
up via Send return values. The `Annotated[..., operator.add]` reducer is the
LangGraph idiom that lets concurrent fan-out children write into a list
without racing.
"""

from __future__ import annotations
import operator
from datetime import datetime
from typing import Annotated, Optional, TypedDict

from spain_tax.schema.actor import Actor
from spain_tax.schema.norm import Norm
from spain_tax.schema.lever import Lever
from spain_tax.schema.taxpayer_fact import TaxpayerFact, Taxpayer


# ──────────────────────────────────────────────────────────────────────
# Tier 1 — catalog
# ──────────────────────────────────────────────────────────────────────
class ChannelReport(TypedDict):
    channel_id: str
    discovered: int
    parsed: int
    failed: int
    coverage_pct: float
    duration_s: float


class CatalogState(TypedDict):
    run_id: str
    intent: str                                              # "full" | "incremental" | "actor:DGT" | etc.
    catalog: list[Actor]
    targets: list[str]                                       # actor_ids selected this run
    dep_waves: list[list[str]]                               # topo waves of actor_ids
    current_wave: int
    channel_reports: Annotated[list[ChannelReport], operator.add]
    new_actors_discovered: Annotated[list[Actor], operator.add]
    started_at: datetime


# ──────────────────────────────────────────────────────────────────────
# Tier 2 — channel
# ──────────────────────────────────────────────────────────────────────
class Failure(TypedDict):
    url: str
    stage: str                                               # "fetch" | "parse" | "classify" | "embed" | "write"
    error: str
    attempts: int


class ChannelState(TypedDict):
    actor_id: str
    channel_id: str
    run_id: str
    parser_version: str
    discovered_urls: Annotated[list[str], operator.add]
    deduped_urls: list[str]
    fetched_count: Annotated[int, operator.add]
    parsed_count: Annotated[int, operator.add]
    indexed_count: Annotated[int, operator.add]
    failures: Annotated[list[Failure], operator.add]
    coverage_pct: Optional[float]


# ──────────────────────────────────────────────────────────────────────
# Tier 3 — doc
# ──────────────────────────────────────────────────────────────────────
class DocState(TypedDict):
    url: str
    actor_id: str
    channel_id: str
    raw_bytes: Optional[bytes]
    raw_sha: Optional[str]
    raw_uri: Optional[str]
    text: Optional[str]
    norm: Optional[Norm]
    parse_attempts: int
    parser_version_used: str
    classification_done: bool
    xrefs_resolved: int
    chunks_embedded_law: int
    chunks_embedded_acc: int
    indexed: bool
    audit_score: float
    failure: Optional[Failure]


# ──────────────────────────────────────────────────────────────────────
# Optimise — per-taxpayer
# ──────────────────────────────────────────────────────────────────────
class LeverScore(TypedDict):
    lever_id: str
    delta_base_eur: float
    delta_quota_eur: float
    risk: str
    citations: list[str]                                     # canonical_ids of defensive sources
    deadline_iso: Optional[str]


class AuditFinding(TypedDict):
    """One verdict per (obligation × period × taxpayer).

    Trust contract: every Finding emitted by the audit graph MUST have at
    least one entry in `citations`. The graph is unit-tested for that
    invariant. `explanation` is the only field that an LLM is allowed to
    populate, and only at render time.
    """
    obligation_id: str                                       # "iva_quarterly_2025_q2"
    obligation_kind: str                                     # "iva_quarterly" | "irpf_annual" | …
    obligation_label: str
    severity: str                                            # ok|warning|deficit|missing|contradiction|inapplicable|opportunity
    detected_value: float                                    # what taxpayer declared (or 0)
    expected_value: float                                    # what corpus + facts compute
    delta_eur: float                                         # detected − expected (signed)
    form_code: str                                           # "303" | "100" | "RETA" | ""
    deadline: str                                            # ISO date
    period_year: int
    period_quarter: Optional[int]
    citations: list[str]                                     # :Norm canonical_ids (mandatory)
    raw_evidence: list[str]                                  # :TaxpayerFact ids backing it
    note: str
    explanation: str                                         # LLM-rendered narrative; "" until render


class OptimiseState(TypedDict):
    taxpayer_id: str
    period_year: int
    period_quarter: Optional[int]
    audience: str                                            # "autonomo" | "accountant"
    facts_loaded: int
    facts_classified: int
    # Optimise branch (existing)
    levers_candidate: list[Lever]
    levers_evaluated: Annotated[list[LeverScore], operator.add]
    ranked: list[LeverScore]
    # Audit branch (added 2026-05-15 — parallel walk for pre-audit verdicts)
    obligations_in_scope: list[dict]                         # form_code + canonical_id per obligation
    audit_findings: Annotated[list[AuditFinding], operator.add]
    consolidated_findings: list[AuditFinding]
    severity_counts: dict[str, int]
    overall_verdict: str                                     # compliant|warnings|deficit
    # Final unified narrative
    answer_md: Optional[str]


# ──────────────────────────────────────────────────────────────────────
# Engineering — scaffold (used by engineering/graphs/scaffold_module.py)
# ──────────────────────────────────────────────────────────────────────
class ScaffoldState(TypedDict):
    module_path: str
    decisions_locked: bool
    files_planned: list[str]
    files_written: Annotated[list[str], operator.add]
    smoke_results: dict[str, bool]
    interrupt_reason: Optional[str]


# ──────────────────────────────────────────────────────────────────────
# Engineering — corpus collection run
# (engineering/graphs/corpus_collection_run.py)
# ──────────────────────────────────────────────────────────────────────
class PreflightResult(TypedDict):
    check: str                                       # "gcs_bucket" | "falkor_up" | etc.
    passed: bool
    detail: str
    elapsed_ms: int


class AdapterReadiness(TypedDict):
    actor_id: str
    parser_version: str
    sample_size: int
    sample_passed: int
    drift_detected: bool
    blocking: bool                                   # True if drift requires repair before run


class BudgetEstimate(TypedDict):
    expected_doc_count: int
    expected_voyage_tokens: int
    expected_voyage_cost_eur: float
    expected_gcs_storage_gb: float
    expected_runtime_hours: float
    safety_factor: float


class CostTracker(TypedDict):
    voyage_tokens_used: int
    voyage_cost_eur: float
    gcs_bytes_written: int
    falkor_memory_used_gb: float
    runtime_seconds: int


class CollectionRunState(TypedDict):
    run_id: str
    intent: str                                      # "full" | "incremental" | "actor:DGT" | "backfill 2018-2020"
    started_at: datetime
    operator: str                                    # who launched

    # preflight
    preflight_results: Annotated[list[PreflightResult], operator.add]
    preflight_passed: bool

    # readiness
    adapter_readiness: Annotated[list[AdapterReadiness], operator.add]
    blocking_repairs_needed: list[str]               # actor_ids needing E3 ADAPTER_REPAIR

    # budget + cost
    budget: Optional[BudgetEstimate]
    cost: CostTracker
    budget_exceeded: bool

    # resume
    resume_from_thread_id: Optional[str]
    resume_decision: str                             # "fresh" | "resume" | "abort"

    # runtime subgraph stream
    runtime_thread_id: Optional[str]
    channels_completed: Annotated[list[str], operator.add]
    interrupts_pending: Annotated[list[dict], operator.add]
    error_rate_per_channel: dict[str, float]

    # post-run
    closure_pct: Optional[float]
    closure_gaps: list[dict]
    snapshot_uri: Optional[str]
    snapshot_decision: str                           # "snapshot" | "discard" | "deferred"

    # final
    completed_at: Optional[datetime]
    abort_reason: Optional[str]


# ──────────────────────────────────────────────────────────────────────
# Engineering — incremental & targeted refresh
# (engineering/graphs/incremental_refresh.py, targeted_refresh.py)
# ──────────────────────────────────────────────────────────────────────
class DeltaProbe(TypedDict):
    actor_id: str
    last_indexed_at: Optional[datetime]
    upstream_latest_at: Optional[datetime]
    new_url_count: int
    sample_new_urls: list[str]


class RefreshState(TypedDict):
    run_id: str
    mode: str                                        # "incremental" | "targeted"
    target_spec: str                                 # for targeted: "actor:ICAC since 2024-12-01"
    since_at: Optional[datetime]                     # for incremental: last successful run

    delta_probes: Annotated[list[DeltaProbe], operator.add]
    new_urls_total: int
    enqueued: int
    indexed: Annotated[int, operator.add]
    failures: Annotated[list[Failure], operator.add]
    spot_check_passed: Optional[bool]

    completed_at: Optional[datetime]


# ──────────────────────────────────────────────────────────────────────
# Runtime — per-tenant fact ingestion
# (graphs/ingest_facts_graph.py)
# ──────────────────────────────────────────────────────────────────────
class IngestFactsState(TypedDict):
    taxpayer_id: str
    source: str                                      # FactSource value
    payload_facts: list[dict]                        # raw incoming facts (untyped)
    payload_count: int

    # validation
    validated_facts: list[dict]
    validation_failures: Annotated[list[dict], operator.add]

    # enrichment
    mapping_lookups: int
    mapping_lookups_missing: int                     # required LLM-classify
    enriched_facts: list[dict]

    # upsert
    upsert_results: Annotated[list[dict], operator.add]
    upserted_count: int

    # classification
    classified_count: Annotated[int, operator.add]
    eligible_for_edges_emitted: Annotated[int, operator.add]
    claimed_under_edges_emitted: Annotated[int, operator.add]

    # post-ingest
    period_state_recomputed: bool
    missed_deductions_detected: list[dict]
    risks_flagged: list[dict]                        # CONTRADICTS edges raised

    # final
    report: Optional[dict]


# ──────────────────────────────────────────────────────────────────────
# Engineering — :Deduction ontology build (LLM-extract from Manuales)
# (graphs/build_ontology_graph.py)
# ──────────────────────────────────────────────────────────────────────
class ChunkRecord(TypedDict):
    pdf_sha256: str
    chunk_idx: int
    text: str
    char_offset: int
    source_url: str
    pdf_filename: str


class RawSpec(TypedDict):
    """Raw LLM output (one deducción) — pre-validation. May be malformed
    or hallucinated; validate_spec rejects bad ones."""
    spec_json: dict                  # whatever the LLM emitted
    source_chunk_idx: int
    source_pdf_sha256: str
    extractor_model: str
    extracted_at: str


class ValidatedSpec(TypedDict):
    """Spec that passed all trust-contract checks. Ready to MERGE."""
    canonical_id: str
    props: dict                       # DeductionSpec.to_cypher_props()
    citation_canonical_ids: list[str] # validated to exist in :Norm
    category_canonical_id: Optional[str]  # CATEGORIZED_AS edge target
    source_chunk_idx: int
    source_pdf_sha256: str


class RejectedSpec(TypedDict):
    spec_json: dict
    reason: str                       # which invariant failed
    source_chunk_idx: int
    source_pdf_sha256: str


class CoverageSnapshot(TypedDict):
    total_deductions: int
    with_lever:       int
    without_lever:    int
    by_tax:           dict[str, int]
    by_ccaa:          dict[str, int]


class SeedRecord(TypedDict):
    """One row from catalog/seed/deductions_seed.yaml after parse — the
    starting bedrock the LLM enriches against. `status='seed'` until a
    chunk produces an update; then `status='enriched'`."""
    canonical_id: str
    name: str
    tax: str
    scope: str
    formula_type: str
    formula_template: dict
    description_es_template: str
    citation_anchors: list[str]
    regime_scope: list[str]
    entity_scope: list[str]
    ccaa_scope: list[str]
    requires_attributes: list[str]
    keywords_es: list[str]


class CandidateMatch(TypedDict):
    """Per-chunk shortlist: which seeds *might* be discussed here. Drives
    retrieval-augmented prompting — without this, the LLM hallucinates
    canonical_ids instead of matching to the catalog."""
    chunk_idx: int
    pdf_sha256: str
    candidates: list[str]                       # canonical_ids — top-K by score
    candidate_scores: dict[str, float]


class OperationalisedLever(TypedDict):
    """One :Lever auto-generated from a :Deduction whose formula_template
    is complete enough to drive an evaluator. Persisted as :Lever node +
    IMPLEMENTS edge to the :Deduction."""
    lever_canonical_id: str                     # "LEVER.<deduction-canonical_id>"
    deduction_canonical_id: str
    evaluator_fn: str                           # dotted path
    auto_generated: bool
    confidence: float


# ──────────────────────────────────────────────────────────────────────
# Ontology VALIDATION graph — systematic quality + fit-for-purpose audit
# (engineering/graphs/validate_ontology_graph.py)
#
# Separate from build_ontology_graph: build *creates*, validate *grades*.
# Runs over the persisted :Deduction set in FalkorDB; emits a structured
# verdict that is itself persisted as :ValidationRun + :ValidationFinding
# subgraph so future sessions can query the audit history.
# ──────────────────────────────────────────────────────────────────────
class ValidationFinding(TypedDict):
    """One finding from one check on one target. Aggregated via
    operator.add so all parallel checks contribute to one list."""
    check_id: str                              # 'V1_canonical_id_grammar', 'U2_coverage_by_ccaa', …
    check_dimension: str                       # 'schema'|'structure'|'operationalisation'|'semantic'|'citation'|'coverage'|'lifecycle'
    target_kind: str                           # 'Deduction' | 'Lever' | 'universe'
    target_id: str                             # canonical_id, or 'universe' for U-checks
    severity: str                              # 'ok'|'info'|'warning'|'error'|'critical'
    passed: bool
    reason: str                                # human-readable
    metric: Optional[float]                    # numeric (e.g. similarity score, coverage %, count)
    evidence: dict                             # any structured side info


class CheckTarget(TypedDict):
    """One row dispatched to a per-deduction validator. Carries
    everything the check needs so the validator is a pure function of
    its payload."""
    canonical_id: str
    name: str
    tax: str
    scope: str
    formula_type: str
    formula_template_json: str
    description_es: str
    requires_attributes: list[str]
    regime_scope: list[str]
    entity_scope: list[str]
    ccaa_scope: list[str]
    seed_status: str                           # 'seed'|'enriched'|'discovered'|''
    extractor_model: str
    extracted_at: str
    citations: list[str]                       # :Norm canonical_ids on CITES edges
    has_lever: bool
    lever_canonical_id: Optional[str]
    extracted_from_sha: Optional[str]


class ValidationVerdict(TypedDict):
    """Final summary — written to disk + persisted to :ValidationRun node."""
    run_id: str
    started_at: str
    completed_at: str
    total_targets: int
    findings_by_severity: dict[str, int]       # {'ok':N,'info':N,'warning':N,'error':N,'critical':N}
    findings_by_check:    dict[str, int]       # per-check counts
    findings_by_dimension: dict[str, int]
    overall_score: float                       # 0..100
    overall_grade: str                         # A|B|C|D|F
    nodes_fully_passing: int                   # had ≥1 ok and 0 errors/criticals
    nodes_with_critical:  int
    blockers: list[str]                        # check_ids producing ≥1 critical
    report_md_path: str
    findings_persisted: int                    # how many landed as :ValidationFinding nodes


class OntologyValidationState(TypedDict):
    run_id: str
    started_at: datetime
    # configuration
    use_llm_judge: bool                        # whether to invoke Qwen for V11 semantic coherence
    use_vector_citation_check: bool            # whether to run V12 (slow, needs embeddings)
    persist_findings_to_graph: bool            # default True
    sample_size: int                           # 0 = check ALL :Deduction; >0 = random sample
    # inputs (filled by load_universe)
    universe_targets: list[CheckTarget]
    universe_summary: dict                     # counts pre-check
    # work (filled by per-check Send fan-out)
    findings:    Annotated[list[ValidationFinding], operator.add]
    # final verdict
    verdict: Optional[ValidationVerdict]
    report_md: Optional[str]
    report_md_path: Optional[str]


# ──────────────────────────────────────────────────────────────────────
# missing_deductions_graph — answer "which deductions am I missing?"
# (graphs/missing_deductions_graph.py)
#
# Tool-callable: when Qwen recognises this query intent, it dispatches
# to this graph with the taxpayer_id. The graph traverses the
# :Deduction ontology, filters by the taxpayer's profile, diffs against
# what's already CLAIMED in :TaxpayerFact, evaluates Δquota for each
# candidate, and returns a ranked list with citations + "info we'd
# need to unlock more" prompts.
# ──────────────────────────────────────────────────────────────────────
class TaxpayerProfile(TypedDict):
    """The slice of TaxpayerAttribute values needed to filter the
    ontology. Loaded once at graph entry; passed through every node."""
    taxpayer_id: str
    period_year: int
    period_quarter: Optional[int]
    # Identity / domicile
    fiscal_residence_ccaa: Optional[str]     # 'MAD' | 'CAT' | ...
    age: Optional[int]
    civil_status: Optional[str]
    is_disabled: Optional[bool]
    disability_pct: Optional[float]
    # Activity
    regimen_irpf: Optional[str]              # 'estim_directa' | 'estim_directa_simplif' | ...
    regimen_iva: Optional[str]
    entity_type: Optional[str]               # 'autonomo' | 'sl' | ...
    cnae_code: Optional[str]
    facturacion_anual_eur: Optional[float]
    # Family
    descendants_count: Optional[int]
    descendants_under_3_count: Optional[int]
    descendants_with_disability_count: Optional[int]
    ascendants_in_household_count: Optional[int]
    family_numerosa_category: Optional[int]
    # Free-form attrs (rest of the wizard) — flat dict for easy lookup
    extra_attrs: dict                        # {slug: value} for every other slug


class EligibilityVerdict(TypedDict):
    """Per-:Deduction eligibility decision."""
    canonical_id: str
    eligible: bool
    confidence: str                          # 'high' | 'medium' | 'low'
    matched_attributes: list[str]            # which attrs supported eligibility
    missing_attributes: list[str]            # attrs we'd need to confirm
    block_reason: Optional[str]              # if ineligible, why
    fits_ccaa: bool
    fits_regime: bool
    fits_entity: bool


class MissingDeductionResult(TypedDict):
    """One row in the answer — a deduction the taxpayer is eligible for
    but hasn't claimed."""
    canonical_id: str
    name: str
    tax: str
    scope: str
    delta_quota_eur: float                   # est. €€ if claimed
    delta_base_eur: float
    risk: str                                # 'bajo' | 'medio' | 'alto'
    confidence: str
    deadline_iso: Optional[str]
    action: str                              # 'claim_on_return' | 'opt_in' | 'amend' | 'file_election'
    form_code: str                           # e.g. '100' | '303'
    citations: list[str]                     # :Norm canonical_ids
    explanation_es: str                      # one-paragraph WHY this applies
    evidence_attributes: list[str]           # which TaxpayerAttribute slugs triggered it
    eligible_already_claimed: bool           # True if user already claims it (suppressed from final answer)


# ──────────────────────────────────────────────────────────────────────
# tax_review_graph — 7-phase Spanish-methodology tax review
# (graphs/tax_review_graph.py)
#
# Replaces missing_deductions_graph. Follows the standard Spanish
# professional procedure:
#   1. Cierre contable          (PGC reconciliation)
#   2. Ajustes fiscales         (book → tax adjustments)
#   3. Revisión por modelo      (per-Form casilla walk)
#   4. Checklist por concepto   (REAF standard order)
#   5. Cruce con informativas   (third-party reconciliation)
#   6. Análisis sectorial       (CNAE-specific deductions)
#   7. Informe de revisión      (CGCEE template output)
#
# Anchored on:
#   REAF (Registro Economistas Asesores Fiscales) review procedure
#   AECE (Asociación Contables y Tributarios) compliance checklist
#   AEAT Manual Práctico structure
# ──────────────────────────────────────────────────────────────────────
class PgcReconciliationRow(TypedDict):
    """One PGC account's aggregated balance for the period."""
    pgc_account: str                # e.g. "705" (ingresos), "601" (compras)
    pgc_name: str
    debe_eur: float
    haber_eur: float
    saldo_eur: float
    line_count: int                 # number of :LineaFactura aggregated


class AjusteFiscal(TypedDict):
    """One book-to-tax adjustment under art. 10.3 LIS / art. 28 LIRPF."""
    canonical_id: str               # 'ajuste.gasto_no_deducible.multas'
    signo: str                      # 'positivo' | 'negativo'
    tipo: str                       # 'permanente' | 'temporario'
    importe_eur: float
    descripcion_es: str
    base_legal: list[str]           # :Norm canonical_ids
    evidencia: list[str]            # :LineaFactura ids that triggered it
    concepto_fiscal: str            # 'gasto_no_deducible' | 'libertad_amortizacion' | ...


class ModeloCasillaCheck(TypedDict):
    """One filing-form casilla checked: eligible-but-empty or filled."""
    form_code: str                  # '100', '200', '303', ...
    casilla: str                    # e.g. '0419', '0469'
    casilla_name: str
    estado: str                     # 'eligible_no_filed' | 'filed_ok' | 'filed_wrong' | 'na'
    declared_value: Optional[float]
    expected_value: Optional[float]
    delta_eur: Optional[float]
    related_deduction_canonical_id: Optional[str]


class Hallazgo(TypedDict):
    """One finding — the atomic unit of the Informe de Revisión.
    Modelled after the REAF/CGCEE standard finding shape."""
    finding_id: str
    severidad: str                  # 'error' | 'omision' | 'oportunidad' | 'riesgo'
    fase: str                       # which review phase produced it
    concepto: str                   # e.g. 'rendimientos_actividades_economicas'
    titulo_es: str
    descripcion_es: str
    impacto_eur: float              # signed: positive=savings, negative=adjustment
    riesgo: str                     # 'bajo' | 'medio' | 'alto'
    base_legal: list[str]           # :Norm canonical_ids
    doctrina: list[str]             # DGT/TEAC consultas supporting the position
    accion_recomendada: str         # 'amend' | 'claim_in_next_return' | 'opt_in' | 'document'
    modelo_referencia: str          # form to file/amend
    casilla_referencia: Optional[str]
    plazo_iso: Optional[str]
    related_canonical_ids: list[str]  # :Deduction or :Lever refs
    confianza: str                  # 'alta' | 'media' | 'baja'


class CnaeIncentive(TypedDict):
    cnae_code: str
    deduction_canonical_id: str
    applicability: str              # 'aplica' | 'aplica_con_condicion' | 'no_aplica'
    reason: str


class TaxReviewState(TypedDict):
    # Inputs
    taxpayer_id: str
    period_year: int
    period_quarter: Optional[int]
    audience: str                                            # 'autonomo' | 'accountant'
    materiality_threshold_eur: float                         # drop hallazgos below this; default 25
    language: str                                            # 'es' | 'ca' | 'en'

    # Phase 1 — Cierre contable
    pgc_reconciliation: list[PgcReconciliationRow]
    resultado_contable_eur: float

    # Phase 2 — Ajustes fiscales
    ajustes_positivos: Annotated[list[AjusteFiscal], operator.add]
    ajustes_negativos: Annotated[list[AjusteFiscal], operator.add]
    base_imponible_previa_eur: float

    # Phase 3 — Revisión por modelo
    obligaciones_aplicables: list[str]                       # form codes the taxpayer must file
    casilla_checks: Annotated[list[ModeloCasillaCheck], operator.add]

    # Phase 4 — Checklist por concepto (REAF order)
    concepto_findings: Annotated[list[Hallazgo], operator.add]

    # Phase 5 — Cruce con informativas
    informativas_loaded: list[dict]                          # 190, 184, 347, 349 entries
    cruce_findings: Annotated[list[Hallazgo], operator.add]

    # Phase 6 — Análisis sectorial
    cnae_incentives: list[CnaeIncentive]
    sectorial_findings: Annotated[list[Hallazgo], operator.add]

    # Phase 7 — Informe
    all_findings: list[Hallazgo]                             # consolidated, deduped
    findings_by_severidad: dict[str, int]
    impacto_total_eur: float
    informe_md: Optional[str]
    informe_json: Optional[dict]


class MissingDeductionsState(TypedDict):
    # Inputs
    taxpayer_id: str
    period_year: int
    period_quarter: Optional[int]
    audience: str                            # 'autonomo' | 'accountant'
    delta_threshold_eur: float               # drop rows below this Δ; default 25
    max_results: int                         # default 10
    # Phase A — context
    profile: Optional[TaxpayerProfile]
    already_claimed_canonical_ids: list[str]
    # Phase B — enumerate
    candidate_canonical_ids: list[str]
    # Phase C — per-deduction eligibility (Send fan-out)
    eligibility_verdicts: Annotated[list[EligibilityVerdict], operator.add]
    # Phase D — diff
    missing_canonical_ids: list[str]
    # Phase E — evaluate Δ (Send fan-out)
    evaluated_results: Annotated[list[MissingDeductionResult], operator.add]
    # Phase F — rank
    ranked_results: list[MissingDeductionResult]
    suppressed_results: list[MissingDeductionResult]   # already-claimed eligible (informational)
    unknowns_to_unlock_more: list[dict]      # {'slug': X, 'unlocks_n': N, 'unlocks_eur': Y}
    # Phase G — answer
    answer_json: Optional[dict]
    answer_md: Optional[str]


class OntologyBuildState(TypedDict):
    run_id: str
    started_at: datetime
    extractor_model: str                                            # "qwen3.6-14b"
    extractor_endpoint: str                                          # vLLM base URL
    prompt_version: str
    # input scope
    source_pdf_sha256s: list[str]                                    # PDFs to extract from
    source_filter: str                                               # e.g. "Manual Renta"
    chunk_char_size: int
    chunk_overlap: int
    # seed (phase A)
    seed_yaml_path: str
    seeds_loaded: list[SeedRecord]
    seeds_persisted: Annotated[list[str], operator.add]              # canonical_ids
    # chunking + retrieval (phase B prep)
    chunks: Annotated[list[ChunkRecord], operator.add]
    candidate_matches: Annotated[list[CandidateMatch], operator.add]
    # LLM extraction (phase B)
    raw_specs:       Annotated[list[RawSpec], operator.add]
    # validation (phase C)
    validated_specs: Annotated[list[ValidatedSpec], operator.add]
    rejected_specs:  Annotated[list[RejectedSpec], operator.add]
    persisted_canonical_ids: Annotated[list[str], operator.add]
    discovered_canonical_ids: Annotated[list[str], operator.add]    # new (not in seed)
    enriched_canonical_ids:   Annotated[list[str], operator.add]    # seed got updates
    # operationalisation (phase D)
    levers_emitted: Annotated[list[OperationalisedLever], operator.add]
    levers_skipped_reasons: Annotated[list[dict], operator.add]
    # internal handoffs (declared so LangGraph doesn't drop them)
    pdfs_to_process: list[dict]                                      # set by select_source_pdfs, read by chunk_dispatch
    deductions_for_levers: list[dict]                                # set by operationalise_prepare, read by operationalise_dispatch
    # coverage (phase E)
    coverage_before: Optional[CoverageSnapshot]
    coverage_after:  Optional[CoverageSnapshot]
    # final
    report_md: Optional[str]
    report_path: Optional[str]
