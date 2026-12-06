"""The Sportsroom workflow: event -> draft (text + poster) -> edits -> approval -> X -> Top Stories.

Statuses: draft · approved · publishing · published · failed · rejected. Archived is a flag on
published stories (archived_at) so their record and X link survive. Only `published`,
un-archived stories are ever shown publicly.
"""

import json
import re
import secrets
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, update

from models import Story, StoryEvent, StoryPublish, StoryRevision, utcnow
from sportsroom import config, photos, detect, poster, writer, xclient

EDITABLE = ("headline", "description", "caption", "hashtags", "poster_title", "photo_credit")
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


def render_poster(db, story, new_background=False):
    facts = json.loads(story.facts_json or "{}")
    facts.setdefault("date_label", date_label(facts.get("date")))
    if story.kind == "manual":
        facts = {**facts, "kind": "manual", "headline": story.headline}
    cfg = config.load(db)
    bg = story.poster_bg
    notes = []
    if cfg.get("ai_backgrounds") and (new_background or bg is None):
        try:
            team = facts.get("team") or {}
            p, s, _ = poster.team_palette(team)
            bg = poster.ai_background(poster.SIZES[story.poster_format or "landscape"], p, s, story.kind)
            story.poster_bg = bg
        except Exception as error:   # noqa: BLE001  designed background instead, never a failed draft
            notes.append(f"AI background unavailable ({str(error)[:120]}); used the designed background.")
            bg = None
    elif not cfg.get("ai_backgrounds"):
        bg = None
    fmt = story.poster_format or "landscape"
    try:
        data, template, version = poster.render(facts, story.poster_title, story.poster_style, fmt, bg, story.photo, story.photo_credit)
    except poster.PosterUnavailable as error:
        notes.append(str(error))        # the draft is kept; "New design" works once Pillow is installed
        return notes
    story.poster, story.poster_template, story.poster_version = data, template, version
    return notes


def create_from_event(db, event, cfg=None):
    """One event -> one draft story. Idempotent: an event that already has a story is left alone."""
    cfg = cfg or config.load(db)
    claimed = db.execute(update(StoryEvent).where(StoryEvent.id == event.id, StoryEvent.status == "new")
                         .values(status="drafting")).rowcount
    if claimed != 1:
        return None
    facts = json.loads(event.facts_json)
    facts["date_label"] = date_label(facts.get("date"))
    draft, label, notes = writer.write(facts, cfg.get("writer", "auto"), event.dedupe_key, recent_headlines(db))
    story = Story(slug=f"tmp-{secrets.token_hex(6)}", kind=event.kind, status="draft", data_state="final" if facts.get("final") else "live",
                  facts_json=json.dumps(facts), refs_json=json.dumps(_refs(facts)), event_id=event.id, writer=label,
                  poster_style=secrets.token_hex(3), poster_title=poster.default_title(facts))
    story.poster_format = cfg.get("poster_format") or "portrait"
    review = facts.pop("_review", []) if "_review" in facts else []
    if facts.get("source"):
        src = facts["source"]
        story.sources_json = json.dumps([{k: src.get(k) for k in ("reporter", "handle", "url", "published_at", "detected_at")}]
                                        + list(facts.get("extra_sources") or []))
        review.append({"text": "Built from a reporter's post: compare every sentence with the original (shown below) before approving.",
                       "blocking": False})
        if label == "template":
            review.append({"text": "Written by the cautious template (no AI key or the AI draft failed its checks): "
                                   "consider rewriting it in fuller sentences.", "blocking": False})
    story.review_json = json.dumps(review)
    story.facts_json = json.dumps(facts)
    _apply_text(story, draft)
    attach_library_photo(db, story, facts)
    db.add(story)
    db.flush()
    story.slug = _slug(story.headline, story.id)
    notes += render_poster(db, story)
    event.status, event.story_id = "drafted", story.id
    if facts.get("source", {}).get("post_id"):
        from models import NewsItem
        item = db.scalar(select(NewsItem).where(NewsItem.external_id == facts["source"]["post_id"], NewsItem.status == "queued"))
        if item is not None:
            item.status, item.story_id = "drafted", story.id
    log(db, story.id, "create", None, "notes", None, "; ".join(notes) or None)
    return story


def create_manual(db, user, headline, description, caption, hashtags, poster_title, kind="manual"):
    story = Story(slug=f"tmp-{secrets.token_hex(6)}", kind=kind, status="draft", data_state="final", headline=headline.strip(),
                  description=description.strip(), caption=caption.strip(), hashtags=hashtags.strip(), facts_json=json.dumps({"kind": "manual"}),
                  refs_json=json.dumps({"players": [], "teams": []}), writer="manual", created_by=user.id,
                  poster_style=secrets.token_hex(3), poster_title=(poster_title or "Bluff Sportsroom").strip())
    db.add(story)
    db.flush()
    story.slug = _slug(story.headline, story.id)
    render_poster(db, story)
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
    db.commit()
    return {"recorded": len(recorded), "drafted": draft_pending(db, cfg, limit)}


def draft_pending(db, cfg=None, limit=None):
    cfg = cfg or config.load(db)
    since = utcnow() - timedelta(hours=24)
    made_today = db.scalar(select(func.count()).select_from(Story).where(Story.created_by.is_(None), Story.created_at >= since)) or 0
    room = max(0, cfg["daily_cap"] - made_today)
    if limit is not None:
        room = min(room, limit)
    drafted = 0
    for event in db.scalars(select(StoryEvent).where(StoryEvent.status == "new").order_by(StoryEvent.score.desc(), StoryEvent.id)).all():
        if drafted >= room:
            break
        try:
            if create_from_event(db, event, cfg):
                drafted += 1
            db.commit()
        except Exception as error:   # noqa: BLE001  one bad event never blocks the rest
            db.rollback()
            db.execute(update(StoryEvent).where(StoryEvent.id == event.id).values(status="skipped", reason=f"Draft failed: {str(error)[:150]}"))
            db.commit()
    return drafted


def regenerate_text(db, story, user):
    if story.status not in ("draft", "approved", "failed"):
        raise StudioError("Only unpublished stories can be rewritten.")
    if story.kind == "manual":
        raise StudioError("Manual stories are written by hand.")
    facts = json.loads(story.facts_json)
    before = {k: getattr(story, k) for k in ("headline", "description", "caption", "hashtags")}
    cfg = config.load(db)
    draft, label, notes = writer.write(facts, cfg.get("writer", "auto"), f"{story.id}:{secrets.token_hex(3)}", recent_headlines(db))
    _apply_text(story, draft)
    story.writer = label
    _back_to_draft(db, story, user)
    log(db, story.id, "regen_text", user.id, None, json.dumps(before), json.dumps({k: getattr(story, k) for k in before}))
    return notes


def regenerate_poster(db, story, user, new_style=True, new_background=False):
    if story.status not in ("draft", "approved", "failed"):
        raise StudioError("Only unpublished stories can get a new poster.")
    if new_style:
        story.poster_style = secrets.token_hex(3)
    attach_library_photo(db, story)          # picks up new library photos, drops ones that stopped fitting
    notes = render_poster(db, story, new_background)
    _back_to_draft(db, story, user)
    log(db, story.id, "regen_poster", user.id, None, None, story.poster_version)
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
    poster_changed = False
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
        if field == "poster_title" and len(value) > 40:
            raise StudioError("Poster titles are up to 40 characters.", 422)
        old = getattr(story, field) or ""
        if old != value:
            setattr(story, field, value)
            log(db, story.id, "edit", user.id, field, old, value)
            poster_changed |= field in ("poster_title",) or (field == "headline" and story.kind == "manual")
    full = writer.caption_with_tags(story.caption, story.hashtags.split())
    if writer.x_length(full) > writer.CAPTION_MAX:
        raise StudioError(f"With hashtags the post is {writer.x_length(full)} characters; X allows {writer.CAPTION_MAX}.", 422)
    if writer.LINK.search(full):
        raise StudioError("Links aren't allowed in X captions (a post with a link costs $0.20 instead of $0.015).", 422)
    if poster_changed:
        render_poster(db, story)
    _back_to_draft(db, story, user)


def attach_library_photo(db, story, facts=None):
    """Use the best licensed library photo that still matches the story (team + jersey), else none.
    A photo an admin uploaded for this one story is kept as is."""
    if story.photo is not None and story.photo_id is None:
        return
    facts = facts if facts is not None else json.loads(story.facts_json or "{}")
    photo, note = photos.pick(db, facts)
    story.photo = photo.data if photo else None
    story.photo_id = photo.id if photo else None
    story.photo_credit = photo.credit if photo else None
    story.photo_note = note[:240]


def set_photo(db, story, user, data, credit):
    """A photo Bluff is licensed to use. Rights are the admin's confirmation, recorded with the credit."""
    if story.status not in ("draft", "approved", "failed"):
        raise StudioError("Only unpublished stories can change their photo.")
    story.photo = data
    story.photo_credit = credit
    story.photo_id = None
    story.photo_note = "Uploaded for this story; you confirmed the license and that the uniform is right." if data else None
    if data is None:
        attach_library_photo(db, story)
    render_poster(db, story)
    _back_to_draft(db, story, user)
    log(db, story.id, "photo", user.id, "photo_credit", None, credit if data else "(removed)")


def decide(db, story, user, action, reason=None):
    now = utcnow()
    if action == "approve":
        if story.status != "draft":
            raise StudioError("Only drafts can be approved.")
        if not story.poster:
            raise StudioError("This story needs a poster before it can be approved.")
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
        story.status, story.rejected_at, story.reject_reason = "draft", None, None
    elif action == "feature":
        _need_public(story)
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


def delete(db, story, user):
    if story.status not in ("draft", "rejected"):
        raise StudioError("Only drafts and rejected stories can be deleted.")
    log(db, story.id, "delete", user.id, "headline", story.headline, None)
    if story.event_id:
        db.execute(update(StoryEvent).where(StoryEvent.id == story.event_id).values(status="skipped", reason="Draft deleted", story_id=None))
    db.delete(story)


def quality_problems(story, db=None):
    problems = []
    facts = json.loads(story.facts_json or "{}")
    if db is not None:
        photo_problem = photos.recheck(db, story, facts)
        if photo_problem:
            problems.append(f"photo: {photo_problem}")
    for flag in json.loads(story.review_json or "[]"):
        if flag.get("blocking") and not flag.get("resolved"):
            problems.append(f"review: {flag['text']}")
    if not (story.headline or "").strip():
        problems.append("no headline")
    full = writer.caption_with_tags(story.caption, (story.hashtags or "").split())
    if not story.caption.strip():
        problems.append("no caption")
    elif writer.x_length(full) > writer.CAPTION_MAX:
        problems.append("caption too long for X")
    if story.kind != "manual":
        facts = json.loads(story.facts_json or "{}")
        draft = {"headline": story.headline, "description": story.description, "caption": story.caption,
                 "hashtags": (story.hashtags or "").split()}
        problems += [f"text check: {p}" for p in writer.check(draft, facts)]
    if story.data_state != "final" and "live" not in (story.headline + story.caption).lower():
        problems.append("built on live numbers but doesn't say it's live")
    return problems


# ---------------------------------------------------------
# Publishing to X
# ---------------------------------------------------------

def publish(db, story_id, user, confirm_retry=False):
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
        media_id = xclient.upload_image(db, story.poster)
        attempt.media_id = media_id
        db.commit()
        post_id = xclient.create_post(db, text, media_id)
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
    _mark_published(story, user, post_id, url)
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
    _mark_published(story, user, post_id, url.strip())
    log(db, story.id, "publish_recorded", user.id, None, None, url.strip())


def _mark_published(story, user, post_id, url):
    now = utcnow()
    story.status, story.x_post_id, story.x_url = PUBLIC, post_id, url
    story.published_by, story.published_at, story.updated_at = user.id, now, now


# ---------------------------------------------------------
# Payloads
# ---------------------------------------------------------

def poster_url(story):
    return f"/api/stories/{story.id}/poster/{story.poster_version}.jpg" if story.poster_version else None


def admin_poster_url(story):
    return f"/api/studio/stories/{story.id}/poster/{story.poster_version}.jpg" if story.poster_version else None


def public_payload(story, full=False):
    facts = json.loads(story.facts_json or "{}")
    refs = json.loads(story.refs_json or "{}")
    out = {"id": story.id, "slug": story.slug, "kind": story.kind, "headline": story.headline,
           "excerpt": (story.description or "")[:220], "poster": poster_url(story), "players": refs.get("players", []),
           "teams": refs.get("teams", []), "published_at": _iso(story.published_at), "featured": story.featured_at is not None,
           "x_url": story.x_url, "category": CATEGORY.get(story.kind, "Sportsroom")}
    if full:
        out.update(description=story.description, game_id=refs.get("game_id"), stats=_public_stats(facts),
                   photo_credit=story.photo_credit, data_state=story.data_state,
                   # Credit and link only: the reporter's own wording is never republished.
                   sources=[{"reporter": x.get("reporter"), "handle": x.get("handle"), "url": x.get("url"),
                             "published_at": x.get("published_at")} for x in json.loads(story.sources_json or "[]")])
    return out


CATEGORY = {"triple_double": "Player performance", "scoring": "Player performance", "breakout": "Player performance",
            "efficient": "Player performance", "big_double": "Player performance", "comeback": "Team result",
            "streak": "Team result", "blowout": "Team result", "offense": "Team result", "defense": "Team result",
            "night": "League", "manual": "Sportsroom", "stretch": "Player performance", "injury": "Injury update",
            "return": "Availability", "roster_move": "Transaction", "news_injury": "Injury update", "news_return": "Availability",
            "news_transaction": "Transaction", "news_signing": "Transaction", "news_coaching": "Coaching", "news_other": "News"}


def _public_stats(facts):
    """The verified numbers a story was built on, for the story page."""
    rows = []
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
    for r in facts.get("leaders") or []:
        rows.append({"label": f"{r['name']} ({r['team']})", "value": f"{r['pts']} PTS"})
    return rows


def admin_payload(db, story, with_history=False):
    out = public_payload(story, full=True)
    out.update(status=story.status, caption=story.caption, hashtags=story.hashtags, poster=admin_poster_url(story),
               poster_title=story.poster_title, poster_template=story.poster_template, writer=story.writer,
               facts=json.loads(story.facts_json or "{}"), created_at=_iso(story.created_at), updated_at=_iso(story.updated_at),
               approved_at=_iso(story.approved_at), rejected_at=_iso(story.rejected_at), reject_reason=story.reject_reason,
               archived=story.archived_at is not None, has_photo=story.photo is not None,
               photo_id=story.photo_id, photo_note=story.photo_note, poster_format=story.poster_format,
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
