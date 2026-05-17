"""In-container LLM jobs — always local (no network).

Two roles:
  1. Query domain router (law vs accounting vs both)
  2. Parser repair — given failing HTML + expected schema, propose new selector
  3. Classify — taxes/regimes/accounting_topics + audience scores per :Norm

Uses an OpenAI-compatible client (works against local Qwen3.6 + Anthropic
+ OpenAI), defaulting to ROUTER_BASE_URL=http://127.0.0.1:8080/v1.

ENV:
  ROUTER_BASE_URL  default http://127.0.0.1:8080/v1
  ROUTER_MODEL     default qwen3.6-27b
  ROUTER_API_KEY   default sk-local-workbench
  ROUTER_TIMEOUT_S default 30
"""

from __future__ import annotations
import asyncio
import json
import os
from typing import Optional

# ROUTER inherits from VLLM_EXTRACTOR_* when its own envs aren't set
# (same pattern as SYNTH — single-vLLM deployments need only one env var).
ROUTER_BASE_URL = (os.environ.get("ROUTER_BASE_URL")
                    or os.environ.get("VLLM_EXTRACTOR_BASE_URL")
                    or "http://127.0.0.1:8080/v1")
ROUTER_MODEL = (os.environ.get("ROUTER_MODEL")
                 or os.environ.get("VLLM_EXTRACTOR_MODEL")
                 or "qwen3.6-27b")
ROUTER_API_KEY = os.environ.get("ROUTER_API_KEY", "sk-local-workbench")
ROUTER_TIMEOUT_S = float(os.environ.get("ROUTER_TIMEOUT_S", "30"))

_CLIENT = None


def _client():
    global _CLIENT
    if _CLIENT is None:
        from openai import AsyncOpenAI
        _CLIENT = AsyncOpenAI(
            base_url=ROUTER_BASE_URL, api_key=ROUTER_API_KEY,
            timeout=ROUTER_TIMEOUT_S,
        )
    return _CLIENT


# ──────────────────────────────────────────────────────────────────────
# Query routing
# ──────────────────────────────────────────────────────────────────────
async def route_query_domain(query: str) -> str:
    """Returns: 'law' | 'acc' | 'both'.

    v1: keyword heuristic. v1.1: embedding fast-path against 50-doc anchor set.
    """
    q = query.lower()
    law_signals = ("ley ", "art.", "artículo", "rdl", "real decreto", "irpf", "iva ",
                    "consulta", "sentencia", "tribunal", "deducción", "reglamento")
    acc_signals = ("pgc", "amortización", "provisión", "asiento", "cuenta", "inmovilizado",
                    "balance", "p&l", "ingresos contables", "gastos contables", "icac")
    has_law = any(s in q for s in law_signals)
    has_acc = any(s in q for s in acc_signals)
    if has_law and has_acc:
        return "both"
    if has_law:
        return "law"
    if has_acc:
        return "acc"
    return "both"


# ──────────────────────────────────────────────────────────────────────
# Classify — structured output for :Norm taxonomy fields
# ──────────────────────────────────────────────────────────────────────
_CLASSIFY_SYSTEM = """Eres un clasificador del corpus normativo tributario español.

Recibes un documento normativo (ley, reglamento, consulta DGT, sentencia,
manual AEAT, norma contable). Devuelves SOLO un objeto JSON con esta forma:

{
  "taxes": [...],            // de: IRPF, IVA, IS, RETA, ITP_AJD, ISD, IIEE, IBI, IAE, IRNR, IP, Plusvalia
  "regimes": [...],          // de: estim_directa, estim_directa_simplif, estim_objetiva, simplificado_iva,
                              //     recargo_equivalencia, REAGP, criterio_caja, ROI, SII, REDEME
  "accounting_topics": [...], // de: amortizaciones, provisiones, deterioros, ingresos, gastos,
                              //     inmovilizado_material, inmovilizado_intangible, existencias,
                              //     pasivo_financiero, patrimonio_neto, instrumentos_financieros,
                              //     combinaciones_negocio, consolidacion, NIIF_endosadas,
                              //     moneda_extranjera, subvenciones, operaciones_vinculadas, arrendamientos
  "entities": [...],         // de: autonomo, autonomo_TRADE, autonomo_societario, sociedad_civil,
                              //     comunidad_bienes, SLU, SL, SA, persona_fisica, no_residente,
                              //     cooperativa, fundacion, asociacion
  "phases": [...],           // de: alta_censal, autoliquidacion, pago_fraccionado,
                              //     declaracion_informativa, comprobacion, inspeccion, sancion,
                              //     recaudacion, apremio, devolucion, revision, suspension, aplazamiento
  "forms": [...],            // códigos modelo: "036","037","100","111","115","130","131","303","347","349","390","720","721"
  "autonomo_relevance": 0.0-1.0,
  "accountant_relevance": 0.0-1.0,
  "confidence": 0.0-1.0
}

NO incluyas texto fuera del JSON. NO inventes valores fuera de las listas dadas."""


async def classify_norm(norm) -> dict:
    """Returns full classification dict per Norm.classify_LLM in doc_graph."""
    snippet = (norm.title or "")[:300] + "\n\n" + (norm.body_md or "")[:6000]
    user_prompt = f"Documento: {norm.kind.value}\nTítulo y cuerpo:\n{snippet}\n\nClasifica."

    fallback = {
        "taxes": [], "regimes": [], "accounting_topics": [],
        "entities": [], "phases": [], "forms": [],
        "autonomo_relevance": 0.0, "accountant_relevance": 0.0,
        "confidence": 0.0, "model": "fallback",
    }

    try:
        client = _client()
        resp = await client.chat.completions.create(
            model=ROUTER_MODEL,
            messages=[
                {"role": "system", "content": _CLASSIFY_SYSTEM},
                {"role": "user", "content": user_prompt},
            ],
            response_format={"type": "json_object"},
            temperature=0.0,
            max_tokens=600,
        )
        text = resp.choices[0].message.content or "{}"
        data = json.loads(text)
    except (json.JSONDecodeError, Exception):
        return fallback

    return {
        "taxes":                 _enum_safe("Tax", data.get("taxes", [])),
        "regimes":               _enum_safe("Regime", data.get("regimes", [])),
        "accounting_topics":     _enum_safe("AccTopic", data.get("accounting_topics", [])),
        "entities":              _enum_safe("Entity", data.get("entities", [])),
        "phases":                _enum_safe("Phase", data.get("phases", [])),
        "forms":                 list(data.get("forms", []) or []),
        "autonomo_relevance":    float(data.get("autonomo_relevance", 0.0) or 0.0),
        "accountant_relevance":  float(data.get("accountant_relevance", 0.0) or 0.0),
        "confidence":            float(data.get("confidence", 0.5) or 0.5),
        "model":                 ROUTER_MODEL,
    }


def _enum_safe(enum_name: str, raw_values: list) -> list:
    """Coerce LLM-returned strings to our StrEnum members; drop unknowns silently."""
    from spain_tax.schema import enums as E
    enum_cls = getattr(E, enum_name, None)
    if enum_cls is None or not raw_values:
        return []
    valid = {m.value: m for m in enum_cls}
    out = []
    for v in raw_values:
        if isinstance(v, str) and v in valid:
            out.append(valid[v])
    return out


# ──────────────────────────────────────────────────────────────────────
# Parser repair
# ──────────────────────────────────────────────────────────────────────
_REPAIR_SYSTEM = """You are a parser-repair assistant for a web-scraping
pipeline targeting Spanish legal/accounting sources. Given:
  - the failing HTML/XML excerpt
  - the expected output schema (Norm dataclass fields)
  - the current selector that's failing

You return a JSON object: {"selector": "...", "confidence": 0.0-1.0,
"reasoning": "..."} describing a new CSS or XPath selector that would
extract the missing field. NO text outside JSON."""


async def repair_selector(html_excerpt: str, expected_schema: dict, current_selector: str) -> dict:
    user_prompt = json.dumps({
        "html_excerpt": html_excerpt[:8000],
        "expected_schema": expected_schema,
        "current_selector": current_selector,
    }, ensure_ascii=False)

    try:
        client = _client()
        resp = await client.chat.completions.create(
            model=ROUTER_MODEL,
            messages=[
                {"role": "system", "content": _REPAIR_SYSTEM},
                {"role": "user", "content": user_prompt},
            ],
            response_format={"type": "json_object"},
            temperature=0.0,
            max_tokens=300,
        )
        return json.loads(resp.choices[0].message.content or "{}")
    except Exception:
        return {"selector": current_selector, "confidence": 0.0,
                "reasoning": "llm-repair-failed"}


# ──────────────────────────────────────────────────────────────────────
# Category mapping suggestion
# ──────────────────────────────────────────────────────────────────────
async def propose_category_mapping(fact: dict, source: str) -> dict:
    """Given a Holded (or other) fact with description + raw category,
    propose a PGC account + iva_treatment."""
    user = f"Source: {source}\nFact: {json.dumps(fact, ensure_ascii=False)[:2000]}\n\nReturn: " \
           '{"pgc_account": "...", "iva_treatment": "fully_deductible|prorrata_general|..."}'
    try:
        client = _client()
        resp = await client.chat.completions.create(
            model=ROUTER_MODEL,
            messages=[
                {"role": "system", "content": "Map a fact to PGC account + IVA treatment. JSON only."},
                {"role": "user", "content": user},
            ],
            response_format={"type": "json_object"},
            temperature=0.0,
            max_tokens=200,
        )
        data = json.loads(resp.choices[0].message.content or "{}")
        return {
            "mapping_id":        f"auto-{fact.get('external_id', 'unknown')}-{source}",
            "taxpayer_id":       fact.get("taxpayer_id", ""),
            "source":            source,
            "source_category":   fact.get("holded_category", ""),
            "pgc_account":       data.get("pgc_account", "629"),
            "iva_treatment":     data.get("iva_treatment", "fully_deductible"),
            "confidence":        0.5,
            "overridden_by_user": False,
        }
    except Exception:
        return {
            "mapping_id":        f"fallback-{fact.get('external_id', 'unknown')}-{source}",
            "taxpayer_id":       fact.get("taxpayer_id", ""),
            "source":            source,
            "source_category":   fact.get("holded_category", ""),
            "pgc_account":       "629",
            "iva_treatment":     "fully_deductible",
            "confidence":        0.1,
            "overridden_by_user": False,
        }
