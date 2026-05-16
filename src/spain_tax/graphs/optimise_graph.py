"""Optimise graph — per-taxpayer optimisation walk.

Triggered by:
  POST /optimise  body: {taxpayer_id, period_year, period_quarter?, audience}

Runs against the per-tenant FalkorDB graph (`spain_tax_<taxpayer_id>`).
Walks: facts → governing norms → applicable levers → evaluated Δ → ranked
output with defensive citations.

NOTE: lever evaluation is deterministic counterfactual arithmetic (per
feedback_no_fake_simulation). Not Monte Carlo, not probabilistic.

Flow:

    load_facts → classify_facts → enumerate_levers
                                          ↓
                                     evaluate_levers (Send fan-out per lever)
                                          ↓
                                     rank_with_defense
                                          ↓
                                     synthesize_answer (LLM)
                                          ↓
                                     END
"""

from __future__ import annotations
import importlib
from datetime import date

from langgraph.graph import StateGraph, END
from langgraph.constants import Send

from spain_tax.graphs.state import OptimiseState, LeverScore, AuditFinding
from spain_tax.services.lever_evaluators import LeverImpact
from spain_tax.services import audit_rules


# ──────────────────────────────────────────────────────────────────────
# Nodes
# ──────────────────────────────────────────────────────────────────────

async def load_facts(state: OptimiseState) -> dict:
    """Load :TaxpayerFact nodes for the period from the tenant's graph."""
    from spain_tax.services.falkor import query_tenant_graph
    cypher = """
        MATCH (t:Taxpayer {taxpayer_id: $tid})<-[:OWNED_BY]-(f:TaxpayerFact)
        WHERE f.period_year = $year
          AND ($q IS NULL OR f.period_quarter = $q)
        RETURN count(f) AS n
    """
    rows = await query_tenant_graph(state["taxpayer_id"], cypher, {
        "tid": state["taxpayer_id"],
        "year": state["period_year"],
        "q": state.get("period_quarter"),
    })
    return {"facts_loaded": rows[0]["n"] if rows else 0}


async def classify_facts(state: OptimiseState) -> dict:
    """For each unclassified :TaxpayerFact, attach [:CLASSIFIED_AS] +
    [:ELIGIBLE_FOR] edges via embedding_acc top-k.

    Real query against tenant graph: find facts without :CLASSIFIED_AS,
    embed each (description + pgc_account), top-k :Norm:Apartado on
    embedding_acc, attach edges. Cap at 200 facts/run to bound cost.
    """
    from spain_tax.services.falkor import query_tenant_graph, vector_topk, upsert_edges
    from spain_tax.services.embeddings import embed_query

    cypher_unclassified = """
        MATCH (f:TaxpayerFact)
        WHERE f.taxpayer_id = $tid
          AND f.period_year = $year
          AND ($q IS NULL OR f.period_quarter = $q)
          AND NOT (f)-[:CLASSIFIED_AS]->()
        RETURN f.fact_id AS fid, f.description AS desc,
               f.pgc_account AS pgc, f.holded_category AS cat
        LIMIT 200
    """
    try:
        rows = await query_tenant_graph(state["taxpayer_id"], cypher_unclassified, {
            "tid": state["taxpayer_id"], "year": state["period_year"],
            "q": state.get("period_quarter"),
        })
    except Exception:
        return {"facts_classified": 0}

    classified = 0
    for r in rows:
        text = f"{r.get('desc','')} {r.get('pgc','')} {r.get('cat','')}".strip()
        if not text:
            continue
        vec = await embed_query(text, domain="acc")
        if vec is None:
            continue
        try:
            hits = await vector_topk(
                "Norm", "embedding_acc", vec, k=10,
                filters={"kind": "Apartado"},
            )
        except Exception:
            continue
        if not hits:
            continue
        # CLASSIFIED_AS = top-1; ELIGIBLE_FOR = all hits with score > 0.65
        edges = []
        edges.append({
            "target": hits[0]["canonical_id"], "type": "CLASSIFIED_AS",
            "target_label": "Norm", "target_key": "canonical_id",
        })
        for h in hits:
            if h.get("score", 0) > 0.65:
                edges.append({
                    "target": h["canonical_id"], "type": "ELIGIBLE_FOR",
                    "target_label": "Norm", "target_key": "canonical_id",
                })
        try:
            await upsert_edges(r["fid"], edges,
                                graph_name=__import__("spain_tax.services.falkor",
                                                      fromlist=["tenant_graph_name"])
                                          .tenant_graph_name(state["taxpayer_id"]))
            classified += 1
        except Exception:
            continue

    return {"facts_classified": classified}


async def enumerate_levers(state: OptimiseState) -> dict:
    """Find :Lever nodes applicable to taxpayer's regime/entity/CCAA.

    v1: filter by taxpayer-meta + facturación. v1.1: extend to call
    precondition_fn per candidate to drop levers whose facts don't match.
    """
    from spain_tax.services.falkor import query_tenant_graph
    # Return individual scalar properties so the result is a plain dict the
    # evaluate_lever fan-out can consume (falkordb Node objects are not
    # subscriptable across the LangGraph state boundary).
    cypher = """
        MATCH (t:Taxpayer {taxpayer_id: $tid})
        MATCH (l:Lever)
        WHERE t.regimen_irpf IN l.applicability_regimes
          AND t.entity_type   IN l.applicability_entities
          AND (l.ccaa_scope = 'todas' OR l.ccaa_scope CONTAINS t.fiscal_residence_ccaa)
          AND (l.facturacion_max_eur IS NULL OR
               coalesce($facturacion, 0) <= l.facturacion_max_eur)
          AND (l.facturacion_min_eur IS NULL OR
               coalesce($facturacion, 0) >= l.facturacion_min_eur)
        RETURN l.canonical_id    AS canonical_id,
               l.name            AS name,
               l.effect          AS effect,
               l.magnitude       AS magnitude,
               l.risk            AS risk,
               l.evaluator_fn    AS evaluator_fn,
               l.precondition_fn AS precondition_fn,
               l.precondition_kind AS precondition_kind,
               l.requires_election AS requires_election,
               l.election_deadline_rule AS election_deadline_rule,
               l.facturacion_min_eur AS facturacion_min_eur,
               l.facturacion_max_eur AS facturacion_max_eur,
               l.applicability_regimes AS applicability_regimes,
               l.applicability_entities AS applicability_entities,
               l.taxes_touched   AS taxes_touched
    """
    # TODO: pull facturación from :PeriodState
    rows = await query_tenant_graph(state["taxpayer_id"], cypher, {
        "tid": state["taxpayer_id"], "facturacion": None,
    })
    levers = list(rows)        # already dicts
    return {"levers_candidate": levers}


def _resolve_callable(module_path_spec: str):
    """'spain_tax.services.lever_evaluators:criterio_caja_iva' → callable."""
    if not module_path_spec or ":" not in module_path_spec:
        return None
    module_path, _, fn_name = module_path_spec.partition(":")
    try:
        module = importlib.import_module(module_path)
    except ImportError:
        return None
    return getattr(module, fn_name, None)


async def evaluate_lever(payload: dict) -> dict:
    """Evaluate a single lever — deterministic Δ math via its evaluator_fn.

    NOT simulation. Just calls the evaluator function declared on :Lever.
    Loads facts + period_state + tarifa from the tenant graph and passes them
    to the pure evaluator. Reduces into LeverScore for the ranker.

    Hydration order (memoised on `state` to avoid 16× re-fetch):
      1. Taxpayer node          (single read — needed for regime/CCAA/entity)
      2. TaxpayerFact rows      (one read per period — fed to evaluator + period_state)
      3. Tarifa for year+CCAA   (one read — fed to evaluator + period_state)
      4. PeriodState            (computed from #1-#3 via recompute_period_state)
    """
    from spain_tax.services.falkor import query_tenant_graph, query_corpus
    lever = payload["lever"]
    state = payload["state"]
    today = date.today()
    lever_id = lever.get("canonical_id") if hasattr(lever, "get") else lever["canonical_id"]

    # Resolve evaluator function
    evaluator_spec = lever.get("evaluator_fn", "") if hasattr(lever, "get") else getattr(lever, "evaluator_fn", "")
    evaluator = _resolve_callable(evaluator_spec)

    if evaluator is None:
        score: LeverScore = {
            "lever_id":         lever_id,
            "delta_base_eur":   0.0,
            "delta_quota_eur":  0.0,
            "risk":             lever.get("risk", "medio") if hasattr(lever, "get") else getattr(lever, "risk", "medio"),
            "citations":        [],
            "deadline_iso":     None,
            "note":             "no evaluator_fn declared",
        }
        return {"levers_evaluated": [score]}

    # ── hydration ────────────────────────────────────────────────────────
    taxpayer_obj, facts_list, tarifa_obj, period_state_obj = await _hydrate_inputs(
        state["taxpayer_id"], state["period_year"], state.get("period_quarter"),
    )

    impact: LeverImpact = LeverImpact()
    try:
        impact = evaluator(taxpayer_obj, period_state_obj, facts_list, tarifa_obj, today)
    except Exception as e:
        impact = LeverImpact(
            delta_base_eur=0.0, delta_quota_eur=0.0,
            assumptions=[f"evaluator raised: {type(e).__name__}: {str(e)[:120]}"],
            confidence=0.0,
        )

    # Defensive citations: walk [:DEFENDED_BY] first (DGT consultas / TEAC
    # resoluciones — the strongest defensive cites). If empty, fall through
    # to [:GROUNDED_IN] (the law the lever is BUILT on — still a valid
    # citation, just structural rather than jurisprudential).
    cite_rows = await query_tenant_graph(
        state["taxpayer_id"],
        "MATCH (l:Lever {canonical_id: $cid})-[:DEFENDED_BY]->(d) RETURN d.canonical_id AS id",
        {"cid": lever_id},
    )
    if not cite_rows:
        cite_rows = await query_tenant_graph(
            state["taxpayer_id"],
            "MATCH (l:Lever {canonical_id: $cid})-[:GROUNDED_IN]->(n) RETURN n.canonical_id AS id",
            {"cid": lever_id},
        )

    score: LeverScore = {
        "lever_id":         lever_id,
        "delta_base_eur":   impact.delta_base_eur,
        "delta_quota_eur":  impact.delta_quota_eur,
        "risk":             lever.get("risk", "medio") if hasattr(lever, "get") else getattr(lever, "risk", "medio"),
        "citations":        [r["id"] for r in cite_rows],
        "deadline_iso":     None,
        "confidence":       impact.confidence,
        "assumptions":      list(impact.assumptions or []),
    }
    return {"levers_evaluated": [score]}


# Per-process cache of (taxpayer, facts, tarifa, period_state) tuples keyed
# by (taxpayer_id, period_year, period_quarter). Cleared on each optimise
# graph invocation since the graph builds a fresh evaluate_lever payload tree.
_HYDRATION_CACHE: dict[tuple, tuple] = {}


async def _hydrate_inputs(taxpayer_id: str, period_year: int, period_quarter):
    """Single-shot hydration; memoised across the fan-out of one optimise run."""
    key = (taxpayer_id, period_year, period_quarter)
    if key in _HYDRATION_CACHE:
        return _HYDRATION_CACHE[key]

    from spain_tax.services.falkor import query_tenant_graph, query_corpus
    from spain_tax.schema.taxpayer_fact import TaxpayerFact, Taxpayer
    from spain_tax.schema.tarifa import Tarifa, Tramo
    from spain_tax.schema.enums import (
        FactKind, IVATreatment, Regime, Entity,
    )
    from spain_tax.services.period_state import recompute_period_state
    import json

    # 1. Taxpayer
    t_rows = await query_tenant_graph(taxpayer_id,
        """MATCH (t:Taxpayer {taxpayer_id: $tid})
           RETURN t.taxpayer_id AS taxpayer_id,
                  t.nif AS nif,
                  t.display_name AS display_name,
                  t.regimen_irpf AS regimen_irpf,
                  t.regimen_iva AS regimen_iva,
                  t.entity_type AS entity_type,
                  t.fiscal_residence_ccaa AS ccaa""", {"tid": taxpayer_id})
    if not t_rows:
        result = (None, [], None, None)
        _HYDRATION_CACHE[key] = result
        return result
    tr = t_rows[0]
    try:
        taxpayer_obj = Taxpayer(
            taxpayer_id=tr["taxpayer_id"],
            nif=tr.get("nif") or "X0000000T",
            display_name=tr.get("display_name") or tr["taxpayer_id"],
            fiscal_residence_ccaa=tr.get("ccaa") or "MAD",
            entity_type=tr.get("entity_type") or "autonomo",
            regimen_irpf=tr.get("regimen_irpf") or "estim_directa_simplif",
            regimen_iva=tr.get("regimen_iva") or "general",
        )
    except Exception:
        taxpayer_obj = None

    # 2. Facts for the period
    f_rows = await query_tenant_graph(taxpayer_id,
        """MATCH (t:Taxpayer {taxpayer_id: $tid})<-[:OWNED_BY]-(f:TaxpayerFact)
           WHERE f.period_year = $year
             AND ($q IS NULL OR f.period_quarter = $q OR f.period_quarter = 0)
           RETURN f.fact_id AS fact_id, f.kind AS kind,
                  f.pgc_account AS pgc, f.amount_eur AS amount,
                  f.iva_amount_eur AS iva_amt,
                  f.iva_treatment AS iva_treatment,
                  f.iva_recoverable_pct AS iva_pct,
                  f.irpf_retention_eur AS irpf_ret,
                  f.eligible_for AS eligible_for,
                  f.vehicle_tipo AS vehicle_tipo,
                  f.vehicle_uso_declarado_pct AS vehicle_uso_pct,
                  f.inmueble_pct_afectacion AS inmueble_pct,
                  f.inmueble_es_vivienda_habitual AS inmueble_vh,
                  f.inmueble_m2_totales AS inmueble_m2_tot,
                  f.inmueble_m2_afectos AS inmueble_m2_af,
                  f.empleado_alta_at AS emp_alta,
                  f.payment_method AS pmethod,
                  f.payment_status AS pstatus,
                  f.asset_useful_life_years AS life_y,
                  f.asset_in_service_at AS service_at,
                  f.description AS description,
                  f.period_quarter AS pq""",
        {"tid": taxpayer_id, "year": period_year, "q": period_quarter})

    facts_list = []
    for r in f_rows:
        try:
            eligible_raw = r.get("eligible_for") or ""
            eligible_list = [eligible_raw] if isinstance(eligible_raw, str) and eligible_raw else (
                list(eligible_raw) if isinstance(eligible_raw, list) else []
            )
            from datetime import date as _date
            def _opt_date(s):
                if not s or not isinstance(s, str):
                    return None
                try:
                    return _date.fromisoformat(s[:10])
                except ValueError:
                    return None
            facts_list.append(TaxpayerFact(
                fact_id=r["fact_id"],
                taxpayer_id=taxpayer_id,
                kind=FactKind(r.get("kind") or "Gasto"),
                source="seed",
                period_year=period_year,
                period_quarter=int(r.get("pq") or 0) or None,
                pgc_account=r.get("pgc") or "",
                amount_eur=float(r.get("amount") or 0),
                iva_amount_eur=float(r.get("iva_amt") or 0),
                iva_treatment=IVATreatment(r.get("iva_treatment") or "exempt"),
                iva_recoverable_pct=float(r.get("iva_pct") or 1.0),
                irpf_retention_eur=float(r.get("irpf_ret") or 0),
                description=r.get("description") or "",
                eligible_for=eligible_list,
                vehicle_tipo=r.get("vehicle_tipo") or "",
                vehicle_uso_declarado_pct=float(r.get("vehicle_uso_pct") or 0.0),
                inmueble_pct_afectacion=float(r.get("inmueble_pct") or 0.0),
                inmueble_es_vivienda_habitual=bool(r.get("inmueble_vh") or False),
                inmueble_m2_totales=float(r.get("inmueble_m2_tot") or 0.0),
                inmueble_m2_afectos=float(r.get("inmueble_m2_af") or 0.0),
                empleado_alta_at=_opt_date(r.get("emp_alta")),
                payment_method=r.get("pmethod") or "",
                asset_useful_life_years=int(r.get("life_y")) if r.get("life_y") else None,
                asset_in_service_at=_opt_date(r.get("service_at")),
            ))
        except Exception:
            continue

    # 3. Tarifa: prefer year+CCAA, fall back to year+ESTATAL_HALF
    tarifa_obj = None
    tar_rows = await query_corpus(
        """MATCH (t:Tarifa) WHERE t.year = $y AND t.ccaa IN [$ccaa, 'ESTATAL_HALF']
           RETURN t.tarifa_id AS id, t.year AS y, t.ccaa AS ccaa, t.tax AS tax,
                  t.statal_tramos_json AS statal, t.autonomico_tramos_json AS auton
           ORDER BY CASE WHEN t.ccaa = $ccaa THEN 0 ELSE 1 END LIMIT 1""",
        {"y": period_year, "ccaa": (taxpayer_obj.fiscal_residence_ccaa if taxpayer_obj else "MAD")})
    if tar_rows:
        tr2 = tar_rows[0]
        try:
            statal = [Tramo(**t) for t in (json.loads(tr2.get("statal") or "[]") or [])]
            auton  = [Tramo(**t) for t in (json.loads(tr2.get("auton") or "[]") or [])]
            tarifa_obj = Tarifa(
                tarifa_id=tr2["id"], year=int(tr2["y"]),
                ccaa=tr2["ccaa"], tax=tr2.get("tax") or "IRPF",
                statal_tramos=statal, autonomico_tramos=auton,
            )
        except Exception:
            tarifa_obj = None

    # 4. PeriodState
    period_state_obj = None
    if taxpayer_obj is not None:
        try:
            period_state_obj = await recompute_period_state(
                taxpayer_obj, period_year, period_quarter,
                facts=facts_list, tarifa=tarifa_obj,
            )
        except Exception:
            period_state_obj = None

    result = (taxpayer_obj, facts_list, tarifa_obj, period_state_obj)
    _HYDRATION_CACHE[key] = result
    return result


async def evaluate_levers_dispatch(state: OptimiseState) -> list[Send]:
    """Fan-out: one evaluate_lever Send per candidate lever."""
    return [Send("evaluate_lever", {"lever": l, "state": state})
            for l in state["levers_candidate"]]


async def rank_with_defense(state: OptimiseState) -> dict:
    """Rank by expected savings: |Δquota| × confidence × (1 − risk-weighted penalty).

    Δquota < 0 means the lever reduces the quota (a saving) — convert to
    positive `savings_eur` so the ranker puts the largest savings first.
    """
    scored = list(state["levers_evaluated"])
    risk_penalty = {"bajo": 0.0, "medio": 0.15, "alto": 0.35}

    def _score(s) -> float:
        savings = max(-s.get("delta_quota_eur", 0.0), 0.0)
        rp = risk_penalty.get(s.get("risk", "medio"), 0.2)
        conf = float(s.get("confidence", 1.0))
        return savings * (1 - rp) * conf

    scored.sort(key=_score, reverse=True)
    return {"ranked": scored}


# ──────────────────────────────────────────────────────────────────────
# Audit branch (added 2026-05-15) — runs parallel to the lever pipeline.
# Each obligation check is a discrete Send-fan-out node calling the
# deterministic rule library in services.audit_rules.
# ──────────────────────────────────────────────────────────────────────
async def select_obligations(state: OptimiseState) -> dict:
    """For (period, taxpayer profile), look up which Modelos apply.

    Driven by :Form nodes seeded in the corpus graph (form_code 036, 100,
    130, 131, 303, 347, 349, 390, 720, 721). For an autónomo, all of these
    can be in scope; the actual check rules emit 'inapplicable' when the
    taxpayer's facts don't trigger the obligation.
    """
    from spain_tax.services.falkor import query_corpus

    year = state["period_year"]
    rows = await query_corpus(
        """MATCH (f:Form)
           WHERE f.year = $year AND coalesce(f.autonomo_relevant, true) = true
           RETURN f.form_code AS code, f.periodicity AS per, f.title AS title""",
        {"year": year},
    )
    # Fallback to current year's :Form set if year-specific not present.
    if not rows:
        rows = await query_corpus(
            """MATCH (f:Form)
               WHERE coalesce(f.autonomo_relevant, true) = true
               RETURN f.form_code AS code, f.periodicity AS per, f.title AS title""",
        )
    obligations = [
        {"form_code": r["code"], "periodicity": r.get("per") or "anual",
         "title": r.get("title") or f"Modelo {r['code']}"}
        for r in rows
    ]
    return {"obligations_in_scope": obligations}


async def audit_dispatch(state: OptimiseState) -> list[Send]:
    """Fan out one Send per (obligation × applicable period unit).

    Quarterly modelos (303, 130, 131, 349) → 4 Sends if full year; else 1.
    Annual modelos (390, 100, 347, 720, 036, 721) → 1 Send.
    """
    sends: list[Send] = []
    pq = state.get("period_quarter")
    quarters = [pq] if pq else [1, 2, 3, 4]

    for ob in state.get("obligations_in_scope", []):
        code = ob["form_code"]
        per = (ob.get("periodicity") or "").lower()
        if per == "trimestral":
            for q in quarters:
                sends.append(Send("audit_check_quarterly",
                                   {"state": state, "form_code": code, "quarter": q}))
        else:
            sends.append(Send("audit_check_annual",
                               {"state": state, "form_code": code}))
    # Always run the alta + reta + libros + SII + 232 checks once per audit
    sends.append(Send("audit_check_alta",   {"state": state}))
    sends.append(Send("audit_check_reta",   {"state": state}))
    sends.append(Send("audit_check_libros", {"state": state}))
    sends.append(Send("audit_check_sii",    {"state": state}))
    sends.append(Send("audit_check_annual", {"state": state, "form_code": "232"}))
    return sends


async def audit_check_quarterly(payload: dict) -> dict:
    """Dispatch Modelo 303/130/131/349 quarterly checks."""
    state = payload["state"]
    code = payload["form_code"]
    q = payload["quarter"]

    taxpayer_obj, facts_list, _, _ = await _hydrate_inputs(
        state["taxpayer_id"], state["period_year"], q,
    )
    if taxpayer_obj is None:
        return {"audit_findings": []}

    finding: dict | None = None
    if code == "303":
        finding = audit_rules.check_iva_quarterly(
            facts=facts_list, taxpayer=taxpayer_obj,
            period_year=state["period_year"], period_quarter=q,
            declared_303=None,
        )
    elif code in ("130", "131"):
        # Only one of (130, 131) applies per taxpayer based on régimen.
        # Skip the other to avoid a duplicate IRPF-quarterly finding.
        regimen = (getattr(taxpayer_obj, "regimen_irpf", "") or "").lower()
        is_modulos = "objetiva" in regimen or "modulos" in regimen
        if (code == "130" and is_modulos) or (code == "131" and not is_modulos):
            return {"audit_findings": []}
        finding = audit_rules.check_irpf_quarterly(
            facts=facts_list, taxpayer=taxpayer_obj,
            period_year=state["period_year"], period_quarter=q,
            declared_130=None,
        )
    elif code == "349":
        # v1: not implemented; emit inapplicable so the report shows it
        finding = audit_rules._finding(
            obligation="intracom_349",
            label=f"Modelo 349 op. intracomunitarias — {state['period_year']} Q{q}",
            severity="inapplicable",
            declared=None, expected=0.0,
            period_year=state["period_year"], period_quarter=q,
            deadline_iso=f"{state['period_year']}-{['04-20','07-20','10-20','01-30'][q-1]}",
            raw_evidence=[],
            note="modelo 349 rule deferred to v1.1",
        )
    return {"audit_findings": [finding] if finding else []}


async def audit_check_annual(payload: dict) -> dict:
    """Dispatch Modelo 390/100/347/720/036/721 annual checks."""
    state = payload["state"]
    code = payload["form_code"]

    taxpayer_obj, facts_list, _, period_state_obj = await _hydrate_inputs(
        state["taxpayer_id"], state["period_year"], None,
    )
    if taxpayer_obj is None:
        return {"audit_findings": []}

    # Annual checks may need quarterly findings already in flight; we read
    # them from state at the time this Send fires (LangGraph aggregates
    # via the annotated reducer on audit_findings).
    quarterly_findings = list(state.get("audit_findings", []))

    finding: dict | None = None
    if code == "390":
        finding = audit_rules.check_iva_annual(
            quarterly_findings=quarterly_findings,
            period_year=state["period_year"], declared_390=None,
        )
    elif code == "100":
        finding = audit_rules.check_irpf_annual(
            period_state=period_state_obj,
            quarterly_findings=quarterly_findings,
            period_year=state["period_year"], declared_100=None,
        )
    elif code == "347":
        finding = audit_rules.check_m347(
            facts=facts_list, period_year=state["period_year"],
        )
    elif code == "111":
        finding = audit_rules.check_retenciones_111(
            facts=facts_list, period_year=state["period_year"], declared_111=None,
        )
    elif code == "720":
        finding = audit_rules.check_bienes_extranjero_720(
            facts=facts_list, period_year=state["period_year"],
        )
    elif code == "721":
        # Criptos en el extranjero — same shape as 720, threshold per currency.
        # v1: emit inapplicable; full rule when fact schema carries 'tipo=crypto'.
        finding = audit_rules._finding(
            obligation="criptos_extranjero",
            label=f"Modelo 721 monedas virtuales extranjero — {state['period_year']}",
            severity="inapplicable",
            declared=None, expected=0.0,
            period_year=state["period_year"], period_quarter=None,
            deadline_iso=f"{state['period_year']+1}-03-31",
            raw_evidence=[],
            note="modelo 721 rule deferred to v1.1 (needs crypto fact kind)",
        )
    elif code == "232":
        finding = audit_rules.check_op_vinculadas_232(
            facts=facts_list, period_year=state["period_year"],
        )
    elif code == "036":
        # Handled by audit_check_alta separately
        return {"audit_findings": []}
    return {"audit_findings": [finding] if finding else []}


async def audit_check_libros(payload: dict) -> dict:
    """Libros registro — not a modelo but an ongoing obligation."""
    state = payload["state"]
    taxpayer_obj, facts_list, _, _ = await _hydrate_inputs(
        state["taxpayer_id"], state["period_year"], None,
    )
    if taxpayer_obj is None:
        return {"audit_findings": []}
    finding = audit_rules.check_libros_registro(
        facts=facts_list, taxpayer=taxpayer_obj, period_year=state["period_year"],
    )
    return {"audit_findings": [finding]}


async def audit_check_sii(payload: dict) -> dict:
    """SII aplicabilidad — not a modelo, threshold check on facturación."""
    state = payload["state"]
    taxpayer_obj, facts_list, _, _ = await _hydrate_inputs(
        state["taxpayer_id"], state["period_year"], None,
    )
    if taxpayer_obj is None:
        return {"audit_findings": []}
    finding = audit_rules.check_sii_aplicabilidad(
        facts=facts_list, period_year=state["period_year"],
    )
    return {"audit_findings": [finding]}


async def audit_check_alta(payload: dict) -> dict:
    state = payload["state"]
    taxpayer_obj, _, _, _ = await _hydrate_inputs(
        state["taxpayer_id"], state["period_year"], None,
    )
    if taxpayer_obj is None:
        return {"audit_findings": []}
    finding = audit_rules.check_alta_036(
        taxpayer=taxpayer_obj, period_year=state["period_year"],
    )
    return {"audit_findings": [finding]}


async def audit_check_reta(payload: dict) -> dict:
    state = payload["state"]
    _, _, _, period_state_obj = await _hydrate_inputs(
        state["taxpayer_id"], state["period_year"], None,
    )
    finding = audit_rules.check_reta(
        period_state=period_state_obj,
        period_year=state["period_year"],
        declared_reta=None,
    )
    return {"audit_findings": [finding]}


async def consolidate_findings(state: OptimiseState) -> dict:
    """Roll up audit_findings + lever-opportunity findings; compute verdict."""
    findings = list(state.get("audit_findings", []))

    # Bridge: convert ranked levers (savings) into 'opportunity' findings so
    # the audit dossier surfaces both compliance gaps AND missed savings.
    for lever in state.get("ranked", []):
        opp = audit_rules.lever_to_opportunity_finding(
            lever, state["taxpayer_id"], state["period_year"],
        )
        if opp["severity"] == "opportunity":
            findings.append(opp)

    # Severity rollup
    counts: dict[str, int] = {}
    for f in findings:
        counts[f["severity"]] = counts.get(f["severity"], 0) + 1
    if counts.get("deficit", 0) > 0 or counts.get("missing", 0) > 0:
        verdict = "deficit"
    elif counts.get("warning", 0) > 0:
        verdict = "warnings"
    else:
        verdict = "compliant"

    # Stable ordering for the report: by deadline, then severity weight
    sev_weight = {"deficit": 0, "missing": 1, "warning": 2,
                  "opportunity": 3, "ok": 4, "inapplicable": 5,
                  "contradiction": 0}
    findings.sort(key=lambda f: (sev_weight.get(f["severity"], 9),
                                   f.get("deadline") or ""))

    # Trust-contract enforcement: drop any finding without citations
    # (better to drop than to ship an uncited verdict).
    findings = [f for f in findings if f.get("citations")]

    return {"consolidated_findings": findings,
            "severity_counts": counts,
            "overall_verdict": verdict}


async def synthesize_answer(state: OptimiseState) -> dict:
    """LLM synthesis (BYO synth client). Audience-tuned register.

    NOW renders the unified pre-audit + optimisation report:
      - Section 1: per-obligation audit findings (compliance verdict)
      - Section 2: ranked lever opportunities (savings)

    The LLM receives the consolidated_findings list. It is instructed
    NOT to invent numbers, NOT to omit citations, and to render in the
    audience's register (autónomo: plain Spanish; accountant: technical
    Spanish with art./RD references; inspector: forensic).
    """
    from spain_tax.services.llm_synth import synthesize
    answer = await synthesize(
        ranked=state["ranked"],
        audience=state["audience"],
        period_year=state["period_year"],
        # New kwargs — synthesizer falls back gracefully if it doesn't
        # know about these (legacy callers continue to work).
        consolidated_findings=state.get("consolidated_findings", []),
        severity_counts=state.get("severity_counts", {}),
        overall_verdict=state.get("overall_verdict", "compliant"),
    )
    return {"answer_md": answer}


# ──────────────────────────────────────────────────────────────────────
# Graph
# ──────────────────────────────────────────────────────────────────────
def build_optimise_graph():
    """Compile the unified pre-audit + optimisation graph.

    Topology — two branches that run in parallel after classify_facts and
    converge at the synthesizer:

        load_facts → classify_facts ┬─→ enumerate_levers → evaluate_lever (×N)
                                    │                            ↓
                                    │                     rank_with_defense
                                    │                            ↓
                                    └─→ select_obligations → audit_check_* (×M)
                                                                ↓
                                                       consolidate_findings
                                                                ↓
                                                       synthesize_answer → END

    Both branches must complete before synthesize_answer fires (LangGraph's
    super-step semantics handle this implicitly via the converging edges).
    """
    g = StateGraph(OptimiseState)

    # Existing nodes
    g.add_node("load_facts",            load_facts)
    g.add_node("classify_facts",        classify_facts)
    g.add_node("enumerate_levers",      enumerate_levers)
    g.add_node("evaluate_lever",        evaluate_lever)
    g.add_node("rank_with_defense",     rank_with_defense)

    # Audit branch nodes
    g.add_node("select_obligations",    select_obligations)
    g.add_node("audit_check_quarterly", audit_check_quarterly)
    g.add_node("audit_check_annual",    audit_check_annual)
    g.add_node("audit_check_alta",      audit_check_alta)
    g.add_node("audit_check_reta",      audit_check_reta)
    g.add_node("audit_check_libros",    audit_check_libros)
    g.add_node("audit_check_sii",       audit_check_sii)
    g.add_node("consolidate_findings",  consolidate_findings)

    g.add_node("synthesize_answer",     synthesize_answer)

    g.set_entry_point("load_facts")
    g.add_edge("load_facts",                "classify_facts")

    # Branch fan-out — both pipelines start from classify_facts
    g.add_edge("classify_facts",            "enumerate_levers")
    g.add_edge("classify_facts",            "select_obligations")

    # Lever branch
    g.add_conditional_edges("enumerate_levers", evaluate_levers_dispatch,
                              ["evaluate_lever"])
    g.add_edge("evaluate_lever",            "rank_with_defense")

    # Audit branch
    g.add_conditional_edges("select_obligations", audit_dispatch, [
        "audit_check_quarterly", "audit_check_annual",
        "audit_check_alta",      "audit_check_reta",
        "audit_check_libros",    "audit_check_sii",
    ])
    g.add_edge("audit_check_quarterly",     "consolidate_findings")
    g.add_edge("audit_check_annual",        "consolidate_findings")
    g.add_edge("audit_check_alta",          "consolidate_findings")
    g.add_edge("audit_check_reta",          "consolidate_findings")
    g.add_edge("audit_check_libros",        "consolidate_findings")
    g.add_edge("audit_check_sii",           "consolidate_findings")

    # Convergence — synthesizer waits for BOTH branches
    g.add_edge("rank_with_defense",         "synthesize_answer")
    g.add_edge("consolidate_findings",      "synthesize_answer")
    g.add_edge("synthesize_answer",         END)

    return g.compile()
