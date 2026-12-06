"""News sources: reporters' posts read through a legitimate API, filtered, rewritten in Bluff's
voice with credit, and queued for an admin. Nothing from a news source is ever published
without an admin approving it and pressing Publish.

Pipeline for each new post (X API user timeline today; the source model works for any platform):
  1. classify     news vs promotion / TV / podcast / commentary, and the kind of news
                  (transaction, signing, injury, return, other). Speculation is dropped.
  2. extract      the players and teams Bluff knows, matched against Bluff's own rosters,
                  plus the reported stage (completed / agreed / finalizing / expected / status).
  3. score        relevance (kind, stage, how prominent the player is), filtered by a threshold.
  4. dedupe       the same post never twice (unique per source); the same underlying event
                  (same kind + same player within a window) merges into the existing draft as
                  an extra source, and a newer report that changes the status flags the draft.
  5. draft        AI rewrite (if a key is set) checked for copied wording, extra certainty and
                  untraceable numbers or names, else a conservative template; the caption ends
                  with the credit ("Per @ShamsCharania"). The original post and link stay with the
                  draft for the admin and are never republished.

Classification rules are plain lists below; the thresholds live in the Sportsroom settings.
"""

import json
import re
from datetime import datetime, timedelta

from sqlalchemy import select

from models import NewsItem, NewsSource, Story, StoryEvent, utcnow
from sportsroom import config

# ---------------------------------------------------------
# Rules
# ---------------------------------------------------------

def _rx(words):
    return re.compile(r"\b(?:" + "|".join(words) + r")\b", re.I)


PROMO = _rx([r"tune in", r"watch(?:ing)? (?:live|now|here|tonight)", r"live on", r"(?:join|joined|joining) (?:me|us|@\w+)",
             r"(?:on|for|during) (?:@?\w+ )?(?:sportscenter|nba countdown|nba today|get up|first take|inside the nba|the pat mcafee show|mcafee|the hoop collective|the starters)",
             r"details for", r"more (?:on|at|here)", r"(?:read|watch|listen)(?: more)?:",
             r"podcast", r"episode", r"subscribe", r"my (?:latest|full) (?:story|report|piece|column)", r"full (?:story|details|report) (?:at|on|here)",
             r"(?:story|column|piece) (?:at|for|on) (?:@?espn|the athletic|nytimes)", r"breaking down", r"discuss(?:ed|es|ing)?",
             r"appear(?:ed|s|ing)? on", r"sit-?down", r"interview", r"in studio", r"preview(?:ing)?", r"giveaway", r"promo code",
             r"sponsored", r"presented by", r"thoughts on", r"my take", r"I think", r"in my opinion", r"happy birthday", r"rest in peace", r"congrat\w*"])
SPECULATION = _rx([r"could", r"might", r"may", r"interest(?:ed)?", r"monitor(?:ing)?", r"in talks", r"discussions?", r"explor(?:e|ing)",
                   r"consider(?:ing)?", r"potential(?:ly)?", r"possib(?:le|ly)", r"rumou?r(?:s|ed)?", r"eye(?:ing)?", r"target(?:s|ing)?",
                   r"keeping tabs", r"trade market", r"engag(?:ed|ing)", r"registered interest", r"weigh(?:ing)?", r"open to",
                   r"expected to (?:explore|seek|pursue|test|consider|draw)", r"league sources (?:believe|expect)", r"wouldn't be surprised", r"likely"])
TRANSACTION = _rx([r"trad(?:e|ed|es|ing)", r"acquir(?:e|ed|es|ing)", r"deal (?:sends|sending)", r"in exchange for", r"sign-and-trade"])
SIGNING = _rx([r"agree[sd]? (?:to|on) (?:a|an)", r"sign(?:s|ed|ing)? (?:a|an|with)", r"extension", r"waiv(?:e|ed|es|ing)", r"re-sign\w*",
               r"two-way (?:contract|deal)", r"10-day", r"buyout", r"releas(?:e|ed|ing)", r"contract"])
INJURY = _rx([r"injur\w*", r"sprain\w*", r"strain\w*", r"torn", r"tear", r"fractur\w*", r"surgery", r"MRI", r"ruled out", r"will miss",
              r"out (?:for|indefinitely|tonight)", r"sidelined", r"questionable", r"doubtful", r"day-to-day", r"concussion", r"soreness",
              r"contusion", r"re-?evaluat\w*", r"protocol"])
RETURN = _rx([r"will return", r"is returning", r"set to return", r"plans? to return", r"(?:make|makes|making) (?:his|her) (?:return|season debut)",
              r"cleared to (?:return|play)", r"(?:is|has been) (?:upgraded to )?available", r"has returned", r"will play", r"expected to return",
              r"expected to make (?:his|her) (?:return|season debut)", r"back in (?:the )?lineup"])
STAGES = [  # first match wins
    ("completed", _rx([r"ha(?:ve|s) (?:traded|acquired|completed|finalized|signed|waived|released)", r"has been (?:traded|waived|released|signed)",
                       r"officially", r"announced"])),
    ("finalizing", _rx([r"finaliz\w*", r"nearing", r"closing in", r"progressing", r"working (?:on|toward|to)"])),
    ("agreed", _rx([r"agree[sd]?", r"are trading", r"is being traded", r"are sending", r"deal is done", r"will sign"])),
    ("expected", _rx([r"expected to", r"plans? to", r"set to", r"targeting", r"anticipated"])),
]
# Words that claim more certainty than a softer report: allowed in a draft only if the report uses them.
CERTAIN = [r"traded", r"has been traded", r"completed", r"finalized", r"official(?:ly)?", r"signed", r"has agreed", r"agreed",
           r"will return", r"returned", r"cleared", r"is available", r"will play", r"done deal", r"confirmed"]
COACHING = _rx([r"fir(?:e|es|ed|ing)", r"dismiss(?:ed|es|ing)?", r"part(?:ed|ing|s)? ways", r"(?:head|interim) coach\w*", r"coaching (?:staff|search|change)",
                r"hir(?:e|es|ed|ing)", r"named (?:the )?(?:new )?(?:head coach|coach|president|general manager|gm)", r"general manager",
                r"front office", r"president of basketball operations", r"resign(?:s|ed|ing)?", r"step(?:s|ped|ping)? down",
                r"candidate", r"finalists?", r"interview(?:ed|s|ing)? for"])
BASE = {"transaction": 80, "coaching": 76, "signing": 62, "injury": 66, "return": 64, "other": 45}
URL = re.compile(r"https?://\S+")


def classify(text, extra_block=()):
    """-> (category, stage, reason). category is promo/commentary/speculation for things Bluff skips."""
    t = URL.sub(" ", text or "")
    if len(t.split()) < 5:
        return "commentary", None, "Too short to be a news report."
    for word in extra_block or ():
        if word and word.lower() in t.lower():
            return "promo", None, f"Matches a blocked phrase ({word})."
    hard = TRANSACTION.search(t) or SIGNING.search(t) or INJURY.search(t) or RETURN.search(t) or COACHING.search(t)
    promo = PROMO.search(t)
    if promo and not (hard and re.search(r"\bsources?\b|\bper\b|\bannounced\b", t, re.I)):
        return "promo", None, f"Promotion or commentary (\"{promo.group(0)}\")."
    stage = next((name for name, rx in STAGES if rx.search(t)), None)
    spec = SPECULATION.search(t)
    if spec and stage not in ("completed", "agreed"):
        return "speculation", stage, f"Speculative (\"{spec.group(0)}\"); Bluff doesn't post rumors."
    if RETURN.search(t):
        cat = "return"
    elif TRANSACTION.search(t) and not re.search(r"\btrade (?:deadline|market|talks|request)\b", t, re.I):
        cat = "transaction"
    elif SIGNING.search(t):
        cat = "signing"
    elif INJURY.search(t):
        cat = "injury"
    elif COACHING.search(t) and re.search(r"\b(?:coach\w*|general manager|gm|front office|president)\b", t, re.I):
        cat = "coaching"
    else:
        return "other", stage, "Not a transaction, signing, injury or return."
    if cat in ("injury",):
        stage = stage if stage in ("expected",) else "status"
    return cat, stage, ""


# ---------------------------------------------------------
# Entities (Bluff's own data is the source of truth)
# ---------------------------------------------------------

class Directory:
    """Who Bluff knows. The live one reads the roster caches; tests pass their own."""

    def __init__(self, players, teams, ppg):
        self.players = players     # [{"id","name","team","jersey"}]
        self.teams = teams         # [{"abbr","name","short","location"?, "color", "alt_color"}]
        self.ppg = ppg             # player_id -> points per game (or None)

    def team(self, abbr):
        return next((dict(t) for t in self.teams if t["abbr"] == abbr), {"abbr": abbr, "name": abbr})


def live_directory():
    import nba_data
    players = []
    for team in nba_data.teams():
        for p in (nba_data.get(f"roster:{team['abbr']}") or {}).get("players") or []:
            players.append({"id": p["id"], "name": p["name"], "team": team["abbr"], "jersey": p.get("jersey")})
    teams = [{"abbr": t["abbr"], "name": t["name"], "short": t.get("short") or t.get("nickname"), "location": t.get("location"),
              "nickname": t.get("nickname"), "color": t.get("color"),
              "alt_color": t.get("alt_color")} for t in nba_data.teams()]

    def ppg(pid):
        row = nba_data.league_row(pid) or {}
        return row.get("pts")
    return Directory(players, teams, ppg)


def _team_labels(t):
    labels = {t.get("name"), t.get("short"), t.get("nickname")}
    if t.get("location") and t.get("location") not in ("Los Angeles", "New York"):
        labels.add(t["location"])          # "Portland", "Memphis" (but not an ambiguous "Los Angeles")
    if t.get("name"):
        labels.add(t["name"].rsplit(" ", 1)[-1])   # "Blazers", "Grizzlies"
    return {x for x in labels if x and len(x) > 3}


def extract(text, directory):
    """Players and teams named in the text, in order of appearance, with the destination team for a move."""
    t = URL.sub(" ", text or "")
    found = []
    for p in directory.players:
        m = re.search(rf"\b{re.escape(p['name'])}\b", t, re.I)
        if m:
            found.append((m.start(), p))
    found.sort(key=lambda x: x[0])
    teams = []
    for team in directory.teams:
        hits = [m.start() for label in _team_labels(team) for m in re.finditer(rf"\b{re.escape(label)}\b", t)]
        if hits:
            teams.append((min(hits), team))
    teams.sort(key=lambda x: x[0])
    to_team = None
    for team in directory.teams:
        for label in _team_labels(team):
            if re.search(rf"\b(?:to|join(?:s|ing)?|with) (?:the )?{re.escape(label)}\b", t):
                to_team = team
                break
        if to_team:
            break
    return {"players": [p for _, p in found], "teams": [tm for _, tm in teams], "to_team": to_team}


STATUS_WORDS = [("out", r"ruled out|will miss|out (?:for|indefinitely|tonight)|sidelined|\bout\b"), ("doubtful", r"doubtful"),
                ("questionable", r"questionable"), ("day-to-day", r"day-to-day"), ("probable", r"probable"),
                ("available", r"available|cleared|will play|will return|returning|has returned")]


def status_word(text):
    """The availability a report gives (out / questionable / ... / available); the LAST one stated wins."""
    best, pos = None, -1
    for word, rx in STATUS_WORDS:
        for m in re.finditer(rx, text or "", re.I):
            if m.start() > pos:
                best, pos = word, m.start()
    return best


def relevance(category, stage, player, directory):
    score = BASE.get(category, 40)
    if stage in ("completed", "agreed"):
        score += 10
    elif stage == "finalizing":
        score += 4
    ppg = directory.ppg(player["id"]) if player else None
    if ppg:
        score += int(min(float(ppg), 32) * 0.8)
        if float(ppg) >= 20:
            score += 6
    elif not player and category != "coaching":
        score -= 10
    return int(score)


# ---------------------------------------------------------
# Drafts: conservative template + the checks every draft must pass
# ---------------------------------------------------------

def _short(t):
    return (t or {}).get("short") or (t or {}).get("name") or (t or {}).get("abbr") or ""


def template_draft(facts):
    """A plain, deliberately cautious rewrite from the structured facts only (never the report's sentences)."""
    p = facts.get("player") or {}
    name = p.get("name") or _short(facts.get("team"))
    cat, stage = facts["kind"].removeprefix("news_"), facts.get("stage")
    to, frm = facts.get("to_team"), facts.get("from_team")
    if cat == "transaction":
        if stage in ("completed", "agreed"):
            if frm and to:
                line = f"{name} is headed from the {_short(frm)} to the {_short(to)} in a trade."
            elif to:
                line = f"{name} is headed to the {_short(to)} in a trade."
            else:
                line = f"{name} is on the move in a trade."
            head = f"Trade: {name}" + (f" headed to the {_short(to)}" if to else "")
        else:
            line = f"A trade involving {name} is being finalized" + (f", with the {_short(to)} as the destination" if to else "") + "."
            head = f"Trade news: {name}"
    elif cat == "coaching":
        team = _short(facts.get("team")) or "team"
        src = facts.get("source_text") or ""
        if re.search(r"\bfir(?:e|es|ed|ing)\b|\bdismiss", src, re.I):
            line = f"The {team} have fired their head coach."
            head = f"{team} make a coaching change"
        elif re.search(r"\bhir(?:e|es|ed|ing)\b|\bnamed\b", src, re.I):
            line = f"The {team} have a new hire on the bench or in the front office."
            head = f"{team} make a hire"
        elif re.search(r"\bsearch\b|\bcandidates?\b|\bfinalists?\b|\binterview", src, re.I):
            line = f"The {team} coaching search is taking shape."
            head = f"{team} coaching search"
        else:
            line = f"Coaching and front office news from the {team}."
            head = f"{team} coaching news"
    elif cat == "signing":
        head = f"Contract news: {name}"
        line = f"Contract news for {name}" + (f" and the {_short(facts.get('team'))}" if facts.get("team") else "") + "."
    elif cat == "injury":
        head = f"Injury news: {name}"
        line = f"Injury update on {name}" + (f" of the {_short(facts.get('team'))}" if facts.get("team") else "") + "."
    elif cat == "return":
        head = f"{name} return update"
        line = f"Return update on {name}" + (f" of the {_short(facts.get('team'))}" if facts.get("team") else "") + "."
    else:
        head = f"News: {name}"
        line = f"News on {name}."
    if facts.get("follow_up"):
        head = "Update: " + head
        line = "Update: " + line[0].lower() + line[1:] if not line.startswith("The ") else "Update: " + line
    return {"headline": head[:80], "description": line, "caption": line, "hashtags": []}


def _words(text):
    return re.findall(r"[a-z0-9']+", URL.sub(" ", text or "").lower())


def copied_phrase(draft_text, source_text, n=6):
    """The first run of n+ words the draft shares with the report, or None."""
    src = _words(source_text)
    grams = {" ".join(src[i:i + n]) for i in range(len(src) - n + 1)}
    dw = _words(draft_text)
    for i in range(len(dw) - n + 1):
        g = " ".join(dw[i:i + n])
        if g in grams:
            return g
    return None


def draft_problems(head, desc, cap, facts):
    problems = []
    src = facts.get("source_text") or ""
    body = " ".join([head, desc, cap])
    from sportsroom import writer
    if all(ok for _, ok in writer.verified_quotes(body, facts)):
        body = writer.QUOTED.sub(" ", body)          # a verified, quoted line is attribution, not copying
    copied = copied_phrase(body, src)
    if copied:
        problems.append(f"copies the report's wording (\"{copied}\")")
    for word in CERTAIN:
        m = re.search(rf"\b{word}\b", body, re.I)
        if m and not re.search(rf"\b{word}\b", src, re.I):
            problems.append(f"says \"{m.group(0)}\", which the report doesn't")
    spec = SPECULATION.search(body)
    if spec and not re.search(rf"\b{re.escape(spec.group(0))}\b", src, re.I):
        problems.append(f"adds speculation (\"{spec.group(0)}\")")
    credit = str(facts.get("credit_format") or "Per @{handle}").format(handle=(facts.get("source") or {}).get("handle", ""),
                                                                        reporter=(facts.get("source") or {}).get("reporter", ""))
    if credit.lower() not in cap.lower():
        problems.append(f"caption must credit the reporter (\"{credit}\")")
    return problems


# ---------------------------------------------------------
# Processing one post
# ---------------------------------------------------------

STOP = set("""the a an and or of to in on for with at by from as is are was were be been has have had will would this that these
those after before about into over his her their its he she they them it sources source tell tells told per via says said espn app
breaking update more also than just""".split())


def novelty(new_text, earlier_text):
    """How many meaningful words the new report adds to what was already reported."""
    def words(t):
        return {w for w in _words(t) if len(w) > 3 and w not in STOP}
    return len(words(new_text) - words(earlier_text))


def _parse_time(value):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(tzinfo=None)
    except (TypeError, ValueError):
        return None


def process(db, source, post, directory, cfg, now=None):
    """One post -> a NewsItem (and an event for the drafter when it's worth a story). Idempotent."""
    N = cfg["news"]
    now = now or utcnow()
    if db.scalar(select(NewsItem.id).where(NewsItem.source_id == source.id, NewsItem.external_id == post["id"])):
        return None                                                       # this exact post: already handled
    item = NewsItem(source_id=source.id, external_id=post["id"], url=post["url"], reporter=source.name, handle=source.handle,
                    text=post["text"], published_at=_parse_time(post.get("created_at")), detected_at=now)
    db.add(item)
    category, stage, reason = classify(post["text"], N.get("block_words"))
    item.category, item.stage = category, stage
    if post.get("quote") and category in ("other", "commentary"):
        category, reason = "commentary", "Quote post with no news of its own."
    if category in ("promo", "commentary", "speculation", "other"):
        item.status, item.reason = "filtered", reason
        db.flush()
        return item
    ents = extract(post["text"], directory)
    player = ents["players"][0] if ents["players"] else None
    team = directory.team(player["team"]) if player else (ents["teams"][0] if ents["teams"] else None)
    if not player and not team:
        item.status, item.reason = "skipped", "No NBA player or team Bluff knows is named."
        db.flush()
        return item
    ppg = directory.ppg(player["id"]) if player else None
    if category == "injury" and player and (ppg or 0) < N["min_ppg_for_injury"]:
        item.status, item.reason = "skipped", f"Routine injury note for a reserve ({ppg or 0} PPG)."
        db.flush()
        return item
    item.relevance = relevance(category, stage, player, directory)
    to_team = ents["to_team"] if category == "transaction" else None
    from_team = None
    if to_team:
        # The roster may already show the move: then "from" is the other team the report names.
        mine = directory.team(player["team"]) if player else None
        from_team = mine if mine and mine["abbr"] != to_team["abbr"] else next((t for t in ents["teams"] if t["abbr"] != to_team["abbr"]), None)
    subject = player["id"] if player else team["abbr"]
    item.event_key = f"{category}:{subject}"
    src = {"platform": source.platform, "reporter": source.name, "handle": source.handle, "url": post["url"],
           "published_at": post.get("created_at"), "detected_at": now.isoformat() + "Z", "post_id": post["id"]}
    facts = {"kind": f"news_{category}", "stage": stage, "final": True, "date": post.get("created_at") or now.isoformat() + "Z",
             "source": src, "source_text": URL.sub("", post["text"]).strip(), "credit_format": N["credit"],
             "player": {"id": player["id"], "name": player["name"], "jersey": player.get("jersey"), "team": player["team"]} if player else None,
             "team": team, "from_team": from_team, "to_team": to_team, "status_word": status_word(post["text"]) if category in ("injury", "return") else None,
             "also_named": [p["name"] for p in ents["players"][1:4]],
             "season_avg": {"pts": round(float(ppg), 1)} if ppg else None}
    facts = {k: v for k, v in facts.items() if v is not None}
    facts["template_draft"] = template_draft(facts)
    facts["headline"] = facts["template_draft"]["headline"]
    item.facts_json = json.dumps(facts)
    if item.relevance < N["min_relevance"]:
        item.status, item.reason = "skipped", f"Relevance {item.relevance} is under the bar ({N['min_relevance']})."
        db.flush()
        return item
    # Same underlying event? Merge into the existing story instead of a second draft.
    window = now - timedelta(hours=N["merge_hours"])
    follow_window = now - timedelta(days=N["follow_up_days"])
    earlier = db.scalars(select(NewsItem).where(NewsItem.event_key == item.event_key, NewsItem.story_id.is_not(None),
                                                NewsItem.detected_at >= follow_window, NewsItem.id != item.id).order_by(NewsItem.id.desc())).first()
    story = db.get(Story, earlier.story_id) if earlier else None
    if story is None:
        # Same event earlier in this batch, not drafted yet: fold this report into that pending event.
        waiting = db.scalars(select(NewsItem).where(NewsItem.event_key == item.event_key, NewsItem.status == "queued",
                                                    NewsItem.detected_at >= window, NewsItem.id != item.id).order_by(NewsItem.id)).first()
        ev = db.scalar(select(StoryEvent).where(StoryEvent.dedupe_key == f"news:{source.platform}:{waiting.external_id}",
                                                StoryEvent.status == "new")) if waiting else None
        if ev is not None:
            pending = json.loads(ev.facts_json)
            changed = category != "coaching" and (pending.get("stage"), pending.get("status_word")) != (stage, facts.get("status_word"))
            pending["source_text"] += ("\n\n[Later report] " if changed else "\n\n[Also reported] ") + facts["source_text"]
            pending.setdefault("extra_sources", []).append({k: src[k] for k in ("reporter", "handle", "url", "published_at", "detected_at")})
            if changed:
                pending["stage"], pending["status_word"] = stage, facts.get("status_word")
                pending.setdefault("_review", []).append({"text": "Two reports in a row gave different statuses; the draft follows the later one. "
                                                                  "Check both before approving.", "blocking": True})
            ev.facts_json = json.dumps(pending)
            item.status, item.reason = "merged", f"Same event as the post at {waiting.url}."
            db.flush()
            return item
    if story is None and player and category == "transaction":
        story = _roster_move_story(db, player["id"], window)
    if story is not None and story.status not in ("published", "rejected"):
        merge_into(db, story, item, facts, earlier)
        db.flush()
        return item
    if story is not None and story.status == "published":
        told = json.loads(story.facts_json or "{}").get("source_text") or story.description or ""
        if novelty(post["text"], told + " " + story.caption) < N["follow_up_min_new_words"]:
            item.status, item.reason, item.story_id = "merged", f"Nothing new beyond published story #{story.id}.", story.id
            db.flush()
            return item
        facts["follow_up"] = {"story_id": story.id, "headline": story.headline, "x_post_id": story.x_post_id, "x_url": story.x_url}
        facts["earlier_reports"] = told
        facts["template_draft"] = template_draft(facts)
        facts["headline"] = facts["template_draft"]["headline"]
    # A new event for the drafter (unique key per post, so it's drafted once).
    ev = StoryEvent(dedupe_key=f"news:{source.platform}:{post['id']}", kind=facts["kind"], score=item.relevance, game_id=None,
                    player_id=player["id"] if player else None, team_abbr=(team or {}).get("abbr"), facts_json=json.dumps(facts),
                    status="new")

    db.add(ev)
    item.status, item.reason = "queued", None
    db.flush()
    return item


def _roster_move_story(db, player_id, window):
    for s in db.scalars(select(Story).where(Story.kind.in_(("roster_move", "news_transaction")), Story.created_at >= window)
                        .order_by(Story.id.desc())).all():
        if any(p.get("id") == player_id for p in json.loads(s.refs_json or "{}").get("players", [])):
            return s
    return None


def merge_into(db, story, item, facts, earlier):
    """A second report of the same event: keep one story, add the source, flag what changed."""
    sources = json.loads(story.sources_json or "[]")
    sources.append({k: facts["source"][k] for k in ("reporter", "handle", "url", "published_at", "detected_at")})
    story.sources_json = json.dumps(sources)
    review = json.loads(story.review_json or "[]")
    old = json.loads(story.facts_json or "{}")
    if story.kind == "roster_move":
        review.append({"text": f"{facts['source']['reporter']} reported this move. Check the story against the report and "
                               "re-write it if it should say more (or credit the report).", "blocking": False})
        old.setdefault("reports", []).append({"text": facts["source_text"], "stage": facts.get("stage"), "url": facts["source"]["url"]})
    else:
        if story.kind == "news_coaching":
            before = after = None          # details accumulate (interim coach, candidates); nothing to contradict
        else:
            before, after = (old.get("stage"), old.get("status_word")), (facts.get("stage"), facts.get("status_word"))
        if before != after:
            old["status_word"] = facts.get("status_word")
            before, after = " / ".join(x for x in before if x), " / ".join(x for x in after if x)
            review.append({"text": f"A newer report changes the status ({before or 'unknown'} → {after or 'unknown'}). "
                                   "Rewrite the story from the latest report before approving.", "blocking": True})
            old["stage"] = facts.get("stage")
            old["source_text"] = old.get("source_text", "") + "\n\n[Later report] " + facts["source_text"]
        else:
            review.append({"text": f"More reporting at {facts['source']['url']}: consider adding it to the story.", "blocking": False})
            old["source_text"] = old.get("source_text", "") + "\n\n[Also reported] " + facts["source_text"]
    story.facts_json = json.dumps(old)
    story.review_json = json.dumps(review)
    if story.status in ("approved", "failed"):
        story.status, story.approved_at, story.approved_by = "draft", None, None
    story.updated_at = utcnow()
    item.status, item.story_id = "merged", story.id
    item.reason = f"Same event as story #{story.id}."


# ---------------------------------------------------------
# Polling
# ---------------------------------------------------------

def ensure_default_sources(db):
    """Shams Charania is set up (switched off) so an admin only has to turn him on."""
    if not db.scalar(select(NewsSource.id).where(NewsSource.platform == "x", NewsSource.handle == "ShamsCharania")):
        db.add(NewsSource(platform="x", handle="ShamsCharania", name="Shams Charania", enabled=False))
        db.flush()


def poll(db, cfg=None, fetch=None, directory=None, now=None):
    """Background job: read new posts from each enabled, due source. Returns {"read", "queued", "filtered", "errors"}."""
    from sportsroom import xclient
    cfg = cfg or config.load(db)
    N = cfg["news"]
    out = {"read": 0, "queued": 0, "filtered": 0, "errors": []}
    if not N["enabled"]:
        return out
    now = now or utcnow()
    fetch = fetch or xclient.recent_posts
    month = now.strftime("%Y-%m")
    for source in db.scalars(select(NewsSource).where(NewsSource.enabled.is_(True))).all():
        if source.last_polled_at and source.last_polled_at > now - timedelta(minutes=max(2, source.poll_minutes)):
            continue
        if source.reads_month != month:
            source.reads_month, source.reads_this_month = month, 0
        if source.reads_this_month >= N["monthly_read_cap"]:
            source.last_error = f"Paused: {source.reads_this_month} posts read this month (cap {N['monthly_read_cap']})."
            continue
        source.last_polled_at = now
        try:
            posts = fetch(db, source.handle, source.since_id, 5 if not source.since_id else 25)
        except Exception as error:   # noqa: BLE001  shown in the Studio; tried again next round
            source.last_error = str(error)[:300]
            out["errors"].append(f"@{source.handle}: {error}")
            continue
        source.last_error = None
        source.reads_this_month += len(posts)
        out["read"] += len(posts)
        first = source.since_id is None
        if posts:
            source.since_id = max(posts, key=lambda p: int(p["id"]))["id"]
        if first:
            for p in posts:              # what was posted before Bluff followed: recorded, never drafted
                db.add(NewsItem(source_id=source.id, external_id=p["id"], url=p["url"], reporter=source.name, handle=source.handle,
                                text=p["text"], published_at=_parse_time(p.get("created_at")), status="skipped",
                                reason="Posted before Bluff started following this source."))
            continue
        directory = directory or live_directory()
        for p in posts:
            item = process(db, source, p, directory, cfg, now)
            if item is not None:
                out["queued" if item.status == "queued" else "filtered"] += 1
    db.flush()
    return out


def item_payload(item):
    return {"id": item.id, "url": item.url, "reporter": item.reporter, "handle": item.handle, "text": item.text,
            "published_at": item.published_at.isoformat() + "Z" if item.published_at else None,
            "detected_at": item.detected_at.isoformat() + "Z", "category": item.category, "stage": item.stage,
            "relevance": item.relevance, "status": item.status, "reason": item.reason, "story_id": item.story_id}


def source_payload(s):
    return {"id": s.id, "platform": s.platform, "handle": s.handle, "name": s.name, "enabled": s.enabled,
            "poll_minutes": s.poll_minutes, "last_polled_at": s.last_polled_at.isoformat() + "Z" if s.last_polled_at else None,
            "last_error": s.last_error, "reads_this_month": s.reads_this_month if s.reads_month == utcnow().strftime("%Y-%m") else 0}
