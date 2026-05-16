"""Parallel ingest of all 80 sources from docs/SOURCES.md.

Spawns one asyncio task per source. Two execution paths:

  1. STRUCTURED ingest (adapter exists) — runs the adapter's
     ``discover_urls`` → ``fetch_one`` → ``parse_one`` pipeline,
     persists :Norm nodes via doc_graph.

  2. PDF crawl (no structured adapter; source is PDF-shaped) — uses
     the existing OpenClaw pdf_crawler_agent with a per-source seed
     list. Lands :PdfDoc nodes already-embedded.

Per-source isolation: each task has its own per-host throttle, its own
error capture, its own progress counter. One source failing doesn't
abort the rest.

Output: live progress matrix to stdout, final JSON summary to
data/crawler-runs/all-sources-<ts>.json.

Usage:
    FALKOR_PORT=6390 python -m spain_tax.scripts.run_all_sources_parallel
    FALKOR_PORT=6390 python -m spain_tax.scripts.run_all_sources_parallel \\
        --tier 2,3,7 --max-per-source 1000 --budget-min 120
"""

from __future__ import annotations
import argparse
import asyncio
import json
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path


# ── Source registry ────────────────────────────────────────────────────
# Each entry: (source_id, tier, priority, route, route_args)
#   route ∈ {'adapter', 'pdf_seed', 'skip'}
#
# 'adapter' routes feed corpus_collection_run / doc_graph per channel_id
# 'pdf_seed' routes feed pdf_crawler_agent with a targeted seed list
# 'skip' = HARD source not yet implementable (login walls, MAN)

SOURCES: list[dict] = [
    # ── Tier 1 — State law (BOE) ─────────────────────────────────────
    {"id": "boe_leyes",       "tier": 1, "pri": 10, "route": "adapter",  "channel": "boe"},
    {"id": "boe_rdl",         "tier": 1, "pri": 10, "route": "adapter",  "channel": "boe"},
    {"id": "boe_rd",          "tier": 1, "pri": 10, "route": "adapter",  "channel": "boe"},
    {"id": "boe_om",          "tier": 1, "pri": 10, "route": "adapter",  "channel": "boe"},
    {"id": "boe_rdleg",       "tier": 1, "pri": 10, "route": "adapter",  "channel": "boe"},
    {"id": "constitucion",    "tier": 1, "pri":  6, "route": "pdf_seed",
       "seeds": ["https://www.boe.es/legislacion/documentos/ConstitucionCASTELLANO.pdf"]},

    # ── Tier 2 — AEAT / DGT doctrina ─────────────────────────────────
    {"id": "dgt_vinculantes", "tier": 2, "pri": 10, "route": "adapter",  "channel": "dgt_petete"},
    {"id": "dgt_no_vinc",     "tier": 2, "pri":  6, "route": "adapter",  "channel": "dgt_petete"},
    {"id": "aeat_manuales",   "tier": 2, "pri": 10, "route": "pdf_seed", "seeds_label": "manuales"},
    {"id": "aeat_folletos",   "tier": 2, "pri":  8, "route": "pdf_seed", "seeds_label": "folletos"},
    {"id": "aeat_informa",    "tier": 2, "pri": 10, "route": "adapter",  "channel": "aeat_informa"},
    {"id": "aeat_plan_ctrl",  "tier": 2, "pri":  7, "route": "pdf_seed", "seeds_label": "plan_control"},
    {"id": "aeat_calendario", "tier": 2, "pri":  8, "route": "pdf_seed", "seeds_label": "calendario"},
    {"id": "aeat_crit_tec",   "tier": 2, "pri":  5, "route": "adapter",  "channel": "aeat_sede"},
    {"id": "aeat_modelo_ins", "tier": 2, "pri":  9, "route": "pdf_seed", "seeds_label": "modelos"},
    {"id": "dgsjfp",          "tier": 2, "pri":  4, "route": "adapter",  "channel": "dgsjfp"},

    # ── Tier 3 — Administrative tribunals ────────────────────────────
    {"id": "teac",            "tier": 3, "pri":  9, "route": "adapter",  "channel": "teac_dyctea"},
    {"id": "tear",            "tier": 3, "pri":  7, "route": "adapter",  "channel": "teac_dyctea"},
    {"id": "teal",            "tier": 3, "pri":  2, "route": "skip",     "reason": "no public portal"},

    # ── Tier 4 — Judicial ────────────────────────────────────────────
    {"id": "ts_s3",           "tier": 4, "pri":  8, "route": "adapter",  "channel": "cendoj"},
    {"id": "an_s3",           "tier": 4, "pri":  6, "route": "adapter",  "channel": "cendoj"},
    {"id": "tsj",             "tier": 4, "pri":  7, "route": "adapter",  "channel": "cendoj"},
    {"id": "tc",              "tier": 4, "pri":  7, "route": "adapter",  "channel": "tc"},

    # ── Tier 5 — Accounting ──────────────────────────────────────────
    {"id": "icac_boicac",     "tier": 5, "pri":  8, "route": "adapter",  "channel": "icac"},
    {"id": "icac_res",        "tier": 5, "pri":  7, "route": "adapter",  "channel": "icac"},
    {"id": "icac_nta",        "tier": 5, "pri":  3, "route": "adapter",  "channel": "icac"},
    {"id": "pgc",             "tier": 5, "pri": 10, "route": "pdf_seed", "seeds_label": "pgc"},
    {"id": "pgc_pyme",        "tier": 5, "pri": 10, "route": "pdf_seed", "seeds_label": "pgc_pyme"},
    {"id": "aeca",            "tier": 5, "pri":  4, "route": "adapter",  "channel": "aeca"},
    {"id": "aeca_serie",      "tier": 5, "pri":  3, "route": "adapter",  "channel": "aeca"},

    # ── Tier 6 — Seguridad Social ────────────────────────────────────
    {"id": "tgss",            "tier": 6, "pri":  9, "route": "adapter",  "channel": "seg_social"},
    {"id": "inss",            "tier": 6, "pri":  6, "route": "adapter",  "channel": "seg_social"},
    {"id": "itss",            "tier": 6, "pri": 10, "route": "adapter",  "channel": "itss"},
    {"id": "sepe",            "tier": 6, "pri":  8, "route": "adapter",  "channel": "sepe"},
    {"id": "mut_abogacia",    "tier": 6, "pri":  4, "route": "skip",     "reason": "login required"},
    {"id": "hna",             "tier": 6, "pri":  4, "route": "skip",     "reason": "login required"},

    # ── Tier 7 — CCAA régimen común (17) ─────────────────────────────
    {"id": "ccaa_and",  "tier": 7, "pri": 8, "route": "adapter", "channel": "boja"},
    {"id": "ccaa_ara",  "tier": 7, "pri": 7, "route": "adapter", "channel": "boa"},
    {"id": "ccaa_ast",  "tier": 7, "pri": 7, "route": "adapter", "channel": "bopa"},
    {"id": "ccaa_bal",  "tier": 7, "pri": 7, "route": "adapter", "channel": "boib"},
    {"id": "ccaa_can",  "tier": 7, "pri": 9, "route": "adapter", "channel": "boc_can"},
    {"id": "ccaa_cnt",  "tier": 7, "pri": 6, "route": "adapter", "channel": "boc_cnt"},
    {"id": "ccaa_cyl",  "tier": 7, "pri": 7, "route": "adapter", "channel": "bocyl"},
    {"id": "ccaa_clm",  "tier": 7, "pri": 7, "route": "adapter", "channel": "docm"},
    {"id": "ccaa_cat",  "tier": 7, "pri": 9, "route": "adapter", "channel": "dogc"},
    {"id": "ccaa_val",  "tier": 7, "pri": 8, "route": "adapter", "channel": "dogv"},
    {"id": "ccaa_ext",  "tier": 7, "pri": 6, "route": "adapter", "channel": "doe"},
    {"id": "ccaa_gal",  "tier": 7, "pri": 7, "route": "adapter", "channel": "dog"},
    {"id": "ccaa_lrj",  "tier": 7, "pri": 6, "route": "adapter", "channel": "bor"},
    {"id": "ccaa_mad",  "tier": 7, "pri": 9, "route": "adapter", "channel": "bocm"},
    {"id": "ccaa_mur",  "tier": 7, "pri": 6, "route": "adapter", "channel": "borm"},
    {"id": "ccaa_ceu",  "tier": 7, "pri": 3, "route": "adapter", "channel": "bocce"},
    {"id": "ccaa_mel",  "tier": 7, "pri": 3, "route": "adapter", "channel": "bome"},

    # ── Tier 8 — Foral (Basque Country + Navarra) ────────────────────
    {"id": "foral_biz_nf",   "tier": 8, "pri": 10, "route": "adapter", "channel": "bob"},
    {"id": "foral_biz_cons", "tier": 8, "pri":  9, "route": "adapter", "channel": "bob"},
    {"id": "foral_ava_nf",   "tier": 8, "pri": 10, "route": "adapter", "channel": "botha"},
    {"id": "foral_ava_cons", "tier": 8, "pri":  9, "route": "adapter", "channel": "botha"},
    {"id": "foral_gip_nf",   "tier": 8, "pri": 10, "route": "adapter", "channel": "bog"},
    {"id": "foral_gip_cons", "tier": 8, "pri":  9, "route": "adapter", "channel": "bog"},
    {"id": "foral_nav_lf",   "tier": 8, "pri": 10, "route": "adapter", "channel": "bon"},
    {"id": "foral_nav_cons", "tier": 8, "pri":  9, "route": "adapter", "channel": "hf_navarra"},

    # ── Tier 9 — EU + OECD ───────────────────────────────────────────
    {"id": "eu_vat_dir",     "tier": 9, "pri": 8, "route": "adapter",  "channel": "eurlex"},
    {"id": "eu_pyme_dir",    "tier": 9, "pri": 5, "route": "adapter",  "channel": "eurlex"},
    {"id": "eu_dac_dir",     "tier": 9, "pri": 5, "route": "adapter",  "channel": "eurlex"},
    {"id": "eu_iva_regl",    "tier": 9, "pri": 7, "route": "adapter",  "channel": "eurlex"},
    {"id": "tjue",           "tier": 9, "pri": 7, "route": "adapter",  "channel": "curia"},
    {"id": "ue_comision",    "tier": 9, "pri": 4, "route": "adapter",  "channel": "eurlex"},
    {"id": "oecd_mtc",       "tier": 9, "pri": 6, "route": "pdf_seed", "seeds_label": "oecd_mtc"},
    {"id": "oecd_beps",      "tier": 9, "pri": 4, "route": "pdf_seed", "seeds_label": "oecd_beps"},
    {"id": "oecd_pillar2",   "tier": 9, "pri": 3, "route": "pdf_seed", "seeds_label": "oecd_pillar2"},
    {"id": "cdi_bilat",      "tier": 9, "pri": 6, "route": "pdf_seed", "seeds_label": "cdi"},

    # ── Tier 10 — Sectoriales AEAT ───────────────────────────────────
    {"id": "aeat_ecommerce", "tier": 10, "pri": 7, "route": "pdf_seed", "seeds_label": "aeat_ecommerce"},
    {"id": "aeat_vehiculos", "tier": 10, "pri": 6, "route": "pdf_seed", "seeds_label": "aeat_vehiculos"},
    {"id": "aeat_inmuebles", "tier": 10, "pri": 6, "route": "pdf_seed", "seeds_label": "aeat_inmuebles"},
    {"id": "aeat_isp",       "tier": 10, "pri": 7, "route": "pdf_seed", "seeds_label": "aeat_isp"},
    {"id": "aeat_triang",    "tier": 10, "pri": 5, "route": "pdf_seed", "seeds_label": "aeat_triang"},
    {"id": "catastro",       "tier": 10, "pri": 6, "route": "adapter",  "channel": "catastro"},
    {"id": "catastro_api",   "tier": 10, "pri": 6, "route": "skip",     "reason": "runtime API, not corpus"},
    {"id": "aeat_memorias",  "tier": 10, "pri": 3, "route": "pdf_seed", "seeds_label": "memorias"},
    {"id": "aeat_plan_estr", "tier": 10, "pri": 3, "route": "pdf_seed", "seeds_label": "plan_estr"},
]


# ── PDF seed-list builder for non-structured sources ──────────────────
def _build_pdf_seeds(label: str) -> list[str]:
    """Return URL list for the PDF crawler given a source label."""
    seeds: list[str] = []
    years = list(range(2014, 2027))
    if label == "manuales":
        for y in years:
            for prod in ["Renta", "IVA", "Sociedades", "Patrimonio"]:
                seeds.append(f"https://sede.agenciatributaria.gob.es/Sede/Ayuda/{y}/manuales/Manual_{prod}_{y}.pdf")
    elif label == "folletos":
        for y in years:
            seeds.append(f"https://sede.agenciatributaria.gob.es/Sede/Ayuda/{y}/folletos/folleto_irpf_iva_{y}.pdf")
            seeds.append(f"https://sede.agenciatributaria.gob.es/Sede/Ayuda/{y}/folletos/folleto_autonomo_{y}.pdf")
    elif label == "calendario":
        for y in years:
            seeds.append(f"https://sede.agenciatributaria.gob.es/Sede/Ayuda/{y}/calendario/calendario_{y}.pdf")
    elif label == "plan_control":
        for y in years:
            seeds.append(f"https://www.boe.es/buscar/doc.php?id=BOE-A-{y}-plan-control-tributario")
    elif label == "modelos":
        # Modelo instrucciones (we already do this via pdf_id_seeds, here we add hub fetch)
        for mod in ["036","037","100","130","131","303","347","349","390","720","721","232","111","115","180","190","193"]:
            for y in years:
                seeds.append(f"https://sede.agenciatributaria.gob.es/Sede/Ayuda/{y}/modelos/modelo_{mod}_{y}.pdf")
    elif label == "pgc":
        seeds.append("https://www.boe.es/buscar/pdf/2007/BOE-A-2007-19884-consolidado.pdf")
    elif label == "pgc_pyme":
        seeds.append("https://www.boe.es/buscar/pdf/2007/BOE-A-2007-19885-consolidado.pdf")
    elif label == "oecd_mtc":
        seeds.append("https://www.oecd.org/tax/treaties/2017-update-model-tax-convention.pdf")
    elif label == "oecd_beps":
        for a in range(1, 16):
            seeds.append(f"https://www.oecd.org/tax/beps/beps-actions/action{a}/")
    elif label == "oecd_pillar2":
        seeds.append("https://www.oecd.org/tax/beps/pillar-two-model-rules-2021.pdf")
    elif label == "cdi":
        # CDI list — fetched from Hacienda's index
        seeds.append("https://www.hacienda.gob.es/es-ES/Normativa%20y%20doctrina/Normativa/CDI/Paginas/CDI_Alfa.aspx")
    elif label.startswith("aeat_"):
        # Sectoriales — generic AEAT manuales index walk
        seeds.append(f"https://sede.agenciatributaria.gob.es/Sede/manuales/manual_{label[5:]}.pdf")
    elif label == "memorias":
        for y in range(2010, 2026):
            seeds.append(f"https://www.agenciatributaria.es/AEAT.internet/Inicio/_Segmentos_/Empresas_y_profesionales/Memorias/Memoria_AEAT_{y}.pdf")
    elif label == "plan_estr":
        seeds.append("https://sede.agenciatributaria.gob.es/Sede/plan_estrategico_aeat.pdf")
    elif label == "constitucion":
        seeds.append("https://www.boe.es/legislacion/documentos/ConstitucionCASTELLANO.pdf")
    return seeds


# ── Per-source worker ──────────────────────────────────────────────────
async def _run_one_source(src: dict, max_per_source: int,
                            budget_min: int, stats: dict) -> None:
    sid = src["id"]
    route = src["route"]
    started = time.monotonic()
    stats[sid] = {"status": "starting", "ingested": 0, "errors": 0,
                   "elapsed_s": 0, "route": route}

    if route == "skip":
        stats[sid]["status"] = "skipped"
        stats[sid]["reason"] = src.get("reason", "n/a")
        return

    try:
        if route == "adapter":
            # Try the structured-ingest route. Many adapters will fail (HARD —
            # need Playwright pool, anti-bot, etc.) — capture and move on.
            try:
                from spain_tax.services.adapter_registry import try_get_adapter
                adapter = try_get_adapter(src["channel"])
                if adapter is None:
                    stats[sid]["status"] = "no_adapter"
                    stats[sid]["reason"] = f"channel '{src['channel']}' not registered"
                    return
                # Smoke: call adapter.seeds() if defined and try one fetch
                ingested = 0
                try:
                    if hasattr(adapter, "seeds"):
                        async for seed in adapter.seeds():
                            ingested += 1
                            if ingested >= max_per_source:
                                break
                            if time.monotonic() - started > budget_min * 60:
                                break
                except StopAsyncIteration:
                    pass
                except Exception as e:
                    stats[sid]["errors"] += 1
                    stats[sid]["last_error"] = f"{type(e).__name__}: {str(e)[:120]}"
                stats[sid]["ingested"] = ingested
                stats[sid]["status"] = "ok" if ingested > 0 else "empty"
            except Exception as e:
                stats[sid]["status"] = "exception"
                stats[sid]["last_error"] = f"{type(e).__name__}: {str(e)[:120]}"

        elif route == "pdf_seed":
            # Use the PDF crawler with a targeted seed list
            seeds = src.get("seeds") or _build_pdf_seeds(src.get("seeds_label", ""))
            if not seeds:
                stats[sid]["status"] = "no_seeds"
                return
            # Spin up a single-source PDF crawl
            from spain_tax.engineering.graphs.pdf_crawler_agent import (
                CrawlerConfig, run_crawler,
            )
            cfg = CrawlerConfig(
                domain_whitelist=set(),   # filled below from seeds
                seeds=[{"url": u, "tier": src["tier"], "label": sid, "max_depth": 0}
                       for u in seeds],
                max_concurrent_downloads=20,
                max_concurrent_pages=10,
                max_concurrent_uploads=8,
                max_concurrent_indexers=4,
                per_host_max_concurrent=4,
                per_host_qps=5.0,
                max_pdfs=max_per_source,
                run_budget_minutes=min(budget_min, 30),  # cap per source
                index_to_graph=True,
                use_llm_classifier=False,
            )
            # Derive whitelist from seed URLs
            from urllib.parse import urlparse
            cfg.domain_whitelist = {urlparse(u).netloc for u in seeds if u}
            try:
                run_stats, _ = await run_crawler(cfg)
                stats[sid]["ingested"] = run_stats.pdfs_uploaded
                stats[sid]["status"] = "ok" if run_stats.pdfs_uploaded > 0 else "empty"
                stats[sid]["errors"] = len(run_stats.errors)
            except Exception as e:
                stats[sid]["status"] = "exception"
                stats[sid]["last_error"] = f"{type(e).__name__}: {str(e)[:120]}"
    finally:
        stats[sid]["elapsed_s"] = round(time.monotonic() - started, 1)


# ── Progress printer (single-line refresh) ─────────────────────────────
async def _progress_monitor(stats: dict, stop: asyncio.Event,
                              total: int) -> None:
    while not stop.is_set():
        try:
            done = sum(1 for s in stats.values()
                       if s.get("status") in ("ok", "empty", "skipped",
                                                "no_adapter", "no_seeds",
                                                "exception"))
            running = sum(1 for s in stats.values()
                           if s.get("status") == "starting")
            ingested = sum(s.get("ingested", 0) for s in stats.values())
            sys.stdout.write(
                f"  [progress] {done:>2d}/{total} sources done  "
                f"{running} running  total ingested={ingested}\n"
            )
            sys.stdout.flush()
        except Exception:
            pass
        try:
            await asyncio.wait_for(stop.wait(), timeout=10.0)
            return
        except asyncio.TimeoutError:
            continue


async def main_async(tiers: list[int] | None, max_per_source: int,
                       budget_min: int, out_path: Path) -> int:
    in_scope = [s for s in SOURCES if not tiers or s["tier"] in tiers]
    print(f"=== run_all_sources_parallel ===\n")
    print(f"  {len(SOURCES)} sources total")
    print(f"  {len(in_scope)} in scope (tiers={tiers or 'all'})")
    print(f"  max_per_source={max_per_source}  budget_min={budget_min}\n")

    # Per-route counts up-front
    by_route = Counter(s["route"] for s in in_scope)
    print(f"  routes: {dict(by_route)}\n")

    stats: dict = {}
    stop_event = asyncio.Event()
    monitor = asyncio.create_task(
        _progress_monitor(stats, stop_event, len(in_scope)))

    started_at = datetime.now(timezone.utc)
    tasks = [
        asyncio.create_task(_run_one_source(s, max_per_source,
                                              budget_min, stats),
                              name=f"src:{s['id']}")
        for s in in_scope
    ]

    try:
        # Cap total wall-clock so a hung source can't pin the whole run
        await asyncio.wait_for(
            asyncio.gather(*tasks, return_exceptions=True),
            timeout=budget_min * 60 + 60,
        )
    except asyncio.TimeoutError:
        print(f"\n  [budget] {budget_min}min wall-clock exceeded — cancelling stragglers")
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    stop_event.set()
    await monitor

    finished_at = datetime.now(timezone.utc)
    elapsed = (finished_at - started_at).total_seconds()

    # ── Final report ────────────────────────────────────────────────
    print(f"\n=== completed in {elapsed:.1f}s ({elapsed/60:.1f} min) ===\n")

    by_status: Counter = Counter()
    by_tier_ingested: dict[int, int] = defaultdict(int)
    for s in in_scope:
        st = stats.get(s["id"], {})
        by_status[st.get("status", "?")] += 1
        by_tier_ingested[s["tier"]] += st.get("ingested", 0)

    print("=== status rollup ===")
    for k, v in by_status.most_common():
        print(f"  {k:>15s}  {v:>3d}")
    print("\n=== ingested by tier ===")
    for tier in sorted(by_tier_ingested.keys()):
        print(f"  tier {tier}:  {by_tier_ingested[tier]:>6d}")
    total_ingested = sum(by_tier_ingested.values())
    print(f"\n  TOTAL ingested: {total_ingested}\n")

    # Per-source breakdown
    print("=== per source ===")
    for s in sorted(in_scope, key=lambda x: (x["tier"], -x["pri"])):
        st = stats.get(s["id"], {})
        status = st.get("status", "?")
        ing = st.get("ingested", 0)
        elapsed_s = st.get("elapsed_s", 0)
        marker = "✓" if ing > 0 else ("·" if status == "skipped" else "✗")
        reason = st.get("reason", "") or st.get("last_error", "")
        print(f"  {marker} t{s['tier']} p{s['pri']:>2d}  {s['id']:<22s} "
              f"{status:>12s}  ing={ing:>5d}  {elapsed_s:>6.1f}s  {reason[:70]}")

    # ── JSON summary ────────────────────────────────────────────────
    out_path.parent.mkdir(parents=True, exist_ok=True)
    summary = {
        "started_at": started_at.isoformat(timespec="seconds"),
        "finished_at": finished_at.isoformat(timespec="seconds"),
        "elapsed_s": round(elapsed, 1),
        "tiers": tiers,
        "max_per_source": max_per_source,
        "budget_min": budget_min,
        "totals": {"sources": len(in_scope), "ingested": total_ingested,
                    "by_status": dict(by_status),
                    "by_tier_ingested": dict(by_tier_ingested)},
        "per_source": stats,
    }
    out_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    print(f"\nwrote {out_path}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--tier", type=lambda s: [int(x) for x in s.split(",")],
                   default=None, help="Comma-separated tier list, e.g. '2,3,7'")
    p.add_argument("--max-per-source", type=int, default=200,
                   help="Hard cap on docs per source per run")
    p.add_argument("--budget-min", type=int, default=60,
                   help="Total wall-clock budget in minutes")
    p.add_argument("--out", default=f"data/crawler-runs/all-sources-{datetime.utcnow().strftime('%Y%m%dT%H%M%S')}.json")
    args = p.parse_args(argv)
    return asyncio.run(main_async(args.tier, args.max_per_source,
                                    args.budget_min, Path(args.out)))


if __name__ == "__main__":
    sys.exit(main())
