"""Per-portal Playwright discovery drivers — permissive variant.

Each portal has a distinct (and undocumented) HTML structure. Instead of
guessing specific selectors per page that we can't verify without manual
inspection, we use a 2-phase approach:

  Phase 1 — minimal interaction: navigate to the search page, optionally
    fill ONE filter that we know is stable (e.g. year for DGT), submit.
    If the form is unfamiliar, just take whatever loads.

  Phase 2 — permissive extraction: grab EVERY anchor on the page whose
    href matches a loose pattern for that source (e.g. /consulta, /STC,
    /Doctrina, .pdf). Yield each as a candidate detail URL.

  Phase 3 — paginate: click any "Siguiente / Next / >" link up to a cap.

Trade-off: more noise (we'll fetch some non-target pages) but vastly more
recall, and we won't return 0 just because the search-form selector
changed since this code was written. The fetcher's classifier + indexer
filter out the noise downstream.

Each driver yields {url, source, year, canonical_id} dicts.
"""

from __future__ import annotations
import asyncio
import re
from datetime import date
from typing import AsyncIterable
from urllib.parse import urljoin

from spain_tax.services import browser_pool


# ── Generic permissive walker ──────────────────────────────────────────
async def _walk_permissive(
    ctx, start_url: str, source: str, year: int | None,
    url_patterns: list[str], canonical_id_fn,
    pre_actions: list = None, max_pages: int = 20,
) -> AsyncIterable[dict]:
    """Walk a portal: navigate → optional pre_actions → extract anchors → paginate.

    url_patterns: list of substrings; an anchor href matching ANY is yielded.
    pre_actions: list of (selector, value_or_None) — for value None, click;
                 for value str, fill the field.
    canonical_id_fn: (href, year) → canonical id string for this source.
    """
    page = await ctx.new_page()
    try:
        try:
            await page.goto(start_url, wait_until="domcontentloaded", timeout=45000)
        except Exception as e:
            print(f"[driver:{source}] navigate {start_url[:60]} → {type(e).__name__}", flush=True)
            return

        for sel, val in (pre_actions or []):
            try:
                if val is None:
                    await page.click(sel, timeout=10000)
                else:
                    await page.fill(sel, val, timeout=10000)
            except Exception:
                pass

        # Give the search a moment to settle
        try:
            await page.wait_for_load_state("networkidle", timeout=20000)
        except Exception:
            pass

        page_count = 0
        seen: set[str] = set()
        while True:
            # Permissive anchor harvest
            try:
                hrefs = await page.eval_on_selector_all("a[href]",
                    "els => els.map(e => e.href)")
            except Exception:
                hrefs = []
            matched = 0
            for href in hrefs:
                if not href or href in seen:
                    continue
                lh = href.lower()
                if not any(p.lower() in lh for p in url_patterns):
                    continue
                seen.add(href)
                matched += 1
                yield {
                    "url": href,
                    "source": source,
                    "year": year,
                    "canonical_id": canonical_id_fn(href, year),
                }
            page_count += 1
            if page_count >= max_pages:
                break

            # Try common "next" patterns
            nxt = None
            for nxt_sel in [
                'a[rel="next"]',
                'a:has-text("Siguiente")',
                'a:has-text("Next")',
                'a:has-text(">")',
                'input[id*="Siguiente"]',
                'a[id*="next"]',
            ]:
                try:
                    nxt = await page.query_selector(nxt_sel)
                    if nxt:
                        break
                except Exception:
                    continue
            if not nxt:
                break
            try:
                await nxt.click(timeout=10000)
                await page.wait_for_load_state("networkidle", timeout=15000)
            except Exception:
                break
    finally:
        try:
            await page.close()
        except Exception:
            pass


# ── DGT — petete.tributos.hacienda.gob.es ──────────────────────────────
async def drive_dgt(year_start: int = 2018, year_end: int | None = None
                     ) -> AsyncIterable[dict]:
    year_end = year_end or date.today().year
    for year in range(year_end, year_start - 1, -1):
        async with browser_pool.acquire() as ctx:
            async for record in _walk_permissive(
                ctx,
                start_url="https://petete.tributos.hacienda.gob.es/consultas/",
                source="dgt", year=year,
                url_patterns=["num_consulta", "/consultas/?num", "consulta="],
                canonical_id_fn=lambda h, y: _id_dgt(h, y),
                pre_actions=[
                    ('input[name="fecha_desde"]', f"01/01/{year}"),
                    ('input[name="fecha_hasta"]', f"31/12/{year}"),
                    ('input[type="submit"]', None),
                ],
                max_pages=30,
            ):
                yield record


def _id_dgt(href: str, year: int | None) -> str:
    m = re.search(r"num_consulta=V?(\d+)-(\d{2,4})", href, re.I)
    if m:
        vnum = m.group(1)
        yy = m.group(2)
        if len(yy) == 2:
            yy = f"20{yy}" if int(yy) < 50 else f"19{yy}"
        return f"ES.DGT.V{vnum}.{yy}"
    return f"ES.DGT.UNK.{year or 'X'}.{abs(hash(href)) % 100000}"


# ── TEAC — serviciostelematicosext.hacienda.gob.es ─────────────────────
async def drive_teac(year_start: int = 2018, year_end: int | None = None
                      ) -> AsyncIterable[dict]:
    year_end = year_end or date.today().year
    for year in range(year_end, year_start - 1, -1):
        async with browser_pool.acquire() as ctx:
            async for record in _walk_permissive(
                ctx,
                start_url="https://serviciostelematicosext.hacienda.gob.es/SGT/TEAC/Buscador/buscador.aspx",
                source="teac", year=year,
                url_patterns=["/doctrina/", "/teac/", "resolucion", "doctrina"],
                canonical_id_fn=lambda h, y: f"ES.TEAC.{y}.{abs(hash(h)) % 100000}",
                max_pages=30,
            ):
                yield record


# ── CENDOJ — poderjudicial.es ──────────────────────────────────────────
async def drive_cendoj(jurisdiction: str = "TS", year_start: int = 2020,
                        year_end: int | None = None) -> AsyncIterable[dict]:
    year_end = year_end or date.today().year
    for year in range(year_end, year_start - 1, -1):
        async with browser_pool.acquire() as ctx:
            try:
                page = await ctx.new_page()
                url = "https://www.poderjudicial.es/search/openDocument.action"
                await page.goto(url, wait_until="domcontentloaded", timeout=30000)
                # Captcha check
                content = await page.content()
                if "captcha" in content.lower():
                    yield {"source": f"cendoj_{jurisdiction.lower()}",
                            "captcha": True, "year": year}
                    await page.close()
                    await asyncio.sleep(90)
                    continue
                hrefs = await page.eval_on_selector_all("a[href]",
                    "els => els.map(e => e.href)")
                for href in set(hrefs):
                    lh = href.lower()
                    if any(p in lh for p in ["opencdocument", "search/doaction",
                                              "documento", "ressentencias"]):
                        yield {
                            "url": href,
                            "source": f"cendoj_{jurisdiction.lower()}",
                            "year": year,
                            "canonical_id": f"ES.{jurisdiction}.{year}.{abs(hash(href)) % 100000}",
                        }
                await page.close()
            except Exception as e:
                print(f"[driver:cendoj_{jurisdiction}] {year} EXC {type(e).__name__}: {str(e)[:120]}", flush=True)


# ── AEAT INFORMA ───────────────────────────────────────────────────────
async def drive_aeat_informa(topics: list[str] | None = None
                              ) -> AsyncIterable[dict]:
    topics = topics or [
        "IRPF", "IVA", "Impuesto Sociedades", "Autónomos", "Retenciones",
        "Operaciones Vinculadas", "Cese actividad", "Pago fraccionado",
        "Recargo equivalencia", "Estimación objetiva", "Estimación directa",
        "Modelo 130", "Modelo 303", "Modelo 100", "Modelo 347",
        "Deducciones IRPF", "Gastos deducibles", "Amortizaciones",
    ]
    for topic in topics:
        async with browser_pool.acquire() as ctx:
            async for record in _walk_permissive(
                ctx,
                start_url="https://sede.agenciatributaria.gob.es/Sede/INFORMA.html",
                source="aeat_informa", year=None,
                url_patterns=["/informa", "faqs", "consulta", ".html"],
                canonical_id_fn=lambda h, y: f"ES.AEAT.INFORMA.{abs(hash(h)) % 1000000}",
                pre_actions=[
                    ('input[type="search"], input[name*="busqueda"], input[name*="q"]', topic),
                ],
                max_pages=15,
            ):
                yield record


# ── TC — Tribunal Constitucional ───────────────────────────────────────
async def drive_tc(year_start: int = 2010, year_end: int | None = None
                    ) -> AsyncIterable[dict]:
    year_end = year_end or date.today().year
    for year in range(year_end, year_start - 1, -1):
        async with browser_pool.acquire() as ctx:
            async for record in _walk_permissive(
                ctx,
                start_url="https://www.tribunalconstitucional.es/es/jurisprudencia/Paginas/Sentencias.aspx",
                source="tc", year=year,
                url_patterns=["sentencia", "/stc", "jurisprudencia", "auto"],
                canonical_id_fn=lambda h, y: f"ES.TC.S.{y}.{abs(hash(h)) % 10000}",
                max_pages=20,
            ):
                yield record


# ── Hacienda Foral — 4 portals ─────────────────────────────────────────
async def drive_hf_bizkaia(year_start: int = 2018, year_end: int | None = None
                            ) -> AsyncIterable[dict]:
    year_end = year_end or date.today().year
    for year in range(year_end, year_start - 1, -1):
        async with browser_pool.acquire() as ctx:
            async for record in _walk_permissive(
                ctx,
                start_url="https://www.bizkaia.eus/es/consultas-tributarias",
                source="hf_bizkaia", year=year,
                url_patterns=["consulta", "tributaria", ".pdf", "/ogasuna/"],
                canonical_id_fn=lambda h, y: f"BIZ.HF.{y}.{abs(hash(h)) % 10000}",
                max_pages=10,
            ):
                yield record


async def drive_hf_navarra(year_start: int = 2018, year_end: int | None = None
                            ) -> AsyncIterable[dict]:
    year_end = year_end or date.today().year
    for year in range(year_end, year_start - 1, -1):
        async with browser_pool.acquire() as ctx:
            async for record in _walk_permissive(
                ctx,
                start_url="https://hacienda.navarra.es/es-ES/Normativa/Consultas/Paginas/default.aspx",
                source="hf_navarra", year=year,
                url_patterns=["consulta", "Paginas", ".pdf", "Normativa"],
                canonical_id_fn=lambda h, y: f"NAV.HF.{y}.{abs(hash(h)) % 10000}",
                max_pages=10,
            ):
                yield record


async def drive_hf_alava(year_start: int = 2018, year_end: int | None = None
                          ) -> AsyncIterable[dict]:
    year_end = year_end or date.today().year
    for year in range(year_end, year_start - 1, -1):
        async with browser_pool.acquire() as ctx:
            async for record in _walk_permissive(
                ctx,
                start_url="https://web.araba.eus/es/hacienda/tributos/consultas-tributarias",
                source="hf_alava", year=year,
                url_patterns=["consulta", "tributaria", ".pdf", "hacienda"],
                canonical_id_fn=lambda h, y: f"ALV.HF.{y}.{abs(hash(h)) % 10000}",
                max_pages=10,
            ):
                yield record


async def drive_hf_gipuzkoa(year_start: int = 2018, year_end: int | None = None
                              ) -> AsyncIterable[dict]:
    year_end = year_end or date.today().year
    for year in range(year_end, year_start - 1, -1):
        async with browser_pool.acquire() as ctx:
            async for record in _walk_permissive(
                ctx,
                start_url="https://www.gipuzkoa.eus/es/web/ogasuna/consultas",
                source="hf_gipuzkoa", year=year,
                url_patterns=["consulta", "ogasuna", ".pdf"],
                canonical_id_fn=lambda h, y: f"GIP.HF.{y}.{abs(hash(h)) % 10000}",
                max_pages=10,
            ):
                yield record


# ── Registry ───────────────────────────────────────────────────────────
DRIVERS = {
    "dgt":           drive_dgt,
    "teac":          drive_teac,
    "cendoj_ts":     lambda year_start=2020, year_end=None: drive_cendoj("TS", year_start, year_end),
    "cendoj_an":     lambda year_start=2020, year_end=None: drive_cendoj("AN", year_start, year_end),
    "cendoj_tsj":    lambda year_start=2020, year_end=None: drive_cendoj("TSJ", year_start, year_end),
    "tc":            drive_tc,
    "aeat_informa":  drive_aeat_informa,
    "hf_bizkaia":    drive_hf_bizkaia,
    "hf_navarra":    drive_hf_navarra,
    "hf_alava":      drive_hf_alava,
    "hf_gipuzkoa":   drive_hf_gipuzkoa,
}
