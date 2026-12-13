"""Story text: headline, description, X caption and hashtags.

Writers are interchangeable:
  template   free, deterministic, always available
  anthropic  Claude (ANTHROPIC_API_KEY, SPORTSROOM_ANTHROPIC_MODEL, default claude-haiku-5-5)
  openai     OpenAI (OPENAI_API_KEY, SPORTSROOM_OPENAI_MODEL, default gpt-4.1-mini)

Posts are text only. The voice follows the user's reference posts (sports-media style:
the most interesting fact first, stats on their own lines, short context only when the
data supports it, no filler, no forced hashtags; editorial posts may end with a short reaction,
see sportsroom/voice.py) and the format is picked per
story (statline, injury report, multi-game table, breaking-news line, ...).

An AI writer only ever sees the verified facts, and whatever it returns must pass
check(): every number must come from the facts, every NBA player and team named must
be in the facts, quotes only when they appear word for word in the credited report, no
injury talk or "record"/"career" claims the data doesn't support, no links (a post with
a URL costs X $0.20 instead of $0.015), no emoji in informational posts, and the caption must fit in a post.
Anything that fails is rejected and the template writer is used instead, so a draft is
never built on an invented claim.
"""

import hashlib
import json
import os
import re

import requests

CAPTION_MAX = 280
HEADLINE_MAX = 90
DESCRIPTION_MAX = 600

LONG_POST_MAX = 25000       # X Premium accounts


def caption_limit(cfg):
    return LONG_POST_MAX if (cfg or {}).get("x_long_posts") else CAPTION_MAX


STYLE = """You write NBA posts for Bluff's X account. Text only: no images, no hashtags.
Write like a sharp, human sports account, not like an AI or a stats database:
- Open with the news or the performance itself. No warm-up line, no "What a night", no closing commentary.
- Pick the format that fits the story:
  * Performance or recap: "<Player> in <Team> <score> <win/loss> vs. the <Opponent>:" then a blank line, then one
    stat per line ("31 PTS", "11-19 FG", "4-7 3PT", "9 REB", "7 AST"), most important first; add "(team-high)" only
    where the facts mark it. End with at most one or two short context lines (season average, season-high,
    "Nth triple-double this season") and only when the facts contain them.
  * Multi-game stretch: "<Player> over his last N games:" then one line per game or the averages, then one context line.
  * Injury / availability: one plain sentence or a short list ("<Player> (<body part>) is listed as out.").
  * Team result: the result and the one number that makes it notable, with the final score.
  * A list (top scorers, injuries): a short title line, then one item per line.
- Vary the wording between posts; don't force every story into one template.
- Personality: a performance or team story may end with ONE short reaction line when the numbers earn it
  ("Wow.", "What a run.", "He's been on another level.", "They're rolling 🔥"), and at most one emoji
  (🔥 a big night or a hot run, 👀 something to watch, 🤯 something extraordinary). Not every post needs one.
  The reaction never adds a fact, a number, a name or a claim (no comebacks, no injuries, no history).
- Injury, availability, lineup and roster news stay plain and informational: no reactions, no emoji.
- Use player and team names the way fans do (short team names like "Grizzlies").
- Use ONLY the numbers, names, teams and facts given. No rankings, records, careers, milestones, awards, history
  or "first ever" unless the facts state them. Never invent quotes. No links."""

FORMAT = """Return ONLY a JSON object with these keys:
"headline": max 80 characters, a plain website headline;
"description": 1-3 short sentences for the website (max 450 characters);
"caption": the X post itself, with line breaks (\\n) laid out as described, max {limit} characters;
"hashtags": [] (leave empty)."""


# ---------------------------------------------------------
# Facts helpers
# ---------------------------------------------------------

def _team_name(t):
    return (t or {}).get("name") or (t or {}).get("abbr") or ""


def _short(t):
    return (t or {}).get("short") or (t or {}).get("name") or (t or {}).get("abbr") or ""


def _line_bits(ln, keys=("reb", "ast", "stl", "blk")):
    labels = {"reb": "rebounds", "ast": "assists", "stl": "steals", "blk": "blocks"}
    return [f"{ln[k]} {labels[k]}" for k in keys if ln.get(k)]


def _score_text(f):
    s = f.get("score") or {}
    if s.get("team") is None or s.get("opp") is None:
        return ""
    return f"{s['team']}-{s['opp']}"


def _pick(options, key, avoid=()):
    """A deterministic choice per story, skipping recently used headlines when possible."""
    h = int(hashlib.sha256(key.encode()).hexdigest(), 16)
    ordered = options[h % len(options):] + options[:h % len(options)]
    for o in ordered:
        if o not in avoid:
            return o
    return ordered[0]


# ---------------------------------------------------------
# Template writer (free, always available)
# ---------------------------------------------------------

def _credit(facts):
    src = facts.get("source") or {}
    if not src.get("handle"):
        return ""
    return str(facts.get("credit_format") or "Per @{handle}").format(handle=src["handle"], reporter=src.get("reporter") or "")


def _with_credit(draft, facts):
    credit = _credit(facts)
    if credit and credit.lower() not in draft["caption"].lower():
        draft["caption"] = draft["caption"].rstrip() + "\n\n" + credit
    if credit and credit.lower() not in draft["description"].lower():
        draft["description"] = draft["description"].rstrip() + f" ({credit}.)"
    return draft


def _ordinal(n):
    n = int(n)
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def _fit(head, body, context, limit, final=""):
    """Header, a block of stat lines, an optional final-score line and short context lines, trimmed
    (context first, then the least important stats) to fit one post."""
    body, context = list(body), list(context)
    while True:
        parts = [head] + (["\n".join(body)] if body else []) + ([final] if final else []) + (["\n".join(context)] if context else [])
        caption = "\n\n".join(parts)
        if x_length(caption) <= limit or (not context and len(body) <= 3):
            return caption
        if context:
            context.pop()
        else:
            body.pop()


def _result_phrase(f):
    """'Grizzlies 102-88 win vs. the Blazers' / 'Grizzlies 88-102 loss at the Blazers'."""
    team, opp = _short(f.get("team")), _short(f.get("opponent"))
    where = "vs." if f.get("home") else "at"
    s = f.get("score") or {}
    if s.get("team") is None or s.get("opp") is None:
        return f"{team} game {where} the {opp}"
    return f"{team} {s['team']}-{s['opp']} {'win' if f.get('result') == 'W' else 'loss'} {where} the {opp}"


def _final(f):
    s = f.get("score") or {}
    if s.get("team") is None:
        return ""
    return f"Final: {_short(f.get('team'))} {s['team']}, {_short(f.get('opponent'))} {s['opp']}"


STAT_LABEL = {"pts": "PTS", "reb": "REB", "ast": "AST", "stl": "STL", "blk": "BLK"}


def _stat_lines(f, order):
    ln, highs = f.get("line") or {}, f.get("team_highs") or {}
    out = []
    for key in order:
        if key in STAT_LABEL:
            v = ln.get(key)
            if v is None or (key in ("stl", "blk") and (v or 0) < 2 and f.get("kind") != "triple_double"):
                continue                     # a single steal or block is noise in a stat block
            tag = highs.get(key) if key in ("pts", "reb", "ast") else None
            out.append(f"{v} {STAT_LABEL[key]}" + (f" ({tag})" if tag else ""))
        elif key == "fg" and ln.get("fga"):
            out.append(f"{ln['fgm']}-{ln['fga']} FG")
        elif key == "3pt" and ln.get("fg3a"):
            out.append(f"{ln['fg3m']}-{ln['fg3a']} 3PT")
        elif key == "ft" and ln.get("fta"):
            out.append(f"{ln['ftm']}-{ln['fta']} FT")
        elif key == "min" and ln.get("min"):
            out.append(f"{ln['min']} MIN")
    return out


ORDER = {
    "triple_double": ("pts", "reb", "ast", "stl", "blk", "fg"),
    "big_double": ("pts", "reb", "fg", "ast", "blk", "stl"),
    "efficient": ("pts", "fg", "3pt", "ft", "reb", "ast"),
}
DEFAULT_ORDER = ("pts", "fg", "3pt", "ft", "reb", "ast", "stl", "blk")


def _player_context(f):
    """Short context lines, each one backed by a fact Bluff computed (never assumed)."""
    out = []
    high = f.get("season_high")
    if high:
        out.append(f"Season-high in points (previous best: {high['previous_best']}).")
    counts = f.get("season_counts") or {}
    if counts.get("triple_doubles") and f.get("kind") == "triple_double":
        out.append(f"{_ordinal(counts['triple_doubles'])} triple-double this season.")
    if counts.get("forty") and counts.get("forty") > 1 and (f.get("line") or {}).get("pts", 0) >= counts.get("forty_mark", 40):
        out.append(f"{_ordinal(counts['forty'])} {counts.get('forty_mark', 40)}-point game this season.")
    avg = f.get("season_avg") or {}
    if f.get("kind") == "breakout" and avg.get("pts") is not None and not high:
        out.append(f"He came in averaging {avg['pts']} PPG.")
    return out[:2]                      # one or two lines of context, never a paragraph


def _stretch_write(facts, key, recent, limit=CAPTION_MAX):
    """'Donovan Mitchell over his last 6 games:' then one line per game, most recent first:
    '31 PTS, 5 REB, 8 AST @ ORL'. Multi-game posts ALWAYS use '@' before the opponent, home or away."""
    p, n, av = facts["player"], facts["n"], facts["averages"]
    name = p["name"]
    run = facts.get("thirty_run")
    options = [f"{name} over his last {n}: {av['pts']} points a night", f"{name} is rolling: {av['pts']} PPG in his last {n}"]
    if run:
        options.insert(0, f"{name} has {run} straight {facts.get('run_threshold', 30)}-point games")
    elif "consistent" in facts.get("reasons", []) and "avg" not in facts.get("reasons", []):
        options = [f"{name} over his last {n}: {av['pts']}, {av['reb']} and {av['ast']} a night"]
    headline = _pick(options, key, recent)
    rows = [stretch_row(g) for g in facts["games"]]
    from sportsroom import voice
    avg_line = (f"Averaging {av['pts']} PTS, {av['reb']} REB, {av['ast']} AST"
                + (f" on {_whole(av['fg_pct'])}% FG" if av.get("fg_pct") is not None else "") + " in that span.")
    tail = voice.stretch_closer(facts, key)
    caption = None
    # The rows always; then the averages and the reaction while they fit (a shorter reaction, then none).
    for extra in ([avg_line, tail], [avg_line, voice.stretch_closer(facts, key, shortest=True)], [avg_line], []):
        extra = [x for x in extra if x]
        text = f"{name} over his last {n} games:\n\n" + "\n".join(rows) + "".join(f"\n\n{x}" for x in extra)
        if x_length(text) <= limit:
            caption = text
            break
    if caption is None:
        caption = _fit(f"{name} over his last {n} games:", rows, [], limit)
    games = facts["games"]
    desc = (f"{name} is averaging {av['pts']} points, {av['reb']} rebounds and {av['ast']} assists over his last {n} games"
            + (f" on {av['fg_pct']}% shooting" if av.get("fg_pct") is not None else "") + "."
            + (f" That's well above his season average of {facts['season_avg']['pts']}." if "above_season" in facts.get("reasons", []) and facts.get("season_avg") else "")
            + f" Most recent: {games[0]['pts']} points @ {games[0]['opponent']} on {games[0]['date_short']}.")
    return {"headline": headline, "description": desc, "caption": caption, "hashtags": []}


def stretch_row(g):
    return f"{g['pts']} PTS, {g['reb']} REB, {g['ast']} AST @ {g['opponent']}"


def _status_write(facts, key, recent, limit=CAPTION_MAX):
    p, k = facts["player"], facts["kind"]
    name, team = p["name"], _short(facts.get("team"))
    if k == "injury":
        status, detail = facts["status"], facts.get("detail")
        who = f"{name} ({detail.lower()})" if detail else name
        headline = _pick([f"{name} listed as {status}", f"Injury report: {name} is {status.lower()}"], key, recent)
        desc = f"{name} is listed as {status.lower()}{' (' + detail.lower() + ')' if detail else ''} on the {team} injury report."
        head = f"{who} is listed as {status.lower()} for the {team}."
        g = facts.get("last_game")
        body = []
        if g:
            ln = g["line"]
            desc += f" In his last game, against the {_short(g['opponent'])}, he had {ln['pts']} points, {ln['reb']} rebounds and {ln['ast']} assists."
            body = [f"Last game vs. {_short(g['opponent'])}:"] + _stat_lines({"line": ln}, ("pts", "reb", "ast", "min"))
        desc += " No timeline has been reported in Bluff's data."
        caption = _fit(head, body, [], limit)
        return {"headline": headline, "description": desc, "caption": caption, "hashtags": []}
    # return
    if facts.get("stage") == "confirmed":
        ln = facts["line"]
        missed = facts.get("missed_games")
        after = f"after missing {missed} games" if missed else f"after being listed as out since {facts.get('out_since_label')}"
        headline = _pick([f"{name} is back: {ln['pts']} points in his return", f"{name} returns {after}"], key, recent)
        desc = f"{name} returned {after} and had {ln['pts']} points, {ln['reb']} rebounds and {ln['ast']} assists in {ln['min']} minutes against the {_short(facts['opponent'])}."
        score = _score_text(facts)
        if score:
            desc += f" The {team} {'won' if facts['result'] == 'W' else 'lost'} {score}."
        caption = _fit(f"{name} returned {after} in the {_result_phrase(facts)}:",
                       _stat_lines(facts, ("pts", "reb", "ast", "fg", "min")), [], limit)
        return {"headline": headline, "description": desc, "caption": caption, "hashtags": []}
    since = facts.get("out_since_label")
    headline = f"{name} is off the {team} injury report"
    desc = (f"{name}, listed as out{' since ' + since if since else ''}, no longer appears on the {team} injury report. "
            "Bluff will confirm his return once he plays.")
    caption = f"{name} is no longer on the {team} injury report{' (listed out since ' + since + ')' if since else ''}."
    return {"headline": headline, "description": desc, "caption": caption, "hashtags": []}


def _move_write(facts, key, recent, limit=CAPTION_MAX):
    p = facts["player"]
    name, to, frm = p["name"], _short(facts["to_team"]), _short(facts["from_team"])
    headline = _pick([f"{name} is now on the {to} roster", f"{name} moves from the {frm} to the {to}"], key, recent)
    avg = facts.get("season_avg") or {}
    desc = f"{name} now appears on the {_team_name(facts['to_team'])} roster after starting the season with the {frm}."
    if avg.get("pts") is not None:
        desc += f" He's averaging {avg['pts']} points this season."
    if facts.get("jersey_changed") and p.get("jersey"):
        desc += f" He's listed at #{p['jersey']}."
    context = []
    if avg.get("pts") is not None:
        context.append(f"{avg['pts']} PPG this season.")
    caption = _fit(f"{name} is now on the {to} roster, moving from the {frm}.", [], context, limit)
    return {"headline": headline, "description": desc, "caption": caption, "hashtags": []}


def _asset_words(x):
    return x.get("name") if x.get("type") == "player" else x.get("text") or ""


def _and_list(items):
    items = [i for i in items if i]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _trade_write(facts, key, recent, limit=CAPTION_MAX):
    """Trade:
    The Brooklyn Nets are trading <players and picks> to the New Orleans Pelicans for <players and picks>, per @ShamsCharania.
    Every name and pick is the article's own, in its order; full team names, or nicknames if it wouldn't fit."""
    a, b = facts["team_a"], facts["team_b"]
    out = _and_list([_asset_words(x) for x in facts.get("sends_a") or []])
    got = _and_list([_asset_words(x) for x in facts.get("sends_b") or []])
    agreed = facts.get("stage") != "completed"
    credit = facts.get("credit_text") or ""

    def sentence(name):
        if out and got:
            body = f"The {name(a)} {'are trading' if agreed else 'have traded'} {out} to the {name(b)} for {got}"
        elif out:
            body = f"The {name(a)} {'are trading' if agreed else 'have traded'} {out} to the {name(b)}"
        else:
            body = f"The {name(a)} {'are acquiring' if agreed else 'have acquired'} {got} from the {name(b)}"
        return body + (f", {credit}." if credit else ".")

    line = sentence(_team_name)
    if x_length("Trade:\n" + line) > limit:
        line = sentence(_short)
    moving = sorted(facts.get("players") or [], key=lambda p: -float((facts.get("season_ppg") or {}).get(p.get("id") or "", 0) or 0))
    if moving:
        star = moving[0]
        dest = b if star.get("to") == b["abbr"] else a
        head = f"Trade: {star['name']} headed to the {_short(dest)}"
    else:
        head = f"Trade: {_short(a)} and {_short(b)} make a deal"
    return {"headline": head[:HEADLINE_MAX], "description": line, "caption": "Trade:\n" + line, "hashtags": []}


def _matchup_report_write(facts, key, recent, limit=CAPTION_MAX):
    """One game's injury report, both teams. Tries the roomiest layout first and only tightens it
    (grouping by status, then last names) when it wouldn't fit in one post; nobody is dropped."""
    away, home = facts["away"], facts["home"]
    head = f"Injury report: {_short(away)} @ {_short(home)} ({facts['date_short']})"
    from sportsroom.detect_live import last_name

    def listing(side):
        rows = [f"{x['name']} - {x['status_label']}" for x in side["players"]]
        return f"{side['abbr']}:\n" + ("\n".join(rows) if rows else "None")

    def grouped(side, short=False):
        if not side["players"]:
            return f"{side['abbr']}: None"
        groups = {}
        for x in side["players"]:
            groups.setdefault(x["status_label"], []).append(last_name(x["name"]) if short else x["name"])
        return side["abbr"] + "\n" + "\n".join(f"{label}: {', '.join(names)}" for label, names in groups.items())

    caption = head
    for build in (lambda s: listing(s), lambda s: grouped(s), lambda s: grouped(s, True)):
        caption = head + "\n\n" + "\n\n".join(build(s) for s in (away, home))
        if x_length(caption) <= limit:
            break
    n = sum(len(s["players"]) for s in (away, home))
    headline = f"{_short(away)} @ {_short(home)} injury report: {n} listed"
    desc = (f"Injury report for {_team_name(away)} at {_team_name(home)} on {facts['day']}: "
            + "; ".join(f"{s['abbr']}: " + (", ".join(f"{x['name']} ({x['status_label']})" for x in s["players"]) or "none") for s in (away, home)) + ".")
    return {"headline": headline[:HEADLINE_MAX], "description": desc[:DESCRIPTION_MAX], "caption": caption, "hashtags": []}


def _status_update_write(facts, key, recent, limit=CAPTION_MAX):
    p = facts["player"]
    who = f"{p['name']} ({facts['body']})" if facts.get("body") else p["name"]
    status = (facts.get("status_label") or "").lower()
    day = facts["day"]
    change = facts["change"]
    if change == "downgraded":
        line = f"{who} downgraded to {status} {day}."
        head = f"{p['name']} downgraded to {status}"
    elif change == "upgraded":
        line = f"{who} upgraded to {status} {day}."
        head = f"{p['name']} upgraded to {status}"
    elif change == "listed":
        line = f"{who} is {status} {day}."
        head = f"{p['name']} is {status} {day}"
    else:
        line = f"{who} is off the injury report {day}."
        head = f"{p['name']} is off the injury report"
    abbr = str((facts.get("team") or {}).get("abbr") or p.get("team") or "").upper()
    if abbr and not line.startswith(f"{abbr}:"):
        line = f"{abbr}: {line}"                       # "MIN: Jaden McDaniels (illness) downgraded to out Sunday."
    desc = line + (f" He was listed as {facts['previous_label'].lower()}." if facts.get("previous_label") and change != "listed" else "")
    return {"headline": head[:HEADLINE_MAX], "description": desc, "caption": line, "hashtags": []}


def _available_write(facts, key, recent, limit=CAPTION_MAX):
    """'Ja Morant is available tonight against the Lakers.' Plain and informational, like status updates."""
    p, opp = facts["player"], _short(facts.get("opponent"))
    line = f"{p['name']} is available {facts.get('when') or 'tonight'} against the {opp}."
    desc = line + (f" He had been listed as {facts['previous_label'].lower()}." if facts.get("previous_label") else "")
    return {"headline": f"{p['name']} is available vs. the {opp}"[:HEADLINE_MAX], "description": desc, "caption": line, "hashtags": []}


def _lineup_write(facts, key, recent, limit=CAPTION_MAX):
    team = _short(facts["team"])
    names = [x["last"] for x in facts["starters"]]
    line = f"{team} will start {', '.join(names)} on {facts['day']}."      # Bluff's own wording
    if x_length(line) > limit:
        line = f"{team} starters {facts['day']}: {', '.join(names)}."
    opp = facts.get("opponent")
    desc = f"The {_team_name(facts['team'])} confirmed their starting lineup" + (f" against the {_short(opp)}" if opp else "") \
        + ": " + ", ".join(x["name"] for x in facts["starters"]) + "."
    return {"headline": f"{team} starting lineup for {facts['day']}", "description": desc, "caption": line, "hashtags": []}


def _playoff_phrase(label):
    """'NBA Finals, Game 4' -> 'Game 4 of the NBA Finals'; 'Playoffs - Round 2, Game 3' -> 'Game 3 of Round 2'."""
    game = re.search(r"Game (\d+)", label or "")
    rnd = re.search(r"Round (\d+)", label or "")
    where = "the NBA Finals" if "Finals" in (label or "") else f"Round {rnd.group(1)}" if rnd else "the playoffs"
    return f"Game {game.group(1)} of {where}" if game else where


def _whole(n):
    """Scores are whole numbers: 102.0 -> 102."""
    try:
        f = float(n)
    except (TypeError, ValueError):
        return n
    return int(f) if f.is_integer() else f


def _tournament_write(facts, key, recent, limit=CAPTION_MAX):
    sub = facts["sub"]
    if sub == "preview":
        games = facts["games"]
        title = facts["stage_label"] if facts["event"] != "nba_cup" else f"NBA Cup {facts['stage_label']}"
        if facts["event"] == "playoffs" and not title.startswith("NBA Finals"):
            title = f"NBA Playoffs, {title}"
        rows = [f"{_short(g['away'])} @ {_short(g['home'])}" for g in games]
        if len(games) == 1:
            line = f"{title}: {rows[0]}, {facts['day']} at {games[0]['time']}."
        else:
            line = f"{title}, {facts['day']}:\n\n" + "\n".join(f"{r}, {g['time']}" for r, g in zip(rows, games))
        return {"headline": f"{title}: {', '.join(rows)}"[:HEADLINE_MAX],
                "description": line.replace(":\n\n", ": ").replace("\n", "; "), "caption": line, "hashtags": []}
    w, l, sc = _short(facts["winner"]), _short(facts["loser"]), facts["score"]
    score = f"{_whole(sc['winner'])}-{_whole(sc['loser'])}"
    if sub == "cup_result" and facts.get("next_round"):
        line = f"The {w} beat the {l} {score} to advance to the {facts['year']} NBA Cup {facts['next_round']}."
        head = f"{w} advance to the NBA Cup {facts['next_round']}"
    elif sub in ("cup_result", "cup_champion"):
        # The championship: a celebration, with the real teams, year and score (one of a few phrasings).
        W, L, yr = _team_name(facts["winner"]), _team_name(facts["loser"]), facts["year"]
        options = [
            f"The {W} are the {yr} NBA Cup Champions.\n\nThey beat the {L} {score} in the final. 🏆🔥",
            f"The {W} have overcome the {L} in the NBA Cup Final, {score}.\n\n{yr} NBA Cup Champions. 🏆",
            f"The {W} are the {yr} NBA Cup Champions. 🔥🔥\n\nFinal: {w} {_whole(sc['winner'])}, {l} {_whole(sc['loser'])}.",
        ]
        line = _pick(options, key, recent)
        head = f"{w} are the {yr} NBA Cup Champions"
        return {"headline": head[:HEADLINE_MAX], "description": line.replace("\n\n", " ").replace(" 🏆🔥", "").replace(" 🏆", "").replace(" 🔥🔥", ""),
                "caption": line, "hashtags": []}
    elif sub == "play_in":
        line = f"The {w} beat the {l} {score} in the Play-In Tournament."
        head = f"{w} beat the {l} in the Play-In"
    else:
        line = f"The {w} beat the {l} {score} in {_playoff_phrase(facts.get('label'))}."
        head = f"{w} take {_playoff_phrase(facts.get('label'))}"
    return {"headline": head[:HEADLINE_MAX], "description": line, "caption": line, "hashtags": []}


def _standings_write(facts, key, recent, limit=CAPTION_MAX):
    t, r = facts["team"], facts["record"]
    conf = f"{facts['conference']} Conference"
    line = f"The {_team_name(t)} have moved to the top of the {conf} as the No. 1 seed ({r['wins']}-{r['losses']})."
    return {"headline": f"{_short(t)} take the No. 1 seed in the {facts['conference']}", "description": line, "caption": line, "hashtags": []}


def _records_write(facts, key, recent, limit=CAPTION_MAX):
    t, n, w, l = facts["team"], facts["last_n"], facts["wins"], facts["losses"]
    se = facts["season"]
    if facts["sub"] == "cold":
        line = f"The {_team_name(t)} are {w}-{l} in their last {n} games."
        head = f"{_short(t)} are {w}-{l} in their last {n}"
    else:
        line = f"The {_team_name(t)} have won {w} of their last {n} games."
        head = f"{_short(t)} have won {w} of their last {n}"
    caption = line + f"\n\n{se['wins']}-{se['losses']} on the season."
    desc = caption.replace("\n\n", " ")
    from sportsroom import voice
    tail = voice.records_closer(facts, key)
    if tail and x_length(caption + "\n\n" + tail) <= limit:
        caption += "\n\n" + tail
    return {"headline": head, "description": desc, "caption": caption, "hashtags": []}


def template_write(facts, key="", recent=(), limit=CAPTION_MAX):
    k = facts.get("kind")
    if str(k).startswith("news_"):
        draft = dict(facts.get("template_draft") or {})
        if not draft:
            raise ValueError("news story without a template draft")
        return _with_credit({"headline": draft["headline"], "description": draft.get("description", ""),
                             "caption": draft["caption"], "hashtags": []}, facts)
    from sportsroom import performance
    if k in performance.PERF_KINDS:
        return performance.write(facts, key)
    if k == "matchup_injury_report":
        return _matchup_report_write(facts, key, recent, limit)
    if k == "player_status":
        return _status_update_write(facts, key, recent, limit)
    if k == "lineup":
        return _lineup_write(facts, key, recent, limit)
    if k == "player_available":
        return _available_write(facts, key, recent, limit)
    if k == "tournament":
        return _tournament_write(facts, key, recent, limit)
    if k == "standings":
        return _standings_write(facts, key, recent, limit)
    if k == "records":
        return _records_write(facts, key, recent, limit)
    if k == "stretch":
        return _stretch_write(facts, key, recent, limit)
    if k in ("injury", "return"):
        return _with_credit(_status_write(facts, key, recent, limit), facts)
    if k == "roster_move":
        return _with_credit(_move_write(facts, key, recent, limit), facts)
    if k == "trade":
        return _trade_write(facts, key, recent, limit)
    if k == "night":
        leaders = facts["leaders"]
        top = leaders[0]
        rows = [f"{r['name']} ({r['team']}) - {r['pts']} PTS" for r in leaders]
        headline = _pick([f"{top['name']} leads the night with {top['pts']}",
                          f"Tonight's top scorers: {top['name']} sets the pace",
                          f"{top['pts']} from {top['name']} tops a {facts['games']}-game night"], key, recent)
        description = f"The top scorers from {facts['games']} games. " + "; ".join(r.replace(" - ", ": ") for r in rows) + "."
        title = f"Top scorers{' ' + facts['date_label'] if facts.get('date_label') else ''} ({facts['games']} games):"
        return {"headline": headline, "description": description, "caption": _fit(title, rows, [], limit), "hashtags": []}

    if facts.get("player"):
        p, ln = facts["player"], facts["line"]
        name, team, opp = p["name"], _short(facts["team"]), _short(facts["opponent"])
        pts = ln["pts"]
        result = "win" if facts["result"] == "W" else "loss"
        score = _score_text(facts)
        bits = _line_bits(ln)
        extra = (", " + ", ".join(bits[:2])) if bits else ""
        if k == "triple_double":
            tri = [f"{ln[x]} {lab}" for x, lab in (("pts", "points"), ("reb", "rebounds"), ("ast", "assists"), ("stl", "steals"), ("blk", "blocks")) if (ln.get(x) or 0) >= 10]
            headline = _pick([f"Triple-double: {name} posts {' / '.join(t.split()[0] for t in tri)}",
                              f"{name} fills the sheet with a triple-double",
                              f"{name} does it all against the {opp}"], key, recent)
            lead = f"{name} recorded a triple-double: " + ", ".join(tri) + "."
        elif k == "efficient":
            headline = _pick([f"{name}: {pts} points on {ln['fgm']}-of-{ln['fga']} shooting",
                              f"Hard to miss: {name} goes {ln['fgm']}-for-{ln['fga']}",
                              f"{name} scores {pts} on {facts['fg_pct']}% shooting"], key, recent)
            lead = f"{name} scored {pts} points on {ln['fgm']}-of-{ln['fga']} shooting ({facts['fg_pct']}%){extra}."
        elif k == "breakout" and facts.get("season_avg"):
            avg = facts["season_avg"]["pts"]
            headline = _pick([f"{name} erupts for {pts}", f"{pts} for {name}, well above his {avg} average",
                              f"A night to remember for {name}: {pts} points"], key, recent)
            lead = f"{name} scored {pts} points{extra}, well above his season average of {avg}."
        elif k == "big_double":
            headline = _pick([f"{name} dominates: {pts} points, {ln['reb']} rebounds",
                              f"{pts} and {ln['reb']}: {name} owns the paint",
                              f"Monster double-double from {name}"], key, recent)
            lead = f"{name} put up {pts} points and {ln['reb']} rebounds."
        else:
            headline = _pick([f"{name} goes off for {pts}", f"{name} drops {pts} on the {opp}",
                              f"{pts} points for {name}"], key, recent)
            lead = f"{name} scored {pts} points{extra}."
        high = facts.get("season_high")
        if high:
            lead += f" It's his highest-scoring game of the season (previous best: {high['previous_best']})."
        context = f" The {team} {'won' if result == 'win' else 'lost'} {score} against the {opp}." if score else ""
        # Two openings, chosen per story so the feed doesn't read like one template.
        if _pick(["a", "b"], key + ":open") == "a" or not score:
            head, final = f"{name} in {_result_phrase(facts)}:", ""
        else:
            head, final = f"{name} vs. the {opp}:", _final(facts)
        caption = _fit(head, _stat_lines(facts, ORDER.get(k, DEFAULT_ORDER)), _player_context(facts), limit, final)
        return {"headline": headline, "description": lead + context, "caption": caption, "hashtags": []}

    team, opp = _short(facts["team"]), _short(facts["opponent"])
    score = _score_text(facts)
    if k == "comeback":
        d = facts["comeback"]["deficit"]
        headline = _pick([f"The {team} erase a {d}-point deficit", f"Down {d}, the {team} come all the way back",
                          f"{d}-point comeback: {team} stun the {opp}"], key, recent)
        lead = f"The {team} came back from {d} points down to beat the {opp}, {score}."
        first = f"The {team} came back from {d} down to beat the {opp}."
    elif k == "streak":
        n = facts["streak"]
        headline = _pick([f"{n} straight: the {team} keep rolling", f"The {team} win their {n}th in a row",
                          f"Make it {n} in a row for the {team}"], key, recent)
        lead = f"The {team} beat the {opp} {score} for their {n}th straight win."
        first = f"The {team} have won {n} straight."
    elif k == "blowout":
        m = facts["margin"]
        headline = _pick([f"The {team} rout the {opp} by {m}", f"{m}-point statement from the {team}",
                          f"No contest: {team} {score} {opp}"], key, recent)
        lead = f"The {team} beat the {opp} by {m}, {score}."
        first = f"The {team} beat the {opp} by {m}."
    elif k == "offense":
        headline = _pick([f"The {team} drop {facts['score']['team']} on the {opp}", f"{facts['score']['team']} points: the {team} can't miss",
                          f"Offense on display: {team} {score}"], key, recent)
        lead = f"The {team} scored {facts['score']['team']} points in a {score} win over the {opp}."
        first = f"The {team} put up {facts['score']['team']} points on the {opp}."
    else:
        headline = _pick([f"The {team} hold the {opp} to {facts['score']['opp']}", f"Lockdown: {opp} held to {facts['score']['opp']}",
                          f"Defense wins it: {team} {score}"], key, recent)
        lead = f"The {team} held the {opp} to {facts['score']['opp']} points in a {score} win."
        first = f"The {team} held the {opp} to {facts['score']['opp']} points."
    caption = _fit(first, [_final(facts)], [], limit)
    from sportsroom import voice
    tail = voice.team_closer(k, facts, key)
    if tail and x_length(caption + "\n\n" + tail) <= limit:
        caption += "\n\n" + tail
    return {"headline": headline, "description": lead, "caption": caption, "hashtags": []}


# ---------------------------------------------------------
# AI writers (server-side HTTP; no SDKs needed)
# ---------------------------------------------------------

NEWS_STYLE = """You write NBA news posts for Bluff's X account in its own voice: short, direct, no hype, text only.
You are rewriting ONE reporter's post (source_text) in Bluff's words. Rules:
- Lead with the news itself in one or two plain sentences ("<Player> (<body part>) is out ..."); keep it short.
  Add a second short line of context only if source_text contains it.
- State only what the report states. Don't add context, history, contract figures, reactions or predictions.
- Keep the report's exact certainty: if it says a deal is being finalized, don't call it done; if a player is
  "expected to" return, don't say he will. Never present something as completed unless the report does.
- Don't copy any run of 5 or more words from the report, EXCEPT a direct quote that appears inside quotation marks
  in source_text: you may quote it word for word, in quotation marks, attributed to the person the report names.
  Never create or alter a quote.
- No emoji, no hashtags, no links, no "said"/"told".
- The caption MUST end with this credit line exactly: {credit}"""


def _prompt(facts, recent, limit=CAPTION_MAX):
    avoid = "\n".join(f"- {h}" for h in recent[:12]) or "(none)"
    if facts.get("source_text"):
        credit = _credit(facts)
        slim = {k: v for k, v in facts.items() if k not in ("template_draft", "headline")}
        follow = ""
        if facts.get("follow_up"):
            follow = (f"\n\nThis is a FOLLOW-UP to Bluff's earlier post \"{facts['follow_up']['headline']}\" (earlier_reports holds what "
                      "was already reported). It will appear as a reply under that post: lead with what's new in source_text, "
                      "start the headline with \"Update:\", and don't repeat the earlier news beyond a few words of context.")
        return (f"{NEWS_STYLE.format(credit=credit)}{follow}\n\nFACTS (JSON; source_text is the report):\n{json.dumps(slim, ensure_ascii=False)}\n\n"
                f"Recent Bluff headlines, don't repeat their wording:\n{avoid}\n\n{FORMAT.format(limit=limit)}")
    return (f"{STYLE}\n\nFACTS (JSON, the only things you may state):\n{json.dumps(facts, ensure_ascii=False)}\n\n"
            f"Recent Bluff headlines, don't repeat their wording:\n{avoid}\n\n{FORMAT.format(limit=limit)}")


def _json_from(text):
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise ValueError("no JSON in reply")
    return json.loads(m.group(0))


def anthropic_write(facts, recent=(), timeout=30, limit=CAPTION_MAX):
    key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    model = os.getenv("SPORTSROOM_ANTHROPIC_MODEL", "claude-haiku-5-5").strip()
    r = requests.post("https://api.anthropic.com/v1/messages", timeout=timeout,
                      headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                      json={"model": model, "max_tokens": 1500, "temperature": 0.7,
                            "messages": [{"role": "user", "content": _prompt(facts, recent, limit)}]})
    r.raise_for_status()
    text = "".join(b.get("text", "") for b in r.json().get("content", []) if b.get("type") == "text")
    return _json_from(text), f"anthropic:{model}"


def openai_write(facts, recent=(), timeout=30, limit=CAPTION_MAX):
    key = os.getenv("OPENAI_API_KEY", "").strip()
    model = os.getenv("SPORTSROOM_OPENAI_MODEL", "gpt-4.1-mini").strip()
    r = requests.post("https://api.openai.com/v1/chat/completions", timeout=timeout,
                      headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                      json={"model": model, "temperature": 0.7, "response_format": {"type": "json_object"},
                            "messages": [{"role": "user", "content": _prompt(facts, recent, limit)}]})
    r.raise_for_status()
    return _json_from(r.json()["choices"][0]["message"]["content"]), f"openai:{model}"


def available_writers():
    out = ["template"]
    if os.getenv("ANTHROPIC_API_KEY", "").strip():
        out.append("anthropic")
    if os.getenv("OPENAI_API_KEY", "").strip():
        out.append("openai")
    return out


def chosen_writer(setting):
    have = available_writers()
    if setting in have:
        return setting
    if setting == "auto":
        for name in ("anthropic", "openai"):
            if name in have:
                return name
    return "template"


AI = {"anthropic": anthropic_write, "openai": openai_write}


# ---------------------------------------------------------
# Checking a draft against the facts
# ---------------------------------------------------------

BANNED = [
    (re.compile(r"[\"“”]"), "quotes"),
    (re.compile(r"\b(said|says|told|according to)\b", re.I), "attributed statements"),
    (re.compile(r"\b(injur\w*|sprain\w*|strain\w*|torn|surgery|questionable|day-to-day|ruled out)\b", re.I), "injury talk"),
    (re.compile(r"\b(career|all-time|franchise|history|historic|ever|record-setting|records?)\b", re.I), "record or history claims"),
    (re.compile(r"\b(mvp|all-star|award)\b", re.I), "award claims"),
    (re.compile(r"(https?://|www\.|\b[\w-]+\.(com|net|org|io|co|ly|gg)\b)", re.I), "links"),
]
LINK = BANNED[-1][0]


def allowed_numbers(facts):
    nums = set()

    # Not stats: ids, colors, timestamps, and the review rating (a 46.6 rating must never let "47 points" through).
    skip = {"date", "game_id", "id", "team_id", "color", "alt_color", "event_id", "period", "rating", "rating_parts",
            "occurred_at", "valid_until", "relevant_until", "feed_updated", "start", "art_backfilled", "detected_at", "score_priority"}

    def walk(v):
        if isinstance(v, bool):
            return
        if isinstance(v, (int, float)):
            nums.add(str(int(v)) if float(v).is_integer() else str(v))
            if isinstance(v, float):
                nums.add(str(round(v)))
                nums.add(f"{v:.1f}")
        elif isinstance(v, dict):
            for k, x in v.items():
                if k not in skip:
                    walk(x)
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x)
        elif isinstance(v, str):
            for n in re.findall(r"\d+(?:\.\d+)?", v):
                nums.add(n)
    walk(facts)
    return nums


def _known_names():
    """Every NBA player and team name Bluff knows, so an unrelated name can be caught."""
    try:
        import nba_data
        players = ((nba_data.get(f"league:{nba_data.current_season()}") or {}).get("players") or {}).values()
        teams = nba_data.teams()
        return [p["name"] for p in players if p.get("name")], teams
    except Exception:
        return [], []


STAT_LABELS = re.compile(r"\b3(?:PT|PM|PA|P%?)\b")     # "3PT" is a label, not a number to verify
EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F]")
QUOTED = re.compile(r"[\"“]([^\"“”]{3,})[\"”]")


def verified_quotes(text, facts):
    """Quoted passages in text, and whether each appears word for word in the credited report."""
    src = re.sub(r"\s+", " ", (facts.get("source_text") or "")).lower()
    out = []
    for m in QUOTED.finditer(text):
        q = re.sub(r"\s+", " ", m.group(1)).strip().lower()
        out.append((m.group(1), bool(src) and q in src))
    return out


# Text that means a piece of the story is missing. A post waits for the real value instead.
PLACEHOLDER = re.compile(r"\b(?:TBD|TBA|TBC|N/A|unknown|undefined|null|NaN|lorem ipsum)\b|\?\s*@|@\s*\?|\{[a-z_]+\}|\[[A-Z_ ]+\]", re.I)
DECIMAL_SCORE = re.compile(r"\b\d+\.\d+\s*[-–]\s*\d+(?:\.\d+)?\b|\b\d+\s*[-–]\s*\d+\.\d+\b")


# Editorial posts may end with a short reaction and an emoji (sportsroom/voice.py). Injury reports, status
# updates, availability, lineups, tournament results and reporter news stay strictly informational.
EXPRESSIVE_KINDS = {"statline", "duo", "live_statline", "triple_double", "scoring", "breakout", "efficient", "big_double",
                    "stretch", "records", "streak", "comeback", "blowout", "offense", "defense", "night"}
PERF_STAT_KINDS = {"statline", "duo", "live_statline", "triple_double", "scoring", "breakout", "efficient", "big_double"}
STAT_TOKEN = re.compile(r"\b\d+(?:/\d+)?\s+(?:PTS|REB|AST|STL|BLK|FG|3P|FT)\b")


def thin_statlines(caption):
    """A performance post's stat line must show at least two stats ('18 PTS' alone is never posted)."""
    lines = [l for l in str(caption or "").split("\n") if STAT_TOKEN.search(l)]
    if not lines:                         # written out ("45 points, 12 rebounds"): still two stats at least
        prose = re.findall(r"\b\d+(?:-of-\d+|/\d+)?\s+(?:points|rebounds|assists|steals|blocks|threes|shooting)\b", str(caption or ""), re.I)
        return [] if len(prose) >= 2 else ["a performance post needs at least two stats"]
    return ["a stat line shows only one stat (needs at least two)"] if any(len(STAT_TOKEN.findall(l)) < 2 for l in lines) else []


def incomplete(text):
    """Placeholders (TBD, unknown, template slots, a bare 'None' where a name belongs) and scores with decimals.
    A line that is exactly 'None' is the injury report's 'no one listed' and is fine."""
    problems = []
    hits = {m.group(0).strip() for m in PLACEHOLDER.finditer(text)}
    for line in text.split("\n"):
        if line.strip() != "None" and re.search(r"\bNone\b", line):
            hits.add("None")
    if hits:
        problems.append("contains a placeholder or missing value: " + ", ".join(sorted(hits))[:80])
    if DECIMAL_SCORE.search(text):
        problems.append("a score has decimals (scores are whole numbers)")
    return problems


def check(draft, facts, known=None, limit=CAPTION_MAX):
    """Problems with a draft, or [] if it may be used."""
    problems = []
    if not isinstance(draft, dict):
        return ["not an object"]
    head = str(draft.get("headline") or "").strip()
    desc = str(draft.get("description") or "").strip()
    cap = str(draft.get("caption") or "").strip()
    tags = draft.get("hashtags") or []
    if not head or len(head) > HEADLINE_MAX:
        problems.append(f"headline must be 1-{HEADLINE_MAX} characters")
    if len(desc) > DESCRIPTION_MAX:
        problems.append(f"description over {DESCRIPTION_MAX} characters")
    if not isinstance(tags, list) or len(tags) > 3 or any(not re.fullmatch(r"#[A-Za-z0-9_]{1,30}", str(t)) for t in tags):
        problems.append("hashtags must be 0-3 simple tags")
    full_caption = caption_with_tags(cap, tags)
    if not cap or x_length(full_caption) > limit:
        problems.append(f"caption must be 1-{limit} characters on X (with hashtags)")
    text = " \n ".join([head, desc, cap])
    problems += incomplete(text)
    if str(facts.get("kind")) in PERF_STAT_KINDS:
        problems += thin_statlines(cap)
    if facts.get("kind") == "stretch" and re.search(r"\bvs\.?\s+[A-Z]{2,4}\b", cap):
        problems.append('multi-game rows use "@" before every opponent, never "vs."')
    fact_lower = json.dumps(facts, ensure_ascii=False).lower()
    quotes = verified_quotes(text, facts)
    if any(not ok for _, ok in quotes):
        problems.append("contains a quote that isn't word for word in the credited report")
    unquoted = QUOTED.sub(" ", text) if quotes and all(ok for _, ok in quotes) else text
    for rx, what in BANNED:
        scan = unquoted if what in ("quotes", "injury talk", "record or history claims", "award claims") else text
        hits = rx.findall(scan) if rx.groups == 0 else [m.group(0) for m in rx.finditer(scan)]
        if what in ("injury talk", "record or history claims") and hits and all(h.lower() in fact_lower for h in hits) \
                and (what == "injury talk" or facts.get("source_text")):
            continue                    # the word is in the verified facts / the credited report itself
        if hits:
            problems.append(f"contains {what}")
    if facts.get("source_text"):
        from sportsroom import news
        problems += news.draft_problems(head, desc, cap, facts)
    elif facts.get("source", {}).get("handle") and _credit(facts).lower() not in cap.lower():
        problems.append("caption is missing the source credit")
    allowed = allowed_numbers(facts)
    for n in re.findall(r"\d+(?:\.\d+)?", STAT_LABELS.sub(" ", text)):
        if n not in allowed:
            problems.append(f"number {n} isn't in the facts")
    players, teams = known if known is not None else _known_names()
    fact_text = json.dumps(facts, ensure_ascii=False).lower()
    for name in players:
        if name and name.lower() in text.lower() and name.lower() not in fact_text:
            problems.append(f"mentions {name}, who isn't in the facts")
    for t in teams or []:
        for label in {t.get("name"), t.get("short")}:
            if label and re.search(rf"\b{re.escape(label)}\b", text) and label.lower() not in fact_text:
                problems.append(f"mentions the {label}, who aren't in the facts")
    if EMOJI.search(text) and str(facts.get("kind")) not in EXPRESSIVE_KINDS and facts.get("sub") != "cup_champion":
        problems.append("contains emoji (informational posts stay plain)")
    if len(EMOJI.findall(cap)) > 2:
        problems.append("more than two emoji")
    try:
        from moderation import _profanity
        if _profanity and _profanity.contains_profanity(text):
            problems.append("offensive language")
    except Exception:
        pass
    return sorted(set(problems))


def caption_with_tags(caption, tags):
    caption = (caption or "").strip()
    missing = [t for t in (tags or []) if t.lower() not in caption.lower()]
    return caption + ("\n\n" + " ".join(missing) if missing else "")


def x_length(text):
    """X counts most characters as 1 and emoji/CJK as 2."""
    return sum(2 if ord(ch) > 0x10FF else 1 for ch in text)


TEMPLATE_ONLY = {"matchup_injury_report", "player_status", "player_available", "lineup", "tournament", "standings", "records",
                 # performances: the stats that make the night stand out, in Bluff's statline format
                 "statline", "duo", "live_statline", "triple_double", "scoring", "breakout", "efficient", "big_double",
                 "stretch",                                    # multi-game: one row per game, always "@ OPP"
                 "trade"}                                      # the article's own players and picks, never rewritten


def write(facts, setting="auto", key="", recent=(), known=None, limit=CAPTION_MAX):
    """Write a story. Returns (draft, writer_label, notes). Never returns an unchecked AI draft."""
    name = chosen_writer(setting)
    notes = []
    if facts.get("kind") in TEMPLATE_ONLY:
        name = "template"           # fixed formats (reports, lineups, status lines): exact and instant
    if name in AI:
        for attempt in range(2):
            try:
                draft, label = AI[name](facts, recent, limit=limit)
                draft["hashtags"] = []          # no forced hashtags; an admin can add one by hand
            except Exception as error:   # noqa: BLE001  network, quota, bad JSON
                notes.append(f"{name} failed: {str(error)[:160]}")
                break
            problems = check(draft, facts, known, limit)
            if not problems:
                return _clean(draft), label, notes
            notes.append(f"{name} draft rejected ({attempt + 1}): " + "; ".join(problems[:4]))
    draft = template_write(facts, key, recent, limit)
    problems = check(draft, facts, known, limit)
    if problems:                        # shouldn't happen; surfaced so it's never silent
        notes.append("template check: " + "; ".join(problems))
    return _clean(draft), "template", notes


def _clean(d):
    return {"headline": str(d["headline"]).strip()[:HEADLINE_MAX], "description": str(d.get("description") or "").strip(),
            "caption": str(d.get("caption") or "").strip(), "hashtags": [str(t) for t in d.get("hashtags") or []][:3]}
