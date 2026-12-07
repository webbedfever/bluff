"""The Sportsroom workflow: event -> draft (text only) -> edits -> approval -> X -> Top Stories.

Statuses: draft · approved · publishing · published · failed · rejected. Archived is a flag on
published stories (archived_at) so their record and X link survive. Only `published`,
un-archived stories are ever shown publicly.
"""

import json
from types import SimpleNamespace
import re
import secrets
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select, update

from models import Story, StoryEvent, StoryPublish, StoryRevision, utcnow
from sportsroom import art, config, detect, writer, xclient

EDITABLE = ("headline", "description", "caption", "hashtags")
PUBLIC = "published"
STUCK_PUBLISHING = timedelta(minutes=5)


class StudioError(Exception):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


def date_label(iso):
    """'Dec 2' in US Eastern time (how the NBA dates games)."""
    try:
        d = datetime.fromisoformat(str(iso).replace("Z", "+00:00")).astimezone(ZoneInfo("America/New_York"))
    except (TypeError, ValueError):
        return ""
    return f"{d.strftime('%b')} {d.day}"


def _slug(text, story_id):
    base = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60].strip("-") or "story"
    return f"{base}-{story_id}"


def _refs(facts):
    players, teams = [], []
    if facts.get("player"):
        p = facts["player"]
        players.append({"id": p["id"], "name": p["name"], "team": p.get("team")})
    for r in facts.get("leaders") or []:
        players.append({"id": r["id"], "name": r["name"], "team": r["team"]})
    for x in facts.get("players") or []:            # two-player stories
        p = x.get("player") or {}
        if p.get("id"):
            players.append({"id": p["id"], "name": p["name"], "team": p.get("team")})
    for key in ("team", "opponent", "from_team", "to_team"):
        if facts.get(key) and facts[key].get("abbr") and facts[key]["abbr"] not in teams:
            teams.append(facts[key]["abbr"])
    for r in facts.get("leaders") or []:
        if r["team"] not in teams:
            teams.append(r["team"])
    return {"players": players, "teams": teams, "game_id": facts.get("game_id")}


def log(db, story_id, action, user_id=None, field=None, before=None, after=None):
    db.add(StoryRevision(story_id=story_id, user_id=user_id, action=action, field=field,
                         before=None if before is None else str(before), after=None if after is None else str(after)))


def recent_headlines(db, limit=12):
    return list(db.scalars(select(Story.headline).order_by(Story.id.desc()).limit(limit)).all())


# ---------------------------------------------------------
# Creating and regenerating
# ---------------------------------------------------------

def _apply_text(story, draft):
    story.headline = draft["headline"]
    story.description = draft["description"]
    story.caption = draft["caption"]
    story.hashtags = " ".join(draft.get("hashtags") or [])


# ---------------------------------------------------------
# Categories and automatic publishing
# ---------------------------------------------------------

AUTO = SimpleNamespace(id="auto")
PAUSED = "automatic posting is paused (Kill Switch)"          # who approved/published when nobody had to press a button

# Category -> (label, story kinds). The Settings page lists these; "news" is never automatic.
CATEGORIES = {
    "injury_reports": ("Team vs. team injury reports", ("matchup_injury_report",)),
    "player_status": ("Player status updates", ("player_status",)),
    "lineups": ("Lineup alerts", ("lineup",)),
    "tournament": ("Tournament updates (NBA Cup, Play-In, playoffs)", ("tournament",)),
    "standings": ("Notable standings updates", ("standings",)),
    "records": ("Notable and surprising records", ("records",)),
    "performances": ("Player performances", ("statline", "duo", "live_statline", "triple_double", "scoring", "breakout", "efficient", "big_double")),
    "multi_game": ("Multi-game recaps", ("stretch",)),
    "team_results": ("Team results and nightly leaders", ("comeback", "streak", "blowout", "offense", "defense", "night")),
    "availability": ("Injuries with a game line, returns, roster moves", ("injury", "return", "roster_move")),
}
TIMELY = {"matchup_injury_report", "player_status", "lineup", "tournament"}   # own daily cap; stale quickly


def category_of(kind):
    if str(kind).startswith("news_"):
        return "news"
    return next((c for c, (_, kinds) in CATEGORIES.items() if kind in kinds), None)


def auto_blockers(db, story, cfg):
    """Why this story must wait for an admin ([] = it may publish itself). Accuracy over speed: anything
    unverified, flagged, failing a check, too long, late or unconnected goes to the normal queue."""
    cat = category_of(story.kind)
    if cat is None or cat == "news" or story.kind == "manual":
        return ["this kind of story always needs an admin"]
    if not (cfg.get("auto_publish") or {}).get(cat):
        return ["automatic publishing is off for this category"]
    if cfg.get("auto_publish_paused"):                 # Kill Switch: overrides every category; choices are kept
        return [PAUSED]
    reasons = []
    facts = json.loads(story.facts_json or "{}")
    if facts.get("verified") is False or (facts.get("verified") is None and not facts.get("final")):
        reasons += facts.get("verify_notes") or ["the data couldn't be verified"]
    until = facts.get("valid_until")
    if until and utcnow() >= datetime.fromisoformat(until.replace("Z", "")):
        reasons.append("it's no longer timely (the game has started)")
    if json.loads(story.review_json or "[]"):
        reasons.append("it has review notes")
    reasons += quality_problems(story, db)
    if story.writer != "template" and not str(story.writer).startswith(("anthropic", "openai")):
        reasons.append("unknown writer")
    if story.caption.strip() and db.scalar(select(Story.id).where(Story.id != story.id, Story.caption == story.caption,
                                                                   Story.status.in_((PUBLIC, "publishing", "expired")))):
        reasons.append("the same post has already been published")
    if not xclient.mode(db):
        reasons.append("X isn't connected")
    return reasons


def auto_publish(db, story, cfg):
    """Publish a fresh draft without an admin when its category allows it and every check passes.
    Returns True if it went out. Never raises: a story that can't go out stays a draft with a note."""
    reasons = auto_blockers(db, story, cfg)
    if reasons:
        if reasons not in (["automatic publishing is off for this category"], ["this kind of story always needs an admin"]):
            flags = json.loads(story.review_json or "[]")
            flags.append({"text": "Not published automatically: " + "; ".join(reasons)[:400], "blocking": False, "auto": True})
            story.review_json = json.dumps(flags)
            db.commit()
        return False
    now = utcnow()
    claimed = db.execute(update(Story).where(Story.id == story.id, Story.status == "draft")
                         .values(status="approved", approved_by=AUTO.id, approved_at=now, updated_at=now)).rowcount
    if claimed != 1:
        return False
    log(db, story.id, "approve", AUTO.id, None, None, "automatic")
    db.commit()
    try:
        publish(db, story.id, AUTO)
        return True
    except StudioError as error:
        db.rollback()
        log(db, story.id, "auto_publish_failed", AUTO.id, None, None, str(error)[:300])
        db.commit()
        return False


def create_from_event(db, event, cfg=None):
    """One event -> one draft story. Idempotent: an event that already has a story is left alone."""
    cfg = cfg or config.load(db)
    claimed = db.execute(update(StoryEvent).where(StoryEvent.id == event.id, StoryEvent.status == "new")
                         .values(status="drafting")).rowcount
    if claimed != 1:
        return None
    facts = json.loads(event.facts_json)
    if not facts.get("date_label"):
        facts["date_label"] = date_label(facts.get("date"))    # never over a game-day date detection set (Cup posters)
    draft, label, notes = writer.write(facts, cfg.get("writer", "auto"), event.dedupe_key, recent_headlines(db),
                                       limit=writer.caption_limit(cfg))
    story = Story(slug=f"tmp-{secrets.token_hex(6)}", kind=event.kind, status="draft", data_state="final" if facts.get("final") else "live",
                  facts_json=json.dumps(facts), refs_json=json.dumps(_refs(facts)), event_id=event.id, writer=label)
    review = facts.pop("_review", []) if "_review" in facts else []
    if facts.get("source"):
        src = facts["source"]
        story.sources_json = json.dumps([{k: src.get(k) for k in ("reporter", "handle", "url", "published_at", "detected_at")}]
                                        + list(facts.get("extra_sources") or []))
        review.append({"text": "Built from a reporter's post: compare every sentence with the original (shown below) before approving.",
                       "blocking": False})
        if facts.get("follow_up"):
            fu = facts["follow_up"]
            story.follow_up_of = fu["story_id"]
            story.x_thread_mode = cfg["news"].get("follow_up_mode") or "reply"
            review.append({"text": f"Follow-up to published story #{fu['story_id']} (\"{fu['headline']}\"). "
                                   + ("It will post as a reply under Bluff's earlier X post." if fu.get("x_post_id")
                                      else "The earlier story isn't on X, so this posts on its own."), "blocking": False})
        if label == "template":
            review.append({"text": "Written by the cautious template (no AI key or the AI draft failed its checks): "
                                   "consider rewriting it in fuller sentences.", "blocking": False})
    story.review_json = json.dumps(review)
    story.facts_json = json.dumps(facts)
    _apply_text(story, draft)
    db.add(story)
    db.flush()
    story.slug = _slug(story.headline, story.id)
    event.status, event.story_id = "drafted", story.id
    if facts.get("source", {}).get("post_id"):
        from models import NewsItem
        item = db.scalar(select(NewsItem).where(NewsItem.external_id == facts["source"]["post_id"], NewsItem.status == "queued"))
        if item is not None:
            item.status, item.story_id = "drafted", story.id
    log(db, story.id, "create", None, "notes", None, "; ".join(notes) or None)
    return story


def create_manual(db, user, headline, description, caption, hashtags, kind="manual"):
    story = Story(slug=f"tmp-{secrets.token_hex(6)}", kind=kind, status="draft", data_state="final", headline=headline.strip(),
                  description=description.strip(), caption=caption.strip(), hashtags=hashtags.strip(), facts_json=json.dumps({"kind": "manual"}),
                  refs_json=json.dumps({"players": [], "teams": []}), writer="manual", created_by=user.id)
    db.add(story)
    db.flush()
    story.slug = _slug(story.headline, story.id)
    log(db, story.id, "create", user.id)
    return story


def run_detection(db, limit=None):
    """Background job: find events, expire stale ones, draft the best new ones within the daily cap."""
    cfg = config.load(db)
    if not cfg.get("enabled"):
        return {"recorded": 0, "drafted": 0}
    recorded = detect.scan_live(db, cfg)
    try:
        from sportsroom import news
        news.ensure_default_sources(db)
        news.poll(db, cfg)
    except Exception as error:   # noqa: BLE001  never let a news source stop game stories
        print(f"Sportsroom news error: {error}")
    detect.expire_stale(db, cfg)
    expire_stories(db)
    retire_stale(db)
    db.commit()
    retry_auto_failures(db, cfg)
    try:
        if backfill_art(db):
            db.commit()
    except Exception as error:   # noqa: BLE001  graphics never block detection
        db.rollback()
        print(f"Sportsroom graphics backfill error: {error}")
    return {"recorded": len(recorded), "drafted": draft_pending(db, cfg, limit)}


def draft_pending(db, cfg=None, limit=None):
    """Draft every new event that cleared detection. There is no daily quota: what qualifies as news is
    decided by detection, the priority bar and the checks, not by how many stories came before it today.
    A fresh draft whose category is set to auto-publish goes out right away if it passes every check
    (and the Kill Switch is off). `limit` only bounds a single run (tests, the Studio's Scan button)."""
    cfg = cfg or config.load(db)
    drafted = 0
    pending = db.scalars(select(StoryEvent).where(StoryEvent.status == "new").order_by(StoryEvent.score.desc(), StoryEvent.id)).all()
    # A game's team vs. team injury report always goes before that game's player status updates.
    pending.sort(key=lambda e: {"matchup_injury_report": 0, "player_status": 2}.get(e.kind, 1))
    for event in pending:
        if limit is not None and drafted >= limit:
            break
        facts = json.loads(event.facts_json or "{}")
        until = facts.get("valid_until")
        if until and utcnow() >= datetime.fromisoformat(until.replace("Z", "")):
            db.execute(update(StoryEvent).where(StoryEvent.id == event.id, StoryEvent.status == "new")
                       .values(status="skipped", reason="Expired: no longer timely when its turn came."))
            db.commit()
            continue                    # a late post is worse than none
        if event.kind == "player_status" and waiting_for_report(db, facts.get("game_id"), cfg):
            continue                    # the game's injury report goes first (for a short while at most)
        try:
            story = create_from_event(db, event, cfg)
            if story:
                drafted += 1
            db.commit()
            if story:
                auto_publish(db, story, cfg)
        except Exception as error:   # noqa: BLE001  one bad event never blocks the rest
            db.rollback()
            print(f"Sportsroom: drafting event {event.id} ({event.kind}) failed: {error}")
            # "Draft failed" is a passing reason: the next scan can try this event again (detect.revive).
            db.execute(update(StoryEvent).where(StoryEvent.id == event.id).values(status="skipped", reason=f"Draft failed: {str(error)[:150]}"))
            db.commit()
    return drafted


# ---------------------------------------------------------
# Graphics backfill for stories published before graphics existed
# ---------------------------------------------------------

def _live_lookup(game_id):
    """(home, away, start) from Bluff's own game data (live cache or archive), or None."""
    import nba_data
    compact = nba_data.game_data_for(game_id)
    head = (compact or {}).get("header") or {}
    h, a = head.get("home") or {}, head.get("away") or {}
    if not (h.get("abbr") and a.get("abbr")):
        return None
    return {"home": {"abbr": h["abbr"], "score": detect.score(h.get("score"))},
            "away": {"abbr": a["abbr"], "score": detect.score(a.get("score"))}, "start": head.get("date")}


def _live_games():
    import nba_data
    return nba_data._providers["games"]() or []


def _fill_tournament(facts, team_info, lookup, games):
    """Older tournament facts -> the fields the graphic needs, only from matching game data. None if unsure."""
    from sportsroom import detect_live
    event = facts.get("event") or "nba_cup"
    if facts.get("sub") in ("cup_result", "play_in", "playoff_game") and facts.get("game_id"):
        g = lookup(facts["game_id"])
        if not g:
            return None
        sc = facts.get("score") or {}
        win, lose = (facts.get("winner") or {}).get("abbr"), (facts.get("loser") or {}).get("abbr")
        sides = {g["home"]["abbr"]: g["home"]["score"], g["away"]["abbr"]: g["away"]["score"]}
        if {win, lose} != set(sides) or sides.get(win) != detect.score(sc.get("winner")) or sides.get(lose) != detect.score(sc.get("loser")):
            return None                                  # the story and the game data disagree: leave it alone
        stage, stage_label = detect_live._stage(event, facts.get("label") or "")
        start = detect_live._utc(g.get("start"))
        if not stage_label or start is None:
            return None
        return {"away": {**team_info(g["away"]["abbr"]), "score": g["away"]["score"]},
                "home": {**team_info(g["home"]["abbr"]), "score": g["home"]["score"]},
                "stage": stage, "stage_label": stage_label, "competition": detect_live.COMPETITION.get(event),
                "date_label": detect_live._date_label(start)}
    if facts.get("sub") == "cup_set" and facts.get("matchups"):
        found = []
        for m in facts["matchups"]:
            a, h = (m.get("away") or {}).get("abbr"), (m.get("home") or {}).get("abbr")
            hit = [x for x in games if x.get("visitor_abbreviation") == a and x.get("home_abbreviation") == h
                   and (x.get("special") or {}).get("kind") == "nba_cup"]
            if len(hit) != 1:
                return None
            found.append(hit[0])
        starts = [detect_live._utc(x.get("scheduled_start")) for x in found]
        if None in starts or len({detect_live._et(st).date() for st in starts}) != 1 or not 1 <= len(found) <= 2:
            return None                                  # one graphic = one day's one or two games
        stage_label = detect_live.CUP_STAGE_LABEL.get(facts.get("stage") or "")
        if not stage_label:
            return None
        return {"event": "nba_cup", "stage_label": stage_label, "competition": "NBA Cup", "date_label": detect_live._date_label(starts[0]),
                "games": [{"game_id": str(x["id"]), "away": team_info(x["visitor_abbreviation"]), "home": team_info(x["home_abbreviation"]),
                           "start": detect_live._iso(st), "time": detect_live._time_et(st)} for x, st in zip(found, starts)]}
    return None


def backfill_art(db, lookup=None, games=None, team_info=None):
    """Give stories published before graphics existed the same graphic a new story would get.
    Only stories with no graphic are touched; only missing facts are added (headline, text, dates, pin,
    X post: unchanged); nothing is added that Bluff's game data doesn't confirm; nothing is republished.
    Running it again changes nothing (a story with a graphic is skipped). Returns the ids it updated."""
    from sportsroom import art
    lookup = lookup or _live_lookup
    team_info = team_info or detect.live_context().team_info
    games = _live_games() if games is None else games
    done = []
    for story in db.scalars(select(Story).where(Story.status.in_((PUBLIC, "expired")))).all():
        facts = json.loads(story.facts_json or "{}")
        if art.for_story(story.kind, facts) is not None:
            continue                                     # already has its graphic: never redrawn
        try:
            extra = _fill_tournament(facts, team_info, lookup, games) if story.kind == "tournament" else None
        except Exception:   # noqa: BLE001  missing data: leave the story as it is
            extra = None
        if not extra:
            continue
        merged = {**facts, **{k: v for k, v in extra.items() if k not in facts or facts.get(k) in (None, "", [], {})}}
        if art.for_story(story.kind, merged) is None:
            continue
        merged["art_backfilled"] = utcnow().isoformat() + "Z"
        story.facts_json = json.dumps(merged)            # updated_at untouched: the story itself didn't change
        log(db, story.id, "art_backfill", AUTO.id, None, None, None)
        done.append(story.id)
    return done


# ---------------------------------------------------------
# Order and freshness
# ---------------------------------------------------------

def waiting_for_report(db, game_id, cfg, now=None):
    """A status update waits while its game's injury report has been drafted but hasn't gone out, been
    rejected or failed, for at most report_hold_minutes. No report at all (nobody listed, or the data
    couldn't be verified) never holds anything back, so a real change is never stuck behind a report."""
    if not game_id:
        return False
    now = now or utcnow()
    hold = timedelta(minutes=cfg["player_status"]["report_hold_minutes"])
    row = db.scalar(select(StoryEvent).where(StoryEvent.dedupe_key == f"matchup_injuries:{game_id}"))
    if row is None:
        return False
    if row.story_id is None:
        # Found but not drafted yet (it drafts first in the next pass): wait for it, briefly.
        return row.status == "new" and now - row.detected_at < hold
    report = db.get(Story, row.story_id)
    if report is None or report.status not in ("draft", "approved", "publishing"):
        return False
    return now - report.created_at < hold


TIMELY_STALE = ("matchup_injury_report", "player_status", "lineup", "tournament", "live_statline",
                "statline", "duo", "triple_double", "scoring", "breakout", "efficient", "big_double", "stretch")


def stale(story, now=None):
    """Why a time-sensitive story is too old to post now (None if it's still timely). Performances are
    timely for performance.fresh_hours after the game ended; reports, lineups and status updates until
    tip-off; live posts for half an hour."""
    if story.kind not in TIMELY_STALE:
        return None
    until = json.loads(story.facts_json or "{}").get("valid_until")
    if not until:
        return None
    now = now or utcnow()
    end = datetime.fromisoformat(until.replace("Z", ""))
    if now < end:
        return None
    late = now - end
    hours = int(late.total_seconds() // 3600)
    ago = f"{hours}h {int(late.total_seconds() // 60) % 60}m" if hours else f"{int(late.total_seconds() // 60)}m"
    return f"Stale: its moment passed {ago} ago"


def retire_stale(db, now=None):
    """Unpublished time-sensitive stories past their moment leave the queue (rejected, restorable),
    so nobody publishes last night's performance by mistake. Returns how many."""
    now = now or utcnow()
    n = 0
    for story in db.scalars(select(Story).where(Story.status.in_(("draft", "approved")), Story.kind.in_(TIMELY_STALE))).all():
        why = stale(story, now)
        if why and not json.loads(story.facts_json or "{}").get("stale_override"):
            story.status, story.rejected_at, story.reject_reason, story.updated_at = "rejected", now, why, now
            log(db, story.id, "stale", AUTO.id, None, None, why)
            n += 1
    return n


RETRY_AFTER = timedelta(minutes=10)
MAX_AUTO_ATTEMPTS = 5


def retryable(attempt):
    """X said no for a temporary reason (rate limit / too many requests) and certainly created nothing."""
    err = (attempt.error or "").lower()
    return attempt.status == "failed" and ("(429)" in err or "rate limit" in err or "too many requests" in err)


def retry_auto_failures(db, cfg=None, now=None):
    """Automatic posts that X held back for a rate limit stay queued and are retried here (every scan, at
    most every 10 minutes, up to 5 tries) while they're still timely. An attempt whose outcome is unknown
    is never retried automatically, so nothing can post twice. The Kill Switch and the category's setting
    still apply. Returns how many went out."""
    cfg = cfg or config.load(db)
    now = now or utcnow()
    if cfg.get("auto_publish_paused"):
        return 0
    sent = 0
    for story in db.scalars(select(Story).where(Story.status == "failed", Story.approved_by == AUTO.id)).all():
        attempts = db.scalars(select(StoryPublish).where(StoryPublish.story_id == story.id).order_by(StoryPublish.id.desc())).all()
        if not attempts or len(attempts) >= MAX_AUTO_ATTEMPTS or any(a.status in ("unknown", "sending") for a in attempts):
            continue
        last = attempts[0]
        if not retryable(last) or (last.finished_at and now - last.finished_at < RETRY_AFTER):
            continue
        cat = category_of(story.kind)
        if not (cfg.get("auto_publish") or {}).get(cat):
            continue
        until = json.loads(story.facts_json or "{}").get("valid_until")
        if until and now >= datetime.fromisoformat(until.replace("Z", "")):
            continue
        try:
            publish(db, story.id, AUTO)
            sent += 1
        except StudioError:
            db.rollback()
    return sent


def regenerate_text(db, story, user):
    if story.status not in ("draft", "approved", "failed"):
        raise StudioError("Only unpublished stories can be rewritten.")
    if story.kind == "manual":
        raise StudioError("Manual stories are written by hand.")
    facts = json.loads(story.facts_json)
    before = {k: getattr(story, k) for k in ("headline", "description", "caption", "hashtags")}
    cfg = config.load(db)
    draft, label, notes = writer.write(facts, cfg.get("writer", "auto"), f"{story.id}:{secrets.token_hex(3)}", recent_headlines(db),
                                       limit=writer.caption_limit(cfg))
    _apply_text(story, draft)
    story.writer = label
    _back_to_draft(db, story, user)
    log(db, story.id, "regen_text", user.id, None, json.dumps(before), json.dumps({k: getattr(story, k) for k in before}))
    return notes


def _back_to_draft(db, story, user):
    """Anything changed after approval needs approving again."""
    if story.status in ("approved", "failed"):
        story.status = "draft"
        story.approved_at = story.approved_by = None
    story.updated_at = utcnow()


def edit(db, story, user, changes):
    if story.status not in ("draft", "approved", "failed"):
        raise StudioError("Published stories can't be edited here.")
    for field in EDITABLE:
        if field not in changes or changes[field] is None:
            continue
        value = str(changes[field]).strip()
        if field == "headline" and not (1 <= len(value) <= writer.HEADLINE_MAX):
            raise StudioError(f"Headlines are 1–{writer.HEADLINE_MAX} characters.", 422)
        if field == "hashtags":
            tags = [t if t.startswith("#") else f"#{t}" for t in value.replace(",", " ").split() if t]
            if len(tags) > 3 or any(not re.fullmatch(r"#[A-Za-z0-9_]{1,30}", t) for t in tags):
                raise StudioError("Up to 3 hashtags, letters and numbers only.", 422)
            value = " ".join(tags)
        old = getattr(story, field) or ""
        if old != value:
            setattr(story, field, value)
            log(db, story.id, "edit", user.id, field, old, value)
    full = writer.caption_with_tags(story.caption, story.hashtags.split())
    limit = writer.caption_limit(config.load(db))
    if writer.x_length(full) > limit:
        raise StudioError(f"With hashtags the post is {writer.x_length(full)} characters; the limit is {limit}.", 422)
    if writer.LINK.search(full):
        raise StudioError("Links aren't allowed in X captions (a post with a link costs $0.20 instead of $0.015).", 422)
    _back_to_draft(db, story, user)


STALE_CODE = "STALE"


def _stale_gate(story, override):
    """Manual approve / restore / publish of a story past its moment: refused unless the admin confirms
    (override). The confirmation is remembered on the story, so the next step doesn't ask again."""
    why = stale(story)
    facts = json.loads(story.facts_json or "{}")
    if not why or facts.get("stale_override"):
        return
    if not override:
        raise StudioError(f"{STALE_CODE}: {why}. It would go out late. Confirm to continue anyway.", 409)
    facts["stale_override"] = utcnow().isoformat() + "Z"
    story.facts_json = json.dumps(facts)


def decide(db, story, user, action, reason=None, override_stale=False):
    now = utcnow()
    if action == "approve":
        if story.status != "draft":
            raise StudioError("Only drafts can be approved.")
        _stale_gate(story, override_stale)
        problems = quality_problems(story, db)
        if problems:
            raise StudioError("Fix before approving: " + "; ".join(problems), 422)
        story.status, story.approved_by, story.approved_at = "approved", user.id, now
    elif action == "unapprove":
        if story.status != "approved":
            raise StudioError("Only approved stories can go back to draft.")
        story.status, story.approved_by, story.approved_at = "draft", None, None
    elif action == "reject":
        if story.status not in ("draft", "approved", "failed"):
            raise StudioError("Only unpublished stories can be rejected.")
        story.status, story.rejected_at, story.reject_reason = "rejected", now, (reason or "")[:200] or None
    elif action == "restore":
        if story.status != "rejected":
            raise StudioError("Only rejected stories can be restored.")
        _stale_gate(story, override_stale)
        story.status, story.rejected_at, story.reject_reason = "draft", None, None
    elif action == "feature":                        # pin as the Top Story; replaces any other pin
        _need_public(story)
        if story.archived_at is not None or (story.expires_at is not None and story.expires_at <= now):
            raise StudioError("Archived or expired stories can't be pinned.")
        db.execute(update(Story).where(Story.id != story.id, Story.featured_at.is_not(None)).values(featured_at=None))
        story.featured_at = now
    elif action == "unfeature":
        story.featured_at = None
    elif action == "archive":
        _need_public(story)
        story.archived_at, story.featured_at = now, None
    elif action == "unarchive":
        story.archived_at = None
    else:
        raise StudioError("Unknown action.", 422)
    story.updated_at = now
    log(db, story.id, action, user.id, "reason" if reason else None, None, reason)


def _need_public(story):
    if story.status != PUBLIC:
        raise StudioError("Only published stories can be featured or archived.")


def delete(db, story, user, confirm=False):
    """Drafts and rejected stories delete straight away. A story that is (or was) on the site needs confirm=True:
    it is removed for good from Top Stories, the Stories page and its own page (its X post stays on X).
    The event is set aside so the detector never drafts it again."""
    if story.status in ("publishing",):
        raise StudioError("This story is being published right now. Try again in a moment.", 409)
    if story.status not in ("draft", "rejected") and not confirm:
        raise StudioError("Deleting a published story needs confirmation.", 409)
    log(db, story.id, "delete", user.id, "headline", story.headline, story.status)
    if story.event_id:
        db.execute(update(StoryEvent).where(StoryEvent.id == story.event_id)
                   .values(status="skipped", reason="Draft deleted" if story.status in ("draft", "rejected") else "Story deleted", story_id=None))
    db.delete(story)


def quality_problems(story, db=None):
    problems = []
    for flag in json.loads(story.review_json or "[]"):
        if flag.get("blocking") and not flag.get("resolved"):
            problems.append(f"review: {flag['text']}")
    if not (story.headline or "").strip():
        problems.append("no headline")
    full = writer.caption_with_tags(story.caption, (story.hashtags or "").split())
    if not story.caption.strip():
        problems.append("no caption")
    limit = writer.caption_limit(config.load(db)) if db is not None else writer.CAPTION_MAX
    if story.caption.strip() and writer.x_length(full) > limit:
        problems.append("caption too long for X")
    if story.kind != "manual":
        facts = json.loads(story.facts_json or "{}")
        draft = {"headline": story.headline, "description": story.description, "caption": story.caption,
                 "hashtags": (story.hashtags or "").split()}
        problems += [f"text check: {p}" for p in writer.check(draft, facts, limit=limit)]
    else:                                  # manual stories: no source facts, but never a placeholder or a "102.0" score
        problems += [f"text check: {p}" for p in writer.incomplete(" \n ".join([story.headline or "", story.description or "", story.caption or ""]))]
    if story.data_state != "final" and "live" not in (story.headline + story.caption).lower():
        problems.append("built on live numbers but doesn't say it's live")
    return problems


# ---------------------------------------------------------
# Publishing to X
# ---------------------------------------------------------

STANDALONE_KINDS = {"matchup_injury_report", "player_status"}   # always their own X post, never in a thread


def thread_parent(db, story):
    """The X post a follow-up replies under, or None (standalone)."""
    if story.kind in STANDALONE_KINDS:
        return None
    if not story.follow_up_of or story.x_thread_mode != "reply":
        return None
    parent = db.get(Story, story.follow_up_of)
    return parent.x_post_id if parent is not None and parent.status == "published" else None


def set_thread_mode(db, story, user, mode):
    if mode not in ("reply", "standalone"):
        raise StudioError("Choose reply or standalone.", 422)
    if not story.follow_up_of or story.kind in STANDALONE_KINDS:
        raise StudioError("Only follow-up stories can be threaded.", 409)
    if story.status not in ("draft", "approved", "failed"):
        raise StudioError("This story is already published.", 409)
    if story.x_thread_mode != mode:
        log(db, story.id, "edit", user.id, "x_thread_mode", story.x_thread_mode, mode)
        story.x_thread_mode = mode


def publish(db, story_id, user, confirm_retry=False, override_stale=False):
    """Approved story -> X. Never marks a story published unless X returned a post id.
    Retrying after an unknown outcome requires confirm_retry (the admin checked X first)."""
    if not xclient.mode(db):
        raise StudioError("X isn't connected yet. Use Connect X account in the Content Studio.", 503)
    now = utcnow()
    # A story stuck in "publishing" (server restarted mid-request) becomes an unknown attempt.
    db.execute(update(Story).where(Story.id == story_id, Story.status == "publishing", Story.updated_at < now - STUCK_PUBLISHING)
               .values(status="failed"))
    db.execute(update(StoryPublish).where(StoryPublish.story_id == story_id, StoryPublish.status == "sending",
                                          StoryPublish.started_at < now - STUCK_PUBLISHING).values(status="unknown", finished_at=now,
                                                                                                   error="Interrupted before X answered."))
    db.commit()
    story = db.get(Story, story_id)
    if story is None:
        raise StudioError("Story not found.", 404)
    if story.status == PUBLIC:
        raise StudioError("This story is already on X.")
    if story.status not in ("approved", "failed"):
        raise StudioError("Approve the story before publishing it.")
    if story.status == "failed" and not story.approved_at:
        raise StudioError("Approve the story again before publishing it.")
    if user.id == AUTO.id:
        if stale(story):
            raise StudioError(stale(story), 409)     # automatic posting never sends a late story
    else:
        _stale_gate(story, override_stale)
        db.commit()
    unknown = db.scalar(select(StoryPublish).where(StoryPublish.story_id == story_id, StoryPublish.status == "unknown"))
    if unknown and not confirm_retry:
        raise StudioError("A previous attempt may have reached X. Check the Bluff account first, then confirm the retry "
                          "or record the post if it went through.", 409)
    problems = quality_problems(story, db)
    if problems:
        raise StudioError("Fix before publishing: " + "; ".join(problems), 422)
    # Claim the story (one publisher at a time).
    claimed = db.execute(update(Story).where(Story.id == story_id, Story.status.in_(("approved", "failed")))
                         .values(status="publishing", updated_at=now)).rowcount
    if claimed != 1:
        db.rollback()
        raise StudioError("Someone is already publishing this story.")
    if unknown:
        unknown.status = "failed"
        unknown.error = (unknown.error or "") + " (admin confirmed it didn't post)"
    n = (db.scalar(select(func.count()).select_from(StoryPublish).where(StoryPublish.story_id == story_id)) or 0) + 1
    attempt = StoryPublish(story_id=story_id, attempt_key=f"story:{story_id}:{n}", user_id=user.id)
    db.add(attempt)
    log(db, story_id, "publish_try", user.id, None, None, attempt.attempt_key)
    db.commit()
    text = writer.caption_with_tags(story.caption, (story.hashtags or "").split())
    try:
        post_id = xclient.create_post(db, text, reply_to=thread_parent(db, story))   # text only, no media
    except xclient.XError as error:
        attempt.status = "failed" if error.definite else "unknown"
        attempt.error = str(error)[:1000]
        attempt.finished_at = utcnow()
        story.status = "failed"
        story.updated_at = utcnow()
        log(db, story_id, "publish_fail", user.id, None, None, str(error)[:300])
        db.commit()
        raise StudioError(str(error), 502)
    except Exception as error:   # noqa: BLE001  unexpected: outcome unknown
        attempt.status, attempt.error, attempt.finished_at = "unknown", f"Unexpected error: {error}"[:1000], utcnow()
        story.status = "failed"
        db.commit()
        raise StudioError("Something went wrong while publishing. Check the X account before retrying.", 502)
    url = xclient.post_url(post_id)
    attempt.status, attempt.post_id, attempt.post_url, attempt.finished_at = "sent", post_id, url, utcnow()
    _mark_published(story, user, post_id, url, db)
    log(db, story_id, "publish", user.id, None, None, url)
    db.commit()
    return story


def record_manual_post(db, story, user, url):
    """The admin found the post on X after an unknown attempt: record it instead of posting again."""
    m = re.match(r"^https://(?:x|twitter)\.com/[A-Za-z0-9_]+/status/(\d{5,25})(?:[/?#].*)?$|^https://x\.com/i/web/status/(\d{5,25})$", url.strip())
    if not m:
        raise StudioError("Paste the post's link, like https://x.com/BluffSports/status/1234567890.", 422)
    if story.status == PUBLIC:
        raise StudioError("This story is already published.")
    if story.status not in ("failed", "approved"):
        raise StudioError("Only an approved story whose publish attempt failed can be recorded.")
    post_id = m.group(1) or m.group(2)
    db.execute(update(StoryPublish).where(StoryPublish.story_id == story.id, StoryPublish.status == "unknown")
               .values(status="sent", post_id=post_id, post_url=url.strip(), finished_at=utcnow(), error="Recorded by an admin"))
    _mark_published(story, user, post_id, url.strip(), db)
    log(db, story.id, "publish_recorded", user.id, None, None, url.strip())


def _mark_published(story, user, post_id, url, db=None):
    now = utcnow()
    story.status, story.x_post_id, story.x_url = PUBLIC, post_id, url
    story.published_by, story.published_at, story.updated_at = user.id, now, now
    story.expires_at = expiry_for(story, config.load(db)["story_ttl_hours"] if db is not None else 72)


# ---------------------------------------------------------
# Expiration (automatic) — separate from deletion (an admin's choice)
# ---------------------------------------------------------

def expiry_for(story, ttl_hours=72):
    """72 hours after publishing; a story about games still to be played (relevant_until) stays until
    those games are done, even past 72 hours, and then expires too."""
    base = (story.published_at or utcnow()) + timedelta(hours=ttl_hours)
    until = json.loads(story.facts_json or "{}").get("relevant_until")
    if until:
        try:
            return datetime.fromisoformat(until.replace("Z", ""))
        except ValueError:
            return base
    return base


def expire_stories(db, now=None):
    """Take expired stories off the site: status "expired", no pin. Stories published before expiry existed
    get their expiry first. Safe to run any time (and after restarts): the public lists also filter on
    expires_at, so nothing expired shows even between runs."""
    now = now or utcnow()
    ttl = config.load(db)["story_ttl_hours"]
    for story in db.scalars(select(Story).where(Story.status == PUBLIC, Story.expires_at.is_(None))).all():
        story.expires_at = expiry_for(story, ttl)
    due = db.scalars(select(Story).where(Story.status == PUBLIC, Story.expires_at <= now)).all()
    for story in due:
        story.status, story.featured_at, story.updated_at = "expired", None, now
        log(db, story.id, "expire", AUTO.id, None, None, None)
    return len(due)


def visible():
    """Stories the public may see: published, not archived, not expired."""
    now = utcnow()
    return (Story.status == PUBLIC, Story.archived_at.is_(None), or_(Story.expires_at.is_(None), Story.expires_at > now))


# ---------------------------------------------------------
# Payloads
# ---------------------------------------------------------

def poster_url(story):
    """Only stories published before Bluff went text-only have a poster; it stays on their pages."""
    return f"/api/stories/{story.id}/poster/{story.poster_version}.jpg" if story.poster_version else None


def _follow_up_info(db, story):
    if not story.follow_up_of:
        return None
    parent = db.get(Story, story.follow_up_of)
    if parent is None:
        return None
    return {"id": parent.id, "headline": parent.headline, "slug": parent.slug, "x_url": parent.x_url,
            "x_post_id": parent.x_post_id, "status": parent.status}


def public_payload(story, full=False):
    facts = json.loads(story.facts_json or "{}")
    refs = json.loads(story.refs_json or "{}")
    out = {"id": story.id, "slug": story.slug, "kind": story.kind, "headline": story.headline,
           "excerpt": (story.description or "")[:220], "poster": poster_url(story), "players": refs.get("players", []),
           "teams": refs.get("teams", []), "published_at": _iso(story.published_at), "featured": story.featured_at is not None,
           "pinned": story.featured_at is not None, "expires_at": _iso(story.expires_at), "art": art.for_story(story.kind, facts),
           "x_url": story.x_url, "category": CATEGORY.get(story.kind, "Sportsroom"),
           # Posts are text only now: the site shows the post itself where older stories showed a poster.
           "post_text": writer.caption_with_tags(story.caption, (story.hashtags or "").split()) if story.status == PUBLIC else None}
    if full:
        out.update(description=story.description, game_id=refs.get("game_id"), stats=_public_stats(facts),
                   photo_credit=story.photo_credit if story.poster_version else None, data_state=story.data_state,
                   # Credit and link only: the reporter's own wording is never republished.
                   sources=[{"reporter": x.get("reporter"), "handle": x.get("handle"), "url": x.get("url"),
                             "published_at": x.get("published_at")} for x in json.loads(story.sources_json or "[]")])
    return out


CATEGORY = {"statline": "Player performance", "duo": "Player performance", "live_statline": "Live",
            "matchup_injury_report": "Injury report", "player_status": "Player status", "lineup": "Lineups",
            "tournament": "Tournament", "standings": "Standings", "records": "Records",
            "triple_double": "Player performance", "scoring": "Player performance", "breakout": "Player performance",
            "efficient": "Player performance", "big_double": "Player performance", "comeback": "Team result",
            "streak": "Team result", "blowout": "Team result", "offense": "Team result", "defense": "Team result",
            "night": "League", "manual": "Sportsroom", "stretch": "Player performance", "injury": "Injury update",
            "return": "Availability", "roster_move": "Transaction", "news_injury": "Injury update", "news_return": "Availability",
            "news_transaction": "Transaction", "news_signing": "Transaction", "news_coaching": "Coaching", "injury_report": "Injury report", "news_other": "News"}


def _public_stats(facts):
    """The verified numbers a story was built on, for the story page."""
    rows = []
    for x in facts.get("players") or []:            # two-player stories: each player's full line
        l2 = x.get("line") or {}
        bits = [f"{l2[k]} {lab}" for k, lab in (("pts", "PTS"), ("reb", "REB"), ("ast", "AST"), ("stl", "STL"), ("blk", "BLK")) if l2.get(k) is not None]
        if l2.get("fga"):
            bits.append(f"{l2['fgm']}-{l2['fga']} FG")
        if l2.get("fg3a"):
            bits.append(f"{l2['fg3m']}-{l2['fg3a']} 3P")
        if l2.get("fta"):
            bits.append(f"{l2['ftm']}-{l2['fta']} FT")
        rows.append({"label": (x.get("player") or {}).get("name", ""), "value": " · ".join(bits)})
    ln = facts.get("line") or {}
    labels = [("pts", "Points"), ("reb", "Rebounds"), ("ast", "Assists"), ("stl", "Steals"), ("blk", "Blocks"), ("min", "Minutes")]
    for k, label in labels:
        if ln.get(k) is not None:
            rows.append({"label": label, "value": ln[k]})
    if ln.get("fga"):
        rows.append({"label": "Field goals", "value": f"{ln['fgm']}-{ln['fga']}"})
    if ln.get("fg3a"):
        rows.append({"label": "3-pointers", "value": f"{ln['fg3m']}-{ln['fg3a']}"})
    if (facts.get("season_avg") or {}).get("pts") is not None:
        rows.append({"label": "Season average", "value": f"{facts['season_avg']['pts']} PTS"})
    if facts.get("score") and facts.get("team"):
        s = facts["score"]
        rows.append({"label": "Final" if facts.get("final") else "Score",
                     "value": f"{facts['team']['abbr']} {s['team']}-{s['opp']} {facts['opponent']['abbr']}"})
    if facts.get("comeback"):
        rows.append({"label": "Largest deficit overcome", "value": facts["comeback"]["deficit"]})
    if facts.get("streak"):
        rows.append({"label": "Winning streak", "value": facts["streak"]})
    if facts.get("averages") and facts.get("games"):
        av = facts["averages"]
        rows.append({"label": f"Last {facts['n']} games", "value": f"{av['pts']} PTS · {av['reb']} REB · {av['ast']} AST"})
        for g in facts["games"]:
            rows.append({"label": f"{g.get('date_short')} {'@' if g.get('at_vs') == '@' else 'vs'} {g.get('opponent')}",
                         "value": f"{g.get('pts')} PTS · {g.get('reb')} REB · {g.get('ast')} AST"})
    if facts.get("status"):
        rows.append({"label": "Injury report", "value": f"{facts['status']}{' (' + facts['detail'] + ')' if facts.get('detail') else ''}"})
    if facts.get("missed_games"):
        rows.append({"label": "Games missed", "value": facts["missed_games"]})
    if facts.get("from_team") and facts.get("to_team"):
        rows.append({"label": "Move", "value": f"{facts['from_team'].get('abbr')} → {facts['to_team'].get('abbr')}"})
    for t in facts.get("teams") or [] if facts.get("kind") == "injury_report" else []:
        rows.append({"label": t["abbr"], "value": ", ".join(f"{x['name']} ({x['status']})" for x in t["players"]) or "None"})
    for r in facts.get("leaders") or []:
        rows.append({"label": f"{r['name']} ({r['team']})", "value": f"{r['pts']} PTS"})
    return rows


def admin_payload(db, story, with_history=False):
    out = public_payload(story, full=True)
    out.update(status=story.status, caption=story.caption, hashtags=story.hashtags, writer=story.writer,
               stale=stale(story) if story.status in ("draft", "approved", "rejected", "failed") else None,
               auto=story.approved_by == AUTO.id, publish_category=category_of(story.kind),
               facts=json.loads(story.facts_json or "{}"), created_at=_iso(story.created_at), updated_at=_iso(story.updated_at),
               approved_at=_iso(story.approved_at), rejected_at=_iso(story.rejected_at), reject_reason=story.reject_reason,
               archived=story.archived_at is not None,
               follow_up=_follow_up_info(db, story), x_thread_mode=story.x_thread_mode,
               source_items=json.loads(story.sources_json or "[]"), review=json.loads(story.review_json or "[]"),
               post_text=writer.caption_with_tags(story.caption, (story.hashtags or "").split()),
               post_length=writer.x_length(writer.caption_with_tags(story.caption, (story.hashtags or "").split())),
               problems=quality_problems(story, db) if story.status in ("draft", "approved", "failed") else [],
               created_by=story.created_by, approved_by=story.approved_by, published_by=story.published_by)
    attempts = db.scalars(select(StoryPublish).where(StoryPublish.story_id == story.id).order_by(StoryPublish.id.desc())).all()
    out["attempts"] = [{"key": a.attempt_key, "status": a.status, "error": a.error, "post_url": a.post_url,
                        "started_at": _iso(a.started_at), "finished_at": _iso(a.finished_at)} for a in attempts]
    out["needs_check"] = any(a.status == "unknown" for a in attempts)
    if with_history:
        out["history"] = [{"action": r.action, "field": r.field, "before": r.before, "after": r.after, "user_id": r.user_id,
                           "at": _iso(r.at)} for r in db.scalars(select(StoryRevision).where(StoryRevision.story_id == story.id)
                                                                   .order_by(StoryRevision.id.desc()).limit(50)).all()]
    return out


def _iso(dt):
    return dt.isoformat() + "Z" if dt else None
