"""Sportsroom endpoints.

/api/studio/...  Content Studio, admins only (checked on the server for every request).
/api/stories...  Public Top Stories feed and story pages: published, un-archived stories only.
"""

import json

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import Field
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from accounts import StrictModel, admin_user
from db import get_db
from models import NewsItem, NewsSource, Story, StoryEvent, User
from rate_limit import enforce
from sportsroom import config, news, service, writer, xclient

router = APIRouter(prefix="/api", tags=["sportsroom"])

STATUSES = ("draft", "approved", "publishing", "published", "failed", "rejected")


def _story_or_404(db, story_id):
    story = db.get(Story, story_id)
    if story is None:
        raise HTTPException(status_code=404, detail="Story not found.")
    return story


def _run(fn):
    try:
        return fn()
    except service.StudioError as error:
        raise HTTPException(status_code=error.status, detail=str(error))


# =========================================================
# Content Studio (admin)
# =========================================================

# ---------- Connecting Bluff's X account (OAuth 2.0 sign-in, once) ----------

def _callback_url(request):
    """Where X sends the admin back. Must match a Callback URI in the X developer console exactly."""
    import os
    override = os.getenv("X_REDIRECT_URI", "").strip()
    if override:
        return override
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or "bluff-api.onrender.com"
    local = host.split(":")[0] in ("127.0.0.1", "localhost")
    return f"{'http' if local else 'https'}://{host}/api/studio/x/callback"


@router.get("/studio/x")
def x_status(request: Request, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    return {**xclient.status(db), "callback_url": _callback_url(request)}


@router.post("/studio/x/connect")
def x_connect(request: Request, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    enforce(request, "x-connect", limit=10, window_seconds=600, extra=user.id)
    try:
        url = xclient.start_connect(db, _callback_url(request), user.id)
    except xclient.XError as error:
        raise HTTPException(status_code=400, detail=str(error))
    return {"url": url, "callback_url": _callback_url(request)}


@router.get("/studio/x/callback")
def x_callback(request: Request, code: str = "", state: str = "", error: str = "", db: Session = Depends(get_db)):
    """X sends the browser here after the sign-in. No Bluff login header comes with a redirect, so the
    one-time state (created by an admin, 10 minutes, single use) is what proves the request is ours."""
    from urllib.parse import quote
    from fastapi.responses import RedirectResponse
    import email_service
    enforce(request, "x-callback", limit=20, window_seconds=600)
    back = email_service.frontend_url() + "/#studio"
    if error:
        config.put_setting(db, "x_oauth2_pending", {})
        db.commit()
        return RedirectResponse(f"{back}?x=error&msg={quote('X sign-in was cancelled.')}", status_code=303)
    try:
        username = xclient.finish_connect(db, code, state)
    except xclient.XError as err:
        return RedirectResponse(f"{back}?x=error&msg={quote(str(err)[:200])}", status_code=303)
    return RedirectResponse(f"{back}?x=connected&account={quote(username or '')}", status_code=303)


@router.post("/studio/x/disconnect")
def x_disconnect(user: User = Depends(admin_user), db: Session = Depends(get_db)):
    xclient.disconnect(db)
    return xclient.status(db)

@router.get("/studio/overview")
def overview(user: User = Depends(admin_user), db: Session = Depends(get_db)):
    counts = dict(db.execute(select(Story.status, func.count()).where(Story.archived_at.is_(None)).group_by(Story.status)).all())
    counts["archived"] = db.scalar(select(func.count()).select_from(Story).where(Story.archived_at.is_not(None))) or 0
    counts["needs_check"] = 0
    events = dict(db.execute(select(StoryEvent.status, func.count()).group_by(StoryEvent.status)).all())
    cfg = config.load(db)
    return {"counts": counts, "events": events, "x": xclient.status(db),
            "writer": {"setting": cfg.get("writer"), "using": writer.chosen_writer(cfg.get("writer", "auto")),
                       "available": writer.available_writers()},
            "config": cfg,
            # For the Auto-publishing settings: every category, its label and whether it can be automatic.
            "categories": [{"key": k, "label": label, "auto": bool((cfg.get("auto_publish") or {}).get(k))}
                           for k, (label, _) in service.CATEGORIES.items()]
                          + [{"key": "news", "label": "News from reporters", "auto": False, "locked": True}]}


@router.get("/studio/stories")
def studio_stories(status: str = "draft", limit: int = 50, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    q = select(Story)
    if status == "archived":
        q = q.where(Story.archived_at.is_not(None))
    elif status in STATUSES:
        q = q.where(Story.status == status, Story.archived_at.is_(None))
    else:
        raise HTTPException(status_code=422, detail="Unknown status.")
    rows = db.scalars(q.order_by(Story.updated_at.desc()).limit(max(1, min(limit, 200)))).all()
    return {"stories": [service.admin_payload(db, s) for s in rows]}


@router.get("/studio/stories/{story_id}")
def studio_story(story_id: int, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    return service.admin_payload(db, _story_or_404(db, story_id), with_history=True)


class EditBody(StrictModel):
    headline: str | None = Field(default=None, max_length=140)
    description: str | None = Field(default=None, max_length=1200)
    caption: str | None = Field(default=None, max_length=25000)      # X Premium allows long posts; the limit is checked per setting
    hashtags: str | None = Field(default=None, max_length=200)


@router.patch("/studio/stories/{story_id}")
def edit_story(story_id: int, body: EditBody, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    story = _story_or_404(db, story_id)
    _run(lambda: service.edit(db, story, user, body.model_dump(exclude_none=True)))
    db.commit()
    return service.admin_payload(db, story, with_history=True)


class RegenBody(StrictModel):
    what: str = Field(default="text", pattern="^text$")


@router.post("/studio/stories/{story_id}/regenerate")
def regenerate(story_id: int, body: RegenBody, request: Request, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    enforce(request, "studio-regen", limit=40, window_seconds=600, extra=user.id)
    story = _story_or_404(db, story_id)
    notes = _run(lambda: service.regenerate_text(db, story, user))
    db.commit()
    return {**service.admin_payload(db, story, with_history=True), "notes": notes or []}


class DecisionBody(StrictModel):
    action: str = Field(pattern="^(approve|unapprove|reject|restore|feature|unfeature|archive|unarchive)$")
    reason: str | None = Field(default=None, max_length=200)


@router.post("/studio/stories/{story_id}/decision")
def decision(story_id: int, body: DecisionBody, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    story = _story_or_404(db, story_id)
    _run(lambda: service.decide(db, story, user, body.action, body.reason))
    db.commit()
    return service.admin_payload(db, story, with_history=True)


@router.delete("/studio/stories/{story_id}")
def delete_story(story_id: int, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    story = _story_or_404(db, story_id)
    _run(lambda: service.delete(db, story, user))
    db.commit()
    return Response(status_code=204)


class PublishBody(StrictModel):
    confirm_retry: bool = False


@router.post("/studio/stories/{story_id}/publish")
def publish(story_id: int, body: PublishBody, request: Request, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    enforce(request, "studio-publish", limit=20, window_seconds=600, extra=user.id)
    _story_or_404(db, story_id)
    story = _run(lambda: service.publish(db, story_id, user, body.confirm_retry))
    return service.admin_payload(db, story, with_history=True)


class RecordBody(StrictModel):
    url: str = Field(max_length=200)


@router.post("/studio/stories/{story_id}/record-post")
def record_post(story_id: int, body: RecordBody, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    story = _story_or_404(db, story_id)
    _run(lambda: service.record_manual_post(db, story, user, body.url))
    db.commit()
    return service.admin_payload(db, story, with_history=True)


class ManualBody(StrictModel):
    headline: str = Field(min_length=1, max_length=90)
    description: str = Field(default="", max_length=1200)
    caption: str = Field(min_length=1, max_length=25000)
    hashtags: str = Field(default="", max_length=200)


@router.post("/studio/stories", status_code=201)
def create_manual(body: ManualBody, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    story = _run(lambda: service.create_manual(db, user, body.headline, body.description, "", ""))
    _run(lambda: service.edit(db, story, user, {"caption": body.caption, "hashtags": body.hashtags}))
    db.commit()
    return service.admin_payload(db, story, with_history=True)


@router.get("/studio/events")
def studio_events(status: str | None = None, limit: int = 60, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    q = select(StoryEvent)
    if status:
        q = q.where(StoryEvent.status == status)
    rows = db.scalars(q.order_by(StoryEvent.detected_at.desc(), StoryEvent.score.desc()).limit(max(1, min(limit, 200)))).all()
    out = []
    for e in rows:
        f = json.loads(e.facts_json)
        who = (f.get("player") or {}).get("name") or (f.get("team") or {}).get("name") or (f.get("leaders") or [{}])[0].get("name")
        out.append({"id": e.id, "kind": e.kind, "score": e.score, "status": e.status, "reason": e.reason, "story_id": e.story_id,
                    "who": who, "game_id": e.game_id, "date": service.date_label(f.get("date")),
                    "line": f.get("line"), "detected_at": service._iso(e.detected_at)})
    return {"events": out}


@router.post("/studio/events/{event_id}/draft")
def draft_event(event_id: int, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    """Draft one event now, even below the bar or past the daily cap (the admin chose it)."""
    event = db.get(StoryEvent, event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Event not found.")
    if event.status in ("skipped", "stale"):
        event.status = "new"
        db.flush()
    story = service.create_from_event(db, event)
    if story is None:
        raise HTTPException(status_code=409, detail="That event already has a story.")
    db.commit()
    return service.admin_payload(db, story, with_history=True)


@router.post("/studio/scan")
def scan_now(request: Request, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    enforce(request, "studio-scan", limit=10, window_seconds=600, extra=user.id)
    return service.run_detection(db)


@router.get("/studio/config")
def get_config(user: User = Depends(admin_user), db: Session = Depends(get_db)):
    return {"config": config.load(db), "defaults": config.DEFAULTS}


@router.put("/studio/config")
def put_config(body: dict, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    if body.get("writer") not in (None, "auto", "anthropic", "openai", "template"):
        raise HTTPException(status_code=422, detail="Writer is auto, anthropic, openai or template.")
    merged = config.save(db, body)
    db.commit()
    return {"config": merged, "defaults": config.DEFAULTS}


# =========================================================
# Public: Top Stories and story pages
# =========================================================

def _public():
    return select(Story).where(Story.status == service.PUBLIC, Story.archived_at.is_(None))


@router.get("/stories")
def top_stories(limit: int = 8, offset: int = 0, db: Session = Depends(get_db)):
    limit, offset = max(1, min(limit, 30)), max(0, offset)
    featured_first = case((Story.featured_at.is_not(None), 0), else_=1)
    rows = db.scalars(_public().order_by(featured_first, Story.featured_at.desc(), Story.published_at.desc())
                      .offset(offset).limit(limit + 1)).all()
    return {"stories": [service.public_payload(s) for s in rows[:limit]], "more": len(rows) > limit}


@router.get("/stories/{key}")
def story_page(key: str, db: Session = Depends(get_db)):
    q = select(Story).where(Story.status == service.PUBLIC)
    story = db.scalar(q.where(Story.id == int(key)) if key.isdigit() else q.where(Story.slug == key))
    if story is None:
        raise HTTPException(status_code=404, detail="Story not found.")
    out = service.public_payload(story, full=True)
    out["archived"] = story.archived_at is not None
    refs = json.loads(story.refs_json or "{}")
    related = []
    if refs.get("teams") or refs.get("players"):
        for other in db.scalars(_public().where(Story.id != story.id).order_by(Story.published_at.desc()).limit(40)).all():
            o = json.loads(other.refs_json or "{}")
            if set(o.get("teams", [])) & set(refs.get("teams", [])) or {p["id"] for p in o.get("players", [])} & {p["id"] for p in refs.get("players", [])}:
                related.append(service.public_payload(other))
            if len(related) >= 3:
                break
    out["related"] = related
    return out


@router.get("/stories/{story_id}/poster/{version}.jpg")
def public_poster(story_id: int, version: str, db: Session = Depends(get_db)):
    story = db.get(Story, story_id)
    if story is None or story.status != service.PUBLIC or not story.poster or story.poster_version != version:
        raise HTTPException(status_code=404, detail="Not found.")
    return Response(story.poster, media_type="image/jpeg", headers={"Cache-Control": "public, max-age=31536000, immutable"})


# =========================================================
# News sources
# =========================================================

@router.get("/studio/news")
def news_overview(status: str | None = None, limit: int = 60, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    news.ensure_default_sources(db)
    db.commit()
    cfg = config.load(db)
    query = select(NewsItem).order_by(NewsItem.id.desc()).limit(max(1, min(limit, 200)))
    if status:
        query = query.where(NewsItem.status == status)
    return {"enabled": cfg["news"]["enabled"], "reader": xclient.status(db)["news_reader"],
            "sources": [news.source_payload(s) for s in db.scalars(select(NewsSource).order_by(NewsSource.id)).all()],
            "items": [news.item_payload(i) for i in db.scalars(query).all()]}


class SourceBody(StrictModel):
    handle: str = Field(pattern=r"^@?[A-Za-z0-9_]{1,15}$")
    name: str = Field(min_length=2, max_length=80)


@router.post("/studio/news/sources", status_code=201)
def add_source(body: SourceBody, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    handle = body.handle.lstrip("@")
    if db.scalar(select(NewsSource.id).where(NewsSource.platform == "x", func.lower(NewsSource.handle) == handle.lower())):
        raise HTTPException(status_code=409, detail="That source is already on the list.")
    source = NewsSource(platform="x", handle=handle, name=body.name.strip(), enabled=False)
    db.add(source)
    db.commit()
    return news.source_payload(source)


class SourceEdit(StrictModel):
    enabled: bool | None = None
    poll_minutes: int | None = Field(default=None, ge=5, le=240)


@router.patch("/studio/news/sources/{source_id}")
def edit_source(source_id: int, body: SourceEdit, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    source = db.get(NewsSource, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="Source not found.")
    if body.enabled is not None:
        source.enabled = body.enabled
    if body.poll_minutes is not None:
        source.poll_minutes = body.poll_minutes
    db.commit()
    return news.source_payload(source)


@router.post("/studio/news/poll")
def poll_now(request: Request, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    enforce(request, "studio-news-poll", limit=6, window_seconds=600, extra=user.id)
    cfg = config.load(db)
    if not cfg["news"]["enabled"]:
        raise HTTPException(status_code=409, detail="Turn on news sources in Settings first.")
    result = news.poll(db, cfg)
    drafted = service.draft_pending(db, cfg)
    db.commit()
    return {**result, "drafted": drafted}


@router.post("/studio/stories/{story_id}/review/{index}/resolve")
def resolve_flag(story_id: int, index: int, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    story = _story_or_404(db, story_id)
    flags = json.loads(story.review_json or "[]")
    if not 0 <= index < len(flags):
        raise HTTPException(status_code=404, detail="No such review note.")
    flags[index]["resolved"] = True
    flags[index]["resolved_by"] = user.id
    story.review_json = json.dumps(flags)
    service.log(db, story.id, "review_resolved", user.id, "review", None, flags[index]["text"][:200])
    db.commit()
    return service.admin_payload(db, story, with_history=True)


class ThreadBody(StrictModel):
    mode: str = Field(pattern=r"^(reply|standalone)$")


@router.post("/studio/stories/{story_id}/thread")
def set_thread(story_id: int, body: ThreadBody, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    story = _story_or_404(db, story_id)
    try:
        service.set_thread_mode(db, story, user, body.mode)
    except service.StudioError as error:
        raise HTTPException(status_code=error.status, detail=str(error))
    db.commit()
    return service.admin_payload(db, story, with_history=True)
