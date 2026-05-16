"""ITSS adapter — Inspección de Trabajo y Seguridad Social.

Source: mites.gob.es/itss/web/

ITSS publishes criterios técnicos that define the boundary between
self-employment (autónomo) and dependent employment ("falsos autónomos").
For an autónomo, these criterios are existential: misclassification leads
to crippling SegSoc back-payments + sanción.

Key documents: Criterios Técnicos numerados (e.g. CT 1/2023, CT 17/2018).
"""

from __future__ import annotations
import re
from datetime import datetime
from typing import AsyncIterable

from spain_tax.adapters._protocol import Adapter, AdapterParseError
from spain_tax.schema.norm import Norm
from spain_tax.schema.enums import NormKind, BindingForce, Jurisdiction, Branch


BASE = "https://www.mites.gob.es"
INDEX_URL = f"{BASE}/itss/web/Atencion_al_Ciudadano/Normativa_y_documentacion/Documentacion_DGITSS/index.html"

_CT_NUM_RX = re.compile(r"CT\s*(\d{1,3})\s*[/-]\s*(\d{4})", re.IGNORECASE)


class ITSSAdapter:
    channel_id = "itss"
    parser_version = "itss@1.0"

    async def seeds(self) -> AsyncIterable[str]:
        yield INDEX_URL

    async def parse_index(self, html: str, source_url: str) -> AsyncIterable[str]:
        link_rx = re.compile(r'href="(/itss/[^"]+\.(?:html|pdf))"', re.IGNORECASE)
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
                                     "ITSS PDF parsing deferred to v1.1")

        html = raw.decode("utf-8", errors="replace")
        tree = HTMLParser(html)
        for sel in ("nav", "footer", "script", "style", "header"):
            for n in tree.css(sel):
                n.decompose()

        # CT number from URL or page body
        ct_num, ct_year = "", ""
        m = _CT_NUM_RX.search(source_url) or _CT_NUM_RX.search(html)
        if m:
            ct_num, ct_year = m.group(1), m.group(2)

        title_node = tree.css_first("h1, .titulo")
        title = title_node.text(strip=True) if title_node else (
            f"ITSS Criterio Técnico {ct_num}/{ct_year}" if ct_num else "ITSS doc"
        )

        body_node = tree.css_first("#contenido, .documento, body")
        body_md = body_node.text(separator="\n", strip=True) if body_node else ""

        return Norm(
            canonical_id=self.doc_id(source_url, {"ct_num": ct_num, "ct_year": ct_year}),
            kind=NormKind.INSTRUCCION,
            natural_id=f"CT-{ct_num}-{ct_year}" if ct_num else source_url.rsplit("/", 1)[-1][:60],
            title=title[:300],
            actor_jurisdiction=Jurisdiction.ESTADO,
            actor_branch=Branch.SEGURIDAD_SOCIAL,
            actor_organism="ITSS",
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
        ct_num = parsed.get("ct_num") or ""
        ct_year = parsed.get("ct_year") or ""
        if ct_num and ct_year:
            return f"ES.ITSS.CT.{int(ct_num):03d}.{ct_year}"
        slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", source_url.rsplit("/", 1)[-1])[:60]
        return f"ES.ITSS.{slug}" if slug else "ES.ITSS.unknown"
