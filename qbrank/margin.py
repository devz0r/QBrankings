"""Margins of error: how far a rating could move from play-to-play luck alone.

The standard error comes from the spread of a QB's own play values around that QB's average. Checked on
2021-2026 odd-week vs. even-week ratings (192 QB-seasons): 80% ranges covered 80% of the real differences.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .formula import QB_PRIOR_DROPBACKS, cqr

Z80 = 1.2816   # 80% range


def raw_se(q: pd.DataFrame, r: pd.DataFrame) -> pd.Series:
    """Standard error of each QB's value per dropback, before any cushion."""
    v = r.total / r.denom.where(r.denom > 0)
    resid = q.w_value + q.schedule - q.w_dropback * q.qb.map(v)
    return np.sqrt(resid.pow(2).groupby(q.qb).sum()).reindex(r.index) / r.denom.where(r.denom > 0)


def cqr_se(q: pd.DataFrame, r: pd.DataFrame) -> pd.Series:
    """Standard error of value per dropback after the 100-dropback cushion."""
    return raw_se(q, r) * r.denom / (r.denom + QB_PRIOR_DROPBACKS)


def score_range(value: float, se: float) -> tuple[float, float]:
    return float(cqr(value - Z80 * se)), float(cqr(value + Z80 * se))
