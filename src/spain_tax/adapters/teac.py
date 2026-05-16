"""TEAC + TEAR adapter — Tribunal Económico-Administrativo Central + Regional.

Source: serviciostelematicosext.hacienda.gob.es/SGT/TEAC/Buscador

TEAC publishes resoluciones in tax disputes. Particularly important:
  - Resoluciones de unificación de criterio (binding on AEAT)
  - Recursos extraordinarios de alzada

For autónomos: TEAC + TEAR doctrine drives 'will AEAT contest this' answers.

The Buscador uses POST forms; we parse the result HTML which embeds
resolución metadata + body in <table> + <div> structures.
"""

from __future__ import annotations
import re
from datetime import date, datetime
from typing import AsyncIterable

from spain_tax.adapters._protocol import Adapter, AdapterParseError
from spain_tax.schema.norm import Norm
from spain_tax.schema.enums import NormKind, BindingForce, Jurisdiction, Branch


BUSCADOR_URL = "https://serviciostelematicosext.hacienda.gob.es/SGT/TEAC/Buscador/buscador.aspx"
DETAIL_URL_TEMPLATE = (
    "https://serviciostelematicosext.hacienda.gob.es/SGT/TEAC/"
    "Doctrina/{tribunal}/{year}/{numero}/index.html"
)

_RES_NUM_RX = re.compile(r"(\d+)/(\d{4})", re.IGNORECASE)


class TEACAdapter:
    channel_id = "teac_dyctea"
    parser_version = "teac@1.0"

    async def seeds(self) -> AsyncIterable[str]:
        # Yearly browse seeds — the buscador supports year filters
        today = date.today()
        for year in range(today.year, 2009, -1):
            yield f"{BUSCADOR_URL}?ejercicio={year}&tribunal=TEAC"

    async def parse_index(self, html: str, source_url: str) -> AsyncIterable[str]:
        """Extract per-resolución detail-page URLs from buscador results."""
        # Detail pages are linked as href="../Doctrina/.../index.html" within tables
        link_rx = re.compile(
            r'href="((?:\.\./)?Doctrina/(?:TEAC|TEAR-[A-Z]+)/\d{4}/\d+/[^"]+)"',
            re.IGNORECASE,
        )
        seen: set[str] = set()
        for m in link_rx.finditer(html):
            url = m.group(1)
            if url.startswith("../"):
                # Relative to /SGT/TEAC/Buscador/ — resolve to absolute
                url = "https://serviciostelematicosext.hacienda.gob.es/SGT/TEAC/" + url[3:]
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
        for sel in ("script", "style", "nav", "footer"):
            for n in tree.css(sel):
                n.decompose()

        # Tribunal: TEAC vs TEAR-MAD/CAT/etc.
        tribunal, num, year = self._extract_id_from_url(source_url)
        if not (tribunal and num and year):
            raise AdapterParseError(self.channel_id, source_url, html[:1000],
                                     "could not extract tribunal/num/year from URL")

        title_node = tree.css_first("h1, .titulo, .documento-titulo")
        title = title_node.text(strip=True) if title_node else f"{tribunal} {num}/{year}"

        body_node = tree.css_first("#contenido, .documento, body")
        body_md = body_node.text(separator="\n", strip=True) if body_node else ""
        factual_summary = self._extract_antecedentes(body_md)

        # Detect "unificación de criterio" — these get binding force AEAT-wide
        is_unificacion = "unificación de criterio" in body_md.lower() or "UNIFICACION DE CRITERIO" in body_md
        binding = BindingForce.DOCTRINAL_VINCULANTE if (tribunal == "TEAC" or is_unificacion) \
                  else BindingForce.DOCTRINAL_PERSUASIVA

        canonical_id = self.doc_id(source_url, {"tribunal": tribunal, "num": num, "year": year})

        return Norm(
            canonical_id=canonical_id,
            kind=NormKind.RESOLUCION_EA,
            natural_id=f"{tribunal} {num}/{year}",
            title=title[:300],
            actor_jurisdiction=Jurisdiction.ESTADO,
            actor_branch=Branch.ECON_ADMIN,
            actor_organism=tribunal,
            channel_id=self.channel_id,
            source_url=source_url,
            raw_uri="",
            raw_sha="",
            fetched_at=datetime.utcnow(),
            parser_version=self.parser_version,
            license="public_domain",
            binding_force=binding,
            consolidated=False,
            vigencia_status="vigente",
            body_md=body_md,
            body_chars=len(body_md),
            factual_summary=factual_summary,
        )

    def doc_id(self, source_url: str, parsed: dict) -> str:
        tribunal = parsed.get("tribunal") or ""
        num = parsed.get("num") or ""
        year = parsed.get("year") or ""
        if tribunal == "TEAC":
            return f"ES.TEAC.{int(num):05d}.{year}"
        if tribunal.startswith("TEAR-"):
            region = tribunal[5:]
            return f"ES.TEAR.{region}.{int(num):05d}.{year}"
        return f"ES.TEA.{tribunal}.{num}.{year}"

    @staticmethod
    def _extract_id_from_url(url: str) -> tuple[str, str, str]:
        m = re.search(r"/Doctrina/(TEAC|TEAR-[A-Z]+)/(\d{4})/(\d+)/", url)
        if m:
            return m.group(1), m.group(3), m.group(2)
        return "", "", ""

    @staticmethod
    def _extract_antecedentes(body: str) -> str:
        for marker in ("ANTECEDENTES DE HECHO", "Antecedentes de hecho", "Hechos"):
            idx = body.find(marker)
            if idx >= 0:
                start = idx + len(marker)
                end_markers = ("FUNDAMENTOS DE DERECHO", "Fundamentos de derecho", "RESUELVE")
                end_idx = len(body)
                for em in end_markers:
                    e = body.find(em, start)
                    if e >= 0:
                        end_idx = min(end_idx, e)
                return body[start:end_idx].strip()[:4000]
        return ""
