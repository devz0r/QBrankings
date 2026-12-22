"""Live check: how the frozen formula performs on games it never saw during design.

CQR v1.1 was frozen after Week 6 of 2026, so only later games are scored. Each weekly build compares CQR
with EPA per play, ANY/A and passer rating:
  * split-half: a QB's rating in odd weeks vs. even weeks, using only games after the freeze
  * early vs. late: do the earlier weeks predict the later ones? In 2026 that is Weeks 1-6 predicting
    Week 7 onward, so every game being predicted came after the freeze.
Differences carry 95% intervals from resampling quarterbacks.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import formula as F
from .stats import box

METRICS = {'cqr': 'CQR', 'epa': 'EPA per play', 'anya': 'ANY/A', 'rating': 'Passer rating'}
MIN_PLAYS = 60   # per half
FROZEN_AFTER = (2026, 6)   # season, week


def _metrics(x: pd.DataFrame) -> pd.DataFrame:
    q = F.play_values(x)
    q = F.apply_defense(q, F.defense_adjustments(q))
    r = F.rate(q, prior=0.0)
    b = box(q)
    return pd.DataFrame({'cqr': r.per_dropback, 'plays': r.plays, 'rating': b.rating, 'anya': b.anya,
                         'epa': q.groupby('qb').epa.mean()})


def _row_corr(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Correlation of each row of `a` with the same row of `b`."""
    a = a - a.mean(axis=1, keepdims=True)
    b = b - b.mean(axis=1, keepdims=True)
    return (a * b).sum(axis=1) / np.sqrt((a * a).sum(axis=1) * (b * b).sum(axis=1))


def _pair(a: pd.DataFrame, b: pd.DataFrame):
    """Correlation of each metric between two samples, plus 95% intervals on CQR minus each other metric."""
    j = a.join(b, lsuffix='1', rsuffix='2', how='inner')
    j = j[(j.plays1 >= MIN_PLAYS) & (j.plays2 >= MIN_PLAYS)].dropna()
    if len(j) < 10:
        return {k: None for k in METRICS}, {}, len(j)
    point = {k: round(float(np.corrcoef(j[k + '1'], j[k + '2'])[0, 1]), 3) for k in METRICS}
    draws = np.random.default_rng(11).integers(0, len(j), (1000, len(j)))   # one row of QBs per resample
    boots = {k: _row_corr(j[k + '1'].values[draws], j[k + '2'].values[draws]) for k in METRICS}
    ci = {k: [round(float(v), 3) for v in np.nanpercentile(boots['cqr'] - boots[k], [2.5, 97.5])] for k in METRICS if k != 'cqr'}
    return point, ci, len(j)


def live_check(x: pd.DataFrame, season: int) -> dict | None:
    weeks = sorted(int(w) for w in x.week.unique())
    if len(weeks) < 4:
        return None
    cut = weeks[len(weeks) // 2 - 1]
    scored = x
    if season == FROZEN_AFTER[0]:
        cut = FROZEN_AFTER[1]
        scored = x[x.week > cut]
        if scored.week.nunique() < 4:
            return None
    split, split_ci, n_split = _pair(_metrics(scored[scored.week % 2 == 1]), _metrics(scored[scored.week % 2 == 0]))
    early, early_ci, n_early = _pair(_metrics(x[x.week <= cut]), _metrics(x[x.week > cut]))
    return {'version': F.FORMULA_VERSION, 'independent': season >= FROZEN_AFTER[0],
            'scored_from_week': int(scored.week.min()), 'through_week': weeks[-1], 'early_through_week': cut,
            'qbs_split': n_split, 'qbs_early_late': n_early,
            'metrics': [{'key': k, 'label': v, 'split_half': split[k], 'early_vs_late': early[k],
                         'split_ci': split_ci.get(k), 'early_ci': early_ci.get(k)} for k, v in METRICS.items()]}
