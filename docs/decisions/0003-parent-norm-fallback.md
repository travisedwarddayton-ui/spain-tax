# DEC-0003: Lever / PGC edges fall back to parent Norm when article-Apartado isn't split

**Date:** 2026-05-15
**Status:** accepted

## Context

Lever and PGC seed YAMLs reference apartados at article precision:

    grounded_in:
      - { id: "ES.LEY.35.2006.art.30.5.b", role: creates }

But the v1 BOE adapter parses the consolidated text into a single `:Norm`
per BOE-A id — it does **not** split the body into per-article `:Apartado`
sub-nodes. That work is on the roadmap (`v1.1 article splitter`) but not
in scope for the foundational pass.

A strict-MERGE seeder skips the edge entirely when the precise apartado
target is missing. That left the graph with zero lever→norm edges after
the first BOE sweep — useless for the optimise pipeline, even though the
parent Norm (LIRPF) was already in the corpus.

## Decision

Both `seed_levers.py` and `seed_pgc.py` implement a `_resolve_target`
helper that:

1. Tries the exact canonical_id first.
2. If miss, walks the dotted path back, dropping the trailing segment
   each step, until a match is found or only `ES.<KIND>.<num>.<year>`
   remains:

       ES.LEY.35.2006.art.30.5.b   ← seed reference
       ES.LEY.35.2006.art.30.5     ← drop
       ES.LEY.35.2006.art.30       ← drop
       ES.LEY.35.2006              ← MATCH (parent Norm)

3. Records the original reference on the edge (`r.ref_canonical_id`) and
   tags the edge with `r.resolution = 'parent_norm_fallback'` so a future
   article-splitter run can rewire to the precise Apartado without losing
   the audit trail.

## Consequences

- **22 / 28 lever GROUNDED_IN edges wired** on the post-fix sweep
  (was 0 / 28).
- **32 / 32 PGC `[:DEDUCTIBLE_UNDER]` edges wired**.
- The 6 remaining lever skips name DGT consultas (`ES.DGT.V0123.2024`)
  and STS rulings (`ES.STS.4567.2018.S3`) that need their own adapter
  channels — not in scope for the BOE-only pass.
- Synthesizer answers carry both the resolved citation
  (`ES.LEY.35.2006`) **and** the precise reference (`art.30.5.b`) in a
  single edge, so the user can navigate to either depending on whether
  they want a quick anchor or article-level precision.

## When the article-splitter ships

Article-level :Apartado nodes will be MERGEd by canonical_id matching the
edges' `ref_canonical_id`. A migration script then atomically rewires the
fallback edges from parent → precise apartado. The `resolution` tag flips
from `'parent_norm_fallback'` to `'exact'`. No lever code changes needed.
