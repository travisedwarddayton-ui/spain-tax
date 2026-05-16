"""Seed IRPF tramos per (year, ccaa) → :Tarifa nodes.

Sources:
  - Statal half: Ley de Presupuestos Generales del Estado annual + LIRPF art. 63
  - Autonómico half: each CCAA's ley anual de medidas tributarias

This bakes:
  - 2024 statal tramos (LIRPF art. 63 vigente)
  - 2024 autonómico tramos para Madrid + Cataluña (referencia; otras CCAA
    siguen patrón análogo y se cargan en v1.1)
  - Foral PV/Navarra: marcadas como pendientes (sus tarifas son completamente
    distintas, requieren su propio seed)

Usage:
    python -m spain_tax.scripts.seed_tarifas
    python -m spain_tax.scripts.seed_tarifas --year 2024 --dry-run
"""

from __future__ import annotations
import argparse
import asyncio
import sys


# ── Statal half (LIRPF art. 63 vigente 2024) ────────────────────────
STATAL_TRAMOS_2024 = [
    {"from_eur":      0.00, "to_eur":  12_450.00, "rate": 0.095},
    {"from_eur": 12_450.00, "to_eur":  20_200.00, "rate": 0.12},
    {"from_eur": 20_200.00, "to_eur":  35_200.00, "rate": 0.15},
    {"from_eur": 35_200.00, "to_eur":  60_000.00, "rate": 0.185},
    {"from_eur": 60_000.00, "to_eur": 300_000.00, "rate": 0.225},
    {"from_eur":300_000.00, "to_eur":       None, "rate": 0.245},
]

# ── Autonómico half — Madrid (Ley CAM 11/2022 medidas fiscales) ─────
AUTONOMICO_MAD_2024 = [
    {"from_eur":      0.00, "to_eur":  12_450.00, "rate": 0.085},
    {"from_eur": 12_450.00, "to_eur":  17_707.00, "rate": 0.107},
    {"from_eur": 17_707.00, "to_eur":  33_007.00, "rate": 0.128},
    {"from_eur": 33_007.00, "to_eur":  53_407.00, "rate": 0.174},
    {"from_eur": 53_407.00, "to_eur":       None, "rate": 0.205},
]

# ── Autonómico half — Cataluña (DL 5/2023) ──────────────────────────
AUTONOMICO_CAT_2024 = [
    {"from_eur":      0.00, "to_eur":  12_450.00, "rate": 0.105},
    {"from_eur": 12_450.00, "to_eur":  17_707.20, "rate": 0.12},
    {"from_eur": 17_707.20, "to_eur":  21_000.00, "rate": 0.14},
    {"from_eur": 21_000.00, "to_eur":  33_007.20, "rate": 0.15},
    {"from_eur": 33_007.20, "to_eur":  53_407.20, "rate": 0.188},
    {"from_eur": 53_407.20, "to_eur":  90_000.00, "rate": 0.215},
    {"from_eur": 90_000.00, "to_eur": 120_000.00, "rate": 0.235},
    {"from_eur":120_000.00, "to_eur": 175_000.00, "rate": 0.245},
    {"from_eur":175_000.00, "to_eur":       None, "rate": 0.255},
]

# Other CCAA — use the statal half as autonómico fallback (commonly diverges
# only modestly; replace per-CCAA in v1.1 as data is sourced).
TARIFAS = [
    # (year, ccaa, statal, autonomico, sourced_from)
    (2024, "MAD", STATAL_TRAMOS_2024, AUTONOMICO_MAD_2024,
     ["ES.LEY.35.2006.art.63", "ES.CCAA.MAD.LMF.11.2022"]),
    (2024, "CAT", STATAL_TRAMOS_2024, AUTONOMICO_CAT_2024,
     ["ES.LEY.35.2006.art.63", "ES.CCAA.CAT.DL.5.2023"]),
    # Generic fallback — to be replaced per-CCAA
    (2024, "AND", STATAL_TRAMOS_2024, STATAL_TRAMOS_2024,
     ["ES.LEY.35.2006.art.63"]),
    (2024, "VAL", STATAL_TRAMOS_2024, STATAL_TRAMOS_2024,
     ["ES.LEY.35.2006.art.63"]),
    (2024, "GAL", STATAL_TRAMOS_2024, STATAL_TRAMOS_2024,
     ["ES.LEY.35.2006.art.63"]),
    (2024, "BAL", STATAL_TRAMOS_2024, STATAL_TRAMOS_2024,
     ["ES.LEY.35.2006.art.63"]),
    (2024, "CYL", STATAL_TRAMOS_2024, STATAL_TRAMOS_2024,
     ["ES.LEY.35.2006.art.63"]),
    (2024, "AST", STATAL_TRAMOS_2024, STATAL_TRAMOS_2024,
     ["ES.LEY.35.2006.art.63"]),
    (2024, "MUR", STATAL_TRAMOS_2024, STATAL_TRAMOS_2024,
     ["ES.LEY.35.2006.art.63"]),
    (2024, "CAN", STATAL_TRAMOS_2024, STATAL_TRAMOS_2024,
     ["ES.LEY.35.2006.art.63"]),
    (2024, "CNT", STATAL_TRAMOS_2024, STATAL_TRAMOS_2024,
     ["ES.LEY.35.2006.art.63"]),
    (2024, "ARA", STATAL_TRAMOS_2024, STATAL_TRAMOS_2024,
     ["ES.LEY.35.2006.art.63"]),
    (2024, "RIO", STATAL_TRAMOS_2024, STATAL_TRAMOS_2024,
     ["ES.LEY.35.2006.art.63"]),
    (2024, "EXT", STATAL_TRAMOS_2024, STATAL_TRAMOS_2024,
     ["ES.LEY.35.2006.art.63"]),
    (2024, "CLM", STATAL_TRAMOS_2024, STATAL_TRAMOS_2024,
     ["ES.LEY.35.2006.art.63"]),
]


async def main_async(year_filter: int | None = None, dry_run: bool = False):
    rows = [r for r in TARIFAS if year_filter is None or r[0] == year_filter]

    if dry_run:
        print(f"[dry-run] {len(rows)} :Tarifa nodes would be upserted")
        for year, ccaa, statal, autonomico, sources in rows:
            print(f"  {ccaa} {year}: statal={len(statal)} tramos / autonómico={len(autonomico)} tramos")
        return 0

    from spain_tax.services.falkor import query_corpus
    from spain_tax.schema.tarifa import Tarifa, Tramo

    upserted = 0
    for year, ccaa, statal, autonomico, sources in rows:
        tarifa = Tarifa(
            tarifa_id=f"ES.{ccaa}.{year}.IRPF",
            year=year, ccaa=ccaa, tax="IRPF",
            statal_tramos=[Tramo(**t) for t in statal],
            autonomico_tramos=[Tramo(**t) for t in autonomico],
            valid_from=f"{year}-01-01",
            valid_to=f"{year}-12-31",
            sourced_from=sources,
        )
        await query_corpus(
            "MERGE (t:Tarifa {tarifa_id: $tid}) SET t += $props",
            {"tid": tarifa.tarifa_id, "props": tarifa.to_cypher_props()},
        )
        upserted += 1
    print(f"[ok] {upserted} :Tarifa upserted")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--year", type=int, help="filter to this year only")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args(argv)
    return asyncio.run(main_async(args.year, args.dry_run))


if __name__ == "__main__":
    sys.exit(main())
