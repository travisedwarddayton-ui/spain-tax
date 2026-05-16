"""AECA adapter — pronunciamientos contables (soft).

Source: aeca.es

AECA (Asociación Española de Contabilidad y Administración de Empresas)
publishes Documentos with technical accounting positions. Soft binding;
sometimes cited by ICAC.
"""

from __future__ import annotations
import re
from datetime import datetime
from typing import AsyncIterable

from spain_tax.adapters._protocol import Adapter, AdapterParseError
from spain_tax.schema.norm import Norm
from spain_tax.schema.enums import NormKind, BindingForce, Jurisdiction, Branch


BASE = "https://www.aeca.es"
DOC_INDEX = f"{BASE}/publicaciones-aeca/documentos-aeca/"


class AECAAdapter:
    channel_id = "aeca"
    parser_version = "aeca@1.0"

    async def seeds(self) -> AsyncIterable[str]:
        yield DOC_INDEX

    async def parse_index(self, html: str, source_url: str) -> AsyncIterable[str]:
        link_rx = re.compile(r'href="(/[^"]+(?:documento|principio)[^"]*)"', re.IGNORECASE)
        seen: set[str] = set()
        for m in link_rx.finditer(html):
            url = BASE + m.group(1) if m.group(1).startswith("/") else m.group(1)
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
            raise AdapterParseError(self.channel_id, source_url, "", "AECA PDF deferred to v1.1")
        html = raw.decode("utf-8", errors="replace")
        tree = HTMLParser(html)
        for sel in ("nav", "footer", "script", "style", "header"):
            for n in tree.css(sel):
                n.decompose()
        title_node = tree.css_first("h1, .titulo")
        title = title_node.text(strip=True) if title_node else "AECA documento"
        body_node = tree.css_first("#content, body")
        body_md = body_node.text(separator="\n", strip=True) if body_node else ""
        return Norm(
            canonical_id=self.doc_id(source_url, {}),
            kind=NormKind.RESOLUCION, natural_id=source_url.rstrip("/").rsplit("/", 1)[-1][:60],
            title=title[:300],
            actor_jurisdiction=Jurisdiction.ESTADO, actor_branch=Branch.SOFT,
            actor_organism="AECA",
            channel_id=self.channel_id, source_url=source_url,
            raw_uri="", raw_sha="", fetched_at=datetime.utcnow(),
            parser_version=self.parser_version, license="restricted_with_citation",
            binding_force=BindingForce.SOFT,
            body_md=body_md, body_chars=len(body_md),
        )

    def doc_id(self, source_url: str, parsed: dict) -> str:
        slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", source_url.rstrip("/").rsplit("/", 1)[-1])[:60]
        return f"ES.AECA.{slug}" if slug else "ES.AECA.unknown"
