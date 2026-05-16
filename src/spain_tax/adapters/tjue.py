"""TJUE adapter — Tribunal de Justicia de la Unión Europea.

Source: curia.europa.eu

Sentencias TJUE en materia fiscal (especialmente IVA) — son citadas
constantemente por DGT y TEAC. Filtramos casos con materia fiscal +
asuntos C-XXX/YY.

Canonical id: EU.STJUE.C.{NNN}.{YYYY}
"""

from __future__ import annotations
import re
from datetime import date, datetime
from typing import AsyncIterable

from spain_tax.adapters._protocol import Adapter, AdapterParseError
from spain_tax.schema.norm import Norm
from spain_tax.schema.enums import NormKind, BindingForce, Jurisdiction, Branch


CURIA_LIST_URL = "https://curia.europa.eu/jcms/jcms/Jo2_7045/es/"

_CASE_RX = re.compile(r"\b[CTF]-(\d{1,4})/(\d{2,4})\b")


class TJUEAdapter:
    channel_id = "curia"
    parser_version = "tjue@1.0"

    async def seeds(self) -> AsyncIterable[str]:
        yield CURIA_LIST_URL

    async def parse_index(self, html: str, source_url: str) -> AsyncIterable[str]:
        # curia search results URLs
        link_rx = re.compile(r'href="([^"]*?(?:document|asunto)[^"]*\.jsp[^"]*)"', re.IGNORECASE)
        seen: set[str] = set()
        for m in link_rx.finditer(html):
            url = m.group(1)
            if not url.startswith("http"):
                url = "https://curia.europa.eu" + (url if url.startswith("/") else "/" + url)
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

        m = _CASE_RX.search(source_url) or _CASE_RX.search(html)
        if not m:
            raise AdapterParseError(self.channel_id, source_url, html[:1000],
                                     "could not extract case number")
        num, yy = m.group(1), m.group(2)
        year = _normalise_year(yy)

        title_node = tree.css_first("h1, .titulo, title")
        title = title_node.text(strip=True) if title_node else f"TJUE C-{num}/{year}"

        body_node = tree.css_first("#contenido, .doc, body")
        body_md = body_node.text(separator="\n", strip=True) if body_node else ""

        return Norm(
            canonical_id=self.doc_id(source_url, {"num": num, "year": year}),
            kind=NormKind.SENTENCIA,
            natural_id=f"C-{num}/{year}",
            title=title[:300],
            actor_jurisdiction=Jurisdiction.EU,
            actor_branch=Branch.JUDICIAL,
            actor_organism="TJUE",
            channel_id=self.channel_id,
            source_url=source_url,
            raw_uri="",
            raw_sha="",
            fetched_at=datetime.utcnow(),
            parser_version=self.parser_version,
            license="open",
            binding_force=BindingForce.PRIMARIA,
            consolidated=False,
            vigencia_status="vigente",
            body_md=body_md,
            body_chars=len(body_md),
        )

    def doc_id(self, source_url: str, parsed: dict) -> str:
        num = parsed.get("num") or "0"
        year = parsed.get("year") or "0000"
        return f"EU.STJUE.C.{int(num)}.{year}"


def _normalise_year(yy: str) -> str:
    if len(yy) == 2:
        n = int(yy)
        return f"20{yy}" if n < 70 else f"19{yy}"
    return yy
