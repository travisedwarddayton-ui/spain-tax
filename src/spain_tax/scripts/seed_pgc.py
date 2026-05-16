"""Seed PGC chart of accounts → :PGCAccount nodes.

Sources: RD 1514/2007 (PGC) + RD 1515/2007 (PGC PYMES).

This bakes a curated subset of the most frequently-used accounts for
autónomos + small SLUs (groups 6 gastos, 7 ingresos, 2 inmovilizado,
4 acreedores/deudores, 5 financieros). Full chart loadable on demand.

Usage:
    python -m spain_tax.scripts.seed_pgc            # apply
    python -m spain_tax.scripts.seed_pgc --dry-run  # show
"""

from __future__ import annotations
import argparse
import asyncio
import sys


# Curated subset — accounts most relevant for autónomo + small SLU.
# Format: (code, title, grupo, subgrupo, parent_code, typical_irpf_treatment)
PGC_ACCOUNTS = [
    # Group 2 — Inmovilizado
    ("210", "Terrenos y bienes naturales", 2, 21, None, "no_amortizable"),
    ("211", "Construcciones", 2, 21, None, "amortizable_3_pct_lineal"),
    ("213", "Maquinaria", 2, 21, None, "amortizable_12_pct_lineal"),
    ("215", "Otras instalaciones", 2, 21, None, "amortizable_10_pct_lineal"),
    ("216", "Mobiliario", 2, 21, None, "amortizable_10_pct_lineal"),
    ("217", "Equipos para procesos de información", 2, 21, None, "amortizable_25_pct_lineal"),
    ("218", "Elementos de transporte", 2, 21, None, "amortizable_16_pct_lineal"),
    ("219", "Otro inmovilizado material", 2, 21, None, "amortizable_10_pct_lineal"),
    ("206", "Aplicaciones informáticas", 2, 20, None, "amortizable_33_pct_lineal"),

    # Group 4 — Acreedores y deudores comerciales
    ("400", "Proveedores", 4, 40, None, "no_aplica"),
    ("410", "Acreedores por prestaciones de servicios", 4, 41, None, "no_aplica"),
    ("430", "Clientes", 4, 43, None, "no_aplica"),
    ("440", "Deudores", 4, 44, None, "no_aplica"),
    ("470", "Hacienda Pública, deudora por diversos conceptos", 4, 47, None, "no_aplica"),
    ("475", "Hacienda Pública, acreedora por conceptos fiscales", 4, 47, None, "no_aplica"),
    ("476", "Organismos de la Seguridad Social, acreedores", 4, 47, None, "no_aplica"),
    ("477", "Hacienda Pública, IVA repercutido", 4, 47, None, "iva_repercutido"),
    ("472", "Hacienda Pública, IVA soportado", 4, 47, None, "iva_soportado"),

    # Group 6 — Compras y gastos
    ("600", "Compras de mercaderías", 6, 60, None, "deducible_consumos"),
    ("621", "Arrendamientos y cánones", 6, 62, None, "deducible_irpf_art29"),
    ("622", "Reparaciones y conservación", 6, 62, None, "deducible_irpf_art29"),
    ("623", "Servicios de profesionales independientes", 6, 62, None, "deducible_irpf_art29"),
    ("624", "Transportes", 6, 62, None, "deducible_irpf_art29"),
    ("625", "Primas de seguros", 6, 62, None, "deducible_irpf_art29"),
    ("626", "Servicios bancarios y similares", 6, 62, None, "deducible_irpf_art29"),
    ("627", "Publicidad, propaganda y relaciones públicas", 6, 62, None, "deducible_irpf_art29"),
    ("628", "Suministros", 6, 62, None, "deducible_irpf_art29_pct_afect_30"),
    ("629", "Otros servicios", 6, 62, None, "deducible_irpf_art29"),
    ("630", "Tributos", 6, 63, None, "deducible_excepto_IRPF_IS"),
    ("640", "Sueldos y salarios", 6, 64, None, "deducible_irpf_art29"),
    ("642", "Seguridad social a cargo de la empresa", 6, 64, None, "deducible_irpf_art29"),
    ("649", "Otros gastos sociales", 6, 64, None, "deducible_irpf_art29"),
    ("662", "Intereses de deudas", 6, 66, None, "deducible_irpf_art29"),
    ("681", "Amortización del inmovilizado material", 6, 68, None, "deducible_amortizacion"),
    ("680", "Amortización del inmovilizado intangible", 6, 68, None, "deducible_amortizacion"),

    # Group 7 — Ventas e ingresos
    ("700", "Ventas de mercaderías", 7, 70, None, "ingreso_actividad"),
    ("705", "Prestaciones de servicios", 7, 70, None, "ingreso_actividad"),
    ("759", "Ingresos por servicios diversos", 7, 75, None, "ingreso_actividad"),
    ("778", "Ingresos excepcionales", 7, 77, None, "ingreso_excepcional"),
]

# IRPF article binding: which :Norm:Apartado governs the deductibility of
# each PGC account class. These canonical_ids will create [:DEDUCTIBLE_UNDER]
# edges from :PGCAccount → :Norm. Those :Norm need to be indexed first
# (BOE adapter populates them); if absent, edges are skipped + logged.
DEDUCTIBLE_UNDER = {
    "deducible_irpf_art29":              "ES.LEY.35.2006.art.29",
    "deducible_irpf_art29_pct_afect_30": "ES.LEY.35.2006.art.30.5.b",
    "deducible_amortizacion":            "ES.LEY.35.2006.art.30",   # remite a LIS art. 12
    "deducible_consumos":                "ES.LEY.35.2006.art.28",
    "deducible_excepto_IRPF_IS":         "ES.LEY.35.2006.art.30.2",
    "iva_soportado":                     "ES.LEY.37.1992.art.92",
    "iva_repercutido":                   "ES.LEY.37.1992.art.78",
    "ingreso_actividad":                 "ES.LEY.35.2006.art.27",
    "ingreso_excepcional":               "ES.LEY.35.2006.art.27",
    "amortizable_3_pct_lineal":          "ES.LEY.27.2014.art.12",
    "amortizable_10_pct_lineal":         "ES.LEY.27.2014.art.12",
    "amortizable_12_pct_lineal":         "ES.LEY.27.2014.art.12",
    "amortizable_16_pct_lineal":         "ES.LEY.27.2014.art.12",
    "amortizable_25_pct_lineal":         "ES.LEY.27.2014.art.12",
    "amortizable_33_pct_lineal":         "ES.LEY.27.2014.art.12",
    "no_amortizable":                    "ES.LEY.27.2014.art.12",
    "no_aplica":                         None,
}


async def main_async(dry_run: bool = False, pgc_version: str = "PGC_2007"):
    if dry_run:
        print(f"[dry-run] {len(PGC_ACCOUNTS)} :PGCAccount nodes would be upserted ({pgc_version})")
        for code, title, grupo, subgrupo, _parent, ttreat in PGC_ACCOUNTS:
            d = DEDUCTIBLE_UNDER.get(ttreat)
            print(f"  {code} {title:50s} → {ttreat:35s} → {d or '(no edge)'}")
        return 0

    from spain_tax.services.falkor import query_corpus
    from spain_tax.schema.pgc_account import PGCAccount

    upserted = 0
    edges_created = 0
    edges_skipped = 0
    edges_fallback = 0

    async def _resolve_norm(cid: str) -> tuple[str | None, bool]:
        """Exact match → walk parent path. Same fallback strategy as seed_levers."""
        rows = await query_corpus(
            "MATCH (n:Norm {canonical_id: $cid}) RETURN n.canonical_id LIMIT 1",
            {"cid": cid},
        )
        if rows:
            return cid, False
        parts = cid.split(".")
        while len(parts) > 3:
            parts.pop()
            cand = ".".join(parts)
            rows = await query_corpus(
                "MATCH (n:Norm {canonical_id: $cid}) RETURN n.canonical_id LIMIT 1",
                {"cid": cand},
            )
            if rows:
                return cand, True
        return None, False

    for code, title, grupo, subgrupo, parent, ttreat in PGC_ACCOUNTS:
        acc = PGCAccount(
            code=code, title=title, pgc_version=pgc_version,
            grupo=grupo, subgrupo=subgrupo, parent_code=parent,
            typical_irpf_treatment=ttreat,
        )
        await query_corpus(
            "MERGE (a:PGCAccount {code: $code, pgc_version: $v}) SET a += $props",
            {"code": code, "v": pgc_version, "props": acc.to_cypher_props()},
        )
        upserted += 1

        # Edge to :Norm — exact match or parent fallback
        target = DEDUCTIBLE_UNDER.get(ttreat)
        if target:
            resolved, was_fallback = await _resolve_norm(target)
            if resolved:
                await query_corpus(
                    """MATCH (a:PGCAccount {code: $code, pgc_version: $v})
                       MATCH (n:Norm {canonical_id: $cid})
                       MERGE (a)-[r:DEDUCTIBLE_UNDER]->(n)
                       SET r.ref_canonical_id = $ref,
                           r.resolution = $res""",
                    {"code": code, "v": pgc_version, "cid": resolved,
                     "ref": target,
                     "res": "parent_norm_fallback" if was_fallback else "exact"},
                )
                edges_created += 1
                if was_fallback:
                    edges_fallback += 1
            else:
                edges_skipped += 1

    print(f"[ok] {upserted} :PGCAccount upserted, {edges_created} edges "
          f"({edges_fallback} via parent-norm fallback), "
          f"{edges_skipped} skipped (target Norm not yet indexed)")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--pgc-version", default="PGC_2007", choices=["PGC_2007", "PGC_PYMES_2007"])
    args = p.parse_args(argv)
    return asyncio.run(main_async(args.dry_run, args.pgc_version))


if __name__ == "__main__":
    sys.exit(main())
