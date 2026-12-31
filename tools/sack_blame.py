"""Experiment: should CQR charge quarterbacks for only part of each sack? (Does not touch the live formula.)

    python tools/sack_blame.py CACHE_DIR OUT.json

Variants, all scored with the same split-half / year-to-year / win tests as tools/holdout.py:
  flat s      every sack counts s of its usual cost, the rest is treated as an average dropback
  pressure k  full charge, but credit back k of the sacks explained by facing more (or less) pressure than
              average (PFR pressures per QB-game, 2018 on)
  ftn s       sacks FTN charts as the QB's fault cost full price, all others s (2022 on)
League baselines and defense ratings are recomputed for each variant.
Also asks who sack rate belongs to: does it follow a QB to a new team, or stay with the team?
"""
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from qbrank import formula as F
from qbrank import validate as V
from qbrank.build import _ratings, qb_ids
from qbrank.data import RELEASES, _download, load_pbp, load_roster

SEASONS = range(2016, 2027)
AGE = 1e9
FLAT = [0.0, 0.25, 0.5, 0.75, 1.25, 1.5]
PRESSURE = [0.25, 0.5, 0.75, 1.0]
FTN = [0.0, 0.5]
VARIANTS = {'current': None, **{f'flat {s}': ('flat', s) for s in FLAT},
            **{f'pressure {k}': ('pressure', k) for k in PRESSURE}, **{f'ftn {s}': ('ftn', s) for s in FTN}}


def variant(x, spec):
    """Selected plays with sack costs changed. Only the pts and adj_yds columns differ from the live formula."""
    if spec is None:
        return x
    kind, k = spec
    x = x.copy()
    base = F.baselines(x)['dropback']
    sack = (x.is_qb & (x.kind == 'sack') & ~x.two_pt).values
    for col, avg in zip(('pts', 'adj_yds'), base):
        v = x[col].values.astype(float).copy()
        if kind == 'pressure':
            cost = v[sack].mean() - avg
            db = (x.is_qb & x.dropback & ~x.two_pt).values
            v[db] -= k * x.extra_sacks.values[db] * cost
        else:
            hit = sack & ~x.qb_fault.values if kind == 'ftn' else sack
            v[hit] = avg + k * (v[hit] - avg)
        x[col] = v
    return x


def load(season, cache):
    pbp = load_pbp(season, cache, max_age_hours=AGE)
    reg = pbp[pbp.season_type == 'REG']
    roster = load_roster(season, cache, max_age_hours=AGE)
    x = F.select_plays(reg, qb_ids(reg, roster))
    has = {'flat'}
    x['extra_sacks'], x['qb_fault'] = 0.0, False
    press = None
    if season >= 2018:
        p = pd.read_csv(_download(f'{RELEASES}/pfr_advstats/advstats_week_pass_{season}.csv', f'{cache}/pfr_{season}.csv', AGE))
        ids = pd.read_csv(f'{cache}/players.csv', low_memory=False, usecols=['gsis_id', 'pfr_id']).dropna()
        p['qb'] = p.pfr_player_id.map(ids.drop_duplicates('pfr_id').set_index('pfr_id').gsis_id)
        p = p.dropna(subset=['qb', 'times_pressured']).groupby(['game_id', 'qb']).times_pressured.sum()
        d = x[x.is_qb & x.dropback & ~x.two_pt]
        g = d.groupby(['game_id', 'qb']).agg(db=('dropback', 'size'), sacks=('sack', 'sum')).join(p)
        coverage = g.db[g.times_pressured.notna()].sum() / g.db.sum()
        ok = g.dropna()
        g['extra'] = ((g.times_pressured / g.db - ok.times_pressured.sum() / ok.db.sum())
                      * ok.sacks.sum() / ok.times_pressured.sum()).fillna(0.0)
        x['extra_sacks'] = pd.MultiIndex.from_frame(x[['game_id', 'qb']]).map(g.extra.to_dict()).values.astype(float)
        x['extra_sacks'] = x.extra_sacks.fillna(0.0)
        press = (g, coverage)
        has.add('pressure')
    if season >= 2022:
        f = pd.read_csv(_download(f'{RELEASES}/ftn_charting/ftn_charting_{season}.csv', f'{cache}/ftn_{season}.csv', AGE),
                        low_memory=False, usecols=['nflverse_game_id', 'nflverse_play_id', 'is_qb_fault_sack'])
        f = f[f.is_qb_fault_sack.astype(str).str.lower() == 'true']
        fault = set(zip(f.nflverse_game_id, f.nflverse_play_id))
        x['qb_fault'] = [k in fault for k in zip(x.game_id, x.play_id)]
        has.add('ftn')
    return reg, roster, x, has, press


def season_frames(job):
    season, cache = job
    reg, roster, x, has, press = load(season, cache)
    games = reg.drop_duplicates('game_id')[['game_id', 'home_team', 'away_team', 'home_score', 'away_score']]
    win = V._team_win_pct(x[x.is_qb], games).rename('win')
    out = {}
    for name, spec in VARIANTS.items():
        if spec and spec[0] not in has:
            continue
        v = variant(x, spec)
        cols = ['cqr', 'plays']
        full = V._metrics(v)[cols]
        a, b = (V._metrics(v[v.week % 2 == p])[cols] for p in (1, 0))
        j = a.join(b, lsuffix='1', rsuffix='2', how='inner')
        j = j[(j.plays1 >= V.MIN_HALF_PLAYS) & (j.plays2 >= V.MIN_HALF_PLAYS)]
        r = _ratings(v, reg)[0] if season == max(SEASONS) else None
        out[name] = (j, full[full.plays >= V.MIN_PLAYS].join(win), r)
    d = x[x.is_qb & x.dropback & ~x.two_pt]
    who = d.groupby(['qb', 'posteam']).agg(n=('dropback', 'size'), sacks=('sack', 'sum'),
                                           fault=('qb_fault', 'sum')).reset_index()
    if press:
        g = press[0].dropna().reset_index()
        g['posteam'] = pd.MultiIndex.from_frame(g[['game_id', 'qb']]).map(
            d.groupby(['game_id', 'qb']).posteam.first().to_dict())
        who = who.merge(g.groupby(['qb', 'posteam']).agg(pn=('db', 'sum'), pressures=('times_pressured', 'sum')).reset_index(), how='left')
    who['season'] = season
    names = roster.dropna(subset=['gsis_id']).drop_duplicates('gsis_id', keep='last').set_index('gsis_id').full_name
    return season, out, who, names, press[1] if press else None


# --- scoring: weighted correlations, so one QB-clustered bootstrap draw is just a weight per quarterback ---
def wcorr(a, b, w):
    """Correlation of a and b for every row of weights w (draws x QBs)."""
    s = w.sum(1)
    ma, mb = w @ a / s, w @ b / s
    return (w @ (a * b) / s - ma * mb) / np.sqrt((w @ (a * a) / s - ma ** 2) * (w @ (b * b) / s - mb ** 2))


def score(res, name, seasons, weights, qbs):
    """(split-half, year-to-year, win) per bootstrap draw; year-to-year pairs both end inside `seasons`
    or start the season before (as in tools/holdout.py)."""
    sp, yy, wn = [], [], []
    w = lambda idx: weights[:, qbs.get_indexer(idx)]
    for s in seasons:
        j, f, _ = res[s][name]
        sp.append(wcorr(j.cqr1.values, j.cqr2.values, w(j.index)))
        f = f.dropna(subset=['win'])
        wn.append(wcorr(f.cqr.values, f.win.values, w(f.index)))
        if s - 1 in res and name in res[s - 1] and (s > 2016 and s - 1 >= min(seasons) - (min(seasons) > 2016)):
            y = res[s - 1][name][1].join(res[s][name][1], lsuffix='0', rsuffix='1', how='inner')
            yy.append(wcorr(y.cqr0.values, y.cqr1.values, w(y.index)))
    return np.array([np.nanmean(v, axis=0) for v in (sp, yy, wn)])


def compare(res, names, seasons, qbs, draws=2000):
    rng = np.random.default_rng(7)
    boot = np.vstack([np.ones(len(qbs)), rng.multinomial(len(qbs), np.ones(len(qbs)) / len(qbs), draws)])
    cur = score(res, 'current', seasons, boot, qbs)
    out = {}
    for n in names:
        m = score(res, n, seasons, boot, qbs)
        d = np.vstack([m - cur, (m - cur).mean(0)])
        lo, hi = np.nanpercentile(d[:, 1:], [2.5, 97.5], axis=1)
        out[n] = {'split_yoy_win_mean': [round(float(v), 4) for v in (*m[:, 0], m[:, 0].mean())],
                  'diff': [round(float(v), 4) for v in d[:, 0]],
                  'ci': [[round(float(a), 4), round(float(b), 4)] for a, b in zip(lo, hi)]}
    return out


def ownership(who, hit, n, min_n=150, draws=2000):
    """Pair up QB-team seasons and correlate their rates (league-season average removed)."""
    t = who[who[n] >= min_n].dropna(subset=[hit]).copy()
    lg = who.groupby('season')[[hit, n]].sum()
    t['rate'] = t[hit] / t[n] - t.season.map(lg[hit] / lg[n])
    nxt = t.assign(season=t.season - 1)
    groups = {
        'same QB, same team, next year': t.merge(nxt, on=['qb', 'posteam', 'season']),
        'same QB, new team, next year': t.merge(nxt, on=['qb', 'season']).query('posteam_x != posteam_y'),
        'same team, new QB, next year': t.merge(nxt, on=['posteam', 'season']).query('qb_x != qb_y'),
        'same team, same year, two QBs': t.merge(t, on=['posteam', 'season']).query('qb_x < qb_y')}
    rng, out = np.random.default_rng(7), {}
    for k, g in groups.items():
        # resample by QB (or by team where the QBs differ) so repeat appearances stay together
        key = g['qb'] if 'qb' in g else g['posteam']
        codes, u = pd.factorize(key)
        w = np.vstack([np.ones(len(u)), rng.multinomial(len(u), np.ones(len(u)) / len(u), draws)])[:, codes]
        a, b = g.rate_x.values, g.rate_y.values
        if k == 'same team, same year, two QBs':   # order of the two QBs is arbitrary
            a, b, w = np.r_[a, b], np.r_[b, a], np.hstack([w, w])
        c = wcorr(a, b, w)
        out[k] = {'pairs': len(g), 'corr': round(float(c[0]), 3), 'ci': [round(float(v), 3) for v in np.nanpercentile(c[1:], [2.5, 97.5])]}
    return out


def main():
    cache, dest = sys.argv[1:3]
    with ProcessPoolExecutor(4) as ex:
        got = list(ex.map(season_frames, [(s, cache) for s in SEASONS]))
    res = {s: o for s, o, *_ in got}
    who = pd.concat([g[2] for g in got], ignore_index=True)
    qbs = pd.Index(sorted({q for o in res.values() for j, f, _ in o.values() for q in (*j.index, *f.index)}))
    fam = lambda *k: ['current'] + [n for n, s in VARIANTS.items() if s and s[0] in k]
    rep = {
        'pressure_coverage': {g[0]: round(g[4], 3) for g in got if g[4]},
        'fault_share': who[who.season >= 2022].groupby('season')[['fault', 'sacks']].sum().eval('fault/sacks').round(3).to_dict(),
        'tune flat 2016-2020': compare(res, fam('flat'), range(2016, 2021), qbs),
        'test flat 2021-2025': compare(res, fam('flat'), range(2021, 2026), qbs),
        'tune pressure 2018-2020': compare({s: res[s] for s in range(2018, 2021)}, fam('pressure'), range(2018, 2021), qbs),
        'test pressure 2021-2025': compare(res, fam('pressure'), range(2021, 2026), qbs),
        'ftn 2022-2025 (no tuning seasons)': compare({s: res[s] for s in range(2022, 2026)}, fam('ftn'), range(2022, 2026), qbs),
        'ftn 2023-2025 (no tuning seasons)': compare({s: res[s] for s in range(2023, 2026)}, fam('ftn'), range(2023, 2026), qbs),
        'sack rate': ownership(who, 'sacks', 'n'),
        'pressure rate': ownership(who.dropna(subset=['pn']), 'pressures', 'pn')}
    names, now = got[-1][3], res[max(SEASONS)]
    r0 = now['current'][2]
    r0 = r0[r0.qualified]
    w = who[who.season == max(SEASONS)].groupby('qb')[['n', 'sacks', 'fault', 'pn', 'pressures']].sum()
    t = pd.DataFrame({'name': names.reindex(r0.index), 'sack%': 100 * w.sacks / w.n, 'press%': 100 * w.pressures / w.pn,
                      'fault': w.fault, 'cqr': r0.cqr, 'rank': r0['rank']}).loc[r0.index]
    for n in ('flat 0.5', 'flat 0.75', 'pressure 0.5', 'pressure 1.0', 'ftn 0.5'):
        r = now[n][2].loc[r0.index]
        t[n], t[n + ' rank'] = r.cqr, r['rank']
    rep['this season'] = t.round(1).sort_values('rank').to_dict('records')
    json.dump(rep, open(dest, 'w'), indent=1, default=float)
    for k, v in rep.items():
        print('\n==', k)
        if k == 'this season':
            print(pd.DataFrame(v).to_string())
        elif isinstance(v, dict):
            for a, b in v.items():
                print('  ', a, b)


if __name__ == '__main__':
    main()
