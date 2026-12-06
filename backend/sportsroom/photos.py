"""Licensed player and team photos, and the checks that keep them truthful.

Where photos come from
  Only from sources Bluff has the right to publish:
    * an admin uploads one after confirming the license and entering the credit, or
    * a licensed provider's API (see LicensedProvider below) once Bluff has an agreement and credentials.
  Nothing here downloads pictures from the open web, ESPN, NBA.com or team sites: a picture being
  publicly reachable doesn't mean Bluff may publish it.

What keeps a photo truthful
  Every photo records what it shows: the team uniform and the jersey number (plus season / date).
  A photo is only used while that is still true for the story, checked against Bluff's own data
  (the game's box score for game stories, the current team roster otherwise), at drafting time AND
  again right before publishing. After a trade or a number change, the old photo silently stops
  qualifying; the Studio says why and the poster falls back to the designed graphic. There are no
  hard-coded per-player corrections: the roster data decides.

  Optional extra check: with OPENAI_API_KEY set and "photo_vision" on, a vision model reads the
  number and the lettering printed on the uniform (it is told not to identify the person). A
  disagreement with what the admin entered marks the photo "mismatch" and keeps it out of posters
  until an admin looks at it and overrides.
"""

import base64
import io
import json
import os
import re

from sqlalchemy import select

from models import PlayerPhoto, utcnow

MIN_LONG_SIDE = 1000        # sharp at 1080 px wide on X
MIN_SHORT_SIDE = 700
MAX_SIDE = 2600


class PhotoError(ValueError):
    pass


# ---------------------------------------------------------
# Identity (Bluff's backend is the source of truth)
# ---------------------------------------------------------

def norm_jersey(value):
    v = str(value or "").strip().lstrip("#")
    return str(int(v)) if v.isdigit() else (v or None)


def roster_identity(player_id):
    """{"team", "jersey", "name"} from Bluff's cached team rosters, or None if the player isn't on one."""
    try:
        import nba_data
        player, team = nba_data.roster_entry(str(player_id))
    except Exception:
        return None
    if not player or not team:
        return None
    return {"team": team["abbr"], "jersey": norm_jersey(player.get("jersey")), "name": player.get("name")}


def story_identity(facts):
    """Who/what the story's picture must show: the team and number in the story's own verified facts."""
    p = facts.get("player") or {}
    if p.get("id"):
        team = p.get("team") or (facts.get("team") or {}).get("abbr")
        if facts.get("kind") in ("roster_move", "news_transaction") and facts.get("to_team"):
            team = facts["to_team"].get("abbr")
        return {"subject": "player", "player_id": str(p["id"]), "team": team, "jersey": norm_jersey(p.get("jersey")),
                "name": p.get("name")}
    team = facts.get("team") or {}
    if team.get("abbr"):
        return {"subject": "team", "team": team["abbr"]}
    return None


def eligible(photo, ident):
    """(True, "") or (False, why). Unknown on either side never counts as a match for the team."""
    if not photo.active:
        return False, "photo is switched off"
    if not photo.rights_confirmed_at:
        return False, "license not confirmed"
    if photo.check_status == "mismatch":
        return False, f"the uniform check disagreed ({photo.check_note or 'see the photo library'})"
    if not ident or not ident.get("team"):
        return False, "the story doesn't say which team"
    if ident["subject"] == "player":
        if photo.subject != "player" or str(photo.player_id) != str(ident["player_id"]):
            return False, "a different player"
        if photo.team_abbr != ident["team"]:
            return False, f"shows a {photo.team_abbr} uniform; the story has him with {ident['team']}"
        if ident.get("jersey") and photo.jersey and norm_jersey(photo.jersey) != ident["jersey"]:
            return False, f"shows #{photo.jersey}; he wears #{ident['jersey']} now"
        if ident.get("jersey") and not photo.jersey:
            return False, "the photo's jersey number wasn't recorded"
        return True, ""
    if photo.subject != "team" or photo.team_abbr != ident["team"]:
        return False, "a different team"
    return True, ""


def _rank(photo):
    return (photo.season or "", photo.taken_on or "", photo.created_at)


def pick(db, facts):
    """The best licensed photo for a story -> (photo or None, note for the admin)."""
    ident = story_identity(facts)
    if not ident:
        return None, "No photo: this story has no single player or team."
    if ident["subject"] == "player":
        rows = db.scalars(select(PlayerPhoto).where(PlayerPhoto.player_id == ident["player_id"])).all()
        who = ident.get("name") or "this player"
    else:
        rows = db.scalars(select(PlayerPhoto).where(PlayerPhoto.subject == "team", PlayerPhoto.team_abbr == ident["team"])).all()
        who = ident["team"]
    if not rows:
        return None, f"No licensed photo of {who} in the library yet, so the poster uses the designed graphic."
    reasons = []
    for photo in sorted(rows, key=_rank, reverse=True):
        ok, why = eligible(photo, ident)
        if ok:
            return photo, f"Photo #{photo.id} ({photo.team_abbr}{' #' + photo.jersey if photo.jersey else ''}, {photo.credit})."
        reasons.append(f"#{photo.id}: {why}")
    return None, f"No usable photo of {who}: " + "; ".join(reasons[:3]) + ". The poster uses the designed graphic."


def recheck(db, story, facts):
    """Right before approval/publishing: is the story's library photo still right? -> problem text or None."""
    if not story.photo_id:
        return None
    photo = db.get(PlayerPhoto, story.photo_id)
    if photo is None:
        return "its photo was deleted from the library; re-render the poster"
    ok, why = eligible(photo, story_identity(facts))
    if not ok:
        return f"its photo no longer fits ({why}); re-render the poster"
    now = roster_identity(photo.player_id) if photo.subject == "player" else None
    game_story = bool(facts.get("game_id"))
    if now and not game_story and (now["team"] != photo.team_abbr or (now["jersey"] and photo.jersey and now["jersey"] != norm_jersey(photo.jersey))):
        return f"the roster now has him with {now['team']} #{now['jersey'] or '?'}; the photo shows {photo.team_abbr} #{photo.jersey}"
    return None


# ---------------------------------------------------------
# Adding photos
# ---------------------------------------------------------

def prepare(raw):
    """Decode, check the size, strip metadata, re-encode. -> (jpeg bytes, width, height)."""
    from PIL import Image, ImageOps
    try:
        img = Image.open(io.BytesIO(raw))
        img.verify()
        img = ImageOps.exif_transpose(Image.open(io.BytesIO(raw))).convert("RGB")
    except Exception as error:
        raise PhotoError("That file isn't a picture Bluff can use (JPG, PNG or WebP).") from error
    w, h = img.size
    if max(w, h) < MIN_LONG_SIDE or min(w, h) < MIN_SHORT_SIDE:
        raise PhotoError(f"That photo is {w}×{h}. Use at least {MIN_SHORT_SIDE}×{MIN_LONG_SIDE} so posters stay sharp (nothing is ever stretched).")
    img.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=92, subsampling=0, optimize=True)
    return out.getvalue(), img.width, img.height


def add(db, user, raw, *, subject, team_abbr, credit, player_id=None, jersey=None, season=None, taken_on=None,
        license_note=None, source="upload", source_ref=None, known_teams=None, check_uniform=False):
    """Store a licensed photo. The admin's rights confirmation is required by the caller (API)."""
    subject = subject if subject in ("player", "team") else "player"
    team_abbr = str(team_abbr or "").upper().strip()
    if known_teams is not None and team_abbr not in known_teams:
        raise PhotoError("Pick the team whose uniform is in the photo.")
    credit = str(credit or "").strip()[:160]
    if len(credit) < 2:
        raise PhotoError("Add the photo credit (photographer / agency), as the license requires.")
    if subject == "player":
        if not str(player_id or "").isdigit():
            raise PhotoError("Pick the player in the photo.")
        jersey = norm_jersey(jersey)
        if not jersey or not re.fullmatch(r"\d{1,2}|00", jersey):
            raise PhotoError("Enter the jersey number visible in the photo.")
    if season and not re.fullmatch(r"\d{4}-\d{2}", season):
        raise PhotoError("Season looks like 2026-27.")
    if taken_on and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", taken_on):
        raise PhotoError("Date looks like 2026-12-01.")
    data, w, h = prepare(raw)
    name = None
    if subject == "player":
        ident = roster_identity(player_id)
        name = ident["name"] if ident else None
    photo = PlayerPhoto(subject=subject, player_id=str(player_id) if subject == "player" else None, player_name=name,
                        team_abbr=team_abbr, jersey=jersey if subject == "player" else None, season=season, taken_on=taken_on,
                        credit=credit, source=source, source_ref=source_ref, license_note=(license_note or "")[:300] or None,
                        rights_confirmed_by=user.id if user else None, rights_confirmed_at=utcnow(),
                        data=data, width=w, height=h)
    if subject == "player" and check_uniform:
        status, note = vision_check(data, team_abbr, jersey)
        photo.check_status, photo.check_note = status, note
    db.add(photo)
    db.flush()
    return photo


def current_note(photo):
    """What the admin should know about this photo today (trade / number change since it was taken)."""
    if photo.subject != "player":
        return None
    now = roster_identity(photo.player_id)
    if not now:
        return "Not on a current roster in Bluff's data."
    if now["team"] != photo.team_abbr:
        return f"Outdated: he's on {now['team']} now. Used only for stories about his {photo.team_abbr} games."
    if now["jersey"] and photo.jersey and now["jersey"] != norm_jersey(photo.jersey):
        return f"Outdated: he wears #{now['jersey']} now. Used only for stories about games in #{photo.jersey}."
    return None


def payload(photo):
    return {"id": photo.id, "subject": photo.subject, "player_id": photo.player_id, "player_name": photo.player_name,
            "team": photo.team_abbr, "jersey": photo.jersey, "season": photo.season, "taken_on": photo.taken_on,
            "credit": photo.credit, "source": photo.source, "license_note": photo.license_note,
            "width": photo.width, "height": photo.height, "active": photo.active,
            "check_status": photo.check_status, "check_note": photo.check_note, "note": current_note(photo),
            "url": f"/api/studio/photos/{photo.id}.jpg"}


# ---------------------------------------------------------
# Optional uniform check (reads printed text only; no face recognition)
# ---------------------------------------------------------

VISION_PROMPT = """Look only at the basketball uniform in this photo. Report the jersey NUMBER and any team
lettering printed on the jersey (city or team name). Do not identify, name or describe the person.
Return JSON: {"number": "<digits or null>", "lettering": "<text or null>", "readable": true|false}"""


def vision_check(data, team_abbr, jersey):
    """-> (check_status, note). Never blocks an upload when the check can't run."""
    key = os.getenv("OPENAI_API_KEY", "").strip()
    if not key:
        return "unchecked", "Uniform check off (no OPENAI_API_KEY)."
    import requests
    model = os.getenv("SPORTSROOM_VISION_MODEL", "gpt-4.1-mini").strip()
    try:
        r = requests.post("https://api.openai.com/v1/chat/completions", timeout=40,
                          headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                          json={"model": model, "temperature": 0, "response_format": {"type": "json_object"},
                                "messages": [{"role": "user", "content": [
                                    {"type": "text", "text": VISION_PROMPT},
                                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(data).decode(),
                                                                        "detail": "low"}}]}]})
        r.raise_for_status()
        seen = json.loads(r.json()["choices"][0]["message"]["content"])
    except Exception as error:  # noqa: BLE001
        return "unchecked", f"Uniform check unavailable: {str(error)[:120]}"
    return compare_uniform(seen, team_abbr, jersey)


def compare_uniform(seen, team_abbr, jersey):
    number = norm_jersey(seen.get("number"))
    lettering = str(seen.get("lettering") or "").lower()
    if not seen.get("readable") or (not number and not lettering):
        return "unchecked", "The uniform couldn't be read; check it yourself."
    problems = []
    if number and jersey and number != norm_jersey(jersey):
        problems.append(f"number reads #{number}, you entered #{jersey}")
    if lettering:
        try:
            import nba_data
            t = nba_data.team_by_abbr(team_abbr) or {}
        except Exception:
            t = {}
        words = {w.lower() for w in re.findall(r"[A-Za-z]{3,}", " ".join(str(t.get(k) or "") for k in ("name", "short", "location", "abbr")))}
        if words and not any(w in lettering for w in words):
            problems.append(f"lettering reads \"{seen.get('lettering')}\", not {team_abbr}")
    if problems:
        return "mismatch", "; ".join(problems)
    return "match", f"Uniform reads #{number or '?'} {seen.get('lettering') or ''}".strip()


# ---------------------------------------------------------
# Licensed provider adapters (off until Bluff has an agreement)
# ---------------------------------------------------------

class LicensedProvider:
    """Interface for an agency whose license covers Bluff's use (website + social posts).

    A provider returns candidate photos WITH their license terms; Bluff stores the ones an admin picks via
    add(..., source=<name>, source_ref=<asset id>, license_note=<terms>). Implement search() and download()
    for the agency Bluff signs with. Getty's NBA collection needs Getty's prior approval and editorial
    images can't be used for promotion, so the agreement must explicitly cover Bluff's X account."""

    name = "none"

    def configured(self):
        return False

    def search(self, player_name, team_abbr, since=None):
        raise PhotoError(f"{self.name}: no licensed photo provider is set up yet.")

    def download(self, asset_id):
        raise PhotoError(f"{self.name}: no licensed photo provider is set up yet.")


def provider():
    """The configured provider (none today). Set SPORTSROOM_PHOTO_PROVIDER once one is implemented and licensed."""
    return LicensedProvider()
