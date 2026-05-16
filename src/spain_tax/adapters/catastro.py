"""Catastro adapter — circulares + ponencias de valores.

Source: catastro.minhap.es / sedecatastro.gob.es

Catastro publishes circulares y ponencias de valores que afectan a IBI,
plusvalía, e imputación de rentas inmobiliarias en IRPF.
"""

from __future__ import annotations
import re
from datetime import datetime
from typing import AsyncIterable

from spain_tax.adapters._protocol import Adapter, AdapterParseError
from spain_tax.schema.norm import Norm
from spain_tax.schema.enums import NormKind, BindingForce, Jurisdiction, Branch


BASE = "https://www.catastro.minhap.es"
INDEX = f"{BASE}/esp/normativa.asp"


class CatastroAdapter:
    channel_id = "catastro"
    parser_version = "catastro@1.0"

    async def seeds(self) -> AsyncIterable[str]:
        yield INDEX

    async def parse_index(self, html: str, source_url: str) -> AsyncIterable[str]:
        link_rx = re.compile(r'href="([^"]+(?:circular|ponencia|orden)[^"]*\.(?:html|pdf))"', re.IGNORECASE)
        seen: set[str] = set()
        for m in link_rx.finditer(html):
            url = m.group(1)
            if not url.startswith("http"):
                url = BASE + ("" if url.startswith("/") else "/") + url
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
            raise AdapterParseError(self.channel_id, source_url, "", "Catastro PDF deferred")
        html = raw.decode("utf-8", errors="replace")
        tree = HTMLParser(html)
        for sel in ("nav", "footer", "script", "style", "header"):
            for n in tree.css(sel):
                n.decompose()
        title_node = tree.css_first("h1, .titulo, title")
        title = title_node.text(strip=True) if title_node else "Catastro doc"
        body_node = tree.css_first("#contenido, body")
        body_md = body_node.text(separator="\n", strip=True) if body_node else ""
        return Norm(
            canonical_id=self.doc_id(source_url, {}),
            kind=NormKind.INSTRUCCION, natural_id=source_url.rsplit("/", 1)[-1][:60],
            title=title[:300],
            actor_jurisdiction=Jurisdiction.ESTADO, actor_branch=Branch.REGULADOR,
            actor_organism="Catastro",
            channel_id=self.channel_id, source_url=source_url,
            raw_uri="", raw_sha="", fetched_at=datetime.utcnow(),
            parser_version=self.parser_version, license="public_domain",
            binding_force=BindingForce.REGLAMENTARIA,
            body_md=body_md, body_chars=len(body_md),
        )

    def doc_id(self, source_url: str, parsed: dict) -> str:
        slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", source_url.rsplit("/", 1)[-1])[:60]
        return f"ES.CATASTRO.{slug}" if slug else "ES.CATASTRO.unknown"
