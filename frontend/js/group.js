/* =========================================================
   Bluff — Group detail
   Renders into #groupApp:
   - #groups/<groupId>[/<tab>]          tabs: overview · draft · leaderboard · members
   - #groups/<groupId>/game/<gameId>    player prediction screen for one game

   Live data (Bluff backend):
   - /api/games         schedule, status and scores
   - /api/player-props  each game's eight eligible players per team with DraftKings lines
   Demo data: members, leaderboard records and simulated results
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
    pickWindowOpensMinutes: 240,
    pickWindowClosesMinutes: 3
  };

  const PLAYER_PROPS_REFRESH_SECONDS = 900;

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

  // Backend market keys, in default-stat order.
  const MARKETS = [
    { key: "player_points", label: "Points", short: "PTS" },
    { key: "player_rebounds", label: "Rebounds", short: "REB" },
    { key: "player_assists", label: "Assists", short: "AST" },
    { key: "player_steals", label: "Steals", short: "STL" },
    { key: "player_blocks", label: "Blocks", short: "BLK" }
  ];
  const MARKET_BY_KEY = Object.fromEntries(MARKETS.map((m) => [m.key, m]));

  // Fields a selection and a pick carry from the real DraftKings outcome.
  const PICK_FIELDS = [
    "player_id", "player_name", "espn_athlete_id", "team_abbr", "espn_game_id", "event_id",
    "market", "line", "side", "odds", "sportsbook", "sportsbook_key", "book_event_id", "book_outcome_id"
  ];

  // Full backend schedule, including historical games.
  // Do not filter or delete historical data from this collection.
  let allGames = [];
  let gamesLoaded = false;
  let gamesLoading = false;
  let gamesError = null;
  let gamesLastUpdated = null;

  // Live player props: /api/player-props, indexed by ESPN game ID.
  let playerProps = [];
  let propsByGameId = new Map();
  let playerPropsLoaded = false;
  let playerPropsRequest = null;
  let playerPropsError = null;
  let playerPropsLastUpdated = 0;

  const SEED_DRAFT = {
    order: ["carlos", "caleb", "duffy", "harrison", "limiting"],
    startedMinutesAgo: 12
  };

  const SEED_HISTORY = [
    { memberId: "duffy", text: "<b>Duffy</b> moved into 3rd place", label: "Yesterday" },
    { memberId: "harrison", text: "<b>Harrison</b> joined the group", label: "Nov 9" }
  ];

  const TABS = ["overview", "draft", "leaderboard", "members"];

  /* =======================================================
     2. STATE
     ======================================================= */
  let state = null;
  let mounted = false;
  let expireTimer = null;
  let confirmTimer = null;
  let freshPick = 0;

  function waitingClock() {
    return { endsAt: 0, pausedLeft: CONFIG.pickSeconds, expired: false, waiting: true };
  }

  function createState(groupId) {
    const s = {
      groupId,
      view: "tab",
      tab: "overview",
      gameId: null,
      members: MEMBERS.map((m) => ({ ...m })),
      order: SEED_DRAFT.order.slice(),
      picks: [],
      selection: null,
      confirming: null,
      clock: waitingClock(),
      activity: [],
      moves: {},
      menuOpen: false,
      teamByGame: {},
      statByPlayer: {}
    };
    state = s;

    s.activity.push(activityItem(null, "<b>The group draft is set</b> · order randomized", Date.now() - SEED_DRAFT.startedMinutesAgo * 60000));
    SEED_HISTORY.forEach((h) => s.activity.push({ ...activityItem(h.memberId, h.text, null), label: h.label }));
    syncDraftClock();
    return s;
  }

  /* =======================================================
     3. HELPERS
     ======================================================= */
  const app = () => document.getElementById("groupApp");
  const group = () => GROUPS[state.groupId];
  const member = (id) => state.members.find((m) => m.id === id);
  const memberName = (id) => member(id).name;
  const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);
  const isNum = (n) => typeof n === "number" && Number.isFinite(n);
  const fmtOdds = (n) => (isNum(n) ? (n > 0 ? `+${n}` : `${n}`) : "—");
  const payout = (odds) => (odds > 0 ? Math.round(CONFIG.stake * odds / 100) : Math.round(CONFIG.stake * 100 / Math.abs(odds)));
  const sideKey = (side) => String(side || "").toLowerCase();
  const sideName = (side) => cap(sideKey(side));
  const marketInfo = (key) => MARKET_BY_KEY[key] || { key, label: key, short: key };
  const playerKey = (player) => String(player.player_id);
  const pickLabel = (pk) => `${pk.player_name} ${sideName(pk.side)} ${pk.line} ${marketInfo(pk.market).label}`;
  const groupHash = (path) => `#groups/${encodeURIComponent(state.groupId)}/${path}`;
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

  function impliedProbability(odds) {
    if (!isNum(odds) || odds === 0) return 0;
    return odds < 0 ? -odds / (-odds + 100) : 100 / (odds + 100);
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

  // Works for backend players, selections and picks (all carry espn_athlete_id and team_abbr).
  function headshot(player, small = false) {
    const url = player.espn_athlete_id
      ? `https://a.espncdn.com/i/headshots/nba/players/full/${encodeURIComponent(player.espn_athlete_id)}.png`
      : null;
    const team = player.team_abbr || "";
    const img = url
      ? `<img src="${esc(url)}" alt="" loading="lazy" onerror="this.parentNode.classList.add('is-empty');this.remove()">`
      : "";
    const teamLogo = !small && (window.BluffTeamLogos || {})[team]
      ? `<img class="g-shot__team" src="${logo(team)}" alt="">`
      : "";

    return `<div class="g-shotwrap">
      <div class="g-shot${small ? " g-shot--sm" : ""}${url ? "" : " is-empty"}"><svg viewBox="0 0 40 40" aria-hidden="true"><circle cx="20" cy="15" r="8"/><path d="M4 40c1.5-9 8-13.5 16-13.5S34.5 31 36 40z"/></svg>${img}</div>
      ${teamLogo}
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

      // Pick windows open and close over time.
      if (state) syncDraftClock();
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

  function findGame(gameId) {
    return allGames.find((g) => g.id === String(gameId)) || null;
  }

  function isLiveGame(game) {
    return ["in", "live", "in_progress", "halftime", "period"].includes(game.status);
  }

  function isOverGame(game) {
    return game.postponed || ["final", "post", "postponed", "canceled", "cancelled"].includes(game.status);
  }

  function isUpcomingGame(game) {
    if (isOverGame(game)) return false;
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

  // Mirrors the backend window: opens 4 hours before tipoff, closes 3 minutes after.
  function pickWindow(game) {
    const start = Date.parse(game.scheduledStart);
    if (!Number.isFinite(start)) return null;
    return {
      opens: start - CONFIG.pickWindowOpensMinutes * 60000,
      closes: start + CONFIG.pickWindowClosesMinutes * 60000
    };
  }

  function pickWindowState(game) {
    const win = pickWindow(game);
    if (!win || isOverGame(game)) return "closed";
    const now = Date.now();
    if (now < win.opens) return "upcoming";
    if (now > win.closes) return "closed";
    return "open";
  }

  // The backend only returns lines inside the window; this also stops picks once a cached window closes.
  function isGamePickable(gameId) {
    const game = findGame(gameId);
    return !game || pickWindowState(game) === "open";
  }

  function sameDay(a, b) {
    return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
  }

  function formatMoment(ms) {
    const when = new Date(ms);
    const time = when.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    if (sameDay(when, new Date())) return time;
    return `${when.toLocaleDateString([], { weekday: "short" })} ${time}`;
  }

  function formatGameTime(game) {
    const start = new Date(game.scheduledStart);
    if (Number.isNaN(start.getTime())) return "Time TBA";

    const today = new Date();
    const tomorrow = new Date();
    tomorrow.setDate(today.getDate() + 1);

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
    if (isLiveGame(game)) return "Live";
    if (game.postponed || game.status === "postponed") return "Postponed";
    if (["final", "post"].includes(game.status)) return "Final";
    return "Scheduled";
  }

  function nextWindowOpening() {
    const opens = allGames
      .filter((g) => isUpcomingGame(g) && pickWindowState(g) === "upcoming")
      .map((g) => pickWindow(g).opens)
      .sort((a, b) => a - b);
    return opens.length ? opens[0] : null;
  }

  /* =======================================================
     4B. LIVE PLAYER PROPS
     ======================================================= */

  function indexPlayerProps(games) {
    propsByGameId = new Map();
    games.forEach((game) => {
      if (game && game.espn_game_id != null) propsByGameId.set(String(game.espn_game_id), game);
    });
  }

  // Reuses the cached response until it is PLAYER_PROPS_REFRESH_SECONDS old,
  // and shares one request when several callers ask at once.
  function fetchPlayerProps(forceRefresh = false) {
    const fresh =
      playerPropsLoaded &&
      Date.now() - playerPropsLastUpdated < PLAYER_PROPS_REFRESH_SECONDS * 1000;

    if (!forceRefresh && fresh) return Promise.resolve(playerProps);
    if (playerPropsRequest) return playerPropsRequest;

    playerPropsError = null;

    playerPropsRequest = (async () => {
      try {
        const response = await fetch(`${API_BASE}/api/player-props`, {
          method: "GET",
          cache: "no-store"
        });

        if (!response.ok) {
          throw new Error(`Player props request failed (${response.status})`);
        }

        const data = await response.json();

        if (!Array.isArray(data)) {
          throw new Error("Unexpected /api/player-props response format");
        }

        playerProps = data;
        indexPlayerProps(data);
        playerPropsLoaded = true;
        playerPropsLastUpdated = Date.now();

        if (state) {
          revalidateSelection();
          syncDraftClock();
        }
      } catch (error) {
        console.error("Bluff: could not load player props:", error);
        playerPropsError = error.message || "Unable to load player props";
      } finally {
        playerPropsRequest = null;
        if (mounted) render();
      }

      return playerProps;
    })();

    return playerPropsRequest;
  }

  function propsGame(gameId) {
    return propsByGameId.get(String(gameId)) || null;
  }

  function gamePlayers(gameId) {
    const game = propsGame(gameId);
    return game && Array.isArray(game.players) ? game.players : [];
  }

  function findPlayer(gameId, key) {
    return gamePlayers(gameId).find((p) => playerKey(p) === key) || null;
  }

  // The DraftKings Over and Under for one market, or null when the market has no line.
  function marketOutcomes(player, market) {
    const list = player && player.props && Array.isArray(player.props[market]) ? player.props[market] : [];
    const dk = list.filter((o) => o && o.sportsbook_key === "draftkings" && isNum(o.line));
    const over = dk.find((o) => sideKey(o.side) === "over") || null;
    const unders = dk.filter((o) => sideKey(o.side) === "under");
    const under = (over && unders.find((o) => o.line === over.line)) || unders[0] || null;
    return over || under ? { over, under } : null;
  }

  function hasLines(player) {
    return MARKETS.some((m) => marketOutcomes(player, m.key));
  }

  function defaultMarket(player) {
    return (MARKETS.find((m) => marketOutcomes(player, m.key)) || MARKETS[0]).key;
  }

  function selectedMarket(player) {
    return state.statByPlayer[playerKey(player)] || defaultMarket(player);
  }

  function buildSelection(gameId, player, market, outcome) {
    const game = propsGame(gameId);
    return {
      player_id: player.player_id,
      player_name: player.player_name,
      espn_athlete_id: player.espn_athlete_id,
      team_abbr: player.team_abbr,
      espn_game_id: String(gameId),
      event_id: game ? game.event_id : null,
      market,
      line: outcome.line,
      side: sideName(outcome.side),
      odds: outcome.odds,
      sportsbook: outcome.sportsbook,
      sportsbook_key: outcome.sportsbook_key,
      book_event_id: outcome.book_event_id,
      book_outcome_id: outcome.book_outcome_id
    };
  }

  function pickFields(source) {
    const out = {};
    PICK_FIELDS.forEach((field) => { out[field] = source[field]; });
    return out;
  }

  function currentOutcome(sel) {
    const player = findPlayer(sel.espn_game_id, String(sel.player_id));
    const pair = player && marketOutcomes(player, sel.market);
    return pair ? pair[sideKey(sel.side)] : null;
  }

  // Keeps the selection tied to a line that still exists; returns false when it was cleared.
  function revalidateSelection() {
    const sel = state.selection;
    if (!sel) return true;

    const outcome = currentOutcome(sel);
    const invalid =
      !outcome ||
      !isNum(outcome.odds) ||
      outcome.line !== sel.line ||
      takenBy(String(sel.player_id), sel.market) ||
      !isGamePickable(sel.espn_game_id);

    if (invalid) {
      state.selection = null;
      toast(`${sel.player_name}'s ${marketInfo(sel.market).label.toLowerCase()} line changed or closed. Pick again.`);
      return false;
    }

    if (outcome.odds !== sel.odds || outcome.book_outcome_id !== sel.book_outcome_id) {
      const before = sel.odds;
      sel.odds = outcome.odds;
      sel.book_outcome_id = outcome.book_outcome_id;
      sel.book_event_id = outcome.book_event_id;
      if (before !== sel.odds) toast(`Odds updated: ${pickLabel(sel)} is now ${fmtOdds(sel.odds)}`);
    }

    return true;
  }

  // The open outcome DraftKings rates most likely to hit; used for auto-picks.
  function bestOpenOutcome() {
    let best = null;

    propsByGameId.forEach((game, gameId) => {
      if (!isGamePickable(gameId)) return;

      (game.players || []).forEach((player) => {
        MARKETS.forEach((m) => {
          if (takenBy(playerKey(player), m.key)) return;
          const pair = marketOutcomes(player, m.key);
          if (!pair) return;

          ["over", "under"].forEach((side) => {
            const outcome = pair[side];
            if (!outcome || !isNum(outcome.odds)) return;
            const probability = impliedProbability(outcome.odds);
            if (!best || probability > best.probability) {
              best = { probability, selection: buildSelection(gameId, player, m.key, outcome) };
            }
          });
        });
      });
    });

    return best ? best.selection : null;
  }

  /* =======================================================
     5. DRAFT ENGINE (snake order, clock, picks)
     ======================================================= */
  const totalPicks = () => state.order.length * CONFIG.rounds;
  const currentPickNo = () => state.picks.length + 1;
  const isComplete = () => state.picks.length >= totalPicks();
  const roundOf = (n) => Math.ceil(n / state.order.length);
  const pickInRound = (n) => ((n - 1) % state.order.length) + 1;
  const takenBy = (key, market) => state.picks.find((p) => String(p.player_id) === key && p.market === market);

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
    state.clock = { endsAt: Date.now() + CONFIG.pickSeconds * 1000, pausedLeft: null, expired: false, waiting: false };
  }

  function resumeClock() {
    if (state.clock.pausedLeft === null || state.clock.waiting) return;
    state.clock.endsAt = Date.now() + state.clock.pausedLeft * 1000;
    state.clock.pausedLeft = null;
  }

  // The clock only runs while at least one real line can be picked.
  function syncDraftClock() {
    if (!state || isComplete() || state.confirming) return;

    const open = Boolean(bestOpenOutcome());

    if (state.clock.waiting && open) {
      restartClock();
    } else if (!state.clock.waiting && !open) {
      clearTimeout(expireTimer);
      state.clock = waitingClock();
      state.selection = null;
    }
  }

  function togglePause() {
    if (isComplete() || state.clock.expired || state.clock.waiting || state.confirming) return;
    if (state.clock.pausedLeft === null) {
      state.clock.pausedLeft = secondsLeft();
    } else {
      resumeClock();
    }
    render();
  }

  function canPick() {
    return !isComplete() && !state.clock.expired && !state.clock.waiting && !state.confirming;
  }

  function selectTeam(abbr) {
    if (!state.gameId) return;
    state.teamByGame[state.gameId] = abbr;
    render();
  }

  function selectStat(key, market) {
    if (!MARKET_BY_KEY[market]) return;
    state.statByPlayer[key] = market;

    const sel = state.selection;
    if (sel && String(sel.player_id) === key && sel.market !== market) state.selection = null;
    render();
  }

  function selectSide(gameId, key, side) {
    if (!canPick() || !isGamePickable(gameId)) return;

    const player = findPlayer(gameId, key);
    if (!player) return;

    const market = selectedMarket(player);
    if (takenBy(key, market)) return;

    const pair = marketOutcomes(player, market);
    const outcome = pair && pair[side];
    if (!outcome || !isNum(outcome.odds)) return;

    const sel = state.selection;
    const same = sel && String(sel.player_id) === key && sel.market === market && sideKey(sel.side) === side;
    state.selection = same ? null : buildSelection(gameId, player, market, outcome);
    render();
  }

  function confirmSelection() {
    if (!state.selection || !canPick()) return;
    if (!revalidateSelection()) { render(); return; }

    const sel = state.selection;
    state.confirming = { ...pickFields(sel), memberId: memberIdForPick(currentPickNo()) };
    state.clock.pausedLeft = secondsLeft();
    render();
    clearTimeout(confirmTimer);
    confirmTimer = setTimeout(() => {
      const pick = state.confirming;
      state.confirming = null;
      makePick(pick, false);
    }, 1100);
  }

  function makePick(outcome, auto) {
    if (isComplete() || takenBy(String(outcome.player_id), outcome.market)) {
      resumeClock();
      render();
      return;
    }

    const n = currentPickNo();
    const memberId = memberIdForPick(n);
    state.picks.push({ ...pickFields(outcome), n, memberId, auto, result: null });
    freshPick = n;
    addActivity(memberId, `<b>${esc(memberName(memberId))}</b> ${auto ? "auto-drafted" : "drafted"} ${esc(pickLabel(outcome))} (${fmtOdds(outcome.odds)})`);
    state.selection = null;

    if (isComplete()) {
      clearTimeout(expireTimer);
      state.clock = { endsAt: 0, pausedLeft: 0, expired: false, waiting: false };
      addActivity(null, `<b>The draft is complete</b> · ${totalPicks()} picks locked`);
      toast("Draft complete. Simulate results from the Leaderboard tab.");
    } else {
      restartClock();
      syncDraftClock();
    }
    render();
  }

  function autoPick() {
    const selection = bestOpenOutcome();
    if (!selection) {
      syncDraftClock();
      render();
      return;
    }
    makePick(selection, true);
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
    state.clock = waitingClock();
    syncDraftClock();
    addActivity(null, `<b>A new draft has started</b> · order randomized (${order.map(memberName).join(", ")})`);
    toast(`New draft order: ${order.map(memberName).join(" → ")}`);
    render();
  }

  // Demo settlement: each pick wins at the DraftKings implied probability of its side.
  function simulateResults() {
    const open = state.picks.filter((p) => !p.result);
    if (!open.length) { toast("No unsettled picks yet. Draft some predictions first."); return; }

    const before = {};
    ranked().forEach((m, i) => { before[m.id] = i + 1; });

    open.forEach((pk) => {
      const m = member(pk.memberId);
      const won = Math.random() < impliedProbability(pk.odds);
      const delta = won ? payout(pk.odds) : -CONFIG.stake;
      pk.result = won ? "win" : "loss";
      m.net += delta;
      if (won) m.wins += 1; else m.losses += 1;
      addActivity(m.id, `<b>${esc(m.name)}</b> ${won ? "hit" : "missed"} ${esc(pickLabel(pk))} · ${fmtNet(delta)}`);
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
    if (isComplete()) return { active: false, label: "Draft complete" };
    if (state.clock.waiting) return { active: false, label: "Waiting for lines" };
    return { active: true, label: "Draft active" };
  }

  function headerHTML() {
    const g = group();
    const st = statusInfo();
    const activeTab = state.view === "game" ? "overview" : state.tab;
    const tabLabels = {
      overview: "Overview",
      draft: `Draft${st.active ? "<i aria-hidden=\"true\"></i>" : ""}`,
      leaderboard: "Leaderboard",
      members: `Members<small>${state.members.length}</small>`
    };
    const tabs = TABS.map((t) => `<button class="g-tab" role="tab" type="button" id="g-tab-${t}" aria-controls="g-panel" aria-selected="${activeTab === t}" data-action="tab" data-tab="${t}" data-key="tab-${t}">${tabLabels[t]}</button>`).join("");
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

  function clockLabel() {
    if (state.clock.waiting) return "Waiting";
    if (state.clock.expired) return "Time's up";
    if (state.clock.pausedLeft !== null && !isComplete() && !state.confirming) return "Paused";
    return "left";
  }

  function ringHTML(size) {
    const sec = secondsLeft();
    const c = 2 * Math.PI * 44;
    const off = c * (1 - sec / CONFIG.pickSeconds);
    return `<div class="g-timer" data-clock style="width:${size}px;height:${size}px" role="timer" aria-label="Time remaining">
      <svg viewBox="0 0 100 100" aria-hidden="true"><circle class="track" cx="50" cy="50" r="44"/><circle class="prog" cx="50" cy="50" r="44" stroke-dasharray="${c.toFixed(1)}" stroke-dashoffset="${off.toFixed(1)}"/></svg>
      <div class="g-timer__text"><b style="font-size:${Math.round(size * 0.3)}px">${fmtClock(sec)}</b><span style="font-size:${Math.max(8, Math.round(size * 0.085))}px" data-clock-label>${clockLabel()}</span></div>
    </div>`;
  }

  function fmtClock(sec) {
    return `${String(Math.floor(sec / 60)).padStart(2, "0")}:${String(sec % 60).padStart(2, "0")}`;
  }

  function clockStateClass() {
    if (isComplete()) return "is-done";
    if (state.clock.waiting) return "is-waiting";
    if (state.clock.expired) return "is-expired";
    if (state.clock.pausedLeft !== null && !state.confirming) return "is-paused";
    return secondsLeft() <= 10 ? "is-low" : "";
  }

  function turnLabel() {
    if (state.clock.waiting) return "Up first";
    if (state.clock.expired) return "Turn ended";
    return "On the clock";
  }

  function waitingText() {
    const opens = nextWindowOpening();
    return `The clock starts when DraftKings lines post for a game in the pick window (${CONFIG.pickWindowOpensMinutes / 60} hours before tipoff)${opens ? `. Next window opens ${esc(formatMoment(opens))}` : ""}.`;
  }

  /* ---------- Game cards (overview + draft) ---------- */
  function gameTag(game) {
    const windowState = pickWindowState(game);

    if (windowState === "upcoming") {
      return { cls: "", text: `Lines open ${formatMoment(pickWindow(game).opens)}` };
    }

    if (windowState === "closed") {
      return { cls: "g-tag--closed", text: isLiveGame(game) ? "Live · picks closed" : "Picks closed" };
    }

    const players = gamePlayers(game.id);
    if (players.some(hasLines)) return { cls: "g-tag--open", text: "Lines open" };
    if (!playerPropsLoaded) return { cls: "", text: playerPropsError ? "Lines unavailable" : "Loading lines" };
    return { cls: "", text: "Lines pending" };
  }

  function gameCardHTML(gm) {
    const team = (abbr, name) => `<div class="g-game__team"><img src="${logo(abbr)}" alt="">${esc(abbr)}<span>${esc(String(name).replace(/^(Los Angeles|LA) /, ""))}</span></div>`;
    const live = isLiveGame(gm);
    const score = live ? `<span class="g-game__score">${gm.awayScore} – ${gm.homeScore}</span>` : "";
    const tag = gameTag(gm);

    return `<a class="g-game" href="${groupHash(`game/${encodeURIComponent(gm.id)}`)}" aria-label="${esc(gm.awayName)} at ${esc(gm.homeName)}, ${esc(formatGameTime(gm))}. ${esc(tag.text)}. Open player predictions.">
      <div class="g-game__teams">
        ${team(gm.away, gm.awayName)}
        ${team(gm.home, gm.homeName)}
      </div>
      <div class="g-game__side">
        <span class="g-game__time">${esc(formatGameTime(gm))}</span>
        ${score}
        <span class="g-tag ${tag.cls}">${esc(tag.text)}</span>
      </div>
    </a>`;
  }

  function gamesGridHTML() {
    const displayGames = getDisplayGames();

    if (displayGames.length) return `<div class="g-games">${displayGames.map(gameCardHTML).join("")}</div>`;
    if (gamesLoading && !gamesLoaded) return `<div class="g-empty">Loading NBA schedule...</div>`;
    if (gamesError && !gamesLoaded) return `<div class="g-empty">Unable to load the NBA schedule. We'll try again shortly.</div>`;
    return `<div class="g-empty">No upcoming games are currently available.</div>`;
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
          <div class="g-status__row"><span class="g-pill g-pill--idle"><i></i>Draft complete</span><span class="g-eyebrow">${esc(g.slate)} · picks locked</span></div>
          <h2 class="g-status__big">Draft complete</h2>
          <p class="g-muted" style="margin-top:var(--s-3)">All ${total} picks are in. Results settle after tonight's games.</p>
          <div class="g-progress">${progress}</div>
          <div class="g-status__foot"><span class="g-muted g-small">Next draft · ${esc(g.nextDraft.when)}</span>
            <span class="btn-row" style="margin:0"><button class="btn btn--ghost" type="button" data-action="tab" data-tab="draft">View draft board</button><button class="btn btn--accent" type="button" data-action="restart">Restart demo draft</button></span></div>
        </section>`;
    } else {
      const who = memberIdForPick(n);
      const next = upcomingMembers(3).map(memberName);
      const waiting = state.clock.waiting;
      status = `
        <section class="g-status ${clockStateClass()}" data-clock-root>
          <div class="g-status__row"><span class="g-pill${waiting ? " g-pill--idle" : ""}"><i></i>${waiting ? "Waiting for lines" : "Draft active"}</span><span class="g-eyebrow">${esc(g.slate)} · Snake draft · ${CONFIG.rounds} rounds</span></div>
          <div class="g-status__row g-status__row--end">
            <div>
              <h2 class="g-status__big">Round ${roundOf(n)} · Pick ${n} of ${total}</h2>
              <div class="g-status__who">${avatar(who, "g-av--lg")}<div><span class="g-otc"><i></i>${turnLabel()}</span><b>${esc(memberName(who))}</b></div></div>
            </div>
            ${ringHTML(92)}
          </div>
          <div class="g-progress">${progress}</div>
          ${waiting ? `<p class="g-muted g-small" style="margin-top:var(--s-4)">${waitingText()}</p>` : ""}
          <div class="g-status__foot">
            <span class="g-muted g-small">${state.picks.length} of ${total} picks made${next.length ? ` · Up next: <b style="color:var(--text)">${esc(next[0])}</b>${next.slice(1).map((x) => ", " + esc(x)).join("")}` : ""}</span>
            <button class="btn btn--accent" type="button" data-action="tab" data-tab="draft">Draft board${icon("chevron")}</button>
          </div>
        </section>`;
    }

    const displayGames = getDisplayGames();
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
            <p class="g-muted g-small g-games__hint">Pick a game to see each team's eight eligible players and their DraftKings lines.</p>
            ${gamesGridHTML()}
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
    const paused = state.clock.pausedLeft !== null && !state.confirming && !state.clock.waiting;
    const note = state.clock.waiting
      ? `<span class="g-expired">${icon("clock")}Waiting for DraftKings lines</span>`
      : state.clock.expired ? `<span class="g-expired">${icon("clock")}Time expired · auto-pick coming</span>` : "";
    return `
      <section class="g-clock ${clockStateClass()}" data-clock-root aria-live="polite">
        <div class="g-clock__meta"><span class="g-eyebrow">Snake draft · ${esc(g.slate)}</span><div class="g-rp">Round ${roundOf(n)} · Pick ${n} of ${total}</div><p>${next.length ? `Up next: ${next.map(esc).join(" → ")}` : "Final pick of the draft"}</p></div>
        <div class="g-clock__who"><span class="g-otc"><i></i>${turnLabel()}</span>
          <div class="g-clock__name">${avatar(who, "g-av--xl")}<b>${esc(memberName(who))}</b></div>
          ${note}</div>
        <div class="g-clock__right">${ringHTML(104)}
          <div class="g-clock__ctl">
            <button class="g-mini" type="button" data-action="pause" data-key="pause" ${state.clock.expired || state.clock.waiting || state.confirming ? "disabled" : ""}>${icon(paused ? "play" : "pause")}${paused ? "Resume" : "Pause"}</button>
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
          const res = pk.result ? ` <span class="g-res g-res--${pk.result}">${pk.result === "win" ? "✓" : "✗"}</span>` : "";
          const lastName = String(pk.player_name).split(" ").slice(1).join(" ") || pk.player_name;
          rows += `<div class="g-cell${n === freshPick ? " is-fresh" : ""}">${tag}<span class="pl">${esc(lastName)}${res}</span><span class="pk">${sideName(pk.side)} ${esc(pk.line)} ${marketInfo(pk.market).short}${pk.auto ? " · auto" : ""}</span></div>`;
        } else if (n === currentPickNo()) {
          rows += `<div class="g-cell is-now">${tag}<span class="pl">${state.clock.waiting ? "UP FIRST" : state.clock.expired ? "TIME EXPIRED" : "ON THE CLOCK"}</span><span class="pk">${esc(memberName(id))}</span></div>`;
        } else {
          rows += `<div class="g-cell is-next">${tag}<span class="pl">Upcoming</span></div>`;
        }
      });
      rows += "</div>";
    }
    return `<div class="g-boardwrap"><div class="g-board" style="--cols:${len}" role="table" aria-label="Snake draft board">${head}${rows}</div></div>`;
  }

  function slipHTML(context) {
    if (isComplete()) return "";
    const who = memberName(memberIdForPick(currentPickNo()));

    if (state.confirming) {
      const c = state.confirming;
      return `<div class="g-slip g-slip--done" role="status"><span class="g-slip__check">${icon("check")}</span>
        <div class="g-slip__txt"><b>Pick confirmed</b><p>${esc(memberName(c.memberId))} takes ${esc(pickLabel(c))} at ${fmtOdds(c.odds)}</p></div></div>`;
    }

    if (state.selection) {
      const sel = state.selection;
      const game = findGame(sel.espn_game_id);
      const elsewhere = context !== "game" || state.gameId !== sel.espn_game_id;
      const where = elsewhere && game
        ? ` · <a class="g-linkbtn" href="${groupHash(`game/${encodeURIComponent(game.id)}`)}">${esc(game.away)} @ ${esc(game.home)}</a>`
        : "";
      return `<div class="g-slip" role="region" aria-label="Pick slip">${headshot(sel, true)}
        <div class="g-slip__txt"><b>${esc(sel.player_name)} · <em>${sel.side.toUpperCase()} ${esc(sel.line)} ${marketInfo(sel.market).label}</em> · ${fmtOdds(sel.odds)}</b><p>${esc(sel.team_abbr || "")}${where} · Pick ${currentPickNo()} for ${esc(who)} · ${CONFIG.stake} Credits to win ${payout(sel.odds)}</p></div>
        <div class="g-slip__btns"><button class="btn btn--ghost" type="button" data-action="cancel" data-key="cancel">Cancel</button><button class="btn btn--accent" type="button" data-action="confirm" data-key="confirm" ${canPick() ? "" : "disabled"}>${icon("check")}Confirm pick</button></div></div>`;
    }

    if (state.clock.waiting) return `<div class="g-slip g-slip--hint">${waitingText()}</div>`;
    if (state.clock.expired) return `<div class="g-slip g-slip--hint">${esc(who)}'s time ran out. The best available prediction is being auto-drafted.</div>`;
    if (context === "game") return `<div class="g-slip g-slip--hint">Choose a stat, then select Over or Under to make ${esc(who)}'s pick.</div>`;
    return `<div class="g-slip g-slip--hint">Choose a game below, then select Over or Under to make ${esc(who)}'s pick.</div>`;
  }

  function draftHTML() {
    const cur = currentPickNo();

    const order = state.order.map((id, i) => {
      const made = state.picks.filter((p) => p.memberId === id).length;
      const nxt = nextPickFor(id);
      const isNow = !isComplete() && memberIdForPick(cur) === id;

      let note;
      if (isNow) note = state.clock.waiting ? "Up first" : state.clock.expired ? "Time expired" : "On the clock";
      else if (nxt === null) note = `Done · ${made} of ${CONFIG.rounds}`;
      else if (nxt === cur + 1) note = `Next · pick ${nxt}`;
      else note = `Pick ${nxt}`;

      const you = id === CONFIG.youId ? ` <span class="you">· You</span>` : "";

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
          const res = pk.result
            ? `<span class="g-res g-res--${pk.result}">${pk.result === "win" ? "Won" : "Lost"}</span>`
            : "";

          return `<li>
            <span class="no">#${pk.n}</span>
            <span>
              ${esc(pk.player_name)}
              <span class="g-muted">${sideName(pk.side)} ${esc(pk.line)} ${marketInfo(pk.market).short}</span>
              <br>
              <span class="who">
                ${esc(memberName(pk.memberId))} · ${esc(pk.team_abbr || "")}
                ${pk.auto ? '<span class="g-auto">AUTO</span>' : ""}
              </span>
            </span>
            <span class="odds">${fmtOdds(pk.odds)}${res}</span>
          </li>`;
        }).join("")
      : `<li class="g-faint">No picks yet.</li>`;

    return `
      ${draftClockHTML()}
      ${boardHTML()}

      <div class="g-draft">
        <div>
          <div class="g-sectionhead">
            <div>
              <h2 class="block__title">Make a pick</h2>
              <p class="g-muted g-small">DraftKings lines · Each pick risks ${CONFIG.stake} Credits</p>
            </div>
          </div>
          ${slipHTML("draft")}
          ${gamesGridHTML()}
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

  /* ---------- Game: player predictions ---------- */
  function draftBarHTML() {
    if (isComplete()) {
      return `<div class="g-dbar is-done"><span class="g-otc"><i></i>Draft complete</span><span class="g-muted g-small">All ${totalPicks()} picks are locked.</span><button class="g-linkbtn" type="button" data-action="tab" data-tab="draft">Draft board</button></div>`;
    }
    const n = currentPickNo();
    const who = memberIdForPick(n);
    return `<div class="g-dbar ${clockStateClass()}" data-clock-root>
      ${avatar(who)}
      <span class="g-dbar__who"><span class="g-otc"><i></i>${turnLabel()}</span><b>${esc(memberName(who))}</b></span>
      <span class="g-dbar__meta g-muted g-small">Round ${roundOf(n)} · Pick ${n} of ${totalPicks()}</span>
      <button class="g-linkbtn" type="button" data-action="tab" data-tab="draft">Draft board</button>
      ${ringHTML(48)}
    </div>`;
  }

  function matchHeaderHTML(gm) {
    const live = isLiveGame(gm);
    const win = pickWindow(gm);
    const windowState = pickWindowState(gm);
    const windowText = windowState === "open"
      ? `Picks close ${formatMoment(win.closes)}`
      : windowState === "upcoming" ? `Picks open ${formatMoment(win.opens)}` : "Picks closed";
    const team = (abbr, name, score, home) => `<div class="g-match__team${home ? " g-match__team--home" : ""}">
        <img src="${logo(abbr)}" alt="">
        <span><b>${esc(abbr)}</b><small>${esc(name)}</small></span>
        ${live ? `<strong class="g-match__score">${score}</strong>` : ""}
      </div>`;

    return `<section class="g-match" aria-label="${esc(gm.awayName)} at ${esc(gm.homeName)}">
      <div class="g-match__teams">
        ${team(gm.away, gm.awayName, gm.awayScore, false)}
        <span class="g-match__at" aria-hidden="true">@</span>
        ${team(gm.home, gm.homeName, gm.homeScore, true)}
      </div>
      <div class="g-match__meta">
        <span class="g-game__time">${esc(formatGameTime(gm))}</span>
        <span class="g-tag${live ? " g-tag--live" : ""}">${gameStatusLabel(gm)}</span>
        <span class="g-muted g-small">${esc(windowText)}</span>
      </div>
    </section>`;
  }

  function teamSwitchHTML(teams, selected, gameId) {
    const buttons = teams.map((t) => {
      const count = gamePlayers(gameId).filter((p) => p.team_abbr === t.abbr).length;
      return `<button class="g-teambtn" type="button" data-action="team" data-team="${esc(t.abbr)}" data-key="team-${esc(t.abbr)}" aria-pressed="${t.abbr === selected}">
        <img src="${logo(t.abbr)}" alt="">
        <span class="g-teambtn__name">${esc(t.name)}</span>
        <small>${count ? `${count} players` : esc(t.abbr)}</small>
      </button>`;
    }).join("");
    return `<div class="g-teamswitch" role="group" aria-label="Choose a team">${buttons}</div>`;
  }

  function playerCardHTML(gameId, player) {
    const key = playerKey(player);
    const market = selectedMarket(player);
    const info = marketInfo(market);
    const pair = marketOutcomes(player, market);
    const anyLines = hasLines(player);
    const pk = takenBy(key, market);
    const sel = state.selection;
    const selSide = sel && String(sel.player_id) === key && sel.market === market ? sideKey(sel.side) : null;
    const pickable = canPick() && isGamePickable(gameId);
    const sub = [player.team_abbr, player.position, player.role ? cap(String(player.role)) : ""].filter(Boolean).map(esc).join(" · ");
    const linesDiffer = pair && pair.over && pair.under && pair.over.line !== pair.under.line;

    const stats = MARKETS.map((m) => {
      const available = Boolean(marketOutcomes(player, m.key));
      return `<button class="g-stat${available ? "" : " is-na"}" type="button" data-action="stat" data-player="${esc(key)}" data-market="${m.key}" data-key="stat-${esc(key)}-${m.key}" aria-pressed="${m.key === market}" aria-label="${m.label}${available ? "" : ", no line available"}" title="${m.label}${available ? "" : " · no line"}">${m.short}</button>`;
    }).join("");

    const line = pair
      ? `<span>${info.label}</span><b>${esc((pair.over || pair.under).line)}</b>`
      : `<span>${info.label}</span><em>${anyLines ? "No line" : "No lines yet"}</em>`;

    let action;
    if (pk) {
      action = `<div class="g-drafted">${avatar(pk.memberId, "g-av--sm")}<span><b>${esc(memberName(pk.memberId))}</b> drafted</span><em>${pk.side.toUpperCase()} ${esc(pk.line)} · ${fmtOdds(pk.odds)}</em></div>`;
    } else {
      const side = (s) => {
        const o = pair && pair[s];
        const label = s === "over" ? "Over" : "Under";
        const disabled = !pickable || !o || !isNum(o.odds);
        const aria = o ? `${label} ${o.line} ${info.label}, odds ${fmtOdds(o.odds)}` : `${label}, no ${info.label.toLowerCase()} line`;
        return `<button class="g-side g-side--${s}" type="button" data-action="side" data-player="${esc(key)}" data-side="${s}" data-key="side-${esc(key)}-${s}" aria-pressed="${selSide === s}" aria-label="${esc(aria)}" ${disabled ? "disabled" : ""}><span><i aria-hidden="true">${s === "over" ? "▲" : "▼"}</i>${label.toUpperCase()}${linesDiffer && o ? ` ${esc(o.line)}` : ""}</span><b>${o ? fmtOdds(o.odds) : "—"}</b></button>`;
      };
      action = `<div class="g-sides" role="group" aria-label="Over or Under">${side("over")}${side("under")}</div>`;
    }

    const note = !anyLines
      ? "No DraftKings lines are available for this player right now."
      : !pair ? `No DraftKings ${info.label.toLowerCase()} line right now.` : "";

    return `<article class="g-pcard${selSide ? " is-selected" : ""}${pk ? " is-taken" : ""}${anyLines ? "" : " is-off"}" data-player-id="${esc(key)}">
      <div class="g-pcard__head">
        ${headshot(player)}
        <div class="g-pcard__who">
          <span class="g-pcard__name">${esc(player.player_name || "Unknown player")}</span>
          <span class="g-pcard__sub">${sub}</span>
        </div>
        <div class="g-pcard__line">${line}</div>
      </div>
      <div class="g-stats" role="group" aria-label="Stat for ${esc(player.player_name || "player")}">${stats}</div>
      ${action}
      ${note ? `<p class="g-pcard__note">${esc(note)}</p>` : ""}
    </article>`;
  }

  function playersHTML(gm, abbr, teamName) {
    const game = propsGame(gm.id);

    if (!game) {
      if (!playerPropsLoaded) {
        return playerPropsError
          ? `<div class="g-empty">Unable to load player lines right now. We'll try again shortly.</div>`
          : `<div class="g-empty">Loading DraftKings lines...</div>`;
      }

      const windowState = pickWindowState(gm);
      if (windowState === "upcoming") {
        return `<div class="g-empty">Player lines for this game open ${esc(formatMoment(pickWindow(gm).opens))}, ${CONFIG.pickWindowOpensMinutes / 60} hours before tipoff. Each team's eight eligible players appear then.</div>`;
      }
      if (windowState === "closed") {
        return `<div class="g-empty">Picks for this game are closed.</div>`;
      }
      return `<div class="g-empty">DraftKings lines for this game aren't posted yet. Bluff checks for new lines every ${PLAYER_PROPS_REFRESH_SECONDS / 60} minutes.</div>`;
    }

    const players = game.players.filter((p) => p.team_abbr === abbr);

    if (!players.length) {
      return `<div class="g-empty">No eligible ${esc(teamName)} players right now.</div>`;
    }

    const withLines = players.filter(hasLines).length;
    const closed = !isGamePickable(gm.id);

    return `
      <p class="g-muted g-small g-pgrid__meta">${players.length} eligible players · ${withLines} with DraftKings lines${closed ? " · Picks closed" : ""}</p>
      <div class="g-pgrid">${players.map((p) => playerCardHTML(gm.id, p)).join("")}</div>`;
  }

  function gameHTML() {
    const back = `<a class="g-back g-back--game" href="${groupHash("overview")}">${icon("chevron")}All games</a>`;
    const gm = findGame(state.gameId);

    if (!gm) {
      if (!gamesLoaded) return `${back}<div class="g-empty">Loading game...</div>`;
      return `${back}<div class="g-empty">This game isn't on the current schedule.</div>`;
    }

    const teams = [
      { abbr: gm.away, name: gm.awayName },
      { abbr: gm.home, name: gm.homeName }
    ];
    const chosen = state.teamByGame[gm.id];
    const selected = teams.some((t) => t.abbr === chosen) ? chosen : teams[0].abbr;
    const selectedTeam = teams.find((t) => t.abbr === selected);

    return `
      ${back}
      ${matchHeaderHTML(gm)}
      ${draftBarHTML()}
      ${slipHTML("game")}
      ${teamSwitchHTML(teams, selected, gm.id)}
      ${playersHTML(gm, selected, selectedTeam.name)}`;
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
      <p class="g-note">Demo: “Simulate” settles drafted picks at random, weighted by the DraftKings implied probability of each pick. Wins pay at the drafted odds.</p>`;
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
    const body = state.view === "game" ? gameHTML() : panels[state.tab]();
    const labelledBy = state.view === "game" ? "g-tab-overview" : `g-tab-${state.tab}`;
    root.innerHTML = `${headerHTML()}<div id="g-panel" role="tabpanel" aria-labelledby="${labelledBy}">${body}</div>`;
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
      el.classList.remove("is-low", "is-expired", "is-paused", "is-waiting");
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
    state.view = "tab";
    state.gameId = null;
    state.tab = tab;
    state.menuOpen = false;
    history.replaceState(null, "", groupHash(tab));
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
    else if (a === "team") selectTeam(el.dataset.team);
    else if (a === "stat") selectStat(el.dataset.player, el.dataset.market);
    else if (a === "side") selectSide(state.gameId, el.dataset.player, el.dataset.side);
    else if (a === "cancel") { state.selection = null; render(); }
    else if (a === "confirm") confirmSelection();
    else if (a === "pause") togglePause();
    else if (a === "restart") restartDraft();
    else if (a === "simulate") simulateResults();
    else if (a === "copy-code") { state.menuOpen = false; render(); copyInviteCode(); }
    else if (a === "invite") { state.menuOpen = false; render(); toast(`Invites are coming soon. Share code ${group().inviteCode} for now.`); }
    else if (a === "leave") { state.menuOpen = false; render(); toast("Leaving a group is disabled in this prototype."); }
    else if (a === "soon") { state.menuOpen = false; render(); toast(el.dataset.msg); }
  });

  document.addEventListener("keydown", (e) => {
    if (!mounted || !state) return;
    if (e.key === "Escape" && state.menuOpen) { state.menuOpen = false; render(); }
    if ((e.key === "ArrowRight" || e.key === "ArrowLeft") && e.target.classList && e.target.classList.contains("g-tab")) {
      const current = state.view === "game" ? "overview" : state.tab;
      const i = TABS.indexOf(current) + (e.key === "ArrowRight" ? 1 : -1);
      setTab(TABS[(i + TABS.length) % TABS.length]);
      app().querySelector(`#g-tab-${state.tab}`).focus();
    }
  });

  // Draft clock: one interval for the whole page.
  setInterval(() => {
    if (!state) return;
    if (!isComplete() && !state.clock.expired && !state.clock.waiting && !state.confirming && state.clock.pausedLeft === null && secondsLeft() <= 0) {
      onExpire();
      return;
    }
    updateClocks();
  }, 250);

  // Refresh from the backend cache, not directly from ESPN.
  setInterval(() => {
    if (mounted && (!gamesLastUpdated || Date.now() - gamesLastUpdated >= CONFIG.gamesRefreshSeconds * 1000)) {
      fetchGames();
    }
  }, CONFIG.gamesRefreshSeconds * 1000);

  // Refresh player props from the Bluff backend cache.
  setInterval(() => {
    if (mounted) fetchPlayerProps();
  }, PLAYER_PROPS_REFRESH_SECONDS * 1000);

  /* =======================================================
     8. ROUTING (#groups/<id>[/<tab>] and #groups/<id>/game/<gameId>)
     ======================================================= */
  function parseHash() {
    const parts = (location.hash || "").slice(1).split("/");
    if (parts[0] !== "groups" || !parts[1]) return null;

    const groupId = decodeURIComponent(parts[1]);

    if (parts[2] === "game" && parts[3]) {
      return { groupId, view: "game", tab: "overview", gameId: decodeURIComponent(parts[3]) };
    }

    return { groupId, view: "tab", tab: TABS.includes(parts[2]) ? parts[2] : "overview", gameId: null };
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

    state.view = route.view;
    state.tab = route.tab;
    state.gameId = route.gameId;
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

    // Load player props; the cached response is reused until it is stale.
    fetchPlayerProps();
  }

  window.addEventListener("hashchange", onRoute);
  onRoute();
})();