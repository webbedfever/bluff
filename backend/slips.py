"""
Slips: predictions placed from the Predictions tab.

A slip is one stake and 1–8 legs. Every leg has to hit (all-or-nothing).
Confirming a slip takes the stake through the credits ledger, and that is
final: there is no cancel or refund. Placing several picks as "Singles" makes
one 1-leg slip per pick, each with its own stake (how predictions worked
before); "Parlay" makes one slip with all of them.

Payout (decided with Carlos, Dec 2026)
--------------------------------------
For a winning slip with n legs that counted (pushes and no-action legs drop
out, like a sportsbook parlay):

    base   = Σ profit of each leg at its own American odds on the stake
    boost  = base × multiplier(n)          1.00x 1.25x 1.70x 2.50x 3.25x 4.00x 4.75x 5.50x
    cap    = what a standard parlay of those legs would profit (multiplying the odds)
    profit = min(boost, cap)               rounded down to a whole credit
    payout = stake + profit                credited when the person presses Cash Out

A single leg pays exactly what one prediction paid before (base × 1.00x,
which is also the cap). The cap stops long slips of heavy favorites from
paying more than their real chance of winning, which would create credits.
If every leg is a push or no action, the slip is "void" and the stake comes
back when it's claimed. A lost slip pays nothing (the stake was already taken).

Timing
------
Legs are graded only from a final ESPN box score, and only once that final
box score has been seen for 90 seconds (settlement.py). Then the slip waits for
its owner to Cash Out or Dismiss it; 48 hours after it's ready, the server does
that itself (auto-claim). Every step is a conditional UPDATE plus a ledger
entry with a unique key, so nothing can be paid twice.
"""

import json
import os
from datetime import timedelta
from fractions import Fraction
from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import credits
import game_data
import notify as notify_module
from accounts import StrictModel, iso, verified_user
from db import get_db
from groups import PickBody, resolve_pick
from models import Notification, Slip, SlipLeg, SoloBet, User, utcnow
from predictions import _game_for, bet_label, solo_payload
from rate_limit import enforce
from settlement import player_stats, profit_for

router = APIRouter(prefix="/api", tags=["slips"])

MAX_LEGS = 8
MAX_SINGLES = 20
CLAIM_WINDOW = timedelta(hours=48)
SUMMARY_WAIT = timedelta(minutes=20)      # several slips ready close together get one summary notification
RECENT = timedelta(hours=12)              # claimed slips stay on Your Predictions this long


def _multipliers():
    """Leg multipliers ×100. Override with BLUFF_SLIP_MULTIPLIERS="1,1.25,1.7,2.5,3.25,4,4.75,5.5"."""
    default = [100, 125, 170, 250, 325, 400, 475, 550]
    raw = os.getenv("BLUFF_SLIP_MULTIPLIERS", "").strip()
    if raw:
        try:
            values = [int(round(float(x) * 100)) for x in raw.split(",")]
            if len(values) == MAX_LEGS and values[0] == 100 and values == sorted(values):
                default = values
        except ValueError:
            pass
    return {n + 1: v for n, v in enumerate(default)}


MULTIPLIERS = _multipliers()


def decimal_odds(odds):
    odds = int(odds)
    return Fraction(100 + odds, 100) if odds > 0 else Fraction(-odds + 100, -odds)


def calculate(stake, odds_list):
    """The payout for a winning slip whose counted legs have these odds (all integers, never floats)."""

    stake = int(stake)
    n = len(odds_list)
    if n == 0:
        return {"legs": 0, "stake": stake, "base": 0, "multiplier": None, "boosted": 0, "cap": 0,
                "profit": 0, "payout": stake, "capped": False, "void": True}
    base = sum(profit_for(stake, o) for o in odds_list)
    mult = MULTIPLIERS[n]
    boosted = base * mult // 100
    parlay = Fraction(stake)
    for o in odds_list:
        parlay *= decimal_odds(o)
    cap = int(parlay - stake)          # floor (positive)
    profit = min(boosted, cap)
    return {"legs": n, "stake": stake, "base": base, "multiplier": mult / 100, "boosted": boosted, "cap": cap,
            "profit": profit, "payout": stake + profit, "capped": cap < boosted, "void": False}


# =========================================================
# Placing slips
# =========================================================

class LegBody(PickBody):
    espn_game_id: str = Field(min_length=1, max_length=20)
    wager: int | None = None          # singles: each leg's own stake


class SlipBody(StrictModel):
    mode: str = Field(pattern="^(parlay|singles)$")
    stake: int | None = None          # parlay
    legs: list[LegBody] = Field(min_length=1, max_length=MAX_SINGLES)
    client_key: str | None = Field(default=None, max_length=32, pattern="^[A-Za-z0-9_-]+$")


def _check_legs(db, user, legs):
    """Validate every leg against the live lines. Returns (chosen, errors)."""

    errors, chosen, seen = [], [], set()
    for index, item in enumerate(legs):
        def fail(message, code="invalid", **extra):
            errors.append({"index": index, "message": message, "code": code, **extra})

        game, reason = _game_for(item.espn_game_id)
        if game is None:
            fail(reason, "closed")
            continue
        context = SimpleNamespace(
            espn_game_id=str(game["id"]),
            home_abbr=game.get("home_abbreviation") or "", away_abbr=game.get("visitor_abbreviation") or "",
            home_name=game.get("home_team") or "", away_name=game.get("visitor_team") or "",
        )
        body = SimpleNamespace(**{k: getattr(item, k) for k in ("kind", "player_id", "market", "side", "team_abbr",
                                                                 "expected_line", "expected_odds")})
        try:
            resolved = resolve_pick(context, body)
        except HTTPException as error:
            detail = error.detail
            if isinstance(detail, dict):
                fail(detail.get("message", "That pick isn't available."), detail.get("code", "invalid"),
                     **{k: v for k, v in detail.items() if k in ("line", "odds")})
            else:
                fail(str(detail), "unavailable" if error.status_code == 409 else "invalid")
            continue
        key = (context.espn_game_id, resolved["outcome_key"])
        if key in seen:
            fail("This pick is on your slip twice.", "duplicate")
            continue
        seen.add(key)
        chosen.append((index, item, context, resolved, game))

    if chosen:
        game_ids = list({c[2].espn_game_id for c in chosen})
        existing = set(db.execute(select(SlipLeg.espn_game_id, SlipLeg.outcome_key)
                                  .where(SlipLeg.user_id == user.id, SlipLeg.espn_game_id.in_(game_ids))).all())
        existing |= set(db.execute(select(SoloBet.espn_game_id, SoloBet.outcome_key)
                                   .where(SoloBet.user_id == user.id, SoloBet.espn_game_id.in_(game_ids))).all())
        for index, _item, context, resolved, _game in chosen:
            if (context.espn_game_id, resolved["outcome_key"]) in existing:
                errors.append({"index": index, "code": "duplicate",
                               "message": "You already have this prediction on another slip. Pick a different outcome."})
    return chosen, errors


def _leg_row(user, slip, context, resolved, game):
    from groups import parse_start
    return SlipLeg(
        slip_id=slip.id, user_id=user.id, kind=resolved["kind"], espn_game_id=context.espn_game_id,
        home_abbr=context.home_abbr, away_abbr=context.away_abbr, outcome_key=resolved["outcome_key"],
        player_id=resolved["player_id"], player_name=resolved["player_name"], espn_athlete_id=resolved["espn_athlete_id"],
        team_abbr=resolved["team_abbr"], market=resolved["market"], side=resolved["side"], line=resolved["line"],
        odds=resolved["odds"], game_start=parse_start(game.get("scheduled_start")),
    )


@router.post("/slips", status_code=201)
def place_slip(body: SlipBody, request: Request, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    enforce(request, "slip", limit=30, window_seconds=60, extra=user.id)

    if body.client_key:
        done = db.scalars(select(Slip).where(Slip.user_id == user.id, Slip.client_key.like(f"{body.client_key}%"))).all()
        if done:   # the same Confirm sent twice: hand back what the first one made
            db.refresh(user)
            return {"slips": [slip_payload(db, s) for s in done], "balance": user.balance, "repeat": True}

    if body.mode == "parlay":
        if len(body.legs) > MAX_LEGS:
            raise HTTPException(status_code=422, detail=f"A parlay can have up to {MAX_LEGS} legs.")
        if body.stake is None or not credits.MIN_BET <= body.stake <= credits.MAX_BET:
            raise HTTPException(status_code=422, detail=f"Stakes are {credits.MIN_BET:,}–{credits.MAX_BET:,} credits.")
        stakes = [body.stake]
    else:
        bad = [i for i, leg in enumerate(body.legs) if leg.wager is None or not credits.MIN_BET <= leg.wager <= credits.MAX_BET]
        if bad:
            raise HTTPException(status_code=409, detail={
                "message": f"Stakes are {credits.MIN_BET:,}–{credits.MAX_BET:,} credits.", "code": "slip_invalid",
                "errors": [{"index": i, "code": "wager", "message": f"Stakes are {credits.MIN_BET:,}–{credits.MAX_BET:,} credits."} for i in bad],
            })
        stakes = [leg.wager for leg in body.legs]

    chosen, errors = _check_legs(db, user, body.legs)
    if errors:
        count = len(errors)
        raise HTTPException(status_code=409, detail={
            "message": f"{count} pick{'s' if count != 1 else ''} on your slip need{'s' if count == 1 else ''} attention. Nothing was placed.",
            "code": "slip_invalid", "errors": errors,
        })

    total = sum(stakes)
    db.refresh(user)
    if total > user.balance:
        raise HTTPException(status_code=400, detail=f"This needs {total:,} credits. You have {user.balance:,}.")

    groups_of_legs = [chosen] if body.mode == "parlay" else [[c] for c in chosen]
    made = []
    for n, (legs, stake) in enumerate(zip(groups_of_legs, stakes)):
        slip = Slip(user_id=user.id, stake=stake, legs_count=len(legs),
                    client_key=f"{body.client_key}-{n}" if body.client_key else None)
        db.add(slip)
        db.flush()
        for _index, _item, context, resolved, game in legs:
            db.add(_leg_row(user, slip, context, resolved, game))
        made.append((slip, legs))
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="One of these predictions was just placed. Refresh and try again.")

    try:
        for slip, legs in made:
            what = bet_label(legs[0][3]) if len(legs) == 1 else f"{len(legs)}-leg parlay"
            credits.apply_credit(db, user.id, -slip.stake, "wager", f"Slip #{slip.id}: {what}",
                                 f"slip-stake:{slip.id}", reference=f"slip:{slip.id}")
    except credits.InsufficientCredits:
        db.rollback()
        raise HTTPException(status_code=400, detail="You don't have enough credits for this.")
    db.commit()
    db.refresh(user)
    return {"slips": [slip_payload(db, s) for s, _ in made], "total_stake": total, "balance": user.balance}


@router.post("/slips/quote")
def quote(body: SlipBody, request: Request, user: User = Depends(verified_user)):
    """What a slip would pay if every leg hits (the page shows this before confirming)."""
    enforce(request, "slip-quote", limit=60, window_seconds=60, extra=user.id)
    odds = [leg.expected_odds for leg in body.legs if isinstance(leg.expected_odds, int) and abs(leg.expected_odds) >= 100]
    if len(odds) != len(body.legs) or (body.mode == "parlay" and len(odds) > MAX_LEGS):
        raise HTTPException(status_code=422, detail="Every leg needs its odds.")
    if body.mode == "parlay":
        return {"calc": calculate(body.stake or credits.MIN_BET, odds)}
    return {"calcs": [calculate(leg.wager or credits.MIN_BET, [leg.expected_odds]) for leg in body.legs]}


# =========================================================
# Reading slips
# =========================================================

def _state(game):
    if not game:
        return None
    return {"in_progress": "live", "final": "final", "scheduled": "scheduled"}.get(str(game.get("status_state")), str(game.get("status_state")))


def _live_value(leg, game, summaries):
    """The player's stat (or the score) right now, from the cached box score. None if Bluff doesn't have it."""

    from espn_provider import get_cached_espn_summary

    if leg.status != "pending":
        return leg.actual_value
    if _state(game) not in ("live", "final"):
        return None
    if leg.espn_game_id not in summaries:
        summaries[leg.espn_game_id] = get_cached_espn_summary(leg.espn_game_id)
    summary = summaries[leg.espn_game_id]
    if not summary:
        return None
    if leg.kind == "moneyline":
        home, away = game.get("home_team_score"), game.get("visitor_team_score")
        if home is None or away is None:
            return None
        mine, other = (home, away) if leg.team_abbr == leg.home_abbr else (away, home)
        return f"{mine}-{other}"
    stat = game_data.MARKET_STATS.get(leg.market)
    values = player_stats(summary).get(str(leg.espn_athlete_id)) or {}
    value = values.get(stat)
    return str(value) if value not in (None, "") else ("0" if values else None)


def _live_fouls(leg, game, summaries):
    """The player's personal fouls in this game (live or final), from the cached box score; None if unknown."""
    from espn_provider import get_cached_espn_summary
    if leg.kind != "prop" or not leg.espn_athlete_id:
        return None
    if leg.status == "pending" and _state(game) not in ("live", "final"):
        return None
    if leg.espn_game_id not in summaries:
        summaries[leg.espn_game_id] = get_cached_espn_summary(leg.espn_game_id)
    summary = summaries[leg.espn_game_id]
    if not summary:
        return None
    value = (player_stats(summary).get(str(leg.espn_athlete_id)) or {}).get("PF")
    return str(value) if value not in (None, "") else None


def leg_payload(leg, game=None, summaries=None):
    summaries = summaries if summaries is not None else {}
    state = "final" if leg.status != "pending" else _state(game)
    return {
        "id": leg.id, "kind": leg.kind, "espn_game_id": leg.espn_game_id, "game": f"{leg.away_abbr} @ {leg.home_abbr}",
        "home_abbr": leg.home_abbr, "away_abbr": leg.away_abbr, "player_id": leg.player_id, "player_name": leg.player_name,
        "espn_athlete_id": leg.espn_athlete_id, "team_abbr": leg.team_abbr, "market": leg.market,
        "market_label": game_data.MARKET_LABELS.get(leg.market) if leg.market else None,
        "stat": game_data.MARKET_STATS.get(leg.market) if leg.market else None,
        "side": leg.side, "line": leg.line, "odds": leg.odds, "sportsbook": leg.sportsbook,
        "status": leg.status, "actual": _live_value(leg, game, summaries), "fouls": _live_fouls(leg, game, summaries),
        "game_state": state, "clock": (game or {}).get("time") if state == "live" else None,
        "period": (game or {}).get("period") if state == "live" else None,
        "game_start": iso(leg.game_start), "settled_at": iso(leg.settled_at),
        "label": bet_label({"kind": leg.kind, "team_abbr": leg.team_abbr, "player_name": leg.player_name,
                            "side": leg.side, "line": leg.line, "market": leg.market}),
    }


def slip_payload(db, slip, legs=None, summaries=None):
    legs = legs if legs is not None else db.scalars(select(SlipLeg).where(SlipLeg.slip_id == slip.id).order_by(SlipLeg.id)).all()
    summaries = summaries if summaries is not None else {}
    items = [leg_payload(leg, game_data.find_game(leg.espn_game_id), summaries) for leg in legs]
    calc = json.loads(slip.calc_json) if slip.calc_json else None
    ready = slip.status != "pending"
    if ready:
        net = (slip.payout - slip.stake) if slip.status in ("won", "void") else -slip.stake
    else:
        net = None
    return {
        "id": slip.id, "stake": slip.stake, "legs_count": slip.legs_count, "status": slip.status,
        "ready": ready, "needs_action": ready and slip.claimed_at is None,
        "action": None if not ready or slip.claimed_at else ("dismiss" if slip.status == "lost" else "cashout"),
        "payout": slip.payout if ready else None, "net": net,
        "potential": calculate(slip.stake, [leg.odds for leg in legs]) if not ready else None,
        "calc": calc,
        "live": any(i["game_state"] == "live" for i in items),
        "created_at": iso(slip.created_at), "settled_at": iso(slip.settled_at),
        "claim_deadline": iso(slip.claim_deadline), "claimed_at": iso(slip.claimed_at), "claim_kind": slip.claim_kind,
        "legs": items,
    }


def legacy_payload(bet):
    """A prediction placed before slips existed, shown as a 1-leg slip in history."""
    item = solo_payload(bet)
    won = bet.status in ("won", "push", "void")
    return {
        "id": f"legacy-{bet.id}", "legacy": True, "stake": bet.wager, "legs_count": 1, "status": bet.status,
        "ready": bet.status != "pending", "needs_action": False, "action": None,
        "payout": bet.payout if bet.status != "pending" else None,
        "net": (bet.payout - bet.wager) if bet.status != "pending" and won else (-bet.wager if bet.status == "lost" else None),
        "potential": None, "calc": None, "live": False, "created_at": item["created_at"], "settled_at": item["settled_at"],
        "claim_deadline": None, "claimed_at": item["settled_at"], "claim_kind": "auto" if bet.status != "pending" else None,
        "legs": [{**item, "status": bet.status, "actual": bet.actual_value, "game_state": "final" if bet.status != "pending" else None,
                  "stat": game_data.MARKET_STATS.get(bet.market) if bet.market else None,
                  "market_label": game_data.MARKET_LABELS.get(bet.market) if bet.market else None,
                  "label": f"{bet.player_name} {str(bet.side).title()} {bet.line}" if bet.kind == "prop" else f"{bet.team_abbr} to win"}],
    }


def record(db, user_id):
    rows = db.execute(select(Slip.status, Slip.stake, Slip.payout).where(Slip.user_id == user_id)).all()
    legacy = db.execute(select(SoloBet.status, SoloBet.wager, SoloBet.payout).where(SoloBet.user_id == user_id)).all()
    won = sum(1 for s, *_ in rows if s == "won") + sum(1 for s, *_ in legacy if s == "won")
    lost = sum(1 for s, *_ in rows if s == "lost") + sum(1 for s, *_ in legacy if s == "lost")
    net = sum((p - st) if s in ("won", "void") else -st for s, st, p in rows if s != "pending")
    net += sum((p - w) for s, w, p in legacy if s != "pending")
    pending = [(s, st) for s, st, _ in rows if s == "pending"]
    return {"won": won, "lost": lost, "net": net, "total": len(rows) + len(legacy),
            "open_count": len(pending), "open_stake": sum(st for _, st in pending)}


@router.get("/slips")
def my_slips(user: User = Depends(verified_user), db: Session = Depends(get_db)):
    """Your Predictions: open slips, slips waiting for Cash Out/Dismiss, and ones claimed in the last 12 hours."""
    since = utcnow() - RECENT
    slips = db.scalars(select(Slip).where(Slip.user_id == user.id, or_(
        Slip.status == "pending", Slip.claimed_at.is_(None), Slip.claimed_at >= since)).order_by(Slip.id.desc()).limit(100)).all()
    legs = {}
    for leg in db.scalars(select(SlipLeg).where(SlipLeg.slip_id.in_([s.id for s in slips])).order_by(SlipLeg.id)).all() if slips else []:
        legs.setdefault(leg.slip_id, []).append(leg)
    summaries = {}
    items = [slip_payload(db, s, legs.get(s.id, []), summaries) for s in slips]
    items.sort(key=lambda i: (not i["needs_action"], not i["live"], i["status"] != "pending", -i["id"]))
    return {"slips": items, "record": record(db, user.id),
            "limits": {"min_bet": credits.MIN_BET, "max_bet": credits.MAX_BET, "max_legs": MAX_LEGS, "max_singles": MAX_SINGLES,
                       "multipliers": [MULTIPLIERS[n] / 100 for n in range(1, MAX_LEGS + 1)],
                       "claim_hours": int(CLAIM_WINDOW.total_seconds() // 3600)}}


@router.get("/slips/history")
def slip_history(before: int | None = None, limit: int = 30, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    limit = max(1, min(limit, 100))
    query = select(Slip).where(Slip.user_id == user.id)
    if before:
        query = query.where(Slip.id < before)
    slips = db.scalars(query.order_by(Slip.id.desc()).limit(limit)).all()
    legs = {}
    for leg in db.scalars(select(SlipLeg).where(SlipLeg.slip_id.in_([s.id for s in slips])).order_by(SlipLeg.id)).all() if slips else []:
        legs.setdefault(leg.slip_id, []).append(leg)
    items = [slip_payload(db, s, legs.get(s.id, [])) for s in slips]
    legacy = []
    if len(slips) < limit:   # predictions from before slips existed come last
        legacy = [legacy_payload(b) for b in db.scalars(select(SoloBet).where(SoloBet.user_id == user.id)
                                                         .order_by(SoloBet.id.desc()).limit(200)).all()]
    return {"slips": items, "legacy": legacy, "record": record(db, user.id),
            "next_before": slips[-1].id if len(slips) == limit else None}


@router.get("/slips/{slip_id}")
def slip_detail(slip_id: int, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    """One slip with each leg's play-by-play (from cached box scores; old games are fetched once in the background)."""
    import nba_data

    slip = db.get(Slip, slip_id)
    if slip is None or slip.user_id != user.id:
        raise HTTPException(status_code=404, detail="Slip not found.")
    payload = slip_payload(db, slip)
    games = {}
    for leg in payload["legs"]:
        if leg["kind"] != "prop" or not leg["espn_athlete_id"]:
            leg["plays"] = None
            continue
        if leg["game_state"] not in ("live", "final"):
            leg["plays"] = []
            continue
        gid = leg["espn_game_id"]
        if gid not in games:
            games[gid] = nba_data.game_data_for(gid)
        data = games[gid]
        if data is None:
            leg["plays"] = None          # being fetched
            continue
        athlete = str(leg["espn_athlete_id"])
        plays = [p for p in data.get("plays") or [] if athlete in [str(a) for a in p.get("athletes") or []]]
        leg["plays"] = list(reversed(plays))   # newest first
    return payload


# =========================================================
# Cash Out, Dismiss, and the 48-hour auto-claim
# =========================================================

def claim(db, slip_id, user_id=None, kind="cashout"):
    """Cash out (won/void) or dismiss (lost) one ready slip, exactly once. The caller commits."""

    slip = db.get(Slip, slip_id)
    if slip is None or (user_id and slip.user_id != user_id):
        raise LookupError("Slip not found.")
    if slip.status == "pending":
        raise ValueError("This slip isn't finished yet.")
    action = "dismiss" if slip.status == "lost" else "cashout"
    changed = db.execute(update(Slip).where(Slip.id == slip.id, Slip.claimed_at.is_(None), Slip.status != "pending")
                         .values(claimed_at=utcnow(), claim_kind="auto" if kind == "auto" else action)).rowcount
    if changed != 1:
        return slip, False
    if action == "cashout" and slip.payout > 0:
        what = "Won" if slip.status == "won" else "Returned (no action)"
        try:
            credits.apply_credit(db, slip.user_id, slip.payout, "winnings" if slip.status == "won" else "refund",
                                 f"Slip #{slip.id}: {what}{' (claimed automatically)' if kind == 'auto' else ''}",
                                 f"slip-claim:{slip.id}", reference=f"slip:{slip.id}")
        except credits.DuplicateTransaction:
            pass
    return slip, True


@router.post("/slips/{slip_id}/claim")
def claim_slip(slip_id: int, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    try:
        slip, changed = claim(db, slip_id, user.id)
    except LookupError:
        raise HTTPException(status_code=404, detail="Slip not found.")
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error))
    if not changed:
        db.rollback()
        raise HTTPException(status_code=409, detail="This slip was already claimed.")
    # Its outcome notification has done its job.
    db.execute(update(Notification).where(Notification.user_id == user.id, Notification.link == f"#predictions/slip/{slip.id}",
                                          Notification.read_at.is_(None)).values(read_at=utcnow()))
    db.commit()
    db.refresh(user)
    db.refresh(slip)
    return {"slip": slip_payload(db, slip), "balance": user.balance}


def auto_claim_due(db, now=None):
    now = now or utcnow()
    due = db.scalars(select(Slip.id).where(Slip.status != "pending", Slip.claimed_at.is_(None),
                                           Slip.claim_deadline <= now).limit(200)).all()
    count = 0
    for slip_id in due:
        _, changed = claim(db, slip_id, kind="auto")
        count += int(changed)
        db.commit()
    return count


# =========================================================
# Settling slips (called by settlement.py after legs are graded)
# =========================================================

def resolve_slips(db, slip_ids, now=None):
    """Finish slips whose legs are all graded. Returns the ids that became ready. The caller commits."""

    now = now or utcnow()
    ready = []
    for slip_id in set(slip_ids):
        slip = db.get(Slip, slip_id)
        if slip is None or slip.status != "pending":
            continue
        legs = db.scalars(select(SlipLeg).where(SlipLeg.slip_id == slip_id)).all()
        if any(leg.status == "pending" for leg in legs):
            continue
        if any(leg.status == "lost" for leg in legs):
            status, calc = "lost", calculate(slip.stake, [leg.odds for leg in legs if leg.status == "won"])
            calc.update(payout=0, profit=0, lost_legs=[leg.id for leg in legs if leg.status == "lost"])
        else:
            calc = calculate(slip.stake, [leg.odds for leg in legs if leg.status == "won"])
            status = "void" if calc["void"] else "won"
        calc["leg_profits"] = {str(leg.id): profit_for(slip.stake, leg.odds) for leg in legs if leg.status == "won"}
        calc["dropped_legs"] = [leg.id for leg in legs if leg.status in ("push", "void")]
        changed = db.execute(update(Slip).where(Slip.id == slip_id, Slip.status == "pending").values(
            status=status, payout=calc["payout"], calc_json=json.dumps(calc), settled_at=now,
            claim_deadline=now + CLAIM_WINDOW)).rowcount
        if changed == 1:
            ready.append(slip_id)
    return ready


def _slip_image(db, slip):
    """The first leg's player headshot or team logo, for the notification."""
    leg = db.scalar(select(SlipLeg).where(SlipLeg.slip_id == slip.id).order_by(SlipLeg.id).limit(1))
    if leg is None:
        return None
    if leg.kind == "prop" and leg.espn_athlete_id:
        return f"player:{leg.espn_athlete_id}"
    return f"team:{leg.team_abbr}" if leg.team_abbr else None


def notify_ready(db, now=None):
    """
    Outcome notifications. One slip waiting: a notification for that slip
    (opens it). Several waiting: one "Review your slip outcomes" after they've
    settled for a while (opens Predictions). Each slip is announced once, and
    nothing is sent when everything has already been claimed.
    """

    now = now or utcnow()
    waiting = db.scalars(select(Slip).where(Slip.status != "pending", Slip.claimed_at.is_(None),
                                            Slip.notified_at.is_(None))).all()
    by_user = {}
    for slip in waiting:
        by_user.setdefault(slip.user_id, []).append(slip)
    sent = 0
    for user_id, fresh in by_user.items():
        open_ids = db.scalars(select(Slip.id).where(
            Slip.user_id == user_id, Slip.status != "pending", Slip.claimed_at.is_(None))).all()
        unclaimed = len(open_ids)
        lone = [s for s in fresh if s.id in open_ids] if unclaimed == 1 else []
        if lone:
            # Exactly one slip waiting (even if others finished with it and were already claimed).
            slip = lone[0]
            outcome = {"won": f"won · +{slip.payout - slip.stake:,} credits", "lost": "lost", "void": "returned your stake"}[slip.status]
            notify_module.notify(db, user_id, "slip_outcomes", f"Your slip #{slip.id} {outcome}",
                                 "Open it to see every leg." + (" Cash it out within 48 hours." if slip.status != "lost" else ""),
                                 link=f"#predictions/slip/{slip.id}", dedupe_key=f"slip-ready:{slip.id}", kind="slip_ready",
                                 image=_slip_image(db, slip))
        elif unclaimed >= 2:
            newest = max(s.settled_at for s in fresh)
            if now - newest < SUMMARY_WAIT:
                continue   # more may finish soon: one summary for all of them
            notify_module.notify(db, user_id, "slip_outcomes", "Review your slip outcomes in Predictions",
                                 f"{unclaimed} finished slips are waiting for you.", link="#predictions",
                                 dedupe_key=f"slip-summary:{user_id}:{max(s.id for s in fresh)}", kind="slip_summary")
        for slip in fresh:
            slip.notified_at = now
        sent += 1
    db.commit()
    return sent
