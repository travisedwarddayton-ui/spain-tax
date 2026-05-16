"""CENDOJ adapter — Centro de Documentación Judicial.

Source: poderjudicial.es/search

CENDOJ is the official judicial documentation centre. Sentencias from:
  - Tribunal Supremo (TS), Sala 3ª (Contencioso-Administrativo) — fiscal
  - Audiencia Nacional (AN), Sala 3ª
  - 17 Tribunales Superiores de Justicia (TSJ), Salas Cont-Adm

Canonical_id forms:
  ES.STS.{NNNN}.{YYYY}.S3
  ES.SAN.{NNNN}.{YYYY}.S3
  ES.STSJ.{REGION}.{NNNN}.{YYYY}

Anti-bot: CENDOJ has captcha + session cookies. Production flow uses
Playwright with sessions + jittered backoff (per channels.yaml).
v1 parser handles the rendered detail page; discovery via Playwright
search is wired in service/browser_pool.py.
"""

from __future__ import annotations
import re
from datetime import date, datetime
from typing import AsyncIterable

from spain_tax.adapters._protocol import Adapter, AdapterParseError
from spain_tax.schema.norm import Norm
from spain_tax.schema.enums import NormKind, BindingForce, Jurisdiction, Branch


SEARCH_URL = "https://www.poderjudicial.es/search/openDocument.action"

# CENDOJ ROJ identifiers: e.g. STS 1234/2024, SAN 567/2023, STSJ MAD 89/2024
_ROJ_RX = re.compile(
    r"\b(STS|SAN|STSJ)\s+(?:([A-Z]{2,4})\s+)?(\d{1,5})/(\d{4})\b",
    re.IGNORECASE,
)
# CENDOJ document id: 28079130012024100123 (28 chars, jurisdiction-specific)
_CENDOJ_ID_RX = re.compile(r"\b(\d{20,28})\b")

REGION_CODES = {
    "MAD": "Madrid", "CAT": "Cataluña", "VAL": "Valencia", "AND": "Andalucía",
    "PV": "País Vasco", "GAL": "Galicia", "AST": "Asturias", "CAN": "Canarias",
    "BAL": "Baleares", "ARA": "Aragón", "CYL": "Castilla-León", "CLM": "Castilla-La Mancha",
    "EXT": "Extremadura", "MUR": "Murcia", "RIO": "La Rioja", "NAV": "Navarra",
    "CNT": "Cantabria", "CEU": "Ceuta", "MEL": "Melilla",
}


class CendojAdapter:
    channel_id = "cendoj"
    parser_version = "cendoj@1.0"

    async def seeds(self) -> AsyncIterable[str]:
        # CENDOJ search filtered to Sala 3ª + materia tributaria
        # Real seeds use the Playwright pool for the rendered search form
        yield SEARCH_URL + "?TS=Sala3+materia=tributaria"
        yield SEARCH_URL + "?AN=Sala3+materia=tributaria"

    async def parse_index(self, html: str, source_url: str) -> AsyncIterable[str]:
        """Extract sentencia detail URLs from CENDOJ search results.

        Detail URLs include a CENDOJ document id; we yield via openDocument.
        """
        seen: set[str] = set()
        for m in _CENDOJ_ID_RX.finditer(html):
            doc_id = m.group(1)
            url = f"https://www.poderjudicial.es/search/openDocument.action?id={doc_id}"
            if url in seen:
                continue
            seen.add(url)
            yield url

    async def parse_doc(self, raw: bytes, source_url: str, content_type: str) -> Norm:
        try:
            from selectolax.parser import HTMLParser
        except ImportError as e:
            raise AdapterParseError(self.channel_id, source_url, "", f"selectolax required: {e}")

        if "pdf" in content_type:
            raise AdapterParseError(self.channel_id, source_url, "",
                                     "CENDOJ PDF parsing deferred to v1.1")

        html = raw.decode("utf-8", errors="replace")
        tree = HTMLParser(html)
        for sel in ("nav", "footer", "script", "style", "header"):
            for n in tree.css(sel):
                n.decompose()

        # Detect anti-bot interstitials early (cloudflare / captcha / robot.txt blocks)
        if any(s in html.lower() for s in
               ("captcha", "cf-browser-verification", "just a moment", "human verification")):
            raise AdapterParseError(self.channel_id, source_url, html[:1000],
                                     "anti-bot challenge — escalate to Playwright + HITL")

        # Extract ROJ id from the document body
        roj_match = _ROJ_RX.search(html)
        if not roj_match:
            raise AdapterParseError(self.channel_id, source_url, html[:1000],
                                     "could not extract ROJ identifier")
        tribunal, region, num, year = roj_match.group(1).upper(), roj_match.group(2), \
                                       roj_match.group(3), roj_match.group(4)

        title_node = tree.css_first("h1, .titulo, .documento-titulo")
        title = title_node.text(strip=True) if title_node else f"{tribunal} {num}/{year}"

        body_node = tree.css_first("#contenido, .documento, body")
        body_md = body_node.text(separator="\n", strip=True) if body_node else ""
        factual_summary = self._extract_antecedentes(body_md)

        organism_map = {
            "STS": "TS_S3",
            "SAN": "AN_S3",
            "STSJ": "TSJ",
        }
        organism = organism_map.get(tribunal, tribunal)

        canonical_id = self.doc_id(source_url, {
            "tribunal": tribunal, "region": region, "num": num, "year": year,
        })

        return Norm(
            canonical_id=canonical_id,
            kind=NormKind.SENTENCIA,
            natural_id=f"{tribunal} {region or ''} {num}/{year}".strip(),
            title=title[:300],
            actor_jurisdiction=Jurisdiction.ESTADO,
            actor_branch=Branch.JUDICIAL,
            actor_organism=organism,
            channel_id=self.channel_id,
            source_url=source_url,
            raw_uri="",
            raw_sha="",
            fetched_at=datetime.utcnow(),
            parser_version=self.parser_version,
            license="public_domain",
            binding_force=BindingForce.JURISPRUDENCIAL,
            consolidated=False,
            vigencia_status="vigente",
            body_md=body_md,
            body_chars=len(body_md),
            factual_summary=factual_summary,
        )

    def doc_id(self, source_url: str, parsed: dict) -> str:
        tribunal = (parsed.get("tribunal") or "").upper()
        num = parsed.get("num") or ""
        year = parsed.get("year") or ""
        region = parsed.get("region") or ""
        if tribunal == "STS":
            return f"ES.STS.{int(num):04d}.{year}.S3"
        if tribunal == "SAN":
            return f"ES.SAN.{int(num):04d}.{year}.S3"
        if tribunal == "STSJ":
            return f"ES.STSJ.{region.upper() or 'XXX'}.{int(num):04d}.{year}"
        return f"ES.{tribunal}.{num}.{year}"

    @staticmethod
    def _extract_antecedentes(body: str) -> str:
        for marker in ("ANTECEDENTES DE HECHO", "Antecedentes de hecho", "HECHOS PROBADOS"):
            idx = body.find(marker)
            if idx >= 0:
                start = idx + len(marker)
                end_markers = ("FUNDAMENTOS DE DERECHO", "Fundamentos de derecho", "FALLO", "FALLAMOS")
                end_idx = len(body)
                for em in end_markers:
                    e = body.find(em, start)
                    if e >= 0:
                        end_idx = min(end_idx, e)
                return body[start:end_idx].strip()[:4000]
        return ""
