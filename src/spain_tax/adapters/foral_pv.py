"""Foral País Vasco adapter — 3 territorios históricos (Álava, Bizkaia, Gipuzkoa).

País Vasco has its own complete tax system per the Concierto Económico:
each territorio histórico legislates its own IRPF, IS, IVA partial, ISD,
ITP. That means 3 parallel mini-corpora to crawl. Sources:

  Álava   — araba.eus      (BOTHA — Boletín Oficial THA)
  Bizkaia — bizkaia.eus    (BOB)
  Gipuzkoa— gipuzkoa.eus   (BOG)

Plus each Diputación Foral publishes consultas vinculantes (HF Álava,
HF Bizkaia, HF Gipuzkoa) and has its own TEAF (Tribunal Económico
Administrativo Foral).

Canonical:
  PV.NF.{AVA|BIZ|GIP}.{NNN}.{YYYY}      Norma Foral
  PV.HF.{AVA|BIZ|GIP}.{vnum}.{YYYY}     Hacienda Foral consulta
  PV.TEAF.{AVA|BIZ|GIP}.{NNN}.{YYYY}    TEAF resolución
"""

from __future__ import annotations
import re
from datetime import date, datetime
from typing import AsyncIterable

from spain_tax.adapters._protocol import Adapter, AdapterParseError
from spain_tax.schema.norm import Norm
from spain_tax.schema.enums import NormKind, BindingForce, Jurisdiction, Branch


class _ForalPVBase:
    """Base for the three territorios — subclasses set ccaa_code + host."""
    ccaa_code: str = "AVA"        # AVA | BIZ | GIP
    host: str = "araba.eus"
    parser_version: str = "foralpv@1.0"
    organism: str = "JuntasGenerales_Alava"
    boletin_path: str = "/botha"

    async def seeds(self) -> AsyncIterable[str]:
        # Last 90 days of boletín
        today = date.today()
        for offset in range(0, 90):
            d = date.fromordinal(today.toordinal() - offset)
            yield f"https://{self.host}{self.boletin_path}/{d.strftime('%Y/%m/%d')}"

    async def parse_index(self, html: str, source_url: str) -> AsyncIterable[str]:
        link_rx = re.compile(r'href="(/[^"]+(?:norma-foral|disposicion|anuncio)[^"]*)"', re.IGNORECASE)
        seen: set[str] = set()
        for m in link_rx.finditer(html):
            url = f"https://{self.host}{m.group(1)}"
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
                                     f"foral PV {self.ccaa_code} PDF deferred to v1.1")
        html = raw.decode("utf-8", errors="replace")
        tree = HTMLParser(html)
        for sel in ("nav", "footer", "script", "style", "header"):
            for n in tree.css(sel):
                n.decompose()
        title_node = tree.css_first("h1, h2, .titulo")
        title = title_node.text(strip=True) if title_node else f"PV-{self.ccaa_code} doc"
        body_node = tree.css_first("#contenido, .documento, body")
        body_md = body_node.text(separator="\n", strip=True) if body_node else ""

        # Try to extract Norma Foral N/YYYY from body
        nf_match = re.search(r"\bNorma\s+Foral\s+(\d{1,3})/(\d{4})", html, re.IGNORECASE)
        if nf_match:
            num, year = nf_match.group(1), nf_match.group(2)
            canonical_id = f"PV.NF.{self.ccaa_code}.{num}.{year}"
            kind = NormKind.NORMA_FORAL
        else:
            slug = source_url.rstrip("/").rsplit("/", 1)[-1][:60]
            canonical_id = f"PV.NF.{self.ccaa_code}.{slug}"
            kind = NormKind.NORMA_FORAL

        return Norm(
            canonical_id=canonical_id, kind=kind,
            natural_id=canonical_id, title=title[:300],
            actor_jurisdiction=Jurisdiction.FORAL_PV,
            actor_branch=Branch.LEGISLATIVO,
            actor_organism=self.organism,
            channel_id=self.channel_id, source_url=source_url,
            raw_uri="", raw_sha="", fetched_at=datetime.utcnow(),
            parser_version=self.parser_version, license="public_domain",
            binding_force=BindingForce.PRIMARIA,
            body_md=body_md, body_chars=len(body_md),
        )

    def doc_id(self, source_url: str, parsed: dict) -> str:
        num = parsed.get("num") or ""
        year = parsed.get("year") or ""
        if num and year:
            return f"PV.NF.{self.ccaa_code}.{num}.{year}"
        slug = re.sub(r"[^A-Za-z0-9_.-]+", "_",
                       source_url.rstrip("/").rsplit("/", 1)[-1])[:60]
        return f"PV.NF.{self.ccaa_code}.{slug}"


class BOTHAAdapter(_ForalPVBase):
    channel_id = "botha"; ccaa_code = "AVA"; host = "araba.eus"
    organism = "JuntasGenerales_Alava"; boletin_path = "/botha"


class BOBAdapter(_ForalPVBase):
    channel_id = "bob"; ccaa_code = "BIZ"; host = "bizkaia.eus"
    organism = "JuntasGenerales_Bizkaia"; boletin_path = "/bob"


class BOGAdapter(_ForalPVBase):
    channel_id = "bog"; ccaa_code = "GIP"; host = "gipuzkoa.eus"
    organism = "JuntasGenerales_Gipuzkoa"; boletin_path = "/bog"
