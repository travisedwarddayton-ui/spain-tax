"""LLM-as-judge — OPTIONAL second-opinion module. NOT WIRED INTO THE
VALIDATION GRAPH (validate_ontology_graph) BY DEFAULT.

Architectural separation (current):
  - Build work                               → Qwen 14B (worker)
  - Validation graph (deterministic harness) → Claude (driver)
  - Reading the verdict + semantic judgement → Claude (judge)

This module exists for the rare case where we want Qwen to provide a
second opinion *during* the validation pass (e.g. to flag descriptions
that pass the regex checks but read like nonsense). To enable it, the
validation graph would need explicit V15/V16 dispatch hooks — currently
absent on purpose. Keeping the code here means we don't have to
re-derive the prompt + schema if/when the separation changes.

Each judge call is a structured guided-JSON request to the same vLLM
endpoint the build graph uses. The shape is rigid: the LLM emits
{verdict: ok|warning|error, score: 0..1, reason: short_es} for each
target — nothing free-form, nothing the validator can't act on
deterministically.

Why a separate service vs reusing vllm_extractor:
  - extractor's schemas are about INVENTING deductions
  - judge's schemas are about GRADING existing deductions
  - different prompts, different response shapes, different latency
    budgets (judge is per-deduction, capped concurrency)
"""

from __future__ import annotations
import asyncio
import json
import os
from typing import Optional


_JUDGE_SEM = asyncio.Semaphore(int(os.environ.get("JUDGE_VLLM_CONCURRENCY", "6")))


# ── JSON Schema — description faithfulness judgement ──────────────────
DESCRIPTION_JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"enum": ["ok", "warning", "error"]},
        "score":   {"type": "number", "minimum": 0.0, "maximum": 1.0},
        "reason":  {"type": "string", "maxLength": 300},
        "issues":  {
            "type": "array",
            "items": {"enum": [
                "mismatched_tax",        # description talks about wrong tax
                "wrong_scope",            # description's scope doesn't match d.scope
                "wrong_subject",          # describes a different deduction than named
                "amount_missing",         # talks about a cap/percent but doesn't say what
                "vague",                  # too generic ("aplicable en algunos casos")
                "outdated_year",          # references a year prior to 2023
                "ok",
            ]},
            "maxItems": 5,
        },
    },
    "required": ["verdict", "score", "reason", "issues"],
    "additionalProperties": False,
}


# ── JSON Schema — citation faithfulness judgement ─────────────────────
CITATION_JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"enum": ["supports", "partial", "off_topic", "unclear"]},
        "score":   {"type": "number", "minimum": 0.0, "maximum": 1.0},
        "reason":  {"type": "string", "maxLength": 300},
    },
    "required": ["verdict", "score", "reason"],
    "additionalProperties": False,
}


SYSTEM_PROMPT_DESCRIPTION_JUDGE = """Eres un revisor de calidad de
ontologías fiscales españolas. Recibes UNA deducción/reducción candidata
con su tax, scope, formula_type, descripción y atributos requeridos.

Tu trabajo: decidir si la descripción es FIEL, COHERENTE y SUFICIENTE.

REGLAS:
- verdict="ok" si la descripción describe correctamente y sin ambigüedad
  la deducción para alguien que sepa de impuestos.
- verdict="warning" si está incompleta o vaga pero no claramente errónea.
- verdict="error" si describe otra cosa, contradice el tax/scope, o es
  inservible.
- score ∈ [0,1]: 1.0 perfecta, 0.0 inservible.
- reason: 1 frase en español, máximo 300 chars.
- issues: tag(s) del catálogo si los hay; si no, ["ok"].

Devuelve SIEMPRE JSON conforme al esquema. NUNCA divagues.
"""

SYSTEM_PROMPT_CITATION_JUDGE = """Eres un revisor de citaciones legales
españolas. Recibes:
  - UNA deducción/reducción (con tax, scope, descripción)
  - UN artículo de norma (con canonical_id y un extracto del texto)

Tu trabajo: decidir si ese artículo SOPORTA la deducción.

REGLAS:
- verdict="supports"  si el artículo crea o regula directamente la deducción.
- verdict="partial"   si la regula tangencialmente o sólo un aspecto.
- verdict="off_topic" si el artículo no tiene relación con la deducción.
- verdict="unclear"   si el extracto es ambiguo / insuficiente para juzgar.
- score ∈ [0,1].
- reason: 1 frase en español, máximo 300 chars.

Devuelve SIEMPRE JSON conforme al esquema.
"""


def _client():
    """Re-use the same async OpenAI client the extractor uses."""
    from spain_tax.services.vllm_extractor import _client as _ec
    return _ec()


def _model() -> str:
    from spain_tax.services.vllm_extractor import VLLM_MODEL
    return VLLM_MODEL


# ─────────────────────────────────────────────────────────────────────
# V15 — description faithfulness judge
# ─────────────────────────────────────────────────────────────────────
async def judge_description(
    canonical_id: str, name: str, tax: str, scope: str,
    formula_type: str, description_es: str,
    requires_attributes: list[str],
) -> dict:
    """Returns {verdict, score, reason, issues, _meta}.
    On error returns {verdict: 'unclear', score: 0.5, reason: 'judge unavailable: …', _meta: {error}}."""
    if not description_es or not description_es.strip():
        return {"verdict": "error", "score": 0.0,
                  "reason": "description empty",
                  "issues": ["vague"], "_meta": {"skipped": "empty"}}
    user_msg = (
        f"DEDUCCIÓN A REVISAR:\n"
        f"canonical_id: {canonical_id}\n"
        f"name:         {name}\n"
        f"tax:          {tax}\n"
        f"scope:        {scope}\n"
        f"formula_type: {formula_type}\n"
        f"requires_attributes: {requires_attributes}\n\n"
        f"DESCRIPTION_ES:\n{description_es}\n\n"
        f"Juzga la descripción y devuelve el JSON."
    )
    async with _JUDGE_SEM:
        try:
            client = _client()
            resp = await client.chat.completions.create(
                model=_model(),
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT_DESCRIPTION_JUDGE},
                    {"role": "user",   "content": user_msg},
                ],
                response_format={"type": "json_schema", "json_schema": {
                    "name": "description_judge", "strict": True,
                    "schema": DESCRIPTION_JUDGE_SCHEMA,
                }},
                temperature=0.0,
                max_tokens=512,
            )
            raw = resp.choices[0].message.content or "{}"
            obj = json.loads(raw)
            obj["_meta"] = {"model": _model(),
                              "prompt_tokens": getattr(resp.usage, "prompt_tokens", 0) if resp.usage else 0}
            return obj
        except Exception as e:
            return {"verdict": "unclear", "score": 0.5,
                      "reason": f"judge_unavailable: {type(e).__name__}",
                      "issues": ["ok"], "_meta": {"error": str(e)[:200]}}


# ─────────────────────────────────────────────────────────────────────
# V16 — citation faithfulness judge
# ─────────────────────────────────────────────────────────────────────
async def judge_citation_supports_deduction(
    deduction_name: str, deduction_tax: str, deduction_scope: str,
    deduction_description: str,
    norm_canonical_id: str, norm_excerpt: str,
) -> dict:
    """Returns {verdict, score, reason, _meta}."""
    if not norm_excerpt or not norm_excerpt.strip():
        return {"verdict": "unclear", "score": 0.5,
                  "reason": "norm has no body to evaluate",
                  "_meta": {"skipped": "no_excerpt"}}
    # Cap norm excerpt at ~3000 chars to stay well under context
    excerpt = norm_excerpt[:3000]
    user_msg = (
        f"DEDUCCIÓN:\n"
        f"name:        {deduction_name}\n"
        f"tax:         {deduction_tax}\n"
        f"scope:       {deduction_scope}\n"
        f"description: {deduction_description}\n\n"
        f"NORMA CITADA:\n"
        f"canonical_id: {norm_canonical_id}\n"
        f"--- TEXTO ---\n{excerpt}\n--- FIN ---\n\n"
        f"¿Soporta este artículo la deducción descrita?"
    )
    async with _JUDGE_SEM:
        try:
            client = _client()
            resp = await client.chat.completions.create(
                model=_model(),
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT_CITATION_JUDGE},
                    {"role": "user",   "content": user_msg},
                ],
                response_format={"type": "json_schema", "json_schema": {
                    "name": "citation_judge", "strict": True,
                    "schema": CITATION_JUDGE_SCHEMA,
                }},
                temperature=0.0,
                max_tokens=384,
            )
            raw = resp.choices[0].message.content or "{}"
            obj = json.loads(raw)
            obj["_meta"] = {"model": _model(),
                              "prompt_tokens": getattr(resp.usage, "prompt_tokens", 0) if resp.usage else 0}
            return obj
        except Exception as e:
            return {"verdict": "unclear", "score": 0.5,
                      "reason": f"judge_unavailable: {type(e).__name__}",
                      "_meta": {"error": str(e)[:200]}}
