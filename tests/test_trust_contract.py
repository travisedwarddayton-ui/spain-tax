"""Trust-contract tests — invariants the audit/optimise pipeline must hold.

If any of these fail in CI, an unattributed verdict could ship. Don't ship.
"""
from __future__ import annotations
import inspect
import pytest

from spain_tax.services import audit_rules
from spain_tax.services.audit_rules import (
    _ANCHOR_NORMS, OBLIGATION_TO_FORM,
    FindingTrustViolation, _finding,
)


def test_every_obligation_has_anchor_norms():
    """Every obligation listed in OBLIGATION_TO_FORM must have at least one
    anchor norm in _ANCHOR_NORMS. Otherwise _finding() will refuse to build."""
    for ob in OBLIGATION_TO_FORM:
        assert ob in _ANCHOR_NORMS, f"obligation '{ob}' missing _ANCHOR_NORMS entry"
        assert _ANCHOR_NORMS[ob], f"obligation '{ob}' has empty anchor list"


def test_every_anchor_obligation_has_form_code():
    """Symmetry — every anchor obligation must declare its form_code."""
    for ob in _ANCHOR_NORMS:
        assert ob in OBLIGATION_TO_FORM, f"obligation '{ob}' missing OBLIGATION_TO_FORM"


def test_finding_refuses_unknown_obligation():
    with pytest.raises(FindingTrustViolation):
        _finding(
            obligation="nonexistent_obligation",
            label="x", severity="ok", declared=0.0, expected=0.0,
            period_year=2024, period_quarter=None,
            deadline_iso="2024-01-01", raw_evidence=[],
        )


def test_finding_always_carries_citations():
    """Every successfully-built finding has ≥1 citation."""
    f = _finding(
        obligation="iva_quarterly",
        label="x", severity="ok", declared=0.0, expected=0.0,
        period_year=2024, period_quarter=1,
        deadline_iso="2024-04-20", raw_evidence=[],
    )
    assert len(f["citations"]) >= 1
    assert f["form_code"] == "303"


def test_no_check_function_bypasses_finding():
    """Every public check_* function must construct findings via _finding,
    not via raw dict literal. Catches the case where someone copies a finding
    shape into a function body and skips the trust-contract enforcement.

    Detection: look at each check_* function's source; assert it calls _finding.
    """
    suspicious = []
    for name, fn in inspect.getmembers(audit_rules, inspect.isfunction):
        if not name.startswith("check_"):
            continue
        src = inspect.getsource(fn)
        if "_finding(" not in src:
            suspicious.append(name)
    assert not suspicious, f"check functions that bypass _finding(): {suspicious}"


def test_severity_vocabulary_complete():
    """Severity values used in the rule library are a finite known set."""
    KNOWN = {"ok", "warning", "deficit", "missing",
             "contradiction", "inapplicable", "opportunity"}
    # Smoke a finding through and check the severity emitted is in vocab.
    f = _finding(
        obligation="iva_quarterly",
        label="x", severity="ok", declared=10.0, expected=10.0,
        period_year=2024, period_quarter=1,
        deadline_iso="2024-04-20", raw_evidence=[],
    )
    assert f["severity"] in KNOWN
