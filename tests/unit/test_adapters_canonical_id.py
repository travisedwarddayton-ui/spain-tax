"""Round-trip tests for every adapter's canonical_id grammar.

These guard against drift in the canonical_id format — if an adapter starts
returning "ES.LEY.35.2006.0" instead of "ES.LEY.35.2006", the cross-ref
resolver in citation.py stops finding the right node and edge emit silently
breaks. These tests catch that regression.
"""

from __future__ import annotations
# pytest-optional — these tests use only assert statements; runnable
# directly via the test harness in scripts/run_unit_tests.py if pytest
# is unavailable.

from spain_tax.adapters.boe import BOEAdapter
from spain_tax.adapters.dgt import DGTAdapter
from spain_tax.adapters.icac import ICACAdapter
from spain_tax.adapters.teac import TEACAdapter
from spain_tax.adapters.aeat_informa import AEATInformaAdapter
from spain_tax.adapters.tgss import TGSSAdapter
from spain_tax.adapters.itss import ITSSAdapter
from spain_tax.adapters.cendoj import CendojAdapter
from spain_tax.adapters.tc import TCAdapter
from spain_tax.adapters.tjue import TJUEAdapter
from spain_tax.adapters.eurlex import EURLexAdapter
from spain_tax.adapters.aeca import AECAAdapter
from spain_tax.adapters.catastro import CatastroAdapter
from spain_tax.adapters._ccaa_generic import BOCMAdapter, DOGCAdapter
from spain_tax.schema.enums import NormKind


# ── BOE ───────────────────────────────────────────────────────────────
def test_boe_ley():
    cid = BOEAdapter().doc_id(
        "https://www.boe.es/diario_boe/xml.php?id=BOE-A-2006-20764",
        {"boe_id": "BOE-A-2006-20764", "kind": NormKind.LEY},
    )
    assert cid == "ES.LEY.20764.2006"


def test_boe_rd():
    cid = BOEAdapter().doc_id(
        "https://www.boe.es/...?id=BOE-A-2007-15984",
        {"boe_id": "BOE-A-2007-15984", "kind": NormKind.REGLAMENTO},
    )
    assert cid == "ES.RD.15984.2007"


# ── DGT ───────────────────────────────────────────────────────────────
def test_dgt_explicit():
    assert DGTAdapter().doc_id("", {"vnum": "1234", "yy": "2024"}) == "ES.DGT.V1234.2024"


def test_dgt_from_url_2digit_year():
    assert DGTAdapter().doc_id(
        "https://petete.tributos.hacienda.gob.es/?num_consulta=V0567-23", {},
    ) == "ES.DGT.V0567.2023"


def test_dgt_from_url_4digit_year():
    assert DGTAdapter().doc_id(
        "https://petete.tributos.hacienda.gob.es/?num_consulta=V1500-2024", {},
    ) == "ES.DGT.V1500.2024"


# ── ICAC ──────────────────────────────────────────────────────────────
def test_icac_consulta():
    cid = ICACAdapter().doc_id(
        "https://www.icac.gob.es/consultas/boicac-123-consulta-4",
        {"is_resolucion": False, "html": "BOICAC nº 123 ... Consulta 4 ..."},
    )
    assert cid == "ES.ICAC.CONS.BOICAC.123.4"


def test_icac_resolucion():
    cid = ICACAdapter().doc_id(
        "https://www.icac.gob.es/normativa/contabilidad/resoluciones-icac/1-marzo-2024",
        {"is_resolucion": True},
    )
    assert cid.startswith("ES.ICAC.RES.")


# ── TEAC ──────────────────────────────────────────────────────────────
def test_teac_central():
    assert TEACAdapter().doc_id(
        "", {"tribunal": "TEAC", "num": "01234", "year": "2024"},
    ) == "ES.TEAC.01234.2024"


def test_tear_regional():
    assert TEACAdapter().doc_id(
        "", {"tribunal": "TEAR-MAD", "num": "00567", "year": "2023"},
    ) == "ES.TEAR.MAD.00567.2023"


# ── AEAT INFORMA ─────────────────────────────────────────────────────
def test_aeat_informa():
    assert AEATInformaAdapter().doc_id(
        "https://sede.agenciatributaria.gob.es/informa/131234.html", {},
    ) == "ES.INFORMA.131234"


# ── TGSS / ITSS ──────────────────────────────────────────────────────
def test_tgss_slug():
    cid = TGSSAdapter().doc_id(
        "https://www.seg-social.es/wps/portal/wss/.../alta-autonomos.html", {})
    assert cid.startswith("ES.TGSS.")


def test_itss_ct():
    assert ITSSAdapter().doc_id(
        "", {"ct_num": "1", "ct_year": "2023"},
    ) == "ES.ITSS.CT.001.2023"


# ── CENDOJ ────────────────────────────────────────────────────────────
def test_cendoj_sts():
    assert CendojAdapter().doc_id(
        "", {"tribunal": "STS", "num": "1234", "year": "2024"},
    ) == "ES.STS.1234.2024.S3"


def test_cendoj_san():
    assert CendojAdapter().doc_id(
        "", {"tribunal": "SAN", "num": "567", "year": "2023"},
    ) == "ES.SAN.0567.2023.S3"


def test_cendoj_stsj():
    assert CendojAdapter().doc_id(
        "", {"tribunal": "STSJ", "region": "mad", "num": "89", "year": "2024"},
    ) == "ES.STSJ.MAD.0089.2024"


# ── TC + TJUE ─────────────────────────────────────────────────────────
def test_tc():
    assert TCAdapter().doc_id("", {"num": "89", "year": "2024"}) == "ES.STC.0089.2024"


def test_tjue():
    assert TJUEAdapter().doc_id("", {"num": "788", "year": "2019"}) == "EU.STJUE.C.788.2019"


# ── EUR-Lex CELEX ─────────────────────────────────────────────────────
def test_eurlex_directiva_iva():
    cid = EURLexAdapter().doc_id(
        "https://eur-lex.europa.eu/legal-content/ES/TXT/HTML/?uri=CELEX:32006L0112", {})
    assert cid == "EU.DIR.2006.112"


def test_eurlex_reglamento_cau():
    cid = EURLexAdapter().doc_id(
        "https://eur-lex.europa.eu/legal-content/ES/TXT/HTML/?uri=CELEX:32013R0952", {})
    assert cid == "EU.REG.952.2013"


def test_eurlex_atad_dir():
    cid = EURLexAdapter().doc_id(
        "https://eur-lex.europa.eu/legal-content/ES/TXT/HTML/?uri=CELEX:32016L1164", {})
    assert cid == "EU.DIR.2016.1164"


# ── CCAA ──────────────────────────────────────────────────────────────
def test_bocm():
    cid = BOCMAdapter().doc_id(
        "https://www.bocm.es/.../doc-12345.html",
        {"slug": "doc-12345.html"},
    )
    assert cid == "ES.CCAA.MAD.doc-12345.html"


def test_dogc():
    cid = DOGCAdapter().doc_id(
        "https://dogc.gencat.cat/.../doc-X.html",
        {"slug": "doc-X.html"},
    )
    assert cid == "ES.CCAA.CAT.doc-X.html"


# ── AECA / Catastro ──────────────────────────────────────────────────
def test_aeca():
    cid = AECAAdapter().doc_id("https://www.aeca.es/publicaciones/documento-99/", {})
    assert cid.startswith("ES.AECA.")


def test_catastro():
    cid = CatastroAdapter().doc_id("https://www.catastro.minhap.es/.../circular-1-2024.html", {})
    assert cid.startswith("ES.CATASTRO.")
