"""Backfill the most-cited CCAA tax laws.

Two source paths, tried in order per law:
  1. BOE consolidado — BOE consolidates many of the major CCAA tax laws
     (texto refundido + última modificación). Cleanest source.
  2. CCAA boletín direct URL — fallback when BOE doesn't mirror.

Each fetched law is persisted as :Norm parent (replaces the stub),
then the local body splitter (backfill_norm_from_local_body) can run
against it to extract articles.

Target list = the 6 CCAA laws our :Deduction seeds cite:
  ES.LEY.CAM.5.2018   Madrid medidas tributarias (gastos educativos, nacimiento)
  ES.LEY.CAM.3.2008   Madrid fiscales (IP bonificación, ISD bonificación)
  ES.LEY.CAT.21.2005  Cataluña medidas tributarias (alquiler jóvenes)
  ES.LEY.AND.5.2021   Andalucía tributos cedidos (inversión empresa, ISD)
  ES.LEY.VAL.13.1997  Valencia tramo autonómico IRPF (familia numerosa)

Plus add Galicia (Ley 11/2002 ITP+AJD or similar) to round out top 5.
"""

from __future__ import annotations
import asyncio
import os
import sys
from datetime import datetime, timezone

import httpx

from spain_tax.services.falkor import query_corpus


# canonical_id → list of source URLs to try in order
CCAA_LAW_SOURCES: dict[str, dict] = {
    "ES.LEY.CAM.5.2018": {
        "title":  "Ley 5/2018, de 17 de octubre, de la Comunidad de Madrid, modificaciones fiscales",
        "ccaa":   "MAD",
        "actor_organism": "AsambleaMadrid",
        "taxes_touched": ["IRPF"],
        "urls": [
            "https://www.boe.es/buscar/act.php?id=BOE-A-2018-15962",
            "https://www.bocm.es/boletin/CM_Orden_BOCM/2018/10/26/BOCM-20181026-1.PDF",
        ],
    },
    "ES.LEY.CAM.3.2008": {
        "title":  "Ley 3/2008, de 29 de diciembre, de la Comunidad de Madrid, medidas fiscales y administrativas",
        "ccaa":   "MAD",
        "actor_organism": "AsambleaMadrid",
        "taxes_touched": ["IRPF","ISD","Patrimonio","ITPAJD"],
        "urls": [
            "https://www.boe.es/buscar/act.php?id=BOE-A-2009-3066",
            "https://www.bocm.es/buscar?d=20081231&n=314",
        ],
    },
    "ES.LEY.CAT.21.2005": {
        "title":  "Llei 21/2005, de 29 de desembre, de mesures financeres (Catalunya)",
        "ccaa":   "CAT",
        "actor_organism": "ParlamentCat",
        "taxes_touched": ["IRPF","ITPAJD","ISD"],
        "urls": [
            "https://www.boe.es/buscar/act.php?id=BOE-A-2006-1014",
            "https://portaldogc.gencat.cat/utilsEADOP/PDF/4541/441054.pdf",
        ],
    },
    "ES.LEY.AND.5.2021": {
        "title":  "Ley 5/2021, de 20 de octubre, de Tributos Cedidos de la Comunidad Autónoma de Andalucía",
        "ccaa":   "AND",
        "actor_organism": "ParlamentoAndaluz",
        "taxes_touched": ["IRPF","ISD","ITPAJD","Patrimonio"],
        "urls": [
            "https://www.boe.es/buscar/act.php?id=BOE-A-2021-19077",
            "https://www.juntadeandalucia.es/boja/2021/207/BOJA21-207-00078-17541-01_00200232.pdf",
        ],
    },
    "ES.LEY.VAL.13.1997": {
        "title":  "Llei 13/1997, de 23 de desembre, de la Generalitat Valenciana — tramo autonómico IRPF y deducciones",
        "ccaa":   "VAL",
        "actor_organism": "CortsValencianes",
        "taxes_touched": ["IRPF"],
        "urls": [
            "https://www.boe.es/buscar/act.php?id=BOE-A-1998-2851",
            "https://dogv.gva.es/datos/1997/12/31/pdf/1997_13335.pdf",
        ],
    },
    "ES.LEY.GAL.6.2003": {
        "title":  "Lei 6/2003, do 9 de decembro, de taxas, prezos e exaccións reguladoras da Comunidade Autónoma de Galicia",
        "ccaa":   "GAL",
        "actor_organism": "ParlamentoGalego",
        "taxes_touched": ["IRPF","ITPAJD","ISD"],
        "urls": [
            "https://www.boe.es/buscar/act.php?id=BOE-A-2004-2092",
            "https://www.xunta.gal/dog/Publicados/2003/20031219/AnuncioE9A2_es.html",
        ],
    },
}


RATE_LIMIT_S = float(os.environ.get("CCAA_RATE_LIMIT_S", "1.5"))


def html_to_plain_text(body: bytes) -> str:
    try:
        from selectolax.parser import HTMLParser
    except ImportError:
        import re
        return re.sub(r"<[^>]+>", " ", body.decode("utf-8", "ignore"))
    p = HTMLParser(body.decode("utf-8", "ignore"))
    for sel in ("#textoxslt", ".texto-xslt", "div.contenido", "#contenido",
                  "main", "article"):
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


async def fetch_law(urls: list[str]) -> tuple[str, str, str]:
    """Try each URL in order; return (body_text, source_url, content_type)
    on first success. Returns ("", "", "") on total failure."""
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(60.0),
        follow_redirects=True,
        verify=False,           # CCAA portals frequently have broken cert chains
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
                if len(txt) > 1000:
                    return txt, url, ct
                print(f"    ↳ {url[:80]} returned only {len(txt)} chars text",
                      file=sys.stderr)
            except Exception as e:
                print(f"    ↳ {url[:80]} {type(e).__name__}: {e}", file=sys.stderr)
                continue
    return "", "", ""


async def persist_ccaa_law(cid: str, meta: dict, body: str,
                              source_url: str) -> bool:
    props = {
        "canonical_id":   cid,
        "title":          meta["title"][:300],
        "kind":           "law_autonomico",
        "actor_organism": meta["actor_organism"],
        "branch":         "fiscal_autonomico",
        "binding_force":  "ley_autonomica",
        "taxes_touched": meta["taxes_touched"],
        "ccaa":           meta["ccaa"],
        "body_md":        body[:600_000],
        "body_chars":     len(body),
        "body_md_full":   body[:600_000],
        "body_chars_full": len(body),
        "body_md_full_extractor": "ccaa_backfill",
        "body_md_full_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "status":         "full",
        "source_url":     source_url,
    }
    try:
        await query_corpus(
            """
            MERGE (n:Norm {canonical_id: $cid})
            SET n += $props
            """,
            {"cid": cid, "props": props},
        )
        return True
    except Exception as e:
        print(f"    ✗ persist: {type(e).__name__}: {e}", file=sys.stderr)
        return False


async def amain() -> int:
    print(f"→ CCAA law backfill: {len(CCAA_LAW_SOURCES)} laws",
          file=sys.stderr)
    print(f"  rate-limit: {RATE_LIMIT_S}s", file=sys.stderr)

    successes = 0
    failures: list[tuple[str, str]] = []
    body_chars_added = 0

    for cid, meta in CCAA_LAW_SOURCES.items():
        print(f"\n[{cid}] {meta['title'][:80]}", file=sys.stderr)
        body, source_url, ct = await fetch_law(meta["urls"])
        if not body:
            failures.append((cid, "all URLs failed"))
            await asyncio.sleep(RATE_LIMIT_S)
            continue
        print(f"  ✓ fetched {len(body):,} chars from {source_url[:60]}",
              file=sys.stderr)
        if await persist_ccaa_law(cid, meta, body, source_url):
            successes += 1
            body_chars_added += len(body)
            print(f"  ✓ persisted as :Norm (status=full)", file=sys.stderr)
        await asyncio.sleep(RATE_LIMIT_S)

    print(f"\n✓ {successes}/{len(CCAA_LAW_SOURCES)} CCAA laws backfilled "
          f"({body_chars_added:,} chars added)", file=sys.stderr)
    if failures:
        print(f"\n✗ failures:", file=sys.stderr)
        for cid, reason in failures:
            print(f"  - {cid}: {reason}", file=sys.stderr)

    return 0 if successes >= 3 else 2


def main() -> int:
    return asyncio.run(amain())


if __name__ == "__main__":
    sys.exit(main())
