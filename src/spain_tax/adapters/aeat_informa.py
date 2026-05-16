"""AEAT INFORMA adapter — official Q&A database.

Source: sede.agenciatributaria.gob.es/Sede/ayuda/consultas-informaticas/informa.html

INFORMA is AEAT's official Q&A reference for taxpayers. Each entry has
an INFORMA number (e.g. 131234) and a Q&A pair categorised by tax +
sub-topic. Soft-law per binding force, but huge practical density —
INFORMA explains AEAT's *operational* interpretation of the law for
common autónomo questions.

URL pattern: /informa/{informa_id}.html  (no API; browse by category tree).
"""

from __future__ import annotations
import re
from datetime import datetime
from typing import AsyncIterable

from spain_tax.adapters._protocol import Adapter, AdapterParseError
from spain_tax.schema.norm import Norm
from spain_tax.schema.enums import NormKind, BindingForce, Jurisdiction, Branch


BASE_URL = "https://sede.agenciatributaria.gob.es"
ROOT_INDEX = (
    "https://sede.agenciatributaria.gob.es/Sede/ayuda/consultas-informaticas/"
    "tributarias-personas-fisicas-empresarios/informa.html"
)

_INFORMA_RX = re.compile(r"/informa/(\d{4,7})\.html", re.IGNORECASE)


class AEATInformaAdapter:
    channel_id = "aeat_informa"
    parser_version = "aeat_informa@1.0"

    async def seeds(self) -> AsyncIterable[str]:
        yield ROOT_INDEX
        # INFORMA has category navigation pages we can also walk
        yield (
            "https://sede.agenciatributaria.gob.es/Sede/ayuda/consultas-informaticas/"
            "actividad-economica.html"
        )
        yield (
            "https://sede.agenciatributaria.gob.es/Sede/ayuda/consultas-informaticas/"
            "iva.html"
        )

    async def parse_index(self, html: str, source_url: str) -> AsyncIterable[str]:
        """Extract /informa/<id>.html links from a category page."""
        seen: set[str] = set()
        for m in _INFORMA_RX.finditer(html):
            informa_id = m.group(1)
            url = f"{BASE_URL}/informa/{informa_id}.html"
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

        m = _INFORMA_RX.search(source_url)
        if not m:
            raise AdapterParseError(self.channel_id, source_url, html[:1000],
                                     "could not extract INFORMA id from URL")
        informa_id = m.group(1)

        # INFORMA layout: question in <h1>/<h2>, answer in body
        question_node = tree.css_first("h1, h2.pregunta, .pregunta-titulo")
        question = question_node.text(strip=True) if question_node else f"INFORMA {informa_id}"

        # The answer + categorisation usually in main content area
        body_node = tree.css_first("#contenido, .documento, .respuesta, body")
        body_md = body_node.text(separator="\n", strip=True) if body_node else ""

        return Norm(
            canonical_id=self.doc_id(source_url, {"informa_id": informa_id}),
            kind=NormKind.INFORMA_QA,
            natural_id=f"INFORMA-{informa_id}",
            title=question[:300],
            actor_jurisdiction=Jurisdiction.ESTADO,
            actor_branch=Branch.DOCTRINAL,
            actor_organism="AEAT_INFORMA",
            channel_id=self.channel_id,
            source_url=source_url,
            raw_uri="",
            raw_sha="",
            fetched_at=datetime.utcnow(),
            parser_version=self.parser_version,
            license="public_domain",
            binding_force=BindingForce.SOFT,
            consolidated=True,
            vigencia_status="vigente",
            body_md=body_md,
            body_chars=len(body_md),
        )

    def doc_id(self, source_url: str, parsed: dict) -> str:
        informa_id = parsed.get("informa_id") or ""
        m = _INFORMA_RX.search(source_url)
        if m:
            informa_id = m.group(1)
        return f"ES.INFORMA.{informa_id}" if informa_id else "ES.INFORMA.unknown"
