"""DGT consultas vinculantes adapter.

Source: petete.tributos.hacienda.gob.es

The DGT (Dirección General de Tributos) issues consultas vinculantes
in response to taxpayer questions. Once published, AEAT cannot sanction
a taxpayer who acted in accordance with a published consulta with
substantially similar facts. They are the defensive shield for autónomos.

The site is JS-rendered (ASP.NET WebForms) — needs Playwright for
discovery. Per-doc pages can be fetched via httpx once URLs are known.

Each consulta has:
  - Identifier: V<N>-<YY>  e.g. V1234-24 → ES.DGT.V1234.2024
  - Hechos / Antecedentes  ← extracted into Norm.factual_summary
  - Cuestión planteada
  - Contestación  ← the binding interpretation
  - References to leyes/artículos cited

v1: structured for the search-result detail page format. parse_index walks
the JS-rendered list page (Playwright).
"""

from __future__ import annotations
import re
from datetime import date, datetime
from typing import AsyncIterable

from spain_tax.adapters._protocol import Adapter, AdapterParseError
from spain_tax.schema.norm import Norm
from spain_tax.schema.enums import NormKind, BindingForce, Jurisdiction, Branch


# DGT search URL with year filter — works as seed for incremental walks
SEARCH_BY_YEAR_URL = (
    "https://petete.tributos.hacienda.gob.es/consultas/"
    "?num_consulta=&fecha_desde={date_from}&fecha_hasta={date_to}"
)
DETAIL_URL = "https://petete.tributos.hacienda.gob.es/consultas/?num_consulta={vnum}-{yy}"

_V_NUM_RX = re.compile(r"V\s*(\d{3,5})\s*-\s*(\d{2,4})", re.IGNORECASE)


class DGTAdapter:
    channel_id = "dgt_petete"
    parser_version = "dgt@1.0"

    async def seeds(self) -> AsyncIterable[str]:
        """Year-by-year seeds back to 2010 (DGT publication on petete starts ~1997
        but high-quality structured data picks up around 2010)."""
        today = date.today()
        for year in range(today.year, 2009, -1):
            yield SEARCH_BY_YEAR_URL.format(
                date_from=f"01/01/{year}", date_to=f"31/12/{year}",
            )

    async def parse_index(self, html: str, source_url: str) -> AsyncIterable[str]:
        """Extract V-numbers from a search results page.

        DGT search returns rows with the V-id in a link or anchor; we regex
        the page for V<N>-<YY> tokens and yield detail URLs.
        """
        seen: set[str] = set()
        for m in _V_NUM_RX.finditer(html):
            vnum, yy = m.group(1), m.group(2)
            yy_full = _normalise_year(yy)
            key = f"V{int(vnum):04d}-{yy_full}"
            if key in seen:
                continue
            seen.add(key)
            yield DETAIL_URL.format(vnum=int(vnum), yy=yy_full)

    async def parse_doc(self, raw: bytes, source_url: str, content_type: str) -> Norm:
        """Parse a DGT consulta detail page into a Norm.

        Sections expected: Cabecera (V-num, fecha, normativa) + Hechos +
        Cuestión planteada + Contestación. We use selectolax + heuristic
        section markers since the DGT HTML uses <h2>/<h3>/<table> rather
        than semantic classes.
        """
        try:
            from selectolax.parser import HTMLParser
        except ImportError as e:
            raise AdapterParseError(self.channel_id, source_url, "", f"selectolax required: {e}")

        html = raw.decode("utf-8", errors="replace")
        tree = HTMLParser(html)

        # Strip noise
        for sel in ("nav", "footer", "script", "style", "header", ".no-print"):
            for n in tree.css(sel):
                n.decompose()

        # V-id from URL or page body
        vnum, yy = self._extract_v_id(source_url, html)
        if not vnum or not yy:
            raise AdapterParseError(self.channel_id, source_url, html[:1000],
                                     "could not extract V-number")

        # Title — first H1/H2 or fallback synthesised
        title_node = tree.css_first("h1, h2.titulo, .documento-titulo")
        title = title_node.text(strip=True) if title_node else f"Consulta DGT V{vnum}-{yy}"

        # Body — page content
        body_node = tree.css_first("#contenido, .documento, .respuesta, body")
        body_md = body_node.text(separator="\n", strip=True) if body_node else ""

        # Try to find "Hechos" / "Antecedentes" section for factual_summary
        factual_summary = self._extract_factual_summary(body_md)

        # Date — search for "Fecha-salida" or ISO-like patterns in header
        published = self._extract_published_date(html)

        canonical_id = self.doc_id(source_url, {"vnum": vnum, "yy": yy})

        return Norm(
            canonical_id=canonical_id,
            kind=NormKind.CONSULTA,
            natural_id=f"V{vnum}-{yy}",
            title=title[:300],
            actor_jurisdiction=Jurisdiction.ESTADO,
            actor_branch=Branch.DOCTRINAL,
            actor_organism="DGT",
            channel_id=self.channel_id,
            source_url=source_url,
            raw_uri="",
            raw_sha="",
            fetched_at=datetime.utcnow(),
            parser_version=self.parser_version,
            license="public_domain",
            binding_force=BindingForce.DOCTRINAL_VINCULANTE,
            published_at=published,
            in_force_from=published,
            in_force_to=None,
            consolidated=False,        # consultas don't get consolidated; they are point-in-time
            vigencia_status="vigente",
            body_md=body_md,
            body_chars=len(body_md),
            factual_summary=factual_summary,
        )

    def doc_id(self, source_url: str, parsed: dict) -> str:
        vnum = parsed.get("vnum") or ""
        yy = parsed.get("yy") or ""
        if vnum and yy:
            return f"ES.DGT.V{int(vnum):04d}.{yy}"
        v, y = self._extract_v_id(source_url, "")
        return f"ES.DGT.V{int(v):04d}.{y}" if v and y else "ES.DGT.V0000.0000"

    @staticmethod
    def _extract_v_id(url: str, html: str) -> tuple[str, str]:
        # URL takes priority
        m = _V_NUM_RX.search(url)
        if not m:
            m = _V_NUM_RX.search(html or "")
        if not m:
            return "", ""
        return m.group(1), _normalise_year(m.group(2))

    @staticmethod
    def _extract_factual_summary(body: str) -> str:
        """Find 'Hechos' / 'Antecedentes' section and return its text up to
        next major section. Used for embedding_facts (precedent matching)."""
        text = body
        for marker in ("Antecedentes de hecho", "Hechos", "ANTECEDENTES", "HECHOS"):
            idx = text.find(marker)
            if idx >= 0:
                start = idx + len(marker)
                # End at next major section (Cuestión / Contestación)
                end_markers = ("Cuestión planteada", "CUESTIÓN PLANTEADA",
                                "Contestación", "CONTESTACIÓN")
                end_idx = len(text)
                for em in end_markers:
                    e = text.find(em, start)
                    if e >= 0:
                        end_idx = min(end_idx, e)
                return text[start:end_idx].strip()[:4000]
        return ""

    @staticmethod
    def _extract_published_date(html: str) -> date | None:
        # DGT typically prints "Fecha-salida: dd/mm/yyyy"
        m = re.search(r"Fecha[-\s]?salida[:\s]+(\d{1,2})/(\d{1,2})/(\d{4})", html, re.IGNORECASE)
        if m:
            try:
                return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
            except ValueError:
                return None
        return None


def _normalise_year(yy: str) -> str:
    if len(yy) == 2:
        n = int(yy)
        return f"20{yy}" if n < 70 else f"19{yy}"
    return yy
