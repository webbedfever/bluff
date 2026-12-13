"""Team ranks and schedules, player extras, comparisons, game archive, headshots and settings."""

import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import game_data
import game_views
import headshots
import nba_compare
import nba_data
import nba_parse
import nba_teamstats
import user_settings
from tests import nba_fixtures as fx
from tests.test_groups import user
from tests.test_nba_data import nba, warm  # noqa: F401  (fixture)


@pytest.fixture()
def app_client(nba, monkeypatch):  # noqa: F811
    app = nba["client"].app
    for router in (nba_compare.router, headshots.router, user_settings.router, game_views.router):
        app.include_router(router)
    game_data.configure(games=lambda: [], props=lambda: [], summary=lambda _g: None)
    monkeypatch.setattr(nba_data, "get_cached_espn_summary", lambda _gid: None)
    yield nba
    game_data.configure(games=lambda: [], props=lambda: [], summary=lambda _g: None)


def _png(w=300, h=400, color=(200, 30, 30)):
    out = io.BytesIO()
    Image.new("RGB", (w, h), color).save(out, format="PNG")
    return out.getvalue()


# ---------- parsing ----------

def test_birthplaces_become_countries_only_from_bio_text():
    assert nba_parse.birth_info("Miami, FL")["text"] == "Miami, FL - USA"
    mex = nba_parse.birth_info("Sonora, Mexico")
    assert mex["text"] == "Sonora, Mexico" and mex["flag"] == "🇲🇽"
    assert nba_parse.birth_info("Montreal, PQ")["country"] == "Canada"
    assert nba_parse.birth_info("Mostar, Bosnia & Herzegovina")["code"] == "BA"
    unknown = nba_parse.birth_info("Somewhere, Atlantis")
    assert unknown["country"] is None and unknown["flag"] is None      # never guessed
    assert nba_parse.birth_info(None) is None
    # Yang Hansen: ESPN gives no usable country, so the checked fallback is China; nobody else is touched.
    yang = nba_parse.birth_for("Yang  Hansen", nba_parse.birth_info("Zibo"))
    assert (yang["country"], yang["flag"], yang["text"]) == ("China", "🇨🇳", "China")
    assert nba_parse.birth_for("Yang Hansen", None)["code"] == "CN"
    assert nba_parse.birth_for("Someone Else", unknown) is unknown
    assert nba_parse.birth_for("Yang Hansen", mex) is mex                # a real ESPN country always wins


def test_year_card_is_the_ordinal_season():
    assert nba_parse.season_year("8th Season") == "8th Season"
    assert nba_parse.season_year("Rookie") == "1st Season"
    assert nba_parse.season_year(None, 7) == "8th Season"
    assert nba_parse.season_year(None, 0) == "1st Season"
    assert nba_parse.season_year(None, 10) == "11th Season" and nba_parse.season_year(None, 11) == "12th Season"
    assert nba_parse.season_year(None, 1) == "2nd Season" and nba_parse.season_year(None, 2) == "3rd Season"
    assert nba_parse.season_year(None, None) is None


def test_traded_seasons_use_team_ids_and_mark_totals():
    data = {"teams": [{"id": "29", "abbreviation": "MEM"}, {"id": "13", "abbreviation": "LAL"}],
            "categories": [{"name": "averages", "names": ["gamesPlayed", "avgPoints"], "statistics": [
                {"season": {"year": 2025, "displayName": "2024-25"}, "teamId": "29", "teamSlug": "memphis-grizzlies", "stats": ["30", "10"]},
                {"season": {"year": 2025, "displayName": "2024-25"}, "teamId": "13", "teamSlug": "los-angeles-lakers", "stats": ["20", "12"]},
                {"season": {"year": 2025, "displayName": "2024-25"}, "teamSlug": "2024-25 TOTALS", "stats": ["50", "10.8"]},
            ]}]}
    seasons = nba_parse.parse_player_stats(data)["seasons"]
    assert [(s["team"], s["combined"]) for s in seasons] == [("MEM", False), ("LAL", False), ("TOT", True)]


def test_team_advanced_stats_formulas_and_ties():
    own = {"fieldGoalsAttempted": 88, "offensiveRebounds": 10, "turnovers": 13, "freeThrowsAttempted": 25, "points": 115,
           "avgPoints": 115, "fieldGoalsMade": 42, "threePointFieldGoalsMade": 13, "steals": 8, "defensiveRebounds": 33, "assists": 27}
    opp = {"fieldGoalsAttempted": 86, "offensiveRebounds": 11, "turnovers": 14, "freeThrowsAttempted": 22, "points": 110,
           "offensiveRebounds_": 0, "defensiveRebounds": 32}
    d = nba_teamstats.derive({"own": own, "opp": opp})
    poss = ((88 - 10 + 13 + 0.44 * 25) + (86 - 11 + 14 + 0.44 * 22)) / 2
    assert abs(d["ortg"] - round(100 * 115 / poss, 3)) < 0.01 and abs(d["drtg"] - round(100 * 110 / poss, 3)) < 0.01
    assert abs(d["efg_pct"] - round(100 * (42 + 6.5) / 88, 3)) < 0.01
    ranked = nba_teamstats.rank_all({"A": {"drtg": 105.0}, "B": {"drtg": 105.0}, "C": {"drtg": 110.0}})
    assert ranked["A"]["drtg"]["rank"] == ranked["B"]["drtg"]["rank"] == 1 and ranked["C"]["drtg"]["rank"] == 3   # lower is better


# ---------- team pages ----------

def test_team_stats_rank_all_30_and_full_schedule(app_client):
    warm()
    c = app_client["client"]
    pages = {t: c.get(f"/api/nba/teams/{t}").json() for t in ("ATL", "WAS")}
    for page in pages.values():
        keys = [s["key"] for s in page["team_stats"]]
        assert {"fg3_pct", "ortg", "drtg", "stl_pct", "net_rtg", "pace"} <= set(keys)
        assert [s["key"] for s in page["team_stats"] if s["bar"]] == ["fg_pct", "fg3_pct", "ft_pct", "efg_pct", "ts_pct"]
    # Fixture: points rise with list position, so the first team is 30th and the last 1st.
    ppg = {abbr: next(s for s in p["team_stats"] if s["key"] == "ppg")["rank"] for abbr, p in pages.items()}
    assert ppg == {"ATL": 30, "WAS": 1}

    full = c.get("/api/nba/teams/MEM/schedule").json()
    assert len(full["events"]) == 10 and full["wins"] + full["losses"] == 6
    done = [e for e in full["events"] if e["result"]]
    assert all(e["result"] == ("W" if e["won"] else "L") and e["winner"] in (e["home"], e["away"]) for e in done)
    assert c.get("/api/nba/teams/XX/schedule").status_code == 404


def test_old_games_open_from_the_archive_without_waiting_on_a_page(app_client):
    warm()
    c = app_client["client"]
    calls = len(app_client["calls"])
    first = c.get("/api/games/401770290/view").json()
    assert first["pending"] is True and len(app_client["calls"]) == calls     # queued, not fetched by the page
    assert nba_data.tick() == "game:401770290"
    view = c.get("/api/games/401770290/view").json()
    assert view["archived"] is True and view["header"]["home"]["abbr"] == "LAL" and view["header"]["status_state"] == "final"
    assert c.get("/api/games/x1/view").status_code == 404


# ---------- player pages ----------

def test_player_profile_extras(app_client):
    warm()
    c = app_client["client"]
    luka = c.get("/api/nba/players/3945274").json()
    assert luka["birth"]["country"] == "Slovenia" and luka["birth"]["flag"] == "🇸🇮"
    assert [a["headline"] for a in luka["news"]] == ["Doncic scores 40 in Lakers win"]
    assert luka["views"]["last10"]["stats"]["gp"] == 7 and luka["last_game"]["event_id"]
    ranks = luka["views"]["current"]["ranks"]
    assert ranks["pts"]["rank"] == 1 and any(r["rank"] > 3 for r in ranks.values())     # every rank, not just top 3
    assert luka["awards"] is None                     # queued in the background
    warm()
    assert c.get("/api/nba/players/3945274").json()["awards"]["all_nba_1"] == [2020, 2021, 2022, 2024]
    jjj = c.get("/api/nba/players/4277961").json()
    assert jjj["bio"]["college"] == "Michigan State" and jjj["college_logo"].endswith(f"/{sum(map(ord, 'Michigan State'))}.png")
    assert jjj["birth"]["text"] == "Memphis, TN - USA"


def test_last_game_box_score_and_plays(app_client):
    warm()
    c = app_client["client"]
    game_id = c.get("/api/nba/players/3945274").json()["last_game"]["event_id"]
    pending = c.get(f"/api/nba/players/3945274/games/{game_id}").json()
    if pending["pending"]:
        warm()
    game = c.get(f"/api/nba/players/3945274/games/{game_id}").json()
    assert game["pending"] is False and game["header"]["home"]["abbr"] == "LAL" and game["plays"] == []


# ---------- comparisons ----------

def test_compare_players(app_client):
    warm()
    c = app_client["client"]
    r = c.get("/api/nba/compare/players?a=3945274&b=3136193").json()
    stats = {row["key"]: row for row in r["stats"]}
    assert stats["pts"]["a"] == 36.3 and stats["pts"]["b"] == 26.0 and stats["pts"]["leader"] == "a"
    assert [row["label"] for row in r["stats"]] == ["G", "PTS/G", "REB/G", "AST/G", "STL/G", "BLK/G", "FG%", "3P%", "FT%", "eFG%", "TS%"]
    assert stats["efg_pct"]["a"] is not None
    h2h = r["head_to_head"]
    assert h2h["regular"] == {"a_wins": 4, "b_wins": 3, "games": 7}     # this season, loaded already
    warm()                                                              # older seasons arrive in the background
    h2h = c.get("/api/nba/compare/players?a=3945274&b=3136193").json()["head_to_head"]
    assert h2h["complete"] and h2h["regular"]["games"] == 14 and h2h["playoffs"] == {"a_wins": 1, "b_wins": 0, "games": 1}
    first = c.get("/api/nba/compare/players?a=3945274&b=3112335").json()
    assert first["awards_loading"] is True and next(r for r in first["awards"] if r["key"] == "mvp")["b"] is None
    warm()
    awards = {row["key"]: row for row in c.get("/api/nba/compare/players?a=3945274&b=3112335").json()["awards"]}
    assert awards["mvp"]["b"] == 3 and awards["mvp"]["a"] == 0 and awards["all_nba"]["a"] == 4
    assert awards["championships"]["a"] is None and awards["all_star"]["available"] is False   # unknown, not zero
    assert "roy" in awards and "mip" not in awards
    career = c.get("/api/nba/compare/players?a=3945274&b=3136193&period=career").json()
    assert career["period"] == "career" and career["stats"][0]["a"] == 450
    old = c.get("/api/nba/compare/players?a=3945274&b=3136193&period=season&season=1999").json()
    assert all(row["a"] is None and row["leader"] is None for row in old["stats"])      # "–", never 0
    assert c.get("/api/nba/compare/players?a=3945274&b=3945274").status_code == 400
    assert c.get("/api/nba/compare/players?a=3945274&b=3136193&period=forever").status_code == 422


def test_compare_teams(app_client):
    warm()
    c = app_client["client"]
    r = c.get("/api/nba/compare/teams?a=ATL&b=WAS").json()
    rows = {row["key"]: row for row in r["stats"]}
    assert rows["ppg"]["leader"] == "b" and rows["drtg"]["a_rank"] and rows["ortg"]["calculated"] is True
    assert c.get("/api/nba/compare/teams?a=ATL&b=ATL").status_code == 400


# ---------- headshots ----------

def test_custom_headshots_are_private_validated_and_moderated(app_client, outbox, monkeypatch):
    warm()
    c = app_client["client"]
    me = user(c, outbox, "Carlos")
    other = user(TestClient(c.app), outbox, "Caleb")
    monkeypatch.delenv("IMAGE_MODERATION", raising=False)
    c.put("/api/follows", json={"kind": "player", "target_id": "3945274", "on": True}, headers=me)
    url = "/api/headshots/3945274"
    assert c.put(url, content=_png(), headers=me).status_code == 503                  # no moderation set up: off
    monkeypatch.setenv("IMAGE_MODERATION", "off")
    assert c.put("/api/headshots/3112335", content=_png(), headers=me).status_code == 403   # not followed
    assert c.put(url, content=b"<svg onload=alert(1)>", headers={**me, "Content-Type": "image/png"}).status_code == 400
    assert c.put(url, content=_png(20, 20), headers=me).status_code == 400              # too small
    assert c.put(url, content=b"x" * (5 * 1024 * 1024 + 1), headers=me).status_code == 413
    monkeypatch.setattr(headshots, "flagged", lambda _img: True)
    assert "can't be used" in c.put(url, content=_png(), headers=me).json()["detail"]
    monkeypatch.setattr(headshots, "flagged", lambda _img: False)
    ok = c.put(url, content=_png(), headers=me)
    assert ok.status_code == 200
    image = c.get(url, headers=me)
    assert image.headers["content-type"] == "image/webp" and image.headers["cache-control"].startswith("private")
    assert Image.open(io.BytesIO(image.content)).size == (480, 480)
    assert c.get("/api/headshots", headers=me).json()["headshots"] == {"3945274": ok.json()["version"]}
    assert c.get(url, headers=other).status_code == 404 and c.get(url).status_code == 401
    assert c.get("/api/headshots", headers=other).json()["headshots"] == {}
    assert c.delete(url, headers=me).status_code == 204 and c.get(url, headers=me).status_code == 404


def test_openai_moderation_fails_closed(monkeypatch):
    monkeypatch.setenv("IMAGE_MODERATION", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "test")

    def down(*_a, **_k):
        raise OSError("offline")

    monkeypatch.setattr(headshots.requests, "post", down)
    with pytest.raises(headshots.ImageRejected):
        headshots.flagged(b"img")


class _Resp:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise headshots.requests.HTTPError(str(self.status_code))

    def json(self):
        return self._body


def _azure_env(monkeypatch):
    monkeypatch.setenv("IMAGE_MODERATION", "azure")
    monkeypatch.setenv("AZURE_CONTENT_SAFETY_ENDPOINT", "https://bluff-test.cognitiveservices.azure.com/")
    monkeypatch.setenv("AZURE_CONTENT_SAFETY_KEY", "test-key")


def _azure_answer(**sev):
    cats = {"Hate": 0, "SelfHarm": 0, "Sexual": 0, "Violence": 0, **sev}
    return {"categoriesAnalysis": [{"category": k, "severity": v} for k, v in cats.items()]}


def test_azure_moderation_approves_clean_and_refuses_flagged_pictures(monkeypatch):
    _azure_env(monkeypatch)
    assert headshots.moderation_mode() == "azure"
    sent = {}

    def post(url, headers=None, json=None, timeout=None):
        sent.update(url=url, headers=headers, json=json)
        return _Resp(200, answer)

    monkeypatch.setattr(headshots.requests, "post", post)
    answer = _azure_answer()
    assert headshots.flagged(b"img") is False
    # Server to Azure only: the key goes in a header, the picture as base64, to the image analyze endpoint.
    assert sent["url"] == "https://bluff-test.cognitiveservices.azure.com/contentsafety/image:analyze?api-version=2024-09-01"
    assert sent["headers"]["Ocp-Apim-Subscription-Key"] == "test-key" and sent["json"]["image"]["content"] == "aW1n"
    for bad in ({"Sexual": 2}, {"Hate": 2}, {"SelfHarm": 4}, {"Violence": 4}, {"Sexual": 6}):
        answer = _azure_answer(**bad)
        assert headshots.flagged(b"img") is True, bad
    answer = _azure_answer(Violence=2)                 # mild (sports contact) passes
    assert headshots.flagged(b"img") is False


def test_azure_moderation_fails_closed(monkeypatch):
    _azure_env(monkeypatch)
    for result in (_Resp(429, {}), _Resp(401, {}), _Resp(500, {}), _Resp(200, {"categoriesAnalysis": []}), OSError("offline")):
        def post(*_a, result=result, **_k):
            if isinstance(result, Exception):
                raise result
            return result
        monkeypatch.setattr(headshots.requests, "post", post)
        with pytest.raises(headshots.ImageRejected):          # quota used up, bad key, outage, odd answer: refused
            headshots.flagged(b"img")


def test_azure_needs_both_settings(monkeypatch):
    monkeypatch.setenv("IMAGE_MODERATION", "azure")
    monkeypatch.setenv("AZURE_CONTENT_SAFETY_ENDPOINT", "https://x.cognitiveservices.azure.com")
    monkeypatch.delenv("AZURE_CONTENT_SAFETY_KEY", raising=False)
    assert headshots.moderation_mode() is None                 # uploads stay off rather than unchecked
    with pytest.raises(headshots.ImageRejected):
        headshots.flagged(b"img")


# ---------- settings ----------

def test_units_setting_is_saved_per_account(app_client, outbox):
    c = app_client["client"]
    me = user(c, outbox, "Carlos")
    assert c.get("/api/settings", headers=me).json() == {"units": "imperial"}
    assert c.put("/api/settings", json={"units": "metric"}, headers=me).json() == {"units": "metric"}
    assert c.get("/api/settings", headers=me).json() == {"units": "metric"}
    assert c.put("/api/settings", json={"units": "cubits"}, headers=me).status_code == 422
    assert c.get("/api/settings").status_code == 401


def test_search_index_ranks_stars_first(app_client):
    warm()
    rows = app_client["client"].get("/api/search/index").json()["players"]
    pop = {r[0]: r[4] for r in rows}
    assert pop["3945274"] > pop["4594326"] > 0
