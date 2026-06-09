"""Answer synthesis for the chat surface — query expansion + grounded answer.

The retrieval stack finds passages; this turns them into a real answer:
  - expand_query: the user may ask in ANY language; the corpus is Spanish.
    The LLM extracts Spanish tax search terms so full-text recall works
    cross-lingually (no resident embedder needed).
  - synthesize_answer: the LLM writes a concrete answer GROUNDED in the
    retrieved passages, IN THE USER'S LANGUAGE, citing sources [n].

Talks to any OpenAI-compatible endpoint (SYNTH_BASE_URL); default = the local
qwen3-30b vLLM on :8000.
"""

from __future__ import annotations
import os
import re

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)


def _clean(s: str) -> str:
    return _THINK.sub("", s or "").strip()


_client = None
SYNTH_MODEL = os.environ.get("SYNTH_MODEL", "qwen3-30b")
SYNTH_BASE_URL = os.environ.get("SYNTH_BASE_URL", "http://127.0.0.1:8000/v1")
SYNTH_API_KEY = os.environ.get("SYNTH_API_KEY", "local")


def _c():
    global _client
    if _client is None:
        from openai import AsyncOpenAI
        _client = AsyncOpenAI(base_url=SYNTH_BASE_URL, api_key=SYNTH_API_KEY, timeout=60.0)
    return _client


async def expand_query(query: str) -> str:
    """Rephrase the user's question (any language) as a concise SPANISH tax
    question. Used for both full-text recall and cross-encoder reranking so the
    query and the Spanish corpus are in the same language (the reranker scores
    cross-lingual pairs poorly — same-language pairs reach ~0.9)."""
    try:
        r = await _c().chat.completions.create(
            model=SYNTH_MODEL, temperature=0, max_tokens=80,
            extra_body={"chat_template_kwargs": {"enable_thinking": False}},
            messages=[
                {"role": "system", "content":
                 "Eres un experto en fiscalidad española. Reformula la pregunta del "
                 "usuario (que puede venir en cualquier idioma) como UNA pregunta clara "
                 "en ESPAÑOL usando la terminología tributaria y contable correcta "
                 "(IVA, IRPF, deducción, amortización, afectación, autónomo, etc.). "
                 "Devuelve SOLO la pregunta en español, sin explicación."},
                {"role": "user", "content": query},
            ],
        )
        es = _clean(r.choices[0].message.content)
        return es or query
    except Exception:
        return query


def detect_language(query: str) -> str:
    """Cheap heuristic: name the language to answer in."""
    q = query.lower()
    es_markers = (" qué", " cómo", "cuánto", " mi ", " el ", " la ", " de ", "deduc",
                  "autónomo", "impuesto", "ñ", "é", "á", "ó")
    en_markers = (" how ", " what ", " can ", " my ", " the ", " write off", " deduct", " is ")
    es = sum(m in q for m in es_markers)
    en = sum(m in q for m in en_markers)
    return "Spanish" if es >= en else "English"


async def synthesize_answer(query: str, passages: list[dict], language: str = "English") -> str:
    """Write a grounded answer in `language`, citing sources [n]."""
    if not passages:
        return ""
    ctx = "\n\n".join(
        f"[{i+1}] (fuente: {p.get('source_pdf','?')}):\n{(p.get('text') or '')[:1500]}"
        for i, p in enumerate(passages)
    )
    try:
        r = await _c().chat.completions.create(
            model=SYNTH_MODEL, temperature=0.2, max_tokens=750,
            extra_body={"chat_template_kwargs": {"enable_thinking": False}},
            messages=[
                {"role": "system", "content":
                 f"You are a Spanish tax & accounting advisor for autónomos and digital "
                 f"nomads. Answer using ONLY the provided source passages (Spanish AEAT "
                 f"manuals / tax law). Be concrete: state the rule, conditions, and any "
                 f"percentages/limits/thresholds, and cite passages inline as [n]. "
                 f"If the passages don't fully resolve it, say exactly what's missing. "
                 f"NEVER invent figures, limits or articles that are not in the passages. "
                 f"You MUST write the ENTIRE answer in {language}."},
                {"role": "user", "content":
                 f"Write the answer in {language}.\n\nQuestion: {query}\n\n"
                 f"Source passages (Spanish):\n{ctx}"},
            ],
        )
        return _clean(r.choices[0].message.content)
    except Exception as e:
        return f"[answer synthesis unavailable: {type(e).__name__}]"
