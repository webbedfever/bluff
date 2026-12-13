"""
Groups, live drafts and bets.

Everything that decides the outcome lives here, on the server:
membership, the leader's permissions, the random draft order, whose
turn it is, the 60-second pick clock, which outcomes are still open,
wager limits and balances. The browser only displays this state.
"""

import json
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import credits
import game_data
from accounts import iso, notify, verified_user
from db import SessionLocal, get_db
from models import (
    DraftOptOut,
    SoloBet,
    MAX_GROUP_MEMBERS,
    AuthSession,
    Draft,
    DraftPick,
    DraftPreselect,
    Group,
    GroupEvent,
    GroupMember,
    GroupSchedule,
    Notification,
    User,
    utcnow,
)
from rate_limit import enforce
from realtime import hub
from security import hash_token

PICK_SECONDS = 60
MAX_ROUNDS = 5
MAX_GROUPS_PER_USER = 10
PICK_WINDOW_OPENS = timedelta(hours=4)
PICK_WINDOW_CLOSES = timedelta(minutes=3)
CODE_ALPHABET = "0123456789ABCDEF"

router = APIRouter(prefix="/api")
_random = secrets.SystemRandom()


# =========================================================
# Request bodies
# =========================================================

class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateGroupBody(StrictModel):
    name: str = Field(min_length=1, max_length=40)


class JoinGroupBody(StrictModel):
    code: str = Field(min_length=8, max_length=12)


class StartDraftBody(StrictModel):
    # Optional: defaults to the game the leader scheduled.
    espn_game_id: str | None = Field(default=None, min_length=1, max_length=20)
    rounds: int = Field(ge=1, le=MAX_ROUNDS)


class ScheduleBody(StrictModel):
    espn_game_id: str = Field(min_length=1, max_length=20)


class PickBody(StrictModel):
    kind: str = Field(pattern="^(prop|moneyline)$")
    wager: int
    player_id: str | None = Field(default=None, max_length=64)
    market: str | None = Field(default=None, max_length=30)
    side: str | None = Field(default=None, max_length=10)
    team_abbr: str | None = Field(default=None, max_length=5)
    # What the player saw. If the line or odds moved, the pick is refused
    # so nobody bets at a price they didn't agree to.
    expected_line: float | None = None
    expected_odds: int | None = None


# =========================================================
# Helpers
# =========================================================

def new_group_code():
    """XXXX-XXXX with uppercase hexadecimal characters, from a secure source."""
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


def normalize_code(code):
    cleaned = "".join(ch for ch in code.upper() if ch in CODE_ALPHABET)
    if len(cleaned) != 8:
        return None
    return f"{cleaned[:4]}-{cleaned[4:]}"


def parse_start(value):
    """ESPN's "2026-12-05T00:30Z" to a naive UTC datetime."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def window_close(draft_or_start):
    start = draft_or_start.game_start if isinstance(draft_or_start, Draft) else draft_or_start
    return start + PICK_WINDOW_CLOSES


def event(db, group_id, kind, text, user_id=None):
    db.add(GroupEvent(group_id=group_id, kind=kind, text=text[:300], user_id=user_id))


# A draft is a game between friends: solo picks live in Predictions instead.
MIN_DRAFT_MEMBERS = 2
NEED_MEMBERS = "Invite at least one friend before scheduling a draft. Solo picks are in Predictions."


def require_enough_members(db, group_id):
    if len(member_ids(db, group_id)) < MIN_DRAFT_MEMBERS:
        raise HTTPException(status_code=409, detail=NEED_MEMBERS)


def member_ids(db, group_id):
    return db.scalars(
        select(GroupMember.user_id).where(GroupMember.group_id == group_id).order_by(GroupMember.joined_at, GroupMember.id)
    ).all()


def require_member(db, group_id, user):
    group = db.get(Group, group_id)
    if group is None or not db.scalar(
        select(GroupMember.id).where(GroupMember.group_id == group_id, GroupMember.user_id == user.id)
    ):
        raise HTTPException(status_code=404, detail="Group not found, or you're not a member.")
    return group


def usernames(db, ids, viewer_id=None):
    """
    {user_id: name}. With a viewer, the name that viewer sees: their private
    nickname for the person, else the person's display name, else the username.
    """
    ids = {i for i in ids if i}
    if not ids:
        return {}
    if viewer_id:
        import social
        return social.labels(db, viewer_id, ids)
    return dict(db.execute(select(User.id, User.username).where(User.id.in_(ids))).all())


def draft_order(draft):
    return json.loads(draft.order_json)


def total_picks(draft):
    return draft.rounds * len(draft_order(draft))


def picker_for(draft, pick_number):
    """Snake order: forward in odd rounds, reversed in even rounds."""
    order = draft_order(draft)
    size = len(order)
    index = (pick_number - 1) % size
    round_number = (pick_number - 1) // size + 1
    return order[index] if round_number % 2 == 1 else order[size - 1 - index]


TWO_WORD_NICKNAMES = ("Trail Blazers",)


def nickname(team_name, fallback=""):
    """'San Antonio Spurs' → 'Spurs', 'Portland Trail Blazers' → 'Trail Blazers'."""
    name = str(team_name or "").strip()
    for two in TWO_WORD_NICKNAMES:
        if name.endswith(two):
            return two
    return name.split()[-1] if name else fallback


def medal_for(place, size):
    """
    Medal rules (place is 1-based, size = members in the group):
    gold for 1st; silver for 2nd only with 3+ members; bronze for 3rd only with 4+.
    """
    if place == 1:
        return "gold"
    if place == 2 and size >= 3:
        return "silver"
    if place == 3 and size >= 4:
        return "bronze"
    return None


def standings(board, members):
    """
    Rank members: net credits, then wins, then fewer losses, then who joined first.
    The last tiebreak makes every place unique, so medals never exceed the rules.
    members: [(user_id, joined_at, username)] in any order.
    Returns {user_id: (place, medal)}.
    """
    def key(row):
        uid, joined, username = row
        b = board.get(uid, {})
        return (-b.get("net", 0), -b.get("wins", 0), b.get("losses", 0), joined, username.lower())

    ordered = sorted(members, key=key)
    size = len(ordered)
    return {row[0]: (i + 1, medal_for(i + 1, size)) for i, row in enumerate(ordered)}


def opted_out_ids(db, group_id, espn_game_id):
    return set(db.scalars(select(DraftOptOut.user_id).where(
        DraftOptOut.group_id == group_id, DraftOptOut.espn_game_id == str(espn_game_id)
    )).all())


def schedule_payload(schedule, opted_out=(), member_count=0):
    if schedule is None:
        return None
    now = utcnow()
    opens = schedule.game_start - PICK_WINDOW_OPENS
    closes = schedule.game_start + PICK_WINDOW_CLOSES
    state = "upcoming" if now < opens else "open" if now <= closes else "closed"
    return {
        "espn_game_id": schedule.espn_game_id,
        "home_abbr": schedule.home_abbr, "away_abbr": schedule.away_abbr,
        "home_name": schedule.home_name, "away_name": schedule.away_name,
        "start": iso(schedule.game_start),
        "picks_open": iso(opens),
        "picks_close": iso(closes),
        "window": state,
        "scheduled_by": schedule.scheduled_by,
        "scheduled_at": iso(schedule.scheduled_at),
        # Members sitting this draft out (they stay in the group).
        "opted_out": sorted(opted_out),
        "participants": max(0, member_count - len(opted_out)),
    }


def outcome_key(kind, player_id=None, market=None, side=None, team_abbr=None):
    if kind == "moneyline":
        return f"ml:{team_abbr}"
    return f"prop:{player_id}:{market}:{side}"


# =========================================================
# Draft engine
# =========================================================

class TurnTaken(Exception):
    pass


def finish_draft(db, draft, reason):
    now = utcnow()
    result = db.execute(
        update(Draft)
        .where(Draft.id == draft.id, Draft.status == "active")
        .values(status="completed", ended_reason=reason, ended_at=now, turn_deadline=None)
    )
    if result.rowcount != 1:
        return False
    db.execute(
        update(Group)
        .where(Group.id == draft.group_id, Group.active_draft_id == draft.id)
        .values(active_draft_id=None)
    )
    text = {
        "finished": "The draft is complete. Bets settle after the final buzzer.",
        "game_started": "Tipoff: the draft closed with the picks made so far.",
        "ended_by_leader": "The leader ended the draft.",
        "everyone_left": "The draft ended because everyone left the group.",
    }.get(reason, "The draft ended.")
    event(db, draft.group_id, "draft_ended", text)
    return True


def take_turn(db, draft, pick_number, row):
    """
    Record the action for one turn and move the clock to the next turn.
    The unique (draft, pick_number) constraint plus the conditional UPDATE
    guarantee one action per turn, even with simultaneous requests.
    """

    db.add(row)
    try:
        db.flush()
    except IntegrityError as error:
        db.rollback()
        raise TurnTaken() from error

    now = utcnow()
    result = db.execute(
        update(Draft)
        .where(Draft.id == draft.id, Draft.status == "active", Draft.current_pick == pick_number)
        .values(current_pick=pick_number + 1, turn_deadline=now + timedelta(seconds=PICK_SECONDS))
    )
    wake_draft_clock()
    if result.rowcount != 1:
        db.rollback()
        raise TurnTaken()

    db.refresh(draft)
    if draft.current_pick > total_picks(draft):
        finish_draft(db, draft, "finished")


def skip_row(draft, pick_number, user_id, reason):
    return DraftPick(
        draft_id=draft.id, group_id=draft.group_id, user_id=user_id,
        pick_number=pick_number, kind="skip", espn_game_id=draft.espn_game_id,
        status="skipped", skip_reason=reason, wager=0, game_start=draft.game_start,
    )


def advance(db, draft, now=None):
    """
    Bring a draft up to date: expire turns whose 60 seconds ran out, skip
    members who left, and close the draft at tipoff. Commits if anything
    changed. Returns True when the draft changed.
    """

    changed = False
    for _ in range(60):  # never loops forever
        db.refresh(draft)
        if draft.status != "active":
            break
        now = utcnow()

        if draft.current_pick > total_picks(draft):
            changed |= finish_draft(db, draft, "finished")
            break
        if now > window_close(draft):
            changed |= finish_draft(db, draft, "game_started")
            break

        number = draft.current_pick
        picker = picker_for(draft, number)
        still_member = db.scalar(
            select(GroupMember.id).where(GroupMember.group_id == draft.group_id, GroupMember.user_id == picker)
        )

        if still_member:
            pre = db.scalar(select(DraftPreselect).where(DraftPreselect.draft_id == draft.id,
                                                         DraftPreselect.user_id == picker))
            if pre is not None:
                if auto_pick(db, draft, number, picker, pre):
                    changed = True
                    continue        # drafted: look at the next turn
                changed = True      # cleared: they pick on the clock as usual

        if not still_member:
            reason = "left"
        elif draft.turn_deadline is not None and draft.turn_deadline <= now:
            reason = "expired"
        else:
            break

        try:
            take_turn(db, draft, number, skip_row(draft, number, picker, reason))
            if reason == "expired":
                name = usernames(db, [picker]).get(picker, "A member")
                event(db, draft.group_id, "pick_expired", f"{name}'s time ran out on pick {number}. Turn skipped.", picker)
            db.commit()
            changed = True
        except TurnTaken:
            db.rollback()
            changed = True   # someone else moved the draft forward; re-read it
    if not changed:
        db.rollback()
    return changed


# The draft clock runs every second, but only asks the database when a draft could be due: it remembers
# the next deadline of the active drafts, and anything in this process that starts a draft or moves a
# turn wakes it (wake_draft_clock). With no active draft it stays out of the database entirely, so Neon
# can sleep. While people are using the site it also re-checks once a minute, as a safety net.
_clock = {"next": 0.0, "checked": 0.0, "watch_until": 0.0}


def wake_draft_clock():
    """A draft started or a turn moved. Called before the change commits, so the clock keeps
    looking every second for the next 10 seconds rather than once."""
    import time as _time
    _clock["next"] = 0.0
    _clock["watch_until"] = _time.time() + 10


def advance_due_drafts(session_factory=SessionLocal, gated=False):
    """Called every second by main.py: resolves expired turns and tipoffs."""

    import time as _time
    import db_quiet

    if gated:
        now_ts = _time.time()
        safety = db_quiet.user_recent() and now_ts - _clock["checked"] >= 60
        if now_ts < _clock["next"] and not safety:
            return []
    now = utcnow()
    touched = []
    with session_factory() as db:
        drafts = db.scalars(
            select(Draft).where(
                Draft.status == "active",
                (Draft.turn_deadline <= now) | (Draft.game_start <= now - PICK_WINDOW_CLOSES),
            )
        ).all()
        for draft in drafts:
            try:
                if advance(db, draft):
                    touched.append(draft.group_id)
            except Exception as error:  # noqa: BLE001  try again next second
                db.rollback()
                print(f"Bluff: draft clock error for draft {draft.id}: {error}")
        if gated:
            deadline, start = db.execute(
                select(func.min(Draft.turn_deadline), func.min(Draft.game_start)).where(Draft.status == "active")
            ).one()
            moments = [m for m in (deadline, start + PICK_WINDOW_CLOSES if start else None) if m is not None]
            if (drafts and not touched) or _time.time() < _clock["watch_until"]:
                _clock["next"] = _time.time() + 1           # just woken, or an error: look again next second
            elif moments:
                due = min(moments).replace(tzinfo=timezone.utc).timestamp()
                _clock["next"] = max(_time.time() + 1, due)
            else:
                _clock["next"] = float("inf")               # no active draft: nothing to watch until one starts
            _clock["checked"] = _time.time()
    for group_id in touched:
        hub.notify(group_id, "turn")
    return touched


# =========================================================
# Live odds lookups (server-side; the browser's copy is never trusted)
# =========================================================

def _props_entry(espn_game_id):
    try:
        return game_data.props_for_game(espn_game_id)
    except Exception as error:  # noqa: BLE001  PropLine or network trouble
        print(f"Bluff: could not load lines for game {espn_game_id}: {error}")
        raise HTTPException(status_code=503, detail="Couldn't load betting lines right now. Try again in a moment.")


def _valid_odds(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if float(value) != int(value):
        return None
    value = int(value)
    return value if abs(value) >= 100 else None


def market_outcome(player, market, side):
    """The sportsbook outcome for one side, matching what the Groups screen shows."""

    outcomes = [
        o for o in (player.get("props") or {}).get(market) or []
        if isinstance(o, dict) and o.get("sportsbook_key") == "draftkings"
        and isinstance(o.get("line"), (int, float)) and not isinstance(o.get("line"), bool)
    ]
    overs = [o for o in outcomes if str(o.get("side", "")).lower() == "over"]
    unders = [o for o in outcomes if str(o.get("side", "")).lower() == "under"]
    over = overs[0] if overs else None
    if side == "over":
        return over
    if over:
        same = [o for o in unders if o.get("line") == over.get("line")]
        if same:
            return same[0]
    return unders[0] if unders else None


def line_text(value):
    text = f"{float(value):.2f}".rstrip("0").rstrip(".")
    return text


def has_any_line(entry):
    if not entry:
        return False
    if any(_valid_odds(m.get("odds")) for m in entry.get("moneyline") or []):
        return True
    for player in entry.get("players") or []:
        for market in game_data.PROP_MARKETS:
            for side in ("over", "under"):
                outcome = market_outcome(player, market, side)
                if outcome and _valid_odds(outcome.get("odds")):
                    return True
    return False


def resolve_pick(draft, body):
    """Validate the requested outcome against the current lines (never the browser's copy)."""

    entry = _props_entry(draft.espn_game_id)
    if not entry:
        raise HTTPException(status_code=409, detail="Lines for this game aren't available right now.")

    if body.kind == "moneyline":
        team = str(body.team_abbr or "").upper()
        if team not in (draft.home_abbr, draft.away_abbr):
            raise HTTPException(status_code=422, detail="Pick one of the two teams in this game.")
        option = next((m for m in entry.get("moneyline") or [] if m.get("team_abbr") == team), None)
        odds = _valid_odds(option.get("odds")) if option else None
        if odds is None:
            raise HTTPException(status_code=409, detail="There's no moneyline for that team right now.")
        if body.expected_odds is not None and body.expected_odds != odds:
            raise HTTPException(status_code=409, detail={
                "message": f"The odds moved to {odds:+d}. Review and confirm again.",
                "code": "odds_changed", "odds": odds,
            })
        name = draft.home_name if team == draft.home_abbr else draft.away_name
        return {
            "kind": "moneyline", "team_abbr": team, "player_name": name,
            "odds": odds, "line": None, "market": "moneyline", "side": None,
            "player_id": None, "espn_athlete_id": None,
            "outcome_key": outcome_key("moneyline", team_abbr=team),
        }

    market = body.market
    side = str(body.side or "").lower()
    if market not in game_data.PROP_MARKETS:
        raise HTTPException(status_code=422, detail="That stat isn't available to draft.")
    if side not in ("over", "under"):
        raise HTTPException(status_code=422, detail="Choose Over or Under.")

    player = next(
        (p for p in entry.get("players") or [] if str(p.get("player_id")) == str(body.player_id)), None
    )
    if player is None:
        raise HTTPException(status_code=409, detail="That player isn't eligible for this game right now.")

    outcome = market_outcome(player, market, side)
    odds = _valid_odds(outcome.get("odds")) if outcome else None
    if odds is None:
        raise HTTPException(status_code=409, detail="There's no line for that pick right now.")

    line = float(outcome["line"])
    moved = (
        (body.expected_line is not None and abs(body.expected_line - line) > 1e-9)
        or (body.expected_odds is not None and body.expected_odds != odds)
    )
    if moved:
        raise HTTPException(status_code=409, detail={
            "message": f"The line moved to {side.title()} {line_text(line)} at {odds:+d}. Review and confirm again.",
            "code": "odds_changed", "line": line, "odds": odds,
        })

    return {
        "kind": "prop", "player_id": str(player["player_id"]), "player_name": player.get("player_name"),
        "espn_athlete_id": str(player.get("espn_athlete_id") or "") or None,
        "team_abbr": player.get("team_abbr"), "market": market, "side": side,
        "line": line_text(line), "odds": odds,
        "outcome_key": outcome_key("prop", player_id=player["player_id"], market=market, side=side),
    }


# =========================================================
# State sent to the browser
# =========================================================

def pick_payload(pick, names):
    return {
        "n": pick.pick_number,
        "user_id": pick.user_id,
        "username": names.get(pick.user_id, "Former member"),
        "kind": pick.kind,
        "player_id": pick.player_id,
        "player_name": pick.player_name,
        "espn_athlete_id": pick.espn_athlete_id,
        "team_abbr": pick.team_abbr,
        "market": pick.market,
        "side": pick.side,
        "line": pick.line,
        "odds": pick.odds,
        "wager": pick.wager,
        "status": pick.status,
        "skip_reason": pick.skip_reason,
        "payout": pick.payout,
        "actual": pick.actual_value,
        "outcome_key": pick.outcome_key,
        "created_at": iso(pick.created_at),
    }


def preselect_payload(db, draft, viewer_id):
    """Your own preselected pick (nobody else sees it) and whether it's still available."""
    pre = db.scalar(select(DraftPreselect).where(DraftPreselect.draft_id == draft.id, DraftPreselect.user_id == viewer_id))
    if pre is None:
        return None
    available, reason = preselect_status(db, draft, pre)
    return {"kind": pre.kind, "player_id": pre.player_id, "market": pre.market, "side": pre.side,
            "team_abbr": pre.team_abbr, "label": pre.label, "line": pre.line, "odds": pre.odds,
            "wager": pre.wager, "outcome_key": pre.outcome_key, "available": available, "reason": reason}


def with_live(items, picks, draft):
    """Add what Your Predictions shows for a leg: the game, its state, the quarter and clock,
    and the player's stat (or the score) right now. Read-only, from the cached box score."""

    import slips   # slips imports this module
    from types import SimpleNamespace

    game = game_data.find_game(draft.espn_game_id)
    summaries = {}
    live = game is not None and slips._state(game) == "live"
    for item, pick in zip(items, picks):
        item["game"] = f"{draft.away_abbr} @ {draft.home_abbr}"
        item["game_start"] = iso(pick.game_start or draft.game_start)
        if pick.kind not in ("prop", "moneyline"):
            continue
        state = "final" if pick.status != "pending" else slips._state(game)
        leg = SimpleNamespace(status=pick.status, actual_value=pick.actual_value, espn_game_id=pick.espn_game_id,
                              kind=pick.kind, team_abbr=pick.team_abbr, home_abbr=draft.home_abbr,
                              market=pick.market, espn_athlete_id=pick.espn_athlete_id)
        try:
            actual = slips._live_value(leg, game, summaries)
            fouls = slips._live_fouls(leg, game, summaries)
        except Exception:   # noqa: BLE001  a bad box score never breaks the group page
            actual, fouls = pick.actual_value, None
        item.update({
            "actual": actual,
            "game_state": state,
            "period": game.get("period") if live and state == "live" else None,
            "clock": game.get("time") if live and state == "live" else None,
            "stat": game_data.MARKET_STATS.get(pick.market) if pick.market else None,
            "fouls": fouls,
        })
    return items


def leaderboard(db, group_id, ids):
    rows = db.execute(
        select(DraftPick.user_id, DraftPick.status, func.count(), func.sum(DraftPick.wager), func.sum(DraftPick.payout))
        .where(DraftPick.group_id == group_id, DraftPick.kind.in_(("prop", "moneyline")))
        .group_by(DraftPick.user_id, DraftPick.status)
    ).all()
    stats = {uid: {"wins": 0, "losses": 0, "pushes": 0, "net": 0, "pending": 0, "at_risk": 0} for uid in ids}
    for user_id, status, count, wager_sum, payout_sum in rows:
        if user_id not in stats:
            continue
        entry = stats[user_id]
        wager_sum = int(wager_sum or 0)
        payout_sum = int(payout_sum or 0)
        if status == "pending":
            entry["pending"] += count
            entry["at_risk"] += wager_sum
            continue
        if status == "won":
            entry["wins"] += count
        elif status == "lost":
            entry["losses"] += count
        else:
            entry["pushes"] += count
        entry["net"] += payout_sum - wager_sum
    return stats


def draft_payload(db, draft, viewer_id):
    order = draft_order(draft)
    picks = db.scalars(select(DraftPick).where(DraftPick.draft_id == draft.id).order_by(DraftPick.pick_number)).all()
    claimed = db.execute(
        select(DraftPick.outcome_key, DraftPick.user_id).where(
            DraftPick.group_id == draft.group_id,
            DraftPick.espn_game_id == draft.espn_game_id,
            DraftPick.outcome_key.is_not(None),
        )
    ).all()
    names = usernames(db, set(order) | {p.user_id for p in picks} | {c[1] for c in claimed}, viewer_id)
    total = total_picks(draft)
    active = draft.status == "active"
    current_user = picker_for(draft, draft.current_pick) if active and draft.current_pick <= total else None
    return {
        "id": draft.id,
        "status": draft.status,
        "ended_reason": draft.ended_reason,
        "game": {
            "espn_game_id": draft.espn_game_id,
            "home_abbr": draft.home_abbr, "away_abbr": draft.away_abbr,
            "home_name": draft.home_name, "away_name": draft.away_name,
            "start": iso(draft.game_start),
            "picks_close": iso(window_close(draft)),
        },
        "rounds": draft.rounds,
        "order": [{"user_id": uid, "username": names.get(uid, "Former member")} for uid in order],
        "total_picks": total,
        "current_pick": draft.current_pick if active else None,
        "current_user_id": current_user,
        "your_turn": bool(current_user and current_user == viewer_id),
        "deadline": iso(draft.turn_deadline) if active else None,
        "pick_seconds": PICK_SECONDS,
        "picks": with_live([pick_payload(p, names) for p in picks], picks, draft),
        "your_preselect": preselect_payload(db, draft, viewer_id) if draft.status == "active" else None,
        "claimed": [{"outcome_key": key, "user_id": uid, "username": names.get(uid, "Former member")} for key, uid in claimed],
        "started_at": iso(draft.created_at),
    }


def group_state(db, group, viewer):
    members = db.execute(
        select(GroupMember.user_id, GroupMember.joined_at, User.username)
        .join(User, User.id == GroupMember.user_id)
        .where(GroupMember.group_id == group.id)
        .order_by(GroupMember.joined_at, GroupMember.id)
    ).all()
    ids = [m[0] for m in members]
    online = hub.online_users(group.id) | {viewer.id}
    import social
    shown = social.people(db, viewer.id, ids)
    board = leaderboard(db, group.id, ids)
    ranks = standings(board, members)

    draft = None
    if group.active_draft_id:
        draft = db.get(Draft, group.active_draft_id)
    if draft is None:
        draft = db.scalar(select(Draft).where(Draft.group_id == group.id).order_by(Draft.id.desc()).limit(1))

    events = db.scalars(
        select(GroupEvent).where(GroupEvent.group_id == group.id).order_by(GroupEvent.id.desc()).limit(30)
    ).all()

    return {
        "id": group.id,
        "name": group.name,
        "code": group.code,
        "owner_id": group.owner_id,
        "created_at": iso(group.created_at),
        "max_members": MAX_GROUP_MEMBERS,
        "min_draft_members": MIN_DRAFT_MEMBERS,
        "you": {"id": viewer.id, "username": viewer.username, "balance": viewer.balance,
                "is_owner": group.owner_id == viewer.id},
        "members": [
            {
                "user_id": uid, "username": shown[uid]["name"] if uid in shown else username, "handle": username,
                "nickname": (shown.get(uid) or {}).get("nickname"), "avatar": (shown.get(uid) or {}).get("avatar"),
                "joined_at": iso(joined),
                "role": "Owner" if uid == group.owner_id else "Member",
                "online": uid in online, **board.get(uid, {}),
                "place": ranks[uid][0], "medal": ranks[uid][1],
            }
            for uid, joined, username in members
        ],
        "draft": draft_payload(db, draft, viewer.id) if draft else None,
        "schedule": _schedule_for(db, group.id, len(members)),
        "activity": [
            {"id": e.id, "kind": e.kind, "text": e.text, "user_id": e.user_id, "at": iso(e.created_at)}
            for e in events
        ],
        "limits": {"min_bet": credits.MIN_BET, "max_bet": credits.MAX_BET,
                   "pick_seconds": PICK_SECONDS, "max_rounds": MAX_ROUNDS},
        "markets": list(game_data.PROP_MARKETS),
        "server_time": iso(utcnow()),
        "version": hub.version(group.id),
    }


def load_state(db, group_id, user):
    group = require_member(db, group_id, user)
    if group.active_draft_id:
        draft = db.get(Draft, group.active_draft_id)
        if draft and advance(db, draft):
            hub.notify(group_id, "turn")
        db.refresh(group)
    db.refresh(user)
    hub.touch(group_id, user.id)
    return group_state(db, group, user)


# =========================================================
# Group routes
# =========================================================

def my_group_record(db, group_id, user_id):
    """The viewer's own record in a group: win %, net credits and a per-draft trend (settled picks only)."""

    picks = db.execute(
        select(DraftPick.draft_id, DraftPick.status, DraftPick.wager, DraftPick.payout, DraftPick.settled_at)
        .where(DraftPick.group_id == group_id, DraftPick.user_id == user_id,
               DraftPick.kind.in_(("prop", "moneyline")), DraftPick.status.in_(("won", "lost", "push")))
        .order_by(DraftPick.settled_at, DraftPick.id)
    ).all()
    if not picks:
        return None
    wins = sum(1 for p in picks if p.status == "won")
    losses = sum(1 for p in picks if p.status == "lost")
    per_draft, order = {}, []
    for p in picks:
        if p.draft_id not in per_draft:
            per_draft[p.draft_id] = 0
            order.append(p.draft_id)
        per_draft[p.draft_id] += int(p.payout or 0) - int(p.wager or 0)
    running, trend = 0, []
    for draft_id in order:
        running += per_draft[draft_id]
        trend.append(running)
    trend = trend[-12:]
    return {"wins": wins, "losses": losses, "decided": wins + losses,
            "win_pct": round(100 * wins / (wins + losses), 1) if wins + losses else None,
            "net": sum(per_draft.values()), "drafts": len(order), "trend": trend}


@router.get("/groups")
def my_groups(user: User = Depends(verified_user), db: Session = Depends(get_db)):
    groups = db.scalars(
        select(Group).join(GroupMember, GroupMember.group_id == Group.id)
        .where(GroupMember.user_id == user.id).order_by(GroupMember.joined_at.desc())
    ).all()
    result = []
    for group in groups:
        rows = db.execute(
            select(User.id, User.username, GroupMember.joined_at).join(GroupMember, GroupMember.user_id == User.id)
            .where(GroupMember.group_id == group.id).order_by(GroupMember.joined_at, GroupMember.id)
        ).all()
        board = leaderboard(db, group.id, [r[0] for r in rows])
        ranks = standings(board, [(uid, joined, name) for uid, name, joined in rows])
        last_event = db.scalar(select(func.max(GroupEvent.created_at)).where(GroupEvent.group_id == group.id))
        my_join = next((joined for uid, _, joined in rows if uid == user.id), None)
        last_active = max([t for t in (last_event, my_join) if t is not None], default=None)
        names = usernames(db, [uid for uid, _, _ in rows], user.id) or {uid: name for uid, name, _ in rows}
        draft = db.get(Draft, group.active_draft_id) if group.active_draft_id else None
        live = None
        if draft and draft.status == "active" and draft.current_pick <= total_picks(draft):
            picker = picker_for(draft, draft.current_pick)
            live = {
                "game": f"{draft.away_abbr} @ {draft.home_abbr}",
                "current_username": names.get(picker, "A member"),
                "your_turn": picker == user.id,
            }
        result.append({
            "id": group.id, "name": group.name, "code": group.code,
            "is_owner": group.owner_id == user.id,
            "members": [{"user_id": uid, "username": names.get(uid, name)} for uid, name, _ in rows],
            "member_count": len(rows), "max_members": MAX_GROUP_MEMBERS,
            "draft": live,
            # Ranked best first, with the same medal rules as the group leaderboard.
            "standings": sorted(
                [
                    {"user_id": uid, "username": names.get(uid, name), "place": ranks[uid][0], "medal": ranks[uid][1],
                     **{k: board[uid][k] for k in ("net", "wins", "losses", "pending")}}
                    for uid, name, _ in rows
                ],
                key=lambda m: m["place"],
            ),
            "last_activity_at": iso(last_active),
            "my_record": my_group_record(db, group.id, user.id),
        })
    # Most recently active first (the home page shows the first one).
    result.sort(key=lambda g: g["last_activity_at"] or "", reverse=True)
    return result


@router.post("/groups", status_code=201)
def create_group(body: CreateGroupBody, request: Request, user: User = Depends(verified_user),
                 db: Session = Depends(get_db)):
    enforce(request, "group-create", limit=10, window_seconds=3600, extra=user.id)
    name = " ".join(body.name.split())
    if len(name) < 2:
        raise HTTPException(status_code=422, detail="Group names are 2–40 characters.")

    count = db.scalar(select(func.count()).select_from(GroupMember).where(GroupMember.user_id == user.id))
    if count >= MAX_GROUPS_PER_USER:
        raise HTTPException(status_code=409, detail=f"You can be in up to {MAX_GROUPS_PER_USER} groups.")

    for _ in range(12):
        group = Group(name=name, code=new_group_code(), owner_id=user.id)
        db.add(group)
        try:
            db.flush()
            break
        except IntegrityError:   # code already used (about 1 in 4 billion)
            db.rollback()
    else:
        raise HTTPException(status_code=503, detail="Couldn't create a group code. Try again.")

    db.add(GroupMember(group_id=group.id, user_id=user.id))
    event(db, group.id, "created", f"{user.username} created the group", user.id)
    db.commit()
    return {"id": group.id, "name": group.name, "code": group.code}


@router.post("/groups/join")
def join_group(body: JoinGroupBody, request: Request, user: User = Depends(verified_user),
               db: Session = Depends(get_db)):
    enforce(request, "group-join", limit=20, window_seconds=600)
    code = normalize_code(body.code)
    group = db.scalar(select(Group).where(Group.code == code)) if code else None
    if group is None:
        raise HTTPException(status_code=404, detail="No group has that code. Check it and try again.")

    if db.scalar(select(GroupMember.id).where(GroupMember.group_id == group.id, GroupMember.user_id == user.id)):
        return {"id": group.id, "name": group.name, "code": group.code, "already_member": True}

    count = db.scalar(select(func.count()).select_from(GroupMember).where(GroupMember.user_id == user.id))
    if count >= MAX_GROUPS_PER_USER:
        raise HTTPException(status_code=409, detail=f"You can be in up to {MAX_GROUPS_PER_USER} groups.")

    size = db.scalar(select(func.count()).select_from(GroupMember).where(GroupMember.group_id == group.id))
    if size >= MAX_GROUP_MEMBERS:
        raise HTTPException(status_code=409, detail=f"This group is full ({MAX_GROUP_MEMBERS} members).")

    db.add(GroupMember(group_id=group.id, user_id=user.id))
    if group.owner_id is None:
        group.owner_id = user.id
    event(db, group.id, "joined", f"{user.username} joined the group", user.id)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return {"id": group.id, "name": group.name, "code": group.code, "already_member": True}

    # Two people joining at once could both pass the size check: undo the extra one.
    size = db.scalar(select(func.count()).select_from(GroupMember).where(GroupMember.group_id == group.id))
    if size > MAX_GROUP_MEMBERS:
        db.execute(delete(GroupMember).where(GroupMember.group_id == group.id, GroupMember.user_id == user.id))
        db.commit()
        raise HTTPException(status_code=409, detail=f"This group is full ({MAX_GROUP_MEMBERS} members).")

    hub.notify(group.id, "members")
    return {"id": group.id, "name": group.name, "code": group.code, "already_member": False}


@router.get("/groups/{group_id}")
def get_group(group_id: str, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    return load_state(db, group_id, user)


@router.post("/groups/{group_id}/leave", status_code=204)
def leave_group(group_id: str, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    group = require_member(db, group_id, user)
    db.execute(delete(GroupMember).where(GroupMember.group_id == group_id, GroupMember.user_id == user.id))
    db.execute(delete(DraftOptOut).where(DraftOptOut.group_id == group_id, DraftOptOut.user_id == user.id))
    remaining = member_ids(db, group_id)

    if group.owner_id == user.id:
        group.owner_id = remaining[0] if remaining else None
        if remaining:
            new_owner = usernames(db, [remaining[0]]).get(remaining[0], "A member")
            event(db, group_id, "owner", f"{new_owner} is now the group leader", remaining[0])

    event(db, group_id, "left", f"{user.username} left the group", user.id)
    db.commit()

    if group.active_draft_id:
        draft = db.get(Draft, group.active_draft_id)
        if draft:
            if not remaining:
                finish_draft(db, draft, "everyone_left")
                db.commit()
            else:
                advance(db, draft)

    hub.drop_user(group_id, user.id)
    hub.notify(group_id, "members")
    return Response(status_code=204)


# =========================================================
# Draft routes
# =========================================================

@router.post("/groups/{group_id}/schedule")
def schedule_draft(group_id: str, body: ScheduleBody, user: User = Depends(verified_user),
                   db: Session = Depends(get_db)):
    """The leader picks the game for the next draft. Members are notified once per game."""

    group = require_member(db, group_id, user)
    if group.owner_id != user.id:
        raise HTTPException(status_code=403, detail="Only the group leader can schedule the draft.")
    if group.active_draft_id:
        raise HTTPException(status_code=409, detail="A draft is running. Schedule the next one after it ends.")
    require_enough_members(db, group_id)

    game = game_data.find_game(body.espn_game_id)
    if game is None:
        raise HTTPException(status_code=404, detail="That game isn't on the current schedule.")
    start = parse_start(game.get("scheduled_start"))
    if (
        start is None or game.get("postponed")
        or str(game.get("status_state")) == "final"
        or utcnow() > start + PICK_WINDOW_CLOSES
    ):
        raise HTTPException(status_code=409, detail="Pick a game that hasn't started yet.")

    current = db.get(GroupSchedule, group_id)
    if current and current.espn_game_id == str(game["id"]):
        return load_state(db, group_id, user)   # same game again: nothing changes, nobody re-notified

    if current is None:
        current = GroupSchedule(group_id=group_id)
        db.add(current)
    # A different game is a different draft: everyone starts out in it.
    db.execute(delete(DraftOptOut).where(DraftOptOut.group_id == group_id))
    current.espn_game_id = str(game["id"])
    current.home_abbr = game.get("home_abbreviation") or ""
    current.away_abbr = game.get("visitor_abbreviation") or ""
    current.home_name = game.get("home_team") or ""
    current.away_name = game.get("visitor_team") or ""
    current.game_start = start
    current.scheduled_by = user.id
    current.scheduled_at = utcnow()

    matchup = f"{nickname(current.home_name, current.home_abbr)} vs. {nickname(current.away_name, current.away_abbr)}"
    event(db, group_id, "scheduled", f"{user.username} scheduled the draft for {current.away_abbr} @ {current.home_abbr}", user.id)

    # One notice per member per scheduled game: re-picking a game never repeats it.
    keys = {uid: f"sched:{group_id}:{current.espn_game_id}:{uid}" for uid in member_ids(db, group_id) if uid != user.id}
    existing = set(db.scalars(select(Notification.dedupe_key).where(Notification.dedupe_key.in_(list(keys.values()) or [""]))).all())
    for uid, key in keys.items():
        if key not in existing:
            notify(db, uid, "draft_scheduled", f"Draft scheduled in {group.name}",
                   f"Your group has scheduled a draft for {matchup}. Picks open 4 hours before tipoff.",
                   dedupe_key=key)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="The schedule just changed. Try again.")
    hub.notify(group_id, "scheduled")
    return load_state(db, group_id, user)

def _schedule_for(db, group_id, member_count):
    schedule = db.get(GroupSchedule, group_id)
    if schedule is None:
        return None
    return schedule_payload(schedule, opted_out_ids(db, group_id, schedule.espn_game_id), member_count)


@router.delete("/groups/{group_id}/schedule")
def clear_schedule(group_id: str, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    """The leader clears the game selected for the next draft. Running and past drafts are untouched."""

    group = require_member(db, group_id, user)
    if group.owner_id != user.id:
        raise HTTPException(status_code=403, detail="Only the group leader can change the draft's game.")
    current = db.get(GroupSchedule, group_id)
    if current is None:
        return load_state(db, group_id, user)   # nothing selected: nothing to do
    matchup = f"{current.away_abbr} @ {current.home_abbr}"
    db.delete(current)
    db.execute(delete(DraftOptOut).where(DraftOptOut.group_id == group_id))
    event(db, group_id, "unscheduled", f"{user.username} cleared the next draft's game ({matchup})", user.id)
    db.commit()
    hub.notify(group_id, "scheduled")
    return load_state(db, group_id, user)


class ParticipationBody(StrictModel):
    participating: bool


@router.post("/groups/{group_id}/schedule/participation")
def set_participation(group_id: str, body: ParticipationBody, user: User = Depends(verified_user),
                      db: Session = Depends(get_db)):
    """Sit out (or rejoin) the scheduled draft. Membership is not affected."""

    require_member(db, group_id, user)
    current = db.get(GroupSchedule, group_id)
    if current is None:
        raise HTTPException(status_code=409, detail="There's no draft scheduled to opt out of.")
    group = db.get(Group, group_id)
    if group.active_draft_id:
        draft = db.get(Draft, group.active_draft_id)
        if draft is not None and draft.espn_game_id == current.espn_game_id:
            raise HTTPException(status_code=409, detail="This draft has already started.")

    existing = db.scalar(select(DraftOptOut).where(
        DraftOptOut.group_id == group_id, DraftOptOut.user_id == user.id,
        DraftOptOut.espn_game_id == current.espn_game_id,
    ))
    matchup = f"{current.away_abbr} @ {current.home_abbr}"
    if body.participating and existing is not None:
        db.delete(existing)
        event(db, group_id, "opted_in", f"{user.username} is back in the {matchup} draft", user.id)
    elif not body.participating and existing is None:
        db.add(DraftOptOut(group_id=group_id, user_id=user.id, espn_game_id=current.espn_game_id))
        event(db, group_id, "opted_out", f"{user.username} is sitting out the {matchup} draft", user.id)
    else:
        return load_state(db, group_id, user)   # already that way
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
    hub.notify(group_id, "participation")
    return load_state(db, group_id, user)


@router.post("/groups/{group_id}/drafts", status_code=201)
def start_draft(group_id: str, body: StartDraftBody, user: User = Depends(verified_user),
                db: Session = Depends(get_db)):
    group = require_member(db, group_id, user)
    if group.owner_id != user.id:
        raise HTTPException(status_code=403, detail="Only the group leader can begin a draft.")
    if group.active_draft_id:
        raise HTTPException(status_code=409, detail="A draft is already running in this group.")
    require_enough_members(db, group_id)

    schedule = db.get(GroupSchedule, group_id)
    game_id = body.espn_game_id or (schedule.espn_game_id if schedule else None)
    if not game_id:
        raise HTTPException(status_code=409, detail="Schedule a game for the draft first.")
    game = game_data.find_game(game_id)
    if game is None:
        raise HTTPException(status_code=404, detail="That game isn't on the current schedule.")
    start = parse_start(game.get("scheduled_start"))
    now = utcnow()
    if (
        start is None or game.get("postponed")
        or str(game.get("status_state")) == "final"
        or not (start - PICK_WINDOW_OPENS <= now <= start + PICK_WINDOW_CLOSES)
    ):
        raise HTTPException(
            status_code=409,
            detail="Drafts can start from 4 hours before tipoff until tipoff, once lines are posted.",
        )

    if not has_any_line(_props_entry(game_id)):
        raise HTTPException(status_code=409, detail="Lines for this game aren't posted yet. Try again soon.")

    sitting_out = opted_out_ids(db, group_id, game_id)
    order = [uid for uid in member_ids(db, group_id) if uid not in sitting_out]
    if len(order) < MIN_DRAFT_MEMBERS:
        raise HTTPException(
            status_code=409,
            detail=f"Only {len(order)} member{'s are' if len(order) != 1 else ' is'} in this draft after opt-outs. A draft needs at least {MIN_DRAFT_MEMBERS}.",
        )
    _random.shuffle(order)   # every order equally likely, decided on the server

    draft = Draft(
        group_id=group_id, espn_game_id=str(game["id"]),
        home_abbr=game.get("home_abbreviation") or "", away_abbr=game.get("visitor_abbreviation") or "",
        home_name=game.get("home_team") or "", away_name=game.get("visitor_team") or "",
        game_start=start, rounds=body.rounds, order_json=json.dumps(order),
        current_pick=1, turn_deadline=now + timedelta(seconds=PICK_SECONDS),
        status="active", started_by=user.id,
    )
    db.add(draft)
    db.flush()
    wake_draft_clock()

    claimed = db.execute(
        update(Group).where(Group.id == group_id, Group.active_draft_id.is_(None)).values(active_draft_id=draft.id)
    )
    if claimed.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail="A draft is already running in this group.")

    if schedule is not None:
        db.delete(schedule)   # the draft now carries its own game
    # Opt-outs were for this draft only; the order above already reflects them.
    db.execute(delete(DraftOptOut).where(DraftOptOut.group_id == group_id))

    names = usernames(db, order)
    event(
        db, group_id, "draft_started",
        f"{user.username} began a {body.rounds}-round draft for {draft.away_abbr} @ {draft.home_abbr}. "
        f"Order: {' → '.join(names.get(uid, '?') for uid in order)}",
        user.id,
    )
    for uid in order:
        if uid != user.id:
            notify(db, uid, "draft_started", f"Draft started in {group.name}",
                   f"{draft.away_abbr} @ {draft.home_abbr} · {body.rounds} round{'s' if body.rounds != 1 else ''}. "
                   f"Each pick has {PICK_SECONDS} seconds.")
    db.commit()
    hub.notify(group_id, "draft_started")
    return load_state(db, group_id, user)


def _current_draft(db, group, user):
    if not group.active_draft_id:
        raise HTTPException(status_code=409, detail="There's no draft running right now.")
    draft = db.get(Draft, group.active_draft_id)
    if draft is None:
        raise HTTPException(status_code=409, detail="There's no draft running right now.")
    if advance(db, draft):
        hub.notify(group.id, "turn")
    db.refresh(draft)
    if draft.status != "active":
        raise HTTPException(status_code=409, detail="The draft has ended.")
    return draft


def _require_turn(draft, user):
    number = draft.current_pick
    if picker_for(draft, number) != user.id:
        raise HTTPException(status_code=409, detail="It's not your turn.")
    return number


def pick_label(chosen):
    return (
        f"{chosen['team_abbr']} to win" if chosen["kind"] == "moneyline"
        else f"{chosen['player_name']} {chosen['side'].title()} {chosen['line']} {game_data.MARKET_LABELS[chosen['market']]}"
    )


def place_pick(db, group_id, draft, user, number, body, chosen=None, auto=False):
    """
    The one way a bet is drafted: wager limits and balance, an exclusive outcome, the credits,
    and moving the clock only if this turn is still current. Raises HTTPException (and rolls
    back) on any problem. Doesn't commit.
    """

    if not credits.MIN_BET <= body.wager <= credits.MAX_BET:
        raise HTTPException(status_code=422, detail=f"Wagers are {credits.MIN_BET:,}–{credits.MAX_BET:,} credits.")
    db.refresh(user)
    if body.wager > user.balance:
        raise HTTPException(status_code=400, detail=f"You only have {user.balance:,} credits.")

    chosen = chosen or resolve_pick(draft, body)

    taken = db.scalar(select(DraftPick.user_id).where(
        DraftPick.group_id == group_id, DraftPick.espn_game_id == draft.espn_game_id,
        DraftPick.outcome_key == chosen["outcome_key"],
    ))
    if taken:
        name = usernames(db, [taken]).get(taken, "Another member")
        raise HTTPException(status_code=409, detail=f"{name} already has that pick. Choose another outcome.")

    row = DraftPick(
        draft_id=draft.id, group_id=group_id, user_id=user.id, pick_number=number,
        kind=chosen["kind"], espn_game_id=draft.espn_game_id, outcome_key=chosen["outcome_key"],
        player_id=chosen["player_id"], player_name=chosen["player_name"],
        espn_athlete_id=chosen["espn_athlete_id"], team_abbr=chosen["team_abbr"],
        market=chosen["market"], side=chosen["side"], line=chosen["line"], odds=chosen["odds"],
        wager=body.wager, status="pending", game_start=draft.game_start,
    )

    db.add(row)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        holder = db.scalar(select(DraftPick.user_id).where(
            DraftPick.group_id == group_id, DraftPick.espn_game_id == draft.espn_game_id,
            DraftPick.outcome_key == chosen["outcome_key"],
        ))
        if holder:
            name = usernames(db, [holder]).get(holder, "Another member")
            raise HTTPException(status_code=409, detail=f"{name} just took that pick. Choose another outcome.")
        raise HTTPException(status_code=409, detail="This turn was already used.")

    label = pick_label(chosen)
    try:
        credits.apply_credit(db, user.id, -body.wager, "wager", f"Wager: {label}", f"wager:{row.id}", reference=str(row.id))
    except credits.InsufficientCredits:
        db.rollback()
        raise HTTPException(status_code=400, detail="You don't have enough credits for that wager.")

    now = utcnow()
    moved = db.execute(
        update(Draft)
        .where(Draft.id == draft.id, Draft.status == "active", Draft.current_pick == number)
        .values(current_pick=number + 1, turn_deadline=now + timedelta(seconds=PICK_SECONDS))
    )
    wake_draft_clock()
    if moved.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail="Your turn ended before the pick went through.")

    how = "auto-drafted their preselected pick" if auto else "drafted"
    event(db, group_id, "pick", f"{user.username} {how} {label} ({chosen['odds']:+d}) for {body.wager:,} credits", user.id)
    # A pick made by hand replaces any preselection; a taken outcome can't stay preselected by anyone.
    db.execute(delete(DraftPreselect).where(DraftPreselect.draft_id == draft.id, DraftPreselect.user_id == user.id))
    db.refresh(draft)
    if draft.current_pick > total_picks(draft):
        finish_draft(db, draft, "finished")
    return row


@router.post("/groups/{group_id}/drafts/current/picks", status_code=201)
def make_pick(group_id: str, body: PickBody, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    group = require_member(db, group_id, user)
    draft = _current_draft(db, group, user)
    number = _require_turn(draft, user)
    place_pick(db, group_id, draft, user, number, body)
    db.commit()
    advance(db, draft)          # the next member may have a preselected pick
    hub.notify(group_id, "pick")
    return load_state(db, group_id, user)


# ---------- Preselection: choose ahead of your turn ----------

def _preselect_body(pre):
    return PickBody(kind=pre.kind, wager=pre.wager, player_id=pre.player_id, market=pre.market,
                    side=pre.side, team_abbr=pre.team_abbr,
                    expected_line=float(pre.line) if pre.line is not None else None)


def preselect_status(db, draft, pre):
    """Is a preselected pick still available? (available, reason)."""
    holder = db.scalar(select(DraftPick.user_id).where(
        DraftPick.group_id == draft.group_id, DraftPick.espn_game_id == draft.espn_game_id,
        DraftPick.outcome_key == pre.outcome_key))
    if holder:
        return False, f"{usernames(db, [holder]).get(holder, 'Another member')} took it"
    try:
        current = resolve_pick(draft, _preselect_body(pre))
    except HTTPException as error:
        detail = error.detail if isinstance(error.detail, str) else (error.detail or {}).get("message", "")
        return False, detail or "No longer offered"
    if current["odds"] < pre.odds:
        return False, f"The odds dropped to {current['odds']:+d}"
    return True, None


def auto_pick(db, draft, number, user_id, pre):
    """Submit a preselected pick for this turn. True if drafted; False if it was cleared instead
    (taken, line moved, odds worse, not enough credits): the member then picks on the clock as usual."""

    user = db.get(User, user_id)
    label = pre.label
    available, reason = preselect_status(db, draft, pre)
    if available and user is not None:
        try:
            chosen = resolve_pick(draft, _preselect_body(pre))
            place_pick(db, draft.group_id, draft, user, number, _preselect_body(pre), chosen=chosen, auto=True)
            db.commit()
            return True
        except HTTPException as error:
            db.rollback()
            reason = error.detail if isinstance(error.detail, str) else (error.detail or {}).get("message", "it couldn't be placed")
    db.execute(delete(DraftPreselect).where(DraftPreselect.id == pre.id))
    name = usernames(db, [user_id]).get(user_id, "A member")
    event(db, draft.group_id, "preselect_cleared",
          f"{name}'s preselected pick ({label}) wasn't drafted: {str(reason).rstrip('.')}. It's their pick.", user_id)
    db.commit()
    return False


class PreselectBody(PickBody):
    pass


@router.put("/groups/{group_id}/drafts/current/preselect")
def set_preselect(group_id: str, body: PreselectBody, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    group = require_member(db, group_id, user)
    draft = _current_draft(db, group, user)
    if user.id not in draft_order(draft):
        raise HTTPException(status_code=403, detail="You're not in this draft.")
    if picker_for(draft, draft.current_pick) == user.id:
        raise HTTPException(status_code=409, detail="It's your turn now: make the pick directly.")
    remaining = [n for n in range(draft.current_pick, total_picks(draft) + 1) if picker_for(draft, n) == user.id]
    if not remaining:
        raise HTTPException(status_code=409, detail="You have no picks left in this draft.")
    if not credits.MIN_BET <= body.wager <= credits.MAX_BET:
        raise HTTPException(status_code=422, detail=f"Wagers are {credits.MIN_BET:,}–{credits.MAX_BET:,} credits.")
    db.refresh(user)
    if body.wager > user.balance:
        raise HTTPException(status_code=400, detail=f"You only have {user.balance:,} credits.")
    chosen = resolve_pick(draft, body)
    holder = db.scalar(select(DraftPick.user_id).where(
        DraftPick.group_id == group_id, DraftPick.espn_game_id == draft.espn_game_id,
        DraftPick.outcome_key == chosen["outcome_key"]))
    if holder:
        name = usernames(db, [holder]).get(holder, "Another member")
        raise HTTPException(status_code=409, detail=f"{name} already has that pick. Choose another outcome.")
    pre = db.scalar(select(DraftPreselect).where(DraftPreselect.draft_id == draft.id, DraftPreselect.user_id == user.id))
    if pre is None:
        pre = DraftPreselect(draft_id=draft.id, user_id=user.id)
        db.add(pre)
    pre.kind, pre.player_id, pre.market, pre.side, pre.team_abbr = (
        chosen["kind"], chosen["player_id"], chosen["market"] if chosen["kind"] == "prop" else None,
        chosen["side"], chosen["team_abbr"] if chosen["kind"] == "moneyline" else None)
    pre.outcome_key, pre.label = chosen["outcome_key"], pick_label(chosen)[:160]
    pre.line, pre.odds, pre.wager, pre.created_at = chosen["line"], chosen["odds"], body.wager, utcnow()
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Try again.")
    return load_state(db, group_id, user)


@router.delete("/groups/{group_id}/drafts/current/preselect")
def clear_preselect(group_id: str, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    group = require_member(db, group_id, user)
    if group.active_draft_id:
        db.execute(delete(DraftPreselect).where(DraftPreselect.draft_id == group.active_draft_id,
                                                DraftPreselect.user_id == user.id))
        db.commit()
    return load_state(db, group_id, user)


@router.post("/groups/{group_id}/drafts/current/skip")
def skip_turn(group_id: str, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    group = require_member(db, group_id, user)
    draft = _current_draft(db, group, user)
    number = _require_turn(draft, user)
    try:
        take_turn(db, draft, number, skip_row(draft, number, user.id, "passed"))
    except TurnTaken:
        raise HTTPException(status_code=409, detail="Your turn already ended.")
    event(db, group_id, "pick_skipped", f"{user.username} skipped pick {number}", user.id)
    db.commit()
    advance(db, draft)          # the next member may have a preselected pick
    hub.notify(group_id, "turn")
    return load_state(db, group_id, user)


@router.post("/groups/{group_id}/drafts/current/end")
def end_draft(group_id: str, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    group = require_member(db, group_id, user)
    if group.owner_id != user.id:
        raise HTTPException(status_code=403, detail="Only the group leader can end the draft.")
    draft = _current_draft(db, group, user)
    finish_draft(db, draft, "ended_by_leader")
    db.commit()
    hub.notify(group_id, "draft_ended")
    return load_state(db, group_id, user)


# =========================================================
# Bet history
# =========================================================

@router.get("/bets")
def my_bets(limit: int = 50, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    limit = max(1, min(limit, 200))
    rows = db.execute(
        select(DraftPick, Group.name)
        .join(Group, Group.id == DraftPick.group_id)
        .where(DraftPick.user_id == user.id, DraftPick.kind.in_(("prop", "moneyline")))
        .order_by(DraftPick.id.desc()).limit(limit)
    ).all()
    drafts = {d.id: d for d in db.scalars(select(Draft).where(Draft.id.in_({p.draft_id for p, _ in rows}))).all()} if rows else {}
    result = []
    for pick, group_name in rows:
        draft = drafts.get(pick.draft_id)
        item = pick_payload(pick, {user.id: user.username})
        item.update({
            "group_name": group_name,
            "game": f"{draft.away_abbr} @ {draft.home_abbr}" if draft else "",
            "game_start": iso(pick.game_start),
        })
        item["source"] = "group"
        result.append(item)

    # Solo predictions appear in the same history, newest first.
    from predictions import solo_payload   # local import: predictions imports this module
    solo = db.scalars(
        select(SoloBet).where(SoloBet.user_id == user.id).order_by(SoloBet.id.desc()).limit(limit)
    ).all()
    for bet in solo:
        item = solo_payload(bet)
        item["group_name"] = None
        result.append(item)
    result.sort(key=lambda b: b.get("created_at") or "", reverse=True)
    return result[:limit]


# =========================================================
# Live updates
# =========================================================

def _socket_user(token, group_id):
    if not token:
        return None
    with SessionLocal() as db:
        session = db.get(AuthSession, hash_token(token))
        if session is None or session.expires_at <= utcnow():
            return None
        user = db.get(User, session.user_id)
        if user is None or user.email_verified_at is None:
            return None
        member = db.scalar(select(GroupMember.id).where(
            and_(GroupMember.group_id == group_id, GroupMember.user_id == user.id)
        ))
        return user.id if member else None


@router.websocket("/ws/groups/{group_id}")
async def group_socket(websocket: WebSocket, group_id: str):
    user_id = _socket_user(websocket.query_params.get("token"), group_id)
    if not user_id:
        await websocket.close(code=4401)
        return

    await websocket.accept()
    hub.attach(group_id, user_id, websocket)
    hub.notify(group_id, "presence")
    try:
        await websocket.send_text(json.dumps({"type": "hello", "version": hub.version(group_id)}))
        while True:
            message = await websocket.receive_text()
            hub.touch(group_id, user_id)
            if message == "ping":
                await websocket.send_text('{"type":"pong"}')
    except WebSocketDisconnect:
        pass
    except Exception:  # noqa: BLE001
        pass
    finally:
        hub.detach(group_id, websocket)
        hub.notify(group_id, "presence")
