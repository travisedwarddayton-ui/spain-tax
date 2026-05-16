"""Foral Navarra adapter.

Source: navarra.es (BON — Boletín Oficial de Navarra)
        hacienda.navarra.es (Hacienda Foral consultas)

Navarra has its own tax system per Convenio Económico — Ley Foral General
Tributaria (LF 13/2000), Ley Foral del IRPF, etc.

Canonical:
  NAV.LF.{NNN}.{YYYY}        Ley Foral
  NAV.HF.{vnum}.{YYYY}       Consulta Hacienda Foral
"""

from __future__ import annotations
import re
from datetime import date, datetime
from typing import AsyncIterable

from spain_tax.adapters._protocol import Adapter, AdapterParseError
from spain_tax.schema.norm import Norm
from spain_tax.schema.enums import NormKind, BindingForce, Jurisdiction, Branch


BON_BASE = "https://bon.navarra.es"


class BONAdapter:
    channel_id = "bon"
    parser_version = "bon@1.0"
    host = "navarra.es"

    async def seeds(self) -> AsyncIterable[str]:
        today = date.today()
        for offset in range(0, 90):
            d = date.fromordinal(today.toordinal() - offset)
            yield f"{BON_BASE}/sumarios/{d.strftime('%Y/%m/%d')}"

    async def parse_index(self, html: str, source_url: str) -> AsyncIterable[str]:
        link_rx = re.compile(r'href="(/[^"]+(?:ley-foral|orden-foral|decreto-foral)[^"]*)"', re.IGNORECASE)
        seen: set[str] = set()
        for m in link_rx.finditer(html):
            url = BON_BASE + m.group(1)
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
            raise AdapterParseError(self.channel_id, source_url, "", "BON PDF deferred to v1.1")
        html = raw.decode("utf-8", errors="replace")
        tree = HTMLParser(html)
        for sel in ("nav", "footer", "script", "style", "header"):
            for n in tree.css(sel):
                n.decompose()
        title_node = tree.css_first("h1, h2, .titulo")
        title = title_node.text(strip=True) if title_node else "BON doc"
        body_node = tree.css_first("#contenido, .documento, body")
        body_md = body_node.text(separator="\n", strip=True) if body_node else ""

        # Ley Foral N/YYYY
        m = re.search(r"\bLey\s+Foral\s+(\d{1,3})/(\d{4})", html, re.IGNORECASE)
        if m:
            num, year = m.group(1), m.group(2)
            canonical_id = f"NAV.LF.{num}.{year}"
        else:
            slug = source_url.rstrip("/").rsplit("/", 1)[-1][:60]
            canonical_id = f"NAV.LF.{slug}"

        return Norm(
            canonical_id=canonical_id, kind=NormKind.NORMA_FORAL,
            natural_id=canonical_id, title=title[:300],
            actor_jurisdiction=Jurisdiction.FORAL_NAV,
            actor_branch=Branch.LEGISLATIVO,
            actor_organism="ParlamentoNavarra",
            channel_id=self.channel_id, source_url=source_url,
            raw_uri="", raw_sha="", fetched_at=datetime.utcnow(),
            parser_version=self.parser_version, license="public_domain",
            binding_force=BindingForce.PRIMARIA,
            body_md=body_md, body_chars=len(body_md),
        )

    def doc_id(self, source_url: str, parsed: dict) -> str:
        num = parsed.get("num") or ""
        year = parsed.get("year") or ""
        if num and year:
            return f"NAV.LF.{num}.{year}"
        slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", source_url.rstrip("/").rsplit("/", 1)[-1])[:60]
        return f"NAV.LF.{slug}"


class HFNavarraAdapter:
    """Hacienda Foral Navarra consultas."""
    channel_id = "hf_navarra"
    parser_version = "hf_navarra@1.0"

    async def seeds(self) -> AsyncIterable[str]:
        yield "https://hacienda.navarra.es/consultas/"

    async def parse_index(self, html: str, source_url: str) -> AsyncIterable[str]:
        link_rx = re.compile(r'href="(/consultas/[^"]+)"', re.IGNORECASE)
        seen: set[str] = set()
        for m in link_rx.finditer(html):
            url = "https://hacienda.navarra.es" + m.group(1)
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
        title_node = tree.css_first("h1, h2")
        title = title_node.text(strip=True) if title_node else "HF Navarra consulta"
        body_node = tree.css_first("#contenido, body")
        body_md = body_node.text(separator="\n", strip=True) if body_node else ""

        return Norm(
            canonical_id=self.doc_id(source_url, {}),
            kind=NormKind.CONSULTA, natural_id=source_url.rstrip("/").rsplit("/", 1)[-1][:60],
            title=title[:300],
            actor_jurisdiction=Jurisdiction.FORAL_NAV, actor_branch=Branch.DOCTRINAL,
            actor_organism="HaciendaForal_Navarra",
            channel_id=self.channel_id, source_url=source_url,
            raw_uri="", raw_sha="", fetched_at=datetime.utcnow(),
            parser_version=self.parser_version, license="public_domain",
            binding_force=BindingForce.DOCTRINAL_VINCULANTE,
            body_md=body_md, body_chars=len(body_md),
        )

    def doc_id(self, source_url: str, parsed: dict) -> str:
        slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", source_url.rstrip("/").rsplit("/", 1)[-1])[:60]
        return f"NAV.HF.{slug}" if slug else "NAV.HF.unknown"
