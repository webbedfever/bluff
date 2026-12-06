"""Story text: headline, description, X caption and hashtags.

Writers are interchangeable:
  template   free, deterministic, always available
  anthropic  Claude (ANTHROPIC_API_KEY, SPORTSROOM_ANTHROPIC_MODEL, default claude-haiku-5-5)
  openai     OpenAI (OPENAI_API_KEY, SPORTSROOM_OPENAI_MODEL, default gpt-4.1-mini)

An AI writer only ever sees the verified facts, and whatever it returns must pass
check(): every number must come from the facts, every NBA player and team named must
be in the facts, no quotes, no injury talk, no "record"/"career" claims the data
doesn't support, no links (a post with a URL costs X $0.20 instead of $0.015), and
the caption must fit in a post. Anything that fails is rejected and the template
writer is used instead, so a draft is never built on an invented claim.
"""

import hashlib
import json
import os
import re

import requests

CAPTION_MAX = 280
HEADLINE_MAX = 90
DESCRIPTION_MAX = 600

STYLE = """You write for Bluff, an NBA stats and predictions site, in its own sports-media voice:
confident, concise, specific, a little punchy. Lead with the performance. No generic openers
("In a stunning display", "Let's talk about"), no clichés stacked together, at most one emoji
(often none), never more than 2 hashtags. Never invent anything: use ONLY the numbers, names,
teams and facts given. Don't mention injuries, quotes, records, history, careers, awards,
rankings or "first ever" unless the facts explicitly include them. Don't add links."""

FORMAT = """Return ONLY a JSON object with these keys:
"headline": max 80 characters, title case not required, no hashtags;
"description": 1-3 short sentences of context for the website (max 450 characters);
"caption": the X post, max 240 characters, a strong first line, may end with the hashtags;
"hashtags": a list of 0-2 hashtags like "#NBA" (letters/numbers only)."""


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

def template_write(facts, key="", recent=()):
    k = facts.get("kind")
    if k == "night":
        leaders = facts["leaders"]
        top = leaders[0]
        rows = [f"{r['name']} ({r['team']}): {r['pts']} PTS" for r in leaders]
        headline = _pick([f"{top['name']} leads the night with {top['pts']}",
                          f"Tonight's top scorers: {top['name']} sets the pace",
                          f"{top['pts']} from {top['name']} tops a {facts['games']}-game night"], key, recent)
        description = f"The top scorers from {facts['games']} games. " + "; ".join(rows) + "."
        caption = "Tonight's top scorers\n\n" + "\n".join(rows)
        return {"headline": headline, "description": description, "caption": caption, "hashtags": ["#NBA"]}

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
        caption_lines = [headline + ".", "", f"{pts} PTS" + "".join(f" | {ln[x]} {x.upper()}" for x in ("reb", "ast") if ln.get(x))]
        if score:
            caption_lines.append(f"{team} {'def.' if result == 'win' else 'fall to'} {opp}, {score}")
        return {"headline": headline, "description": lead + context, "caption": "\n".join(caption_lines),
                "hashtags": ["#NBA"]}

    team, opp = _short(facts["team"]), _short(facts["opponent"])
    score = _score_text(facts)
    if k == "comeback":
        d = facts["comeback"]["deficit"]
        headline = _pick([f"The {team} erase a {d}-point deficit", f"Down {d}, the {team} come all the way back",
                          f"{d}-point comeback: {team} stun the {opp}"], key, recent)
        lead = f"The {team} came back from {d} points down to beat the {opp}, {score}."
    elif k == "streak":
        n = facts["streak"]
        headline = _pick([f"{n} straight: the {team} keep rolling", f"The {team} win their {n}th in a row",
                          f"Make it {n} in a row for the {team}"], key, recent)
        lead = f"The {team} beat the {opp} {score} for their {n}th straight win."
    elif k == "blowout":
        m = facts["margin"]
        headline = _pick([f"The {team} rout the {opp} by {m}", f"{m}-point statement from the {team}",
                          f"No contest: {team} {score} {opp}"], key, recent)
        lead = f"The {team} beat the {opp} by {m}, {score}."
    elif k == "offense":
        headline = _pick([f"The {team} drop {facts['score']['team']} on the {opp}", f"{facts['score']['team']} points: the {team} can't miss",
                          f"Offense on display: {team} {score}"], key, recent)
        lead = f"The {team} scored {facts['score']['team']} points in a {score} win over the {opp}."
    else:
        headline = _pick([f"The {team} hold the {opp} to {facts['score']['opp']}", f"Lockdown: {opp} held to {facts['score']['opp']}",
                          f"Defense wins it: {team} {score}"], key, recent)
        lead = f"The {team} held the {opp} to {facts['score']['opp']} points in a {score} win."
    return {"headline": headline, "description": lead, "caption": f"{headline}.\n\nFinal: {team} {score} {opp}", "hashtags": ["#NBA"]}


# ---------------------------------------------------------
# AI writers (server-side HTTP; no SDKs needed)
# ---------------------------------------------------------

def _prompt(facts, recent):
    avoid = "\n".join(f"- {h}" for h in recent[:12]) or "(none)"
    return (f"{STYLE}\n\nFACTS (JSON, the only things you may state):\n{json.dumps(facts, ensure_ascii=False)}\n\n"
            f"Recent Bluff headlines, don't repeat their wording:\n{avoid}\n\n{FORMAT}")


def _json_from(text):
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise ValueError("no JSON in reply")
    return json.loads(m.group(0))


def anthropic_write(facts, recent=(), timeout=30):
    key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    model = os.getenv("SPORTSROOM_ANTHROPIC_MODEL", "claude-haiku-5-5").strip()
    r = requests.post("https://api.anthropic.com/v1/messages", timeout=timeout,
                      headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                      json={"model": model, "max_tokens": 600, "temperature": 0.7,
                            "messages": [{"role": "user", "content": _prompt(facts, recent)}]})
    r.raise_for_status()
    text = "".join(b.get("text", "") for b in r.json().get("content", []) if b.get("type") == "text")
    return _json_from(text), f"anthropic:{model}"


def openai_write(facts, recent=(), timeout=30):
    key = os.getenv("OPENAI_API_KEY", "").strip()
    model = os.getenv("SPORTSROOM_OPENAI_MODEL", "gpt-4.1-mini").strip()
    r = requests.post("https://api.openai.com/v1/chat/completions", timeout=timeout,
                      headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                      json={"model": model, "temperature": 0.7, "response_format": {"type": "json_object"},
                            "messages": [{"role": "user", "content": _prompt(facts, recent)}]})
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

    skip = {"date", "game_id", "id", "team_id", "color", "alt_color", "event_id", "period"}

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


def check(draft, facts, known=None):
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
    if not cap or x_length(full_caption) > CAPTION_MAX:
        problems.append(f"caption must be 1-{CAPTION_MAX} characters on X (with hashtags)")
    text = " \n ".join([head, desc, cap])
    for rx, what in BANNED:
        if rx.search(text):
            problems.append(f"contains {what}")
    allowed = allowed_numbers(facts)
    for n in re.findall(r"\d+(?:\.\d+)?", text):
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
    if sum(1 for ch in text if ord(ch) > 0x2600) > 2:
        problems.append("too many emoji")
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


def write(facts, setting="auto", key="", recent=(), known=None):
    """Write a story. Returns (draft, writer_label, notes). Never returns an unchecked AI draft."""
    name = chosen_writer(setting)
    notes = []
    if name in AI:
        for attempt in range(2):
            try:
                draft, label = AI[name](facts, recent)
            except Exception as error:   # noqa: BLE001  network, quota, bad JSON
                notes.append(f"{name} failed: {str(error)[:160]}")
                break
            problems = check(draft, facts, known)
            if not problems:
                draft["hashtags"] = list(draft.get("hashtags") or [])
                return _clean(draft), label, notes
            notes.append(f"{name} draft rejected ({attempt + 1}): " + "; ".join(problems[:4]))
    draft = template_write(facts, key, recent)
    problems = check(draft, facts, known)
    if problems:                        # shouldn't happen; surfaced so it's never silent
        notes.append("template check: " + "; ".join(problems))
    return _clean(draft), "template", notes


def _clean(d):
    return {"headline": str(d["headline"]).strip()[:HEADLINE_MAX], "description": str(d.get("description") or "").strip(),
            "caption": str(d.get("caption") or "").strip(), "hashtags": [str(t) for t in d.get("hashtags") or []][:3]}
