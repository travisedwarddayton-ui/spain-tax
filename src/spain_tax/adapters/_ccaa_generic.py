"""Generic CCAA boletín adapter — base class for the 15 régimen-común gazettes.

Most CCAA boletines (BOCM, DOGC, DOGV, BOJA, BOPA, etc.) follow a similar
URL+HTML pattern: a daily sumario index links into per-disposition pages
with structured metadata.

Subclasses override:
  - host
  - sumario_url_template
  - boletín ISO code (e.g. "MAD" for BOCM)
  - kind extraction (some publish RD-Leg autonómicos as "Decreto Legislativo")
"""

from __future__ import annotations
import re
from datetime import date, datetime
from typing import AsyncIterable

from spain_tax.adapters._protocol import Adapter, AdapterParseError
from spain_tax.schema.norm import Norm
from spain_tax.schema.enums import NormKind, BindingForce, Jurisdiction, Branch


class GenericCCAAAdapter:
    """Base — subclasses set channel_id, host, ccaa_code, sumario_url_template."""
    channel_id: str = "ccaa_generic"
    parser_version: str = "ccaa_generic@1.0"
    host: str = ""
    ccaa_code: str = "XXX"      # MAD/CAT/AND/...
    sumario_url_template: str = ""    # e.g. "https://www.bocm.es/sumario/{date}"
    actor_organism: str = "AsambleaCCAA"

    async def seeds(self) -> AsyncIterable[str]:
        if not self.sumario_url_template:
            return
        today = date.today()
        for offset in range(0, 30):
            d = date.fromordinal(today.toordinal() - offset)
            yield self.sumario_url_template.format(date=d.strftime("%Y%m%d"))

    async def parse_index(self, html: str, source_url: str) -> AsyncIterable[str]:
        # Generic: links containing the host's per-doc pattern
        link_rx = re.compile(r'href="(/[^"]+\.(?:html|pdf|aspx)\??[^"]*)"', re.IGNORECASE)
        seen: set[str] = set()
        for m in link_rx.finditer(html):
            url = f"https://{self.host}{m.group(1)}" if self.host else m.group(1)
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
                                     f"{self.channel_id} PDF parsing deferred")

        html = raw.decode("utf-8", errors="replace")
        tree = HTMLParser(html)
        for sel in ("nav", "footer", "script", "style", "header"):
            for n in tree.css(sel):
                n.decompose()
        title_node = tree.css_first("h1, h2, .titulo")
        title = title_node.text(strip=True) if title_node else f"{self.ccaa_code} doc"
        body_node = tree.css_first("#contenido, .documento, body")
        body_md = body_node.text(separator="\n", strip=True) if body_node else ""

        return Norm(
            canonical_id=self.doc_id(source_url, {"slug": source_url.rsplit("/", 1)[-1][:60]}),
            kind=NormKind.LEY,        # CCAA leyes; subclass can override per-disposition
            natural_id=source_url.rsplit("/", 1)[-1][:60],
            title=title[:300],
            actor_jurisdiction=Jurisdiction.CCAA,
            actor_branch=Branch.LEGISLATIVO,
            actor_organism=self.actor_organism,
            channel_id=self.channel_id, source_url=source_url,
            raw_uri="", raw_sha="", fetched_at=datetime.utcnow(),
            parser_version=self.parser_version, license="public_domain",
            binding_force=BindingForce.PRIMARIA,
            body_md=body_md, body_chars=len(body_md),
        )

    def doc_id(self, source_url: str, parsed: dict) -> str:
        slug = re.sub(r"[^A-Za-z0-9_.-]+", "_",
                       parsed.get("slug") or source_url.rsplit("/", 1)[-1])[:60]
        return f"ES.CCAA.{self.ccaa_code}.{slug}" if slug else f"ES.CCAA.{self.ccaa_code}.unknown"


# ── Subclasses for the 15 régimen-común boletines ────────────────────
class BOCMAdapter(GenericCCAAAdapter):
    channel_id = "bocm"; host = "bocm.es"; ccaa_code = "MAD"
    actor_organism = "AsambleaMadrid"
    sumario_url_template = "https://www.bocm.es/sumario?d={date}"


class DOGCAdapter(GenericCCAAAdapter):
    channel_id = "dogc"; host = "dogc.gencat.cat"; ccaa_code = "CAT"
    actor_organism = "ParlamentCAT"
    sumario_url_template = "https://dogc.gencat.cat/ca/sumari-del-dogc/?dia={date}"


class DOGVAdapter(GenericCCAAAdapter):
    channel_id = "dogv"; host = "dogv.gva.es"; ccaa_code = "VAL"
    actor_organism = "Corts"
    sumario_url_template = "https://dogv.gva.es/sumarios?fecha={date}"


class BOPAAdapter(GenericCCAAAdapter):
    channel_id = "bopa"; host = "bopa.asturias.es"; ccaa_code = "AST"
    actor_organism = "JuntaAsturias"
    sumario_url_template = "https://bopa.asturias.es/sumario/{date}"


# ── Remaining 13 régimen-común boletines (added 2026-05-16) ───────────
class BOJAAdapter(GenericCCAAAdapter):
    channel_id = "boja"; host = "juntadeandalucia.es"; ccaa_code = "AND"
    actor_organism = "JuntaAndalucia"
    sumario_url_template = "https://www.juntadeandalucia.es/boja/{date}/index.html"


class BOAAdapter(GenericCCAAAdapter):
    channel_id = "boa"; host = "boa.aragon.es"; ccaa_code = "ARA"
    actor_organism = "GobiernoAragon"
    sumario_url_template = "https://boa.aragon.es/cgi-bin/EBOA/BRSCGI?CMD=VEROBJ&MLKOB={date}"


class BOIBAdapter(GenericCCAAAdapter):
    channel_id = "boib"; host = "caib.es"; ccaa_code = "BAL"
    actor_organism = "GobiernBaleares"
    sumario_url_template = "https://www.caib.es/eboibfront/es/{date}/sumari"


class BOC_CANAdapter(GenericCCAAAdapter):
    channel_id = "boc_can"; host = "gobiernodecanarias.org"; ccaa_code = "CAN"
    actor_organism = "GobiernoCanarias"
    sumario_url_template = "https://www.gobiernodecanarias.org/boc/{date}/index.html"


class BOC_CNTAdapter(GenericCCAAAdapter):
    channel_id = "boc_cnt"; host = "boc.cantabria.es"; ccaa_code = "CNT"
    actor_organism = "GobiernoCantabria"
    sumario_url_template = "https://boc.cantabria.es/boces/verAnuncioAction.do?fecha={date}"


class BOCYLAdapter(GenericCCAAAdapter):
    channel_id = "bocyl"; host = "bocyl.jcyl.es"; ccaa_code = "CYL"
    actor_organism = "CortesCyL"
    sumario_url_template = "https://bocyl.jcyl.es/boletin.do?fechaBoletin={date}"


class DOCMAdapter(GenericCCAAAdapter):
    channel_id = "docm"; host = "docm.castillalamancha.es"; ccaa_code = "CLM"
    actor_organism = "CortesCLM"
    sumario_url_template = "https://docm.castillalamancha.es/sumario.aspx?fecha={date}"


class DOEAdapter(GenericCCAAAdapter):
    channel_id = "doe"; host = "doe.juntaex.es"; ccaa_code = "EXT"
    actor_organism = "AsambleaExtremadura"
    sumario_url_template = "https://doe.juntaex.es/ultimosdoe/sumario.php?fecha={date}"


class DOGAdapter(GenericCCAAAdapter):
    channel_id = "dog"; host = "xunta.gal"; ccaa_code = "GAL"
    actor_organism = "ParlamentoGalicia"
    sumario_url_template = "https://www.xunta.gal/dog/Publicados/{date}/Index.html"


class BORAdapter(GenericCCAAAdapter):
    channel_id = "bor"; host = "web.larioja.org"; ccaa_code = "LRJ"
    actor_organism = "GobiernoRioja"
    sumario_url_template = "https://web.larioja.org/bor-portada?fecha={date}"


class BORMAdapter(GenericCCAAAdapter):
    channel_id = "borm"; host = "borm.es"; ccaa_code = "MUR"
    actor_organism = "AsambleaMurcia"
    sumario_url_template = "https://www.borm.es/borm/vista/principal/sumario.jsf?fecha={date}"


class BOCCEAdapter(GenericCCAAAdapter):
    channel_id = "bocce"; host = "ceuta.es"; ccaa_code = "CEU"
    actor_organism = "CiudadCeuta"
    sumario_url_template = "https://www.ceuta.es/ceuta/bocce-sumario/{date}"


class BOMEAdapter(GenericCCAAAdapter):
    channel_id = "bome"; host = "melilla.es"; ccaa_code = "MEL"
    actor_organism = "CiudadMelilla"
    sumario_url_template = "https://www.melilla.es/melillaportal/lacontent/sumario.jsp?fecha={date}"
