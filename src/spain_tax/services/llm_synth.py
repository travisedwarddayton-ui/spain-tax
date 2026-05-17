"""Synthesizer — BYO via OPENAI_BASE_URL.

Defaults to Travis's local Qwen3.6 (per feedback_local_only). Cloud option
documented for downstream deployers (Anthropic Haiku 4.5 with prompt caching
recommended for speed-sensitive accountant-firm deployments).

Two prompt templates:
  - 'autonomo' — plain language, "what you owe / what you file", citations folded in
  - 'accountant' — full citation chain, binding-force tier, conflicting positions, deadlines

ENV:
  SYNTH_BASE_URL  default http://127.0.0.1:8080/v1
  SYNTH_MODEL     default qwen3.6-27b
  SYNTH_API_KEY   default sk-local-workbench
  SYNTH_MAX_TOK   default 1500
  SYNTH_TIMEOUT_S default 30
"""

from __future__ import annotations
import os

# SYNTH inherits from VLLM_EXTRACTOR_* when its own envs aren't set —
# single-process deployments don't need three matching base-URL vars.
# Override SYNTH_BASE_URL / SYNTH_MODEL to point synth at a different
# model (e.g. a larger qwen for higher-quality answer rendering).
SYNTH_BASE_URL = (os.environ.get("SYNTH_BASE_URL")
                   or os.environ.get("VLLM_EXTRACTOR_BASE_URL")
                   or "http://127.0.0.1:8080/v1")
SYNTH_MODEL = (os.environ.get("SYNTH_MODEL")
                or os.environ.get("VLLM_EXTRACTOR_MODEL")
                or "qwen3.6-27b")
SYNTH_API_KEY = os.environ.get("SYNTH_API_KEY", "sk-local-workbench")
SYNTH_MAX_TOK = int(os.environ.get("SYNTH_MAX_TOK", "1500"))
SYNTH_TIMEOUT_S = float(os.environ.get("SYNTH_TIMEOUT_S", "30"))

_CLIENT = None


def _client():
    global _CLIENT
    if _CLIENT is None:
        from openai import AsyncOpenAI
        _CLIENT = AsyncOpenAI(
            base_url=SYNTH_BASE_URL, api_key=SYNTH_API_KEY,
            timeout=SYNTH_TIMEOUT_S,
        )
    return _CLIENT


_AUTONOMO_SYSTEM = """Eres un asesor fiscal claro y directo para autónomos
españoles. Recibes una lista priorizada de movimientos fiscales con su
impacto estimado en €. Tu trabajo:

1. Resumir cada movimiento en lenguaje llano (sin jerga jurídica innecesaria).
2. Decir cuánto ahorra (€) y por qué.
3. Mencionar la cita defensiva (DGT consulta, TS sentencia) entre paréntesis,
   sin desviar la atención.
4. Señalar plazos críticos.
5. Avisar de riesgos en lenguaje sencillo cuando los hay.

Formato: markdown. Cada movimiento como una sección con título corto.
Termina con "## Próximos pasos" listando 1-3 acciones concretas.

NO inventes números. NO inventes citas. Si la información es incompleta,
dilo explícitamente."""


_ACCOUNTANT_SYSTEM = """Eres un asesor para profesionales del despacho
contable. Recibes una lista priorizada de movimientos fiscales para un
cliente autónomo o sociedad. Tu trabajo:

1. Para cada movimiento: tipo de palanca, fundamento legal (citar artículo
   y norma), doctrina vinculante de respaldo (DGT V-number, TEAC),
   jurisprudencia concordante o conflictiva si la conoces, plazo,
   reversibilidad, y riesgo (likelihood × cost si están disponibles).
2. Indicar campos del modelo afectado (modelo 130 casilla X, modelo 100
   casilla Y) cuando proceda.
3. Señalar levers que entran en conflicto con el régimen actual del cliente.
4. Si dos movimientos compiten, recomendar el dominante con fundamento.

Formato: markdown estructurado con tabla resumen al final.

NO inventes números. NO inventes citas. NO uses "aproximadamente" cuando
hay un número exacto en los datos."""


async def synthesize(
    ranked: list[dict],
    audience: str,
    period_year: int,
    *,
    consolidated_findings: list[dict] | None = None,
    severity_counts: dict[str, int] | None = None,
    overall_verdict: str = "compliant",
) -> str:
    """Audience-tuned synthesis. Returns unified pre-audit + optimise markdown.

    Backward-compatible: legacy callers passing only (ranked, audience,
    period_year) still get the lever-only narrative.

    The audit findings are pre-computed by the audit branch — the LLM
    NEVER changes numbers or invents findings; it only renders them in
    the audience's register. If the LLM is unreachable, _fallback_markdown
    emits the same structure deterministically.
    """
    findings = consolidated_findings or []
    severity_counts = severity_counts or {}

    if not ranked and not findings:
        return ("## Sin datos suficientes\n\nNo se han identificado palancas "
                "ni hallazgos de auditoría con los datos disponibles. Verifique "
                "la ingesta de Holded y la clasificación de gastos.")

    system = _ACCOUNTANT_SYSTEM if audience == "accountant" else _AUTONOMO_SYSTEM
    if findings:
        # Audit-mode instruction layered on top of the audience template
        system = system + (
            "\n\nADEMÁS: vas a recibir hallazgos de auditoría con severidad "
            "(ok/warning/deficit/missing/inapplicable/opportunity). Para cada "
            "uno, redacta 1-2 frases explicando QUÉ se detectó y QUÉ acción "
            "tomar. NO cambies números. NO omitas citas. Si falta una "
            "declaración (severidad=missing), recomienda presentarla con la "
            "cita del modelo + fecha límite."
        )

    user_msg = _build_user_message(
        ranked, findings, severity_counts, overall_verdict, period_year, audience,
    )

    try:
        client = _client()
        resp = await client.chat.completions.create(
            model=SYNTH_MODEL,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user_msg},
            ],
            temperature=0.2,
            max_tokens=SYNTH_MAX_TOK,
        )
        return resp.choices[0].message.content or "(sin respuesta)"
    except Exception as e:
        # Don't fail the whole call — render deterministically.
        return _fallback_markdown(
            ranked, audience, period_year, error=str(e),
            consolidated_findings=findings,
            severity_counts=severity_counts,
            overall_verdict=overall_verdict,
        )


def _build_user_message(ranked, findings, severity_counts, verdict,
                         period_year, audience) -> str:
    msg = (f"Periodo fiscal: {period_year}\n"
           f"Audiencia: {audience}\n"
           f"Veredicto global: {verdict}\n"
           f"Recuento por severidad: {dict(severity_counts)}\n\n")
    if findings:
        msg += f"=== {len(findings)} HALLAZGOS DE AUDITORÍA ===\n\n"
        # Group by severity for readable output
        from collections import defaultdict
        by_sev = defaultdict(list)
        for f in findings:
            by_sev[f["severity"]].append(f)
        order = ["deficit", "missing", "warning", "contradiction",
                 "opportunity", "ok", "inapplicable"]
        for sev in order:
            for f in by_sev.get(sev, []):
                msg += (
                    f"[{sev.upper()}] {f['obligation_label']}\n"
                    f"  Modelo: {f.get('form_code','—')}  "
                    f"Plazo: {f.get('deadline','—')}\n"
                    f"  Declarado: {f['detected_value']:.2f} €  "
                    f"Esperado: {f['expected_value']:.2f} €  "
                    f"Δ: {f['delta_eur']:+.2f} €\n"
                    f"  Citas: {', '.join(f['citations'][:4])}\n"
                    f"  Nota: {f.get('note','')}\n\n"
                )
    if ranked:
        msg += f"=== {min(len(ranked), 10)} OPORTUNIDADES DE AHORRO (palancas) ===\n\n"
        for i, l in enumerate(ranked[:10], 1):
            msg += (
                f"{i}. {l.get('lever_id', '?')}\n"
                f"   Δbase: {l.get('delta_base_eur', 0):.2f} €  "
                f"Δcuota: {l.get('delta_quota_eur', 0):.2f} €  "
                f"Riesgo: {l.get('risk', 'medio')}\n"
                f"   Citas: {', '.join(l.get('citations', [])[:4]) or '(ninguna)'}\n"
                f"   Plazo: {l.get('deadline_iso') or '(sin plazo)'}\n\n"
            )
    return msg


def _fallback_markdown(
    ranked: list[dict], audience: str, period_year: int, error: str,
    *,
    consolidated_findings: list[dict] | None = None,
    severity_counts: dict[str, int] | None = None,
    overall_verdict: str = "compliant",
) -> str:
    """When the synth LLM is unreachable, render a structured table directly.

    Same content as the LLM version (deterministic — every number and
    citation comes from the upstream graph, not from the LLM). This is
    actually the "ground truth" view; the LLM only adds narrative around
    the same facts.
    """
    findings = consolidated_findings or []
    severity_counts = severity_counts or {}
    out: list[str] = []
    out.append(f"# Pre-auditoría fiscal — {period_year}")
    if error:
        out.append(f"_Síntesis LLM no disponible ({error[:80]}); informe tabular directo._")
    out.append("")
    out.append(f"**Veredicto global:** `{overall_verdict}`")
    out.append(f"**Recuento por severidad:** {dict(severity_counts)}")
    out.append("")

    if findings:
        out.append(f"## Hallazgos de auditoría ({len(findings)})")
        out.append("")
        out.append("| Severidad | Obligación | Modelo | Δ € | Plazo | Citas |")
        out.append("|-----------|------------|--------|-----|-------|-------|")
        for f in findings:
            cites = ", ".join(f["citations"][:2])
            if len(f["citations"]) > 2:
                cites += f" (+{len(f['citations'])-2})"
            out.append(
                f"| `{f['severity']}` | {f['obligation_label'][:55]} | "
                f"{f.get('form_code','—')} | {f['delta_eur']:+.2f} | "
                f"{f.get('deadline','—')} | {cites} |"
            )
        out.append("")

    if ranked:
        out.append(f"## Oportunidades de ahorro (palancas) — top {min(len(ranked), 15)}")
        out.append("")
        out.append("| # | Palanca | Δbase € | Δcuota € | Riesgo | Plazo |")
        out.append("|---|---------|---------|----------|--------|-------|")
        for i, l in enumerate(ranked[:15], 1):
            out.append(
                f"| {i} | `{l.get('lever_id','?')}` | "
                f"{l.get('delta_base_eur',0):.2f} | {l.get('delta_quota_eur',0):.2f} | "
                f"{l.get('risk','medio')} | {l.get('deadline_iso') or '—'} |"
            )
        out.append("")
    return "\n".join(out)
