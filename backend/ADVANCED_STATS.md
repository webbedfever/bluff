# Advanced stats: what Bluff can compute, and from what

Written for round 9 (December 2026). Bluff's data today comes from **ESPN's public JSON** (scoreboard,
summary = box score + play-by-play, game logs, team stats), **API-Sports** (`API_SPORTS_KEY`, games/standings
fallback) and **PropLine** (`PROPLINE_API_KEY`, betting lines). **BALLDONTLIE is not used anywhere in the code
and has no key setting.**

Everything below marked "built" lives in `nba_analytics.py`, is unit-tested in `tests/test_nba_analytics.py`,
and is served only to admins at `GET /api/advanced/games/{espn_game_id}` (`advanced.py`; 404 for everyone else).

## What ESPN's play-by-play gives (checked against a live summary)

Every play has: period, game clock (`"10:51"` above a minute, `"26.0"` seconds below), home/away score after
the play, team, ESPN play type (`"Pullup Jump Shot"`, `"Substitution"`…), `scoringPlay`, `scoreValue`,
`shootingPlay`, a `coordinate {x, y}`, and `participants` (athlete ids, **no roles**; order is fixed by type):

| Play | Text | Participants |
|---|---|---|
| Substitution | `A enters the game for B` | [A in, B out] |
| Shot | `X makes 23-foot three point jumper (Y assists)` | [shooter, assister] |
| Block | `Tatum blocks Thompson 's 7-foot … shot` | [shooter, blocker] |
| Turnover | `X lost ball turnover (Y steals)` | [player, stealer] |
| Free throw | `X makes free throw 2 of 2` | [shooter] |
| Team rebound | `Celtics defensive team rebound` | none |

**Not in ESPN's play-by-play:** who was guarding whom, substitutions made between quarters, touches, drives,
passes, potential assists, shot defender distance, switches.

## Player Advanced page: real data (Dec 13, 2026)

The admin Advanced page no longer uses sample data. Every chart comes from `/api/advanced/players/{id}`
(`advanced_player.py`, which lists each source and formula):

| Chart / number | Source (already cached by Bluff) | Status |
|---|---|---|
| Points per game + 5-game average | ESPN game log (fetched once on demand) | Real |
| FG% by shot distance | ESPN play-by-play of the last 10 games (Bluff's game archive; missing games fetched once) | Real; distance bands only (ESPN gives no court location) |
| Usage % | ESPN season averages + team season totals | Real; team minutes taken as 240 a game (ESPN has none), so overtime is left out. Checked on the 2026-27 numbers: Doncic 40.1, Gilgeous-Alexander 36.8, Jokic 27.5, Gobert 13.7 |
| TS%, eFG%, AST/TO, 3PA rate, FT rate | ESPN season averages | Real |
| Usage vs TS%, 3PA vs 3P% scatter plots | same, every player with 10+ games and 15+ min | Real |
| Percentile radar | same group | Real |
| Potential assists, touches, points per touch, drives, defensive matchups, deflections | NBA player tracking | **Not shown**: not in ESPN's data, nothing estimated |

## Validation on real games (Dec 12, 2026)

ESPN's summaries for three finished games (SA vs BOS Dec 11; NY @ CHA and NO @ BKN, the latter in OT, Dec 10)
were read with the same rules as `nba_analytics.py` (ESPN is blocked from the build machine, so the check ran
in a browser on the same data):
- **Box score:** 64 player lines x 12 stats (PTS, REB, AST, STL, BLK, TO, FGM/A, 3PM/A, FTM/A) all match ESPN's
  box, except one steal: ESPN's play text credits Dylan Harper, its box credits Victor Wembanyama (ESPN's own
  inconsistency; `validate()` reports such cases instead of hiding them).
- **Lineups:** 100% of every game identified (no unknown stretches); every player's minutes from the
  reconstructed lineups are within a minute of ESPN's box score, overtime included.
- **Possessions:** each game's two teams within one possession of each other (87-86, 87-87, 103-103).
- Two ESPN quirks found and handled: threes written without "three" (made ones carry a 3-point score value;
  missed ones are 24+ ft or in a corner by the shot coordinates), and end-of-quarter heaves, which ESPN's box
  leaves out of FGA and 3PA.

## 1. Direct from the APIs Bluff already uses

| Stat | Source |
|---|---|
| Box score per player and team (PTS, REB, OREB/DREB, AST, STL, BLK, TO, PF, FG, 3PT, FT, MIN, +/-) | ESPN summary `boxscore` |
| Season/career/game-log averages | ESPN game log / stats |
| Team per-game stats and league ranks | ESPN `statistics/byteam` (`nba_teamstats.py`) |
| Play-by-play text, scores, clock, shot flag, coordinates | ESPN summary `plays` |

## 2. Calculable from ESPN play-by-play (built unless marked)

| Stat | Formula / method | Limits |
|---|---|---|
| **Lineups (who is on the floor)** | Starters from the box score; each `enters the game for` swaps one player. For periods 2+, the five are the players who act or are subbed **out** before being subbed **in**; if fewer than five are found, players from the end of the previous period who never appear fill in **only if exactly the right number remain** | Quarter-break changes aren't logged; a player who plays a whole period with no logged action can make it ambiguous. Such periods are marked incomplete and **left out** (the result reports `coverage` and `problems`) |
| **Possessions** | Counted, not estimated: a possession ends on a made field goal (an and-one's free throw ends it instead), a final free throw made (not technical/flagrant), a defensive rebound (incl. team), or a turnover | A possession still running at the end of a period isn't counted |
| **ORTG / DRTG / NET (any stretch)** | 100 × points ÷ possessions, each way; NET = ORTG − DRTG | Free throws are credited to whoever is on the floor when they're shot |
| **On/off** | Sum points and possessions over the complete stints a player was on vs. off, then rate. Multi-game: **add the sums, then rate** (never an average of ratings). Difference = on − off | Same lineup limits |
| **Actual five-man lineup ratings** | Same sums per unique five | Small samples are noisy; filter by possessions |
| **Clutch** | Clutch starts the first time the game is in the last 5:00 of Q4 or any OT with the margin ≤ 5, and stays clutch for the rest of the game. PTS, REB, AST, STL, BLK, TOV, FGM/A, 3PM/A, FTM/A, FG%, 3P%, FT%, possessions, ORTG/DRTG/NET, W/L | A play that brings the margin within 5 isn't itself clutch; clutch starts right after it |
| **Shot distance profile** | Makes/attempts in 0–4, 5–9, 10–15, 16 ft–3PT bands from ESPN's `"23-foot"` text, threes separate, free throws separate | **No paint/midrange zones**: the text gives distance, not location. ESPN's `coordinate` could give zones, but its court system hasn't been verified, so Bluff doesn't claim it |
| **Play-by-play vs box score check** | Recounts PTS/REB/AST/STL/BLK/TO/FG/3PT/FT per player from plays and lists any difference | Shown on every admin run; this is how real games get validated |
| **Quarter by quarter** (`quarter_splits`) | Per period: each team's points, possessions, ORTG/DRTG/NET, each player's box line | Same possession rule |
| **Assist-to-turnover** | AST ÷ TOV (box score, and per stretch from plays) | Undefined (shown as —) with no turnovers |
| **Assist points created** (`passing`) | Points on made shots the player assisted (2 or 3 each), threes assisted, assisted vs. unassisted makes | ESPN doesn't link free throws to a pass, so FT assists aren't counted |
| **Mock lineups** (`mock_lineup`) | Each chosen player's own on/off numbers side by side, minutes each pair actually shared, and the real rating only if all five shared the floor | Never a summed or averaged "lineup rating"; `projection` is deliberately empty |
| Team shot distribution | `shot_profile` without a player filter | Distance bands only |

## 3. Needs another provider

| Stat | Provider | Cost / reliability |
|---|---|---|
| **Who guarded who**: matchup minutes, partial possessions, player points, FGM/FGA and 3PM/3PA allowed, matchup AST/TOV/BLK, help blocks, switches, shooting fouls (`SFL`) | NBA.com `boxscorematchupsv3` / `matchupsrollup` (Second Spectrum tracking) | Free but **unofficial and undocumented**; stats.nba.com blocks datacenter IPs (AWS/GCP/Azure; Render is cloud-hosted) and fingerprints clients, so it can't be called reliably from Bluff's server |
| Same matchup data, lineups, lineup stats, play-by-play, shot charts, "game shot defense" | **BALLDONTLIE GOAT, $39.99/month (NBA only)**, 600 req/min | Paid: **not added, needs your approval**. ALL-STAR ($9.99) only adds game player stats; free tier is games/teams/players only at 5 req/min |
| Drives, touches, passes, potential assists, points per touch, defended FG% (player tracking) | NBA.com tracking endpoints (same blocking problem) or BALLDONTLIE GOAT | as above. ESPN play-by-play only logs shots, rebounds, turnovers, fouls and subs: no passes or touches |
| Paint / mid-range / restricted-area zones | NBA.com live play-by-play on `cdn.nba.com` includes shot area and x/y | Free, unprotected CDN, unofficial; not wired in |

Matchup fields mean "while X was the closest defender" by NBA tracking. They are **not** events caused by the
defender: a steal or a block in a matchup row isn't automatically the defender's own stat (help blocks are listed
separately). Bluff must not credit them to the defender.

## 4. Not available / not honest to show

- An invented "shot quality" score: not built.
- Mock lineups (five players who never played together): only a **projection** (e.g. each player's own
  on-court numbers listed side by side). Adding individual averages up is **not** a lineup rating and must never
  be labeled as one; actual lineup ratings come only from stints the five really played.
- Defensive FG% "when guarded" from ESPN: ESPN has no defender data.
