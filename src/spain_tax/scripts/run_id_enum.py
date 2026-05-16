"""Brute-force ID enumeration crawler — DGT / TEAC / TC.

These portals expose detail pages at predictable URL patterns:
  DGT:  petete.tributos.hacienda.gob.es/consultas/?num_consulta=V{nnnn}-{yy}
  TEAC: serviciostelematicosext.hacienda.gob.es/SGT/TEAC/Doctrina/TEAC/{year}/{nnnn}/index.html
  TC:   tribunalconstitucional.es/.../sentencia/{nnnn}/{year}

Skipping JS-driven search entirely. We enumerate the ID space, fire all
URLs through a 64-worker httpx pool, parse the HTML body, persist as
:Norm. 404s are silent (most IDs in a sparse range won't exist).

This is the same brute-force trick that worked for the PDF crawler's
ID-iteration mode (128K URLs walked, dedupe via sha256).

Usage:
    FALKOR_PORT=6390 python -m spain_tax.scripts.run_id_enum \\
        --sources dgt,teac,tc \\
        --year-start 2018 --year-end 2024 \\
        --concurrency 64 --budget-min 240
"""

from __future__ import annotations
import argparse
import asyncio
import hashlib
import re
import sys
import time
from collections import Counter
from datetime import datetime, timezone

import httpx


# ── URL pattern generators ─────────────────────────────────────────────
def gen_dgt_urls(year_start: int, year_end: int, max_per_year: int = 5000):
    """V0001-yy through V<max>-yy for each year."""
    for year in range(year_end, year_start - 1, -1):
        yy = str(year)[-2:]
        for n in range(1, max_per_year + 1):
            cid = f"ES.DGT.V{n:04d}.{year}"
            url = (f"https://petete.tributos.hacienda.gob.es/consultas/"
                    f"?num_consulta=V{n:04d}-{yy}")
            yield {"url": url, "canonical_id": cid, "source": "dgt", "year": year}


def gen_teac_urls(year_start: int, year_end: int, max_per_year: int = 8000):
    """TEAC resolutions: /SGT/TEAC/Doctrina/TEAC/{year}/{N}/index.html"""
    base = "https://serviciostelematicosext.hacienda.gob.es/SGT/TEAC/Doctrina"
    for year in range(year_end, year_start - 1, -1):
        for n in range(1, max_per_year + 1):
            cid = f"ES.TEAC.{year}.{n}"
            url = f"{base}/TEAC/{year}/{n}/index.html"
            yield {"url": url, "canonical_id": cid, "source": "teac", "year": year}


def gen_tc_urls(year_start: int, year_end: int, max_per_year: int = 300):
    """TC sentencias: STC-{N}/{year} — sentencias del Tribunal Constitucional.

    TC publishes ~200 sentencias/year total (all materias, not just fiscal).
    """
    base = "https://www.tribunalconstitucional.es"
    for year in range(year_end, year_start - 1, -1):
        for n in range(1, max_per_year + 1):
            cid = f"ES.TC.STC.{n}.{year}"
            # Multiple URL patterns TC uses
            url = f"{base}/es/jurisprudencia/Paginas/Sentencia.aspx?cod={n}/{year}"
            yield {"url": url, "canonical_id": cid, "source": "tc", "year": year}


GENERATORS = {"dgt": gen_dgt_urls, "teac": gen_teac_urls, "tc": gen_tc_urls}


# ── HTML → text extraction + :Norm persistence ────────────────────────
def _extract_visible_text(html_bytes: bytes) -> tuple[str, str]:
    """Returns (title, body_text)."""
    try:
        from selectolax.parser import HTMLParser
        tree = HTMLParser(html_bytes)
        for tag in tree.css("script, style, nav, header, footer"):
            tag.decompose()
        title = ""
        h1 = tree.css_first("h1")
        if h1:
            title = h1.text(strip=True)
        if not title:
            t = tree.css_first("title")
            if t:
                title = t.text(strip=True)
        body = tree.body
        text = body.text(strip=True, separator=" ") if body else ""
        return title[:500], text
    except Exception:
        s = html_bytes.decode("utf-8", errors="ignore")
        s = re.sub(r"<(script|style)\b.*?</\1>", "", s, flags=re.S | re.I)
        s = re.sub(r"<[^>]+>", " ", s)
        return "", re.sub(r"\s+", " ", s).strip()


# ── Heuristic: did we get a real consulta/resolucion or a "not found" page? ─
_NOT_FOUND_MARKERS = [
    "no se encontr",            # Spanish "not found"
    "404", "page not found",
    "consulta no existe",
    "resolución no localizada",
    "documento no encontrado",
]


def _looks_real(title: str, text: str) -> bool:
    if len(text) < 500:
        return False
    lt = (title + " " + text[:1000]).lower()
    return not any(m in lt for m in _NOT_FOUND_MARKERS)


# ── Worker pool ────────────────────────────────────────────────────────
async def _fetch_and_persist(
    item: dict,
    client: httpx.AsyncClient,
    stats: dict,
    seen: set[str],
    seen_lock: asyncio.Lock,
    timeout_s: float,
) -> None:
    from spain_tax.services.falkor import query_corpus
    from spain_tax.services.embeddings import persist_norm_embedding

    url = item["url"]
    cid = item["canonical_id"]
    source = item["source"]

    async with seen_lock:
        if cid in seen:
            return
        seen.add(cid)

    try:
        resp = await client.get(url, timeout=timeout_s, follow_redirects=True)
    except Exception as e:
        stats["fetch_failed"] += 1
        return
    if resp.status_code >= 400:
        stats[f"{source}_404"] += 1
        return

    stats["fetched"] += 1
    stats["bytes"] += len(resp.content)

    title, body = _extract_visible_text(resp.content)
    if not _looks_real(title, body):
        stats[f"{source}_empty"] += 1
        return

    try:
        await query_corpus(
            """MERGE (n:Norm {canonical_id: $cid})
               SET n += $props
               SET n:`Consulta`
               RETURN n.canonical_id AS id""",
            {"cid": cid, "props": {
                "canonical_id": cid,
                "title": title or cid,
                "body_md": body[:200_000],
                "body_chars": len(body),
                "source_url": url,
                "actor_organism": source,
                "year": item.get("year"),
                "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }},
        )
        # Embed via the truth-preserving wrapper (vecf32, atomic)
        result = await persist_norm_embedding(
            canonical_id=cid, body_md=body, has_law=True, has_acc=False,
        )
        if result.get("persisted"):
            stats[f"{source}_persisted"] += 1
            stats["norms_persisted"] += 1
        else:
            stats[f"{source}_embed_failed"] += 1
    except Exception as e:
        stats["persist_failed"] += 1
        stats[f"persist_exc_{type(e).__name__}"] += 1


async def _print_monitor(stats: dict, stop: asyncio.Event,
                          total_planned: int, started: float) -> None:
    last_fetched = 0
    last_bytes = 0
    last_t = 0
    while not stop.is_set():
        elapsed = time.monotonic() - started
        try:
            f = stats.get("fetched", 0)
            n = stats.get("norms_persisted", 0)
            b = stats.get("bytes", 0)
            dt = max(elapsed - last_t, 0.1)
            rate = (f - last_fetched) / dt
            mbps = (b - last_bytes) * 8 / 1_000_000 / dt
            last_fetched, last_bytes, last_t = f, b, elapsed
            sys.stdout.write(
                f"  [{int(elapsed):>5d}s]  "
                f"fetched={f:>6d}/{total_planned}  "
                f"norms={n:>5d}  "
                f"dgt_ok={stats.get('dgt_persisted',0):>4d}  "
                f"teac_ok={stats.get('teac_persisted',0):>4d}  "
                f"tc_ok={stats.get('tc_persisted',0):>4d}  "
                f"404={stats.get('dgt_404',0)+stats.get('teac_404',0)+stats.get('tc_404',0):>6d}  "
                f"{b/1_000_000:>7.1f}MB  rate={rate:.1f}/s == {mbps:.1f} Mbps\n"
            )
            sys.stdout.flush()
        except Exception:
            pass
        try:
            await asyncio.wait_for(stop.wait(), timeout=5.0)
            return
        except asyncio.TimeoutError:
            continue


async def main_async(sources: list[str], year_start: int, year_end: int,
                       concurrency: int, budget_min: int,
                       dgt_max: int, teac_max: int, tc_max: int) -> int:
    from spain_tax.services.falkor import query_corpus
    print(f"=== run_id_enum === {datetime.now(timezone.utc).isoformat(timespec='seconds')}\n")

    before = await query_corpus("MATCH (n:Norm) RETURN count(n) AS n")
    norms_before = before[0]["n"]
    print(f"  before:  :Norm={norms_before:>6d}\n")

    # Build URL list
    all_items: list[dict] = []
    for src in sources:
        if src == "dgt":
            all_items.extend(gen_dgt_urls(year_start, year_end, dgt_max))
        elif src == "teac":
            all_items.extend(gen_teac_urls(year_start, year_end, teac_max))
        elif src == "tc":
            all_items.extend(gen_tc_urls(year_start, year_end, tc_max))
    print(f"  enumerated {len(all_items)} candidate URLs across {sources}\n")

    stats = Counter()
    seen: set[str] = set()
    seen_lock = asyncio.Lock()
    stop_event = asyncio.Event()
    started = time.monotonic()

    sem = asyncio.Semaphore(concurrency)
    client = httpx.AsyncClient(
        http2=True,
        limits=httpx.Limits(max_keepalive_connections=256, max_connections=512),
        headers={"User-Agent": "spain-tax-id-enum/0.1 (+research)"},
        follow_redirects=True,
        timeout=httpx.Timeout(connect=15.0, read=30.0, write=15.0, pool=30.0),
    )

    monitor = asyncio.create_task(
        _print_monitor(stats, stop_event, len(all_items), started))

    async def _bounded(item):
        async with sem:
            await _fetch_and_persist(item, client, stats, seen, seen_lock, 30.0)

    deadline = time.monotonic() + budget_min * 60
    tasks = []
    for item in all_items:
        if time.monotonic() > deadline:
            print(f"\n  [budget] {budget_min}min exceeded after {len(tasks)} dispatched")
            break
        tasks.append(asyncio.create_task(_bounded(item)))
        # Bound the pending task list size — back-pressure on URL generator
        if len(tasks) % (concurrency * 8) == 0:
            done, pending = await asyncio.wait(
                tasks, return_when=asyncio.FIRST_COMPLETED)
            tasks = list(pending)

    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)

    stop_event.set()
    await monitor
    await client.aclose()

    after = await query_corpus("MATCH (n:Norm) RETURN count(n) AS n")
    norms_after = after[0]["n"]

    print(f"\n=== final ===")
    print(f"  enumerated:      {len(all_items)}")
    print(f"  fetched:         {stats.get('fetched',0)}")
    print(f"  bytes:           {stats.get('bytes',0)/1_000_000:.1f} MB")
    print(f"  norms persisted: {stats.get('norms_persisted',0)}")
    print()
    print(f"  :Norm {norms_before} → {norms_after}  (Δ +{norms_after-norms_before})")
    print()
    print("  per source:")
    for src in sources:
        ok = stats.get(f"{src}_persisted", 0)
        e404 = stats.get(f"{src}_404", 0)
        empty = stats.get(f"{src}_empty", 0)
        print(f"    {src:>10s}: persisted={ok:>5d}  404={e404:>6d}  empty={empty:>5d}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sources", default="dgt,teac,tc")
    p.add_argument("--year-start", type=int, default=2018)
    p.add_argument("--year-end", type=int, default=datetime.now().year)
    p.add_argument("--concurrency", type=int, default=64)
    p.add_argument("--budget-min", type=int, default=240)
    p.add_argument("--dgt-max", type=int, default=5000,
                   help="Max V-number per year for DGT")
    p.add_argument("--teac-max", type=int, default=8000,
                   help="Max resolution number per year for TEAC")
    p.add_argument("--tc-max", type=int, default=300,
                   help="Max sentencia number per year for TC")
    args = p.parse_args(argv)

    sources = [s.strip() for s in args.sources.split(",") if s.strip()]
    return asyncio.run(main_async(
        sources=sources, year_start=args.year_start, year_end=args.year_end,
        concurrency=args.concurrency, budget_min=args.budget_min,
        dgt_max=args.dgt_max, teac_max=args.teac_max, tc_max=args.tc_max,
    ))


if __name__ == "__main__":
    sys.exit(main())
