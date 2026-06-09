"""Local Qwen3-Embedding-8B — single multilingual model for the whole corpus.

Replaces the original Voyage law-2 + finance-2 dual setup (kept the
function signatures for callers' convenience). Why we switched:

  - voyage-law-2 was tuned on US/UK common-law English; on Spanish civil-law
    text (BOE / AEAT / ICAC) the domain advantage flattens to ~zero
  - Qwen3-Embedding-8B sits at the top of MTEB Multilingual including
    Spanish, beats every cloud option we'd otherwise pay for
  - Local inference satisfies `feedback_local_only` (no Spanish tax PDFs
    leave the box)
  - The same Qwen ecosystem powers our synthesis LLM — operational coherence

Implementation details:

  - Model is loaded LAZY — first embed call brings it into VRAM. After
    load, encode runs on GPU at ~70ms/doc batched.
  - Native dim is 4096; we Matryoshka-truncate to 1024 so the existing
    FalkorDB vector indexes (1024d, cosine) don't need re-creation.
  - Output is L2-normalized FP32 (FalkorDB's `vecf32` expects float32).
    No int8 quantization — at our corpus scale (~50K vectors) the storage
    delta is negligible vs the recall risk.
  - Dual API kept (`embed_text_dual`) — both vectors are now the SAME
    Qwen embedding, so the law/acc index pair both work for retrieval
    until callers migrate to the single-vector form.

ENV:
  EMBED_MODEL          override Hugging Face model id (default: Qwen/Qwen3-Embedding-8B)
  EMBED_DEVICE         cuda | cpu (default: auto)
  EMBED_DIM            target dim after Matryoshka truncation (default: 1024)
  EMBED_BATCH_SIZE     batch size per encode() call (default: 8)
"""

from __future__ import annotations
import asyncio
import os
from typing import Optional


EMBED_MODEL_ID = os.environ.get("EMBED_MODEL", "Qwen/Qwen3-Embedding-8B")
EMBED_DEVICE = os.environ.get("EMBED_DEVICE", "")            # "" → autodetect
EMBED_DIM = int(os.environ.get("EMBED_DIM", "1024"))
EMBED_BATCH_SIZE = int(os.environ.get("EMBED_BATCH_SIZE", "8"))

# Legacy compatibility — callers reference these.
LAW_MODEL = EMBED_MODEL_ID
ACC_MODEL = EMBED_MODEL_ID
DIM = EMBED_DIM
MAX_CHARS_PER_CHUNK = 30_000
BATCH_SIZE = EMBED_BATCH_SIZE

_MODEL = None                # SentenceTransformer instance
_MODEL_LOCK = asyncio.Lock()
# PyTorch GPU operations are NOT thread-safe across concurrent encode() calls
# on a single shared model — concurrent calls cause CUDA stream contention,
# OOM on activation memory, and silent encode failures. We serialize all GPU
# access through this semaphore. Producer threads (pdfminer extraction etc.)
# stay parallel; only the encode call queues. With ~70ms per encode on the
# 4090, this caps at ~14 enc/sec which still vastly outpaces pdfminer.
_GPU_SEM = asyncio.Semaphore(1)


def _truncate(text: str) -> str:
    return text[:MAX_CHARS_PER_CHUNK] if len(text) > MAX_CHARS_PER_CHUNK else text


def _device() -> str:
    if EMBED_DEVICE:
        return EMBED_DEVICE
    try:
        import torch
        return "cuda" if torch.cuda.is_available() else "cpu"
    except Exception:
        return "cpu"


async def _get_model():
    """Lazy-load the SentenceTransformer once per process.

    First call pays the ~25s load cost; every subsequent call is instant
    because the global is reused.
    """
    global _MODEL
    if _MODEL is not None:
        return _MODEL

    async with _MODEL_LOCK:
        if _MODEL is not None:
            return _MODEL

        def _load():
            try:
                import torch
                from sentence_transformers import SentenceTransformer
            except Exception as e:
                raise RuntimeError(f"sentence_transformers/torch not installed: {e}")
            dev = _device()
            kwargs = {}
            if dev == "cuda":
                kwargs["torch_dtype"] = torch.float16
            return SentenceTransformer(EMBED_MODEL_ID, device=dev, model_kwargs=kwargs)

        _MODEL = await asyncio.to_thread(_load)
    return _MODEL


def _matryoshka(vec) -> list[float]:
    """Truncate native 4096-d vector to EMBED_DIM and renormalize.

    Qwen3-Embedding-8B was trained with Matryoshka representation learning,
    so prefix-truncation preserves retrieval quality (negligible delta at
    1024 vs 4096 on MTEB).
    """
    import numpy as np
    v = vec[:EMBED_DIM]
    norm = float(np.linalg.norm(v))
    if norm == 0.0:
        return v.tolist()
    return (v / norm).tolist()


# ── Public API ──────────────────────────────────────────────────────────
async def embed_text_dual(
    text: str,
    domains: tuple[Optional[str], Optional[str]] = ("law", "acc"),
) -> tuple[Optional[list[float]], Optional[list[float]]]:
    """Legacy-shim: return the SAME Qwen vector for both slots that callers
    used to differentiate. New callers should use `embed_text` directly.

    Either slot may still be None if the corresponding domain is None in
    `domains` — callers can opt out of writing to one of the two indexes.
    """
    if not text or not text.strip():
        return None, None
    vec = await embed_text(text)
    if vec is None:
        return None, None
    law_vec = vec if domains[0] == "law" else None
    acc_vec = vec if domains[1] == "acc" else None
    return law_vec, acc_vec


async def embed_text(text: str) -> Optional[list[float]]:
    """Single embedding for one document. Returns L2-normalized 1024-d FP32.

    Serialized via _GPU_SEM — see module docstring on why concurrent encode
    calls on a shared PyTorch model cause silent failures.
    """
    if not text or not text.strip():
        return None
    # Deferred-embedding mode: phase-1 crawl saturates the network and persists
    # text nodes vector-less; embeddings are backfilled in a dedicated GPU pass.
    if os.environ.get("SKIP_EMBED") == "1":
        return None
    text = _truncate(text)
    try:
        model = await _get_model()
    except Exception:
        return None

    def _encode():
        try:
            v = model.encode([text], normalize_embeddings=False, batch_size=1,
                             convert_to_numpy=True, show_progress_bar=False)
            out = _matryoshka(v[0])
            if os.environ.get("EMBED_UNLOAD_AFTER") == "1":
                _unload_model()
            return out
        except Exception:
            return None

    async with _GPU_SEM:
        return await asyncio.to_thread(_encode)


def _unload_model():
    """Free the embedder's GPU memory. With EMBED_UNLOAD_AFTER=1 the 16 GB
    embedder is evicted after each query embed, so a generation model can own
    the GPU the rest of the time (the embedder isn't needed full-time)."""
    global _MODEL
    try:
        import torch
        _MODEL = None
        import gc; gc.collect()
        torch.cuda.empty_cache()
        torch.cuda.synchronize()
    except Exception:
        pass


async def embed_batch(texts: list[str], model: str = "", input_type: str = "document") -> list[Optional[list[float]]]:
    """Batched embedding for indexer throughput. `model` + `input_type` kwargs
    kept for legacy callers — the single Qwen model handles both."""
    if not texts:
        return []
    if os.environ.get("SKIP_EMBED") == "1":
        return [None] * len(texts)
    texts = [_truncate(t) for t in texts]
    try:
        st = await _get_model()
    except Exception:
        return [None] * len(texts)

    def _encode_all():
        try:
            arrs = st.encode(texts, normalize_embeddings=False,
                             batch_size=EMBED_BATCH_SIZE,
                             convert_to_numpy=True, show_progress_bar=False)
            return [_matryoshka(a) for a in arrs]
        except Exception:
            return [None] * len(texts)

    async with _GPU_SEM:
        return await asyncio.to_thread(_encode_all)


# Qwen3-Embedding is instruction-tuned + asymmetric: QUERIES carry a task
# instruction, DOCUMENTS do not. Embedding queries plainly (as documents)
# flattens relevant-pair cosine (~0.73); the instruction lifts genuine
# matches to ~0.80+. Documents must stay instruction-free.
QUERY_INSTRUCTION = os.environ.get(
    "EMBED_QUERY_INSTRUCTION",
    "Instruct: Dada una pregunta fiscal o contable de un autónomo o asesor en "
    "España, recupera los pasajes de normativa, doctrina o manuales que la "
    "responden\nQuery: ",
)


async def embed_query(query: str, domain: str = "law") -> Optional[list[float]]:
    """Embed a search query WITH the Qwen3-Embedding task instruction prefix.

    `domain` kept for legacy compatibility but ignored — the single Qwen
    model handles the law/finance split internally. The instruction prefix
    is the asymmetric half of query↔document matching; never apply it to
    documents (see embed_text)."""
    if not query or not query.strip():
        return None
    return await embed_text(QUERY_INSTRUCTION + query)


# ────────────────────────────────────────────────────────────────────────
# Persistence wrappers — single source of truth for "which model embedded
# this node, when, with what dim." Callers MUST go through these wrappers
# rather than mutating embedding_* properties directly. The embedding
# service is the only place that knows the model name; nobody else gets to
# attribute a vector to a model.
# ────────────────────────────────────────────────────────────────────────
from datetime import datetime, timezone


async def persist_norm_embedding(
    canonical_id: str,
    body_md: str,
    *,
    has_law: bool = True,
    has_acc: bool = False,
) -> dict:
    """Embed body_md and atomically persist all four properties on :Norm:
    embedding_law, embedding_law_model, embedded_at, embedding_dim — or
    NONE of them. Prevents partial writes that would let a vector exist
    without truthful provenance.

    Returns a dict with `{persisted: bool, law_dim, acc_dim, model}`.
    """
    if not body_md or not body_md.strip():
        return {"persisted": False, "reason": "empty body"}

    law_vec, acc_vec = await embed_text_dual(
        body_md,
        domains=("law" if has_law else None, "acc" if has_acc else None),
    )
    if law_vec is None and acc_vec is None:
        return {"persisted": False, "reason": "embedder returned None for both"}

    # Non-vector props go via SET +=. Vector props MUST be cast through
    # vecf32() in the SET expression itself — otherwise FalkorDB stores
    # them as plain lists and the vector index doesn't pick them up.
    other_props: dict = {
        "embedded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "embedding_indexed": True,
    }
    set_clauses: list[str] = ["n += $props"]
    params: dict = {"cid": canonical_id, "props": other_props}
    if law_vec is not None:
        set_clauses.append("n.embedding_law = vecf32($law_vec)")
        set_clauses.append("n.embedding_law_model = $law_model")
        set_clauses.append("n.embedding_law_dim = $law_dim")
        params["law_vec"] = list(law_vec)
        params["law_model"] = LAW_MODEL
        params["law_dim"] = len(law_vec)
    if acc_vec is not None:
        set_clauses.append("n.embedding_acc = vecf32($acc_vec)")
        set_clauses.append("n.embedding_acc_model = $acc_model")
        set_clauses.append("n.embedding_acc_dim = $acc_dim")
        params["acc_vec"] = list(acc_vec)
        params["acc_model"] = ACC_MODEL
        params["acc_dim"] = len(acc_vec)

    from spain_tax.services.falkor import query_corpus
    cypher = (
        "MATCH (n:Norm {canonical_id: $cid}) "
        "SET " + ", ".join(set_clauses) + " "
        "RETURN 1 AS ok"
    )
    try:
        await query_corpus(cypher, params)
    except Exception as e:
        return {"persisted": False, "reason": f"falkor: {type(e).__name__}: {e}"}
    return {
        "persisted": True,
        "law_dim": len(law_vec) if law_vec is not None else 0,
        "acc_dim": len(acc_vec) if acc_vec is not None else 0,
        "model": LAW_MODEL,
    }


async def persist_pdfdoc_embedding(sha256: str, text: str) -> dict:
    """Same pattern for :PdfDoc — embed once, write atomically, attribute
    truthfully via the embeddings service constants only."""
    if not text or not text.strip():
        return {"persisted": False, "reason": "empty text"}

    law_vec, acc_vec = await embed_text_dual(text, domains=("law", "acc"))
    if law_vec is None and acc_vec is None:
        return {"persisted": False, "reason": "embedder returned None for both"}

    other_props: dict = {
        "embedded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "embedding_model": LAW_MODEL,
        "embedding_indexed": True,
    }
    set_clauses: list[str] = ["p += $props"]
    params: dict = {"sha": sha256, "props": other_props}
    if law_vec is not None:
        set_clauses.append("p.embedding_law = vecf32($law_vec)")
        set_clauses.append("p.embedding_law_dim = $law_dim")
        params["law_vec"] = list(law_vec)
        params["law_dim"] = len(law_vec)
    if acc_vec is not None:
        set_clauses.append("p.embedding_acc = vecf32($acc_vec)")
        set_clauses.append("p.embedding_acc_dim = $acc_dim")
        params["acc_vec"] = list(acc_vec)
        params["acc_dim"] = len(acc_vec)

    from spain_tax.services.falkor import query_corpus
    cypher = (
        "MATCH (p:PdfDoc {sha256: $sha}) "
        "SET " + ", ".join(set_clauses) + " "
        "RETURN 1 AS ok"
    )
    try:
        await query_corpus(cypher, params)
    except Exception as e:
        return {"persisted": False, "reason": f"falkor: {type(e).__name__}: {e}"}
    return {"persisted": True, "model": LAW_MODEL,
            "law_dim": len(law_vec) if law_vec is not None else 0,
            "acc_dim": len(acc_vec) if acc_vec is not None else 0}
