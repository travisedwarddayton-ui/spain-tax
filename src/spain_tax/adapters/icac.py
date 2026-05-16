"""ICAC consultas + resoluciones adapter.

Source: icac.gob.es

ICAC (Instituto de Contabilidad y Auditoría de Cuentas) publishes:
  - Resoluciones — binding interpretations of PGC (reglamentaria)
  - Consultas BOICAC — Q&A bulletins (doctrinal_vinculante for accounting)
  - Normas Técnicas de Auditoría (NTA) — auditing standards

The accounting bridge for the optimisation graph: when an :TaxpayerFact
hits the [:CONTABLE_PARA] edge from a tax norm, the linked ICAC consulta
is what tells you HOW that fact must be accounted (which determines its
tax treatment in estim. directa).

v1: structured for ICAC's BOICAC bulletin index. Detail pages have a
predictable layout (heading + question + reply).
"""

from __future__ import annotations
import re
from datetime import date, datetime
from typing import AsyncIterable

from spain_tax.adapters._protocol import Adapter, AdapterParseError
from spain_tax.schema.norm import Norm
from spain_tax.schema.enums import NormKind, BindingForce, Jurisdiction, Branch


BOICAC_INDEX_URL = "https://www.icac.gob.es/sites/default/files/{boicac_year}/boicac.html"
BOICAC_LIST_URL = "https://www.icac.gob.es/consultas/listado-boicac"
RESOLUCIONES_URL = "https://www.icac.gob.es/normativa/contabilidad/resoluciones-icac"

_BOICAC_RX = re.compile(r"BOICAC\s*(?:n[ºº]?\s*)?(\d{1,3})", re.IGNORECASE)
_CONS_NUM_RX = re.compile(r"consulta\s*(?:n[ºº]?\s*)?(\d{1,3})", re.IGNORECASE)

# Match the BOICAC filename pattern that ICAC actually uses:
#   BOICAC145_Consulta 1.pdf            → group(1)=145, group(2)=1
#   Consulta 1_B143.pdf                 → group(1)=143 (suffix), group(2)=1
#   BOICAC145_Consulta%201_0.pdf        → trailing _0 = revision marker
#   Consulta 1 def.pdf, Consulta 1 rv.pdf → no boicac in name (rare; needs HTML context)
_FNAME_BOICAC_PREFIX_RX = re.compile(
    r"BOICAC[_\s]?(\d{1,3})[_\s]+Consulta[%\s_]+(\d{1,3})", re.IGNORECASE)
_FNAME_BOICAC_SUFFIX_RX = re.compile(
    r"Consulta[%\s_]+(\d{1,3}).*?_B(\d{1,3})", re.IGNORECASE)


class ICACAdapter:
    channel_id = "icac"
    parser_version = "icac@1.0"

    async def seeds(self) -> AsyncIterable[str]:
        # Listado general (all bulletins)
        yield BOICAC_LIST_URL
        # Resoluciones
        yield RESOLUCIONES_URL

    async def parse_index(self, html: str, source_url: str) -> AsyncIterable[str]:
        """ICAC listing pages are static HTML; extract per-bulletin or per-resolución URLs."""
        # Match links that look like /consultas/boicac-... or /sites/.../boicac.pdf
        link_rx = re.compile(
            r'href="(/consultas/[^"]+|/sites/default/files/[^"]+\.pdf|'
            r'/normativa/contabilidad/resoluciones-icac[^"]*)"',
            re.IGNORECASE,
        )
        seen: set[str] = set()
        for m in link_rx.finditer(html):
            url = m.group(1)
            if url.startswith("/"):
                url = f"https://www.icac.gob.es{url}"
            if url in seen:
                continue
            seen.add(url)
            yield url

    async def parse_doc(self, raw: bytes, source_url: str, content_type: str) -> Norm:
        # ── PDF path: BOICAC consultas are published as one-page PDFs ────
        is_pdf = ("pdf" in (content_type or "").lower()
                  or source_url.lower().endswith(".pdf"))
        if is_pdf:
            return self._parse_pdf(raw, source_url)

        try:
            from selectolax.parser import HTMLParser
        except ImportError as e:
            raise AdapterParseError(self.channel_id, source_url, "", f"selectolax required: {e}")

        html = raw.decode("utf-8", errors="replace")
        tree = HTMLParser(html)
        for sel in ("nav", "footer", "script", "style", "header", ".region-sidebar"):
            for n in tree.css(sel):
                n.decompose()

        # Determine kind: resolución vs consulta
        is_resolucion = "/normativa/contabilidad/resoluciones" in source_url
        kind = NormKind.RESOLUCION if is_resolucion else NormKind.CONSULTA
        binding = BindingForce.REGLAMENTARIA if is_resolucion else BindingForce.DOCTRINAL_VINCULANTE
        organism = "ICAC_Resoluciones" if is_resolucion else "ICAC_Consultas"

        title_node = tree.css_first("h1, .page-title, .documento-titulo")
        title = title_node.text(strip=True) if title_node else f"ICAC documento {source_url}"

        body_node = tree.css_first(".node__content, #content, .field--name-body, body")
        body_md = body_node.text(separator="\n", strip=True) if body_node else ""

        canonical_id = self.doc_id(source_url, {"is_resolucion": is_resolucion, "html": html})

        return Norm(
            canonical_id=canonical_id,
            kind=kind,
            natural_id=canonical_id,
            title=title[:300],
            actor_jurisdiction=Jurisdiction.ESTADO,
            actor_branch=Branch.REGULADOR,
            actor_organism=organism,
            channel_id=self.channel_id,
            source_url=source_url,
            raw_uri="",
            raw_sha="",
            fetched_at=datetime.utcnow(),
            parser_version=self.parser_version,
            license="public_domain",
            binding_force=binding,
            consolidated=is_resolucion,
            vigencia_status="vigente",
            body_md=body_md,
            body_chars=len(body_md),
        )

    def _parse_pdf(self, raw: bytes, source_url: str) -> Norm:
        """Extract text + canonical_id from a single-PDF BOICAC consulta."""
        try:
            from pdfminer.high_level import extract_text
        except ImportError as e:
            raise AdapterParseError(self.channel_id, source_url, "",
                                     f"pdfminer.six required: {e}")
        try:
            from io import BytesIO
            text = extract_text(BytesIO(raw)) or ""
        except Exception as e:
            raise AdapterParseError(self.channel_id, source_url, "",
                                     f"pdf parse error: {type(e).__name__}: {e}")

        body_md = "\n".join(line.rstrip() for line in text.splitlines() if line.strip())
        title_line = next((ln.strip() for ln in body_md.splitlines() if ln.strip()), "")
        title = title_line[:300] if title_line else f"BOICAC consulta {source_url.rsplit('/',1)[-1]}"

        # canonical_id: extract BOICAC nº and consulta nº from filename + body
        # if needed; both forms (prefix + suffix) are supported.
        from urllib.parse import unquote
        fname = unquote(source_url.rsplit("/", 1)[-1])
        boicac_n: str = ""
        cons_n: str = ""
        m = _FNAME_BOICAC_PREFIX_RX.search(fname)
        if m:
            boicac_n, cons_n = m.group(1), m.group(2)
        else:
            m = _FNAME_BOICAC_SUFFIX_RX.search(fname)
            if m:
                cons_n, boicac_n = m.group(1), m.group(2)
        if not boicac_n:
            # Last-resort: scan the body for "BOICAC nº NNN" appearance
            mb = _BOICAC_RX.search(body_md[:2000])
            if mb:
                boicac_n = mb.group(1)
        if not cons_n:
            mc = _CONS_NUM_RX.search(fname) or _CONS_NUM_RX.search(body_md[:2000])
            if mc:
                cons_n = mc.group(1)
        if boicac_n and cons_n:
            canonical_id = f"ES.ICAC.CONS.BOICAC.{boicac_n}.{cons_n}"
        elif boicac_n:
            canonical_id = f"ES.ICAC.CONS.BOICAC.{boicac_n}.{fname[:30].replace(' ', '_')}"
        else:
            canonical_id = f"ES.ICAC.CONS.{fname[:60].replace(' ', '_').replace('%20', '_')}"

        return Norm(
            canonical_id=canonical_id,
            kind=NormKind.CONSULTA,
            natural_id=fname,
            title=title,
            actor_jurisdiction=Jurisdiction.ESTADO,
            actor_branch=Branch.REGULADOR,
            actor_organism="ICAC_Consultas",
            channel_id=self.channel_id,
            source_url=source_url,
            raw_uri="",
            raw_sha="",
            fetched_at=datetime.utcnow(),
            parser_version=self.parser_version,
            license="public_domain",
            binding_force=BindingForce.DOCTRINAL_VINCULANTE,
            consolidated=False,
            vigencia_status="vigente",
            body_md=body_md,
            body_chars=len(body_md),
        )

    def doc_id(self, source_url: str, parsed: dict) -> str:
        html = parsed.get("html", "") if parsed else ""
        if parsed and parsed.get("is_resolucion"):
            # Resoluciones: ES.ICAC.RES.YYYYMMDD.{slug}
            # Fallback on URL slug + a date if extractable
            slug = source_url.rstrip("/").rsplit("/", 1)[-1][:60]
            return f"ES.ICAC.RES.{slug}"
        # Consulta: ES.ICAC.CONS.BOICAC.{n}.{cons_num}
        boicac_n = ""
        cons_n = ""
        m = _BOICAC_RX.search(html or source_url)
        if m:
            boicac_n = m.group(1)
        m = _CONS_NUM_RX.search(html or source_url)
        if m:
            cons_n = m.group(1)
        if boicac_n and cons_n:
            return f"ES.ICAC.CONS.BOICAC.{boicac_n}.{cons_n}"
        if boicac_n:
            slug = source_url.rstrip("/").rsplit("/", 1)[-1][:30]
            return f"ES.ICAC.CONS.BOICAC.{boicac_n}.{slug}"
        return f"ES.ICAC.{source_url.rstrip('/').rsplit('/', 1)[-1][:60]}"
