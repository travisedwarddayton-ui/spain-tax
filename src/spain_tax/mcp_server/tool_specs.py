"""Tool descriptors for LLM router / MCP integration.

Each tool is the structured contract an LLM client (Qwen via vLLM
tool-calling, Claude via MCP, OpenAI-compatible router) uses to
*select which graph to invoke* for a given user intent.

The MCP server iterates `ALL_TOOLS`; the HTTP router can do the same.
"""

from __future__ import annotations
from typing import Any


# ─────────────────────────────────────────────────────────────────────
# spain_tax__revision_fiscal  — full 7-phase methodology review
# Replaces the earlier ad-hoc spain_tax__missing_deductions tool.
# ─────────────────────────────────────────────────────────────────────
REVISION_FISCAL_TOOL: dict[str, Any] = {
    "name": "spain_tax__revision_fiscal",
    "description":
        "Realiza una REVISIÓN FISCAL COMPLETA siguiendo la metodología "
        "profesional española (REAF, AECE, AEAT Manual Práctico). "
        "Ejecuta las 7 fases estándar: (1) cierre contable y conciliación "
        "PGC, (2) ajustes fiscales positivos y negativos, (3) revisión "
        "por modelo tributario casilla a casilla, (4) checklist por "
        "concepto fiscal en orden REAF, (5) cruce con informativas de "
        "terceros, (6) análisis sectorial por CNAE, (7) informe de "
        "revisión con hallazgos clasificados como error / omisión / "
        "oportunidad / riesgo. Úsalo cuando el usuario pregunte cosas "
        "como: 'revisa mi declaración', '¿qué deducciones me faltan?', "
        "'¿qué puedo optimizar fiscalmente?', '¿estoy haciendo bien la "
        "renta?', '¿hay errores en mi IS?', '¿qué bonificaciones aplican "
        "a mi CNAE?', 'hazme un informe fiscal'.",
    "parameters": {
        "type": "object",
        "properties": {
            "taxpayer_id": {
                "type": "string",
                "description": "NIF del contribuyente (obligatorio)",
            },
            "period_year": {
                "type": "integer",
                "minimum": 2018, "maximum": 2100,
                "description": "Año fiscal a revisar (ej. 2024)",
            },
            "period_quarter": {
                "type": ["integer", "null"],
                "minimum": 1, "maximum": 4,
                "description": "Trimestre (1-4); null = revisión anual",
            },
            "audience": {
                "type": "string",
                "enum": ["autonomo", "accountant"],
                "default": "autonomo",
                "description": "Determina umbrales de materialidad y "
                                 "nivel técnico de la respuesta",
            },
            "materiality_threshold_eur": {
                "type": "number",
                "minimum": 0,
                "default": 25.0,
                "description": "Descartar hallazgos cuyo impacto absoluto < €X",
            },
            "language": {
                "type": "string",
                "enum": ["es", "ca", "en"],
                "default": "es",
                "description": "Idioma del informe de respuesta",
            },
        },
        "required": ["taxpayer_id", "period_year"],
    },
    "intent_phrases": [
        # Spanish — primary
        "revisa mi declaración",
        "¿qué deducciones me faltan?",
        "¿qué puedo optimizar fiscalmente?",
        "¿estoy haciendo bien la renta?",
        "¿hay errores en mi declaración?",
        "¿qué bonificaciones autonómicas puedo aprovechar?",
        "hazme un informe fiscal",
        "análisis fiscal preventivo",
        "revisión IRPF",
        "revisión IS",
        "cuadre fiscal-contable",
        # Catalan
        "revisa la meva declaració",
        "quines deduccions em falten",
        # English
        "review my tax return",
        "what deductions am I missing",
        "tax health check",
        "am I leaving money on the table",
    ],
    "graph_entry": "spain_tax.graphs.tax_review_graph:run_tax_review",
    "returns_schema": {
        "type": "object",
        "properties": {
            "informe_json": {
                "type": "object",
                "description": "Estructura completa del informe — fase 1 a 7, "
                                 "con hallazgos, base legal, impacto € y plazos",
            },
            "informe_md": {
                "type": "string",
                "description": "Informe de revisión en formato markdown, plantilla CGCEE",
            },
        },
        "required": ["informe_json", "informe_md"],
    },
    "side_effects": "read-only",
    "methodology_anchors": ["REAF", "AECE", "AEAT Manual Práctico"],
    "typical_latency_ms": 2500,
    "version": "v1.0.2026-05-17",
}


ALL_TOOLS: list[dict] = [
    REVISION_FISCAL_TOOL,
]


def get_tool(name: str) -> dict | None:
    for t in ALL_TOOLS:
        if t["name"] == name:
            return t
    return None


def openai_tool_schemas() -> list[dict]:
    return [{
        "type": "function",
        "function": {
            "name":        t["name"],
            "description": t["description"],
            "parameters":  t["parameters"],
        },
    } for t in ALL_TOOLS]


def intent_index() -> dict[str, str]:
    out: dict[str, str] = {}
    for t in ALL_TOOLS:
        for phrase in t.get("intent_phrases", []):
            out[phrase.lower()] = t["name"]
    return out
