# Complete source list — Spanish autónomo tax + accounting knowledge base

**Generated:** 2026-05-16
**Scope:** every primary source a defensible autónomo advisory service must crawl.
**Method:** reconciles the existing `catalog/actors.yaml` (38 actors, 19 channels)
with the actual coverage gap audit run on the live FalkorDB corpus.

For each source: official name · who publishes · URL · what node kind
it produces · current count in :Norm · volume estimate · acquisition
difficulty · autónomo priority (0–10) · why it matters.

Difficulty legend:
- **EASY** — HTML/PDF over plain HTTP, robots.txt friendly, no JS
- **MED** — Robots throttling or simple JS, public but rate-limited
- **HARD** — Headless Chromium / Playwright, anti-bot, login walls
- **MAN** — Manual download / commercial data feed

Priority legend (autónomo régimen común state context):
- **10** — Existential. Without it, the advisor is malpractice-grade incomplete.
- **8** — High. Common case-law / practical Q&A the asesor uses daily.
- **6** — Useful. Edge-case or cross-reference value.
- **4** — Reference. Rarely cited but should exist for completeness.
- **2** — Edge / sector-specific.

---

## Tier 1 — Primary state law (BOE-published, foundational)

Already largely loaded (11,049 `:Norm` from this tier with `actor_organism=null`
— ingest didn't populate the column).

| Source | Publisher | URL pattern | Node kind | In KB | Volume | Diff | Pri |
|---|---|---|---|---:|---|---|---:|
| **BOE — Leyes Orgánicas + Ordinarias** | Cortes Generales | `boe.es/buscar/act.php?id=BOE-A-YYYY-N` | `:Norm:Ley` | ~70 | low (~200 active fiscal/contable) | EASY | 10 |
| **BOE — Reales Decretos-Leyes (RDL)** | Gobierno | same | `:Norm:RDL` | ~5 | low | EASY | 10 |
| **BOE — Reales Decretos reglamentarios (RD)** | Gobierno | same | `:Norm:RD` | ~150 | med (~500 active) | EASY | 10 |
| **BOE — Reales Decretos Legislativos** | Gobierno | same | `:Norm:RDLeg` | 5 | low | EASY | 10 |
| **BOE — Órdenes ministeriales HFP** (modelos) | Ministerio Hacienda | same | `:Norm:OM` | ~100 | high (1 per modelo per year × 30 modelos × 10 years) | EASY | 10 |
| **Constitución Española** | Cortes | `boe.es/diario_boe/txt.php?id=BOE-A-1978-31229` | `:Norm:Constitución` | 0 | 1 doc | EASY | 6 |

**Sub-total:** ~330 active state norms expected, ~225 loaded, **~100 OMs missing** (every annual modelo update).

---

## Tier 2 — Doctrina vinculante (AEAT / Hacienda interpretation)

**THIS IS WHERE THE BIGGEST GAP IS.** Almost nothing loaded here.

| Source | Publisher | URL pattern | Node kind | In KB | Volume | Diff | Pri |
|---|---|---|---|---:|---|---|---:|
| **DGT — Consultas vinculantes** ⚠️ critical | Dirección General de Tributos | `petete.tributos.hacienda.gob.es/consultas` | `:Norm:Consulta` | **0** | ~150 000 (~10–15 K/year, last 10 yrs) | HARD (Playwright) | 10 |
| **DGT — Consultas no vinculantes** | DGT | same | `:Norm:Consulta` | 0 | ~30 000 | HARD | 6 |
| **AEAT — Manuales prácticos (Renta / IVA / Sociedades / Patrimonio / IRNR)** | AEAT | `sede.agenciatributaria.gob.es/Sede/Ayuda/.../manual_X_YYYY.pdf` | `:PdfDoc` ✅ | 689 PdfDoc | ~80 PDFs (covers 2014–2025) | EASY | 10 |
| **AEAT — Folletos (IRPF e IVA para personas físicas, etc.)** | AEAT | same | `:PdfDoc` | partial | ~30 | EASY | 8 |
| **AEAT INFORMA — Q&A database** ⚠️ critical | AEAT | `sede.agenciatributaria.gob.es/Sede/INFORMA/.../buscador.html` | `:Norm:InformaQA` | **0** | ~50 000 Q&A entries | HARD (Playwright + faceted search) | 10 |
| **AEAT — Plan Anual de Control Tributario** | AEAT | `boe.es` annual resolución | `:Norm:Plan` | 0 | 1/year | EASY | 7 |
| **AEAT — Calendario del Contribuyente** | AEAT | `sede.agenciatributaria.gob.es/.../calendario_YYYY.pdf` | `:PdfDoc` | 0 | 1/year | EASY | 8 |
| **AEAT — Criterios técnicos (notas internas filtradas)** | AEAT | various | `:Norm:CriterioTecnico` | 0 | ~50 | MED | 5 |
| **AEAT — Modelo instrucciones (per modelo per year)** | AEAT | `sede.agenciatributaria.gob.es/.../modelo_X/instrucciones.pdf` | `:PdfDoc` | partial | ~300 (30 modelos × 10 years) | EASY | 9 |
| **DGSJFP — resoluciones (ex-DGRN)** | Min. Justicia | `mjusticia.gob.es/.../resoluciones` | `:Norm:Resolucion` | 0 | ~500/year | MED | 4 |

**Sub-total expected:** ~210 K nodes (DGT alone = 150 K). **Currently in KB: 689 PDFs + 0 structured.**

---

## Tier 3 — Doctrina administrativa (administrative tribunals)

Tax tribunals — between AEAT and the judicial branch. Their resolutions
are heavily cited as defense.

| Source | Publisher | URL pattern | Node kind | In KB | Volume | Diff | Pri |
|---|---|---|---|---:|---|---|---:|
| **TEAC — resoluciones (incl. unificación de criterio)** | Trib. Económico-Admin. Central | `serviciostelematicosext.hacienda.gob.es/TEAC/DYCTEA` | `:Norm:Resolucion` | **0** | ~80 000 (last 20 yrs) | HARD (Playwright) | 9 |
| **TEAR — resoluciones regionales (17 + Ceuta/Melilla)** | TEAR per CCAA | same TEAC portal | `:Norm:Resolucion` | 0 | ~200 000 | HARD | 7 |
| **TEAL — resoluciones locales** | TEAL | rare (concentrated in TEAC/TEAR) | — | 0 | — | — | 2 |

**Sub-total expected:** ~280 K. **Currently: 0.**

---

## Tier 4 — Judicial (Tribunal Supremo + AN + TSJ + TC)

Spanish tax case law. TSJs are where most fiscal litigation actually
resolves; TS only takes "interés casacional" cases.

| Source | Publisher | URL pattern | Node kind | In KB | Volume | Diff | Pri |
|---|---|---|---|---:|---|---|---:|
| **TS Sala 3ª (Contencioso-Administrativo) — sentencias tributarias** | CENDOJ | `poderjudicial.es/search/...` | `:Norm:Sentencia` | **0** | ~5 000 tax-relevant | HARD (Captcha + Playwright) | 8 |
| **Audiencia Nacional Sala 3ª** | CENDOJ | same | `:Norm:Sentencia` | 0 | ~10 000 | HARD | 6 |
| **TSJ (17 + 2) Salas Cont-Adm tributarias** | CENDOJ | same | `:Norm:Sentencia` | 0 | ~80 000 | HARD | 7 |
| **Tribunal Constitucional — sentencias tributarias** | TC | `tribunalconstitucional.es/.../sentencias` | `:Norm:Sentencia` | **0** | ~200 (highly cited) | MED | 7 |

**Sub-total expected:** ~95 K. **Currently: 0.**

---

## Tier 5 — Accounting (ICAC + PGC ecosystem)

Separate from tax but tied: Hacienda enforces PGC compliance via IS.

| Source | Publisher | URL pattern | Node kind | In KB | Volume | Diff | Pri |
|---|---|---|---|---:|---|---|---:|
| **ICAC — Consultas BOICAC** ✅ partial | Instituto Contabilidad y Auditoría | `icac.gob.es/sites/.../BOICAC_N` | `:Norm:Consulta` | **30** ✓ | ~1 800 (BOICAC 1–145) | EASY (PDF) | 8 |
| **ICAC — Resoluciones (interpretación PGC)** | ICAC | `icac.gob.es/normativa/resoluciones-icac` | `:Norm:Resolucion` | 0 | ~50 | EASY | 7 |
| **ICAC — Normas Técnicas Auditoría** | ICAC | `icac.gob.es/normativa/auditoria` | `:Norm:Norma` | 0 | ~40 | EASY | 3 |
| **PGC — Plan General de Contabilidad (RD 1514/2007)** | Gobierno | BOE | `:Norm:Plan` | partial | 1 doc + amendments | EASY | 10 |
| **PGC PYME (RD 1515/2007)** | Gobierno | BOE | `:Norm:Plan` | partial | 1 doc + amendments | EASY | 10 |
| **AECA — pronunciamientos contables** | Asoc. Esp. Contabilidad | `aeca.es/normativa-y-otras-publicaciones` | `:Norm:Pronunciamiento` | 0 | ~60 | MED (members) | 4 |
| **AECA — documentos serie principios contables** | AECA | same | `:Norm:Documento` | 0 | ~40 | MED | 3 |

**Sub-total expected:** ~2 000. **Currently: 30.**

---

## Tier 6 — Seguridad Social (RETA + ITSS + mutualidades)

Cotización autónomo is enforced separately from AEAT. The two interlock
via IRPF (cotización deducible) and via "falso autónomo" inspections.

| Source | Publisher | URL pattern | Node kind | In KB | Volume | Diff | Pri |
|---|---|---|---|---:|---|---|---:|
| **TGSS — circulares + boletines** | Tes. Gen. Seg. Social | `seg-social.es/wps/portal/.../boletinNoticiasRed` | `:Norm:Circular` | **0** | ~500/year | MED | 9 |
| **INSS — criterios de gestión** | Inst. Nac. Seg. Social | `seg-social.es/wps/portal/inss/.../criteriosGestion` | `:Norm:Criterio` | 0 | ~100 | MED | 6 |
| **ITSS — criterios técnicos (falso autónomo)** | Insp. Trabajo y Seg. Social | `mites.gob.es/itss/web/Atencion_al_Ciudadano/CRITERIOS_TECNICOS` | `:Norm:CriterioTecnico` | 0 | ~80 | MED | 10 |
| **SEPE — prestación cese de actividad autónomo** | Servicio Público Empleo | `sepe.es/HomeSepe/.../cese-actividad-autonomos` | `:Norm:Regulacion` | 0 | ~20 | MED | 8 |
| **Mutualidad Abogacía** | MA | `mutualidadabogacia.com` | `:Norm:Reglamento` | 0 | ~30 | HARD (login) | 4 |
| **HNA — Mutualidad Arquitectos/Aparejadores** | HNA | `hna.es` | `:Norm:Reglamento` | 0 | ~30 | HARD (login) | 4 |

**Sub-total expected:** ~800. **Currently: 0.**

---

## Tier 7 — CCAA régimen común (15 + Ceuta + Melilla)

Each CCAA has its own IRPF deductions, ISD coefficients, ITP rates,
deducciones autonómicas para vivienda / familia / etc.

Currently catalog only declares MAD + CAT — the other 15 are missing.

| CCAA | Boletín | Publisher | URL | Node kind | In KB | Volume | Diff | Pri |
|---|---|---|---|---|---:|---|---|---:|
| **AND** Andalucía | BOJA | Junta Andalucía | `juntadeandalucia.es/boja` | `:Norm:LeyCCAA` | 0 | ~80 fiscal | EASY | 8 |
| **ARA** Aragón | BOA | Gobierno Aragón | `boa.aragon.es` | same | 0 | ~50 | EASY | 7 |
| **AST** Asturias | BOPA | Gob. Asturias | `bopa.asturias.es` | same | 0 | ~40 | EASY | 7 |
| **BAL** Baleares | BOIB | Gob. Balear | `caib.es/eboibfront` | same | 0 | ~50 | EASY | 7 |
| **CAN** Canarias | BOC | Gob. Canarias | `gobiernodecanarias.org/boc` | same | 0 | ~80 (IGIC ≠ IVA) | EASY | 9 |
| **CNT** Cantabria | BOC | Gob. Cantabria | `boc.cantabria.es` | same | 0 | ~30 | EASY | 6 |
| **CYL** Castilla y León | BOCYL | JCyL | `bocyl.jcyl.es` | same | 0 | ~50 | EASY | 7 |
| **CLM** Castilla-La Mancha | DOCM | JCCM | `docm.castillalamancha.es` | same | 0 | ~40 | EASY | 7 |
| **CAT** Cataluña ✓ catalog | DOGC | Generalitat | `dogc.gencat.cat` | same | 0 | ~80 | EASY | 9 |
| **VAL** C. Valenciana | DOGV | Generalitat Val. | `dogv.gva.es` | same | 0 | ~70 | EASY | 8 |
| **EXT** Extremadura | DOE | Junta Ext. | `doe.juntaex.es` | same | 0 | ~30 | EASY | 6 |
| **GAL** Galicia | DOG | Xunta | `xunta.gal/dog` | same | 0 | ~50 | EASY | 7 |
| **LRJ** La Rioja | BOR | Gob. Rioja | `web.larioja.org/bor` | same | 0 | ~25 | EASY | 6 |
| **MAD** Madrid ✓ catalog | BOCM | Com. Madrid | `bocm.es` | same | 0 | ~70 | EASY | 9 |
| **MUR** Murcia | BORM | CARM | `borm.es` | same | 0 | ~35 | EASY | 6 |
| **CEU** Ceuta | BOCCE | Ciudad Ceuta | `ceuta.es/ceuta/bocce` | same | 0 | ~10 | EASY | 3 |
| **MEL** Melilla | BOME | Ciudad Melilla | `melilla.es/bome` | same | 0 | ~10 | EASY | 3 |

**Sub-total expected:** ~800 norms across 17 CCAA. **Currently: 0.**

---

## Tier 8 — Foral régimen (Basque Country + Navarra)

Completely separate tax codes. An autónomo with fiscal residency in
Vizcaya files at Hacienda Foral Bizkaia, not AEAT, and follows
NF IRPF / NF IS / NF IVA-PV — not LIRPF / LIS / LIVA. Mandatory if
serving Basque or Navarran clients.

| Territory | Boletín | Publisher | URL | Node kind | In KB | Volume | Diff | Pri |
|---|---|---|---|---|---:|---|---|---:|
| **Vizcaya** Norma Foral | BOB | JJGG Bizkaia | `bob.bizkaia.eus` | `:Norm:NormaForal` | 0 | ~150 (full fiscal code) | EASY | 10 (if any client in PV) |
| **Vizcaya** consultas | — | Hacienda Foral Bizkaia | `web.bizkaia.eus/.../consultas` | `:Norm:ConsultaForal` | 0 | ~3 000 | MED | 9 |
| **Álava** Norma Foral | BOTHA | JJGG Álava | `web.araba.eus/.../botha` | `:Norm:NormaForal` | 0 | ~150 | EASY | 10 |
| **Álava** consultas | — | Hacienda Foral Álava | `araba.eus/.../consultas` | `:Norm:ConsultaForal` | 0 | ~2 000 | MED | 9 |
| **Gipuzkoa** Norma Foral | BOG | JJGG Gipuzkoa | `egoitza.gipuzkoa.eus/.../bog` | `:Norm:NormaForal` | 0 | ~150 | EASY | 10 |
| **Gipuzkoa** consultas | — | Hacienda Foral Gipuzkoa | `gfaegoitza.gipuzkoa.eus/.../consultas` | `:Norm:ConsultaForal` | 0 | ~3 000 | MED | 9 |
| **Navarra** Ley Foral | BON | Parlamento Navarra | `bon.navarra.es` | `:Norm:LeyForal` | 0 | ~200 (Convenio Económico = full code) | EASY | 10 |
| **Navarra** consultas | — | Hacienda Tributaria Navarra | `navarra.es/.../consultas` | `:Norm:ConsultaForal` | 0 | ~4 000 | MED | 9 |

**Sub-total expected:** ~12 700. **Currently: 0.**

---

## Tier 9 — European (EU) — transposed and directly applicable

Especially relevant for IVA (LIVA implements VAT Directive 2006/112/CE).

| Source | Publisher | URL pattern | Node kind | In KB | Volume | Diff | Pri |
|---|---|---|---|---:|---|---|---:|
| **EUR-Lex — VAT Directive 2006/112/CE + amendments** | Consejo UE | `eur-lex.europa.eu/legal-content/ES/TXT/?uri=CELEX:32006L0112` | `:Norm:Directiva` | **0** | ~30 amendments | MED | 8 |
| **EUR-Lex — Directiva PYME (2020/285)** | Consejo UE | same | `:Norm:Directiva` | 0 | 1 | MED | 5 |
| **EUR-Lex — Directiva DAC (cooperación admin.)** | Consejo UE | same | `:Norm:Directiva` | 0 | ~10 DAC1–DAC8 | MED | 5 |
| **EUR-Lex — Reglamentos IVA implementadores** | Consejo UE | same | `:Norm:Reglamento` | 0 | ~10 | MED | 7 |
| **TJUE — sentencias materia tributaria (Sala 5ª y 7ª principalmente)** | Curia | `curia.europa.eu/juris` | `:Norm:Sentencia` | **0** | ~3 000 (last 20 yrs filtered fiscal) | MED | 7 |
| **Comisión UE — decisiones ayudas de estado (tax)** | Comisión | EUR-Lex | `:Norm:Decision` | 0 | ~100/year (España) | MED | 4 |
| **OECD — Modelo Convenio + Comentarios** | OECD | `oecd.org/tax/treaties/model-tax-convention` | `:Norm:ModelTreaty` | 0 | 1 doc + commentary | EASY | 6 |
| **OECD — BEPS Actions 1–15** | OECD | same | `:Norm:Report` | 0 | 15 reports | EASY | 4 |
| **OECD — Pillar Two model rules** | OECD | same | `:Norm:Rule` | 0 | 1 doc | EASY | 3 |
| **Convenios bilaterales para evitar doble imposición (CDI)** | España bilaterales | `boe.es` + `hacienda.gob.es` | `:Norm:CDI` | 0 | ~100 países | EASY | 6 (autónomo con clientes UE/internacional) |

**Sub-total expected:** ~3 300. **Currently: 0.**

---

## Tier 10 — Sectoriales (specific to autónomo edge cases)

| Source | Publisher | URL pattern | Node kind | In KB | Volume | Diff | Pri |
|---|---|---|---|---:|---|---|---:|
| **AEAT — Comercio Electrónico (e-commerce IVA)** | AEAT | manual específico | `:PdfDoc` | 0 | 1 manual | EASY | 7 |
| **AEAT — IVA Vehículos** | AEAT | manual específico | `:PdfDoc` | 0 | 1 manual | EASY | 6 |
| **AEAT — IVA Inmuebles** | AEAT | manual específico | `:PdfDoc` | 0 | 1 manual | EASY | 6 |
| **AEAT — Inversión del Sujeto Pasivo** | AEAT | manual específico | `:PdfDoc` | 0 | 1 manual | EASY | 7 |
| **AEAT — Operaciones Triangulares** | AEAT | manual específico | `:PdfDoc` | 0 | 1 manual | EASY | 5 |
| **Catastro — circulares, ponencias de valores** | Dir. Gen. Catastro | `catastro.minhap.es/.../circulares` | `:Norm:Circular` | 0 | ~30 | EASY | 6 |
| **Catastro — referencias catastrales (for inmuebles afectos)** | DGC | API queryable | API integration | 0 | per query | API | 6 (runtime, not corpus) |
| **AEAT memorias anuales** | AEAT | `agenciatributaria.es/.../Memorias` | `:PdfDoc` | 0 | ~15 (1/year × 15 years) | EASY | 3 |
| **AEAT Plan Estratégico** | AEAT | similar | `:PdfDoc` | 0 | 1 every 4y | EASY | 3 |

**Sub-total expected:** ~50 docs. **Currently: 0.**

---

## Tier 11 — Local (IBI / IAE per ayuntamiento)

Out of scope for autónomo platform v1 — only relevant for IAE (Impuesto
sobre Actividades Económicas), which most autónomos are exempt from
under €1M facturación. Skip for now; revisit when serving incorporated
SL clients.

---

## Tier 12 — Commercial / paid (out of scope, listed for completeness)

These are commercial subscription products — NOT in scope for the
open-data ingestor but listed so we know what an asesor uses alongside
our KB.

- **CISS Wolters Kluwer Fiscal** — paywalled
- **Garrigues Comentarios** — paywalled
- **Cuatrecasas Tax Newsletter** — partial public
- **CEF — Centro de Estudios Financieros** — paywalled
- **Fiscal-impuestos.com** — partial public

---

# Aggregate totals

| Tier | Expected nodes | Currently in KB | Gap | Diff range |
|---|---:|---:|---:|---|
| 1. State law (BOE) | ~330 norms | ~225 + ~100 OMs missing | ~100 | EASY |
| 2. AEAT + DGT doctrina | ~210 000 | 689 PDFs + 0 structured | ~210 000 | HARD |
| 3. TEAC / TEAR tribunales | ~280 000 | 0 | ~280 000 | HARD |
| 4. Judicial (TS/AN/TSJ/TC) | ~95 000 | 0 | ~95 000 | HARD |
| 5. Accounting (ICAC/AECA/PGC) | ~2 000 | 30 | ~1 970 | EASY |
| 6. Seguridad Social | ~800 | 0 | ~800 | MED |
| 7. CCAA régimen común | ~800 | 0 | ~800 | EASY |
| 8. Foral (PV + NAV) | ~12 700 | 0 | ~12 700 | EASY/MED |
| 9. EU / OECD | ~3 300 | 0 | ~3 300 | MED |
| 10. Sectoriales AEAT | ~50 | 0 | ~50 | EASY |
| **TOTAL** | **~605 000** | **~944** | **~604 000** | mixed |

---

# Acquisition priority (autónomo régimen común, immediate impact)

Strict ordering for what to ingest first, weighted by autonomo_priority × inverse-difficulty:

1. **AEAT INFORMA** — highest practical-question density; what asesores Google daily (HARD/Playwright but huge ROI)
2. **DGT consultas vinculantes** — the single most-cited defense citation source (HARD/Playwright; ~150 K nodes)
3. **TEAC resoluciones** (Tier 3) — administrative appeals doctrine; cited next after DGT (HARD)
4. **AEAT — Modelo instrucciones + Calendario + Folletos** — the procedural layer (EASY; already partially loaded)
5. **AEAT manuales 2024 + 2025** — gap-fill the years missing (EASY; we have 2014–2025 but not all years complete)
6. **Foral régimen (BOB + BOTHA + BOG + BON)** — fully parallel tax code; mandatory if any client in PV/NAV (EASY for the law part)
7. **17 CCAA boletines for fiscal norms** — region-specific deducciones (EASY; volume small per CCAA)
8. **TSJ + TS sentencias filtered to fiscal** (CENDOJ) — judicial layer (HARD)
9. **ICAC consultas BOICAC** — already have 30; bulk-load to 1 800 (EASY)
10. **ITSS criterios técnicos** — falso autónomo doctrine (MED; ~80 docs, existential for misclassification cases)
11. **EUR-Lex IVA + TJUE filtered to tax** — the EU origin of LIVA + Court interpretations (MED)
12. **Catastro circulares** — for inmuebles afectos questions (EASY)
13. **CDI bilaterales** — for autónomo with international clients (EASY; ~100 países)

Everything else (TEAR / AN / non-vinculantes / EU minor / OECD / mutualidades / Catastro API) is Tier-2 priority for v1.1.

---

# Tracking: 38 actors declared, but per actor the data is mostly empty

The actor catalog **declares the structure**. The graph **measures the loaded data**.
The audit found:

| Actor declared | Norms loaded against this actor |
|---|---:|
| `ES.LEGISLATIVO.CORTES` | 8 |
| `ES.EJECUTIVO.GOBIERNO_RDL` | 5 |
| `ES.EJECUTIVO.GOBIERNO_RD` | 14 |
| `ES.EJECUTIVO.HFP_OM` | (partial, count not separable due to null actor_organism) |
| `ES.DOCTRINAL.DGT` | **0** ← critical gap |
| `ES.DOCTRINAL.AEAT_INFORMA` | **0** ← critical gap |
| `ES.DOCTRINAL.AEAT_MANUALES` | 0 (689 in :PdfDoc, unattributed to actor) |
| `ES.ECON_ADMIN.TEAC` | **0** |
| `ES.ECON_ADMIN.TEAR` | **0** |
| `ES.JUDICIAL.TS_S3` | **0** |
| `ES.JUDICIAL.AN_S3` | **0** |
| `ES.JUDICIAL.TSJ` | **0** |
| `ES.JUDICIAL.TC` | **0** |
| `ES.REGULADOR.ICAC_CONS` | 30 ✓ |
| `ES.REGULADOR.ICAC_RES` | 0 |
| `ES.REGULADOR.ICAC_NTA` | 0 |
| `ES.SOFT.AECA` | 0 |
| `ES.REGULADOR.CATASTRO` | 0 |
| `ES.REGULADOR.DGSJFP` | 0 |
| `ES.SEG_SOC.TGSS` | **0** |
| `ES.SEG_SOC.ITSS` | **0** |
| `ES.SEG_SOC.SEPE` | **0** |
| `ES.PARA_FISCAL.MUT_ABOGACIA` | 0 |
| `ES.PARA_FISCAL.HNA` | 0 |
| `ES.ADUANAS.AEAT_DEPT` | 0 |
| `ES.CCAA.MAD` | **0** |
| `ES.CCAA.CAT` | **0** |
| `PV.LEGISLATIVO.JJGG_AVA` | **0** |
| `PV.LEGISLATIVO.JJGG_BIZ` | **0** |
| `PV.LEGISLATIVO.JJGG_GIP` | **0** |
| `PV.DOCTRINAL.HF_AVA` | **0** |
| `NAV.LEGISLATIVO.PARLAMENTO` | **0** |
| `NAV.DOCTRINAL.HF` | **0** |
| `EU.LEGISLATIVO.CONSEJO` | **0** |
| `EU.JUDICIAL.TJUE` | **0** |
| `EU.EJECUTIVO.COMISION` | 0 |
| `OECD.SOFT.MTC` | 0 |

**Bottom line:** of the 38 declared actors, only **3 have any data loaded** (Cortes + Gobierno-RD + ICAC consultas). 14 of the 38 actors marked priority-10 for autónomo have **zero** documents. The "framework is built; data is mostly air."

---

# CCAA + Foral catalog additions needed

`catalog/actors.yaml` currently declares only `ES.CCAA.MAD` + `ES.CCAA.CAT`.
For complete coverage, add (with predictable URL patterns):

```yaml
# Missing CCAA actors — one per régimen común CCAA
- ES.CCAA.AND  bocl=boja  url=juntadeandalucia.es/boja
- ES.CCAA.ARA  bocl=boa   url=boa.aragon.es
- ES.CCAA.AST  bocl=bopa  url=bopa.asturias.es
- ES.CCAA.BAL  bocl=boib  url=caib.es/eboibfront
- ES.CCAA.CAN  bocl=boc   url=gobiernodecanarias.org/boc
- ES.CCAA.CNT  bocl=boc   url=boc.cantabria.es
- ES.CCAA.CYL  bocl=bocyl url=bocyl.jcyl.es
- ES.CCAA.CLM  bocl=docm  url=docm.castillalamancha.es
- ES.CCAA.VAL  bocl=dogv  url=dogv.gva.es
- ES.CCAA.EXT  bocl=doe   url=doe.juntaex.es
- ES.CCAA.GAL  bocl=dog   url=xunta.gal/dog
- ES.CCAA.LRJ  bocl=bor   url=web.larioja.org/bor
- ES.CCAA.MUR  bocl=borm  url=borm.es
- ES.CCAA.CEU  bocl=bocce url=ceuta.es/ceuta/bocce
- ES.CCAA.MEL  bocl=bome  url=melilla.es/bome
```

15 missing CCAA actors + corresponding 15 new channels.

---

# Status legend at-a-glance

- **Loaded into KB**: BOE state law (~225) + ICAC consultas (30) + PDFs (689). ~1 % of expected.
- **Has adapter but zero data**: DGT, TEAC, TEAR, CENDOJ (TS/AN/TSJ), TC, AEAT INFORMA, TGSS, ITSS, SEPE, ICAC RES, AECA, Catastro, EUR-Lex, TJUE, OECD, ALL CCAA, ALL foral. **22 declared actors with 0 norms**.
- **Not yet declared**: 15 CCAA, EU Comisión decisiones detalladas, several sectoriales AEAT.
