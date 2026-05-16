# DEC-0001: BOE crawl uses /buscar/act.php, not /diario_boe/xml.php

**Date:** 2026-05-15
**Status:** accepted

## Context

The reference BOE adapter was originally pointed at `/diario_boe/xml.php?id=BOE-A-…`,
which returns the consolidated text in BOE's XML envelope (with structured
`<metadatos>` blocks).

The first end-to-end smoke fetch (LIRPF, BOE-A-2006-20764) was blocked by
`robots.txt`. Inspection of `https://www.boe.es/robots.txt` revealed:

    Disallow: /diario_boe/xml.php?

for `User-agent: *`. The XML endpoint is **explicitly disallowed** for any
crawler that respects robots.txt — which our fetcher does
(`feedback_no_login_loops`-adjacent: don't paper over consent signals).

## Decision

The BOE adapter — and the smoke / sweep scripts — fetch consolidated text via:

    https://www.boe.es/buscar/act.php?id={BOE-A-…}

This endpoint:

- Is **not** in BOE's robots.txt disallow list.
- Returns the same consolidated text in HTML form (`#textoxslt`).
- Carries the full title (which encodes the rango), `analisis.referencias`
  links, and the same body content the XML endpoint exposes.
- Is the documented public-facing surface for end users.

The XML endpoint constants remain in `BOEAdapter` for documentation but are
never crawled.

## Consequences

- The HTML parser (`_parse_html`) is now the primary code path; the XML
  parser remains for future use if BOE ever permits it (e.g. via an
  authenticated open-data agreement).
- Title-derived metadata (rango, num/year, fecha) replaces the `<metadatos>`
  XML extraction. See DEC-0002 for the canonical_id implications.
- Audit trail in `:FetchEvent` retains the original blocked attempt
  (`blocked_robots_txt: true`), so the decision is traceable in the graph.

## Verification

`scripts/sweep_boe_seeds.py` — 22/22 BOE tax-law seeds parse and upsert
into FalkorDB cleanly via `act.php`. No robots.txt blocks.
