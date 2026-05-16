"""vLLM client for structured extraction (Qwen3.6-14b with guided JSON).

Two modes:
  - `extract_deductions(chunk_text)` — original blind extraction; the LLM
    invents canonical_ids. Use ONLY when no seed is available.
  - `enrich_against_seeds(chunk_text, candidates)` — retrieval-augmented
    extraction. The LLM receives a shortlist of candidate :Deduction
    seeds and either MATCHES one (filling in current-period details) or
    flags a NEW discovery. This is the production path.

ENV:
  VLLM_EXTRACTOR_BASE_URL   default http://127.0.0.1:8084/v1
  VLLM_EXTRACTOR_MODEL      default qwen3.6-14b
  VLLM_EXTRACTOR_API_KEY    default sk-local
  VLLM_EXTRACTOR_TIMEOUT_S  default 120
"""

from __future__ import annotations
import json
import os
from typing import Optional

VLLM_BASE_URL = os.environ.get("VLLM_EXTRACTOR_BASE_URL", "http://127.0.0.1:8084/v1")
VLLM_MODEL    = os.environ.get("VLLM_EXTRACTOR_MODEL", "qwen3.6-14b")
VLLM_API_KEY  = os.environ.get("VLLM_EXTRACTOR_API_KEY", "sk-local")
VLLM_TIMEOUT_S = float(os.environ.get("VLLM_EXTRACTOR_TIMEOUT_S", "120"))

_CLIENT = None


def _client():
    global _CLIENT
    if _CLIENT is None:
        from openai import AsyncOpenAI
        _CLIENT = AsyncOpenAI(
            base_url=VLLM_BASE_URL, api_key=VLLM_API_KEY,
            timeout=VLLM_TIMEOUT_S, max_retries=2,
        )
    return _CLIENT


# ── JSON Schema (mode A — blind extraction) ───────────────────────────
DEDUCTION_EXTRACTION_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "description": "One entry per deducción/reducción found in this Manual section.",
            "items": {
                "type": "object",
                "properties": {
                    "canonical_id": {
                        "type": "string",
                        "pattern": "^Deduction\\.(IRPF|IVA|IS|ISD|ITPAJD|Patrimonio|RETA|IRNR)\\.[A-Z][A-Za-z0-9_]*(?:\\.Estatal|\\.Autonomica\\.[A-Z]{2,4}|\\.[A-Z]{2,4})?\\.[a-z][a-z0-9_]*$",
                    },
                    "name": {"type": "string", "maxLength": 200},
                    "tax": {"enum": ["IRPF","IVA","IS","ISD","ITPAJD","Patrimonio","RETA","IRNR"]},
                    "formula_type": {"enum": ["flat","percent","tiered","brackets","cap",
                                                "percent_of_bi","deferral","regime_choice"]},
                    "scope": {"enum": ["base_imponible","cuota_integra","cuota_liquida",
                                        "base_liquidable","pagos_cuenta","regime","timing"]},
                    "description_es": {"type": "string", "maxLength": 600},
                    "citation_canonical_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                    "regime_scope": {"type": "array", "items": {"enum": [
                        "estim_directa","estim_directa_simplif","estim_objetiva",
                        "general","simplificado","recargo_equivalencia","criterio_caja",
                        "modulos","reta"]}},
                    "entity_scope": {"type": "array", "items": {"enum": [
                        "autonomo","autonomo_trade","persona_fisica","slu","sl","sa",
                        "comunidad_bienes","sociedad_civil"]}},
                    "ccaa_scope": {"type": "array", "items": {"enum": [
                        "*","MAD","CAT","AND","VAL","ARA","AST","BAL","CAN","CNT","CYL",
                        "CLM","EXT","GAL","LRJ","MUR","CEU","MEL","VIZ","ALV","GIP","NAV"]}},
                    "requires_attributes": {"type": "array", "items": {"type": "string"}},
                    "max_amount_eur": {"type": ["number","null"]},
                    "min_amount_eur": {"type": ["number","null"]},
                    "parent_canonical_id": {"type": ["string","null"]},
                },
                "required": ["canonical_id","name","tax","formula_type","scope",
                              "description_es","citation_canonical_ids","regime_scope",
                              "ccaa_scope","requires_attributes"],
                "additionalProperties": False,
            }
        }
    },
    "required": ["items"],
    "additionalProperties": False,
}


# ── JSON Schema (mode B — match against seeds OR discover) ────────────
# Each "decision" picks ONE of two shapes:
#   "kind":"match"     → MUST set matched_seed_id (one of provided candidates)
#                         and may emit deltas (citations, amounts, percent, etc.)
#   "kind":"discover"  → MUST emit a full new DeductionSpec
ENRICHMENT_SCHEMA = {
    "type": "object",
    "properties": {
        "decisions": {
            "type": "array",
            "description": "One decision per deducción detected in this chunk.",
            "items": {
                "type": "object",
                "properties": {
                    "kind": {"enum": ["match", "discover", "irrelevant"]},
                    "evidence_quote": {
                        "type": "string",
                        "maxLength": 400,
                        "description": "Verbatim 1-3 sentence quote from the chunk that triggered the decision.",
                    },
                    # match-only
                    "matched_seed_id": {"type": ["string", "null"]},
                    "deltas": {
                        "type": ["object", "null"],
                        "description": "Updates to the seed's formula_template / amounts / citations.",
                        "properties": {
                            "max_amount_eur":          {"type": ["number","null"]},
                            "min_amount_eur":          {"type": ["number","null"]},
                            "percent":                 {"type": ["number","null"]},
                            "cap_eur":                 {"type": ["number","null"]},
                            "flat_amount":             {"type": ["number","null"]},
                            "citation_canonical_ids":  {"type": ["array","null"], "items": {"type": "string"}},
                            "current_period_year":     {"type": ["integer","null"]},
                            "notes_es":                {"type": ["string","null"], "maxLength": 400},
                        },
                        "additionalProperties": False,
                    },
                    # discover-only
                    "new_spec": {
                        "type": ["object", "null"],
                        "properties": DEDUCTION_EXTRACTION_SCHEMA["properties"]["items"]["items"]["properties"],
                        "required": DEDUCTION_EXTRACTION_SCHEMA["properties"]["items"]["items"]["required"],
                        "additionalProperties": False,
                    },
                },
                "required": ["kind", "evidence_quote"],
                "additionalProperties": False,
            }
        }
    },
    "required": ["decisions"],
    "additionalProperties": False,
}


# ── System prompts ────────────────────────────────────────────────────
SYSTEM_PROMPT_BLIND = """Eres un extractor de ontología fiscal española.

Recibes una sección de un Manual Práctico de la AEAT. Identifica cada
DEDUCCIÓN, REDUCCIÓN o RÉGIMEN OPCIONAL distinto y devuelve JSON
estructurado conforme al esquema.

REGLAS:
1. SOLO extrae items que CLARAMENTE generan ahorro fiscal o cambio de
   régimen. Ignora explicaciones generales y ejemplos.
2. citation_canonical_ids: usa SÓLO el formato canónico del corpus
   (ES.LEY.X.YYYY.art.N). Si no conoces el artículo, no inventes;
   emite array vacío y el item se rechazará.
3. canonical_id: slug determinista Deduction.<TAX>.<ScopeClass>.<short_id>
   o Deduction.<TAX>.<ScopeClass>.Autonomica.<CCAA>.<short_id>
4. description_es: 1-2 frases sintetizadas, máximo 600 chars.

Si no hay deducciones identificables, devuelve {"items": []}.
"""

SYSTEM_PROMPT_ENRICH = """Eres un curador de ontología fiscal española.

Recibes (1) una sección de un Manual Práctico de la AEAT y (2) una
LISTA DE CANDIDATOS (semilla de deducciones ya conocidas que podrían
describirse en esta sección). Tu trabajo:

Para cada deducción identificable en la sección, emite UNA decisión:

  - kind="match"      → este texto describe una semilla concreta.
                         Pon matched_seed_id = canonical_id EXACTO de
                         un candidato. Rellena `deltas` con cualquier
                         valor que el Manual confirme/actualice
                         (importes, porcentajes, topes, citaciones).
                         Si el Manual no cambia nada de la semilla,
                         puedes dejar deltas={} para registrar la
                         confirmación.

  - kind="discover"   → esta sección describe una deducción REAL que
                         NO está en los candidatos. Rellena new_spec
                         con un DeductionSpec completo.

  - kind="irrelevant" → la sección no describe deducción alguna;
                         ignora.

REGLAS ESTRICTAS:
1. NUNCA inventes un matched_seed_id; debe estar en la lista de candidatos.
2. NUNCA emitas un new_spec si encajaría en una semilla — usa match.
3. evidence_quote: copia 1-3 frases del propio texto que justifican
   la decisión (verbatim, sin parafrasear).
4. citaciones (en deltas o new_spec): formato ES.LEY.X.YYYY.art.N o
   ES.RD.X.YYYY.art.N. Si no conoces el artículo, no inventes —
   emite array vacío.

Devuelve SIEMPRE JSON conforme al esquema. Si no hay nada,
{"decisions": []}.
"""

PROMPT_VERSION = "v2.2026-05-16-rag"


# ─────────────────────────────────────────────────────────────────────
# Mode A — blind extraction (fallback when no seed retrieval)
# ─────────────────────────────────────────────────────────────────────
async def extract_deductions(chunk_text: str, pdf_filename: str = "") -> tuple[list[dict], dict]:
    """Returns (items, meta). Meta has model + tokens + latency."""
    import time
    t0 = time.monotonic()

    user_msg = (
        f"Sección del manual: {pdf_filename or '(unknown)'}\n\n"
        f"--- CONTENIDO ---\n{chunk_text}\n--- FIN CONTENIDO ---\n\n"
        f"Extrae todas las deducciones/reducciones/regímenes opcionales. "
        f"Devuelve JSON conforme al esquema."
    )

    try:
        client = _client()
        resp = await client.chat.completions.create(
            model=VLLM_MODEL,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT_BLIND},
                {"role": "user",   "content": user_msg},
            ],
            response_format={"type": "json_schema", "json_schema": {
                "name": "deduction_batch",
                "schema": DEDUCTION_EXTRACTION_SCHEMA,
                "strict": True,
            }},
            temperature=0.1,
            max_tokens=4096,
        )
        raw = resp.choices[0].message.content or "{}"
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError as e:
            return [], {"model": VLLM_MODEL, "error": f"json_decode: {e}",
                          "raw_first_300": raw[:300],
                          "latency_s": round(time.monotonic()-t0, 2)}
        items = obj.get("items", []) or []
        meta = {
            "model": VLLM_MODEL,
            "prompt_version": PROMPT_VERSION,
            "mode": "blind",
            "latency_s": round(time.monotonic()-t0, 2),
            "prompt_tokens": getattr(resp.usage, "prompt_tokens", 0) if resp.usage else 0,
            "completion_tokens": getattr(resp.usage, "completion_tokens", 0) if resp.usage else 0,
        }
        return items, meta
    except Exception as e:
        return [], {"model": VLLM_MODEL, "error": f"{type(e).__name__}: {str(e)[:200]}",
                      "latency_s": round(time.monotonic()-t0, 2)}


# ─────────────────────────────────────────────────────────────────────
# Mode B — retrieval-augmented enrichment against seed catalog
# ─────────────────────────────────────────────────────────────────────
def _render_candidate_block(candidates: list[dict]) -> str:
    """Compact JSON of candidates the LLM sees. Keep the fields the
    LLM needs to recognise the deduction: name, tax, scope, keywords,
    short description, and known formula shape."""
    rows = []
    for c in candidates:
        rows.append({
            "canonical_id":  c["canonical_id"],
            "name":          c["name"],
            "tax":           c["tax"],
            "scope":         c["scope"],
            "formula_type":  c["formula_type"],
            "ccaa_scope":    c.get("ccaa_scope") or [],
            "keywords_es":   c.get("keywords_es") or [],
            "current_values": c.get("formula_template") or {},
        })
    return json.dumps(rows, ensure_ascii=False, indent=2)


async def enrich_against_seeds(
    chunk_text: str,
    candidates: list[dict],
    pdf_filename: str = "",
) -> tuple[list[dict], dict]:
    """Returns (decisions, meta).

    `decisions` is a list of {kind, evidence_quote, matched_seed_id?,
    deltas?, new_spec?} — one per deduction the LLM detected.
    `candidates` is the retrieval shortlist (typically top 8-15 by
    keyword overlap + vector similarity)."""
    import time
    t0 = time.monotonic()

    if not candidates:
        # Degenerate case — no seeds in the catalog match this chunk.
        # Fall back to blind discover-only.
        return await _enrich_discover_only(chunk_text, pdf_filename, t0)

    candidate_block = _render_candidate_block(candidates)
    user_msg = (
        f"Sección del manual: {pdf_filename or '(unknown)'}\n\n"
        f"--- CANDIDATOS (semillas conocidas) ---\n{candidate_block}\n\n"
        f"--- CONTENIDO DEL MANUAL ---\n{chunk_text}\n--- FIN CONTENIDO ---\n\n"
        f"Para cada deducción identificable: decide match/discover/irrelevant."
    )

    try:
        client = _client()
        resp = await client.chat.completions.create(
            model=VLLM_MODEL,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT_ENRICH},
                {"role": "user",   "content": user_msg},
            ],
            response_format={"type": "json_schema", "json_schema": {
                "name": "enrichment_decisions",
                "schema": ENRICHMENT_SCHEMA,
                "strict": True,
            }},
            temperature=0.1,
            max_tokens=4096,
        )
        raw = resp.choices[0].message.content or "{}"
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError as e:
            return [], {"model": VLLM_MODEL, "error": f"json_decode: {e}",
                          "raw_first_300": raw[:300],
                          "latency_s": round(time.monotonic()-t0, 2)}
        decisions = obj.get("decisions", []) or []
        # Server-side belt-and-suspenders: drop matches whose seed isn't in candidates
        candidate_ids = {c["canonical_id"] for c in candidates}
        clean = []
        for d in decisions:
            if d.get("kind") == "match" and d.get("matched_seed_id") not in candidate_ids:
                # vLLM violated the contract; degrade match→discover or drop
                d = dict(d)
                d["kind"] = "irrelevant"
                d["_dropped_reason"] = f"matched_seed_id '{d.get('matched_seed_id')}' not in candidates"
            clean.append(d)
        meta = {
            "model": VLLM_MODEL,
            "prompt_version": PROMPT_VERSION,
            "mode": "enrich",
            "candidates_count": len(candidates),
            "latency_s": round(time.monotonic()-t0, 2),
            "prompt_tokens": getattr(resp.usage, "prompt_tokens", 0) if resp.usage else 0,
            "completion_tokens": getattr(resp.usage, "completion_tokens", 0) if resp.usage else 0,
        }
        return clean, meta
    except Exception as e:
        return [], {"model": VLLM_MODEL, "error": f"{type(e).__name__}: {str(e)[:200]}",
                      "latency_s": round(time.monotonic()-t0, 2)}


async def _enrich_discover_only(chunk_text: str, pdf_filename: str, t0: float) -> tuple[list[dict], dict]:
    """No candidates → run blind extraction and wrap as discover decisions."""
    import time
    items, blind_meta = await extract_deductions(chunk_text, pdf_filename)
    decisions = [{"kind": "discover", "evidence_quote": "",
                    "matched_seed_id": None, "deltas": None,
                    "new_spec": it} for it in items]
    blind_meta["mode"] = "enrich_no_candidates_fallback"
    blind_meta["latency_s"] = round(time.monotonic()-t0, 2)
    return decisions, blind_meta


async def healthcheck() -> dict:
    """Verify the vLLM endpoint is reachable + the model is loaded."""
    try:
        client = _client()
        resp = await client.models.list()
        models = [m.id for m in resp.data]
        return {"ok": True, "models": models, "configured_model": VLLM_MODEL,
                  "model_loaded": VLLM_MODEL in models}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}",
                  "base_url": VLLM_BASE_URL}
