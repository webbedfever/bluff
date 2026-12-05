"""
Solo predictions: bets a person places on their own from the Predictions tab.

No group, no draft order, no turns, no limit on how many. Everything else is
shared with group drafts so the two can't drift apart:

- the same lines, checked on the server (groups.resolve_pick), and the same
  "odds moved, confirm again" protection;
- the same pick window (4 hours before tipoff until 3 minutes after);
- the same wager limits and balance check, with the wager taken through the
  credits ledger;
- the same settlement (settlement.py settles draft picks and solo bets).

A slip is placed all-or-nothing in one transaction: if any bet on it is
invalid, nothing is placed and the response says which ones to fix.
"""

from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import credits
import game_data
from accounts import StrictModel, iso, verified_user
from db import get_db
from groups import PICK_WINDOW_CLOSES, PICK_WINDOW_OPENS, PickBody, parse_start, resolve_pick
from models import SoloBet, User, utcnow
from rate_limit import enforce

router = APIRouter(prefix="/api", tags=["predictions"])

MAX_SLIP = 20


class SoloPickBody(PickBody):
    espn_game_id: str = Field(min_length=1, max_length=20)


class SlipBody(StrictModel):
    bets: list[SoloPickBody] = Field(min_length=1, max_length=MAX_SLIP)


def bet_label(row):
    if row["kind"] == "moneyline":
        return f"{row['team_abbr']} to win"
    return f"{row['player_name']} {str(row['side']).title()} {row['line']} {game_data.MARKET_LABELS.get(row['market'], row['market'])}"


def solo_payload(bet):
    return {
        "id": bet.id,
        "source": "solo",
        "kind": bet.kind,
        "espn_game_id": bet.espn_game_id,
        "game": f"{bet.away_abbr} @ {bet.home_abbr}",
        "home_abbr": bet.home_abbr,
        "away_abbr": bet.away_abbr,
        "player_id": bet.player_id,
        "player_name": bet.player_name,
        "espn_athlete_id": bet.espn_athlete_id,
        "team_abbr": bet.team_abbr,
        "market": bet.market,
        "side": bet.side,
        "line": bet.line,
        "odds": bet.odds,
        "wager": bet.wager,
        "status": bet.status,
        "payout": bet.payout,
        "actual": bet.actual_value,
        "outcome_key": bet.outcome_key,
        "game_start": iso(bet.game_start),
        "created_at": iso(bet.created_at),
        "settled_at": iso(bet.settled_at),
    }


def _game_for(game_id):
    """The game if picks are open for it right now, else a reason it isn't."""

    game = game_data.find_game(game_id)
    if game is None:
        return None, "That game isn't on the current schedule."
    start = parse_start(game.get("scheduled_start"))
    now = utcnow()
    if start is None or game.get("postponed") or str(game.get("status_state")) == "final":
        return None, "Predictions for this game are closed."
    if now < start - PICK_WINDOW_OPENS:
        return None, "Predictions open 4 hours before tipoff."
    if now > start + PICK_WINDOW_CLOSES:
        return None, "This game has started. Predictions are closed."
    return game, None


@router.post("/predictions", status_code=201)
def place_predictions(body: SlipBody, request: Request, user: User = Depends(verified_user),
                      db: Session = Depends(get_db)):
    enforce(request, "predict", limit=30, window_seconds=60, extra=user.id)

    errors = []
    chosen = []
    seen = set()

    for index, item in enumerate(body.bets):
        def fail(message, code="invalid", **extra):
            errors.append({"index": index, "message": message, "code": code, **extra})

        if not credits.MIN_BET <= item.wager <= credits.MAX_BET:
            fail(f"Wagers are {credits.MIN_BET:,}–{credits.MAX_BET:,} credits.", "wager")
            continue

        game, reason = _game_for(item.espn_game_id)
        if game is None:
            fail(reason, "closed")
            continue

        context = SimpleNamespace(
            espn_game_id=str(game["id"]),
            home_abbr=game.get("home_abbreviation") or "", away_abbr=game.get("visitor_abbreviation") or "",
            home_name=game.get("home_team") or "", away_name=game.get("visitor_team") or "",
        )
        try:
            resolved = resolve_pick(context, item)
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
        chosen.append((index, item, context, resolved, parse_start(game.get("scheduled_start"))))

    if chosen and not errors:
        game_ids = list({c[2].espn_game_id for c in chosen})
        existing = set(db.execute(
            select(SoloBet.espn_game_id, SoloBet.outcome_key)
            .where(SoloBet.user_id == user.id, SoloBet.espn_game_id.in_(game_ids))
        ).all())
        for index, _item, context, resolved, _start in chosen:
            if (context.espn_game_id, resolved["outcome_key"]) in existing:
                errors.append({"index": index, "code": "duplicate",
                               "message": "You already have this prediction. Pick a different outcome."})

    if errors:
        count = len(errors)
        raise HTTPException(status_code=409, detail={
            "message": f"{count} pick{'s' if count != 1 else ''} on your slip need{'s' if count == 1 else ''} attention. Nothing was placed.",
            "code": "slip_invalid",
            "errors": errors,
        })

    total = sum(c[1].wager for c in chosen)
    db.refresh(user)
    if total > user.balance:
        raise HTTPException(status_code=400, detail=f"This slip needs {total:,} credits. You have {user.balance:,}.")

    rows = []
    for _index, item, context, resolved, start in chosen:
        row = SoloBet(
            user_id=user.id, kind=resolved["kind"], espn_game_id=context.espn_game_id,
            home_abbr=context.home_abbr, away_abbr=context.away_abbr,
            home_name=context.home_name, away_name=context.away_name,
            outcome_key=resolved["outcome_key"], player_id=resolved["player_id"],
            player_name=resolved["player_name"], espn_athlete_id=resolved["espn_athlete_id"],
            team_abbr=resolved["team_abbr"], market=resolved["market"], side=resolved["side"],
            line=resolved["line"], odds=resolved["odds"], wager=item.wager,
            status="pending", game_start=start,
        )
        db.add(row)
        rows.append((row, resolved))

    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="One of these predictions was just placed. Refresh and try again.")

    try:
        for row, resolved in rows:
            credits.apply_credit(
                db, user.id, -row.wager, "wager", f"Prediction: {bet_label(resolved)}",
                f"solo-wager:{row.id}", reference=f"solo:{row.id}",
            )
    except credits.InsufficientCredits:
        db.rollback()
        raise HTTPException(status_code=400, detail="You don't have enough credits for this slip.")

    db.commit()
    db.refresh(user)
    return {
        "placed": [solo_payload(row) for row, _ in rows],
        "total_wager": total,
        "balance": user.balance,
    }


@router.get("/predictions")
def my_predictions(limit: int = 100, user: User = Depends(verified_user), db: Session = Depends(get_db)):
    limit = max(1, min(limit, 300))
    rows = db.scalars(
        select(SoloBet).where(SoloBet.user_id == user.id).order_by(SoloBet.id.desc()).limit(limit)
    ).all()
    items = [solo_payload(row) for row in rows]
    open_items = [i for i in items if i["status"] == "pending"]
    settled = [i for i in items if i["status"] != "pending"]
    won = sum(1 for i in settled if i["status"] == "won")
    lost = sum(1 for i in settled if i["status"] == "lost")
    net = sum(i["payout"] - i["wager"] for i in settled)
    return {
        "open": open_items,
        "settled": settled,
        "summary": {
            "open_count": len(open_items),
            "open_wager": sum(i["wager"] for i in open_items),
            "won": won,
            "lost": lost,
            "net": net,
        },
        "limits": {"min_bet": credits.MIN_BET, "max_bet": credits.MAX_BET, "max_slip": MAX_SLIP},
    }
