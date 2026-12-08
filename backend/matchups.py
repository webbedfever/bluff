"""
NBA 2K Matchups on the website: the draw from matchmaking.py (team IDs and tiers live
there and only there), behind a permanent per-account unlock.

The unlock: typing the unlock code into the normal Promo code box (promos.py calls
try_unlock first). The code itself is never in this repository: it's the server
setting MATCHUPS_UNLOCK_CODE (Render, and backend/.env locally). Without that
setting, nothing unlocks. An unlocked account has a UserEntitlement row, so it
stays unlocked on every device and after signing out and back in.

Every matchup route checks the unlock on the server; the website only hides the
link for convenience.
"""

import os
import random
import secrets

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import matchmaking
from accounts import StrictModel, verified_user
from db import get_db
from models import User, UserEntitlement, utcnow

FEATURE = "2k_matchups"
router = APIRouter(prefix="/api/matchups", tags=["matchups"])

# matchmaking.py's team names -> how the site shows them, the logo/photo folder slug, and colors.
# (A display table only: IDs and tiers still come from matchmaking.teams.)
META = {
    "Atlanta Hawks": ("Atlanta Hawks", "atlanta-hawks", "ATL", "#E03A3E", "#C1D32F"),
    "Boston Celtics": ("Boston Celtics", "boston-celtics", "BOS", "#007A33", "#BA9653"),
    "Brooklyn Nets": ("Brooklyn Nets", "brooklyn-nets", "BKN", "#000000", "#FFFFFF"),
    "Charlotte Hornets": ("Charlotte Hornets", "charlotte-hornets", "CHA", "#1D1160", "#00788C"),
    "Chicago Bulls": ("Chicago Bulls", "chicago-bulls", "CHI", "#CE1141", "#000000"),
    "Cleveland Cavaliers": ("Cleveland Cavaliers", "cleveland-cavaliers", "CLE", "#860038", "#FDBB30"),
    "Dallas Mavericks": ("Dallas Mavericks", "dallas-mavericks", "DAL", "#00538C", "#B8C4CA"),
    "Denver Nuggets": ("Denver Nuggets", "denver-nuggets", "DEN", "#0E2240", "#FEC524"),
    "Detroit Pistons": ("Detroit Pistons", "detroit-pistons", "DET", "#C8102E", "#1D42BA"),
    "Golden State Warriors": ("Golden State Warriors", "golden-state-warriors", "GSW", "#1D428A", "#FFC72C"),
    "Houston Rockets": ("Houston Rockets", "houston-rockets", "HOU", "#CE1141", "#C4CED4"),
    "Indiana Pacers": ("Indiana Pacers", "indiana-pacers", "IND", "#002D62", "#FDBB30"),
    "Los Angeles Clippers": ("LA Clippers", "los-angeles-clippers", "LAC", "#C8102E", "#1D428A"),
    "Los Angeles Lakers": ("Los Angeles Lakers", "los-angeles-lakers", "LAL", "#552583", "#FDB927"),
    "Memphis Grizzlies": ("Memphis Grizzlies", "memphis-grizzlies", "MEM", "#5D76A9", "#12173F"),
    "Miami Heat": ("Miami Heat", "miami-heat", "MIA", "#98002E", "#F9A01B"),
    "Milwaukee Bucks": ("Milwaukee Bucks", "milwaukee-bucks", "MIL", "#00471B", "#EEE1C6"),
    "Minnesota Timberwolves": ("Minnesota Timberwolves", "minnesota-timberwolves", "MIN", "#0C2340", "#78BE20"),
    "New Orleans Pelicans": ("New Orleans Pelicans", "new-orleans-pelicans", "NOP", "#0C2340", "#C8102E"),
    "New York Knicks": ("New York Knicks", "new-york-knicks", "NYK", "#006BB6", "#F58426"),
    "Oklahoma City Thunder": ("Oklahoma City Thunder", "oklahoma-city-thunder", "OKC", "#007AC1", "#EF3B24"),
    "Orlando Magic": ("Orlando Magic", "orlando-magic", "ORL", "#0077C0", "#C4CED4"),
    "Philadelphia 76ers": ("Philadelphia 76ers", "philadelphia-76ers", "PHI", "#006BB6", "#ED174C"),
    "Phoenix Suns": ("Phoenix Suns", "phoenix-suns", "PHX", "#1D1160", "#E56020"),
    "Portland Trailblazers": ("Portland Trail Blazers", "portland-trail-blazers", "POR", "#E03A3E", "#000000"),
    "Sacramento Kings": ("Sacramento Kings", "sacramento-kings", "SAC", "#5A2D81", "#63727A"),
    "San Antonio Spurs": ("San Antonio Spurs", "san-antonio-spurs", "SAS", "#000000", "#C4CED4"),
    "Toronto Raptors": ("Toronto Raptors", "toronto-raptors", "TOR", "#CE1141", "#000000"),
    "Utah Jazz": ("Utah Jazz", "utah-jazz", "UTA", "#002B5C", "#F9A01B"),
    "Washington Wizards": ("Washington Wizards", "washington-wizards", "WAS", "#002B5C", "#E31837"),
}


def _live_colors(abbr):
    """The team's colors from Bluff's NBA data (ESPN), when it has them; None otherwise."""
    try:
        import nba_data
        team = nba_data.team_by_abbr(abbr) or {}
    except Exception:  # noqa: BLE001 - colors are decoration; never fail a draw over them
        return None
    color, alt = team.get("color"), team.get("alt_color")
    fix = lambda c: ("#" + str(c).lstrip("#")).upper() if c else None  # noqa: E731
    return (fix(color), fix(alt)) if color else None


def team_payload(name, data):
    display, slug, abbr, color, alt = META[name]
    live = _live_colors(abbr)
    if live:
        color, alt = live[0], live[1] or alt
    return {"id": data["id"], "name": display, "tier": data["tier"], "slug": slug, "abbr": abbr,
            "color": color, "alt_color": alt}


# =========================================================
# The unlock
# =========================================================

def unlock_code():
    """The permanent unlock code from the server settings, normalized like promo codes (or None)."""
    code = os.getenv("MATCHUPS_UNLOCK_CODE", "").strip().upper()
    return code or None


def is_unlock_code(text):
    code = unlock_code()
    return bool(code) and secrets.compare_digest(str(text or "").strip().upper(), code)


def has_feature(db, user_id, feature=FEATURE):
    return db.get(UserEntitlement, (user_id, feature)) is not None


def features(db, user_id):
    return sorted(db.scalars(select(UserEntitlement.feature).where(UserEntitlement.user_id == user_id)).all())


def try_unlock(db, user, text):
    """Called by the Promo code box before normal promo codes. Returns the message to show, or None
    when the text isn't the unlock code (then normal promo handling goes on)."""
    if not is_unlock_code(text):
        return None
    if has_feature(db, user.id):
        return "NBA 2K Matchups is already unlocked on your account. Find it under Tools."
    try:
        with db.begin_nested():
            db.add(UserEntitlement(user_id=user.id, feature=FEATURE, source="unlock_code", granted_at=utcnow()))
    except IntegrityError:
        pass                                     # unlocked by a request at the same moment
    db.commit()
    return "NBA 2K Matchups unlocked! Find it under Tools."


def entitled_user(user: User = Depends(verified_user), db: Session = Depends(get_db)):
    if not has_feature(db, user.id):
        raise HTTPException(status_code=403, detail="NBA 2K Matchups is locked on this account.")
    return user


# =========================================================
# Routes (all need the unlock)
# =========================================================

class RollBody(StrictModel):
    balanced: bool = False           # same tier for both teams (the command-line "restrictions")


@router.get("/teams")
def all_teams(_user: User = Depends(entitled_user)):
    return {"teams": [team_payload(name, data) for name, data in sorted(matchmaking.teams.items(), key=lambda kv: kv[1]["id"])]}


@router.post("/roll")
def roll(body: RollBody, _user: User = Depends(entitled_user)):
    name1, data1, name2, data2 = matchmaking.roll(body.balanced, rng=random.SystemRandom())
    return {"balanced": body.balanced, "teams": [team_payload(name1, data1), team_payload(name2, data2)]}
