"""Generate ``catalog/pdf_id_seeds.yaml`` — thousands of direct PDF URLs.

Three URL-pattern generators:

  1. BOICAC archive — every bulletin 1..145 × every consulta variant.
     URL pattern is `<base>/<YYYY>-<MM>/<filename>.pdf` where filenames
     follow ICAC's evolving conventions (BOICAC<N>_Consulta_<M>.pdf,
     Consulta_<M>_B<N>.pdf, Consulta_<M>_def.pdf, etc.). We generate all
     plausible combinations per bulletin year.

  2. AEAT Manuales prácticos archive — `manual_<impuesto>_<year>.pdf`
     for IRPF / IVA / IS / Patrimonio / IRNR / Sucesiones × last 12 years
     × known publication paths.

  3. AEAT Modelos instrucciones — every documented modelo (036, 037,
     100, 130, ..., 720) × the instrucciones PDF path × last 8 years.

Many will 404 — that's expected and cheap. The crawler dedupes via sha256
in the bucket so re-runs cost nothing.

Output: a single seed file the regular `run_pdf_crawler` consumes with
`--seeds-file` argument (added in this commit).

Usage:
    python -m spain_tax.scripts.generate_pdf_id_seeds
    python -m spain_tax.scripts.generate_pdf_id_seeds --out catalog/pdf_id_seeds.yaml
"""

from __future__ import annotations
import argparse
import sys
from pathlib import Path

import yaml


# Known BOICAC URL conventions, keyed by approximate publication month → variants
# Pattern: https://www.icac.gob.es/sites/default/files/YYYY-MM/<filename>.pdf
_BOICAC_VARIANTS = [
    "BOICAC{n}_Consulta {m}.pdf",
    "BOICAC{n}_Consulta {m}_0.pdf",
    "BOICAC{n}_Consulta_{m}.pdf",
    "Consulta {m}_B{n}.pdf",
    "Consulta {m}_boicac{n}.pdf",
    "Consulta {m} def.pdf",
    "Consulta {m} rv.pdf",
    "Consulta {m} BOICAC {n} def.pdf",
    "Consulta {m} BOICAC {n}.pdf",
    "Consulta_{m}_B{n}.pdf",
    "Consulta {m} ({n}).pdf",
]

# Months × years → all candidate /YYYY-MM/ paths for ICAC drupal uploads
# Tight ranges — only the recent years where the ICAC drupal CMS URL pattern
# applies, capped to keep the candidate space at ~3K not 3M.
_BOICAC_YEAR_RANGE = (2018, 2027)         # 9 years
_BOICAC_BULLETIN_RANGE = (110, 150)       # last ~40 bulletins (older have different host)
_BOICAC_CONSULTAS_PER_BULLETIN = 6        # real average ~4-5; 6 covers the tail
_BOICAC_MONTHS = [1, 4, 7, 10, 11]        # ICAC publishes ~quarterly


# AEAT Manuales — multiple base paths AEAT has used over the years
_AEAT_MANUAL_BASES = [
    "https://sede.agenciatributaria.gob.es/Sede/Ayuda/{year}/manuales/",
    "https://sede.agenciatributaria.gob.es/Sede/Ayuda/Manuales_Folletos/Manuales_practicos/{year}/",
    "https://www.agenciatributaria.es/static_files/AEAT/Contenidos_Comunes/La_Agencia_Tributaria/Le_Interesa_Conocer/Manuales_practicos/Manual_Renta_{year}/",
    "https://www.agenciatributaria.es/static_files/AEAT/Contenidos_Comunes/La_Agencia_Tributaria/Le_Interesa_Conocer/Manuales_practicos/Manual_IVA_{year}/",
]
_AEAT_MANUAL_FILES = [
    "manual_irpf_{year}.pdf", "manual_renta_{year}.pdf",
    "manual_iva_{year}.pdf", "manual_iva.pdf",
    "manual_is_{year}.pdf", "manual_sociedades_{year}.pdf",
    "manual_patrimonio_{year}.pdf",
    "manual_no_residentes_{year}.pdf", "manual_irnr_{year}.pdf",
    "manual_sucesiones_{year}.pdf",
    "manual_renta.pdf", "manual_iva_practico.pdf",
    "manual_practico_renta_{year}.pdf",
    "manual_practico_iva_{year}.pdf",
    "manual_practico_sociedades_{year}.pdf",
    "renta_{year}.pdf", "iva_{year}.pdf",
]
_AEAT_MANUAL_YEARS = list(range(2014, 2027))


# AEAT Modelos — instrucciones PDFs
_AEAT_MODELO_NUMBERS = [
    "030", "036", "037", "038", "100", "102", "111", "115", "117",
    "121", "122", "123", "124", "126", "128", "130", "131", "136",
    "140", "143", "145", "146", "147",
    "180", "182", "184", "187", "188", "189", "190", "193", "194", "195", "196", "198",
    "200", "202", "206", "210", "211", "212", "213", "216", "220",
    "230", "231", "232", "233", "234", "235", "236",
    "270", "280", "282", "289", "290", "291", "294", "295", "296",
    "303", "308", "309", "310", "318", "322", "341", "347", "349",
    "353", "360", "361", "362", "363", "364", "365", "367", "368", "369",
    "390", "560", "561", "562", "563", "564",
    "576", "583", "584", "585", "586", "587", "588",
    "601", "602", "603", "604", "605", "650", "651",
    "714", "720", "721",
    "840",
]
_AEAT_MODELO_BASES = [
    "https://sede.agenciatributaria.gob.es/Sede/iva/iva_destacado/modelo_{m}/",
    "https://www.agenciatributaria.es/AEAT.internet/Inicio/_Segmentos_/Empresas_y_profesionales/Empresarios_individuales_y_profesionales/Modelos_y_formularios/Modelo_{m}/",
    "https://sede.agenciatributaria.gob.es/Sede/Ayuda/Modelos_y_formularios/Modelo_{m}/",
    "https://sede.agenciatributaria.gob.es/Sede/iae/iae_destacado/modelo_{m}/",
]
_AEAT_MODELO_FILES = [
    "instrucciones.pdf",
    "instrucciones_{year}.pdf",
    "modelo_{m}_instrucciones.pdf",
    "modelo_{m}_instrucciones_{year}.pdf",
    "modelo_{m}.pdf",
]
_AEAT_MODELO_YEARS = list(range(2018, 2027))


# AEAT Folletos / Memorias annual
_AEAT_MEMORIA_URLS = [
    "https://www.agenciatributaria.es/static_files/AEAT/Contenidos_Comunes/La_Agencia_Tributaria/Memorias_y_estadisticas_tributarias/Memorias/Memoria_AEAT_{year}/Memoria_AEAT_{year}.pdf",
    "https://sede.agenciatributaria.gob.es/Sede/Ayuda/Memorias/memoria_aeat_{year}.pdf",
]


def _gen_boicac_urls() -> list[str]:
    """Generate BOICAC consulta candidate URLs across all year-month buckets."""
    out: list[str] = []
    base = "https://www.icac.gob.es/sites/default/files/{year}-{month:02d}/"
    for year in range(*_BOICAC_YEAR_RANGE):
        for month in _BOICAC_MONTHS:
            for bulletin in range(*_BOICAC_BULLETIN_RANGE):
                for consulta in range(1, _BOICAC_CONSULTAS_PER_BULLETIN + 1):
                    for tmpl in _BOICAC_VARIANTS:
                        fname = tmpl.format(n=bulletin, m=consulta)
                        # URL-encode spaces
                        fname = fname.replace(" ", "%20")
                        out.append(f"{base.format(year=year, month=month)}{fname}")
    return out


def _gen_aeat_manual_urls() -> list[str]:
    """AEAT Manuales prácticos across years + paths."""
    out: list[str] = []
    for base_tmpl in _AEAT_MANUAL_BASES:
        for year in _AEAT_MANUAL_YEARS:
            for fname_tmpl in _AEAT_MANUAL_FILES:
                fname = fname_tmpl.format(year=year)
                base = base_tmpl.format(year=year)
                out.append(f"{base}{fname}")
    return out


def _gen_aeat_modelo_urls() -> list[str]:
    """AEAT modelos × instrucciones PDFs × years."""
    out: list[str] = []
    for base_tmpl in _AEAT_MODELO_BASES:
        for m in _AEAT_MODELO_NUMBERS:
            for fname_tmpl in _AEAT_MODELO_FILES:
                base = base_tmpl.format(m=m)
                if "{year}" in fname_tmpl:
                    for year in _AEAT_MODELO_YEARS:
                        fname = fname_tmpl.format(m=m, year=year)
                        out.append(f"{base}{fname}")
                else:
                    fname = fname_tmpl.format(m=m)
                    out.append(f"{base}{fname}")
    return out


def _gen_aeat_memoria_urls() -> list[str]:
    out: list[str] = []
    for tmpl in _AEAT_MEMORIA_URLS:
        for year in range(2010, 2026):
            out.append(tmpl.format(year=year))
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", default="src/spain_tax/catalog/pdf_id_seeds.yaml")
    args = p.parse_args(argv)

    boicac = _gen_boicac_urls()
    manuales = _gen_aeat_manual_urls()
    modelos = _gen_aeat_modelo_urls()
    memorias = _gen_aeat_memoria_urls()
    total = len(boicac) + len(manuales) + len(modelos) + len(memorias)

    print(f"BOICAC variants:   {len(boicac):>7,d}")
    print(f"AEAT Manuales:     {len(manuales):>7,d}")
    print(f"AEAT Modelos:      {len(modelos):>7,d}")
    print(f"AEAT Memorias:     {len(memorias):>7,d}")
    print(f"TOTAL candidates:  {total:>7,d}")

    out = {
        "domain_whitelist": [
            "www.icac.gob.es",
            "sede.agenciatributaria.gob.es",
            "www.agenciatributaria.es",
            "www.agenciatributaria.gob.es",
        ],
        "tiers": [
            {
                "tier": 0,
                "label": "ID-iteration: BOICAC archive variants",
                "expected_pdfs": 800,
                "seeds": [{"url": u, "max_depth": 0} for u in boicac],
            },
            {
                "tier": 0,
                "label": "ID-iteration: AEAT Manuales prácticos",
                "expected_pdfs": 80,
                "seeds": [{"url": u, "max_depth": 0} for u in manuales],
            },
            {
                "tier": 0,
                "label": "ID-iteration: AEAT Modelos instrucciones",
                "expected_pdfs": 200,
                "seeds": [{"url": u, "max_depth": 0} for u in modelos],
            },
            {
                "tier": 0,
                "label": "ID-iteration: AEAT Memorias anuales",
                "expected_pdfs": 15,
                "seeds": [{"url": u, "max_depth": 0} for u in memorias],
            },
        ],
    }

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(yaml.safe_dump(out, sort_keys=False, allow_unicode=True), encoding="utf-8")
    print(f"\nwrote {out_path}  ({out_path.stat().st_size/1_000_000:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
