"""Foral tax law backfill — Bizkaia, Gipuzkoa, Araba, Navarra.

These four territories have entirely parallel tax codes — LIRPF
does NOT apply. An autónomo in Bilbao pays IRPF under Norma Foral
13/2013 (Bizkaia), not Ley 35/2006. We have ZERO foral :Norm in the
corpus today; this backfill closes that gap for the core IRPF + IS
foral norms.

Each territory has its own boletín:
  Bizkaia    — BOB (Boletín Oficial de Bizkaia)
  Gipuzkoa   — GAO (Gipuzkoako Aldizkari Ofiziala)
  Araba      — BOTHA (Boletín Oficial del Territorio Histórico de Álava)
  Navarra    — BON (Boletín Oficial de Navarra)

Foral IRPF norms targeted:
  Bizkaia   NF 13/2013, de 5 de diciembre, IRPF
  Gipuzkoa  NF 3/2014, de 17 de enero, IRPF
  Araba     NF 33/2013, de 27 de noviembre, IRPF
  Navarra   LF 19/2019, de 4 de marzo, IRPF (texto refundido)

Foral IS norms:
  Bizkaia   NF 11/2013, IS
  Gipuzkoa  NF 2/2014, IS
  Araba     NF 37/2013, IS
  Navarra   LF 26/2016, IS

Each is fetched via the foral boletín portal. Pattern is similar to
backfill_ccaa_laws.py — try multiple URLs per norm, parse HTML or PDF,
persist as :Norm with `kind='norma_foral'`.
"""

from __future__ import annotations
import asyncio
import os
import sys
from datetime import datetime, timezone

import httpx

from spain_tax.services.falkor import query_corpus


# canonical_id pattern: ES.NF.<TLA>.<num>.<year>
FORAL_LAW_SOURCES: dict[str, dict] = {
    # ── Bizkaia ──
    "ES.NF.VIZ.13.2013": {
        "title":  "Norma Foral 13/2013, de 5 de diciembre, del Impuesto sobre la Renta de las Personas Físicas (Bizkaia)",
        "ccaa":   "VIZ",
        "actor_organism": "JuntasGeneralesBizkaia",
        "taxes_touched": ["IRPF"],
        "urls": [
            "https://www.bizkaia.eus/lehendakaritza/Bao_bob/2013/12/13/I-1023_eu.pdf",
            "https://www.bizkaia.eus/Ogasuna/Zerga_Sistema/Indarreko_arautegia/pdf/ca_NF1313IRPF.pdf",
        ],
    },
    "ES.NF.VIZ.11.2013": {
        "title":  "Norma Foral 11/2013, de 5 de diciembre, del Impuesto sobre Sociedades (Bizkaia)",
        "ccaa":   "VIZ",
        "actor_organism": "JuntasGeneralesBizkaia",
        "taxes_touched": ["IS"],
        "urls": [
            "https://www.bizkaia.eus/Ogasuna/Zerga_Sistema/Indarreko_arautegia/pdf/ca_NF1113IS.pdf",
        ],
    },
    # ── Gipuzkoa ──
    "ES.NF.GIP.3.2014": {
        "title":  "Norma Foral 3/2014, de 17 de enero, del Impuesto sobre la Renta de las Personas Físicas (Gipuzkoa)",
        "ccaa":   "GIP",
        "actor_organism": "JuntasGeneralesGipuzkoa",
        "taxes_touched": ["IRPF"],
        "urls": [
            "https://egoitza.gipuzkoa.eus/gao-bog/castell/bog/2014/01/22/c1400318.pdf",
            "https://www.gipuzkoa.eus/documents/2436593/13405907/03-NFIRPF.pdf",
        ],
    },
    "ES.NF.GIP.2.2014": {
        "title":  "Norma Foral 2/2014, de 17 de enero, del Impuesto sobre Sociedades (Gipuzkoa)",
        "ccaa":   "GIP",
        "actor_organism": "JuntasGeneralesGipuzkoa",
        "taxes_touched": ["IS"],
        "urls": [
            "https://www.gipuzkoa.eus/documents/2436593/13405907/02-NFIS.pdf",
        ],
    },
    # ── Araba ──
    "ES.NF.ALV.33.2013": {
        "title":  "Norma Foral 33/2013, de 27 de noviembre, del Impuesto sobre la Renta de las Personas Físicas (Álava)",
        "ccaa":   "ALV",
        "actor_organism": "JuntasGeneralesAlava",
        "taxes_touched": ["IRPF"],
        "urls": [
            "https://www.araba.eus/botha/Boletines/2013/139/2013_139_06448_C.pdf",
            "https://www.araba.eus/web/HaciendaFinanzasPresupuestos/Documents/NF33-2013_IRPF.pdf",
        ],
    },
    "ES.NF.ALV.37.2013": {
        "title":  "Norma Foral 37/2013, de 13 de diciembre, del Impuesto sobre Sociedades (Álava)",
        "ccaa":   "ALV",
        "actor_organism": "JuntasGeneralesAlava",
        "taxes_touched": ["IS"],
        "urls": [
            "https://www.araba.eus/web/HaciendaFinanzasPresupuestos/Documents/NF37-2013_IS.pdf",
        ],
    },
    # ── Navarra (uses Ley Foral, different naming) ──
    "ES.LF.NAV.19.2019": {
        "title":  "Decreto Foral Legislativo 4/2008 (texto refundido) — Ley Foral 19/2019, IRPF (Navarra)",
        "ccaa":   "NAV",
        "actor_organism": "ParlamentoNavarra",
        "taxes_touched": ["IRPF"],
        "urls": [
            "https://bon.navarra.es/es/anuncio/-/texto/2019/57/0",
            "https://www.navarra.es/NR/rdonlyres/3F2A0F5E-1D8E-4A30-9F0F-8F2E5D5F5F5F/0/IRPFTextoRefundido.pdf",
        ],
    },
    "ES.LF.NAV.26.2016": {
        "title":  "Ley Foral 26/2016, del Impuesto sobre Sociedades (Navarra)",
        "ccaa":   "NAV",
        "actor_organism": "ParlamentoNavarra",
        "taxes_touched": ["IS"],
        "urls": [
            "https://bon.navarra.es/es/anuncio/-/texto/2016/247/0",
        ],
    },
}


RATE_LIMIT_S = float(os.environ.get("FORAL_RATE_LIMIT_S", "1.5"))


def html_to_plain_text(body: bytes) -> str:
    try:
        from selectolax.parser import HTMLParser
    except ImportError:
        import re
        return re.sub(r"<[^>]+>", " ", body.decode("utf-8", "ignore"))
    p = HTMLParser(body.decode("utf-8", "ignore"))
    for sel in ("main", "article", "div.contenido", "#contenido", ".texto"):
        node = p.css_first(sel)
        if node:
            return node.text(separator="\n", strip=True)
    return p.text(separator="\n", strip=True)


def pdf_to_text(body: bytes) -> str:
    try:
        import pymupdf
        doc = pymupdf.open(stream=body, filetype="pdf")
        parts: list[str] = []
        try:
            for page in doc:
                parts.append(page.get_text())
                if sum(len(p) for p in parts) > 600_000:
                    break
        finally:
            doc.close()
        return "\n".join(parts)
    except Exception:
        return ""


async def fetch_law(urls: list[str]) -> tuple[str, str]:
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(60.0),
        follow_redirects=True,
        verify=False,
        headers={"User-Agent": "spain-tax-corpus/0.5 (research)"},
    ) as client:
        for url in urls:
            try:
                r = await client.get(url)
                if r.status_code != 200:
                    print(f"    ↳ {url[:80]} HTTP {r.status_code}", file=sys.stderr)
                    continue
                ct = r.headers.get("content-type", "text/html").lower()
                if "pdf" in ct or url.lower().endswith(".pdf"):
                    txt = pdf_to_text(r.content)
                else:
                    txt = html_to_plain_text(r.content)
                if len(txt) > 2000:
                    return txt, url
                print(f"    ↳ {url[:80]} only {len(txt)} chars", file=sys.stderr)
            except Exception as e:
                print(f"    ↳ {url[:80]} {type(e).__name__}", file=sys.stderr)
                continue
    return "", ""


async def persist_foral_law(cid: str, meta: dict, body: str,
                                source_url: str) -> bool:
    props = {
        "canonical_id":   cid,
        "title":          meta["title"][:300],
        "kind":           "norma_foral",
        "actor_organism": meta["actor_organism"],
        "branch":         "fiscal_foral",
        "binding_force":  "norma_foral",
        "taxes_touched": meta["taxes_touched"],
        "ccaa":           meta["ccaa"],
        "body_md":        body[:600_000],
        "body_chars":     len(body),
        "body_md_full":   body[:600_000],
        "body_chars_full": len(body),
        "body_md_full_extractor": "foral_backfill",
        "body_md_full_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "status":         "full",
        "source_url":     source_url,
    }
    try:
        await query_corpus(
            "MERGE (n:Norm {canonical_id: $cid}) SET n += $props",
            {"cid": cid, "props": props},
        )
        return True
    except Exception as e:
        print(f"    ✗ persist: {type(e).__name__}: {e}", file=sys.stderr)
        return False


async def amain() -> int:
    print(f"→ Foral law backfill: {len(FORAL_LAW_SOURCES)} norms", file=sys.stderr)
    successes = 0
    failures: list[tuple[str, str]] = []
    for cid, meta in FORAL_LAW_SOURCES.items():
        print(f"\n[{cid}] {meta['title'][:80]}", file=sys.stderr)
        body, source_url = await fetch_law(meta["urls"])
        if not body:
            failures.append((cid, "all URLs failed"))
            await asyncio.sleep(RATE_LIMIT_S)
            continue
        print(f"  ✓ fetched {len(body):,} chars from {source_url[:60]}",
              file=sys.stderr)
        if await persist_foral_law(cid, meta, body, source_url):
            successes += 1
            print(f"  ✓ persisted as :Norm (kind=norma_foral, status=full)",
                  file=sys.stderr)
        await asyncio.sleep(RATE_LIMIT_S)
    print(f"\n✓ {successes}/{len(FORAL_LAW_SOURCES)} foral norms backfilled",
          file=sys.stderr)
    if failures:
        print("\n✗ failures:", file=sys.stderr)
        for cid, reason in failures:
            print(f"  - {cid}: {reason}", file=sys.stderr)
    return 0


def main() -> int:
    return asyncio.run(amain())


if __name__ == "__main__":
    sys.exit(main())
