"""Lever — an active optimisation move a taxpayer can elect.

Levers are first-class nodes (not edges or sublabels of :Norm) because:
  - They compose ([:CONFLICTS_WITH], [:REQUIRES], [:ALTERNATIVE_TO], [:STACKS_WITH])
  - They draw from multiple norms ([:GROUNDED_IN] with role)
  - They are defended by doctrine ([:DEFENDED_BY] → DGT consulta / TEAC)
  - They are queryable as a corpus in their own right

The seed catalogue lives in `catalog/seed/levers_seed.yaml` (~30 high-value
autónomo levers, hand-authored). Additional levers are LLM-discovered by the
auditor graph and confirmed via HITL before promotion.

v0.2 patch (2026-05-14): added precondition_fn / evaluator_fn module-path
references for automated evaluation, plus risk decomposition fields
(prob_challenge_pct / prob_losing_if_challenged_pct / cost_multiplier_if_lost)
that supersede the coarse `risk` enum (kept for backwards-compat / UI).
"""

from __future__ import annotations
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Optional

from spain_tax.schema.enums import (
    LeverEffect,
    LeverMagnitude,
    LeverRisk,
    LeverPrecondition,
    Tax,
    Regime,
    Entity,
)


@dataclass(slots=True)
class Lever:
    # ── identity ──────────────────────────────────────────────────────
    canonical_id: str                       # e.g. LEVER.IVA.criterio_caja_opt_in
    name: str
    description_md: str

    # ── effect ────────────────────────────────────────────────────────
    effect: LeverEffect
    magnitude: LeverMagnitude = LeverMagnitude.MODERATE
    risk: LeverRisk = LeverRisk.MEDIO          # legacy coarse label — kept for UI grouping

    # ── automated evaluation (v0.2) ───────────────────────────────────
    # Module-path references to pure functions in services/lever_*.py.
    # Property-tested. Without these, evaluate_lever in optimise_graph cannot
    # compute Δ — it has no idea how to evaluate any specific lever.
    # NOTE: evaluators are deterministic counterfactual arithmetic, NOT
    # probabilistic simulation (per feedback_no_fake_simulation).
    precondition_fn: str = ""               # e.g. "spain_tax.services.lever_preconditions:criterio_caja_iva"
    evaluator_fn: str = ""                  # e.g. "spain_tax.services.lever_evaluators:criterio_caja_iva"
    precondition_kind: LeverPrecondition = LeverPrecondition.COMPOSITE

    # ── risk decomposition (v0.2 — supersedes coarse `risk` for ranking) ──
    prob_challenge_pct: float = 5.0          # likelihood AEAT contests this position (%)
    prob_losing_if_challenged_pct: float = 30.0
    cost_multiplier_if_lost: float = 1.5     # 1.0 + sanción 50% typical

    # ── applicability ─────────────────────────────────────────────────
    taxes_touched: list[Tax] = field(default_factory=list)
    applicability_regimes: list[Regime] = field(default_factory=list)
    applicability_entities: list[Entity] = field(default_factory=list)
    ccaa_scope: str = "todas"                # "todas" | comma-list of CCAA codes
    foral_excluded: bool = False             # True if PV/Navarra has its own variant

    # ── election mechanics ────────────────────────────────────────────
    requires_election: bool = False
    election_deadline_rule: str = ""         # structured rule:
                                              #   "before_dec_31_prior_year"
                                              #   "with_first_alta_censal"
                                              #   "before_modelo_036_filing"
                                              #   "any_time_within_period"
    revocable: bool = True
    revocability_period_y: int = 0           # min years before revocation allowed

    # ── thresholds (used by precondition_fn) ──────────────────────────
    facturacion_min_eur: Optional[float] = None
    facturacion_max_eur: Optional[float] = None
    activity_codes_iae: list[str] = field(default_factory=list)  # CNAE/IAE filters
    other_constraints: dict = field(default_factory=dict)         # adapter-specific

    # ── content / embedding ───────────────────────────────────────────
    embedding_law: Optional[list[int]] = None
    embedding_law_model: str = ""

    # ── lifecycle ─────────────────────────────────────────────────────
    valid_from: Optional[date] = None        # first fiscal year the lever exists
    valid_to: Optional[date] = None          # NULL = currently available
    last_reviewed_at: Optional[datetime] = None
    confidence: float = 1.0                  # seed=1.0; LLM-discovered <1.0 until HITL

    def to_cypher_props(self) -> dict:
        d = {
            "canonical_id":             self.canonical_id,
            "name":                     self.name,
            "description_md":           self.description_md,
            "effect":                   self.effect.value,
            "magnitude":                self.magnitude.value,
            "risk":                     self.risk.value,
            "precondition_fn":          self.precondition_fn,
            "evaluator_fn":             self.evaluator_fn,
            "precondition_kind":        self.precondition_kind.value,
            "prob_challenge_pct":       self.prob_challenge_pct,
            "prob_losing_if_challenged_pct": self.prob_losing_if_challenged_pct,
            "cost_multiplier_if_lost":  self.cost_multiplier_if_lost,
            "taxes_touched":            [t.value for t in self.taxes_touched],
            "applicability_regimes":    [r.value for r in self.applicability_regimes],
            "applicability_entities":   [e.value for e in self.applicability_entities],
            "ccaa_scope":               self.ccaa_scope,
            "foral_excluded":           self.foral_excluded,
            "requires_election":        self.requires_election,
            "election_deadline_rule":   self.election_deadline_rule,
            "revocable":                self.revocable,
            "revocability_period_y":    self.revocability_period_y,
            "activity_codes_iae":       self.activity_codes_iae,
            "embedding_law_model":      self.embedding_law_model,
            "confidence":               self.confidence,
        }
        if self.facturacion_min_eur is not None:
            d["facturacion_min_eur"] = self.facturacion_min_eur
        if self.facturacion_max_eur is not None:
            d["facturacion_max_eur"] = self.facturacion_max_eur
        if self.valid_from:
            d["valid_from"] = self.valid_from.isoformat()
        if self.valid_to:
            d["valid_to"] = self.valid_to.isoformat()
        if self.last_reviewed_at:
            d["last_reviewed_at"] = self.last_reviewed_at.isoformat()
        if self.embedding_law is not None:
            d["embedding_law"] = self.embedding_law
        return d
