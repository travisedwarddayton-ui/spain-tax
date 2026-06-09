"""Cross-encoder reranking with Qwen3-Reranker (stage 2 of retrieval).

The bi-encoder (Qwen3-Embedding) gives a fast but uncalibrated cosine
(~0.5-0.7 for real matches). The reranker reads query+document TOGETHER with
full cross-attention and emits a calibrated P(relevant) — ~0.9+ for a true
match, ~0.05 for a miss. Pipeline:

    query → embed_query → vector_topk(N=50)   ← fast recall, moderate cosine
          → rerank(query, candidates)          ← sharp, trustworthy score
          → top-k

Qwen3-Reranker is a causal LM judged on a single yes/no token: the relevance
score is softmax over the "yes"/"no" logits at the final position.

Runs on GPU (default Qwen3-Reranker-0.6B — ~1.5 GB, cached on the NVMe; set
RERANK_MODEL to use 4B/8B). GPU access serialised via a semaphore.
"""

from __future__ import annotations
import asyncio
import os
from typing import Optional

_MODEL = None
_TOK = None
_YES_ID: Optional[int] = None
_NO_ID: Optional[int] = None
_GPU_SEM = asyncio.Semaphore(1)

RERANK_MODEL = os.environ.get("RERANK_MODEL", "Qwen/Qwen3-Reranker-0.6B")
RERANK_MAX_LEN = int(os.environ.get("RERANK_MAX_LEN", "2048"))
RERANK_BATCH = int(os.environ.get("RERANK_BATCH", "8"))

_PREFIX = (
    "<|im_start|>system\nJudge whether the Document meets the requirements based "
    'on the Query and the Instruct provided. Note that the answer can only be '
    '"yes" or "no".<|im_end|>\n<|im_start|>user\n'
)
_SUFFIX = "<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"
_DEFAULT_INSTRUCT = (
    "Dada una pregunta fiscal o contable de un autónomo o asesor en España, "
    "juzga si el pasaje del documento responde a la pregunta."
)


def _load():
    global _MODEL, _TOK, _YES_ID, _NO_ID
    if _MODEL is not None:
        return _MODEL, _TOK, _YES_ID, _NO_ID
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

    _TOK = AutoTokenizer.from_pretrained(RERANK_MODEL, padding_side="left")
    _MODEL = AutoModelForCausalLM.from_pretrained(
        RERANK_MODEL, torch_dtype=torch.float16
    ).to("cuda").eval()
    _YES_ID = _TOK.convert_tokens_to_ids("yes")
    _NO_ID = _TOK.convert_tokens_to_ids("no")
    return _MODEL, _TOK, _YES_ID, _NO_ID


def _format(query: str, doc: str, instruction: str) -> str:
    return _PREFIX + f"<Instruct>: {instruction}\n<Query>: {query}\n<Document>: {doc}" + _SUFFIX


async def rerank(
    query: str,
    docs: list[str],
    instruction: str = _DEFAULT_INSTRUCT,
) -> list[float]:
    """Return P(relevant) in [0,1] for each doc, aligned to `docs`."""
    if not docs:
        return []

    def _run() -> list[float]:
        import torch
        model, tok, yes_id, no_id = _load()
        prompts = [_format(query, d, instruction) for d in docs]
        scores: list[float] = []
        with torch.no_grad():
            for i in range(0, len(prompts), RERANK_BATCH):
                batch = prompts[i:i + RERANK_BATCH]
                enc = tok(batch, return_tensors="pt", padding=True,
                          truncation=True, max_length=RERANK_MAX_LEN).to("cuda")
                last = model(**enc).logits[:, -1, :]
                yn = torch.stack([last[:, no_id], last[:, yes_id]], dim=1)
                p_yes = torch.softmax(yn.float(), dim=1)[:, 1]
                scores.extend(p_yes.tolist())
                del enc, last, yn, p_yes
        # release the activation workspace so a co-resident generation model fits
        torch.cuda.empty_cache()
        return scores

    async with _GPU_SEM:
        return await asyncio.to_thread(_run)


async def rerank_topk(
    query: str,
    candidates: list[dict],
    text_key: str = "body_md",
    k: int = 5,
    instruction: str = _DEFAULT_INSTRUCT,
) -> list[dict]:
    """Rerank candidate dicts; return top-k with a `rerank_score` field added,
    sorted descending."""
    if not candidates:
        return []
    scores = await rerank(query, [c.get(text_key, "") for c in candidates], instruction)
    for c, s in zip(candidates, scores):
        c["rerank_score"] = round(float(s), 4)
    return sorted(candidates, key=lambda c: c["rerank_score"], reverse=True)[:k]
