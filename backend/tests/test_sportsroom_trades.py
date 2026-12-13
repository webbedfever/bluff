"""Trades from ESPN's NBA news, and NBA Cup champion stories (text for X, a graphic on the website only)."""

import json
from datetime import timedelta

from sqlalchemy import select

import db as db_module
from models import Story, StoryEvent, utcnow
from sportsroom import art, config, detect, detect_live, detect_more, news, service, trades, writer
from tests.test_sportsroom_v3 import CFG, box, ctx, tgame
from tests.test_sportsroom import TEAMS

TEAM_LIST = [
    {"abbr": "BKN", "name": "Brooklyn Nets", "short": "Nets", "location": "Brooklyn", "color": "000000", "alt_color": "ffffff"},
    {"abbr": "NOP", "name": "New Orleans Pelicans", "short": "Pelicans", "location": "New Orleans", "color": "0c2340", "alt_color": "85714d"},
    {"abbr": "GSW", "name": "Golden State Warriors", "short": "Warriors", "location": "Golden State", "color": "1d428a", "alt_color": "ffc72c"},
    {"abbr": "BOS", "name": "Boston Celtics", "short": "Celtics", "location": "Boston", "color": "007a33", "alt_color": "ba9653"},
    {"abbr": "SAS", "name": "San Antonio Spurs", "short": "Spurs", "location": "San Antonio", "color": "c4ced4", "alt_color": "000000"},
]
PLAYERS = [
    {"id": "4066336", "name": "Michael Porter Jr.", "team": "BKN"}, {"id": "3133601", "name": "Terance Mann", "team": "BKN"},
    {"id": "4278049", "name": "Trey Murphy III", "team": "NOP"}, {"id": "4277956", "name": "Jordan Poole", "team": "NOP"},
    {"id": "4433247", "name": "Jonathan Kuminga", "team": "GSW"},
]
PPG = {"4066336": 24.1, "4278049": 21.0, "4277956": 17.4, "3133601": 7.2, "4433247": 15.0}
DIR = news.Directory(PLAYERS, TEAM_LIST, PPG.get)

MPJ = {"id": "47711001", "headline": "Sources: Nets trading Porter Jr., picks to Pelicans for Murphy, Poole",
       "description": "The Brooklyn Nets are trading Michael Porter Jr., Terance Mann, two first-round picks and two second-round picks "
                      "to the New Orleans Pelicans for Trey Murphy III and Jordan Poole, sources told ESPN's Shams Charania on Tuesday.",
       "teams": ["BKN", "NOP"], "athletes": ["4066336", "4278049"]}
EXPECTED = ("Trade:\nThe Brooklyn Nets are trading Michael Porter Jr., Terance Mann, two first-round picks and two second-round picks "
            "to the New Orleans Pelicans for Trey Murphy III and Jordan Poole, per @ShamsCharania.")


def art_at(hours_ago, **kw):
    return {**MPJ, "published": (utcnow() - timedelta(hours=hours_ago)).replace(microsecond=0).isoformat() + "Z", **kw}


# ---------------------------------------------------------
# Reading the article
# ---------------------------------------------------------

def test_the_porter_murphy_report_reads_as_a_two_team_trade_with_picks():
    t, why = trades.parse(MPJ, DIR)
    assert why is None
    assert (t["team_a"]["abbr"], t["team_b"]["abbr"], t["stage"], t["handle"]) == ("BKN", "NOP", "agreed", "ShamsCharania")
    assert [x.get("name") or x.get("text") for x in t["sends_a"]] == ["Michael Porter Jr.", "Terance Mann", "two first-round picks", "two second-round picks"]
    assert [x["name"] for x in t["sends_b"]] == ["Trey Murphy III", "Jordan Poole"]


def test_the_story_matches_the_requested_format():
    t, _ = trades.parse(MPJ, DIR)
    facts, key, score = trades.facts_for(t, MPJ, DIR, utcnow())
    d = writer.template_write(facts, key)
    assert d["caption"] == EXPECTED
    assert d["headline"] == "Trade: Michael Porter Jr. headed to the Pelicans"
    assert writer.check(d, facts, ([p["name"] for p in PLAYERS], TEAM_LIST)) == []
    assert facts["verified"] is True and facts["first_round_picks"] == 1 and score >= 85


def test_acquire_wording_and_completed_trades():
    a = {"id": "2", "headline": "Warriors land Murphy", "description": "The Golden State Warriors have acquired Trey Murphy III from the "
         "New Orleans Pelicans for Jonathan Kuminga and a 2028 first-round pick (top-10 protected), sources told ESPN."}
    t, _ = trades.parse(a, DIR)
    assert (t["team_a"]["abbr"], t["team_b"]["abbr"], t["stage"], t["outlet"], t["handle"]) == ("GSW", "NOP", "completed", "ESPN", None)
    facts, key, _ = trades.facts_for(t, a, DIR, utcnow())
    cap = writer.template_write(facts, key)["caption"]
    assert cap == ("Trade:\nThe Golden State Warriors have traded Jonathan Kuminga and a 2028 first-round pick (top-10 protected) "
                   "to the New Orleans Pelicans for Trey Murphy III, per ESPN.")


def test_rumors_talks_and_denials_are_never_trades():
    for text in ("The Golden State Warriors could trade Jonathan Kuminga to the New Orleans Pelicans for Trey Murphy III, sources said.",
                 "The Golden State Warriors are in talks to trade Jonathan Kuminga to the New Orleans Pelicans for Trey Murphy III.",
                 "The Golden State Warriors are not trading Jonathan Kuminga to the New Orleans Pelicans, sources told ESPN.",
                 "The Golden State Warriors would be trading Jonathan Kuminga to the New Orleans Pelicans for Trey Murphy III in this proposal.",
                 "Mock trade: the Golden State Warriors trade Jonathan Kuminga to the New Orleans Pelicans for Trey Murphy III."):
        t, _ = trades.parse({"id": "x", "headline": "Trade buzz", "description": text}, DIR)
        assert t is None, text


def test_a_player_bluff_cannot_find_or_a_three_team_deal_waits_for_an_admin():
    a = {"id": "3", "headline": "Three-team deal", "description": "In a three-team trade, the Brooklyn Nets are trading Michael Porter Jr. "
         "to the New Orleans Pelicans for Trey Murphy III and Zed Unknownman, sources told ESPN's Shams Charania."}
    t, _ = trades.parse(a, DIR)
    facts, _, _ = trades.facts_for(t, a, DIR, utcnow())
    texts = " ".join(n["text"] for n in facts["_review"])
    assert facts["verified"] is False and "Zed Unknownman" in texts and "multi-team" in texts


# ---------------------------------------------------------
# Detection: never old news, never twice
# ---------------------------------------------------------

def test_first_run_is_a_snapshot_so_the_porter_trade_never_comes_back(db_url):
    db_module.init_db(db_url)
    with db_module.SessionLocal() as db:
        already = [art_at(30)]                                         # the Murphy/Porter report, posted by hand two days ago
        snapshot_at = utcnow() - timedelta(hours=1)
        assert trades.trade_events(db, already, DIR, CFG, now=snapshot_at) == []   # first run (deploy): snapshot only
        assert trades.trade_events(db, already, DIR, CFG) == []                    # and it stays old news
        new = {**art_at(0.2), "id": "47711999"}
        new["description"] = new["description"].replace("Tuesday", "Thursday")
        # Even a fresh article about the same trade, published after the snapshot, is only drafted once.
        first = trades.trade_events(db, already + [new], DIR, CFG)
        assert len(first) == 1 and first[0]["kind"] == "trade"
        again = {**new, "id": "47712000"}
        assert trades.trade_events(db, already + [new, again], DIR, CFG,
                                   recent_trade_players={"4066336"}) == []  # another article about the same deal


def test_old_articles_are_skipped_even_after_the_snapshot(db_url):
    db_module.init_db(db_url)
    with db_module.SessionLocal() as db:
        trades.trade_events(db, [], DIR, CFG)
        assert trades.trade_events(db, [{**art_at(30), "id": "late"}], DIR, CFG) == []     # more than a day old


def test_a_trade_drafts_publishes_as_text_only_and_blocks_the_roster_duplicate(db_url, monkeypatch):
    db_module.init_db(db_url)
    sent = []
    from sportsroom import xclient
    monkeypatch.setattr(xclient, "mode", lambda db=None: "oauth2")
    monkeypatch.setattr(xclient, "create_post", lambda db, text, reply_to=None: sent.append((text, reply_to)) or "1900000000000000001")
    with db_module.SessionLocal() as db:
        cfg = config.load(db)
        cfg["enabled"] = True
        assert cfg["auto_publish"]["trades"] is False          # news-based: waits for an admin unless switched on
        cfg["auto_publish"]["trades"] = True                    # the admin switched it on in Studio
        trades.trade_events(db, [], DIR, cfg, now=utcnow() - timedelta(hours=1))   # snapshot
        db.commit()
        events = trades.trade_events(db, [{**art_at(0.5), "id": "new-1"}], DIR, cfg)
        detect.record(db, events, cfg)
        db.commit()
        service.draft_pending(db, cfg)
        story = db.scalar(select(Story).where(Story.kind == "trade"))
        assert story.caption == EXPECTED
        assert story.status in ("published", "publishing"), story.review_json
        assert art.for_story("trade", json.loads(story.facts_json))["type"] == "trade"     # website graphic
        assert sent == [(EXPECTED, None)]                               # X gets the text and nothing else (create_post has no media)
        # Later, both rosters change: no second "joins the roster" story for the same players.
        assert detect_more.traded_recently(db) >= {"4066336", "4278049"}


# ---------------------------------------------------------
# NBA Cup champions
# ---------------------------------------------------------

def test_the_cup_final_is_a_championship_story_with_its_own_graphic():
    TEAMS.update({"BOS": {"abbr": "BOS", "name": "Boston Celtics", "short": "Celtics", "color": "007a33", "alt_color": "ba9653"},
                  "SAS": {"abbr": "SAS", "name": "San Antonio Spurs", "short": "Spurs", "color": "c4ced4", "alt_color": "000000"}})
    now = utcnow()
    g = tgame("cup1", "SAS", "BOS", now - timedelta(hours=3), label="NBA Cup · Championship", state="final")
    b = box(game_id="cup1", home=("BOS", 112.0), away=("SAS", 105.0))
    ev = detect_live.tournament_events([g], [b], ctx(), CFG, now)[0]
    f = ev["facts"]
    assert f["sub"] == "cup_champion" and f["winner"]["abbr"] == "BOS"
    seen = set()
    for k in range(12):
        d = writer.template_write(f, f"k{k}")
        seen.add(d["caption"])
        assert writer.check(d, f, ([], list(TEAMS.values()))) == [], d
        assert "Boston Celtics" in d["caption"] and str(f["year"]) in d["caption"] and "112-105" in d["caption"] or "112" in d["caption"]
        assert d["headline"] == f"Celtics are the {f['year']} NBA Cup Champions"
    assert len(seen) >= 2                                                     # a few phrasings, never one fixed text
    a = art.for_story("tournament", f)
    assert (a["type"], a["trophy"], a["team"]["abbr"], a["score"]) == ("champion", "nba-cup", "BOS", "112-105")
    # Semifinals keep the "advance" story and the matchup graphic.
    g2 = tgame("cup0", "SAS", "BOS", now - timedelta(hours=3), label="NBA Cup · Semifinal", state="final")
    f2 = detect_live.tournament_events([g2], [box(game_id="cup0", home=("BOS", 112.0), away=("SAS", 105.0))], ctx(), CFG, now)[0]["facts"]
    assert f2["sub"] == "cup_result" and art.for_story("tournament", f2)["type"] == "tournament"


def test_playoff_and_play_in_results_never_get_the_cup_trophy_or_champion_art():
    now = utcnow()
    g = tgame("p1", "SAS", "BOS", now - timedelta(hours=3), kind="playoffs", label="NBA Finals · Game 7", state="final")
    f = detect_live.tournament_events([g], [box(game_id="p1", home=("BOS", 99.0), away=("SAS", 90.0))], ctx(), CFG, now)[0]["facts"]
    a = art.for_story("tournament", f)
    assert a["type"] == "tournament" and a["trophy"] == "larry-obrien"
