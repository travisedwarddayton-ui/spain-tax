"""Deadlines — evaluate Lever.election_deadline_rule against today.

Surfaces "this lever's election deadline is in N days" in optimise output.
Pure functions; no I/O.
"""

from __future__ import annotations
from datetime import date, timedelta
from typing import Optional


def evaluate_deadline_rule(rule: str, today: date) -> Optional[date]:
    """Map a structured rule string to a concrete date for `today`.

    Known rules:
      'before_dec_31_prior_year' → Dec 31 of (today.year - 1) if today is in Q1
                                   else Dec 31 of today.year
      'with_first_alta_censal'   → None (event-bound, not date-bound)
      'before_modelo_036_filing' → None (event-bound)
      'any_time_within_period'   → end of current period
      'before_jan_31_period'     → Jan 31 of current year
      ''                         → None (lever has no election deadline)
    """
    if not rule:
        return None
    if rule == "before_dec_31_prior_year":
        # Election for next year is made in current year
        return date(today.year, 12, 31)
    if rule == "before_jan_31_period":
        return date(today.year, 1, 31)
    if rule == "any_time_within_period":
        return date(today.year, 12, 31)
    # Event-bound rules don't have a date
    return None


def days_until(target: Optional[date], today: date) -> Optional[int]:
    if target is None:
        return None
    return (target - today).days
