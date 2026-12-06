"""
Solo predictions from before slips existed (see slips.py for placing new
ones). This module keeps the shared helpers (which games are open, labels)
and the read-only list of those older predictions, which still settle and
show up in Slip History.

Originally: bets a person places on their own from the Predictions tab.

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

from fastapi import APIRouter, Depends
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

import credits
import game_data
from accounts import StrictModel, iso, verified_user
from db import get_db
from groups import PICK_WINDOW_CLOSES, PICK_WINDOW_OPENS, PickBody, parse_start
from models import SoloBet, User, utcnow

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
