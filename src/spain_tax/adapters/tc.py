"""Tribunal Constitucional adapter.

Source: tribunalconstitucional.es

Sentencias TC tributarias — important but rare. They define the
constitutional ceiling on every tax decision (e.g., sentencia plusvalía
2021 que declaró inconstitucional el cálculo objetivo).
"""

from __future__ import annotations
import re
from datetime import date, datetime
from typing import AsyncIterable

from spain_tax.adapters._protocol import Adapter, AdapterParseError
from spain_tax.schema.norm import Norm
from spain_tax.schema.enums import NormKind, BindingForce, Jurisdiction, Branch


BASE = "https://www.tribunalconstitucional.es"
SEARCH_URL = f"{BASE}/es/jurisprudencia/Paginas/buscador.aspx"

_STC_RX = re.compile(r"\bSTC\s+(\d{1,4})/(\d{4})\b", re.IGNORECASE)


class TCAdapter:
    channel_id = "tc"
    parser_version = "tc@1.0"

    async def seeds(self) -> AsyncIterable[str]:
        # TC publishes by año + materia
        today = date.today()
        for year in range(today.year, 2009, -1):
            yield f"{SEARCH_URL}?ejercicio={year}&materia=tributaria"

    async def parse_index(self, html: str, source_url: str) -> AsyncIterable[str]:
        # Detail URLs include /SentenciasTraductor/Sentencia/{id}.html
        link_rx = re.compile(r'href="(/es/jurisprudencia/[^"]+\.aspx[^"]*)"', re.IGNORECASE)
        seen: set[str] = set()
        for m in link_rx.finditer(html):
            url = m.group(1)
            if not url.startswith("http"):
                url = BASE + url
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
            raise AdapterParseError(self.channel_id, source_url, "", "TC PDF parsing deferred to v1.1")

        html = raw.decode("utf-8", errors="replace")
        tree = HTMLParser(html)
        for sel in ("nav", "footer", "script", "style", "header"):
            for n in tree.css(sel):
                n.decompose()

        m = _STC_RX.search(html) or _STC_RX.search(source_url)
        if not m:
            raise AdapterParseError(self.channel_id, source_url, html[:1000],
                                     "could not extract STC id")
        num, year = m.group(1), m.group(2)

        title_node = tree.css_first("h1, .titulo")
        title = title_node.text(strip=True) if title_node else f"STC {num}/{year}"

        body_node = tree.css_first("#contenido, .documento, body")
        body_md = body_node.text(separator="\n", strip=True) if body_node else ""

        return Norm(
            canonical_id=self.doc_id(source_url, {"num": num, "year": year}),
            kind=NormKind.SENTENCIA,
            natural_id=f"STC {num}/{year}",
            title=title[:300],
            actor_jurisdiction=Jurisdiction.CONST,
            actor_branch=Branch.JUDICIAL,
            actor_organism="TC",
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
        )

    def doc_id(self, source_url: str, parsed: dict) -> str:
        num = parsed.get("num") or "0"
        year = parsed.get("year") or "0000"
        return f"ES.STC.{int(num):04d}.{year}"
