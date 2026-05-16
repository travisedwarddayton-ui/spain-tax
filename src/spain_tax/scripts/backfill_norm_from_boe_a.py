"""Backfill missing :Norm bodies by fetching them from BOE's
consolidated-text endpoint (`/buscar/act.php?id=BOE-A-...`).

Two paths:

  (a) Laws we have NO bytes for yet (Ley 49/2002 Mecenazgo, RD 634/2015
      RIS, etc.) — fetch the consolidated text via the BOE adapter,
      run parse_doc, persist as :Norm parent, then run the local
      sub-article splitter to extract per-article children.

  (b) Laws we have partial coverage for (Ley 19/1991 Patrimonio,
      Ley 20/2007 Estatuto Autónomo) — fetch the full consolidated
      body and re-run the splitter to fill in missing articles.

This is the "Path A2" — high-value, network-bounded, state-level only.
CCAA laws (CAM/CAT/AND/VAL) are NOT covered here because BOE rarely
consolidates them; those need the CCAA boletín pipeline (Path B).

ENV:
  BOE_RATE_LIMIT_S         default 1.5      seconds between fetches (be polite)
"""

from __future__ import annotations
import asyncio
import os
import sys
from datetime import datetime, timezone

import httpx

from spain_tax.services.falkor import query_corpus


# canonical_id_prefix → (BOE-A id, expected_law_kind)
# Only laws cited by our :Deduction seeds that BOE consolidates.
BOE_A_BACKFILL_TARGETS: dict[str, tuple[str, str]] = {
    "ES.LEY.49.2002":   ("BOE-A-2002-25039", "law"),               # Mecenazgo
    "ES.RD.439.2007":   ("BOE-A-2007-6820",  "real_decreto"),       # RIRPF
    "ES.RD.1624.1992":  ("BOE-A-1992-28925", "real_decreto"),       # RIVA
    "ES.RD.634.2015":   ("BOE-A-2015-8045",  "real_decreto"),       # RIS
    "ES.RDL.13.2022":   ("BOE-A-2022-12482", "real_decreto_ley"),   # Tarifa Plana RDL
    # Already loaded but worth a refresh for completeness of sub-articles:
    "ES.LEY.19.1991":   ("BOE-A-1991-14392", "law"),                # Patrimonio
    "ES.LEY.20.2007":   ("BOE-A-2007-13409", "law"),                # Estatuto Autónomo
    "ES.LEY.29.1987":   ("BOE-A-1987-28141", "law"),                # ISD
}


_LAW_TITLES = {
    "ES.LEY.49.2002":   "Ley 49/2002, de régimen fiscal de las entidades sin fines lucrativos y de los incentivos fiscales al mecenazgo",
    "ES.RD.439.2007":   "Real Decreto 439/2007, Reglamento del Impuesto sobre la Renta de las Personas Físicas",
    "ES.RD.1624.1992":  "Real Decreto 1624/1992, Reglamento del Impuesto sobre el Valor Añadido",
    "ES.RD.634.2015":   "Real Decreto 634/2015, Reglamento del Impuesto sobre Sociedades",
    "ES.RDL.13.2022":   "Real Decreto-ley 13/2022, sistema de cotización trabajadores por cuenta propia",
    "ES.LEY.19.1991":   "Ley 19/1991, del Impuesto sobre el Patrimonio",
    "ES.LEY.20.2007":   "Ley 20/2007, del Estatuto del Trabajo Autónomo",
    "ES.LEY.29.1987":   "Ley 29/1987, del Impuesto sobre Sucesiones y Donaciones",
}


_TAX_FOR = {
    "ES.LEY.49.2002":   ["IRPF", "IS"],
    "ES.RD.439.2007":   ["IRPF"],
    "ES.RD.1624.1992":  ["IVA"],
    "ES.RD.634.2015":   ["IS"],
    "ES.RDL.13.2022":   ["RETA"],
    "ES.LEY.19.1991":   ["Patrimonio"],
    "ES.LEY.20.2007":   ["RETA"],
    "ES.LEY.29.1987":   ["ISD"],
}


RATE_LIMIT_S = float(os.environ.get("BOE_RATE_LIMIT_S", "1.5"))


async def fetch_boe_consolidado(boe_a_id: str) -> tuple[bytes, str]:
    """Hit /buscar/act.php?id={boe-a-id}; returns (body_bytes, content_type)."""
    url = f"https://www.boe.es/buscar/act.php?id={boe_a_id}"
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(60.0),
        follow_redirects=True,
        headers={"User-Agent": "spain-tax-corpus/0.4 (research)"},
    ) as client:
        r = await client.get(url)
        r.raise_for_status()
        return r.content, r.headers.get("content-type", "text/html")


def html_to_plain_text(html_bytes: bytes) -> str:
    """Strip BOE's consolidated-text HTML to plain text. Uses selectolax
    which is what the BOE adapter already uses."""
    try:
        from selectolax.parser import HTMLParser
    except ImportError:
        # Fallback: very crude regex strip
        import re
        return re.sub(r"<[^>]+>", " ", html_bytes.decode("utf-8", "ignore"))
    p = HTMLParser(html_bytes.decode("utf-8", "ignore"))
    # BOE wraps consolidated text in <div id="textoxslt"> or similar
    for sel in ("#textoxslt", ".texto-xslt", "div.contenido", "#contenido"):
        node = p.css_first(sel)
        if node:
            return node.text(separator="\n", strip=True)
    return p.text(separator="\n", strip=True)


async def persist_parent_norm(canonical_id: str, boe_a_id: str,
                                  kind: str, body: str) -> bool:
    """MERGE/refresh the parent :Norm with the BOE-A-fetched body."""
    props = {
        "canonical_id":      canonical_id,
        "title":             _LAW_TITLES.get(canonical_id, canonical_id)[:300],
        "kind":              kind,
        "actor_organism":    "BOE",
        "branch":            "fiscal",
        "binding_force":     kind,
        "taxes_touched":     _TAX_FOR.get(canonical_id, []),
        "body_md":           body[:600_000],
        "body_chars":        len(body),
        "body_md_full":      body[:600_000],
        "body_chars_full":   len(body),
        "body_md_full_extractor": "boe_consolidado_fetch",
        "body_md_full_at":   datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "status":            "full",
        "source_url":        f"https://www.boe.es/buscar/act.php?id={boe_a_id}",
        "boe_a_id":          boe_a_id,
    }
    try:
        await query_corpus(
            """
            MERGE (n:Norm {canonical_id: $cid})
            SET n += $props
            """,
            {"cid": canonical_id, "props": props},
        )
        return True
    except Exception as e:
        print(f"  ✗ persist {canonical_id}: {type(e).__name__}: {e}",
              file=sys.stderr)
        return False


async def amain() -> int:
    print(f"→ BOE-A backfill: {len(BOE_A_BACKFILL_TARGETS)} consolidated texts",
          file=sys.stderr)
    print(f"  rate-limit: {RATE_LIMIT_S}s between fetches", file=sys.stderr)

    successes = 0
    failures: list[tuple[str, str]] = []

    for cid, (boe_a_id, kind) in BOE_A_BACKFILL_TARGETS.items():
        print(f"\n[{cid}] ← {boe_a_id}", file=sys.stderr)
        try:
            body_bytes, ct = await fetch_boe_consolidado(boe_a_id)
            print(f"  ✓ fetched {len(body_bytes):,} bytes ({ct})", file=sys.stderr)
        except Exception as e:
            failures.append((cid, f"fetch: {type(e).__name__}: {e}"))
            print(f"  ✗ {failures[-1][1]}", file=sys.stderr)
            await asyncio.sleep(RATE_LIMIT_S)
            continue

        text = html_to_plain_text(body_bytes)
        print(f"  ✓ plain text: {len(text):,} chars", file=sys.stderr)
        if len(text) < 1000:
            failures.append((cid, f"body too short ({len(text)} chars) — bad selector?"))
            print(f"  ✗ {failures[-1][1]}", file=sys.stderr)
            await asyncio.sleep(RATE_LIMIT_S)
            continue

        if await persist_parent_norm(cid, boe_a_id, kind, text):
            successes += 1
            print(f"  ✓ persisted as :Norm", file=sys.stderr)

        await asyncio.sleep(RATE_LIMIT_S)

    print(f"\n✓ {successes}/{len(BOE_A_BACKFILL_TARGETS)} laws backfilled",
          file=sys.stderr)
    if failures:
        print(f"\n✗ {len(failures)} failures:", file=sys.stderr)
        for cid, reason in failures:
            print(f"  - {cid}: {reason}", file=sys.stderr)

    print(f"\n→ next step: run `backfill_norm_from_local_body` to split "
          f"the newly-fetched parents into sub-articles", file=sys.stderr)
    return 0 if successes >= len(BOE_A_BACKFILL_TARGETS) // 2 else 2


def main() -> int:
    return asyncio.run(amain())


if __name__ == "__main__":
    sys.exit(main())
