"""Profile the live corpus to derive a data-driven taxonomy shape.

Five dimensions, each producing a section of the report:

  1. Parent-Norm × Article × Apartado distribution
     → tells us which laws have mass and what the natural splitter coverage is

  2. Law-author taxonomy (Título / Capítulo / Sección headings inside each Norm)
     → the categorisation the legislator already imposed; reuse it

  3. Topic-phrase density across body_md
     → which Spanish tax-meaningful phrases occur with critical mass

  4. Lever GROUNDED_IN landing points
     → guaranteed-relevant topic nodes (one per grounded lever)

  5. PGC + Form distribution
     → the chart of accounts is itself a leaf-set; modelos already a layer

The final report ends with a SUGGESTED LEAF SET — leaves that have either
≥N apartados of body OR are anchored by a lever OR a PGC account. That
is the taxonomy you would build, derived from what the data carries.

Output: stdout markdown, also written to docs/profile-<timestamp>.md.

Usage:
    python -m spain_tax.scripts.profile_corpus_for_taxonomy
    python -m spain_tax.scripts.profile_corpus_for_taxonomy --min-apartados 10
"""

from __future__ import annotations
import argparse
import asyncio
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path


# ── Topic-phrase lexicon ──────────────────────────────────────────────
# Curated Spanish tax-meaningful phrases. Each phrase is a candidate
# leaf-anchor; we tally occurrences across all apartado bodies and the
# top hitters become real leaves.
TOPIC_PHRASES: list[tuple[str, str]] = [
    # IRPF rendimientos
    ("rendimientos del trabajo",                       "IRPF / RT"),
    ("rendimientos del capital mobiliario",            "IRPF / RC mobiliario"),
    ("rendimientos del capital inmobiliario",          "IRPF / RC inmobiliario"),
    ("rendimientos de actividades económicas",         "IRPF / RAE"),
    ("estimación directa simplificada",                "IRPF / RAE estim directa simplif"),
    ("estimación objetiva",                            "IRPF / RAE módulos"),
    ("ganancias y pérdidas patrimoniales",             "IRPF / GP"),
    ("rentas exentas",                                 "IRPF / rentas exentas"),
    ("retribuciones en especie",                       "IRPF / RT especie"),
    ("dietas",                                         "IRPF / RT dietas + RAE manutención"),
    ("manutención",                                    "IRPF / RAE manutención"),
    ("amortización acelerada",                         "IRPF/IS / amortización acelerada"),
    ("libertad de amortización",                       "IRPF/IS / libertad amortización"),
    ("vehículos de turismo",                           "IRPF/IVA / vehículos uso mixto"),
    ("suministros de la vivienda",                     "IRPF / RAE suministros vivienda"),
    ("gastos de difícil justificación",                "IRPF / RAE 5% gastos difícil just."),
    ("criterio de cobros y pagos",                     "IRPF / RAE criterio caja"),
    ("aportaciones a planes de pensiones",             "IRPF / BL planes pensiones"),
    ("mínimo personal y familiar",                     "IRPF / BL mínimo personal"),
    ("base liquidable",                                "IRPF / BL"),
    ("base imponible",                                 "IS/IVA/IRPF / base imponible"),
    ("escala estatal",                                 "IRPF / cuota tarifa estatal"),
    ("escala autonómica",                              "IRPF / cuota tarifa autonómica"),
    ("deducción por maternidad",                       "IRPF / cuota deducción maternidad"),
    ("deducción por familia numerosa",                 "IRPF / cuota deducción familia"),
    ("régimen especial aplicable a los trabajadores",  "IRPF / Beckham impatriados"),
    ("desplazados a territorio español",               "IRPF / Beckham impatriados"),
    ("atribución de rentas",                           "IRPF / atribución rentas (CB,SC)"),
    ("transparencia fiscal internacional",             "IRPF/IS / TFI"),
    ("retenciones e ingresos a cuenta",                "IRPF/IS / retenciones"),
    ("pagos fraccionados",                             "IRPF/IS / pagos fraccionados"),

    # IVA
    ("hecho imponible",                                "IVA/IRPF/IS / hecho imponible"),
    ("entregas de bienes",                             "IVA / hecho imponible entregas"),
    ("prestaciones de servicios",                      "IVA / hecho imponible servicios"),
    ("adquisiciones intracomunitarias",                "IVA / intracomunitario"),
    ("inversión del sujeto pasivo",                    "IVA / ISP"),
    ("estarán exentas",                                "IVA / exenciones (general)"),
    ("arrendamientos de viviendas",                    "IVA / exención alquiler vivienda"),
    ("operaciones financieras",                        "IVA / exención financiera"),
    ("asistencia sanitaria",                           "IVA / exención sanitaria"),
    ("enseñanza",                                      "IVA / exención educativa"),
    ("regla de prorrata",                              "IVA / prorrata"),
    ("recargo de equivalencia",                        "IVA / recargo equivalencia"),
    ("régimen simplificado",                           "IVA / régimen simplificado"),
    ("régimen especial del criterio de caja",          "IVA / criterio caja"),
    ("régimen especial de agricultura",                "IVA / REAGP"),
    ("régimen especial de las agencias de viajes",     "IVA / agencias viajes"),
    ("Suministro Inmediato",                           "IVA / SII"),
    ("regularización de las deducciones",              "IVA / regularización inversión"),
    ("modificación de la base imponible",              "IVA / modif. base imponible"),
    ("créditos incobrables",                           "IVA / créditos incobrables"),
    ("21 por ciento",                                  "IVA / tipo general"),
    ("10 por ciento",                                  "IVA / tipo reducido"),
    ("4 por ciento",                                   "IVA / tipo superreducido"),

    # IS
    ("operaciones vinculadas",                         "IS / operaciones vinculadas"),
    ("limitación en la deducibilidad de gastos financieros", "IS / limitación gastos financieros"),
    ("empresas de reducida dimensión",                 "IS / ERD/PYMES"),
    ("consolidación fiscal",                           "IS / consolidación"),
    ("SOCIMI",                                         "IS / SOCIMI"),
    ("entidades sin fines lucrativos",                 "IS / ESFL"),
    ("régimen especial de fusiones",                   "IS / fusiones FEAC"),
    ("compensación de bases imponibles negativas",     "IS / BIN"),
    ("doble imposición",                               "IS / doble imposición"),
    ("deducción por actividades de I+D+i",             "IS / I+D+i"),
    ("deducción por creación de empleo",               "IS / creación empleo"),
    ("reserva de capitalización",                      "IS / reserva capitalización"),
    ("reserva de nivelación",                          "IS / reserva nivelación"),

    # LGT / procedimiento
    ("procedimiento de inspección",                    "LGT / inspección"),
    ("procedimiento sancionador",                      "LGT / sancionador"),
    ("recurso de reposición",                          "LGT / recurso reposición"),
    ("reclamación económico-administrativa",           "LGT / reclamación EA"),
    ("comprobación limitada",                          "LGT / comprobación limitada"),
    ("verificación de datos",                          "LGT / verificación datos"),
    ("período voluntario",                             "LGT / recaudación"),
    ("providencia de apremio",                         "LGT / apremio"),
    ("prescripción del derecho",                       "LGT / prescripción"),
    ("notificación electrónica",                       "LGT / notificación electrónica"),
    ("solicitud de rectificación",                     "LGT / rectificación autoliq"),

    # RETA
    ("régimen especial de los trabajadores",           "RETA / encuadramiento"),
    ("autónomos",                                      "RETA / general"),
    ("base de cotización",                             "RETA / cotización"),
    ("tarifa plana",                                   "RETA / tarifa plana"),
    ("incapacidad temporal",                           "RETA / IT"),
    ("cese de actividad",                              "RETA / cese actividad"),
    ("trabajador autónomo económicamente dependiente", "RETA / TRADE"),
    ("pluriactividad",                                 "RETA / pluriactividad"),

    # PGC / contabilidad
    ("inmovilizado material",                          "PGC / inmovilizado material"),
    ("inmovilizado intangible",                        "PGC / inmovilizado intangible"),
    ("existencias",                                    "PGC / existencias"),
    ("provisiones",                                    "PGC / provisiones"),
    ("cuentas anuales",                                "PGC / cuentas anuales"),
    ("subvenciones",                                   "PGC / subvenciones"),
    ("arrendamiento financiero",                       "PGC / leasing"),
    ("instrumentos financieros",                       "PGC / instrumentos financieros"),
    ("valor razonable",                                "PGC / valor razonable"),

    # Cross-cutting
    ("comerciantes minoristas",                        "IVA / recargo equivalencia + IRPF"),
    ("autónomo persona física",                        "IRPF/RETA / persona física"),
    ("Comunidad Autónoma",                             "IRPF / autonómico"),
    ("Ceuta y Melilla",                                "IRPF / Ceuta-Melilla"),
]


async def main_async(min_apartados: int, out_path: Path | None) -> int:
    from spain_tax.services.falkor import query_corpus

    started = datetime.utcnow()
    out_lines: list[str] = []

    def w(s: str = "") -> None:
        print(s)
        out_lines.append(s)

    w(f"# Spain-tax corpus profile  ({started.isoformat(timespec='seconds')})")
    w("")

    # ── 1. Parent-Norm × Article × Apartado ─────────────────────────
    w("## 1. Parent Norm distribution")
    w("")
    rows = await query_corpus("""
        MATCH (parent:Norm)
        WHERE parent.body_chars > 1000
          AND NOT parent.kind IN ['Articulo', 'Apartado']
        OPTIONAL MATCH (parent)-[:HAS_ARTICULO]->(art:Articulo)
        OPTIONAL MATCH (art)-[:HAS_APARTADO]->(apt:Apartado)
        RETURN parent.canonical_id AS cid, parent.kind AS kind,
               parent.body_chars AS bc,
               count(DISTINCT art) AS arts,
               count(DISTINCT apt) AS apartados
        ORDER BY apartados DESC
    """)
    w("| Parent | Kind | body_chars | Articles | Apartados |")
    w("|---|---|---:|---:|---:|")
    total_arts = total_apts = total_bc = 0
    for r in rows:
        cid = r["cid"]; kind = r.get("kind") or ""; bc = int(r.get("bc") or 0)
        arts = int(r.get("arts") or 0); apts = int(r.get("apartados") or 0)
        total_arts += arts; total_apts += apts; total_bc += bc
        w(f"| {cid} | {kind} | {bc:,} | {arts} | {apts} |")
    w(f"| **TOTAL** | | **{total_bc:,}** | **{total_arts}** | **{total_apts}** |")
    w("")

    # ── 2. Per-tax rollup (by parent_canonical_id prefix) ──────────────
    w("## 2. Per-Tax rollup")
    w("")
    tax_apt: dict[str, int] = defaultdict(int)
    tax_arts: dict[str, int] = defaultdict(int)
    for r in rows:
        cid = r["cid"]
        # First two segments after ES. tend to encode the tax
        parts = cid.split(".")
        prefix = parts[1] if len(parts) > 1 else cid
        tax_bucket = _tax_bucket_for_law(cid)
        tax_apt[tax_bucket] += int(r.get("apartados") or 0)
        tax_arts[tax_bucket] += int(r.get("arts") or 0)
    w("| Tax | Articles | Apartados |")
    w("|---|---:|---:|")
    for tax, n in sorted(tax_apt.items(), key=lambda kv: -kv[1]):
        w(f"| {tax} | {tax_arts[tax]} | {n} |")
    w("")

    # ── 3. Body-md keyword density across all apartados ───────────────
    w("## 3. Topic-phrase density across all apartado bodies")
    w(f"_(scoring lexicon: {len(TOPIC_PHRASES)} curated phrases; "
      f"counts = number of distinct apartados containing the phrase, case-insensitive)_")
    w("")

    body_rows = await query_corpus("""
        MATCH (n:Norm)
        WHERE n.kind IN ['Apartado','Articulo'] AND coalesce(n.body_chars,0) > 100
        RETURN n.canonical_id AS cid, n.body_md AS body, n.kind AS kind
    """)
    w(f"_(scanning {len(body_rows)} apartado/articulo bodies)_")
    w("")

    phrase_hits: Counter = Counter()
    phrase_norms: dict[str, list[str]] = defaultdict(list)
    for r in body_rows:
        body_lc = (r.get("body") or "").lower()
        if not body_lc:
            continue
        for phrase, _label in TOPIC_PHRASES:
            if phrase.lower() in body_lc:
                phrase_hits[phrase] += 1
                if len(phrase_norms[phrase]) < 5:
                    phrase_norms[phrase].append(r["cid"])

    w("| Phrase | Hits | Suggested topic | First few canonical_ids |")
    w("|---|---:|---|---|")
    for phrase, label in TOPIC_PHRASES:
        h = phrase_hits.get(phrase, 0)
        sample = ", ".join(phrase_norms.get(phrase, [])[:3])
        marker = "✓" if h >= min_apartados else " "
        w(f"| {marker} `{phrase}` | {h} | {label} | {sample} |")
    w("")
    w(f"_Phrases with ≥{min_apartados} hits qualify as taxonomy leaves._")
    w("")

    # ── 4. Lever GROUNDED_IN landing points ────────────────────────────
    w("## 4. Lever statutory anchors (GROUNDED_IN landing points)")
    w("")
    lev_rows = await query_corpus("""
        MATCH (l:Lever)-[r:GROUNDED_IN]->(n:Norm)
        RETURN l.canonical_id AS lever, r.role AS role,
               coalesce(r.ref_canonical_id, n.canonical_id) AS ref,
               n.canonical_id AS resolved,
               coalesce(r.resolution,'exact') AS resolution
        ORDER BY lever, ref
    """)
    w("| Lever | Anchor (yaml ref) | Resolved to | Resolution |")
    w("|---|---|---|---|")
    for r in lev_rows:
        w(f"| {r['lever']} | `{r['ref']}` | `{r['resolved']}` | {r['resolution']} |")
    w("")
    w("_Each unique anchor is a guaranteed taxonomy leaf — categorisation must surface these._")
    w("")

    # ── 5. PGC chart distribution + Form list ─────────────────────────
    w("## 5. PGC accounts by chart group (already a built-in taxonomy)")
    w("")
    pgc_rows = await query_corpus("""
        MATCH (a:PGCAccount)
        OPTIONAL MATCH (a)-[r:DEDUCTIBLE_UNDER]->(n:Norm)
        RETURN a.grupo AS grupo, count(DISTINCT a) AS accounts,
               count(r) AS edges_to_norm
        ORDER BY grupo
    """)
    w("| Grupo PGC | Accounts | DEDUCTIBLE_UNDER edges |")
    w("|---:|---:|---:|")
    for r in pgc_rows:
        w(f"| {int(r.get('grupo') or 0)} | {int(r.get('accounts') or 0)} | {int(r.get('edges_to_norm') or 0)} |")
    w("")

    form_rows = await query_corpus(
        "MATCH (f:Form) RETURN f.form_code AS code, f.title AS title ORDER BY code"
    )
    w(f"_:Form nodes ({len(form_rows)}): "
      f"{', '.join(r['code'] for r in form_rows)}_  "
      f"— forms are already a first-class layer; the taxonomy should NOT recreate them.")
    w("")

    # ── 6. SUGGESTED LEAVES — derived from data ────────────────────────
    w("## 6. SUGGESTED LEAF SET (derived from the profile)")
    w("")

    # Combine signals:
    #   - phrases above the min threshold
    #   - lever anchor refs (always include)
    suggested: dict[str, dict] = {}

    # 6a: phrase-derived leaves
    for phrase, label in TOPIC_PHRASES:
        h = phrase_hits.get(phrase, 0)
        if h >= min_apartados:
            suggested.setdefault(label, {
                "phrases": [], "lever_anchors": [], "apartado_count": 0,
            })
            suggested[label]["phrases"].append(phrase)
            suggested[label]["apartado_count"] += h

    # 6b: lever-anchored leaves (use the lever name as the topic label)
    lever_anchor_label: dict[str, str] = {}
    for r in lev_rows:
        lever = r["lever"]
        topic = _topic_for_lever(lever)
        suggested.setdefault(topic, {
            "phrases": [], "lever_anchors": [], "apartado_count": 0,
        })
        suggested[topic]["lever_anchors"].append(r["ref"])

    # 6c: structural leaves that any taxonomy must have (one per parent law,
    #     plus one per tax bucket)
    for r in rows:
        cid = r["cid"]
        bucket = _tax_bucket_for_law(cid)
        suggested.setdefault(bucket, {
            "phrases": [], "lever_anchors": [], "apartado_count": int(r.get("apartados") or 0),
        })

    w(f"### Final leaf set — {len(suggested)} topics  (≥{min_apartados}-apartado threshold + every lever anchor)")
    w("")
    w("| # | Topic | Apartado-hits | Lever anchors | Source phrases |")
    w("|---:|---|---:|---|---|")
    sorted_topics = sorted(
        suggested.items(),
        key=lambda kv: (-kv[1]["apartado_count"], kv[0]),
    )
    for i, (topic, meta) in enumerate(sorted_topics, 1):
        anchors = ", ".join(sorted(set(meta["lever_anchors"]))[:3]) or "—"
        phrases = ", ".join(f"`{p}`" for p in meta["phrases"][:3]) or "—"
        w(f"| {i} | {topic} | {meta['apartado_count']} | {anchors} | {phrases} |")
    w("")

    # Write to disk
    if out_path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text("\n".join(out_lines), encoding="utf-8")
        print(f"\n[saved] {out_path}")

    elapsed = (datetime.utcnow() - started).total_seconds()
    print(f"\n[{elapsed:.1f}s elapsed]")
    return 0


def _tax_bucket_for_law(canonical_id: str) -> str:
    """Map a parent norm canonical_id → a coarse tax bucket name."""
    LAW_TO_TAX = {
        "ES.LEY.35.2006":  "IRPF",
        "ES.RD.439.2007":  "IRPF",
        "ES.LEY.27.2014":  "IS",
        "ES.LEY.37.1992":  "IVA",
        "ES.RD.1624.1992": "IVA",
        "ES.LEY.29.1987":  "ISD",
        "ES.RDLEG.1.1993": "ITPAJD",
        "ES.LEY.38.1992":  "IIEE",
        "ES.LEY.19.1991":  "IP",
        "ES.RDLEG.5.2004": "IRNR",
        "ES.RDLEG.2.2004": "TRLRHL",
        "ES.RDLEG.8.2015": "RETA",
        "ES.LEY.20.2007":  "RETA",
        "ES.RD.504.2022":  "RETA",
        "ES.LEY.58.2003":  "LGT",
        "ES.RDLEG.1.2010": "LSC",
        "ES.RD.1514.2007": "PGC",
        "ES.RD.1515.2007": "PGC",
        "ES.RD.1065.2007": "LGT",
        "ES.RD.520.2005":  "LGT",
        "ES.RD.939.2005":  "LGT",
        "ES.RD.2063.2004": "LGT",
    }
    if canonical_id.startswith("ES.ICAC."):
        return "PGC"
    return LAW_TO_TAX.get(canonical_id, "OTHER")


def _topic_for_lever(lever_id: str) -> str:
    """Lever canonical_id → human-readable topic label."""
    parts = lever_id.split(".")
    if len(parts) >= 3:
        return f"{parts[1]} / {parts[2]}"
    return lever_id


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--min-apartados", type=int, default=15,
                   help="Min apartado hits for a phrase to qualify as a leaf "
                        "(default: %(default)d). Lever anchors qualify regardless.")
    p.add_argument("--out", default="docs/profile-corpus-2026-05-15.md",
                   help="Output markdown path (relative to repo root)")
    args = p.parse_args(argv)
    out_path = Path(args.out) if args.out else None
    return asyncio.run(main_async(args.min_apartados, out_path))


if __name__ == "__main__":
    sys.exit(main())
