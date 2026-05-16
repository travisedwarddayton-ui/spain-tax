"""Seed Spanish tax forms (modelos) → :Form nodes with :Casilla sub-records.

Bakes the highest-leverage modelos for autónomos, with their casillas
edged to the governing :Norm:Apartado. The synthesizer then can say
"report this in casilla 130 of modelo 130 for fiscal year 2024" instead
of generic legal references.

Modelos covered v1:
  036 — alta censal
  100 — Renta anual
  130 — pago fraccionado IRPF estim. directa
  131 — pago fraccionado IRPF estim. objetiva (módulos)
  303 — IVA trimestral
  390 — IVA resumen anual
  347 — operaciones con terceros >3.005,06€
  349 — operaciones intracomunitarias
  720 — bienes en el extranjero
  721 — cripto en el extranjero

Usage:
    python -m spain_tax.scripts.seed_forms [--year 2024] [--dry-run]
"""

from __future__ import annotations
import argparse
import asyncio
import sys


# (form_code, year, title, periodicity, autonomo_relevant, governing_orden, casillas)
# Casillas: (number, label, governing_norm, section, aggregates_pgc_accounts, formula)
FORMS = [
    ("036", 2024, "Declaración censal de alta, modificación y baja",
     "informativa", True, "ES.OM.HFP.HAC.609.2021",
     [
         (110, "NIF / CIF",                                        "ES.LEY.58.2003.art.29", "Identificación", [], ""),
         (111, "Nombre y apellidos / Razón social",                "ES.LEY.58.2003.art.29", "Identificación", [], ""),
         (400, "Causa de presentación",                            "ES.RD.1065.2007.art.7", "Datos generales", [], ""),
         (402, "Fecha de inicio de actividad",                     "ES.RD.1065.2007.art.7", "Datos generales", [], ""),
         (415, "Régimen IRPF",                                     "ES.LEY.35.2006.art.31", "Regímenes", [], ""),
         (517, "Régimen IVA",                                      "ES.LEY.37.1992.art.122", "Regímenes", [], ""),
         (525, "Opción/renuncia a regímenes especiales IVA",       "ES.LEY.37.1992.art.122", "Regímenes", [], ""),
     ]),
    ("130", 2024, "Pago fraccionado IRPF — actividades económicas (estim. directa)",
     "trimestral", True, "ES.OM.HFP.1335.2018",
     [
         (1,  "Ingresos computables",                              "ES.LEY.35.2006.art.27", "Datos económicos", ["700","705"], ""),
         (2,  "Gastos deducibles",                                 "ES.LEY.35.2006.art.30", "Datos económicos", ["62*","64*","68*"], ""),
         (3,  "Rendimiento neto previo (1-2)",                     "ES.LEY.35.2006.art.30", "Datos económicos", [], "1 - 2"),
         (4,  "20% sobre el rendimiento neto",                     "ES.LEY.35.2006.art.110.b", "Cálculo cuota", [], "0.20 * 3"),
         (5,  "Pagos fraccionados anteriores",                     "ES.RD.439.2007.art.110", "Cálculo cuota", [], ""),
         (6,  "Retenciones e ingresos a cuenta",                   "ES.LEY.35.2006.art.99", "Cálculo cuota", [], ""),
         (7,  "Resultado: a ingresar / a deducir",                 "ES.LEY.35.2006.art.110", "Cálculo cuota", [], "4 - 5 - 6"),
     ]),
    ("131", 2024, "Pago fraccionado IRPF — actividades económicas (estim. objetiva)",
     "trimestral", True, "ES.OM.HFP.1335.2018",
     [
         (1,  "Rendimiento neto previo según módulos",             "ES.LEY.35.2006.art.31", "Datos económicos", [], ""),
         (2,  "Cantidad a ingresar (% según actividad IAE)",       "ES.LEY.35.2006.art.110.b", "Cálculo cuota", [], ""),
     ]),
    ("303", 2024, "IVA — autoliquidación trimestral",
     "trimestral", True, "ES.OM.HFP.1335.2018",
     [
         (1,  "Base imponible IVA repercutido tipo general 21%",   "ES.LEY.37.1992.art.78", "IVA devengado", ["700","705"], ""),
         (3,  "Cuota repercutida tipo general 21%",                "ES.LEY.37.1992.art.90", "IVA devengado", [], "0.21 * 1"),
         (4,  "Base imponible IVA repercutido tipo reducido 10%",  "ES.LEY.37.1992.art.91", "IVA devengado", [], ""),
         (6,  "Cuota repercutida tipo reducido 10%",               "ES.LEY.37.1992.art.91", "IVA devengado", [], "0.10 * 4"),
         (7,  "Base imponible IVA repercutido superreducido 4%",   "ES.LEY.37.1992.art.91", "IVA devengado", [], ""),
         (9,  "Cuota repercutida tipo superreducido 4%",           "ES.LEY.37.1992.art.91", "IVA devengado", [], "0.04 * 7"),
         (29, "Cuotas IVA soportado deducibles",                   "ES.LEY.37.1992.art.92", "IVA deducible", ["472"], ""),
         (33, "Compensación de cuotas negativas anteriores",       "ES.LEY.37.1992.art.99", "Resultado", [], ""),
         (38, "Resultado: a ingresar / a compensar / a devolver",  "ES.LEY.37.1992.art.115", "Resultado", [], "(3+6+9) - 29 - 33"),
     ]),
    ("390", 2024, "IVA — declaración-resumen anual",
     "anual", True, "ES.OM.HFP.1335.2018",
     [
         (10, "Total ventas y servicios prestados",                "ES.LEY.37.1992.art.164", "Operaciones realizadas", ["700","705"], ""),
         (33, "Total IVA soportado deducible",                     "ES.LEY.37.1992.art.92", "Operaciones realizadas", ["472"], ""),
         (88, "Resultado anual de la liquidación",                 "ES.LEY.37.1992.art.164", "Resultado", [], ""),
     ]),
    ("347", 2024, "Declaración informativa de operaciones con terceras personas",
     "anual", True, "ES.RD.1065.2007.art.31",
     [
         (1, "NIF declarante",                                     "ES.RD.1065.2007.art.31", "Identificación", [], ""),
         (2, "Operaciones con cada cliente/proveedor >3.005,06€",  "ES.RD.1065.2007.art.32", "Operaciones", [], ""),
     ]),
    ("349", 2024, "Declaración recapitulativa de operaciones intracomunitarias",
     "trimestral", True, "ES.OM.HFP.HAP.685.2014",
     [
         (1, "NIF intracomunitario",                               "ES.LEY.37.1992.art.164", "Identificación", [], ""),
         (2, "NIF de la contraparte UE",                           "ES.LEY.37.1992.art.164", "Operaciones", [], ""),
         (3, "Importe de la operación intracomunitaria",           "ES.LEY.37.1992.art.25", "Operaciones", [], ""),
     ]),
    ("100", 2024, "Renta anual — IRPF persona física",
     "anual", True, "ES.OM.HFP.HAC.265.2024",
     [
         (200, "Rendimientos del capital inmobiliario",            "ES.LEY.35.2006.art.22", "Rendimientos", [], ""),
         (105, "Rendimientos del trabajo",                         "ES.LEY.35.2006.art.17", "Rendimientos", [], ""),
         (165, "Rendimientos netos actividades económicas (estim. directa)", "ES.LEY.35.2006.art.30", "Actividades económicas", [], ""),
         (197, "Rendimientos netos actividades económicas (estim. objetiva)","ES.LEY.35.2006.art.31", "Actividades económicas", [], ""),
         (505, "Base liquidable general",                          "ES.LEY.35.2006.art.50", "Liquidación", [], ""),
         (517, "Cuota íntegra estatal",                            "ES.LEY.35.2006.art.62", "Liquidación", [], ""),
         (553, "Cuota íntegra autonómica",                         "ES.LEY.35.2006.art.74", "Liquidación", [], ""),
         (595, "Resultado de la declaración",                      "ES.LEY.35.2006.art.103", "Resultado", [], ""),
     ]),
    ("720", 2024, "Declaración informativa de bienes y derechos en el extranjero",
     "anual", True, "ES.OM.HAP.72.2013",
     [
         (1, "Cuentas en entidades financieras extranjeras",       "ES.LEY.7.2012.disp.adic.18", "Bienes", [], ""),
         (2, "Valores, acciones, fondos en el extranjero",         "ES.LEY.7.2012.disp.adic.18", "Bienes", [], ""),
         (3, "Bienes inmuebles en el extranjero",                  "ES.LEY.7.2012.disp.adic.18", "Bienes", [], ""),
     ]),
    ("721", 2024, "Declaración informativa de monedas virtuales en el extranjero",
     "anual", True, "ES.RD.249.2023",
     [
         (1, "Saldo de monedas virtuales en custodia exterior",    "ES.LEY.10.2010.art.39bis", "Cripto", [], ""),
     ]),
]


async def main_async(year_filter: int | None = None, dry_run: bool = False):
    rows = [f for f in FORMS if year_filter is None or f[1] == year_filter]

    if dry_run:
        print(f"[dry-run] {len(rows)} :Form nodes would be upserted")
        for code, year, title, periodicity, ar, gov, casillas in rows:
            print(f"  modelo {code} {year} ({periodicity}, {len(casillas)} casillas) — {title[:60]}")
        return 0

    from spain_tax.services.falkor import query_corpus
    from spain_tax.schema.form import Form, Casilla

    upserted = 0
    edges = 0

    for code, year, title, periodicity, ar, gov, casillas_raw in rows:
        casillas = [
            Casilla(
                number=n, label=lbl, description="", governing_norm=gn,
                section=sec, aggregates_pgc_accounts=accs, formula=formula,
            )
            for (n, lbl, gn, sec, accs, formula) in casillas_raw
        ]
        form = Form(
            form_code=code, year=year, title=title, periodicity=periodicity,
            autonomo_relevant=ar, casillas=casillas, governing_orden=gov,
            valid_from=f"{year}-01-01", valid_to=f"{year}-12-31",
        )
        await query_corpus(
            "MERGE (f:Form {form_code: $code, year: $year}) SET f += $props",
            {"code": code, "year": year, "props": form.to_cypher_props()},
        )
        upserted += 1

        # Optional [:CREATED_BY] edge to the governing OM
        if gov:
            rows_n = await query_corpus(
                "MATCH (n:Norm {canonical_id: $cid}) RETURN n.canonical_id LIMIT 1",
                {"cid": gov},
            )
            if rows_n:
                await query_corpus(
                    """MATCH (f:Form {form_code: $code, year: $year})
                       MATCH (n:Norm {canonical_id: $cid})
                       MERGE (f)-[:CREATED_BY]->(n)""",
                    {"code": code, "year": year, "cid": gov},
                )
                edges += 1

    print(f"[ok] {upserted} :Form upserted, {edges} [:CREATED_BY] edges")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--year", type=int)
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args(argv)
    return asyncio.run(main_async(args.year, args.dry_run))


if __name__ == "__main__":
    sys.exit(main())
