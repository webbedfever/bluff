"""
Game updates: the "Receive Updates" bell on a game card.

Three separate parts, so push notifications can be added later without
touching detection or subscriptions:

1. Subscriptions: who wants updates for which game (GameSubscription).
2. Detection: reads the games Bluff already refreshes every few seconds
   (no extra ESPN requests) and records each moment once in
   GameUpdateEvent: end of the 1st, halftime, end of the 3rd, each
   overtime starting, and the final. The database's unique key on
   (game, event) is what guarantees nobody gets the same update twice,
   however often the cache refreshes or the server restarts.
3. Delivery: one GameUpdateDelivery row per person, event and channel,
   sent by a channel object. Only email exists today; a push channel would
   be one more entry in CHANNELS.

A moment that was missed (the server was asleep, say) is recorded but not
sent, so nobody gets a stale "End of the 1st" email during the 3rd quarter.
"""

import html
import os
import re
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import email_service
import game_data
from accounts import StrictModel, current_user, iso
from db import get_db
from models import GameSubscription, GameUpdateDelivery, GameUpdateEvent, User, utcnow
from rate_limit import enforce

router = APIRouter(prefix="/api", tags=["game updates"])

MAX_ACTIVE_SUBSCRIPTIONS = 30
# Deliveries older than this are dropped rather than sent late.
STALE_AFTER = timedelta(minutes=20)
MAX_ATTEMPTS = 3
# Brevo's free plan sends 300 emails a day; leave room for account emails.
DAILY_EMAIL_CAP = int(os.getenv("GAME_UPDATE_DAILY_EMAIL_CAP", "250"))
# A final is only announced if tipoff was this recent (no next-morning emails).
FINAL_FRESH_FOR = timedelta(hours=6)


# =========================================================
# Subscriptions API
# =========================================================

class UpdatesBody(StrictModel):
    on: bool


def _parse_start(value):
    try:
        start = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return start.astimezone(timezone.utc).replace(tzinfo=None) if start.tzinfo else start


@router.get("/game-updates")
def my_game_updates(user: User = Depends(current_user), db: Session = Depends(get_db)):
    ids = db.scalars(select(GameSubscription.espn_game_id).where(GameSubscription.user_id == user.id)).all()
    return {"games": sorted(set(ids)), "email": user.email, "verified": user.email_verified_at is not None}


@router.put("/games/{game_id}/updates")
def set_game_updates(game_id: str, body: UpdatesBody, request: Request,
                     user: User = Depends(current_user), db: Session = Depends(get_db)):
    enforce(request, "game-updates", limit=40, window_seconds=60, extra=user.id)
    game_id = str(game_id)[:20]
    existing = db.scalar(select(GameSubscription).where(
        GameSubscription.user_id == user.id, GameSubscription.espn_game_id == game_id
    ))

    if not body.on:
        if existing is not None:
            db.delete(existing)
            db.commit()
        return {"espn_game_id": game_id, "on": False}

    if user.email_verified_at is None:
        raise HTTPException(status_code=403, detail="Verify your email to get game updates.")
    game = game_data.find_game(game_id)
    if game is None:
        raise HTTPException(status_code=404, detail="That game isn't on the current schedule.")
    if str(game.get("status_state")) == "final" or game.get("postponed"):
        raise HTTPException(status_code=409, detail="This game is over, so there are no more updates.")
    if existing is not None:
        return {"espn_game_id": game_id, "on": True}

    count = db.scalar(select(func.count()).select_from(GameSubscription).where(GameSubscription.user_id == user.id))
    if (count or 0) >= MAX_ACTIVE_SUBSCRIPTIONS:
        raise HTTPException(status_code=409, detail=f"You can follow up to {MAX_ACTIVE_SUBSCRIPTIONS} games at once.")

    db.add(GameSubscription(user_id=user.id, espn_game_id=game_id))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()   # a double-click: already on
    return {"espn_game_id": game_id, "on": True}


# =========================================================
# Detection
# =========================================================

CLOCK = re.compile(r"^(?:(\d{1,2}):)?(\d{1,2})(?:\.\d+)?$")


def seconds_left(clock):
    match = CLOCK.match(str(clock or "").strip())
    if not match:
        return None
    return int(match.group(1) or 0) * 60 + int(match.group(2))


def _sum(scores, periods):
    return sum(scores[:periods]) if len(scores) >= periods else None


def events_for(game, now=None):
    """
    The events this game's current state shows, as (event_key, home, away, deliver).
    Calling it again with the same state returns the same events: recording
    is idempotent, so that's harmless.
    """

    now = now or utcnow()
    state = str(game.get("status_state") or "")
    period = int(game.get("period") or 0)
    clock = str(game.get("time") or "")
    home_lines = list(game.get("home_linescores") or [])
    away_lines = list(game.get("visitor_linescores") or [])
    home_total = int(game.get("home_team_score") or 0)
    away_total = int(game.get("visitor_team_score") or 0)

    def score_after(periods):
        home, away = _sum(home_lines, periods), _sum(away_lines, periods)
        if home is None or away is None:
            return home_total, away_total
        return home, away

    found = []

    if state == "final":
        start = _parse_start(game.get("scheduled_start"))
        fresh = start is not None and now - start <= FINAL_FRESH_FOR
        found.append(("final", home_total, away_total, fresh))
        return found

    if state != "in_progress" or period < 1:
        return found

    at_break = clock in ("End of Period", "Halftime")
    left = seconds_left(clock)

    # Quarter ends (1st, halftime, 3rd)
    for quarter in (1, 2, 3):
        if at_break and period == quarter:
            found.append((f"end_q{quarter}", *score_after(quarter), True))
        elif period > quarter:
            # Noticed after the break: send only early in the very next quarter.
            early = period == quarter + 1 and left is not None and left >= 9 * 60
            found.append((f"end_q{quarter}", *score_after(quarter), early))

    # Overtime starting (period 5 is the 1st overtime)
    for ot_period in range(5, period + 1):
        number = ot_period - 4
        early = ot_period == period and not at_break and left is not None and left >= 3 * 60
        found.append((f"ot{number}_start", *score_after(ot_period - 1), early))

    return found


_recorded = set()   # (game_id, event_key) already in the database: skips needless inserts


def record_events(db, games, now=None):
    """Record new events for games someone is following. Returns the new events."""

    candidates = [g for g in games if str(g.get("status_state")) in ("in_progress", "final")]
    if not candidates:
        return []
    ids = [str(g["id"]) for g in candidates]
    followed = set(db.scalars(
        select(GameSubscription.espn_game_id).where(GameSubscription.espn_game_id.in_(ids)).distinct()
    ).all())
    if not followed:
        return []

    created = []
    for game in candidates:
        game_id = str(game["id"])
        if game_id not in followed:
            continue
        for key, home, away, deliver in events_for(game, now):
            if (game_id, key) in _recorded:
                continue
            exists = db.scalar(select(GameUpdateEvent.id).where(
                GameUpdateEvent.espn_game_id == game_id, GameUpdateEvent.event_key == key
            ))
            if exists:
                _recorded.add((game_id, key))
                continue
            event = GameUpdateEvent(
                espn_game_id=game_id, event_key=key,
                home_abbr=game.get("home_abbreviation") or "", away_abbr=game.get("visitor_abbreviation") or "",
                home_name=game.get("home_team") or "", away_name=game.get("visitor_team") or "",
                home_score=home, away_score=away, deliver=deliver,
            )
            db.add(event)
            try:
                db.flush()
            except IntegrityError:
                db.rollback()   # another process recorded it first
                _recorded.add((game_id, key))
                continue
            if deliver:
                _queue(db, event)
            db.commit()
            _recorded.add((game_id, key))
            created.append(event)

        if str(game.get("status_state")) == "final":
            # The game is over: nothing more to send, so stop following it.
            db.query(GameSubscription).filter(GameSubscription.espn_game_id == game_id).delete()
            db.commit()
    return created


def _queue(db, event):
    rows = db.execute(
        select(User.id)
        .join(GameSubscription, GameSubscription.user_id == User.id)
        .where(GameSubscription.espn_game_id == event.espn_game_id, User.email_verified_at.is_not(None))
    ).all()
    for (user_id,) in rows:
        for channel in CHANNELS:
            db.add(GameUpdateDelivery(event_id=event.id, user_id=user_id, channel=channel))


# =========================================================
# Delivery
# =========================================================

class ChannelError(Exception):
    pass


ORDINAL = {1: "1st", 2: "2nd", 3: "3rd"}


def nickname(name, abbr):
    words = str(name or "").split()
    if not words:
        return abbr
    return " ".join(words[-2:]) if words[-1] in ("Blazers",) else words[-1]


def describe(event):
    """(subject, headline, sentence) for an event."""

    home = nickname(event.home_name, event.home_abbr)
    away = nickname(event.away_name, event.away_abbr)
    score = f"{event.away_abbr} {event.away_score}, {event.home_abbr} {event.home_score}"

    def lead_text():
        if event.home_score == event.away_score:
            return f"The {away} and {home} are tied at {event.home_score}."
        leader, trailer = (home, away) if event.home_score > event.away_score else (away, home)
        hi, lo = max(event.home_score, event.away_score), min(event.home_score, event.away_score)
        return f"The {leader} lead the {trailer} {hi}–{lo}."

    key = event.event_key
    if key == "end_q2":
        return f"Halftime: {score}", "Halftime", lead_text()
    if key.startswith("end_q"):
        q = int(key[-1])
        return f"End of the {ORDINAL[q]}: {score}", f"End of the {ORDINAL[q]} quarter", lead_text()
    if key.startswith("ot"):
        number = int(key[2:].split("_")[0])
        label = "Overtime" if number == 1 else f"{ORDINAL.get(number, f'{number}th')} overtime"
        tied = f"tied at {event.home_score}" if event.home_score == event.away_score else score
        return f"{label}: {score}", f"{label} is underway", f"{'Regulation' if number == 1 else 'The last overtime'} ended {tied}."
    # final
    if event.home_score == event.away_score:
        sentence = f"The game ended {event.home_score}–{event.away_score}."
    else:
        winner, loser = (home, away) if event.home_score > event.away_score else (away, home)
        hi, lo = max(event.home_score, event.away_score), min(event.home_score, event.away_score)
        sentence = f"The {winner} beat the {loser} {hi}–{lo}."
    return f"Final: {score}", "Final", sentence


def build_email(user, event):
    subject, headline, sentence = describe(event)
    link = email_service._link(email_service.frontend_url(), f"scores/{event.espn_game_id}")
    title = f"{event.away_abbr} @ {event.home_abbr} · {headline}"
    footer = "You're getting this because you turned on updates for this game in Bluff. Tap the bell on the game card to turn them off."
    text = f"{headline}\n\n{event.away_abbr} {event.away_score}\n{event.home_abbr} {event.home_score}\n\n{sentence}\n\nFollow it on Bluff: {link}\n\n{footer}"
    html_body = email_service._wrap(
        title,
        [
            f'<span style="font-size:28px;font-weight:800;color:#fff">{html.escape(event.away_abbr)} {event.away_score}'
            f' <span style="color:#6a6a6a">–</span> {event.home_score} {html.escape(event.home_abbr)}</span>',
            html.escape(sentence),
        ],
        "Open the game in Bluff", link,
    ) + f'<p style="text-align:center;color:#6a6a6a;font-family:Arial,sans-serif;font-size:12px">{html.escape(footer)}</p>'
    return email_service.EmailMessage(to=user.email, subject=f"Bluff · {subject}", text=text, html=html_body)


class EmailChannel:
    name = "email"

    def send(self, user, event):
        if not email_service.send_email(build_email(user, event)):
            raise ChannelError("email provider refused the message")


# Channels people get game updates on. A push channel goes here later.
CHANNELS = {"email": EmailChannel()}


def sent_today(db, channel):
    day_start = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    return db.scalar(select(func.count()).select_from(GameUpdateDelivery).where(
        GameUpdateDelivery.channel == channel, GameUpdateDelivery.status == "sent",
        GameUpdateDelivery.sent_at >= day_start,
    )) or 0


def dispatch(db, limit=50):
    """Send pending deliveries. Each row is claimed first, so it's sent once."""

    now = utcnow()
    pending = db.execute(
        select(GameUpdateDelivery, GameUpdateEvent)
        .join(GameUpdateEvent, GameUpdateEvent.id == GameUpdateDelivery.event_id)
        .where(GameUpdateDelivery.status == "pending")
        .order_by(GameUpdateDelivery.id).limit(limit)
    ).all()
    sent = 0
    budget = {name: DAILY_EMAIL_CAP - sent_today(db, name) if name == "email" else 10**9 for name in CHANNELS}

    for delivery, event in pending:
        if now - event.created_at > STALE_AFTER:
            db.execute(update(GameUpdateDelivery).where(GameUpdateDelivery.id == delivery.id,
                       GameUpdateDelivery.status == "pending").values(status="skipped", error="too late to send"))
            db.commit()
            continue
        if budget.get(delivery.channel, 0) <= 0:
            db.execute(update(GameUpdateDelivery).where(GameUpdateDelivery.id == delivery.id,
                       GameUpdateDelivery.status == "pending").values(status="skipped", error="daily email limit reached"))
            db.commit()
            continue

        claimed = db.execute(
            update(GameUpdateDelivery)
            .where(GameUpdateDelivery.id == delivery.id, GameUpdateDelivery.status == "pending")
            .values(status="sending", attempts=GameUpdateDelivery.attempts + 1)
        )
        db.commit()
        if claimed.rowcount != 1:
            continue

        user = db.get(User, delivery.user_id)
        channel = CHANNELS.get(delivery.channel)
        try:
            if user is None or channel is None:
                raise ChannelError("no recipient or channel")
            channel.send(user, event)
        except Exception as error:  # noqa: BLE001
            attempts = db.scalar(select(GameUpdateDelivery.attempts).where(GameUpdateDelivery.id == delivery.id)) or 0
            db.execute(update(GameUpdateDelivery).where(GameUpdateDelivery.id == delivery.id).values(
                status="failed" if attempts >= MAX_ATTEMPTS else "pending", error=str(error)[:200]))
            db.commit()
            continue

        db.execute(update(GameUpdateDelivery).where(GameUpdateDelivery.id == delivery.id).values(
            status="sent", sent_at=utcnow(), error=None))
        db.commit()
        budget[delivery.channel] = budget.get(delivery.channel, 0) - 1
        sent += 1
    return sent


def process(games, session_factory):
    """One pass: record new events, then send what's pending."""

    with session_factory() as db:
        record_events(db, games)
    with session_factory() as db:
        # A crash mid-send leaves a row in "sending". It may already have gone
        # out, so it's marked failed rather than sent again (no duplicates).
        db.execute(update(GameUpdateDelivery).where(
            GameUpdateDelivery.status == "sending",
            GameUpdateDelivery.created_at <= utcnow() - timedelta(minutes=5),
        ).values(status="failed", error="interrupted while sending"))
        db.commit()
        return dispatch(db)


def reset_memory():
    """For tests."""
    _recorded.clear()


__all__ = ["router", "process", "events_for", "record_events", "dispatch", "CHANNELS", "iso"]
