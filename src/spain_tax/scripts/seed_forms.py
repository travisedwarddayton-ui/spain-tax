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
    # ── Added 2026-05-17 (Gap B): IS + retenciones + atribución rentas ──
    ("200", 2024, "Impuesto sobre Sociedades — declaración anual",
     "anual", False, "ES.OM.HFP.HAC.342.2024",
     [
         (500, "Resultado contable del ejercicio",                 "ES.LEY.27.2014.art.10", "Resultado", ["129"], ""),
         (301, "Aumentos al resultado contable (ajustes positivos)","ES.LEY.27.2014.art.15", "Ajustes fiscales", [], ""),
         (302, "Disminuciones al resultado contable (ajustes negativos)","ES.LEY.27.2014.art.11", "Ajustes fiscales", [], ""),
         (550, "Base imponible previa",                            "ES.LEY.27.2014.art.10", "Base imponible", [], "500+301-302"),
         (1003,"Reserva de capitalización",                         "ES.LEY.27.2014.art.25", "Reducciones", [], ""),
         (1037,"Reserva de nivelación (PYMES)",                     "ES.LEY.27.2014.art.105", "Reducciones", [], ""),
         (552, "Base imponible",                                    "ES.LEY.27.2014.art.10", "Base imponible", [], ""),
         (558, "Tipo de gravamen",                                  "ES.LEY.27.2014.art.29", "Cuota", [], ""),
         (562, "Cuota íntegra",                                     "ES.LEY.27.2014.art.30", "Cuota", [], ""),
         (565, "Bonificaciones",                                    "ES.LEY.27.2014.art.33", "Cuota", [], ""),
         (580, "Deducción I+D+i",                                   "ES.LEY.27.2014.art.35", "Deducciones", [], ""),
         (588, "Deducción creación empleo discapacidad",            "ES.LEY.27.2014.art.38", "Deducciones", [], ""),
         (599, "Cuota líquida positiva",                            "ES.LEY.27.2014.art.30", "Cuota", [], ""),
         (621, "Retenciones e ingresos a cuenta",                   "ES.LEY.27.2014.art.62", "Pagos cuenta", [], ""),
         (622, "Pagos fraccionados (modelo 202)",                   "ES.LEY.27.2014.art.40", "Pagos cuenta", [], ""),
         (623, "Líquido a ingresar o devolver",                     "ES.LEY.27.2014.art.30", "Resultado", [], ""),
     ]),
    ("202", 2024, "Pago fraccionado del Impuesto sobre Sociedades",
     "trimestral", False, "ES.OM.HFP.HAC.342.2024",
     [
         (1, "Base del pago fraccionado",                          "ES.LEY.27.2014.art.40", "Base", [], ""),
         (2, "Tipo aplicable (18% modalidad arts. 40.2 / variable 40.3)","ES.LEY.27.2014.art.40", "Cálculo", [], ""),
         (3, "Cuota del pago fraccionado",                          "ES.LEY.27.2014.art.40", "Cálculo", [], "1*2"),
         (4, "Pagos fraccionados previos del ejercicio",            "ES.LEY.27.2014.art.40", "Resultado", [], ""),
         (5, "A ingresar",                                          "ES.LEY.27.2014.art.40", "Resultado", [], "3-4"),
     ]),
    ("111", 2024, "Retenciones e ingresos a cuenta del trabajo y actividades profesionales",
     "trimestral", True, "ES.OM.HAP.HAC.2178.2014",
     [
         (1,  "Nº perceptores rendimientos del trabajo",            "ES.LEY.35.2006.art.99", "Trabajo", [], ""),
         (2,  "Base de retención del trabajo",                       "ES.LEY.35.2006.art.99", "Trabajo", ["640","641"], ""),
         (3,  "Retenciones e ingresos a cuenta del trabajo",         "ES.LEY.35.2006.art.99", "Trabajo", [], ""),
         (4,  "Nº perceptores rendimientos actividades profesionales","ES.LEY.35.2006.art.101","Profesionales", [], ""),
         (5,  "Base de retención profesional (15% / 7%)",            "ES.LEY.35.2006.art.101", "Profesionales", ["623"], ""),
         (6,  "Retenciones de profesionales",                        "ES.LEY.35.2006.art.101", "Profesionales", [], ""),
         (28, "Total ingresos a cuenta a ingresar",                  "ES.LEY.35.2006.art.99", "Resultado", [], "3+6"),
     ]),
    ("190", 2024, "Resumen anual de retenciones rendimientos del trabajo y actividades profesionales",
     "anual", True, "ES.OM.HFP.HAC.1626.2024",
     [
         (1, "Total perceptores",                                   "ES.LEY.35.2006.art.99",   "Resumen", [], ""),
         (2, "Total percepciones íntegras",                          "ES.LEY.35.2006.art.99",   "Resumen", [], ""),
         (3, "Total retenciones e ingresos a cuenta",                "ES.LEY.35.2006.art.99",   "Resumen", [], ""),
     ]),
    ("115", 2024, "Retenciones por arrendamientos de inmuebles urbanos",
     "trimestral", True, "ES.OM.HAP.HAC.2178.2014",
     [
         (1, "Nº arrendadores",                                     "ES.LEY.35.2006.art.100",  "Datos", [], ""),
         (2, "Base de retención (alquiler local de negocio)",        "ES.LEY.35.2006.art.100",  "Datos", ["621"], ""),
         (3, "Importe a ingresar (19%)",                             "ES.LEY.35.2006.art.100",  "Cuota", [], "0.19*2"),
     ]),
    ("180", 2024, "Resumen anual de retenciones por arrendamientos urbanos",
     "anual", True, "ES.OM.HFP.HAC.1626.2024",
     [
         (1, "Total arrendadores",                                  "ES.LEY.35.2006.art.100", "Resumen", [], ""),
         (2, "Total base de retención",                              "ES.LEY.35.2006.art.100", "Resumen", [], ""),
         (3, "Total retenciones",                                    "ES.LEY.35.2006.art.100", "Resumen", [], ""),
     ]),
    ("184", 2024, "Declaración informativa — entidades en régimen de atribución de rentas",
     "anual", True, "ES.OM.HFP.HAC.2789.2023",
     [
         (1, "Identificación de la entidad",                        "ES.LEY.35.2006.art.86", "Entidad", [], ""),
         (2, "Nº socios / comuneros / partícipes",                   "ES.LEY.35.2006.art.88", "Socios", [], ""),
         (3, "Rentas atribuidas a cada socio",                       "ES.LEY.35.2006.art.89", "Atribución", [], ""),
         (4, "Retenciones soportadas por la entidad",                "ES.LEY.35.2006.art.99", "Atribución", [], ""),
     ]),
    ("714", 2024, "Impuesto sobre el Patrimonio",
     "anual", True, "ES.OM.HFP.HAC.342.2024",
     [
         (1, "Bienes inmuebles urbanos y rústicos",                 "ES.LEY.19.1991.art.10", "Activo", [], ""),
         (4, "Acciones y participaciones en sociedades",             "ES.LEY.19.1991.art.15", "Activo", [], ""),
         (10, "Cuentas y depósitos bancarios",                       "ES.LEY.19.1991.art.12", "Activo", [], ""),
         (35, "Total valor de los bienes y derechos",                "ES.LEY.19.1991.art.9",  "Base", [], ""),
         (37, "Mínimo exento estatal (700.000€)",                    "ES.LEY.19.1991.art.28", "Base", [], ""),
         (38, "Base liquidable",                                     "ES.LEY.19.1991.art.30", "Liquidación", [], ""),
         (40, "Cuota íntegra",                                       "ES.LEY.19.1991.art.30", "Cuota", [], ""),
         (45, "Bonificaciones autonómicas",                          "ES.LEY.19.1991.art.31", "Cuota", [], ""),
         (50, "Cuota a ingresar",                                    "ES.LEY.19.1991.art.31", "Resultado", [], ""),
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
