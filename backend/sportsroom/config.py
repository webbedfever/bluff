"""Sportsroom settings. Defaults live here; admins override any of them from the
Content Studio (saved in sportsroom_settings), so thresholds can be tuned without a deploy."""

import copy
import json

from models import SportsroomSetting, utcnow

DEFAULTS = {
    "enabled": True,              # the background detector
    "min_score": 55,              # an event needs this priority to become a draft
    "record_floor": 40,           # weaker events aren't even recorded
    "stale_hours": 36,            # events older than this are no longer worth a draft
    "max_event_age_hours": 12,    # a development older than this is old news: recorded, never drafted
    "story_ttl_hours": 72,        # published stories leave the site this long after publishing...
                                  # ...unless they carry a later "relevant until" (upcoming tournament games)
    "home_limit": 5,              # stories in the homepage's Top Stories (the pinned one first); the rest are on #stories
    # Player performances: one rating (see sportsroom/performance.py). It decides what reaches review, never
    # what publishes. 30+ points is always reviewed. Two teammates who both qualify share one story.
    "performance": {"min_rating": 48, "review_points": 30, "duos": True, "live": True, "live_valid_minutes": 30,
                    "fresh_hours": 2},     # a final-game performance post is stale this long after the game ended
    "player": {
        "scoring_abs": 40,        # 40+ points is a story for anyone
        "breakout_min": 25,       # a breakout needs at least this many points…
        "breakout_over_avg": 12,  # …and this many above the player's season average
        "breakout_min_gp": 5,     # (only once a player has this many games, so the average means something)
        "efficient_fga": 12,
        "efficient_fg_pct": 70,
        "efficient_pts": 25,
        "big_double_pts": 30,
        "big_double_reb": 15,
    },
    "team": {
        "blowout_margin": 30,
        "comeback_deficit": 18,
        "offense_pts": 140,
        "defense_opp_pts": 85,
        "streak_marks": [5, 7, 10, 12, 15, 20],
    },
    "night": {"enabled": True, "top": 3, "min_games": 3},
    "writer": "auto",             # auto · anthropic · openai · template
    "x_long_posts": False,        # Bluff's X account has Premium: posts may run past 280 characters
    "injury_report": {            # one report per game on today's slate (only the two teams in it), 3 hours before tip-off
        "enabled": True, "hours_before_tip": 3, "max_feed_age_min": 30,
    },
    "player_status": {            # designation changes on game day: every rostered player, each its own post. Independent
        "enabled": True,          # of the game's injury report: an update never waits for the report to be posted.
    },
    "player_available": {         # "<Player> is available tonight against the <Team>.": only for a player on that game's report
        "enabled": True,
    },
    "lineups": {"enabled": True},                 # confirmed starting fives (PropLine)
    "tournament": {"enabled": True, "previews": True, "preview_hours_before": 24},              # NBA Cup knockouts, Play-In, playoffs
    "standings": {"enabled": True, "min_games": 15},
    "records": {"enabled": True, "min_n": 8, "min_season_games": 15, "cooldown_days": 7},
    # Publish without waiting for an admin, per category. A story only goes out by itself after passing
    # every check (verified data, fact check, fits one post, still timely, X connected); otherwise it
    # waits for approval like any other draft. News from reporters always needs an admin.
    "auto_publish_paused": False,  # Kill Switch: nothing publishes by itself while on (category choices are kept)
    "auto_publish": {
        "lineups": True, "player_status": True, "player_available": True, "injury_reports": True, "tournament": True,
        "trades": False,          # news-based, so it waits for an admin by default; when on, only fully identified sourced trades post
        "standings": False, "records": False, "performances": False, "team_results": False,
        "multi_game": False, "availability": False,
    },
    "stretch": {                  # multi-game recaps
        "enabled": True, "games": 6, "min_avg_pts": 27, "min_over_season": 6, "thirty_run": 3, "cooldown_days": 7,
        "min_avg_rating": 42, "min_floor": 28,   # consistent all-around runs (per-game rating, see performance.py)
    },
    "availability": {             # injury / return / roster stories from Bluff's roster data
        "enabled": True, "min_ppg": 15, "return_min_missed": 4, "injury_with_game": True,
        "comeback_min_missed": 5,   # "Back like he never left": only after missing this many games, verified
    },
    "trades": {                   # trades from ESPN's NBA news (sportsroom/trades.py); no extra requests
        "enabled": True, "max_age_hours": 24,
    },
    "news": {                     # reporter feeds (X API); every item goes through admin approval
        "enabled": False, "min_relevance": 60, "credit": "Per @{handle}", "min_ppg_for_injury": 8,
        "merge_hours": 48, "monthly_read_cap": 2000, "block_words": [],
        "follow_up_days": 7, "follow_up_min_new_words": 5, "follow_up_mode": "reply",  # reply (thread under Bluff's post) · standalone
    },
}


def _merge(base, extra):
    out = copy.deepcopy(base)
    for k, v in (extra or {}).items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = _merge(out[k], v)
        elif k in out:
            out[k] = v
    return out


def get_setting(db, key, default=None):
    row = db.get(SportsroomSetting, key)
    if row is None:
        return default
    try:
        return json.loads(row.value)
    except ValueError:
        return default


def put_setting(db, key, value):
    row = db.get(SportsroomSetting, key)
    text = json.dumps(value)
    if row is None:
        db.add(SportsroomSetting(key=key, value=text, updated_at=utcnow()))
    else:
        row.value = text
        row.updated_at = utcnow()


# One-time changes to settings an admin saved before a default changed (applied once, then remembered).
MIGRATIONS = (
    # Injury reports moved from 2 to 3 hours before tip-off. A saved 2 was the old default, not a choice.
    ("injury_report_3h", lambda c: c.get("injury_report", {}).get("hours_before_tip") == 2,
     lambda c: c["injury_report"].__setitem__("hours_before_tip", 3)),
)


def _migrate(db, stored):
    done = set(get_setting(db, "config_migrations", []) or [])
    todo = [m for m in MIGRATIONS if m[0] not in done]
    if not todo:
        return stored
    for name, applies, apply in todo:
        if applies(stored):
            apply(stored)
        done.add(name)
    put_setting(db, "config", stored)
    put_setting(db, "config_migrations", sorted(done))
    db.flush()
    return stored


def load(db):
    stored = get_setting(db, "config", {}) or {}
    if stored:
        stored = _migrate(db, stored)
    return _merge(DEFAULTS, stored)


def save(db, changes):
    """Only known keys are kept, with the default's type."""
    current = get_setting(db, "config", {}) or {}
    merged = _merge(DEFAULTS, _merge(_merge(DEFAULTS, current), changes))
    put_setting(db, "config", merged)
    return merged
