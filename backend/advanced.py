"""Bluff — Advanced stats: admin-only for now.

Everyone else sees "soon to be implemented" on the site, and this API answers them 404 (as if nothing
were here), so hiding the link isn't the only lock.

  GET /api/advanced/preview/client.js|client.css   the chart preview (labeled sample data)
  GET /api/advanced/players/{player_id}             real numbers for one player's charts (advanced_player.py)
  GET /api/advanced/games/{game_id}                 real play-by-play analytics for one game:
                                                    on/off, clutch, lineups, shot distances, quarters,
                                                    passing, and a check against the box score
  POST /api/advanced/mock-lineup                    2-5 players over chosen games: real numbers only
"""

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

import advanced_player
import nba_analytics
import nba_data
from accounts import admin_or_404
from models import User

router = APIRouter(include_in_schema=False)
FILES = Path(__file__).resolve().parent / "feature_files" / "advanced_preview"
PRIVATE = {"Cache-Control": "private, no-store"}


@router.get("/api/advanced/preview/client.js")
def preview_js(_admin: User = Depends(admin_or_404)):
    return FileResponse(FILES / "client.js", media_type="text/javascript", headers=PRIVATE)


@router.get("/api/advanced/preview/client.css")
def preview_css(_admin: User = Depends(admin_or_404)):
    return FileResponse(FILES / "client.css", media_type="text/css", headers=PRIVATE)


@router.get("/api/advanced/games/{game_id}")
def game_analytics(game_id: str, _admin: User = Depends(admin_or_404)):
    if not game_id.isdigit():
        raise HTTPException(status_code=404, detail="Not Found")
    game = nba_data.game_data_for(game_id)
    if not game:
        raise HTTPException(status_code=409, detail="This game isn't in Bluff's archive yet; try again in a minute.")
    if not game.get("plays"):
        raise HTTPException(status_code=409, detail="ESPN has no play-by-play for this game.")
    return {
        "game_id": game_id,
        "final": bool(game.get("final")),
        "box_score_check": nba_analytics.validate(game),
        "on_off": nba_analytics.on_off([game]),
        "clutch": nba_analytics.clutch(game),
        "lineups": nba_analytics.lineup_ratings([game]),
        "shots": nba_analytics.shot_profile([game]),
        "quarters": nba_analytics.quarter_splits(game),
        "passing": nba_analytics.passing([game]),
    }


@router.get("/api/advanced/players/{player_id}")
def player_advanced(player_id: str, _admin: User = Depends(admin_or_404)):
    """Real numbers for the player's Advanced page (advanced_player.py lists every source and formula)."""
    if not player_id.isdigit():
        raise HTTPException(status_code=404, detail="Not Found")
    return advanced_player.report(player_id)


class MockLineupBody(BaseModel):
    game_ids: list[str] = Field(min_length=1, max_length=30)
    players: list[str] = Field(min_length=2, max_length=5)


@router.post("/api/advanced/mock-lineup")
def mock_lineup(body: MockLineupBody, _admin: User = Depends(admin_or_404)):
    """Any 2-5 players over the given games: each one's real on/off numbers, plus their real minutes together.
    Never a summed or averaged "lineup rating" (see nba_analytics.mock_lineup)."""
    games = []
    for gid in body.game_ids:
        if not gid.isdigit():
            raise HTTPException(status_code=422, detail="Game ids are numbers.")
        g = nba_data.game_data_for(gid)
        if g and g.get("plays"):
            games.append(g)
    if not games:
        raise HTTPException(status_code=409, detail="None of these games are in Bluff's archive with play-by-play.")
    return {"games_used": len(games), **nba_analytics.mock_lineup(body.players, games)}
