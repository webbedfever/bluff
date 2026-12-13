"""Trades, from the ESPN NBA news Bluff already downloads (nba_data job_news; no new provider, no extra
requests, no X API reads).

Why this exists: before it, Sportsroom only learned about trades two ways, and both missed the
Trey Murphy III / Michael Porter Jr. deal:
  * the reporter feed (news.py, @ShamsCharania through the X API) ships switched off, costs X API
    reads, and even when on, every item waits for an admin;
  * roster_move (detect_more.py) only fires after the trade is official AND both teams' ESPN roster
    pages have changed (checked every 6 hours), and it writes one "joins the roster" story per player:
    it never knows the other side of the deal, the picks, or the reporter.
ESPN's news feed carried the report the day it broke, but nothing in Sportsroom read it.

What counts: one sentence in the article states the deal as done or agreed ("are trading",
"have traded", "have agreed to trade", "are acquiring", "have acquired"), with sourcing ("sources told
ESPN's Shams Charania", "per", "announced", "officially"). Talks, interest, "could", "would", "nearing",
proposals and mock trades are never stories. Assets are taken in the article's own order: players are
matched to Bluff's rosters, draft picks and cash are kept as written.

Publishing: a two-team trade whose every team and player was identified may publish itself
(auto_publish "trades", on by default; Kill Switch and all checks apply). Anything else (a three-team
deal, a player Bluff can't find, no sourcing) goes to the Studio queue with notes.

First run: only takes a snapshot of the articles already there, so turning this on never posts old
news (the Murphy / Porter trade, already posted by hand, can't come back).
"""

import re
from datetime import datetime, timedelta, timezone

from models import utcnow
from sportsroom import config

# Reporters whose X handles are certain. Anyone else is credited by name and outlet, no @.
REPORTERS = {
    "shams charania": "ShamsCharania", "adrian wojnarowski": "wojespn", "brian windhorst": "WindhorstESPN",
    "tim macmahon": "espn_macmahon", "ramona shelburne": "ramonashelburne", "bobby marks": "BobbyMarks42",
    "chris haynes": "ChrisBHaynes", "marc stein": "TheSteinLine", "jake fischer": "JakeLFischer",
    "michael scotto": "MikeAScotto",
}

DONE = r"(?:are|is|have|has)\s+(?:agreed\s+to\s+)?(?:a\s+deal\s+to\s+)?"
TRADE_VERB = re.compile(rf"\b{DONE}(?P<act>trading|traded|trade|sending|sent)\b", re.I)
ACQUIRE_VERB = re.compile(rf"\b{DONE}(?P<act>acquiring|acquired|acquire)\b", re.I)
UNCERTAIN = re.compile(r"\b(could|would|might|may|should|if|interest(?:ed)?|exploring|discuss\w*|talks?|negotiat\w*|nearing|"
                       r"close to|closing in|consider\w*|pursu\w*|propos\w*|mock|hypothetical|rumou?r\w*|potential(?:ly)?|"
                       r"possible|expected to|likely|plan(?:s|ning)? to|want(?:s|ed)? to|hope\w* to|deny|denies|denied|not)\b", re.I)
SOURCED = re.compile(r"\b(sources?|per|according to|announced|officially|official|confirmed|reports?)\b", re.I)
MULTI_TEAM = re.compile(r"\b(three|four|five|3|4|5)-team\b", re.I)
PICK = re.compile(r"\b(picks?|swaps?|cash|considerations|draft rights|rights to|exception|future first|future second|firsts|seconds)\b", re.I)
ATTRIB_CUT = re.compile(r",?\s+(?:sources?\b|according to\b|per\b|league sources\b|a source\b|the teams? announced\b|ESPN\b).*$", re.I)
REPORTER_RX = re.compile(r"(?:ESPN's|The Athletic's|Yahoo Sports'|NBA Insider|told|per|according to|reports?)\s+([A-Z][a-z]+(?:\s+[A-Z][a-z'-]+)+)")


def _clean(text):
    t = str(text or "").replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return " ".join(t.split())


def _sentences(text):
    # Split at ". " that isn't part of "Jr." / "Sr." / initials.
    parts, start = [], 0
    for m in re.finditer(r"\.\s+(?=[A-Z])", text):
        before = text[max(0, m.start() - 3):m.start() + 1]
        if re.search(r"(?:\bJr|\bSr|\b[A-Z]|\bSt|II|III|IV)\.$", before):
            continue
        parts.append(text[start:m.start() + 1])
        start = m.end()
    parts.append(text[start:])
    return [p.strip() for p in parts if p.strip()]


def _team_labels(t):
    labels = {t.get("name"), t.get("short"), t.get("nickname")}
    if t.get("name"):
        labels.add(t["name"].rsplit(" ", 1)[-1])
    if t.get("location") and t["location"] not in ("Los Angeles", "New York"):
        labels.add(t["location"])
    return sorted({x for x in labels if x and len(x) > 2}, key=len, reverse=True)


def find_team(text, directory):
    """The team named at the start/end of a fragment ("the Brooklyn Nets", "Brooklyn", "the Nets")."""
    best = None
    for t in directory.teams:
        for label in _team_labels(t):
            m = re.search(rf"\b{re.escape(label)}\b", text)
            if m and (best is None or m.start() < best[0] or (m.start() == best[0] and len(label) > best[1])):
                best = (m.start(), len(label), t)
    return best[2] if best else None


def _split_assets(text):
    """'A, B, two first-round picks and two second-round picks' -> parts (commas inside () kept)."""
    out, depth, cur = [], 0, ""
    for ch in text:
        depth += ch == "("
        depth -= ch == ")"
        if ch == "," and depth == 0:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    out.append(cur)
    parts = []
    for piece in out:
        parts += re.split(r"\s+and\s+(?![^()]*\))", piece)
    return [re.sub(r"^(?:and|plus|along with)\s+", "", p.strip(), flags=re.I).strip(" .") for p in parts if p.strip(" .")]


def _player_match(name, directory):
    key = re.sub(r"[^a-z0-9 ]", "", name.lower())
    for p in directory.players:
        if re.sub(r"[^a-z0-9 ]", "", p["name"].lower()) == key:
            return p
    return None


def _assets(text, directory):
    assets = []
    for part in _split_assets(text):
        if PICK.search(part):
            assets.append({"type": "pick", "text": part[0].lower() + part[1:] if part[:2] not in ("No",) else part})
            continue
        p = _player_match(part, directory)
        if p:
            assets.append({"type": "player", "id": str(p["id"]), "name": p["name"]})
        elif re.fullmatch(r"(?:[A-Z][\w'.-]+\s?){2,4}", part):
            assets.append({"type": "player", "id": None, "name": part})      # a name Bluff's rosters don't have
        else:
            assets.append({"type": "other", "text": part})
    return assets


def credit(text):
    """(handle or None, reporter name or None, outlet or None)."""
    t = _clean(text)
    for m in REPORTER_RX.finditer(t):
        name = m.group(1)
        key = " ".join(name.lower().split()[:2])
        if key in REPORTERS:
            return REPORTERS[key], " ".join(name.split()[:2]), "ESPN" if "ESPN" in t else None
    for key, handle in REPORTERS.items():
        if key in t.lower():
            return handle, key.title(), "ESPN" if "ESPN" in t else None
    if re.search(r"\bsources? (?:told|tell)\s+ESPN\b", t):
        return None, None, "ESPN"
    return None, None, None


def parse(article, directory):
    """A trade from one ESPN article, or (None, reason)."""
    text = _clean(" ".join(x for x in (article.get("description"), article.get("headline")) if x))
    if not text:
        return None, "empty"
    multi = bool(MULTI_TEAM.search(text))
    for sentence in _sentences(_clean(article.get("description") or "")) + [_clean(article.get("headline") or "")]:
        s = re.sub(r"^(?:Sources?:\s*|BREAKING:\s*)", "", sentence).strip()
        m_trade, m_acq = TRADE_VERB.search(s), ACQUIRE_VERB.search(s)
        m = m_trade or m_acq
        if not m:
            continue
        head = s[:m.start()]
        if UNCERTAIN.search(head[-40:] + " " + s[m.start():m.end()]):
            continue                                      # "could be trading", "are not trading"…
        tail = ATTRIB_CUT.sub("", s[m.end():]).strip(" .")
        team_a = find_team(head, directory)
        if not team_a:
            continue
        if m_trade and not m_acq:
            # "<A> are trading <out> to <B> for <in>"
            mm = re.match(r"(?P<out>.+?)\s+to\s+(?:the\s+)?(?P<rest>.+)$", tail)
            if not mm:
                continue
            rest = mm.group("rest")
            parts = re.split(r"\s+(?:for|in exchange for|in a deal for|in a trade for|in return for)\s+", rest, maxsplit=1)
            team_b = find_team(parts[0], directory)
            out_text, in_text = mm.group("out"), parts[1] if len(parts) > 1 else ""
        else:
            # "<A> are acquiring <in> from <B> for <out>"
            mm = re.match(r"(?P<in>.+?)\s+from\s+(?:the\s+)?(?P<rest>.+)$", tail)
            if not mm:
                continue
            rest = mm.group("rest")
            parts = re.split(r"\s+(?:for|in exchange for|in a deal for|in a trade for|in return for)\s+", rest, maxsplit=1)
            team_b = find_team(parts[0], directory)
            in_text, out_text = mm.group("in"), parts[1] if len(parts) > 1 else ""
        if not team_b or team_b["abbr"] == team_a["abbr"]:
            continue
        sends_a, sends_b = _assets(out_text, directory), _assets(in_text, directory)
        if not sends_a and not sends_b:
            continue
        act = m.group("act").lower()
        stage = "completed" if act in ("traded", "sent", "acquired") else "agreed"
        handle, reporter, outlet = credit(text)
        return {
            "team_a": team_a, "team_b": team_b, "sends_a": sends_a, "sends_b": sends_b, "stage": stage,
            "acquire_wording": bool(m_acq and not m_trade), "multi_team": multi,
            "sourced": bool(SOURCED.search(text)), "handle": handle, "reporter": reporter, "outlet": outlet,
        }, None
    if multi:
        return None, "multi-team trade without a clear sentence"
    return None, "no confirmed trade sentence"


def _iso(dt):
    return dt.replace(microsecond=0).isoformat() + "Z" if dt else None


def _published(article):
    raw = str(article.get("published") or "")
    try:
        d = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return d.astimezone(timezone.utc).replace(tzinfo=None)
    except ValueError:
        return None


def trade_events(db, articles, directory, cfg, now=None, recent_trade_players=()):
    """New trades in the news archive. Keeps a snapshot of article ids it has looked at."""
    T = cfg.get("trades") or {}
    if not T.get("enabled", True):
        return []
    now = now or utcnow()
    state = config.get_setting(db, "trade_state", None)
    ids = [str(a.get("id")) for a in articles or [] if a.get("id")]
    if state is None:                    # first run: everything already in the feed is old news
        config.put_setting(db, "trade_state", {"since": _iso(now), "seen": ids[-800:]})
        db.flush()
        return []
    seen = set(state.get("seen") or [])
    since = datetime.fromisoformat(state["since"].replace("Z", "")) if state.get("since") else now
    max_age = timedelta(hours=T.get("max_age_hours", 24))
    events = []
    for a in articles or []:
        aid = str(a.get("id") or "")
        if not aid or aid in seen:
            continue
        seen.add(aid)
        published = _published(a)
        if published is None or published < since - timedelta(minutes=5) or now - published > max_age:
            continue                     # older than the snapshot, or more than a day old: not news now
        trade, _why = parse(a, directory)
        if trade is None:
            continue
        facts, key, score = facts_for(trade, a, directory, published)
        if set(p["id"] for p in facts["players"] if p.get("id")) & set(recent_trade_players):
            continue                     # the same deal from another article (already a story)
        events.append({"dedupe_key": key, "kind": "trade", "score": score, "game_id": None,
                       "player_id": next((p["id"] for p in facts["players"] if p.get("id")), None),
                       "team_abbr": trade["team_a"]["abbr"], "facts": facts})
    config.put_setting(db, "trade_state", {"since": state.get("since") or _iso(now), "seen": [i for i in ids if i in seen][-800:]})
    db.flush()
    return events


def _team_info(t):
    return {k: t.get(k) for k in ("abbr", "name", "short", "color", "alt_color")} | {"short": t.get("short") or t.get("nickname") or t["name"].rsplit(" ", 1)[-1]}


def facts_for(trade, article, directory, published):
    a, b = _team_info(trade["team_a"]), _team_info(trade["team_b"])
    players = [{"id": x["id"], "name": x["name"], "from": a["abbr"], "to": b["abbr"]} for x in trade["sends_a"] if x["type"] == "player"] + \
              [{"id": x["id"], "name": x["name"], "from": b["abbr"], "to": a["abbr"]} for x in trade["sends_b"] if x["type"] == "player"]
    picks = [x for x in trade["sends_a"] + trade["sends_b"] if x["type"] == "pick"]
    firsts = sum(len(re.findall(r"first", x["text"], re.I)) or 0 for x in picks)
    ppg = {p["id"]: (directory.ppg(p["id"]) or 0) for p in players if p.get("id")}
    notes = []
    unknown = [p["name"] for p in players if not p.get("id")]
    if unknown:
        notes.append({"text": f"Not on Bluff's rosters: {', '.join(unknown)}. Check the names before publishing.", "blocking": True})
    if trade["multi_team"]:
        notes.append({"text": "The article mentions a multi-team trade; only two teams were read. Check every team's part.", "blocking": True})
    if not trade["sourced"]:
        notes.append({"text": "No sourcing in the article (no 'sources', 'per', or announcement). Confirm before publishing.", "blocking": True})
    if not trade["handle"] and not trade["outlet"]:
        notes.append({"text": "No reporter or outlet to credit.", "blocking": True})
    top = max(ppg.values() or [0])
    score = int(80 + min(15, top / 2) + 3 * firsts + 2 * max(0, len(players) - 2))
    key_ids = sorted(p["id"] or p["name"].lower() for p in players) or sorted(x["text"] for x in picks)
    key = "trade:" + "-".join(sorted([a["abbr"], b["abbr"]])) + ":" + ",".join(key_ids)
    src = {"handle": trade["handle"], "reporter": trade["reporter"]} if trade["handle"] else {}
    return {
        "kind": "trade", "final": True, "verified": not notes, "verify_notes": [n["text"] for n in notes],
        "date": _iso(published), "stage": trade["stage"],
        "team_a": a, "team_b": b, "teams": [a, b],
        "sends_a": trade["sends_a"], "sends_b": trade["sends_b"], "players": players,
        "picks": [x["text"] for x in picks], "first_round_picks": firsts,
        "season_ppg": {pid: round(v, 1) for pid, v in ppg.items() if v},
        "source": src, "outlet": trade["outlet"],
        "credit_text": (f"per @{trade['handle']}" if trade["handle"] else f"per {trade['outlet']}" if trade["outlet"] else ""),
        "article": {"id": str(article.get("id")), "url": article.get("url"), "headline": article.get("headline")},
        "_review": notes,
    }, key, score
