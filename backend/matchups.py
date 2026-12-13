"""
NBA 2K Matchups: a private tool, invisible to everyone who hasn't unlocked it.

The unlock: one permanent code, typed into the ordinary Promo code box. The code is not in this
repository. Only a slow, salted hash of it is (UNLOCK_HASH below), so the code works on every
server without any setting, and reading the source doesn't give it away. MATCHUPS_UNLOCK_CODE,
if set, is accepted too (not needed). An unlocked account gets a UserEntitlement row, so it stays
unlocked on every device and after signing out and back in.

Nothing about the feature is in the public website. Its page script, styles and player photos live
in feature_files/2k_matchups/ and are only served, by the routes below, to an unlocked account. To
anyone else (signed out, unverified, not unlocked) every route here answers 404 Not Found, exactly
like a URL that doesn't exist, and none of them appear in the API docs.
"""

import hashlib
import json
import os
import random
import re
import secrets
from pathlib import Path

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import matchmaking
from accounts import StrictModel, current_user
from db import get_db
from models import User, UserEntitlement, utcnow

FEATURE = "2k_matchups"
router = APIRouter(include_in_schema=False)          # not listed in /docs or /openapi.json
FILES = Path(__file__).resolve().parent / "feature_files" / FEATURE
PHOTOS = FILES / "photos"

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

# scrypt(code, salt, n=2**16, r=8, p=1): about a quarter second and 64 MB per guess, which makes
# guessing the code from this hash slow and expensive (not impossible: codes are short).
UNLOCK_SALT = bytes.fromhex("6be5f11aa60e51ae6d796289e07ba072")
UNLOCK_HASH = bytes.fromhex("7b8e37ddb31410118e6a104b70cb6ccba7fa133682214eaf7b078b5cff81b776")
REAL_SALT, REAL_HASH = UNLOCK_SALT, UNLOCK_HASH
CODE_SHAPE = re.compile(r"^[A-Z]{4}-[0-9]{4}$")


def _hash(code):
    return hashlib.scrypt(code.encode(), salt=UNLOCK_SALT, n=2**16, r=8, p=1, maxmem=128 * 1024 * 1024, dklen=32)


def is_unlock_code(text):
    code = str(text or "").strip().upper()
    if not CODE_SHAPE.match(code):
        return False                                    # not even promo-code shaped: no need to hash
    extra = os.getenv("MATCHUPS_UNLOCK_CODE", "").strip().upper()
    if extra and secrets.compare_digest(code, extra):
        return True
    return secrets.compare_digest(_hash(code), UNLOCK_HASH)


def compare_real(code):
    """True only for the real unlock code, by the stored hash (even when tests swap UNLOCK_*). For the repo scan test."""
    digest = hashlib.scrypt(str(code).strip().upper().encode(), salt=REAL_SALT, n=2**16, r=8, p=1,
                            maxmem=128 * 1024 * 1024, dklen=32)
    return secrets.compare_digest(digest, REAL_HASH)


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


def entitled_user(authorization: str | None = Header(default=None), db: Session = Depends(get_db)):
    """The signed-in, verified, unlocked account. Anyone else gets 404, as if nothing were here."""
    try:
        user = current_user(authorization, db)
    except HTTPException:
        user = None
    if user is None or user.email_verified_at is None or not has_feature(db, user.id):
        raise HTTPException(status_code=404, detail="Not Found")
    return user


# =========================================================
# Routes (all need the unlock)
# =========================================================

class RollBody(StrictModel):
    balanced: bool = False           # same tier for both teams (the command-line "restrictions")


PRIVATE = {"Cache-Control": "private, no-store"}


@router.get("/api/features/2k_matchups/client.js")
def client_js(_user: User = Depends(entitled_user)):
    return FileResponse(FILES / "client.js", media_type="text/javascript", headers=PRIVATE)


@router.get("/api/features/2k_matchups/client.css")
def client_css(_user: User = Depends(entitled_user)):
    return FileResponse(FILES / "client.css", media_type="text/css", headers=PRIVATE)


@router.get("/api/matchups/photos")
def photo_list(_user: User = Depends(entitled_user)):
    try:
        data = json.loads((PHOTOS / "manifest.json").read_text())
        teams, version = data["teams"], data.get("version", 1)
    except (OSError, ValueError, KeyError):
        teams, version = {}, 1
    return Response(json.dumps({"teams": teams, "version": version}), media_type="application/json", headers=PRIVATE)


SAFE_PART = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*(?:\.(?:webp|png))?$")


@router.get("/api/matchups/photos/{slug}/{name}")
def photo(slug: str, name: str, _user: User = Depends(entitled_user)):
    path = PHOTOS / slug / name
    if not SAFE_PART.match(slug) or not SAFE_PART.match(name) or "." not in name or not path.is_file():
        raise HTTPException(status_code=404, detail="Not Found")
    media = "image/webp" if name.endswith(".webp") else "image/png"
    return FileResponse(path, media_type=media, headers={"Cache-Control": "private, max-age=604800"})


@router.get("/api/matchups/teams")
def all_teams(_user: User = Depends(entitled_user)):
    return {"teams": [team_payload(name, data) for name, data in sorted(matchmaking.teams.items(), key=lambda kv: kv[1]["id"])]}


@router.post("/api/matchups/roll")
def roll(body: RollBody, _user: User = Depends(entitled_user)):
    name1, data1, name2, data2 = matchmaking.roll(body.balanced, rng=random.SystemRandom())
    return {"balanced": body.balanced, "teams": [team_payload(name1, data1), team_payload(name2, data2)]}
