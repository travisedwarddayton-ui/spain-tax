"""EUR-Lex adapter — EU directives + reglamentos.

Source: eur-lex.europa.eu

CELEX format URLs:
  https://eur-lex.europa.eu/legal-content/ES/TXT/HTML/?uri=CELEX:32006L0112
  → Directiva 2006/112/CE (IVA Directive — central for ES IVA)

Canonical ids:
  EU.DIR.{YYYY}.{NNN}     for directives
  EU.REG.{NNN}.{YYYY}     for regulations
"""

from __future__ import annotations
import re
from datetime import datetime
from typing import AsyncIterable

from spain_tax.adapters._protocol import Adapter, AdapterParseError
from spain_tax.schema.norm import Norm
from spain_tax.schema.enums import NormKind, BindingForce, Jurisdiction, Branch


# Curated seed of EU norms most relevant to autónomos + accountants
SEED_CELEX = [
    "32006L0112",   # IVA Directive
    "32016L1164",   # ATAD I
    "32017L0952",   # ATAD II
    "32011L0016",   # DAC1
    "32018L0822",   # DAC6 (mandatory disclosure)
    "32013R0952",   # CAU (Customs Code)
    "32002R1606",   # NIIF endosadas
]

CELEX_HTML_URL = "https://eur-lex.europa.eu/legal-content/ES/TXT/HTML/?uri=CELEX:{celex}"

_CELEX_DIR_RX = re.compile(r"3(\d{4})L(\d{4})")
_CELEX_REG_RX = re.compile(r"3(\d{4})R(\d{4})")


class EURLexAdapter:
    channel_id = "eurlex"
    parser_version = "eurlex@1.0"

    async def seeds(self) -> AsyncIterable[str]:
        for celex in SEED_CELEX:
            yield CELEX_HTML_URL.format(celex=celex)

    async def parse_index(self, html: str, source_url: str) -> AsyncIterable[str]:
        # EUR-Lex pages link to amending acts via CELEX references
        celex_rx = re.compile(r"CELEX:(\d{1}[\dA-Z]{6,12})", re.IGNORECASE)
        seen: set[str] = set()
        for m in celex_rx.finditer(html):
            celex = m.group(1)
            url = CELEX_HTML_URL.format(celex=celex)
            if url in seen:
                continue
            seen.add(url)
            yield url

    async def parse_doc(self, raw: bytes, source_url: str, content_type: str) -> Norm:
        try:
            from selectolax.parser import HTMLParser
        except ImportError as e:
            raise AdapterParseError(self.channel_id, source_url, "", f"selectolax required: {e}")

        html = raw.decode("utf-8", errors="replace")
        tree = HTMLParser(html)
        for sel in ("nav", "footer", "script", "style", "header"):
            for n in tree.css(sel):
                n.decompose()

        celex = self._extract_celex(source_url)
        if not celex:
            raise AdapterParseError(self.channel_id, source_url, html[:1000],
                                     "could not extract CELEX from URL")

        title_node = tree.css_first("h1, p.title, title")
        title = title_node.text(strip=True) if title_node else f"EU CELEX {celex}"

        body_node = tree.css_first("#document1, .DocumentArea, body")
        body_md = body_node.text(separator="\n", strip=True) if body_node else ""

        kind, canonical_id = self._kind_and_id(celex)

        return Norm(
            canonical_id=canonical_id,
            kind=kind,
            natural_id=f"CELEX:{celex}",
            title=title[:300],
            actor_jurisdiction=Jurisdiction.EU,
            actor_branch=Branch.LEGISLATIVO,
            actor_organism="Consejo",
            channel_id=self.channel_id,
            source_url=source_url,
            raw_uri="",
            raw_sha="",
            fetched_at=datetime.utcnow(),
            parser_version=self.parser_version,
            license="open",
            binding_force=BindingForce.PRIMARIA,
            consolidated=True,
            vigencia_status="vigente",
            body_md=body_md,
            body_chars=len(body_md),
        )

    def doc_id(self, source_url: str, parsed: dict) -> str:
        celex = self._extract_celex(source_url) or parsed.get("celex", "")
        _kind, cid = self._kind_and_id(celex)
        return cid

    @staticmethod
    def _extract_celex(url: str) -> str:
        m = re.search(r"CELEX:(\d{1}[\dA-Z]{6,12})", url, re.IGNORECASE)
        return m.group(1) if m else ""

    @staticmethod
    def _kind_and_id(celex: str) -> tuple[NormKind, str]:
        m = _CELEX_DIR_RX.match(celex)
        if m:
            year = m.group(1)
            num = int(m.group(2))
            return NormKind.DIRECTIVA, f"EU.DIR.{year}.{num}"
        m = _CELEX_REG_RX.match(celex)
        if m:
            year = m.group(1)
            num = int(m.group(2))
            return NormKind.REGLAMENTO_EU, f"EU.REG.{num}.{year}"
        return NormKind.REGLAMENTO_EU, f"EU.CELEX.{celex}"
