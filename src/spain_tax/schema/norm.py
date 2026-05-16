"""The canonical Norm — what every adapter outputs and FalkorDB stores.

The dataclass mirrors the `:Norm` node in FalkorDB. Keep them in lockstep.
A schema change here requires a corresponding edit in `schema/ddl.cypher`
and a `record_decision(supersedes=...)` in HiveMind workspace=spain-tax.
"""

from __future__ import annotations
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Optional

from spain_tax.schema.enums import (
    BindingForce,
    Tax,
    Regime,
    AccTopic,
    Entity,
    Phase,
    NormKind,
    Jurisdiction,
    Branch,
)


@dataclass(slots=True)
class Norm:
    # ── identity ──────────────────────────────────────────────────────
    canonical_id: str                       # e.g. ES.LEY.35.2006.art.27.2
    kind: NormKind
    natural_id: str                         # publisher's id (e.g. "BOE-A-2006-20764")
    title: str

    # ── provenance ────────────────────────────────────────────────────
    actor_jurisdiction: Jurisdiction
    actor_branch: Branch
    actor_organism: str                     # e.g. "DGT", "TS_S3", "ICAC", "CortesGenerales"
    channel_id: str                         # which adapter wrote it
    source_url: str
    raw_uri: str                            # gs://spain-tax-corpus-eu/raw/<sha>.{ext}
    raw_sha: str                            # sha256 of raw bytes
    fetched_at: datetime
    parser_version: str                     # e.g. "boe@1.3"
    license: str = "public_domain"

    # ── legal substance ───────────────────────────────────────────────
    binding_force: BindingForce = BindingForce.PRIMARIA
    published_at: Optional[date] = None
    in_force_from: Optional[date] = None
    in_force_to: Optional[date] = None       # NULL = currently in force
    consolidated: bool = True
    version_of: Optional[str] = None         # logical canonical_id (for apartado versions)
    text_valid_from: Optional[date] = None   # apartado-level text validity
    text_valid_to: Optional[date] = None
    superseded_by: Optional[str] = None
    vigencia_status: str = "vigente"         # vigente|derogada|modificada|parcialmente_vigente|no_vigente_aun|historica

    # ── content ───────────────────────────────────────────────────────
    body_md: str = ""                        # cleaned markdown (empty for parent leyes)
    body_chars: int = 0
    structural_path: list[str] = field(default_factory=list)   # ['Libro I','Título VII','Cap. II']

    # ── taxonomy / classification (set by classify_LLM in doc graph) ─
    taxes_touched: list[Tax] = field(default_factory=list)
    regimes_touched: list[Regime] = field(default_factory=list)
    accounting_topics: list[AccTopic] = field(default_factory=list)
    entity_types: list[Entity] = field(default_factory=list)
    procedure_phases: list[Phase] = field(default_factory=list)
    forms_referenced: list[str] = field(default_factory=list)
    autonomo_relevance: float = 0.0
    accountant_relevance: float = 0.0
    classification_confidence: float = 0.0
    classifier_model: str = ""               # e.g. "qwen3.6-27b@2026-05"

    # ── embeddings ────────────────────────────────────────────────────
    # Stored as int8 quantized lists in FalkorDB. Set by embed_dual node.
    embedding_law: Optional[list[int]] = None    # 1024 int8, voyage-law-2
    embedding_acc: Optional[list[int]] = None    # 1024 int8, voyage-finance-2
    embedding_law_model: str = ""                 # e.g. "voyage-law-2@2025-Q3"
    embedding_acc_model: str = ""

    # ── factual section (v0.2 — for precedent-similarity matching) ────
    # For :Consulta and :Sentencia, the doc has a discrete "Hechos" /
    # "Antecedentes" section that's distinct from the legal reasoning.
    # Extracting + embedding separately enables fact-to-doctrine matching:
    # given a taxpayer's :TaxpayerFact, find the consulta whose questioner
    # had the most similar facts (= the strongest defensive citation).
    factual_summary: str = ""                    # extracted Hechos / Antecedentes
    embedding_facts: Optional[list[int]] = None  # 1024 int8, voyage-law-2 over factual_summary
    embedding_facts_model: str = ""

    # ── audit ─────────────────────────────────────────────────────────
    indexed_at: Optional[datetime] = None
    last_validated_at: Optional[datetime] = None
    audit_score: float = 0.0                  # closure score from auditor graph

    def to_cypher_props(self) -> dict:
        """Map to FalkorDB node properties. Enums → strings, dates → ISO."""
        d = {
            "canonical_id":           self.canonical_id,
            "kind":                    self.kind.value,
            "natural_id":              self.natural_id,
            "title":                   self.title,
            "actor_jurisdiction":      self.actor_jurisdiction.value,
            "actor_branch":            self.actor_branch.value,
            "actor_organism":          self.actor_organism,
            "channel_id":              self.channel_id,
            "source_url":              self.source_url,
            "raw_uri":                 self.raw_uri,
            "raw_sha":                 self.raw_sha,
            "fetched_at":              self.fetched_at.isoformat(),
            "parser_version":          self.parser_version,
            "license":                 self.license,
            "binding_force":           self.binding_force.value,
            "consolidated":            self.consolidated,
            "vigencia_status":         self.vigencia_status,
            "body_md":                 self.body_md,
            "body_chars":              self.body_chars,
            "structural_path":         self.structural_path,
            "taxes_touched":           [t.value for t in self.taxes_touched],
            "regimes_touched":         [r.value for r in self.regimes_touched],
            "accounting_topics":       [a.value for a in self.accounting_topics],
            "entity_types":            [e.value for e in self.entity_types],
            "procedure_phases":        [p.value for p in self.procedure_phases],
            "forms_referenced":        self.forms_referenced,
            "autonomo_relevance":      self.autonomo_relevance,
            "accountant_relevance":    self.accountant_relevance,
            "classification_confidence": self.classification_confidence,
            "classifier_model":        self.classifier_model,
            "embedding_law_model":     self.embedding_law_model,
            "embedding_acc_model":     self.embedding_acc_model,
            "embedding_facts_model":   self.embedding_facts_model,
            "factual_summary":         self.factual_summary,
            "audit_score":             self.audit_score,
        }
        # date/datetime — only set if present
        for k, v in (
            ("published_at", self.published_at),
            ("in_force_from", self.in_force_from),
            ("in_force_to", self.in_force_to),
            ("text_valid_from", self.text_valid_from),
            ("text_valid_to", self.text_valid_to),
            ("indexed_at", self.indexed_at),
            ("last_validated_at", self.last_validated_at),
        ):
            if v is not None:
                d[k] = v.isoformat()
        if self.version_of:
            d["version_of"] = self.version_of
        if self.superseded_by:
            d["superseded_by"] = self.superseded_by
        if self.embedding_law is not None:
            d["embedding_law"] = self.embedding_law
        if self.embedding_acc is not None:
            d["embedding_acc"] = self.embedding_acc
        if self.embedding_facts is not None:
            d["embedding_facts"] = self.embedding_facts
        return d


@dataclass(slots=True)
class Apartado(Norm):
    """A bitemporally-versioned apartado (e.g. art. 27.2 of LIRPF).

    A logical apartado has stable canonical_id; each text version is its own
    node linked by [:VERSION_OF] to the logical node and [:AMENDED_BY] to the
    instrument that amended it.
    """
    apartado_number: str = ""                # "27.2"
    parent_articulo_id: str = ""             # ES.LEY.35.2006.art.27
    parent_ley_id: str = ""                  # ES.LEY.35.2006


# Re-export Citation here for ergonomic imports — defined in citation.py
from spain_tax.schema.citation import Citation  # noqa: E402,F401
