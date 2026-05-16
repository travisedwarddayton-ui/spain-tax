"""BOE adapter — Boletín Oficial del Estado.

The reference adapter implementation. Targets two BOE surfaces:
  - sumario JSON API at /datosabiertos/api/boe/sumario/{YYYYMMDD}
  - consolidated HTML at /buscar/act.php?id={BOE-A-...}      ← robots-permitted
  (XML at /diario_boe/xml.php?id=… is robots.txt-disallowed for `*` UA;
  we keep the URL constant for documentation but do not crawl it.)

Parses BOE's documented structure into the canonical :Norm. Walks the
analisis.referencias graph to capture modificaciones (which seed temporal
edges in a follow-up pass). Article-level splitting is a phase-2 concern;
v1 returns the parent law with structural markers preserved in body_md.

License: BOE content is public-domain by Real Decreto.
Robots: /robots.txt permits /buscar/act.php and /datosabiertos/, but
disallows /diario_boe/xml.php?* for `User-agent: *` — we use act.php.
"""

from __future__ import annotations
import json
import re
from datetime import date, datetime
from typing import AsyncIterable, Optional

from spain_tax.adapters._protocol import Adapter, AdapterParseError
from spain_tax.schema.norm import Norm
from spain_tax.schema.enums import NormKind, BindingForce, Jurisdiction, Branch


# ──────────────────────────────────────────────────────────────────────
# Curated tax-law BOE-A seed ids. Forward-walking analisis.referencias from
# these picks up every amending RDL/RD/Orden automatically.
# ──────────────────────────────────────────────────────────────────────
TAX_LAW_SEEDS_BOE_A = [
    "BOE-A-2003-23186",  # LGT (Ley 58/2003)
    "BOE-A-2006-20764",  # LIRPF (Ley 35/2006)
    "BOE-A-2014-12328",  # LIS (Ley 27/2014)
    "BOE-A-1992-28740",  # LIVA (Ley 37/1992)
    "BOE-A-1987-28141",  # LISD (Ley 29/1987)
    "BOE-A-1993-25359",  # LITPAJD (RDLeg 1/1993)
    "BOE-A-1992-28741",  # LIIEE (Ley 38/1992)
    "BOE-A-1991-14392",  # LIP (Ley 19/1991)
    "BOE-A-2004-4527",   # LIRNR (RDLeg 5/2004)
    "BOE-A-2004-4214",   # TRLRHL (RDLeg 2/2004)
    "BOE-A-2015-11724",  # TRLGSS (RDLeg 8/2015)
    "BOE-A-2007-13409",  # LETA (Ley 20/2007) — was 12321 (a Resolución)
    "BOE-A-2010-10544",  # LSC (RDLeg 1/2010)
    "BOE-A-2007-19884",  # PGC (RD 1514/2007)
    "BOE-A-2007-19966",  # PGC PYMES (RD 1515/2007) — was 19885 (Orden EHA)
    "BOE-A-2007-6820",   # RIRPF (RD 439/2007) — was 15984 (RGAT)
    "BOE-A-1992-28925",  # RIVA (RD 1624/1992) — was 28742 (Convenio AUS)
    "BOE-A-2007-15984",  # RGAT (RD 1065/2007) — kept (was already RGAT-ish)
    "BOE-A-2005-8662",   # RGRVA (RD 520/2005) — was 9189 (Resolución)
    "BOE-A-2005-14803",  # RGR (RD 939/2005)  — was 15743 (Resolución municipal)
    "BOE-A-2004-18398",  # RSAN (RD 2063/2004) — was 19401 (Orden ECI)
    # Added 2026-05-15 — referenced by levers + RETA cotización lever:
    "BOE-A-2022-10677",  # RD 504/2022 (cotización RETA por ingresos reales)
]


# Map BOE rango (or codigo attribute) → our NormKind
_RANGO_MAP: dict[str, NormKind] = {
    "Ley":                       NormKind.LEY,
    "Ley Orgánica":              NormKind.LEY_ORGANICA,
    "Real Decreto-ley":          NormKind.RDL,
    "Real Decreto Legislativo":  NormKind.RDLEG,
    "Real Decreto":              NormKind.REGLAMENTO,
    "Orden":                     NormKind.ORDEN,
    "Resolución":                NormKind.RESOLUCION,
    "Instrucción":               NormKind.INSTRUCCION,
    "Circular":                  NormKind.INSTRUCCION,
}


_BOE_A_RX = re.compile(r"BOE-[A-Z]-(\d{4})-(\d+)")

# Match the "X/YYYY" portion of a norm title (e.g. "Ley 35/2006", "Real
# Decreto-ley 13/2010", "Orden EHA/3352/2007"). Anchored to the first 200
# title chars to avoid hitting body references. The number can be 1-5 digits;
# year is exactly 4 digits and bounded to 1900-2099.
_NORM_NUM_YEAR_RX = re.compile(r"\b(\d{1,5})/(19\d{2}|20\d{2})\b")


# Match the rango at the start of a BOE title. The order matters — longer/
# more-specific prefixes first so e.g. "Real Decreto-ley" isn't shadowed by
# "Real Decreto". Patterns are anchored to start-of-string after lstrip.
_TITLE_RANGO_PATTERNS: list[tuple[re.Pattern, NormKind]] = [
    (re.compile(r"^(?:ley\s+org[áa]nica)\b", re.IGNORECASE),                NormKind.LEY_ORGANICA),
    (re.compile(r"^(?:real\s+decreto[-\s]ley)\b", re.IGNORECASE),           NormKind.RDL),
    (re.compile(r"^(?:real\s+decreto\s+legislativo)\b", re.IGNORECASE),     NormKind.RDLEG),
    (re.compile(r"^(?:real\s+decreto)\b", re.IGNORECASE),                   NormKind.REGLAMENTO),
    (re.compile(r"^(?:orden(?:\s+ministerial)?|orden\s+hfp|orden\s+hap|orden\s+ehe)\b", re.IGNORECASE), NormKind.ORDEN),
    (re.compile(r"^(?:resoluci[óo]n)\b", re.IGNORECASE),                    NormKind.RESOLUCION),
    (re.compile(r"^(?:instrucci[óo]n|circular)\b", re.IGNORECASE),          NormKind.INSTRUCCION),
    (re.compile(r"^(?:ley)\b", re.IGNORECASE),                              NormKind.LEY),
]


def _kind_from_title(title: str) -> NormKind:
    """Best-effort rango detection from a BOE consolidated-page title."""
    t = (title or "").lstrip()
    for pat, kind in _TITLE_RANGO_PATTERNS:
        if pat.search(t):
            return kind
    return NormKind.LEY  # safe default — never wider than primary legislation


_SPANISH_MONTHS = {
    "enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6,
    "julio": 7, "agosto": 8, "septiembre": 9, "setiembre": 9, "octubre": 10,
    "noviembre": 11, "diciembre": 12,
}


def _spanish_long_date(day: str, month_es: str, year: str) -> Optional[date]:
    m = _SPANISH_MONTHS.get(month_es.lower())
    if not m:
        return None
    try:
        return date(int(year), m, int(day))
    except (ValueError, TypeError):
        return None


class BOEAdapter:
    channel_id = "boe"
    parser_version = "boe@1.0"

    SUMARIO_URL = "https://www.boe.es/datosabiertos/api/boe/sumario/{date}"
    CONSOLIDATED_HTML_URL = "https://www.boe.es/buscar/act.php?id={boe_id}"
    CONSOLIDATED_XML_URL = "https://www.boe.es/diario_boe/xml.php?id={boe_id}"
    PER_DOC_XML_URL = "https://www.boe.es/diario_boe/xml.php?id={boe_id}"

    # ──────────────────────────────────────────────────────────────────
    # seeds
    # ──────────────────────────────────────────────────────────────────
    async def seeds(self) -> AsyncIterable[str]:
        # Consolidated text via /buscar/act.php (HTML) — robots-permitted.
        # The XML endpoint /diario_boe/xml.php is disallowed by BOE robots.txt
        # for `User-agent: *`; the HTML consolidated page is the documented
        # public surface and contains the same texto + analisis.referencias.
        for boe_id in TAX_LAW_SEEDS_BOE_A:
            yield self.CONSOLIDATED_HTML_URL.format(boe_id=boe_id)
        # Recent sumarios for incremental discovery — last 30 days
        today = date.today()
        for offset in range(0, 30):
            d = date.fromordinal(today.toordinal() - offset)
            yield self.SUMARIO_URL.format(date=d.strftime("%Y%m%d"))

    # ──────────────────────────────────────────────────────────────────
    # parse_index — sumario JSON OR an analisis.referencias section
    # ──────────────────────────────────────────────────────────────────
    async def parse_index(self, html: str, source_url: str) -> AsyncIterable[str]:
        """Yield BOE-A consolidated XML URLs.

        Two callers:
          - sumario JSON → walk into items, yield each disposition
          - consolidated XML → walk analisis.referencias.posteriores → yield amenders
        """
        if "/datosabiertos/api/boe/sumario/" in source_url:
            for url in self._walk_sumario_json(html):
                yield url
            return
        # Fall back: assume it's a consolidated XML and walk referencias.
        # Yield the HTML consolidated URL (xml.php is robots-disallowed).
        for boe_id in self._walk_referencias(html.encode("utf-8")):
            yield self.CONSOLIDATED_HTML_URL.format(boe_id=boe_id)

    @staticmethod
    def _walk_sumario_json(text: str) -> list[str]:
        urls: list[str] = []
        try:
            j = json.loads(text)
        except json.JSONDecodeError:
            return urls
        # Sumario JSON structure (BOE open-data):
        #   data.sumario.diario[].seccion[].departamento[].epigrafe[].item[]
        # Be defensive: keys can vary by date and section type.
        sumario = (j.get("data") or {}).get("sumario") or {}
        diarios = sumario.get("diario") or []
        for diario in diarios:
            for sec in diario.get("seccion") or []:
                for dept in sec.get("departamento") or []:
                    epigrafes = dept.get("epigrafe") or []
                    # Some entries skip the epigrafe layer
                    if not epigrafes:
                        epigrafes = [dept]
                    for ep in epigrafes:
                        for item in ep.get("item") or []:
                            ident = item.get("identificador")
                            if ident and ident.startswith("BOE-A-"):
                                # Consolidated HTML is the robots-permitted surface.
                                urls.append(BOEAdapter.CONSOLIDATED_HTML_URL.format(boe_id=ident))
        return urls

    @staticmethod
    def _walk_referencias(raw: bytes) -> list[str]:
        """Pull BOE-A ids from analisis.referencias[anteriores|posteriores]."""
        try:
            from lxml import etree
        except ImportError:
            # regex fallback when lxml absent
            return list({m.group(0) for m in _BOE_A_RX.finditer(raw.decode("utf-8", errors="ignore"))})
        try:
            root = etree.fromstring(raw)
        except etree.XMLSyntaxError:
            return []
        out: list[str] = []
        for ref in root.iter():
            tag = etree.QName(ref).localname
            if tag in ("anterior", "posterior"):
                rid = ref.get("referencia")
                if rid and rid.startswith("BOE-A-"):
                    out.append(rid)
        return list(dict.fromkeys(out))   # de-dupe preserving order

    # ──────────────────────────────────────────────────────────────────
    # parse_doc — consolidated XML → Norm
    # ──────────────────────────────────────────────────────────────────
    async def parse_doc(self, raw: bytes, source_url: str, content_type: str) -> Norm:
        boe_id = self._extract_boe_id(source_url)
        if not boe_id:
            raise AdapterParseError(self.channel_id, source_url,
                                     raw[:1000].decode("utf-8", errors="ignore"),
                                     "no BOE-A id in source_url")

        is_xml = "xml" in content_type or "xml.php" in source_url
        if is_xml:
            return self._parse_xml(raw, source_url, boe_id)
        return self._parse_html(raw, source_url, boe_id)

    def _parse_xml(self, raw: bytes, source_url: str, boe_id: str) -> Norm:
        try:
            from lxml import etree
        except ImportError as e:
            raise AdapterParseError(self.channel_id, source_url, "", f"lxml required: {e}")

        try:
            root = etree.fromstring(raw)
        except etree.XMLSyntaxError as e:
            raise AdapterParseError(self.channel_id, source_url, raw[:500].decode("utf-8", errors="ignore"),
                                     f"xml parse error: {e}")

        # ── metadata extraction ──
        def _text(xpath: str) -> str:
            nodes = root.xpath(xpath)
            return (nodes[0].text or "").strip() if nodes and nodes[0].text else ""

        def _attr(xpath: str, attr: str) -> str:
            nodes = root.xpath(xpath)
            return (nodes[0].get(attr) or "").strip() if nodes else ""

        title = _text(".//metadatos/titulo")
        rango_str = _text(".//metadatos/rango")
        kind = _RANGO_MAP.get(rango_str, NormKind.LEY)

        fecha_pub_str = _text(".//metadatos/fecha_publicacion")
        fecha_disp_str = _text(".//metadatos/fecha_disposicion")
        vigencia_desde_str = _text(".//metadatos/vigencia_desde") or fecha_pub_str
        vigencia_hasta_str = _text(".//metadatos/vigencia_hasta")
        estatus = (_text(".//metadatos/estatus_derogacion") or "vigente").lower()

        published_at = _parse_iso_date(fecha_pub_str)
        in_force_from = _parse_iso_date(vigencia_desde_str)
        in_force_to = _parse_iso_date(vigencia_hasta_str) if vigencia_hasta_str else None

        # ── body ──
        # The <texto> children are h3/h4/h5/p with class hints. Extract as
        # markdown with headers preserved so retrieval can later locate
        # specific articles even before article-splitter runs.
        body_md, structural_path = self._xml_texto_to_md(root)

        # ── canonical_id ──
        canonical_id = self.doc_id(source_url, {"boe_id": boe_id, "kind": kind, "title": title})

        # Branch + organism
        if kind in (NormKind.LEY, NormKind.LEY_ORGANICA, NormKind.RDL, NormKind.RDLEG):
            branch = Branch.LEGISLATIVO
            organism = "CortesGenerales" if kind in (NormKind.LEY, NormKind.LEY_ORGANICA) else "Gobierno"
            binding = BindingForce.PRIMARIA
        elif kind in (NormKind.REGLAMENTO, NormKind.ORDEN, NormKind.RESOLUCION, NormKind.INSTRUCCION):
            branch = Branch.EJECUTIVO
            organism = "Gobierno" if kind == NormKind.REGLAMENTO else "MinisterioHaciendaFP"
            binding = BindingForce.REGLAMENTARIA
        else:
            branch = Branch.LEGISLATIVO
            organism = "CortesGenerales"
            binding = BindingForce.PRIMARIA

        return Norm(
            canonical_id=canonical_id,
            kind=kind,
            natural_id=boe_id,
            title=title or boe_id,
            actor_jurisdiction=Jurisdiction.ESTADO,
            actor_branch=branch,
            actor_organism=organism,
            channel_id=self.channel_id,
            source_url=source_url,
            raw_uri="",       # populated by storage_gcs upstream
            raw_sha="",       # populated by storage_gcs upstream
            fetched_at=datetime.utcnow(),
            parser_version=self.parser_version,
            license="public_domain",
            binding_force=binding,
            published_at=published_at,
            in_force_from=in_force_from,
            in_force_to=in_force_to,
            consolidated=True,
            vigencia_status=estatus or "vigente",
            body_md=body_md,
            body_chars=len(body_md),
            structural_path=structural_path,
        )

    def _parse_html(self, raw: bytes, source_url: str, boe_id: str) -> Norm:
        """HTML parser for /buscar/act.php pages — robots-permitted surface.

        Less structured than the XML endpoint (no <metadatos> block), but the
        page reliably carries the canonical title which encodes the rango,
        plus the consolidated body in #textoxslt / #contenido.
        """
        try:
            from selectolax.parser import HTMLParser
        except ImportError as e:
            raise AdapterParseError(self.channel_id, source_url, "", f"selectolax required: {e}")

        html = raw.decode("utf-8", errors="replace")
        tree = HTMLParser(html)

        title = ""
        title_node = tree.css_first("h3.documento-tit, .documento-titulo, title")
        if title_node:
            title = title_node.text(strip=True)

        # Crude body — strip nav/footer/script
        for sel in ("nav", "footer", "script", "style", "header", ".no-imprime"):
            for n in tree.css(sel):
                n.decompose()
        body_node = tree.css_first("#textoxslt, #contenido, .documento, body")
        body_md = body_node.text(separator="\n", strip=True) if body_node else ""

        # Derive rango → kind → branch/organism/binding_force from the title.
        kind = _kind_from_title(title)
        if kind in (NormKind.LEY, NormKind.LEY_ORGANICA):
            branch, organism, binding = Branch.LEGISLATIVO, "CortesGenerales", BindingForce.PRIMARIA
        elif kind in (NormKind.RDL, NormKind.RDLEG):
            # Government-issued primary legislation (with congressional ratification for RDL)
            branch, organism, binding = Branch.LEGISLATIVO, "Gobierno", BindingForce.PRIMARIA
        elif kind == NormKind.REGLAMENTO:
            branch, organism, binding = Branch.EJECUTIVO, "Gobierno", BindingForce.REGLAMENTARIA
        elif kind in (NormKind.ORDEN, NormKind.RESOLUCION, NormKind.INSTRUCCION):
            branch, organism, binding = Branch.EJECUTIVO, "MinisterioHaciendaFP", BindingForce.REGLAMENTARIA
        else:
            branch, organism, binding = Branch.LEGISLATIVO, "CortesGenerales", BindingForce.PRIMARIA

        canonical_id = self.doc_id(source_url, {"boe_id": boe_id, "kind": kind, "title": title})

        # Try to extract a publication date from the title — pattern is
        # "Ley X/YYYY, de DD de MMMM" — gives us at least the year.
        in_force_from = None
        m_year = re.search(r"\b(?:de\s+)?(\d{1,2})\s+de\s+([a-záéíóú]+)\s+de\s+(\d{4})", title, re.IGNORECASE)
        if m_year:
            in_force_from = _spanish_long_date(m_year.group(1), m_year.group(2), m_year.group(3))

        return Norm(
            canonical_id=canonical_id,
            kind=kind,
            natural_id=boe_id,
            title=title or boe_id,
            actor_jurisdiction=Jurisdiction.ESTADO,
            actor_branch=branch,
            actor_organism=organism,
            channel_id=self.channel_id,
            source_url=source_url,
            raw_uri="",
            raw_sha="",
            fetched_at=datetime.utcnow(),
            parser_version=self.parser_version,
            binding_force=binding,
            consolidated=True,
            in_force_from=in_force_from,
            body_md=body_md,
            body_chars=len(body_md),
        )

    @staticmethod
    def _xml_texto_to_md(root) -> tuple[str, list[str]]:
        """Walk <texto> children → markdown with header levels + structural path."""
        from lxml import etree

        texto = root.find(".//texto")
        if texto is None:
            return "", []

        out_lines: list[str] = []
        path: list[str] = []
        # Headings of interest in BOE consolidated text.
        # The class attribute carries the structural level.
        level_map = {
            "libro":     "##",
            "titulo":    "###",
            "capitulo":  "####",
            "seccion":   "#####",
            "articulo":  "######",
        }
        for el in texto.iter():
            tag = etree.QName(el).localname
            cls = (el.get("class") or "").lower()
            text = (el.text or "").strip()
            if not text:
                continue
            if tag in ("h2", "h3", "h4", "h5", "h6"):
                # use class to pick our level
                marker = None
                for k, m in level_map.items():
                    if k in cls:
                        marker = m
                        path = [p for p in path if not p.startswith(k + ":")] + [f"{k}:{text}"]
                        break
                if marker:
                    out_lines.append(f"\n{marker} {text}\n")
                else:
                    out_lines.append(f"\n### {text}\n")
            elif tag == "p":
                out_lines.append(text)
            # Skip other tags — they're typically empty containers.
        return ("\n".join(out_lines)).strip(), path

    # ──────────────────────────────────────────────────────────────────
    # doc_id — canonical_id grammar
    # ──────────────────────────────────────────────────────────────────
    def doc_id(self, source_url: str, parsed: dict) -> str:
        """Mint the canonical_id.

        Prefers the human-meaningful X/YYYY identifier from the norm title
        (e.g. "Ley 35/2006" → ``ES.LEY.35.2006``) so lever and PGC seed
        references resolve. Falls back to the BOE-A serial only when the
        title carries no X/YYYY (typical for Resoluciones, dated Órdenes
        without a numeric series, etc.).
        """
        boe_id = parsed.get("boe_id") or self._extract_boe_id(source_url) or ""
        kind = parsed.get("kind", NormKind.LEY)
        title = parsed.get("title", "") or ""
        prefix = {
            NormKind.LEY:           "LEY",
            NormKind.LEY_ORGANICA:  "LO",
            NormKind.RDL:           "RDL",
            NormKind.RDLEG:         "RDLEG",
            NormKind.REGLAMENTO:    "RD",
            NormKind.ORDEN:         "OM",
            NormKind.RESOLUCION:    "RES",
            NormKind.INSTRUCCION:   "INSTR",
        }.get(kind, "NORMA")

        # Title-based id (preferred — matches lever/PGC seed references)
        title_match = _NORM_NUM_YEAR_RX.search(title[:200])
        if title_match:
            num, year = title_match.group(1), title_match.group(2)
            return f"ES.{prefix}.{num}.{year}"

        # Fallback: BOE-A serial (Resoluciones, untitled Órdenes)
        m = _BOE_A_RX.search(boe_id)
        if m:
            return f"ES.{prefix}.{int(m.group(2))}.{m.group(1)}"
        return f"ES.NORMA.{boe_id or 'unknown'}"

    # ──────────────────────────────────────────────────────────────────
    @staticmethod
    def _extract_boe_id(url: str) -> Optional[str]:
        m = re.search(r"BOE-[A-Z]-\d{4}-\d+", url)
        return m.group(0) if m else None


# ──────────────────────────────────────────────────────────────────────
def _parse_iso_date(s: str) -> Optional[date]:
    """BOE uses YYYY-MM-DD."""
    if not s:
        return None
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None
