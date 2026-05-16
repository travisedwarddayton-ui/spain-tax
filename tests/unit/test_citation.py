"""Tests for schema/citation.py — parse_citation + render_canonical_id round-trips."""

from __future__ import annotations

from spain_tax.schema.citation import (
    parse_citation, render_canonical_id, CitationKind, LEY_SHORTHAND,
)


# ── parse_citation ────────────────────────────────────────────────────
def test_parse_lirpf_article():
    cit = parse_citation("véase art. 27 LIRPF para más detalle")
    assert cit is not None
    assert cit.canonical_id == "ES.LEY.35.2006.art.27"


def test_parse_lirpf_apartado():
    cit = parse_citation("según art. 27.2 LIRPF")
    assert cit is not None
    assert cit.canonical_id == "ES.LEY.35.2006.art.27.2"


def test_parse_lirpf_letra():
    cit = parse_citation("art. 30.5.b LIRPF establece...")
    assert cit is not None
    assert cit.canonical_id == "ES.LEY.35.2006.art.30.5.b"


def test_parse_liva_article():
    cit = parse_citation("art. 95 LIVA — limitaciones IVA vehículos")
    assert cit is not None
    assert cit.canonical_id == "ES.LEY.37.1992.art.95"


def test_parse_lis_article():
    cit = parse_citation("art. 103 LIS — amortización acelerada")
    assert cit is not None
    assert cit.canonical_id == "ES.LEY.27.2014.art.103"


def test_parse_dgt_consulta_2digit_year():
    cit = parse_citation("ver consulta V1234-24")
    assert cit is not None
    assert cit.canonical_id == "ES.DGT.V1234.2024"


def test_parse_dgt_consulta_4digit_year():
    cit = parse_citation("DGT V0567-2023 establece")
    assert cit is not None
    assert cit.canonical_id == "ES.DGT.V0567.2023"


def test_parse_teac():
    cit = parse_citation("TEAC 00/01234/2018 unificó criterio")
    assert cit is not None
    assert cit.canonical_id == "ES.TEAC.01234.2018"


def test_parse_sts():
    cit = parse_citation("STS 1234/2024 Sala 3ª")
    assert cit is not None
    assert cit.canonical_id == "ES.STS.1234.2024.S3"


def test_parse_rd():
    cit = parse_citation("RD 439/2007, reglamento IRPF")
    assert cit is not None
    assert cit.canonical_id == "ES.RD.439.2007"


def test_parse_rdl():
    cit = parse_citation("RD-Ley 13/2010")
    assert cit is not None
    assert cit.canonical_id == "ES.RDL.13.2010"


def test_parse_rdleg():
    cit = parse_citation("Real Decreto Legislativo 8/2015")
    assert cit is not None
    assert cit.canonical_id == "ES.RDLEG.8.2015"


def test_parse_eu_directive():
    cit = parse_citation("Directiva 2006/112/CE del Consejo")
    assert cit is not None
    assert cit.canonical_id == "EU.DIR.2006.112"


def test_parse_no_match():
    cit = parse_citation("texto sin ninguna cita relevante")
    assert cit is None


# ── render_canonical_id ───────────────────────────────────────────────
def test_render_ley():
    assert render_canonical_id(kind="ley", num=35, year=2006) == "ES.LEY.35.2006"


def test_render_ley_with_article():
    assert render_canonical_id(kind="ley", num=35, year=2006, art=27) == "ES.LEY.35.2006.art.27"


def test_render_ley_with_apartado():
    assert render_canonical_id(kind="ley", num=35, year=2006, art=27, ap=2) == "ES.LEY.35.2006.art.27.2"


def test_render_ley_with_letra():
    assert render_canonical_id(kind="ley", num=35, year=2006, art=30, ap=5, letra="b") == \
        "ES.LEY.35.2006.art.30.5.b"


def test_render_dgt_consulta():
    assert render_canonical_id(kind="dgt_consulta", num=1234, year=2024) == "ES.DGT.V1234.2024"


def test_render_sts_default_sala():
    assert render_canonical_id(kind="sts", num=1234, year=2024) == "ES.STS.1234.2024.S3"


def test_render_stsj():
    assert render_canonical_id(kind="stsj", region="MAD", num=89, year=2024) == "ES.STSJ.MAD.0089.2024"


def test_render_eu_directive():
    assert render_canonical_id(kind="eu_directive", num=112, year=2006) == "EU.DIR.2006.112"


def test_render_eu_regulation():
    assert render_canonical_id(kind="eu_regulation", num=952, year=2013) == "EU.REG.952.2013"


def test_render_norma_foral():
    assert render_canonical_id(kind="norma_foral", territorio="BIZ", num=13, year=2013) == \
        "PV.NF.BIZ.13.2013"


def test_render_unknown_kind_raises():
    try:
        render_canonical_id(kind="madeup", num=1, year=2024)
    except ValueError:
        return
    assert False, "should have raised ValueError"


# ── round-trip: render → parse → render ───────────────────────────────
def test_roundtrip_dgt():
    cid = render_canonical_id(kind="dgt_consulta", num=1234, year=2024)
    cit = parse_citation(f"según DGT V1234-24")
    assert cit.canonical_id == cid


def test_roundtrip_sts():
    cid = render_canonical_id(kind="sts", num=1234, year=2024)
    cit = parse_citation("ver STS 1234/2024 Sala 3ª")
    assert cit.canonical_id == cid


# ── ley shorthand table coverage ──────────────────────────────────────
def test_shorthand_lookup_has_all_main_taxes():
    expected = {"LIRPF", "LIS", "LIVA", "LGT", "LISD", "LITPAJD", "LIIEE", "LIP",
                 "LIRNR", "LRHL", "TRLGSS", "LETA", "LSC", "PGC"}
    assert expected <= set(LEY_SHORTHAND)
