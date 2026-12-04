/* =========================================================
   Bluff — Group detail prototype
   Renders #groups/<groupId>[/<tab>] into #groupApp.
   Tabs: overview · draft · leaderboard · members

   Live data:
   - NBA games: Bluff backend /api/games
   - Player directory: Bluff backend /api/players
   - Player props, draft, members and leaderboard: demo data
   ========================================================= */
(function () {
  "use strict";

  /* =======================================================
     1. CONFIGURATION & DATA
     ======================================================= */
  const CONFIG = {
    stake: 100,
    pickSeconds: 30,
    rounds: 2,
    startingBalance: 10000,
    autoPickDelay: 2500,
    youId: "carlos",
    gamesRefreshSeconds: 30,
    playersRefreshSeconds: 300,
    eligiblePlayersRefreshSeconds: 30,
  };

  // Match the API locations used by the main Bluff frontend.
  const API_BASE =
    window.location.hostname === "localhost" ||
    window.location.hostname === "127.0.0.1"
      ? "http://127.0.0.1:8000"
      : "https://bluff-api.onrender.com";

  const GROUPS = {
    "nba-friends": {
      id: "nba-friends",
      name: "NBA Friends",
      created: "November 2026",
      ownerId: "carlos",
      inviteCode: "BLF-7Q4K",
      slate: "Upcoming games",
      slateDate: "Upcoming schedule",
      nextDraft: { when: "Sat, Dec 5 · 6:00 PM CT", label: "Weekend slate" }
    }
  };

  // hue = avatar color; photo = image URL when real profile pictures exist
  const MEMBERS = [
    { id: "carlos", name: "Carlos", hue: 32, photo: null, role: "Owner", joined: "Nov 2, 2026", net: 1250, wins: 18, losses: 9 },
    { id: "caleb", name: "Caleb", hue: 205, photo: null, role: "Member", joined: "Nov 2, 2026", net: 850, wins: 15, losses: 10 },
    { id: "duffy", name: "Duffy", hue: 150, photo: null, role: "Member", joined: "Nov 3, 2026", net: 420, wins: 13, losses: 11 },
    { id: "harrison", name: "Harrison", hue: 275, photo: null, role: "Member", joined: "Nov 9, 2026", net: -150, wins: 10, losses: 14 },
    { id: "limiting", name: "Limiting", hue: 355, photo: null, role: "Member", joined: "Nov 4, 2026", net: -600, wins: 7, losses: 16 }
  ];

  const TEAM_NAMES = {
    ATL: "Atlanta Hawks",
    BOS: "Boston Celtics",
    BKN: "Brooklyn Nets",
    CHA: "Charlotte Hornets",
    CHI: "Chicago Bulls",
    CLE: "Cleveland Cavaliers",
    DAL: "Dallas Mavericks",
    DEN: "Denver Nuggets",
    DET: "Detroit Pistons",
    GSW: "Golden State Warriors",
    HOU: "Houston Rockets",
    IND: "Indiana Pacers",
    LAC: "LA Clippers",
    LAL: "Los Angeles Lakers",
    MEM: "Memphis Grizzlies",
    MIA: "Miami Heat",
    MIL: "Milwaukee Bucks",
    MIN: "Minnesota Timberwolves",
    NOP: "New Orleans Pelicans",
    NYK: "New York Knicks",
    OKC: "Oklahoma City Thunder",
    ORL: "Orlando Magic",
    PHI: "Philadelphia 76ers",
    PHX: "Phoenix Suns",
    POR: "Portland Trail Blazers",
    SAC: "Sacramento Kings",
    SAS: "San Antonio Spurs",
    TOR: "Toronto Raptors",
    UTA: "Utah Jazz",
    WAS: "Washington Wizards"
  };

  // Full backend schedule, including historical games.
  // Do not filter or delete historical data from this collection.
  let allGames = [];
  let gamesLoaded = false;
  let gamesLoading = false;
  let gamesError = null;
  let gamesLastUpdated = null;

  // Cached player directory from the Bluff backend.
  let allPlayers = [];
  let playersByName = new Map();
  let playersLoaded = false;
  let playersLoading = false;
  let playersError = null;
  let playersLastUpdated = null;

  // Eligible players from upcoming NBA games.
  let eligiblePlayers = [];
  let eligiblePlayersLoaded = false;
  let eligiblePlayersLoading = false;
  let eligiblePlayersError = null;
  let eligiblePlayersLastUpdated = null;

  // Dummy lines and odds — not live sportsbook data.
  // Player identities and teams are matched against the real directory.
  const PROPS = [
    { id: "edwards-pts", player: "Anthony Edwards", team: "MIN", opp: "DEN", game: "den-min", stat: "pts", line: 27.5, over: -110, under: -110, last5: [32, 24, 29, 31, 26], headshot: null },
    { id: "tatum-reb", player: "Jayson Tatum", team: "BOS", opp: "NYK", game: "nyk-bos", stat: "reb", line: 8.5, over: 105, under: -125, last5: [10, 7, 11, 9, 8], headshot: null },
    { id: "curry-ast", player: "Stephen Curry", team: "GSW", opp: "PHX", game: "phx-gsw", stat: "ast", line: 5.5, over: -115, under: -105, last5: [7, 4, 8, 6, 5], headshot: null },
    { id: "jokic-ast", player: "Nikola Jokić", team: "DEN", opp: "MIN", game: "den-min", stat: "ast", line: 10.5, over: -120, under: 100, last5: [12, 9, 14, 11, 8], headshot: null },
    { id: "sga-pts", player: "Shai Gilgeous-Alexander", team: "OKC", opp: "SAS", game: "sas-okc", stat: "pts", line: 31.5, over: -115, under: -105, last5: [34, 29, 38, 31, 27], headshot: null },
    { id: "brunson-pts", player: "Jalen Brunson", team: "NYK", opp: "BOS", game: "nyk-bos", stat: "pts", line: 26.5, over: -110, under: -110, last5: [24, 31, 22, 28, 25], headshot: null },
    { id: "wemby-reb", player: "Victor Wembanyama", team: "SAS", opp: "OKC", game: "sas-okc", stat: "reb", line: 11.5, over: -105, under: -115, last5: [13, 10, 15, 12, 9], headshot: null },
    { id: "luka-pts", player: "Luka Dončić", team: "LAL", opp: "DAL", game: "dal-lal", stat: "pts", line: 30.5, over: -110, under: -110, last5: [35, 28, 33, 26, 31], headshot: null },
    { id: "booker-pts", player: "Devin Booker", team: "PHX", opp: "GSW", game: "phx-gsw", stat: "pts", line: 25.5, over: 100, under: -120, last5: [28, 22, 27, 30, 19], headshot: null },
    { id: "mitchell-pts", player: "Donovan Mitchell", team: "CLE", opp: "DET", game: "cle-det", stat: "pts", line: 26.5, over: -110, under: -110, last5: [29, 24, 31, 22, 27], headshot: null },
    { id: "cade-ast", player: "Cade Cunningham", team: "DET", opp: "CLE", game: "cle-det", stat: "ast", line: 9.5, over: -105, under: -115, last5: [11, 8, 10, 12, 7], headshot: null },
    { id: "towns-reb", player: "Karl-Anthony Towns", team: "NYK", opp: "BOS", game: "nyk-bos", stat: "reb", line: 12.5, over: 110, under: -130, last5: [14, 11, 13, 10, 15], headshot: null },
    { id: "murray-pts", player: "Jamal Murray", team: "DEN", opp: "MIN", game: "den-min", stat: "pts", line: 21.5, over: -115, under: -105, last5: [24, 18, 26, 20, 23], headshot: null },
    { id: "brown-pts", player: "Jaylen Brown", team: "BOS", opp: "NYK", game: "nyk-bos", stat: "pts", line: 24.5, over: -110, under: -110, last5: [27, 21, 26, 30, 22], headshot: null },
    { id: "holmgren-reb", player: "Chet Holmgren", team: "OKC", opp: "SAS", game: "sas-okc", stat: "reb", line: 8.5, over: -110, under: -110, last5: [9, 7, 11, 8, 10], headshot: null },
    { id: "davis-reb", player: "Anthony Davis", team: "DAL", opp: "LAL", game: "dal-lal", stat: "reb", line: 11.5, over: -120, under: 100, last5: [13, 12, 9, 14, 11], headshot: null }
  ];

  // The prototype opens mid-draft: 6 picks made, pick 7 on the clock.
  const SEED_DRAFT = {
    order: ["carlos", "caleb", "duffy", "harrison", "limiting"],
    startedMinutesAgo: 12,
    secondsLeft: 24,
    picks: [
      { propId: "edwards-pts", side: "over", minutesAgo: 11 },
      { propId: "tatum-reb", side: "under", minutesAgo: 9 },
      { propId: "jokic-ast", side: "over", minutesAgo: 6 },
      { propId: "sga-pts", side: "over", minutesAgo: 4 },
      { propId: "brunson-pts", side: "under", minutesAgo: 2 },
      { propId: "wemby-reb", side: "over", minutesAgo: 1 }
    ]
  };

  const SEED_HISTORY = [
    { memberId: "duffy", text: "<b>Duffy</b> moved into 3rd place", label: "Yesterday" },
    { memberId: "harrison", text: "<b>Harrison</b> joined the group", label: "Nov 9" }
  ];

  const TABS = ["overview", "draft", "leaderboard", "members"];
  const STAT_LABEL = { pts: "Points", reb: "Rebounds", ast: "Assists" };
  const STAT_SHORT = { pts: "PTS", reb: "REB", ast: "AST" };

  /* =======================================================
     2. STATE
     ======================================================= */
  let state = null;
  let mounted = false;
  let expireTimer = null;
  let confirmTimer = null;
  let freshPick = 0;

  function createState(groupId) {
    const s = {
      groupId,
      tab: "overview",
      members: MEMBERS.map((m) => ({ ...m })),
      order: SEED_DRAFT.order.slice(),
      picks: [],
      selection: null,
      confirming: null,
      filter: "all",
      hideDrafted: false,
      clock: { endsAt: Date.now() + SEED_DRAFT.secondsLeft * 1000, pausedLeft: null, expired: false },
      activity: [],
      moves: {},
      menuOpen: false,
      statsViews: {},
      expandedPropId: null,
      expandedEligibleGameId: null
    };
    state = s;

    SEED_DRAFT.picks.forEach((p, i) => {
      const n = i + 1;
      s.picks.push({ n, memberId: memberIdForPick(n), propId: p.propId, side: p.side, auto: false, result: null });
    });

    s.picks.slice().reverse().forEach((p) => {
      const seed = SEED_DRAFT.picks[p.n - 1];
      s.activity.push(activityItem(p.memberId, `<b>${memberName(p.memberId)}</b> drafted ${pickLabel(prop(p.propId), p.side)}`, Date.now() - seed.minutesAgo * 60000));
    });
    s.activity.push(activityItem(null, "<b>The group draft has started</b> · order randomized", Date.now() - SEED_DRAFT.startedMinutesAgo * 60000));
    SEED_HISTORY.forEach((h) => s.activity.push({ ...activityItem(h.memberId, h.text, null), label: h.label }));
    return s;
  }

  /* =======================================================
     3. HELPERS
     ======================================================= */
  const app = () => document.getElementById("groupApp");
  const group = () => GROUPS[state.groupId];
  const prop = (id) => PROPS.find((p) => p.id === id);
  const member = (id) => state.members.find((m) => m.id === id);
  const memberName = (id) => member(id).name;
  const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);
  const oddsFor = (p, side) => (side === "over" ? p.over : p.under);
  const fmtOdds = (n) => (n > 0 ? `+${n}` : `${n}`);
  const payout = (odds) => (odds > 0 ? Math.round(CONFIG.stake * odds / 100) : Math.round(CONFIG.stake * 100 / Math.abs(odds)));
  const pickLabel = (p, side) => `${p.player} ${cap(side)} ${p.line} ${STAT_LABEL[p.stat]}`;
  const ordinal = (n) => {
    const s = ["th", "st", "nd", "rd"];
    const v = n % 100;
    return n + (s[(v - 20) % 10] || s[v] || s[0]);
  };
  const logo = (abbr) => `assets/logos/${(window.BluffTeamLogos || {})[abbr] || ""}`;

  function esc(s) {
    return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  function fmtNet(n) {
    return `<span class="${n >= 0 ? "gain" : "loss"}">${n >= 0 ? "+" : "−"}${Math.abs(n).toLocaleString()}</span>`;
  }

  function activityItem(memberId, text, at) {
    return { memberId, text, at };
  }

  function addActivity(memberId, text) {
    state.activity.unshift(activityItem(memberId, text, Date.now()));
  }

  function timeAgo(item) {
    if (item.label) return item.label;
    const mins = Math.floor((Date.now() - item.at) / 60000);
    if (mins < 1) return "Just now";
    if (mins < 60) return `${mins}m`;
    return `${Math.floor(mins / 60)}h`;
  }

  function icon(name, cls = "") {
    return `<svg class="icon ${cls}" aria-hidden="true"><use href="#i-${name}"/></svg>`;
  }

  function avatar(id, size = "") {
    const m = member(id);
    const inner = m.photo ? `<img src="${esc(m.photo)}" alt="">` : esc(m.name.charAt(0));
    return `<span class="g-av ${size}" style="--h:${m.hue}" title="${esc(m.name)}" aria-hidden="true">${inner}</span>`;
  }

  function medal(place, large = false) {
    const tone = ["gold", "silver", "bronze"][place - 1];
    return `<svg class="g-medal g-medal--${tone}${large ? " g-medal--lg" : ""}" viewBox="0 0 32 40" role="img" aria-label="${cap(tone)} medal, ${ordinal(place)} place">
      <path class="rib" d="M5 0h8l6 15h-8z"/><path class="rib" d="M27 0h-8l-6 15h8z"/>
      <circle class="disc" cx="16" cy="27" r="12"/><circle class="ring" cx="16" cy="27" r="8.6"/>
      <path class="shine" d="M8.6 22.5a8.6 8.6 0 0 1 6-4.4l-.4 1.6a7 7 0 0 0-4.3 3.4z"/>
      <text x="16" y="31.2" text-anchor="middle">${place}</text></svg>`;
  }

  function headshot(p, small = false) {
    const imageUrl = playerHeadshotUrl(p);
    const team = playerTeamAbbr(p);

    const img = imageUrl
      ? `<img src="${esc(imageUrl)}" alt="" loading="lazy" onerror="this.style.display='none'">`
      : `<svg viewBox="0 0 40 40" aria-hidden="true"><circle cx="20" cy="15" r="8"/><path d="M4 40c1.5-9 8-13.5 16-13.5S34.5 31 36 40z"/></svg>`;

    return `<div class="g-shotwrap">
      <div class="g-shot${small ? " g-shot--sm" : ""}">${img}</div>
      ${small || !team ? "" : `<img class="g-shot__team" src="${logo(team)}" alt="${esc(team)} logo" onerror="this.remove()">`}
    </div>`;
  }

  function ranked() {
    return state.members.slice().sort((a, b) => b.net - a.net || b.wins - a.wins);
  }

  function winPct(m) {
    const games = m.wins + m.losses;
    return games ? (m.wins / games) * 100 : 0;
  }

  /* =======================================================
     4. LIVE GAME DATA
     ======================================================= */

  // Convert the backend's ESPN game object into a consistent shape.
  function normalizeGame(game) {
    return {
      id: String(game.id),
      date: game.date,
      scheduledStart: game.scheduled_start,
      status: String(game.status_state || "").toLowerCase(),
      postponed: Boolean(game.postponed),
      away: game.visitor_abbreviation,
      home: game.home_abbreviation,
      awayName: game.visitor_team || TEAM_NAMES[game.visitor_abbreviation] || game.visitor_abbreviation,
      homeName: game.home_team || TEAM_NAMES[game.home_abbreviation] || game.home_abbreviation,
      awayScore: Number(game.visitor_team_score || 0),
      homeScore: Number(game.home_team_score || 0),
      period: game.period,
      clock: game.time
    };
  }

  async function fetchGames() {
    if (gamesLoading) return;

    gamesLoading = true;
    gamesError = null;

    try {
      const response = await fetch(`${API_BASE}/api/games`, {
        method: "GET",
        cache: "no-store"
      });

      if (!response.ok) {
        throw new Error(`Games request failed (${response.status})`);
      }

      const data = await response.json();
      const rawGames = Array.isArray(data) ? data : data.games;

      if (!Array.isArray(rawGames)) {
        throw new Error("Unexpected /api/games response format");
      }

      // Preserve every returned game, including historical games.
      allGames = rawGames.map(normalizeGame);
      gamesLoaded = true;
      gamesLastUpdated = Date.now();

      if (mounted) render();
    } catch (error) {
      console.error("Bluff: could not load NBA games:", error);
      gamesError = error.message || "Unable to load games";

      // Keep previously loaded data if a later refresh fails.
      if (!gamesLoaded && mounted) render();
    } finally {
      gamesLoading = false;
    }
  }

  function isLiveGame(game) {
    return ["in", "live", "in_progress", "halftime", "period"].includes(game.status);
  }

  function isUpcomingGame(game) {
    if (game.postponed) return false;
    if (["final", "post", "postponed", "canceled", "cancelled"].includes(game.status)) return false;

    if (isLiveGame(game)) return true;

    const start = Date.parse(game.scheduledStart);
    return Number.isFinite(start) && start >= Date.now();
  }

  // Only the display list is filtered. allGames remains untouched.
  function getDisplayGames(limit = 6) {
    return allGames
      .filter(isUpcomingGame)
      .sort((a, b) => Date.parse(a.scheduledStart) - Date.parse(b.scheduledStart))
      .slice(0, limit);
  }

  function formatGameTime(game) {
    const start = new Date(game.scheduledStart);
    if (Number.isNaN(start.getTime())) return "Time TBA";

    const today = new Date();
    const tomorrow = new Date();
    tomorrow.setDate(today.getDate() + 1);

    const sameDay = (a, b) =>
      a.getFullYear() === b.getFullYear() &&
      a.getMonth() === b.getMonth() &&
      a.getDate() === b.getDate();

    const time = start.toLocaleTimeString([], {
      hour: "numeric",
      minute: "2-digit"
    });

    if (isLiveGame(game)) return `LIVE · ${game.clock || "In progress"}`;
    if (sameDay(start, today)) return `Today · ${time}`;
    if (sameDay(start, tomorrow)) return `Tomorrow · ${time}`;

    const date = start.toLocaleDateString([], {
      weekday: "short",
      month: "short",
      day: "numeric"
    });

    return `${date} · ${time}`;
  }

  function formatScheduleDate(game) {
    if (!game) return "No upcoming games";

    return new Date(game.scheduledStart).toLocaleDateString([], {
      weekday: "long",
      month: "long",
      day: "numeric"
    });
  }

  function gameStatusLabel(game) {
    if (isLiveGame(game)) return "LIVE";
    return "Scheduled";
  }

  function propGameLabel(p) {
    const player = findPlayerForProp(p);

    return `${playerTeamName(p)} · ${player ? "Roster verified" : "Player not matched"} · Demo line`;
  }

  /* =======================================================
     4B. LIVE PLAYER DATA
     ======================================================= */

  function normalizePlayerName(name) {
    return String(name || "")
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .toLowerCase()
      .replace(/[^a-z0-9]/g, "");
  }

  function normalizePlayer(player) {
    return {
      id: String(player.player_id || ""),
      name: player.name || "Unknown Player",
      team: player.team || "Unknown Team",
      teamAbbr: player.team_abbr || "",
      nbaPersonId: player.nba_person_id || "",
      espnAthleteId: player.espn_athlete_id || "",
      updatedAt: player.updated_at || null
    };
  }

  async function fetchPlayers() {
    if (playersLoading) return;

    playersLoading = true;
    playersError = null;

    try {
      const response = await fetch(`${API_BASE}/api/players`, {
        method: "GET",
        cache: "no-store"
      });

      if (!response.ok) {
        throw new Error(`Players request failed (${response.status})`);
      }

      const data = await response.json();
      const rawPlayers = Array.isArray(data) ? data : data.players;

      if (!Array.isArray(rawPlayers)) {
        throw new Error("Unexpected /api/players response format");
      }

      allPlayers = rawPlayers.map(normalizePlayer);

      playersByName = new Map(
        allPlayers.map((player) => [
          normalizePlayerName(player.name),
          player
        ])
      );

      playersLoaded = true;
      playersLastUpdated = Date.now();

      console.info(`Bluff: loaded ${allPlayers.length} NBA players`);

      if (mounted) render();

    } catch (error) {
      console.error("Bluff: could not load NBA players:", error);
      playersError = error.message || "Unable to load players";

      if (!playersLoaded && mounted) render();

    } finally {
      playersLoading = false;
    }
  }

  async function fetchEligiblePlayers() {
    if (eligiblePlayersLoading) return;

    eligiblePlayersLoading = true;
    eligiblePlayersError = null;

    try {
      const response = await fetch(
        `${API_BASE}/api/groups/eligible-players`,
        {
          method: "GET",
          cache: "no-store"
        }
      );

      if (!response.ok) {
        throw new Error(
          `Eligible players request failed (${response.status})`
        );
      }

      const data = await response.json();
      const rawPlayers = Array.isArray(data) ? data : data.players;

      if (!Array.isArray(rawPlayers)) {
        throw new Error("Unexpected eligible players response format");
      }

      eligiblePlayers = rawPlayers.map((player) => ({
        id: String(player.player_id || ""),
        name: player.player_name || "Unknown Player",
        position: player.position || "N/A",
        role: player.role || "unknown",
        team: player.team || "Unknown Team",
        teamAbbr: player.team_abbr || "",
        gameId: String(player.game_id || ""),
        scheduledStart: player.scheduled_start || null,
        homeTeam: player.home_team || "",
        visitorTeam: player.visitor_team || ""
      }));

      eligiblePlayersLoaded = true;
      eligiblePlayersLastUpdated = Date.now();

      console.info(
        `Bluff: loaded ${eligiblePlayers.length} eligible players`
      );

    } catch (error) {
      console.error(
        "Bluff: could not load eligible players:",
        error
      );

      eligiblePlayersError =
        error.message || "Unable to load eligible players";

    } finally {
      eligiblePlayersLoading = false;

      if (mounted) {
        render();
      }
    }
  }

  function findPlayerForProp(prop) {
    return playersByName.get(normalizePlayerName(prop.player)) || null;
  }

  function playerTeamAbbr(prop) {
    const player = findPlayerForProp(prop);
    return player?.teamAbbr || prop.team;
  }

  function playerTeamName(prop) {
    const player = findPlayerForProp(prop);
    return player?.team || TEAM_NAMES[prop.team] || prop.team;
  }

  function playerHeadshotUrl(prop) {
    const player = findPlayerForProp(prop);

    if (!player?.espnAthleteId) return null;

    return `https://a.espncdn.com/i/headshots/nba/players/full/${encodeURIComponent(player.espnAthleteId)}.png`;
  }

  /* =======================================================
     5. DRAFT ENGINE (snake order, clock, picks)
     ======================================================= */
  const totalPicks = () => state.order.length * CONFIG.rounds;
  const currentPickNo = () => state.picks.length + 1;
  const isComplete = () => state.picks.length >= totalPicks();
  const roundOf = (n) => Math.ceil(n / state.order.length);
  const pickInRound = (n) => ((n - 1) % state.order.length) + 1;
  const takenBy = (propId) => state.picks.find((p) => p.propId === propId);

  function memberIdForPick(n) {
    const len = state.order.length;
    const i = (n - 1) % len;
    return roundOf(n) % 2 === 1 ? state.order[i] : state.order[len - 1 - i];
  }

  function upcomingMembers(count) {
    const list = [];
    for (let n = currentPickNo() + 1; n <= totalPicks() && list.length < count; n++) list.push(memberIdForPick(n));
    return list;
  }

  function nextPickFor(memberId) {
    for (let n = currentPickNo(); n <= totalPicks(); n++) if (memberIdForPick(n) === memberId) return n;
    return null;
  }

  function secondsLeft() {
    if (isComplete()) return 0;
    if (state.clock.pausedLeft !== null) return state.clock.pausedLeft;
    return Math.max(0, Math.ceil((state.clock.endsAt - Date.now()) / 1000));
  }

  function restartClock() {
    clearTimeout(expireTimer);
    state.clock = { endsAt: Date.now() + CONFIG.pickSeconds * 1000, pausedLeft: null, expired: false };
  }

  function togglePause() {
    if (isComplete() || state.clock.expired || state.confirming) return;
    if (state.clock.pausedLeft === null) {
      state.clock.pausedLeft = secondsLeft();
    } else {
      state.clock.endsAt = Date.now() + state.clock.pausedLeft * 1000;
      state.clock.pausedLeft = null;
    }
    render();
  }

  function canPick() {
    return !isComplete() && !state.clock.expired && !state.confirming;
  }

  function selectSide(propId, side) {
    if (!canPick() || takenBy(propId)) return;
    const same = state.selection && state.selection.propId === propId && state.selection.side === side;
    state.selection = same ? null : { propId, side };
    render();
  }

  function confirmSelection() {
    if (!state.selection || !canPick()) return;
    const { propId, side } = state.selection;
    if (takenBy(propId)) { state.selection = null; render(); return; }
    state.confirming = { propId, side, memberId: memberIdForPick(currentPickNo()) };
    state.clock.pausedLeft = secondsLeft();
    render();
    clearTimeout(confirmTimer);
    confirmTimer = setTimeout(() => {
      state.confirming = null;
      makePick(propId, side, false);
    }, 1100);
  }

  function makePick(propId, side, auto) {
    if (isComplete() || takenBy(propId)) return;
    const n = currentPickNo();
    const memberId = memberIdForPick(n);
    state.picks.push({ n, memberId, propId, side, auto, result: null });
    freshPick = n;
    addActivity(memberId, `<b>${esc(memberName(memberId))}</b> ${auto ? "auto-drafted" : "drafted"} ${pickLabel(prop(propId), side)}`);
    state.selection = null;

    if (isComplete()) {
      clearTimeout(expireTimer);
      state.clock = { endsAt: 0, pausedLeft: 0, expired: false };
      addActivity(null, `<b>The draft is complete</b> · ${totalPicks()} picks locked`);
      toast("Draft complete. Simulate results from the Leaderboard tab.");
    } else {
      restartClock();
    }
    render();
  }

  function autoPick() {
    const open = PROPS.filter((p) => !takenBy(p.id));
    if (!open.length) return;
    const p = open[0];
    const avg = p.last5.reduce((a, b) => a + b, 0) / p.last5.length;
    makePick(p.id, avg >= p.line ? "over" : "under", true);
  }

  function onExpire() {
    state.clock.expired = true;
    state.selection = null;
    const pickNo = currentPickNo();
    announce(`Time expired. ${memberName(memberIdForPick(pickNo))}'s turn ended.`);
    render();
    clearTimeout(expireTimer);
    expireTimer = setTimeout(() => {
      if (currentPickNo() === pickNo && state.clock.expired) autoPick();
    }, CONFIG.autoPickDelay);
  }

  function restartDraft() {
    clearTimeout(expireTimer);
    clearTimeout(confirmTimer);
    const order = state.order.slice();
    for (let i = order.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [order[i], order[j]] = [order[j], order[i]];
    }
    state.order = order;
    state.picks = [];
    state.selection = null;
    state.confirming = null;
    restartClock();
    addActivity(null, `<b>A new draft has started</b> · order randomized (${order.map(memberName).join(", ")})`);
    toast(`New draft order: ${order.map(memberName).join(" → ")}`);
    render();
  }

  function simulateResults() {
    const open = state.picks.filter((p) => !p.result);
    if (!open.length) { toast("No unsettled picks yet. Draft some predictions first."); return; }

    const before = {};
    ranked().forEach((m, i) => { before[m.id] = i + 1; });

    open.forEach((pk) => {
      const p = prop(pk.propId);
      const m = member(pk.memberId);
      const overs = p.last5.filter((v) => v > p.line).length;
      const pOver = 0.35 + overs * 0.06;
      const won = Math.random() < (pk.side === "over" ? pOver : 1 - pOver);
      const delta = won ? payout(oddsFor(p, pk.side)) : -CONFIG.stake;
      pk.result = won ? "win" : "loss";
      m.net += delta;
      if (won) m.wins += 1; else m.losses += 1;
      addActivity(m.id, `<b>${esc(m.name)}</b> ${won ? "hit" : "missed"} ${pickLabel(p, pk.side)} · ${fmtNet(delta)}`);
    });

    state.moves = {};
    ranked().forEach((m, i) => {
      const move = before[m.id] - (i + 1);
      state.moves[m.id] = move;
      if (move > 0) addActivity(m.id, `<b>${esc(m.name)}</b> moved into ${ordinal(i + 1)} place`);
    });

    toast(`Settled ${open.length} pick${open.length === 1 ? "" : "s"}. Leaderboard updated.`);
    render();
  }

  /* =======================================================
     6. VIEWS
     ======================================================= */
  function statusInfo() {
    return isComplete()
      ? { active: false, label: "Waiting for draft" }
      : { active: true, label: "Draft active" };
  }

  function headerHTML() {
    const g = group();
    const st = statusInfo();
    const tabLabels = {
      overview: "Overview",
      draft: `Draft${st.active ? "<i aria-hidden=\"true\"></i>" : ""}`,
      leaderboard: "Leaderboard",
      members: `Members<small>${state.members.length}</small>`
    };
    const tabs = TABS.map((t) => `<button class="g-tab" role="tab" type="button" id="g-tab-${t}" aria-controls="g-panel" aria-selected="${state.tab === t}" data-action="tab" data-tab="${t}" data-key="tab-${t}">${tabLabels[t]}</button>`).join("");
    const menu = state.menuOpen ? `
      <div class="g-menu" role="menu">
        <button role="menuitem" type="button" data-action="copy-code">${icon("copy")}Copy invite code</button>
        <button role="menuitem" type="button" data-action="invite">${icon("userplus")}Invite members</button>
        <button role="menuitem" type="button" data-action="soon" data-msg="Group settings are coming soon.">${icon("settings")}Group settings</button>
        <button role="menuitem" type="button" class="is-danger" data-action="leave">${icon("door")}Leave group</button>
      </div>` : "";

    return `
      <a class="g-back" href="#groups">${icon("chevron")}Your Groups</a>
      <div class="g-head">
        <div>
          <h1 class="g-head__title">${esc(g.name)}</h1>
          <div class="g-head__meta">
            <span class="g-stack">${state.members.map((m) => avatar(m.id, "g-av--sm")).join("")}</span>
            <span><b>${state.members.length}</b> members</span>
            <span>Created <b>${esc(g.created)}</b></span>
            <span>Owner <b>${esc(memberName(g.ownerId))}</b></span>
          </div>
        </div>
        <div class="g-head__right">
          <span class="g-pill${st.active ? "" : " g-pill--idle"}"><i></i>${st.label}</span>
          <button class="g-iconbtn" type="button" aria-label="Group menu" aria-haspopup="menu" aria-expanded="${state.menuOpen}" data-action="menu" data-key="menu">${icon("dots")}</button>
          ${menu}
        </div>
      </div>
      <nav class="g-tabs" role="tablist" aria-label="Group sections">${tabs}</nav>`;
  }

  function ringHTML(size) {
    const sec = secondsLeft();
    const c = 2 * Math.PI * 44;
    const off = c * (1 - sec / CONFIG.pickSeconds);
    const label = state.clock.expired ? "Time's up" : state.clock.pausedLeft !== null && !isComplete() && !state.confirming ? "Paused" : "left";
    return `<div class="g-timer" data-clock style="width:${size}px;height:${size}px" role="timer" aria-label="Time remaining">
      <svg viewBox="0 0 100 100" aria-hidden="true"><circle class="track" cx="50" cy="50" r="44"/><circle class="prog" cx="50" cy="50" r="44" stroke-dasharray="${c.toFixed(1)}" stroke-dashoffset="${off.toFixed(1)}"/></svg>
      <div class="g-timer__text"><b style="font-size:${Math.round(size * 0.3)}px">${fmtClock(sec)}</b><span style="font-size:${Math.max(8, Math.round(size * 0.085))}px" data-clock-label>${label}</span></div>
    </div>`;
  }

  function fmtClock(sec) {
    return `${String(Math.floor(sec / 60)).padStart(2, "0")}:${String(sec % 60).padStart(2, "0")}`;
  }

  function clockStateClass() {
    if (isComplete()) return "is-done";
    if (state.clock.expired) return "is-expired";
    if (state.clock.pausedLeft !== null && !state.confirming) return "is-paused";
    return secondsLeft() <= 10 ? "is-low" : "";
  }

  /* ---------- Overview ---------- */
  function overviewHTML() {
    const g = group();
    const n = currentPickNo();
    const total = totalPicks();
    const progress = Array.from({ length: total }, (_, i) => `<span class="${i < state.picks.length ? "is-done" : i === state.picks.length ? "is-now" : ""}"></span>`).join("");

    let status;
    if (isComplete()) {
      status = `
        <section class="g-status">
          <div class="g-status__row"><span class="g-pill g-pill--idle"><i></i>Waiting for draft</span><span class="g-eyebrow">${esc(g.slate)} · picks locked</span></div>
          <h2 class="g-status__big">Draft complete</h2>
          <p class="g-muted" style="margin-top:var(--s-3)">All ${total} picks are in. Results settle after tonight's games.</p>
          <div class="g-progress">${progress}</div>
          <div class="g-status__foot"><span class="g-muted g-small">Next draft · ${esc(g.nextDraft.when)}</span>
            <span class="btn-row" style="margin:0"><button class="btn btn--ghost" type="button" data-action="tab" data-tab="draft">View draft board</button><button class="btn btn--accent" type="button" data-action="restart">Restart demo draft</button></span></div>
        </section>`;
    } else {
      const who = memberIdForPick(n);
      const next = upcomingMembers(3).map(memberName);
      status = `
        <section class="g-status ${clockStateClass()}" data-clock-root>
          <div class="g-status__row"><span class="g-pill"><i></i>Draft active</span><span class="g-eyebrow">${esc(g.slate)} · Snake draft · ${CONFIG.rounds} rounds</span></div>
          <div class="g-status__row g-status__row--end">
            <div>
              <h2 class="g-status__big">Round ${roundOf(n)} · Pick ${n} of ${total}</h2>
              <div class="g-status__who">${avatar(who, "g-av--lg")}<div><span class="g-otc"><i></i>${state.clock.expired ? "Turn ended" : "On the clock"}</span><b>${esc(memberName(who))}</b></div></div>
            </div>
            ${ringHTML(92)}
          </div>
          <div class="g-progress">${progress}</div>
          <div class="g-status__foot">
            <span class="g-muted g-small">${state.picks.length} of ${total} picks made${next.length ? ` · Up next: <b style="color:var(--text)">${esc(next[0])}</b>${next.slice(1).map((x) => ", " + esc(x)).join("")}` : ""}</span>
            <button class="btn btn--accent" type="button" data-action="tab" data-tab="draft">Enter draft room${icon("chevron")}</button>
          </div>
        </section>`;
    }

    const displayGames = getDisplayGames();
    let games;

    if (displayGames.length) {
      games = displayGames.map((gm) => {
        const team = (abbr, name) => `<div class="g-game__team"><img src="${logo(abbr)}" alt="">${abbr}<span>${esc(name.replace(/^(Los Angeles|LA) /, ""))}</span></div>`;
        const live = isLiveGame(gm);
        const score = live ? `<span class="g-game__score">${gm.awayScore} – ${gm.homeScore}</span>` : "";

        return `<div class="g-game">
          <div class="g-game__teams">
            ${team(gm.away, gm.awayName)}
            ${team(gm.home, gm.homeName)}
          </div>
          <div class="g-game__side">
            <span class="g-game__time">${formatGameTime(gm)}</span>
            ${score}
            <span class="g-tag">${gameStatusLabel(gm)}</span>
          </div>
        </div>`;
      }).join("");
    } else if (gamesLoading && !gamesLoaded) {
      games = `<div class="g-empty">Loading NBA schedule...</div>`;
    } else if (gamesError && !gamesLoaded) {
      games = `<div class="g-empty">Unable to load the NBA schedule. We'll try again shortly.</div>`;
    } else {
      games = `<div class="g-empty">No upcoming games are currently available.</div>`;
    }

    const scheduleDate = displayGames.length
      ? formatScheduleDate(displayGames[0])
      : gamesLoaded ? "Schedule updated" : "Loading schedule";

    const board = ranked().map((m, i) => `<li><span class="g-rank">${i < 3 ? medal(i + 1) : i + 1}</span>${avatar(m.id)}<span class="g-name">${esc(m.name)}<small>${m.wins}–${m.losses}</small></span><b class="g-mono">${fmtNet(m.net)}</b></li>`).join("");

    return `
      <div class="g-ov">
        <div class="g-col">
          ${status}
          <div class="g-next">${icon("cal")}<p><b>Next scheduled draft · ${esc(g.nextDraft.when)}</b><span class="g-muted g-small">${esc(g.nextDraft.label)} · ${total} picks · order re-randomized each draft</span></p></div>
          <section>
            <header class="block__head"><h2 class="block__title">Upcoming NBA games</h2><span class="g-muted g-small">${esc(scheduleDate)}</span></header>
            <div class="g-games">${games}</div>
          </section>
        </div>
        <div class="g-col">
          <section class="g-panel"><div class="g-panel__head"><h2 class="g-panel__title">Leaderboard</h2><button class="g-linkbtn" type="button" data-action="tab" data-tab="leaderboard">Full board</button></div><ol class="g-lbmini">${board}</ol></section>
          <section class="g-panel"><div class="g-panel__head"><h2 class="g-panel__title">Recent activity</h2></div>${feedHTML(9)}</section>
        </div>
      </div>`;
  }

  function feedHTML(limit) {
    const items = state.activity.slice(0, limit).map((a) => {
      const pic = a.memberId ? avatar(a.memberId, "g-av--sm") : `<span class="g-sys">${icon("bolt")}</span>`;
      return `<li>${pic}<span>${a.text}</span><time>${timeAgo(a)}</time></li>`;
    }).join("");
    return `<ul class="g-feed">${items}</ul>`;
  }

  /* ---------- Draft ---------- */
  function draftClockHTML() {
    const g = group();
    const total = totalPicks();
    if (isComplete()) {
      return `
        <section class="g-clock is-done">
          <div class="g-clock__meta"><span class="g-eyebrow">Snake draft · ${esc(g.slate)}</span><div class="g-rp">${total} of ${total} picks</div><p>Next draft · ${esc(g.nextDraft.when)}</p></div>
          <div class="g-clock__who"><span class="g-otc"><i></i>Draft complete</span><div class="g-clock__name"><b>Picks locked</b></div></div>
          <div class="g-clock__right"><button class="btn btn--accent" type="button" data-action="restart">${icon("shuffle")}Restart demo draft</button></div>
        </section>`;
    }
    const n = currentPickNo();
    const who = memberIdForPick(n);
    const next = upcomingMembers(3).map(memberName);
    const paused = state.clock.pausedLeft !== null && !state.confirming;
    return `
      <section class="g-clock ${clockStateClass()}" data-clock-root aria-live="polite">
        <div class="g-clock__meta"><span class="g-eyebrow">Snake draft · ${esc(g.slate)}</span><div class="g-rp">Round ${roundOf(n)} · Pick ${n} of ${total}</div><p>${next.length ? `Up next: ${next.map(esc).join(" → ")}` : "Final pick of the draft"}</p></div>
        <div class="g-clock__who"><span class="g-otc"><i></i>${state.clock.expired ? "Turn ended" : "On the clock"}</span>
          <div class="g-clock__name">${avatar(who, "g-av--xl")}<b>${esc(memberName(who))}</b></div>
          ${state.clock.expired ? `<span class="g-expired">${icon("clock")}Time expired · auto-pick coming</span>` : ""}</div>
        <div class="g-clock__right">${ringHTML(104)}
          <div class="g-clock__ctl">
            <button class="g-mini" type="button" data-action="pause" data-key="pause" ${state.clock.expired || state.confirming ? "disabled" : ""}>${icon(paused ? "play" : "pause")}${paused ? "Resume" : "Pause"}</button>
            <span class="g-mini">${CONFIG.pickSeconds}s per pick</span>
          </div>
        </div>
      </section>`;
  }

  function boardHTML() {
    const len = state.order.length;
    const head = `<div class="g-board__row"><div class="g-board__lab"><span>DRAFT BOARD</span></div>${state.order.map((id, i) => `<div class="g-board__hd">${avatar(id, "g-av--sm")}${esc(memberName(id))}<small>#${i + 1}</small></div>`).join("")}</div>`;
    let rows = "";
    for (let r = 1; r <= CONFIG.rounds; r++) {
      const forward = r % 2 === 1;
      const first = (r - 1) * len + 1;
      rows += `<div class="g-board__row"><div class="g-board__lab"><b>RD ${r}</b><span>${forward ? "→" : "←"} ${first}–${first + len - 1}</span></div>`;
      state.order.forEach((id, col) => {
        const n = (r - 1) * len + (forward ? col + 1 : len - col);
        const pk = state.picks[n - 1];
        const tag = `<span class="no">${r}.${pickInRound(n)} · #${n}</span>`;
        if (pk) {
          const p = prop(pk.propId);
          const res = pk.result ? ` <span class="g-res g-res--${pk.result}">${pk.result === "win" ? "✓" : "✗"}</span>` : "";
          rows += `<div class="g-cell${n === freshPick ? " is-fresh" : ""}">${tag}<span class="pl">${esc(p.player.split(" ").slice(1).join(" ") || p.player)}${res}</span><span class="pk">${cap(pk.side)} ${p.line} ${STAT_SHORT[p.stat]}${pk.auto ? " · auto" : ""}</span></div>`;
        } else if (n === currentPickNo()) {
          rows += `<div class="g-cell is-now">${tag}<span class="pl">${state.clock.expired ? "TIME EXPIRED" : "ON THE CLOCK"}</span><span class="pk">${esc(memberName(id))}</span></div>`;
        } else {
          rows += `<div class="g-cell is-next">${tag}<span class="pl">Upcoming</span></div>`;
        }
      });
      rows += "</div>";
    }
    return `<div class="g-boardwrap"><div class="g-board" style="--cols:${len}" role="table" aria-label="Snake draft board">${head}${rows}</div></div>`;
  }

  function propCardHTML(p) {
    const pk = takenBy(p.id);
    const sel = state.selection && state.selection.propId === p.id ? state.selection.side : null;
    const disabled = !canPick();
    const statsView = state.statsViews[p.id] || "season";
    const mx = Math.max(...p.last5, p.line) * 1.12;
    const overs = p.last5.filter((v) => v > p.line).length;
    const bars = p.last5.map((v) => `<i class="${v > p.line ? "is-over" : ""}" style="height:${((v / mx) * 100).toFixed(0)}%"></i>`).join("");
    const side = (s) => `<button class="g-side" type="button" data-action="side" data-prop="${p.id}" data-side="${s}" data-key="side-${p.id}-${s}" aria-pressed="${sel === s}" ${disabled ? "disabled" : ""} aria-label="${s === "over" ? "Over" : "Under"} ${p.line} ${STAT_LABEL[p.stat]}, odds ${fmtOdds(oddsFor(p, s))}"><span>${s.toUpperCase()}</span><b>${fmtOdds(oddsFor(p, s))}</b></button>`;
    const statsViewButtons = `
      <div class="g-stats-views" role="group" aria-label="Player stats view">
        <button type="button" data-action="stats-view" data-prop="${p.id}" data-view="season" aria-pressed="${statsView === "season"}">Season</button>
        <button type="button" data-action="stats-view" data-prop="${p.id}" data-view="last5" aria-pressed="${statsView === "last5"}">Last 5 Games</button>
        <button type="button" data-action="stats-view" data-prop="${p.id}" data-view="career" aria-pressed="${statsView === "career"}">Career</button>
      </div>`;
    const action = pk
      ? `<div class="g-drafted">${avatar(pk.memberId, "g-av--sm")}<span><b>${esc(memberName(pk.memberId))}</b> drafted</span><em>${pk.side.toUpperCase()} ${fmtOdds(oddsFor(p, pk.side))}</em></div>`
      : `<div class="g-sides" role="group" aria-label="Pick a side">${side("over")}${side("under")}</div>`;
    return `
      <article class="g-prop${pk ? " is-taken" : ""}${sel ? " is-selected" : ""}">
        <button
          class="g-prop__expand"
          type="button"
          data-action="expand-stats"
          data-prop="${p.id}"
          aria-expanded="${state.expandedPropId === p.id}"
        >
          ${headshot(p)}
          <span>
            <span class="g-prop__name">${esc(p.player)}</span>
            <span class="g-prop__sub">${esc(propGameLabel(p))}</span>
          </span>
          <span>${state.expandedPropId === p.id ? "−" : "+"}</span>
        </button>
        <div class="g-prop__mkt"><span class="g-prop__stat">${STAT_LABEL[p.stat]}</span><span class="g-prop__line"><span>LINE</span><b>${p.line}</b></span></div>
        ${action}
        ${state.expandedPropId === p.id ? `
          <div class="g-prop__details">
            ${statsViewButtons}
            <div class="g-prop__averages">
              <!-- Player averages will go here -->
            </div>

            <div class="g-form">
              <div class="g-form__top">
                <span>LAST 5</span>
                <b>${overs} of 5 over</b>
              </div>
              <div class="g-bars" aria-hidden="true">
                ${bars}
                <span class="g-line" style="bottom:${((p.line / mx) * 100).toFixed(0)}%"></span>
              </div>
              <div class="g-vals">
                ${p.last5.map((v) => `<span>${v}</span>`).join("")}
              </div>
            </div>
          </div>
        ` : ""}
      </article>`;
  }

  function eligiblePlayerCardHTML(player) {
    const headshotPlayer = {
      player: player.name,
      team: player.team,
      teamAbbr: player.teamAbbr
    };

    const role = player.role
      ? player.role.charAt(0).toUpperCase() + player.role.slice(1)
      : "Reserve";

    return `
      <div class="g-eligible-player" style="
        display:flex;
        align-items:center;
        gap:9px;
        min-width:0;
        padding:8px;
        border:1px solid var(--border, rgba(255,255,255,.1));
        border-radius:10px;
      ">
        ${headshot(headshotPlayer, true)}
        <div style="min-width:0">
          <div class="g-prop__name" style="
            font-size:13px;
            line-height:1.3;
            overflow:hidden;
            text-overflow:ellipsis;
            white-space:nowrap;
          ">${esc(player.name)}</div>
          <div class="g-prop__sub" style="font-size:11px">
            ${esc(player.position)} · ${esc(role)}
          </div>
        </div>
      </div>
    `;
  }

  function eligibleGamesHTML() {
    if (!eligiblePlayersLoaded && eligiblePlayersLoading) {
      return `<div class="g-empty">Loading eligible players...</div>`;
    }

    if (!eligiblePlayersLoaded && eligiblePlayersError) {
      return `<div class="g-empty">Unable to load eligible players.</div>`;
    }

    if (!eligiblePlayers.length) {
      return `<div class="g-empty">No eligible players currently available.</div>`;
    }

    // Group eligible players by game.
    const games = new Map();

    eligiblePlayers.forEach((player) => {
      if (!games.has(player.gameId)) {
        games.set(player.gameId, {
          id: player.gameId,
          scheduledStart: player.scheduledStart,
          homeTeam: player.homeTeam,
          visitorTeam: player.visitorTeam,
          players: []
        });
      }

      games.get(player.gameId).players.push(player);
    });

    // Display the soonest game first.
    const sortedGames = Array.from(games.values()).sort(
      (a, b) =>
        new Date(a.scheduledStart || 0) -
        new Date(b.scheduledStart || 0)
    );

    return sortedGames.map((game) => {
      const expanded = state.expandedEligibleGameId === game.id;

      const gameTime = game.scheduledStart
        ? new Date(game.scheduledStart).toLocaleString([], {
            weekday: "short",
            hour: "numeric",
            minute: "2-digit"
          })
        : "Time unavailable";

      // Group players by team.
      const teams = new Map();

      game.players.forEach((player) => {
        const team = player.teamAbbr || player.team || "Unknown";

        if (!teams.has(team)) {
          teams.set(team, []);
        }

        teams.get(team).push(player);
      });

      const teamSections = Array.from(teams.entries()).map(
        ([team, players]) => {
          const visiblePlayers = expanded
            ? players
            : players.slice(0, 3);

          return `
            <div style="min-width:0">
              <h3 style="
                font-size:12px;
                font-weight:600;
                margin:0 0 8px;
                color:var(--text-secondary, #aaa);
              ">${esc(team)} <span class="g-faint">(${players.length})</span></h3>

              <div style="
                display:grid;
                grid-template-columns:repeat(auto-fit,minmax(145px,1fr));
                gap:7px;
              ">
                ${visiblePlayers.map(eligiblePlayerCardHTML).join("")}
              </div>
            </div>
          `;
        }
      ).join("");

      const matchup = [
        game.homeTeam || "Home",
        game.visitorTeam || "Away"
      ].join(" vs. ");

      return `
        <section class="g-panel" style="margin-bottom:12px">
          <button
            type="button"
            data-action="toggle-eligible-game"
            data-game="${esc(game.id)}"
            aria-expanded="${expanded}"
            style="
              display:flex;
              justify-content:space-between;
              align-items:center;
              width:100%;
              padding:12px;
              background:transparent;
              border:0;
              color:inherit;
              text-align:left;
              cursor:pointer;
            "
          >
            <span>
              <strong style="font-size:14px">${esc(matchup)}</strong>
              <span class="g-muted g-small" style="display:block;margin-top:3px">
                ${esc(gameTime)} · ${game.players.length} eligible players
              </span>
            </span>
            <span style="font-size:18px">
              ${expanded ? "−" : "+"}
            </span>
          </button>

          <div style="
            display:grid;
            grid-template-columns:repeat(auto-fit,minmax(220px,1fr));
            gap:14px;
            padding:0 12px 12px;
          ">
            ${teamSections}
          </div>

          <div style="padding:0 12px 12px;text-align:center">
            <span class="g-muted g-small">
              ${expanded ? "Click matchup to collapse" : "Click matchup to see all players"}
            </span>
          </div>
        </section>
      `;
    }).join("");
  }

  function slipHTML() {
    if (isComplete()) return "";
    const who = memberName(memberIdForPick(currentPickNo()));
    if (state.confirming) {
      const p = prop(state.confirming.propId);
      return `<div class="g-slip g-slip--done" role="status"><span class="g-slip__check">${icon("check")}</span>
        <div class="g-slip__txt"><b>Pick confirmed</b><p>${esc(memberName(state.confirming.memberId))} takes ${esc(pickLabel(p, state.confirming.side))} at ${fmtOdds(oddsFor(p, state.confirming.side))}</p></div></div>`;
    }
    if (state.selection) {
      const p = prop(state.selection.propId);
      const s = state.selection.side;
      const odds = oddsFor(p, s);
      return `<div class="g-slip" role="region" aria-label="Pick slip">${headshot(p, true)}
        <div class="g-slip__txt"><b>${esc(p.player)} · <em>${s.toUpperCase()} ${p.line} ${STAT_LABEL[p.stat]}</em> · ${fmtOdds(odds)}</b><p>Pick ${currentPickNo()} for ${esc(who)} · ${CONFIG.stake} Credits to win ${payout(odds)}</p></div>
        <div class="g-slip__btns"><button class="btn btn--ghost" type="button" data-action="cancel">Cancel</button><button class="btn btn--accent" type="button" data-action="confirm" data-key="confirm">${icon("check")}Confirm pick</button></div></div>`;
    }
    if (state.clock.expired) return `<div class="g-slip g-slip--hint">${esc(who)}'s time ran out. The best available prediction is being auto-drafted.</div>`;
    return `<div class="g-slip g-slip--hint">Select Over or Under on a prediction to make ${esc(who)}'s pick.</div>`;
  }

  function draftHTML() {
    const open = PROPS.filter((p) => !takenBy(p.id)).length;

    let list = PROPS.filter(
      (p) => state.filter === "all" || p.stat === state.filter
    );

    if (state.hideDrafted) {
      list = list.filter((p) => !takenBy(p.id));
    }

    const chip = (key, label) =>
      `<button class="chip${state.filter === key ? " is-active" : ""}" type="button" aria-pressed="${state.filter === key}" data-action="filter" data-filter="${key}" data-key="filter-${key}">${label}</button>`;

    const chips = `
      <div class="chips" role="group" aria-label="Filter predictions">
        ${chip("all", "All props")}
        ${chip("pts", "Points")}
        ${chip("reb", "Rebounds")}
        ${chip("ast", "Assists")}
        <button class="chip${state.hideDrafted ? " is-active" : ""}" type="button" aria-pressed="${state.hideDrafted}" data-action="hide-drafted" data-key="hide">Hide drafted</button>
      </div>`;

    const cur = currentPickNo();

    const order = state.order.map((id, i) => {
      const made = state.picks.filter((p) => p.memberId === id).length;
      const nxt = nextPickFor(id);
      const isNow = !isComplete() && memberIdForPick(cur) === id;

      let note;

      if (isNow) note = state.clock.expired ? "Time expired" : "On the clock";
      else if (nxt === null) note = `Done · ${made} of ${CONFIG.rounds}`;
      else if (nxt === cur + 1) note = `Next · pick ${nxt}`;
      else note = `Pick ${nxt}`;

      const you = id === CONFIG.youId
        ? ` <span class="you">· You</span>`
        : "";

      return `<li class="${isNow ? "is-now" : nxt === null ? "is-dim" : ""}">
        <span class="pos">${i + 1}</span>
        ${avatar(id)}
        <span class="nm">
          ${esc(memberName(id))}${you}
          <small>${note}</small>
        </span>
        <span class="g-faint" style="font-size:12px">${made}/${CONFIG.rounds}</span>
      </li>`;
    }).join("");

    const hist = state.picks.length
      ? state.picks.slice().reverse().map((pk) => {
          const p = prop(pk.propId);

          const res = pk.result
            ? `<span class="g-res g-res--${pk.result}">${pk.result === "win" ? "Won" : "Lost"}</span>`
            : "";

          return `<li>
            <span class="no">#${pk.n}</span>
            <span>
              ${esc(p.player)}
              <span class="g-muted">${cap(pk.side)} ${p.line} ${STAT_SHORT[p.stat]}</span>
              <br>
              <span class="who">
                ${esc(memberName(pk.memberId))}
                ${pk.auto ? '<span class="g-auto">AUTO</span>' : ""}
              </span>
            </span>
            <span class="odds">${fmtOdds(oddsFor(p, pk.side))}${res}</span>
          </li>`;
        }).join("")
      : `<li class="g-faint">No picks yet.</li>`;

    // Real players expected to participate in upcoming NBA games.
    const eligiblePlayersSection = `
      <section class="g-eligible">
        <div class="g-sectionhead">
          <div>
            <h2 class="block__title">Eligible Players</h2>
            <p class="g-muted g-small">
              ${eligiblePlayers.length} players across upcoming games
            </p>
          </div>
        </div>

        ${eligibleGamesHTML()}
      </section>`;

    return `
      ${draftClockHTML()}
      ${boardHTML()}

      ${eligiblePlayersSection}

      <div class="g-draft">
        <div>
          <div class="g-sectionhead">
            <div>
              <h2 class="block__title">Available predictions</h2>
              <p class="g-muted g-small">
                ${open} of ${PROPS.length} open · Each pick risks ${CONFIG.stake} Credits
                ${playersLoaded ? ` · ${allPlayers.length} real players loaded` : playersLoading ? " · Loading player directory..." : playersError ? " · Player directory unavailable" : " · Player directory not loaded"}
              </p>
            </div>
          </div>

          ${slipHTML()}
          ${chips}

          ${
            list.length
              ? `<div class="g-props">${list.map(propCardHTML).join("")}</div>`
              : `<div class="g-empty">No predictions match this filter.</div>`
          }
        </div>

        <aside class="g-col g-col--tight">
          <section class="g-panel">
            <div class="g-panel__head g-panel__head--stack">
              <h2 class="g-panel__title">Draft order</h2>
              <span class="g-snake">${icon("snake")}Snake · reverses each round</span>
            </div>
            <ol class="g-order">${order}</ol>
          </section>

          <section class="g-panel">
            <div class="g-panel__head">
              <h2 class="g-panel__title">Pick history</h2>
              <span class="g-faint" style="font-size:12px">
                ${state.picks.length} pick${state.picks.length === 1 ? "" : "s"}
              </span>
            </div>
            <ol class="g-hist">${hist}</ol>
          </section>
        </aside>
      </div>`;
  }

  /* ---------- Leaderboard ---------- */
  function leaderboardHTML() {
    const list = ranked();
    const pod = (place) => {
      const m = list[place - 1];
      return `<div class="g-pod g-pod--${place}">${medal(place, true)}${avatar(m.id, "g-av--xl")}
        <p class="g-pod__name">${esc(m.name)}</p><p class="g-pod__net">${fmtNet(m.net)} <small>CR</small></p>
        <p class="g-pod__rec">${m.wins}–${m.losses} · ${winPct(m).toFixed(1)}%</p></div>`;
    };
    const moveTag = (id) => {
      const mv = state.moves[id];
      if (!mv) return "";
      return ` <span class="g-move g-move--${mv > 0 ? "up" : "down"}">${mv > 0 ? "▲" : "▼"} ${Math.abs(mv)}</span>`;
    };
    const rows = list.map((m, i) => `
      <tr class="${i === 0 ? "is-first" : ""}">
        <td class="rk">${i < 3 ? medal(i + 1) : `<span>${i + 1}</span>`}</td>
        <td><span class="g-who">${avatar(m.id)}${esc(m.name)}${m.id === CONFIG.youId ? "<small>You</small>" : ""}${moveTag(m.id)}</span></td>
        <td class="r net">${fmtNet(m.net)}</td><td class="r">${m.wins}</td><td class="r">${m.losses}</td>
        <td class="r"><span class="g-winbar"><i style="--w:${winPct(m).toFixed(0)}%"></i>${winPct(m).toFixed(1)}%</span></td>
      </tr>`).join("");
    const unsettled = state.picks.filter((p) => !p.result).length;

    return `
      <div class="g-sectionhead" style="margin-bottom:var(--s-5)">
        <div><h2 class="block__title">Season standings</h2><p class="g-muted g-small">Nov–Dec 2026 · Ranked by net Credits · ${CONFIG.stake} Credits risked per pick</p></div>
        <button class="btn btn--ghost" type="button" data-action="simulate" data-key="simulate" ${unsettled ? "" : "disabled"}>${icon("bolt")}Simulate tonight's results${unsettled ? ` (${unsettled})` : ""}</button>
      </div>
      <div class="g-podium">${pod(2)}${pod(1)}${pod(3)}</div>
      <div class="g-lbwrap"><table class="g-lb"><caption class="visually-hidden">Group leaderboard</caption>
        <thead><tr><th scope="col">Rank</th><th scope="col">Member</th><th scope="col" class="r">Net Credits</th><th scope="col" class="r">W</th><th scope="col" class="r">L</th><th scope="col" class="r">Win %</th></tr></thead>
        <tbody>${rows}</tbody></table></div>
      <p class="g-note">Demo: “Simulate” settles drafted picks with random results weighted by each player's last 5 games. Wins pay at the listed odds.</p>`;
  }

  /* ---------- Members ---------- */
  function membersHTML() {
    const g = group();
    const rows = state.members.map((m) => `
      <li>${avatar(m.id, "g-av--lg")}
        <span class="nm">${esc(m.name)}${m.id === CONFIG.youId ? "<small>You</small>" : ""}<span>${m.wins}–${m.losses} this season</span></span>
        <span class="g-role${m.role === "Owner" ? " g-role--owner" : ""}">${m.role}</span>
        <span class="g-muted g-small g-joined">${esc(m.joined)}</span>
        <span class="bal">${(CONFIG.startingBalance + m.net).toLocaleString()} <small>CR</small></span>
      </li>`).join("");
    return `
      <div class="g-mem">
        <section>
          <header class="block__head"><h2 class="block__title">Members</h2><span class="g-muted g-small">${state.members.length} of 5 spots filled</span></header>
          <ul class="g-mlist"><li class="g-mlist__hd"><span></span><span>Member</span><span>Role</span><span>Joined</span><span style="text-align:right">Balance</span></li>${rows}</ul>
        </section>
        <aside class="g-col g-col--tight">
          <section class="g-panel"><div class="g-panel__head"><h2 class="g-panel__title">Invite friends</h2></div>
            <p class="g-muted g-small" style="margin-bottom:var(--s-3)">Share this code. Groups hold up to five members.</p>
            <div class="g-code"><b>${esc(g.inviteCode)}</b><button class="btn btn--ghost" type="button" data-action="copy-code" data-key="copy">${icon("copy")}Copy</button></div>
            <div class="g-act" style="margin-top:var(--s-4)"><button class="btn btn--primary" type="button" data-action="invite">${icon("userplus")}Invite members</button></div>
          </section>
          <section class="g-panel"><div class="g-panel__head"><h2 class="g-panel__title">Group settings</h2></div>
            <div class="g-act">
              <button class="btn btn--ghost" type="button" data-action="soon" data-msg="Draft settings are coming soon.">${icon("settings")}Draft settings<span class="g-faint">${CONFIG.pickSeconds}s · ${CONFIG.rounds} rounds</span></button>
              <button class="btn btn--ghost" type="button" data-action="soon" data-msg="Credit rules are coming soon.">${icon("coin")}Credit rules<span class="g-faint">${CONFIG.stake} / pick</span></button>
              <button class="btn btn--danger" type="button" data-action="leave">${icon("door")}Leave group</button>
            </div>
          </section>
        </aside>
      </div>`;
  }

  /* ---------- Render ---------- */
  function render() {
    const root = app();
    if (!mounted || !root || !state) return;
    const focusKey = document.activeElement && root.contains(document.activeElement) ? document.activeElement.dataset.key : null;

    const panels = { overview: overviewHTML, draft: draftHTML, leaderboard: leaderboardHTML, members: membersHTML };
    root.innerHTML = `${headerHTML()}<div id="g-panel" role="tabpanel" aria-labelledby="g-tab-${state.tab}">${panels[state.tab]()}</div>`;
    freshPick = 0;

    if (focusKey) {
      const el = root.querySelector(`[data-key="${focusKey}"]`);
      if (el && !el.disabled) el.focus({ preventScroll: true });
    }
  }

  function updateClocks() {
    const root = app();
    if (!mounted || !root) return;
    const sec = secondsLeft();
    const c = 2 * Math.PI * 44;
    root.querySelectorAll("[data-clock]").forEach((el) => {
      const text = el.querySelector(".g-timer__text b");
      const progress = el.querySelector(".prog");
      if (text) text.textContent = fmtClock(sec);
      if (progress) progress.setAttribute("stroke-dashoffset", (c * (1 - sec / CONFIG.pickSeconds)).toFixed(1));
    });
    const cls = clockStateClass();
    root.querySelectorAll("[data-clock-root]").forEach((el) => {
      el.classList.remove("is-low", "is-expired", "is-paused");
      if (cls && cls !== "is-done") el.classList.add(cls);
    });
  }

  /* ---------- Toast + screen-reader announcements ---------- */
  let toastEl = null;
  let toastTimer = null;
  function toast(msg) {
    if (!toastEl) {
      toastEl = document.createElement("div");
      toastEl.className = "g-toast";
      toastEl.setAttribute("role", "status");
      document.body.appendChild(toastEl);
    }
    toastEl.innerHTML = `${icon("check")}<span>${esc(msg)}</span>`;
    toastEl.classList.add("is-on");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toastEl.classList.remove("is-on"), 2800);
  }

  let liveEl = null;
  function announce(msg) {
    if (!liveEl) {
      liveEl = document.createElement("div");
      liveEl.className = "visually-hidden";
      liveEl.setAttribute("aria-live", "assertive");
      document.body.appendChild(liveEl);
    }
    liveEl.textContent = msg;
  }

  function copyInviteCode() {
    const code = group().inviteCode;
    const done = () => toast(`Invite code ${code} copied`);
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(code).then(done, () => toast(`Invite code: ${code}`));
    } else {
      toast(`Invite code: ${code}`);
    }
  }

  /* =======================================================
     7. EVENTS
     ======================================================= */
  function setTab(tab) {
    if (!TABS.includes(tab)) return;
    state.tab = tab;
    state.menuOpen = false;
    history.replaceState(null, "", `#groups/${state.groupId}/${tab}`);
    render();
    const tabs = app().querySelector(".g-tabs");
    if (tabs) {
      const top = tabs.getBoundingClientRect().top + window.scrollY - 80;
      if (window.scrollY > top) window.scrollTo({ top });
    }
  }

  document.addEventListener("click", (e) => {
    const root = app();
    if (!mounted || !root) return;

    const found = e.target.closest("[data-action]");
    const el = found && root.contains(found) ? found : null;
    const a = el ? el.dataset.action : null;

    if (state.menuOpen && !e.target.closest(".g-menu") && a !== "menu") {
      state.menuOpen = false;
      if (!a) { render(); return; }
    }
    if (!el) return;

    if (a === "tab") setTab(el.dataset.tab);
    else if (a === "menu") { state.menuOpen = !state.menuOpen; render(); }
    else if (a === "side") selectSide(el.dataset.prop, el.dataset.side);
    else if (a === "cancel") { state.selection = null; render(); }
    else if (a === "confirm") confirmSelection();
    else if (a === "pause") togglePause();
    else if (a === "restart") restartDraft();
    else if (a === "filter") { state.filter = el.dataset.filter; render(); }
    else if (a === "hide-drafted") { state.hideDrafted = !state.hideDrafted; render(); }
    else if (a === "simulate") simulateResults();
    else if (a === "copy-code") { state.menuOpen = false; render(); copyInviteCode(); }
    else if (a === "invite") { state.menuOpen = false; render(); toast(`Invites are coming soon. Share code ${group().inviteCode} for now.`); }
    else if (a === "leave") { state.menuOpen = false; render(); toast("Leaving a group is disabled in this prototype."); }
    else if (a === "soon") { state.menuOpen = false; render(); toast(el.dataset.msg); }
    else if (a === "toggle-eligible-game") {
      const gameId = el.dataset.game;

      state.expandedEligibleGameId =
        state.expandedEligibleGameId === gameId ? null : gameId;

      render();
    }
    else if (a === "expand-stats") {
      state.expandedPropId =
        state.expandedPropId === el.dataset.prop ? null : el.dataset.prop;
      render();
    }
    else if (a === "stats-view") {
      state.statsViews[el.dataset.prop] = el.dataset.view;
      render();
    }
  });

  document.addEventListener("keydown", (e) => {
    if (!mounted || !state) return;
    if (e.key === "Escape" && state.menuOpen) { state.menuOpen = false; render(); }
    if ((e.key === "ArrowRight" || e.key === "ArrowLeft") && e.target.classList && e.target.classList.contains("g-tab")) {
      const i = TABS.indexOf(state.tab) + (e.key === "ArrowRight" ? 1 : -1);
      setTab(TABS[(i + TABS.length) % TABS.length]);
      app().querySelector(`#g-tab-${state.tab}`).focus();
    }
  });

  // Draft clock: one interval for the whole prototype.
  setInterval(() => {
    if (!state) return;
    if (!isComplete() && !state.clock.expired && !state.confirming && state.clock.pausedLeft === null && secondsLeft() <= 0) {
      onExpire();
      return;
    }
    updateClocks();
  }, 250);

  // Refresh from the backend cache, not directly from ESPN.
  setInterval(() => {
    if (mounted && (!gamesLastUpdated || Date.now() - gamesLastUpdated >= CONFIG.gamesRefreshSeconds * 1000 - 1000)) {
      fetchGames();
    }
  }, CONFIG.gamesRefreshSeconds * 1000);

  // Refresh the cached player directory every five minutes.
  setInterval(() => {
    if (
      mounted &&
      (!playersLastUpdated ||
        Date.now() - playersLastUpdated >= CONFIG.playersRefreshSeconds * 1000 - 1000)
    ) {
      fetchPlayers();
    }
  }, CONFIG.playersRefreshSeconds * 1000);

  // Refresh eligible players from the Bluff backend cache.
  setInterval(() => {
    if (
      mounted &&
      (!eligiblePlayersLastUpdated ||
        Date.now() - eligiblePlayersLastUpdated >= CONFIG.eligiblePlayersRefreshSeconds * 1000 - 1000)
    ) {
      fetchEligiblePlayers();
    }
  }, CONFIG.eligiblePlayersRefreshSeconds * 1000);

  /* =======================================================
     8. ROUTING (#groups/<id>[/<tab>])
     ======================================================= */
  function parseHash() {
    const parts = (location.hash || "").slice(1).split("/");
    if (parts[0] !== "groups" || !parts[1]) return null;
    return { groupId: parts[1], tab: TABS.includes(parts[2]) ? parts[2] : "overview" };
  }

  function onRoute() {
    const route = parseHash();
    const root = app();

    if (!route || !root) {
      mounted = false;
      return;
    }

    if (!GROUPS[route.groupId]) {
      mounted = false;
      root.innerHTML = `<div class="g-missing"><a class="g-back" href="#groups">${icon("chevron")}Your Groups</a><h1 class="page-title">Group not found</h1><p class="page-lede">This group doesn't exist or you're not a member.</p></div>`;
      return;
    }

    if (!state || state.groupId !== route.groupId) {
      createState(route.groupId);
    }

    state.tab = route.tab;
    state.menuOpen = false;
    mounted = true;

    document.title = `${group().name} — Bluff`;

    render();

    // Load games immediately when entering a group.
    // Existing cached games remain visible during background refreshes.
    if (
      !gamesLoaded ||
      !gamesLastUpdated ||
      Date.now() - gamesLastUpdated >= CONFIG.gamesRefreshSeconds * 1000
    ) {
      fetchGames();
    }

    // Load the player directory and refresh it when stale.
    if (
      !playersLoaded ||
      !playersLastUpdated ||
      Date.now() - playersLastUpdated >= CONFIG.playersRefreshSeconds * 1000
    ) {
      fetchPlayers();
    }

    // Load eligible players and refresh them when stale.
    if (
      !eligiblePlayersLoaded ||
      !eligiblePlayersLastUpdated ||
      Date.now() - eligiblePlayersLastUpdated >=
        CONFIG.eligiblePlayersRefreshSeconds * 1000
    ) {
      fetchEligiblePlayers();
    }
  }

  window.addEventListener("hashchange", onRoute);
  onRoute();
})();