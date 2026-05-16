"""TGSS adapter — Tesorería General de la Seguridad Social.

Source: seg-social.es

TGSS publishes resoluciones, criterios técnicos, and circulares relating
to RETA cotización. Since RD 504/2022, the cuota RETA is computed from
ingresos reales — making TGSS rules core to autónomo planning.

Key doc kinds:
  - Boletín Información Sociolaboral (BISS) — monthly
  - Criterios técnicos del INSS (interpretive)
  - Resoluciones TGSS

Site is mostly static HTML + PDFs. v1: HTML pages only; PDF deferred.
"""

from __future__ import annotations
import re
from datetime import datetime
from typing import AsyncIterable

from spain_tax.adapters._protocol import Adapter, AdapterParseError
from spain_tax.schema.norm import Norm
from spain_tax.schema.enums import NormKind, BindingForce, Jurisdiction, Branch


BASE = "https://www.seg-social.es"
INDEX_URLS = [
    f"{BASE}/wps/portal/wss/internet/Trabajadores/Trabajadores/AutonomosTrabajadorPorCuentaPropia",
    f"{BASE}/wps/portal/wss/internet/Empresarios/EmpresariosCotizacionRecaudacion",
    f"{BASE}/wps/portal/wss/internet/InformacionUtil/Normativa",
]


class TGSSAdapter:
    channel_id = "seg_social"
    parser_version = "tgss@1.0"

    async def seeds(self) -> AsyncIterable[str]:
        for u in INDEX_URLS:
            yield u

    async def parse_index(self, html: str, source_url: str) -> AsyncIterable[str]:
        """Extract /wps/portal/wss/.../<page>.html links."""
        link_rx = re.compile(r'href="(/wps/portal/wss/[^"]+(?:\.html|/!ut/[^"]+))"', re.IGNORECASE)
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
            raise AdapterParseError(self.channel_id, source_url, "",
                                     "TGSS PDF parsing deferred to v1.1")

        html = raw.decode("utf-8", errors="replace")
        tree = HTMLParser(html)
        for sel in ("nav", "footer", "script", "style", "header"):
            for n in tree.css(sel):
                n.decompose()

        title_node = tree.css_first("h1, h2.titulo, .documento-titulo")
        title = title_node.text(strip=True) if title_node else "TGSS"

        body_node = tree.css_first("#contenido, .documento, body")
        body_md = body_node.text(separator="\n", strip=True) if body_node else ""

        return Norm(
            canonical_id=self.doc_id(source_url, {"title": title}),
            kind=NormKind.RESOLUCION,
            natural_id=source_url.rstrip("/").rsplit("/", 1)[-1][:60],
            title=title[:300],
            actor_jurisdiction=Jurisdiction.ESTADO,
            actor_branch=Branch.SEGURIDAD_SOCIAL,
            actor_organism="TGSS",
            channel_id=self.channel_id,
            source_url=source_url,
            raw_uri="",
            raw_sha="",
            fetched_at=datetime.utcnow(),
            parser_version=self.parser_version,
            license="public_domain",
            binding_force=BindingForce.DOCTRINAL_VINCULANTE,
            consolidated=True,
            vigencia_status="vigente",
            body_md=body_md,
            body_chars=len(body_md),
        )

    def doc_id(self, source_url: str, parsed: dict) -> str:
        slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", source_url.rstrip("/").rsplit("/", 1)[-1])[:60]
        return f"ES.TGSS.{slug}" if slug else "ES.TGSS.unknown"
