"""Small-to-big PDF ETL.

For every :PdfDoc:
  1. extract full text (pdfminer)
  2. PARENT split → ~16 KB :PdfChunk blocks (stored text, NO vector) — the
     context unit the retriever returns to the LLM ("information fit").
  3. SUB split → structure-aware ~512-token :PdfSubChunk units (services.chunking),
     each embedded WITH a contextual prefix → one 4096-d Qwen3-Embedding-8B
     vector — the unit the retriever RANKS on (high cosine).
  4. :PdfDoc -[:HAS_CHUNK]-> :PdfChunk <-[:PART_OF]- :PdfSubChunk

Why: a single vector over 16 KB averages ~8 subtopics → diluted (~0.43).
~512-token focused sub-chunks let genuine matches reach ~0.75-0.80, while the
16 KB parent preserves full context for synthesis. See services/chunking.py.

Usage:
    FALKOR_PORT=6390 EMBED_DIM=4096 python -m spain_tax.scripts.etl_pdf_chunks
    ...  --limit 3        # smoke
    ...  --reindex        # re-do PDFs that already have chunks
"""

from __future__ import annotations
import argparse
import asyncio
import sys
import time
from io import BytesIO

PARENT_CHARS = 16_384        # 16 KB parent context block
SUB_TARGET_TOKENS = 512      # focused embedding unit
SUB_OVERLAP_TOKENS = 64
EMBED_BATCH = 16             # sub-chunks per GPU encode call (512 tok each → safe)
EXTRACT_MAX_PAGES = 800


def parent_split(text: str, target: int = PARENT_CHARS) -> list[str]:
    """Pack paragraphs into ~16 KB parent blocks (boundary-aware)."""
    import re
    text = (text or "").strip()
    if not text:
        return []
    paras = re.split(r"\n\s*\n", text)
    blocks, cur = [], ""
    for p in paras:
        p = p.strip()
        if not p:
            continue
        if len(p) > target:
            if cur:
                blocks.append(cur); cur = ""
            for i in range(0, len(p), target):
                blocks.append(p[i:i + target])
            continue
        if len(cur) + len(p) + 2 <= target:
            cur = (cur + "\n\n" + p) if cur else p
        else:
            blocks.append(cur); cur = p
    if cur:
        blocks.append(cur)
    return blocks


def _section_hint(text: str) -> str:
    for line in text.splitlines():
        line = line.strip()
        if line:
            return line[:120]
    return ""


def _extract_sync(body: bytes) -> str:
    try:
        from pdfminer.high_level import extract_text as _xt
        return _xt(BytesIO(body), maxpages=EXTRACT_MAX_PAGES) or ""
    except Exception:
        return ""


async def main_async(reindex: bool, limit: int | None) -> int:
    from spain_tax.services.falkor import query_corpus
    from spain_tax.services import storage_gcs
    from spain_tax.services.embeddings import embed_batch, LAW_MODEL, EMBED_DIM
    from spain_tax.services.chunking import split_structure_aware, contextual_prefix, clean_text

    print(f"=== etl_pdf_chunks (small-to-big) — model={LAW_MODEL} dim={EMBED_DIM} "
          f"parent={PARENT_CHARS}B sub={SUB_TARGET_TOKENS}tok ===\n")

    where = "WHERE coalesce(p.body_chars,0) > 0 AND p.gs_uri STARTS WITH 'file://'"
    if not reindex:
        where += " AND NOT (p)-[:HAS_CHUNK]->(:PdfChunk)"
    q = f"MATCH (p:PdfDoc) {where} RETURN p.sha256 AS sha, p.gs_uri AS uri, p.filename AS fn"
    if limit:
        q += f" LIMIT {int(limit)}"
    rows = await query_corpus(q)
    print(f"  {len(rows)} PdfDoc(s) to process\n")

    started = time.monotonic()
    n_parents = n_subs = n_vec = done_docs = 0
    for r in rows:
        sha, uri = r["sha"], r["uri"]
        doc_title = clean_text(str(r["fn"] or "")).replace(".pdf", "").replace("_", " ")[:120]
        body = await storage_gcs.get_blob_bytes(uri)
        if not body:
            continue
        text = await asyncio.to_thread(_extract_sync, body)
        parents = parent_split(text)
        if not parents:
            continue

        for pi, ptext in enumerate(parents):
            parent_id = f"{sha}:{pi}"
            await query_corpus(
                """MERGE (c:PdfChunk {chunk_id:$cid})
                   SET c.sha256=$sha, c.seq=$seq, c.body_md=$body, c.body_chars=$chars
                   WITH c MATCH (p:PdfDoc {sha256:$sha}) MERGE (p)-[:HAS_CHUNK]->(c)""",
                {"cid": parent_id, "sha": sha, "seq": pi, "body": ptext, "chars": len(ptext)},
            )
            n_parents += 1

            subs = split_structure_aware(ptext, SUB_TARGET_TOKENS, SUB_OVERLAP_TOKENS)
            if not subs:
                continue
            section = _section_hint(ptext)
            # embed the CONTEXTUAL-prefixed text; store the CLEAN body
            embed_inputs = [contextual_prefix(s, doc_title, section) for s in subs]
            vecs: list = []
            for j in range(0, len(embed_inputs), EMBED_BATCH):
                vecs.extend(await embed_batch(embed_inputs[j:j + EMBED_BATCH]))

            for si, (sub, vec) in enumerate(zip(subs, vecs)):
                params = {"sid": f"{parent_id}:{si}", "pid": parent_id, "sha": sha,
                          "seq": si, "body": sub, "chars": len(sub)}
                if vec is not None:
                    vset = (", s.embedding_law=vecf32($vec), s.embed_status='done', "
                            "s.embedding_dim=$dim, s.embedding_model=$model")
                    params.update(vec=list(vec), dim=len(vec), model=LAW_MODEL)
                    n_vec += 1
                else:
                    vset = ", s.embed_status='embed_failed'"
                await query_corpus(
                    f"""MERGE (s:PdfSubChunk {{subchunk_id:$sid}})
                        SET s.chunk_id=$pid, s.sha256=$sha, s.seq=$seq,
                            s.body_md=$body, s.body_chars=$chars{vset}
                        WITH s MATCH (c:PdfChunk {{chunk_id:$pid}})
                        MERGE (s)-[:PART_OF]->(c)""",
                    params,
                )
                n_subs += 1

        done_docs += 1
        if done_docs % 10 == 0 or done_docs == len(rows):
            rate = n_subs / max(time.monotonic() - started, 1e-3)
            print(f"  [{done_docs}/{len(rows)}] {doc_title[:34]:34s} "
                  f"parents={n_parents} subs={n_subs} vec={n_vec}  ({rate:.0f} sub/s)", flush=True)

    dt = time.monotonic() - started
    print(f"\n=== done: {n_parents} :PdfChunk parents, {n_subs} :PdfSubChunk "
          f"({n_vec} with 4096-d vectors) from {done_docs} PDFs in {dt:.0f}s ===")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--reindex", action="store_true")
    p.add_argument("--limit", type=int, default=None)
    args = p.parse_args(argv)
    return asyncio.run(main_async(args.reindex, args.limit))


if __name__ == "__main__":
    sys.exit(main())
