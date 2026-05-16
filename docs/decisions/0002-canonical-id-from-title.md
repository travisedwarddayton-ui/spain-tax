# DEC-0002: canonical_id derives from norm title (Ley X/YYYY), not BOE-A serial

**Date:** 2026-05-15
**Status:** accepted
**Supersedes:** the implicit "BOE-A serial as canonical_id" v0.1 convention.

## Context

`BOEAdapter.doc_id()` was minting canonical_ids from the BOE-A publication
serial: `BOE-A-2006-20764` (LIRPF) → `ES.LEY.20764.2006`.

The lever and PGC seed YAMLs reference the **human-meaningful** convention
that legal practitioners use:

    grounded_in:
      - { id: "ES.LEY.35.2006.art.30.5.b", role: creates }   # ← Ley 35/2006

Under the old scheme, `MERGE … {canonical_id: 'ES.LEY.35.2006'}` matched
nothing (the corpus had `ES.LEY.20764.2006`). Result: 0 / 28 lever edges
and 0 / 32 PGC `[:DEDUCTIBLE_UNDER]` edges wired after the first sweep.

## Decision

`doc_id()` derives the canonical_id from the title's `X/YYYY` token (the
first one in the first 200 chars):

    "Ley 35/2006, de 28 de noviembre, …" → ES.LEY.35.2006
    "Real Decreto-ley 13/2010, …"        → ES.RDL.13.2010
    "Real Decreto Legislativo 5/2004, …" → ES.RDLEG.5.2004
    "Real Decreto 1514/2007, …"          → ES.RD.1514.2007
    "Orden EHA/3352/2007, …"             → ES.OM.3352.2007

Falls back to the BOE-A serial (`ES.RES.<serial>.<year>`) only when the
title carries no X/YYYY — typical for `Resolución de 11 de mayo de 2005, …`
which has no numeric series.

## Consequences

- Lever YAML references like `ES.LEY.35.2006.art.29` resolve to the parent
  Norm (`ES.LEY.35.2006`) directly via parent-norm fallback (DEC-0003).
- The BOE-A serial is no longer the primary key, but is preserved in
  `Norm.natural_id` and on every `:FetchEvent`.
- Two side-effects: (1) lever and PGC seeders saw 22 new edges wire on the
  next pass; (2) five mis-mapped seed BOE-A ids surfaced (DEC-adjacent) and
  were corrected.
- This format matches how Spanish tax practitioners cite norms in publications,
  consultas, and TEAC resolutions, so search-by-citation is now natural.

## Verification

`docker exec spain-tax-falkor redis-cli GRAPH.QUERY spain_tax_corpus 
"MATCH (l:Lever)-[:GROUNDED_IN]->(n:Norm {canonical_id:'ES.LEY.35.2006'}) RETURN l"` —
returns the 6 IRPF levers grounded in LIRPF, each carrying their precise
article-level reference in `r.ref_canonical_id`.
