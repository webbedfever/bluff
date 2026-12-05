"""
Team stats for team pages and team comparisons, ranked across all 30 teams.

ESPN's team table gives every team's own and opponents' season totals
(points, field goals, threes, free throws, rebounds, turnovers, steals…).
From those, Bluff calculates the advanced stats below with the standard
public formulas. They're labelled "calculated by Bluff": the NBA's official
ratings use tracked possessions, so these can differ slightly.

    Possessions (estimate) = FGA − OREB + TOV + 0.44 × FTA, averaged between
                             the team and its opponents (same games)
    ORTG   = 100 × points scored ÷ possessions
    DRTG   = 100 × points allowed ÷ possessions
    NetRtg = ORTG − DRTG
    Pace   = possessions per game
    eFG%   = (FGM + 0.5 × 3PM) ÷ FGA
    TS%    = PTS ÷ (2 × (FGA + 0.44 × FTA))
    TOV%   = 100 × TOV ÷ possessions
    STL%   = 100 × steals ÷ opponent possessions
    OREB%  = OREB ÷ (OREB + opponent DREB)
    DREB%  = DREB ÷ (DREB + opponent OREB)
    AST%   = assists ÷ field goals made
    FTr    = FTA ÷ FGA
    3PAr   = 3PA ÷ FGA
"""

# key, label, kind, higher_is_better, calculated, has_bar
STATS = [
    ("ppg", "PPG", "count", True, False, False),
    ("opp_ppg", "OPP PPG", "count", False, False, False),
    ("rpg", "REB", "count", True, False, False),
    ("apg", "AST", "count", True, False, False),
    ("spg", "STL", "count", True, False, False),
    ("bpg", "BLK", "count", True, False, False),
    ("topg", "TOV", "count", False, False, False),
    ("fg_pct", "FG%", "pct", True, False, True),
    ("fg3_pct", "3PT%", "pct", True, False, True),
    ("ft_pct", "FT%", "pct", True, False, True),
    ("efg_pct", "eFG%", "pct", True, True, True),
    ("ts_pct", "TS%", "pct", True, True, True),
    ("ortg", "ORTG", "rating", True, True, False),
    ("drtg", "DRTG", "rating", False, True, False),
    ("net_rtg", "NetRtg", "rating", True, True, False),
    ("pace", "Pace", "rating", True, True, False),
    ("tov_pct", "TOV%", "pct", False, True, False),
    ("stl_pct", "STL%", "pct", True, True, False),
    ("oreb_pct", "OREB%", "pct", True, True, False),
    ("dreb_pct", "DREB%", "pct", True, True, False),
    ("ast_pct", "AST%", "pct", True, True, False),
    ("ftr", "FTr", "ratio", True, True, False),
    ("fg3a_rate", "3PAr", "ratio", True, True, False),
]
LABELS = {s[0]: s for s in STATS}


def _g(d, *names):
    for name in names:
        value = d.get(name)
        if value is not None:
            return value
    return None


def _div(a, b, scale=1.0):
    if a is None or b in (None, 0):
        return None
    return a / b * scale


def possessions(side, other):
    fga, oreb, tov, fta = (_g(side, "fieldGoalsAttempted"), _g(side, "offensiveRebounds"),
                           _g(side, "turnovers"), _g(side, "freeThrowsAttempted"))
    if None in (fga, oreb, tov, fta):
        return None
    return fga - oreb + tov + 0.44 * fta


def derive(raw):
    """One team's {"own", "opp"} totals -> {stat: value}."""

    own, opp = raw.get("own") or {}, raw.get("opp") or {}
    gp = None
    if _g(own, "points") and _g(own, "avgPoints"):
        gp = round(_g(own, "points") / _g(own, "avgPoints"))
    gp = gp or _g(own, "gamesPlayed")
    out = {
        "ppg": _g(own, "avgPoints"),
        "opp_ppg": _g(opp, "avgPoints"),
        "rpg": _g(own, "avgRebounds"),
        "apg": _g(own, "avgAssists"),
        "spg": _g(own, "avgSteals"),
        "bpg": _g(own, "avgBlocks"),
        "topg": _g(own, "avgTurnovers"),
        "fg_pct": _g(own, "fieldGoalPct"),
        "fg3_pct": _g(own, "threePointFieldGoalPct", "threePointPct"),
        "ft_pct": _g(own, "freeThrowPct"),
        "gp": gp,
    }
    fgm, fga, fg3m, fg3a = (_g(own, "fieldGoalsMade"), _g(own, "fieldGoalsAttempted"),
                            _g(own, "threePointFieldGoalsMade"), _g(own, "threePointFieldGoalsAttempted"))
    pts, fta = _g(own, "points"), _g(own, "freeThrowsAttempted")
    if fgm is not None and fga and fg3m is not None:
        out["efg_pct"] = 100 * (fgm + 0.5 * fg3m) / fga
    if pts is not None and fga is not None and fta is not None and (fga + 0.44 * fta):
        out["ts_pct"] = 100 * pts / (2 * (fga + 0.44 * fta))
    p_own, p_opp = possessions(own, opp), possessions(opp, own)
    poss = (p_own + p_opp) / 2 if p_own and p_opp else None
    opp_pts = _g(opp, "points")
    if poss:
        out["ortg"] = _div(pts, poss, 100)
        out["drtg"] = _div(opp_pts, poss, 100)
        if out["ortg"] is not None and out["drtg"] is not None:
            out["net_rtg"] = out["ortg"] - out["drtg"]
        out["pace"] = _div(poss, gp)
        out["tov_pct"] = _div(_g(own, "turnovers"), poss, 100)
    if p_opp:
        out["stl_pct"] = _div(_g(own, "steals"), p_opp, 100)
    oreb, dreb = _g(own, "offensiveRebounds"), _g(own, "defensiveRebounds")
    o_oreb, o_dreb = _g(opp, "offensiveRebounds"), _g(opp, "defensiveRebounds")
    if oreb is not None and o_dreb is not None:
        out["oreb_pct"] = _div(oreb, oreb + o_dreb, 100)
    if dreb is not None and o_oreb is not None:
        out["dreb_pct"] = _div(dreb, dreb + o_oreb, 100)
    out["ast_pct"] = _div(_g(own, "assists"), fgm, 100)
    out["ftr"] = _div(fta, fga)
    out["fg3a_rate"] = _div(fg3a, fga)
    return {k: (round(v, 3) if isinstance(v, float) else v) for k, v in out.items()}


def rank_all(table):
    """{abbr: {stat: value}} -> {abbr: {stat: {"value", "rank", "of"}}}, ties share a place."""

    ranked = {abbr: {} for abbr in table}
    for key, _label, _kind, higher, _calc, _bar in STATS:
        pool = [(round(v[key], 2), abbr) for abbr, v in table.items() if v.get(key) is not None]
        pool.sort(key=lambda item: -item[0] if higher else item[0])
        place, previous = 0, object()
        for index, (value, abbr) in enumerate(pool):
            if value != previous:
                place, previous = index + 1, value
            ranked[abbr][key] = {"value": table[abbr][key], "rank": place, "of": len(pool)}
        for abbr, v in table.items():
            if v.get(key) is None:
                ranked[abbr][key] = {"value": None, "rank": None, "of": len(pool)}
    return ranked


def league_table(raw_by_team):
    """Parsed byteam data (raw own/opp totals) -> ranked stats for every team."""

    if not raw_by_team:
        return {}
    first = next(iter(raw_by_team.values()))
    if "own" not in first:
        return {}   # cache from an older version: refetched within 30 minutes
    table = {abbr: derive(raw) for abbr, raw in raw_by_team.items()}
    ranked = rank_all(table)
    lows = {key: min((v[key] for v in table.values() if v.get(key) is not None), default=None) for key, *_ in STATS}
    highs = {key: max((v[key] for v in table.values() if v.get(key) is not None), default=None) for key, *_ in STATS}
    for abbr in ranked:
        ranked[abbr]["_range"] = {k: [lows[k], highs[k]] for k in lows}
    return ranked


def as_list(entry):
    """One team's ranked stats as an ordered list for the page."""

    if not entry:
        return []
    out = []
    for key, label, kind, higher, calculated, bar in STATS:
        stat = entry.get(key) or {}
        if stat.get("value") is None:
            continue
        low, high = (entry.get("_range") or {}).get(key, [None, None])
        out.append({"key": key, "label": label, "kind": kind, "value": stat["value"], "rank": stat["rank"], "of": stat["of"],
                    "higher_is_better": higher, "calculated": calculated, "bar": bar, "league_low": low, "league_high": high})
    return out
