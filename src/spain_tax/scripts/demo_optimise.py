"""End-to-end demo: synthetic Holded-shape facts → optimise_graph → ranked levers.

Walks the full pipeline a real tenant would hit:

    1. provision_tenant_graph(taxpayer_id)            — clone Norm + Lever subset
    2. seed Taxpayer + a handful of TaxpayerFact rows  — "what Holded would send"
    3. invoke optimise_graph                          — load → enumerate → evaluate → rank
    4. print the ranked levers + their grounded_in citations

Skips embed/classify by design (no Voyage key + no LLM): the enumerate_levers
node uses metadata predicates (regimen + entity + CCAA + facturación), which
is enough to demonstrate the lever-ranking pipeline. classify_facts is a
no-op when no embedding service is reachable.

Usage:
    python -m spain_tax.scripts.demo_optimise
    python -m spain_tax.scripts.demo_optimise --taxpayer DEMO_AUTONOMO_01 --year 2024
"""

from __future__ import annotations
import argparse
import asyncio
import json
import sys
from datetime import datetime


async def main_async(taxpayer_id: str, year: int) -> int:
    from spain_tax.services.falkor import (
        provision_tenant_graph, query_tenant_graph, tenant_graph_name,
    )

    print(f"=== demo_optimise: taxpayer={taxpayer_id} year={year} ===\n")

    # ── 1. provision the tenant graph (clones Norm/Lever from corpus) ─────
    print("── 1/4 provision_tenant_graph (clone corpus subset) ──")
    started = datetime.utcnow()
    result = await provision_tenant_graph(taxpayer_id)
    elapsed = (datetime.utcnow() - started).total_seconds()
    print(f"  graph={result['tenant_graph']}")
    print(f"  cloned_norms={result['cloned_norms']}  cloned_levers={result['cloned_levers']}  "
          f"cloned_edges={result.get('cloned_edges', 0)}")
    print(f"  ddl_applied={result['ddl'].get('applied','?')}  "
          f"ddl_failed={result['ddl'].get('failed','?')}")
    print(f"  ({elapsed:.1f}s)\n")

    # ── 2. seed Taxpayer profile + a handful of synthetic facts ───────────
    print("── 2/4 seed Taxpayer + TaxpayerFact rows (Holded-shape) ──")
    # Use canonical Regime + Entity enum values (Regime.ESTIM_DIRECTA_SIMPLIF,
    # Entity.AUTONOMO) so enumerate_levers's IN-list predicates fire.
    await query_tenant_graph(taxpayer_id, """
        MERGE (t:Taxpayer {taxpayer_id: $tid})
        SET t.regimen_irpf = 'estim_directa_simplif',
            t.entity_type = 'autonomo',
            t.fiscal_residence_ccaa = 'MAD',
            t.iae_principal = '722',
            t.alta_iae_date = '2022-01-15',
            t.first_alta_reta_date = '2022-01-15',
            t.had_baja_in_last_5y = false,
            t.is_pluriempleo = false
    """, {"tid": taxpayer_id})

    # Use canonical FactKind values so recompute_period_state aggregates
    # correctly (FacturaEmitida → ingresos_actividad; FacturaRecibida → gastos_deducibles;
    # Vehiculo / Inmueble / Empleado are asset-type facts the levers query directly).
    facts = [
        # ── facturación trimestral autónomo profesional (4 × ~12K€ = 50K€ revenue)
        {"fact_id": "f.1", "kind": "FacturaEmitida",  "pgc_account": "705", "amount_eur": 12_500.0, "iva_amount_eur": 2_625.0, "iva_treatment": "fully_deductible", "description": "Honorarios diseño web cliente A", "period_quarter": 1},
        {"fact_id": "f.2", "kind": "FacturaEmitida",  "pgc_account": "705", "amount_eur": 14_200.0, "iva_amount_eur": 2_982.0, "iva_treatment": "fully_deductible", "description": "Honorarios diseño web cliente B", "period_quarter": 2},
        {"fact_id": "f.3", "kind": "FacturaEmitida",  "pgc_account": "705", "amount_eur":  9_800.0, "iva_amount_eur": 2_058.0, "iva_treatment": "fully_deductible", "description": "Mantenimiento mensual cliente B", "period_quarter": 3},
        {"fact_id": "f.4", "kind": "FacturaEmitida",  "pgc_account": "705", "amount_eur": 13_700.0, "iva_amount_eur": 2_877.0, "iva_treatment": "fully_deductible", "description": "Proyecto e-commerce cliente C", "period_quarter": 4},
        # ── gastos corrientes (~14K€ deducibles, deja rendimiento neto ≈36K€)
        {"fact_id": "f.5", "kind": "FacturaRecibida", "pgc_account": "621", "amount_eur": 4_800.0, "iva_amount_eur": 1_008.0, "iva_treatment": "fully_deductible", "description": "Alquiler oficina/coworking compartida", "eligible_for": "afecto_actividad", "period_quarter": 0},
        {"fact_id": "f.6", "kind": "FacturaRecibida", "pgc_account": "628", "amount_eur": 1_440.0, "iva_amount_eur":   302.4, "iva_treatment": "fully_deductible", "description": "Suministros vivienda habitual (luz/agua/internet)", "eligible_for": "suministros_vivienda_30pct", "period_quarter": 0},
        {"fact_id": "f.7", "kind": "FacturaRecibida", "pgc_account": "629", "amount_eur":   980.0, "iva_amount_eur":   205.8, "iva_treatment": "fully_deductible", "description": "Manutención días desplazamiento cliente", "eligible_for": "dietas_manutencion", "period_quarter": 0, "payment_method": "tarjeta"},
        {"fact_id": "f.10","kind": "FacturaRecibida", "pgc_account": "623", "amount_eur":  2_200.0, "iva_amount_eur":   462.0, "iva_treatment": "fully_deductible", "description": "Asesoría fiscal y contable", "period_quarter": 0},
        # ── activos amortizables (Activo kind so the amortización lever fires)
        {"fact_id": "f.9", "kind": "Activo", "pgc_account": "217", "amount_eur":  3_400.0, "iva_amount_eur":   714.0, "iva_treatment": "fully_deductible", "description": "Equipo informático (portátil + monitor)", "asset_grupo_pgc": 2, "asset_useful_life_years": 4, "asset_in_service_at": "2024-02-15"},
        # ── vehículo (Vehiculo kind — uso_mixto al 30%)
        {"fact_id": "f.veh.1", "kind": "Vehiculo", "pgc_account": "218", "amount_eur": 28_000.0, "iva_amount_eur": 5_880.0, "iva_treatment": "fully_deductible", "description": "Vehículo turismo uso mixto profesional", "vehicle_tipo": "turismo", "vehicle_uso_declarado_pct": 30.0, "asset_in_service_at": "2024-01-15"},
        # ── inmueble (vivienda habitual con 20% afectación → suministros 30% lever fires)
        {"fact_id": "f.inm.1", "kind": "Inmueble", "pgc_account": "210", "amount_eur": 0.0, "description": "Vivienda habitual con despacho profesional", "inmueble_pct_afectacion": 20.0, "inmueble_es_vivienda_habitual": True, "inmueble_m2_totales": 90.0, "inmueble_m2_afectos": 18.0},
        # ── alta RETA reciente — tarifa plana lever
        {"fact_id": "f.emp.1", "kind": "Empleado", "pgc_account": "640", "amount_eur": 0.0, "description": "Alta del propio autónomo en RETA", "empleado_alta_at": "2024-01-15"},
    ]
    for f in facts:
        await query_tenant_graph(taxpayer_id, """
            MERGE (f:TaxpayerFact {fact_id: $fid})
            SET f.taxpayer_id = $tid, f.period_year = $year,
                f.period_quarter = $q, f.kind = $kind,
                f.pgc_account = $pgc, f.amount_eur = $amt,
                f.iva_amount_eur = $iva_amt,
                f.iva_treatment = $iva, f.description = $desc,
                f.eligible_for = $eligible,
                f.vehicle_tipo = $vt,
                f.vehicle_uso_declarado_pct = $vupct,
                f.inmueble_pct_afectacion = $impct,
                f.inmueble_es_vivienda_habitual = $imvh,
                f.empleado_alta_at = $emp_alta,
                f.payment_method = $pmethod,
                f.payment_status = $pstatus,
                f.asset_useful_life_years = $life_y,
                f.asset_in_service_at = $service_at,
                f.iva_recoverable_pct = 1.0,
                f.irpf_retention_eur = 0.0
            WITH f
            MATCH (t:Taxpayer {taxpayer_id: $tid})
            MERGE (f)-[:OWNED_BY]->(t)
        """, {
            "fid": f["fact_id"], "tid": taxpayer_id, "year": year,
            "q": f.get("period_quarter", 0), "kind": f["kind"],
            "pgc": f.get("pgc_account", ""), "amt": f.get("amount_eur", 0.0),
            "iva_amt": f.get("iva_amount_eur", 0.0),
            "iva": f.get("iva_treatment", "exempt"), "desc": f.get("description", ""),
            "eligible": f.get("eligible_for", ""),
            "vt": f.get("vehicle_tipo", ""),
            "vupct": f.get("vehicle_uso_declarado_pct", 0.0),
            "impct": f.get("inmueble_pct_afectacion", 0.0),
            "imvh":  f.get("inmueble_es_vivienda_habitual", False),
            "emp_alta": f.get("empleado_alta_at", ""),
            "pmethod": f.get("payment_method", ""),
            "pstatus": f.get("payment_status", "unpaid"),
            "life_y": f.get("asset_useful_life_years"),
            "service_at": f.get("asset_in_service_at", ""),
        })
    print(f"  inserted {len(facts)} facts (4 ingresos + 6 gastos)")
    rows = await query_tenant_graph(taxpayer_id, """
        MATCH (t:Taxpayer {taxpayer_id: $tid})<-[:OWNED_BY]-(f:TaxpayerFact)
        WHERE f.period_year = $year
        RETURN sum(CASE WHEN f.kind='FacturaEmitida'  THEN f.amount_eur ELSE 0 END) AS ingresos,
               sum(CASE WHEN f.kind='FacturaRecibida' THEN f.amount_eur ELSE 0 END) AS gastos
    """, {"tid": taxpayer_id, "year": year})
    if rows:
        ing = rows[0].get("ingresos", 0) or 0
        gas = rows[0].get("gastos", 0) or 0
        print(f"  ingresos {ing:>10,.2f} €   gastos {gas:>10,.2f} €   "
              f"rendimiento neto previo ≈ {ing - gas:>10,.2f} €\n")

    # ── 3. drive optimise_graph end-to-end ────────────────────────────────
    print("── 3/4 invoke optimise_graph ──")
    from spain_tax.graphs.optimise_graph import build_optimise_graph
    from spain_tax.graphs.state import OptimiseState

    graph = build_optimise_graph()
    initial: OptimiseState = {
        "taxpayer_id": taxpayer_id,
        "period_year": year,
        "period_quarter": None,
        "audience": "autonomo",
        "facts_loaded": 0,
        "facts_classified": 0,
        "levers_candidate": [],
        "levers_evaluated": [],
        "ranked": [],
        "answer_md": "",
    }
    started = datetime.utcnow()
    final = await graph.ainvoke(initial)
    elapsed = (datetime.utcnow() - started).total_seconds()
    print(f"  facts_loaded={final.get('facts_loaded')}  "
          f"facts_classified={final.get('facts_classified')}  "
          f"levers_candidate={len(final.get('levers_candidate') or [])}  "
          f"({elapsed:.1f}s)\n")

    # ── 4. render results ─────────────────────────────────────────────────
    print("── 4/4 ranked recommendations ──")
    ranked = final.get("ranked") or []
    if not ranked:
        print("  (no levers ranked — likely no taxpayer-meta match in tenant graph)")
    for i, s in enumerate(ranked[:8], 1):
        delta_q = s.get("delta_quota_eur", 0.0)
        delta_b = s.get("delta_base_eur", 0.0)
        risk    = s.get("risk", "?")
        conf    = s.get("confidence", 1.0)
        cites   = s.get("citations", [])
        assums  = s.get("assumptions", [])
        cite_str = ", ".join(cites[:3]) if cites else "(no doctrinal citations attached yet)"
        print(f"  [{i}] {s['lever_id']}")
        print(f"       Δquota={delta_q:>9,.2f} €    Δbase={delta_b:>9,.2f} €    risk={risk}    conf={conf:.2f}")
        print(f"       defended_by: {cite_str}")
        if assums:
            for a in assums[:3]:
                print(f"       · {a}")
    print()

    # Also fetch the GROUNDED_IN citations from the tenant graph so we can
    # show "this lever's claim is anchored in this Ley/RD"
    if ranked:
        print("── grounded_in (per-lever statutory anchors) ──")
        for s in ranked[:5]:
            grounded = await query_tenant_graph(taxpayer_id, """
                MATCH (l:Lever {canonical_id: $lid})-[r:GROUNDED_IN]->(n:Norm)
                RETURN n.canonical_id AS nid, r.role AS role,
                       coalesce(r.ref_canonical_id, n.canonical_id) AS ref
            """, {"lid": s["lever_id"]})
            anchors = [f"{g['ref']}({g['role']})" for g in grounded]
            print(f"  {s['lever_id']:55s}  → {', '.join(anchors) if anchors else '(no anchor)'}")
        print()

    # answer_md from the synthesizer (will be a fallback markdown when no LLM)
    if final.get("answer_md"):
        print("── synthesized answer (audience=autonomo) ──")
        print(final["answer_md"][:1200])
        if len(final["answer_md"]) > 1200:
            print(f"… [+{len(final['answer_md']) - 1200} chars truncated]")

    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--taxpayer", default="DEMO_AUTONOMO_01")
    p.add_argument("--year", type=int, default=2024)
    args = p.parse_args(argv)
    return asyncio.run(main_async(args.taxpayer, args.year))


if __name__ == "__main__":
    sys.exit(main())
