/* =========================================================
   Bluff — Groups
   #groups                               your groups, create and join
   #groups/<groupId>[/<tab>]             tabs: overview · draft · leaderboard · members
   #groups/<groupId>/game/<gameId>       player and moneyline lines for one game

   Everything that matters is decided by the Bluff server: members, the
   leader, the random draft order, whose turn it is, the 60-second clock,
   which outcomes are taken, wagers, balances and results. This file shows
   that state and sends the player's choices; it never decides them.

   Live data: /api/games (schedule), /api/player-props (betting lines),
   /api/groups/... (group state), and a WebSocket that says "reload".
   ========================================================= */
(function () {
  "use strict";

  /* =======================================================
     1. CONFIGURATION & DATA
     ======================================================= */
  const CONFIG = {
    gamesRefreshSeconds: 30,
    pickWindowOpensMinutes: 240,
    pickWindowClosesMinutes: 3,
    urgentSeconds: 15,
    defaultWager: 100,
    pollWithSocketMs: 20000,
    pollWithoutSocketMs: 4000
  };

  const PLAYER_PROPS_REFRESH_SECONDS = 900;

  // Match the API locations used by the main Bluff frontend.
  const API_BASE =
    window.location.hostname === "localhost" ||
    window.location.hostname === "127.0.0.1" ||
    window.location.hostname === ""
      ? "http://127.0.0.1:8000"
      : "https://bluff-api.onrender.com";

  const TEAM_NAMES = {
    ATL: "Atlanta Hawks", BOS: "Boston Celtics", BKN: "Brooklyn Nets", CHA: "Charlotte Hornets",
    CHI: "Chicago Bulls", CLE: "Cleveland Cavaliers", DAL: "Dallas Mavericks", DEN: "Denver Nuggets",
    DET: "Detroit Pistons", GSW: "Golden State Warriors", HOU: "Houston Rockets", IND: "Indiana Pacers",
    LAC: "LA Clippers", LAL: "Los Angeles Lakers", MEM: "Memphis Grizzlies", MIA: "Miami Heat",
    MIL: "Milwaukee Bucks", MIN: "Minnesota Timberwolves", NOP: "New Orleans Pelicans", NYK: "New York Knicks",
    OKC: "Oklahoma City Thunder", ORL: "Orlando Magic", PHI: "Philadelphia 76ers", PHX: "Phoenix Suns",
    POR: "Portland Trail Blazers", SAC: "Sacramento Kings", SAS: "San Antonio Spurs", TOR: "Toronto Raptors",
    UTA: "Utah Jazz", WAS: "Washington Wizards"
  };

  // Backend market keys, in display order. The server's list (state.data.markets)
  // decides which are draftable; markets with no lines in a game are hidden.
  const MARKETS = [
    { key: "player_points", label: "Points", short: "PTS" },
    { key: "player_rebounds", label: "Rebounds", short: "REB" },
    { key: "player_assists", label: "Assists", short: "AST" },
    { key: "player_steals", label: "Steals", short: "STL" },
    { key: "player_blocks", label: "Blocks", short: "BLK" }
  ];
  const MARKET_BY_KEY = Object.fromEntries(MARKETS.map((m) => [m.key, m]));

  const TABS = ["overview", "draft", "leaderboard", "members"];

  // Full backend schedule. The display list is filtered; this is not.
  let allGames = [];
  let gamesLoaded = false;
  let gamesLoading = false;
  let gamesError = null;
  let gamesLastUpdated = null;

  // Live player props: /api/player-props, indexed by ESPN game ID.
  let propsByGameId = new Map();
  let playerPropsLoaded = false;
  let playerPropsRequest = null;
  let playerPropsError = null;
  let playerPropsLastUpdated = 0;

  /* =======================================================
     2. STATE
     ======================================================= */
  let state = null;        // the open group
  let mounted = false;     // a #groups/<id> route is showing
  let listState = { items: [], loaded: false, loading: false, error: "", form: null, busy: false };
  let freshPick = 0;

  function createState(groupId) {
    state = {
      groupId,
      data: null,
      error: "",
      notFound: false,
      view: "tab",
      tab: "overview",
      gameId: null,
      selection: null,
      wager: null,
      busy: false,
      menuOpen: false,
      teamByGame: {},
      statByPlayer: {},
      setup: { rounds: 2 },
      chosenGame: null,       // game card the leader selected in the Draft tab
      windows: {},            // last pick-window state seen per game (to unlock lines live)
      openedAt: {},           // when this page saw each game's window open
      offset: 0,
      lastLoad: 0,
      loading: null,
      reloadForPick: 0,
      lastTurnKey: ""
    };
    return state;
  }

  /* =======================================================
     3. HELPERS
     ======================================================= */
  const app = () => document.getElementById("groupApp");
  const auth = () => window.BluffAuth;
  const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);
  const isNum = (n) => typeof n === "number" && Number.isFinite(n);
  const fmtOdds = (n) => (isNum(n) ? (n > 0 ? `+${n}` : `${n}`) : "—");
  const fmtCredits = (n) => Number(n || 0).toLocaleString();
  const sideKey = (side) => String(side || "").toLowerCase();
  const sideName = (side) => cap(sideKey(side));
  const marketInfo = (key) => MARKET_BY_KEY[key] || { key, label: key, short: key };
  const playerKey = (player) => String(player.player_id);
  const groupHash = (path) => `#groups/${encodeURIComponent(state.groupId)}/${path}`;
  const serverNow = () => Date.now() + (state ? state.offset : 0);
  const ordinal = (n) => {
    const s = ["th", "st", "nd", "rd"];
    const v = n % 100;
    return n + (s[(v - 20) % 10] || s[v] || s[0]);
  };
  const logo = (abbr) => `assets/logos/${(window.BluffTeamLogos || {})[abbr] || ""}`;

  function esc(s) {
    return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  function fmtNet(n) {
    return `<span class="${n >= 0 ? "gain" : "loss"}">${n >= 0 ? "+" : "−"}${Math.abs(n).toLocaleString()}</span>`;
  }

  // Same integer math as the server: profit rounds down to a whole credit.
  function profitFor(wager, odds) {
    if (!isNum(wager) || !isNum(odds) || wager <= 0) return 0;
    return odds > 0 ? Math.floor((wager * odds) / 100) : Math.floor((wager * 100) / Math.abs(odds));
  }

  function hueFor(id) {
    let h = 0;
    for (const ch of String(id)) h = (h * 31 + ch.charCodeAt(0)) % 360;
    return h;
  }

  function icon(name, cls = "") {
    return `<svg class="icon ${cls}" aria-hidden="true"><use href="#i-${name}"/></svg>`;
  }

  function avatarFor(id, name, size = "") {
    const m = member(id);
    const base = (window.BluffAuth && window.BluffAuth.API_BASE) || "";
    const pic = m && m.avatar ? `<img src="${esc(base + m.avatar)}" alt="" loading="lazy" onerror="this.remove()">` : "";
    return `<span class="g-av ${size}${pic ? " has-photo" : ""}" style="--h:${hueFor(id)}" title="${esc(name)}" aria-hidden="true">${esc(String(name || "?").charAt(0).toUpperCase())}${pic}</span>`;
  }

  function member(id) {
    return state && state.data ? state.data.members.find((m) => m.user_id === id) || null : null;
  }

  function nameOf(id) {
    const m = member(id);
    if (m) return m.username;
    const d = draft();
    const o = d && d.order.find((x) => x.user_id === id);
    return o ? o.username : "Former member";
  }

  function avatar(id, size = "") {
    return avatarFor(id, nameOf(id), size);
  }

  // The server decides who gets a medal (gold 1st; silver 2nd with 3+ members;
  // bronze 3rd with 4+). This only draws it.
  function rankBadge(m, large = false) {
    if (m && m.medal) return medal(m.place, large, m.medal);
    return `<span class="g-place${large ? " g-place--lg" : ""}" aria-label="${ordinal(m.place)} place">${m.place}</span>`;
  }

  function medal(place, large = false, toneOverride = null) {
    const tone = toneOverride || ["gold", "silver", "bronze"][place - 1];
    return `<svg class="g-medal g-medal--${tone}${large ? " g-medal--lg" : ""}" viewBox="0 0 32 40" role="img" aria-label="${cap(tone)} medal, ${ordinal(place)} place">
      <path class="rib" d="M5 0h8l6 15h-8z"/><path class="rib" d="M27 0h-8l-6 15h8z"/>
      <circle class="disc" cx="16" cy="27" r="12"/><circle class="ring" cx="16" cy="27" r="8.6"/>
      <path class="shine" d="M8.6 22.5a8.6 8.6 0 0 1 6-4.4l-.4 1.6a7 7 0 0 0-4.3 3.4z"/>
      <text x="16" y="31.2" text-anchor="middle">${place}</text></svg>`;
  }

  function headshot(player, small = false) {
    const url = player.espn_athlete_id
      ? (window.BluffNBA ? window.BluffNBA.headshot(player.espn_athlete_id) : `https://a.espncdn.com/i/headshots/nba/players/full/${encodeURIComponent(player.espn_athlete_id)}.png`)
      : null;
    const team = player.team_abbr || "";
    const img = url ? `<img src="${esc(url)}" alt="" loading="lazy" onerror="this.parentNode.classList.add('is-empty');this.remove()">` : "";
    const teamLogo = !small && (window.BluffTeamLogos || {})[team] ? `<img class="g-shot__team" src="${logo(team)}" alt="">` : "";
    return `<div class="g-shotwrap">
      <div class="g-shot${small ? " g-shot--sm" : ""}${url ? "" : " is-empty"}"><svg viewBox="0 0 40 40" aria-hidden="true"><circle cx="20" cy="15" r="8"/><path d="M4 40c1.5-9 8-13.5 16-13.5S34.5 31 36 40z"/></svg>${img}</div>
      ${teamLogo}
    </div>`;
  }

  function timeAgo(iso) {
    const mins = Math.floor((serverNow() - Date.parse(iso)) / 60000);
    if (!Number.isFinite(mins) || mins < 1) return "Just now";
    if (mins < 60) return `${mins}m`;
    if (mins < 1440) return `${Math.floor(mins / 60)}h`;
    return new Date(iso).toLocaleDateString([], { month: "short", day: "numeric" });
  }

  function fmtDate(iso) {
    const d = new Date(iso);
    return Number.isNaN(d.getTime()) ? "" : d.toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" });
  }

  function fmtMonth(iso) {
    const d = new Date(iso);
    return Number.isNaN(d.getTime()) ? "" : d.toLocaleDateString([], { month: "long", year: "numeric" });
  }

  /* =======================================================
     4. LIVE GAME DATA
     ======================================================= */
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
      const response = await fetch(`${API_BASE}/api/games`, { method: "GET", cache: "no-store" });
      if (!response.ok) throw new Error(`Games request failed (${response.status})`);
      const data = await response.json();
      const rawGames = Array.isArray(data) ? data : data.games;
      if (!Array.isArray(rawGames)) throw new Error("Unexpected /api/games response format");
      allGames = rawGames.map(normalizeGame);
      gamesLoaded = true;
      gamesLastUpdated = Date.now();
      if (mounted) render();
    } catch (error) {
      console.error("Bluff: could not load NBA games:", error);
      gamesError = error.message || "Unable to load games";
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
    const now = serverNow();
    if (now < win.opens) return "upcoming";
    if (now > win.closes) return "closed";
    return "open";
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
    const time = start.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    if (isLiveGame(game)) return `LIVE · ${game.clock || "In progress"}`;
    if (!isOverGame(game) && window.BluffTime && window.BluffTime.startingSoon(start.getTime(), game.status, game.postponed)) return window.BluffTime.LABEL;
    if (sameDay(start, today)) return `Today · ${time}`;
    if (sameDay(start, tomorrow)) return `Tomorrow · ${time}`;
    const date = start.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" });
    return `${date} · ${time}`;
  }

  function formatScheduleDate(game) {
    if (!game) return "No upcoming games";
    return new Date(game.scheduledStart).toLocaleDateString([], { weekday: "long", month: "long", day: "numeric" });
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
     4B. LIVE PLAYER PROPS AND MONEYLINES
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
    const fresh = playerPropsLoaded && Date.now() - playerPropsLastUpdated < PLAYER_PROPS_REFRESH_SECONDS * 1000;
    if (!forceRefresh && fresh) return Promise.resolve();
    if (playerPropsRequest) return playerPropsRequest;

    playerPropsError = null;
    playerPropsRequest = (async () => {
      try {
        const response = await fetch(`${API_BASE}/api/player-props`, { method: "GET", cache: "no-store" });
        if (!response.ok) throw new Error(`Player props request failed (${response.status})`);
        const data = await response.json();
        if (!Array.isArray(data)) throw new Error("Unexpected /api/player-props response format");
        indexPlayerProps(data);
        playerPropsLoaded = true;
        playerPropsLastUpdated = Date.now();
        if (state) revalidateSelection();
      } catch (error) {
        console.error("Bluff: could not load player props:", error);
        playerPropsError = error.message || "Unable to load player props";
      } finally {
        playerPropsRequest = null;
        if (mounted) render();
      }
    })();
    return playerPropsRequest;
  }

  /* Each team's expected players before lines open (no odds, never selectable). */
  const previewByGameId = new Map();
  const PREVIEW_REFRESH_MS = 10 * 60 * 1000;

  function previewFor(gameId) {
    const key = String(gameId);
    const entry = previewByGameId.get(key);
    if (!entry || (!entry.loading && Date.now() - entry.at > PREVIEW_REFRESH_MS)) fetchPreview(key);
    return entry && entry.data ? entry.data : null;
  }

  async function fetchPreview(gameId) {
    const current = previewByGameId.get(gameId) || {};
    if (current.loading) return;
    previewByGameId.set(gameId, { ...current, loading: true, at: current.at || 0 });
    try {
      const response = await fetch(`${API_BASE}/api/games/${encodeURIComponent(gameId)}/eligible-players`, { cache: "no-store" });
      const result = response.ok ? await response.json() : null;
      previewByGameId.set(gameId, { data: result, at: Date.now(), loading: false });
    } catch (error) {
      previewByGameId.set(gameId, { data: current.data || null, at: Date.now(), loading: false });
    }
    if (mounted) render();
  }

  function propsGame(gameId) {
    return propsByGameId.get(String(gameId)) || null;
  }

  function gamePlayers(gameId) {
    const game = propsGame(gameId);
    return game && Array.isArray(game.players) ? game.players : [];
  }

  function gameMoneyline(gameId) {
    const game = propsGame(gameId);
    return game && Array.isArray(game.moneyline) ? game.moneyline.filter((m) => isNum(m.odds)) : [];
  }

  function findPlayer(gameId, key) {
    return gamePlayers(gameId).find((p) => playerKey(p) === key) || null;
  }

  // The sportsbook's Over and Under for one market, or null when the market has no line.
  function marketOutcomes(player, market) {
    const list = player && player.props && Array.isArray(player.props[market]) ? player.props[market] : [];
    const dk = list.filter((o) => o && o.sportsbook_key === "draftkings" && isNum(o.line));
    const over = dk.find((o) => sideKey(o.side) === "over") || null;
    const unders = dk.filter((o) => sideKey(o.side) === "under");
    const under = (over && unders.find((o) => o.line === over.line)) || unders[0] || null;
    return over || under ? { over, under } : null;
  }

  // Markets the server allows AND that have a line for someone in this game.
  function gameMarkets(gameId) {
    const allowed = state && state.data && Array.isArray(state.data.markets) ? state.data.markets : MARKETS.map((m) => m.key);
    const players = gamePlayers(gameId);
    return MARKETS.filter((m) => allowed.includes(m.key) && players.some((p) => marketOutcomes(p, m.key)));
  }

  function hasLines(player, gameId) {
    return gameMarkets(gameId).some((m) => marketOutcomes(player, m.key));
  }

  function gameHasAnyLine(gameId) {
    return gameMoneyline(gameId).length > 0 || gamePlayers(gameId).some((p) => hasLines(p, gameId));
  }

  function selectedMarket(player, gameId) {
    const markets = gameMarkets(gameId);
    const chosen = state.statByPlayer[playerKey(player)];
    if (chosen && markets.some((m) => m.key === chosen)) return chosen;
    const first = markets.find((m) => marketOutcomes(player, m.key));
    return (first || markets[0] || MARKETS[0]).key;
  }

  /* =======================================================
     5. GROUP STATE FROM THE SERVER
     ======================================================= */
  const data = () => (state ? state.data : null);
  const draft = () => (state && state.data ? state.data.draft : null);
  const draftActive = () => Boolean(draft() && draft().status === "active");
  const youId = () => (state && state.data ? state.data.you.id : null);
  const isOwner = () => Boolean(state && state.data && state.data.you.is_owner);
  // Drafts need at least two people; solo picks live in Predictions.
  const enoughMembers = () => Boolean(state && state.data && state.data.members.length >= (state.data.min_draft_members || 2));
  const youOptedOut = () => Boolean(schedule() && (schedule().opted_out || []).includes(youId()));

  // Who's in the scheduled draft, and the viewer's own "sit this one out" switch.
  function participationHTML() {
    const s = schedule();
    if (!s || !enoughMembers()) return "";
    const g = data();
    const out = (s.opted_out || []).map((id) => nameOf(id));
    const total = g.members.length;
    const count = s.participants != null ? s.participants : total - out.length;
    const outList = out.length ? ` · Sitting out: ${out.map(esc).join(", ")}` : "";
    const mine = youOptedOut()
      ? `<p class="g-part__me is-out">${icon("door")}<span>You're sitting this draft out. You're still in the group and in future drafts.</span>
           <button class="g-mini" type="button" data-action="participate" data-in="1" data-key="opt-in" ${state.busy ? "disabled" : ""}>Join this draft</button></p>`
      : `<p class="g-part__me"><span>You're in this draft.</span>
           <button class="g-linkbtn" type="button" data-action="participate" data-in="0" data-key="opt-out" ${state.busy ? "disabled" : ""}>Sit this draft out</button></p>`;
    return `<div class="g-part">
      <p class="g-part__count"><b>${count} of ${total}</b> member${total === 1 ? "" : "s"} drafting${outList}</p>
      ${mine}
      ${count < (g.min_draft_members || 2) ? `<p class="g-part__warn">At least ${g.min_draft_members || 2} members need to be in to begin.</p>` : ""}
    </div>`;
  }

  // Leader control on a game's own screen: add it to, or remove it from, the next draft.
  function draftSelectHTML(gm) {
    if (draftActive()) return "";
    const scheduled = isScheduled(gm.id);
    const open = pickWindowState(gm) !== "closed";
    if (!isOwner()) {
      return scheduled ? `<div class="g-draftsel"><span class="g-game__done">${icon("check")}Selected for the next draft</span></div>` : "";
    }
    if (scheduled) {
      return `<div class="g-draftsel is-on"><span class="g-game__done">${icon("check")}Selected for the next draft</span>
        <button class="btn btn--ghost" type="button" data-action="remove-draft-game" data-key="draftsel">${icon("trash")}Remove from Draft</button></div>`;
    }
    if (!open) return "";
    if (!enoughMembers()) return `<div class="g-draftsel"><span class="g-muted g-small">Invite at least one friend to add games to a draft.</span></div>`;
    const other = schedule();
    return `<div class="g-draftsel">
      ${other ? `<span class="g-muted g-small">Replaces ${esc(other.away_abbr)} @ ${esc(other.home_abbr)} as the next draft's game.</span>` : `<span class="g-muted g-small">Not selected for a draft.</span>`}
      <button class="btn btn--accent" type="button" data-action="add-draft-game" data-game="${esc(gm.id)}" data-key="draftsel" ${state.busy ? "disabled" : ""}>${icon("cal")}Add to Draft</button></div>`;
  }

  const needFriendsHTML = () => `<div class="g-needfriends">
      <p class="g-muted g-sched__lead">${isOwner() ? "Invite at least one friend to schedule a draft." : "A draft needs at least two members."} Want to bet on your own? Use <a class="g-linkbtn" href="#predictions">Predictions</a>.</p>
      ${isOwner() ? `<div class="btn-row"><button class="btn btn--accent" type="button" data-action="tab" data-tab="members">${icon("userplus")}Invite friends</button></div>` : ""}
    </div>`;
  const isDraftGame = (gameId) => draftActive() && String(draft().game.espn_game_id) === String(gameId);
  const limits = () => (state && state.data ? state.data.limits : { min_bet: 50, max_bet: 10000, pick_seconds: 60, max_rounds: 5 });
  const schedule = () => (state && state.data ? state.data.schedule : null);
  const isScheduled = (gameId) => Boolean(schedule() && String(schedule().espn_game_id) === String(gameId));
  const nickname = (name, fallback) => {
    const n = String(name || "").trim();
    if (n.endsWith("Trail Blazers")) return "Trail Blazers";
    return n ? n.split(" ").pop() : fallback;
  };

  // Window for the scheduled game, from the server's times and the synced clock.
  function scheduleWindow(s) {
    const now = serverNow();
    if (now < Date.parse(s.picks_open)) return "upcoming";
    if (now <= Date.parse(s.picks_close)) return "open";
    return "closed";
  }

  function secondsLeft() {
    const d = draft();
    if (!d || d.status !== "active" || !d.deadline) return 0;
    return Math.max(0, Math.ceil((Date.parse(d.deadline) - serverNow()) / 1000));
  }

  function myTurn() {
    return draftActive() && draft().your_turn && secondsLeft() > 0;
  }

  function canPick() {
    return myTurn() && !state.busy;
  }

  // Choosing ahead of your turn: you're in this draft, it isn't your turn yet, and you have a pick left.
  function canPreselect() {
    const d = draft();
    return draftActive() && !d.your_turn && Boolean(youId()) && nextPickFor(youId()) !== null && !state.busy;
  }

  function canChoose() {
    return canPick() || canPreselect();
  }

  function preselectKey(p) {
    return p ? (p.kind === "moneyline" ? mlKey(p.team_abbr) : propKey(String(p.player_id), p.market, p.side)) : "";
  }

  function claimFor(key) {
    const d = draft();
    return d ? d.claimed.find((c) => c.outcome_key === key) || null : null;
  }

  const propKey = (playerId, market, side) => `prop:${playerId}:${market}:${sideKey(side)}`;
  const mlKey = (abbr) => `ml:${abbr}`;

  function roundOf(n) {
    const size = draft().order.length;
    return Math.ceil(n / size);
  }

  function pickerFor(n) {
    const d = draft();
    const size = d.order.length;
    const i = (n - 1) % size;
    const id = roundOf(n) % 2 === 1 ? d.order[i] : d.order[size - 1 - i];
    return id.user_id;
  }

  function upcomingPickers(count) {
    const d = draft();
    const list = [];
    if (!draftActive()) return list;
    for (let n = d.current_pick + 1; n <= d.total_picks && list.length < count; n++) list.push(nameOf(pickerFor(n)));
    return list;
  }

  function nextPickFor(userId) {
    const d = draft();
    if (!draftActive()) return null;
    for (let n = d.current_pick; n <= d.total_picks; n++) if (pickerFor(n) === userId) return n;
    return null;
  }

  function pickByNumber(n) {
    const d = draft();
    return d ? d.picks.find((p) => p.n === n) || null : null;
  }

  function pickLabel(pk) {
    if (pk.kind === "moneyline") return `${pk.team_abbr} to win`;
    if (pk.kind === "skip") return pk.skip_reason === "expired" ? "Time ran out" : pk.skip_reason === "left" ? "Left the group" : "Skipped";
    return `${pk.player_name} ${sideName(pk.side)} ${pk.line} ${marketInfo(pk.market).label}`;
  }

  function resultTag(pk) {
    const map = { won: ["win", "Won"], lost: ["loss", "Lost"], push: ["push", "Push"], void: ["push", "Void"] };
    const r = map[pk.status];
    return r ? `<span class="g-res g-res--${r[0]}">${r[1]}</span>` : "";
  }

  async function loadGroup() {
    if (!state || !auth() || !auth().signedIn) return;
    if (state.loading) return state.loading;
    const groupId = state.groupId;
    const sentAt = Date.now();
    state.loading = (async () => {
      try {
        const result = await auth().api(`/api/groups/${encodeURIComponent(groupId)}`);
        if (!state || state.groupId !== groupId) return;
        applyState(result, sentAt);
      } catch (error) {
        if (!state || state.groupId !== groupId) return;
        if (error.status === 404) {
          state.notFound = true;
          state.data = null;
        } else if (!state.data) {
          state.error = error.message;
        }
        render();
      } finally {
        if (state) {
          state.loading = null;
          state.lastLoad = Date.now();
        }
      }
    })();
    return state.loading;
  }

  function applyState(next, sentAt = Date.now()) {
    const before = state.data;
    const received = Date.now();
    // Server clock minus local clock, assuming the reply came back halfway through.
    state.offset = Date.parse(next.server_time) - (sentAt + received) / 2;
    state.data = next;
    state.error = "";
    state.notFound = false;
    state.lastLoad = received;

    const d = next.draft;
    const prev = before && before.draft;

    // New picks: highlight on the board and announce other members' picks.
    if (d && prev && d.id === prev.id && d.picks.length > prev.picks.length) {
      const latest = d.picks[d.picks.length - 1];
      freshPick = latest.n;
      if (latest.user_id !== next.you.id) {
        const text = latest.kind === "skip" ? `${latest.username}: ${pickLabel(latest).toLowerCase()}` : `${latest.username} drafted ${pickLabel(latest)}`;
        toast(text);
        announce(text);
      }
    }
    if (d && (!prev || prev.id !== d.id) && d.status === "active") {
      toast(`Draft started: ${d.game.away_abbr} @ ${d.game.home_abbr}. Order: ${d.order.map((o) => o.username).join(" → ")}`);
    }
    if (d && prev && prev.id === d.id && prev.status === "active" && d.status !== "active") {
      toast(d.ended_reason === "game_started" ? "Tipoff: the draft is closed." : "The draft is complete.");
    }

    // A running draft replaces any game card the leader had selected.
    if (next.draft && next.draft.status === "active") state.chosenGame = null;

    // Members online when the leader schedules a game see it right away
    // (everyone also gets an in-app notification from the server).
    const sNew = next.schedule;
    const sOld = before && before.schedule;
    if (before && sNew && (!sOld || sOld.espn_game_id !== sNew.espn_game_id) && sNew.scheduled_by !== next.you.id) {
      const text = `Your group has scheduled a draft for ${nickname(sNew.home_name, sNew.home_abbr)} vs. ${nickname(sNew.away_name, sNew.away_abbr)}.`;
      toast(text);
      announce(text);
    }

    // A selection made for a turn that has passed is cleared.
    if ((!myTurn() && !canPreselect()) || (state.selection && claimFor(state.selection.key))) state.selection = null;

    // Preselection results, told to the person who made it.
    const pOld = prev && prev.your_preselect;
    if (d && prev && d.id === prev.id && pOld && !d.your_preselect) {
      const auto = d.picks.find((p) => p.user_id === next.you.id && !prev.picks.some((q) => q.n === p.n) && p.kind !== "skip");
      if (auto) toast(`Your preselected pick went in: ${pickLabel(auto)} for ${fmtCredits(auto.wager)} credits.`);
      else if (d.your_turn) toast(`Your preselected pick (${pOld.label}) wasn't available. It's your pick.`);
    } else if (pOld && d && d.your_preselect && pOld.available && !d.your_preselect.available) {
      toast(`Your preselected pick is no longer available: ${d.your_preselect.reason}.`);
    }
    if (!d || d.status !== "active" || !d.your_turn) state.confirmSkip = false;

    const turnKey = d && d.status === "active" ? `${d.id}:${d.current_pick}` : "";
    if (turnKey !== state.lastTurnKey) {
      state.lastTurnKey = turnKey;
      if (d && d.your_turn) {
        announce("You're up. You're on the clock.");
        turnAlert.start();
      }
    }

    updateListFromState(next);
    if (mounted) render();
    turnAlert.update();
  }

  function updateListFromState(next) {
    const item = listState.items.find((g) => g.id === next.id);
    if (!item) return;
    const d = next.draft;
    item.draft = d && d.status === "active"
      ? { game: `${d.game.away_abbr} @ ${d.game.home_abbr}`, current_username: nameOf(d.current_user_id), your_turn: d.your_turn }
      : null;
  }

  async function act(path, body, okMessage, method = "POST") {
    if (state.busy) return null;
    state.busy = true;
    render();
    try {
      const result = await auth().api(`/api/groups/${encodeURIComponent(state.groupId)}${path}`, { method, body: method === "DELETE" ? undefined : body || {} });
      if (result && result.id === state.groupId) applyState(result);
      if (okMessage) toast(okMessage);
      return result;
    } catch (error) {
      handleActionError(error);
      return null;
    } finally {
      state.busy = false;
      render();
    }
  }

  function handleActionError(error) {
    const detail = error.data && error.data.detail;
    if (detail && detail.code === "odds_changed" && state.selection) {
      if (isNum(detail.odds)) state.selection.odds = detail.odds;
      if (isNum(detail.line)) state.selection.line = detail.line;
      fetchPlayerProps(true);
    }
    toast(error.message);
    loadGroup();
  }

  /* =======================================================
     6. LIVE UPDATES (WebSocket + polling fallback)
     ======================================================= */
  const live = {
    socket: null,
    groupId: null,
    retry: 0,
    timer: null,
    ping: null,
    connect(groupId) {
      if (this.groupId === groupId && this.socket && this.socket.readyState <= 1) return;
      this.close();
      const token = auth() && auth().token;
      if (!token) return;
      this.groupId = groupId;
      const url = `${API_BASE.replace(/^http/, "ws")}/api/ws/groups/${encodeURIComponent(groupId)}?token=${encodeURIComponent(token)}`;
      let socket;
      try { socket = new WebSocket(url); } catch (e) { this.later(); return; }
      this.socket = socket;
      socket.onopen = () => {
        this.retry = 0;
        loadGroup();   // catch up on anything missed while disconnected
        clearInterval(this.ping);
        this.ping = setInterval(() => { if (socket.readyState === 1) socket.send("ping"); }, 25000);
      };
      socket.onmessage = (event) => {
        let message = null;
        try { message = JSON.parse(event.data); } catch (e) { return; }
        if (message && message.type === "changed") {
          scheduleReload();
          // Group changes often come with a notification (draft scheduled, started): check the Inbox now.
          window.dispatchEvent(new CustomEvent("bluff:nudge"));
        }
      };
      socket.onclose = (event) => {
        clearInterval(this.ping);
        if (this.socket !== socket) return;
        this.socket = null;
        if (event.code === 4403 || event.code === 4401) { loadGroup(); return; }
        this.later();
      };
      socket.onerror = () => {};
    },
    later() {
      clearTimeout(this.timer);
      const groupId = this.groupId;
      const wait = Math.min(15000, 1000 * 2 ** this.retry++);
      this.timer = setTimeout(() => { if (mounted && state && state.groupId === groupId) this.connect(groupId); }, wait);
    },
    open() {
      return Boolean(this.socket && this.socket.readyState === 1);
    },
    close() {
      clearTimeout(this.timer);
      clearInterval(this.ping);
      if (this.socket) {
        const socket = this.socket;
        this.socket = null;
        try { socket.close(); } catch (e) { /* already closed */ }
      }
      this.groupId = null;
    }
  };

  let reloadTimer = null;
  function scheduleReload() {
    clearTimeout(reloadTimer);
    reloadTimer = setTimeout(loadGroup, 120);
  }

  /* =======================================================
     7. TURN ALERT ("{username} is Up" / "You're Up")
     Fixed to the viewport. Ticks once per second during the final
     15 seconds of your own turn, timed to the server's deadline.
     ======================================================= */
  const turnAlert = {
    el: null,
    lastTick: null,
    audio: null,
    soundOn: (() => { try { return localStorage.getItem("bluff_tick_sound") !== "off"; } catch (e) { return true; } })(),
    entering: 0,

    start() {
      this.entering = Date.now();
      this.lastTick = null;
    },

    ensure() {
      if (this.el) return this.el;
      const el = document.createElement("div");
      el.className = "g-turn";
      el.hidden = true;
      el.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-turn]");
        if (!btn) return;
        if (btn.dataset.turn === "sound") {
          this.soundOn = !this.soundOn;
          try { localStorage.setItem("bluff_tick_sound", this.soundOn ? "on" : "off"); } catch (err) { /* ignore */ }
          if (this.soundOn) this.unlock();
          this.update(true);
        } else if (btn.dataset.turn === "skip" && state) {
          state.confirmSkip = true; render(); this.update(true);
        } else if (btn.dataset.turn === "skip-no" && state) {
          state.confirmSkip = false; render(); this.update(true);
        } else if (btn.dataset.turn === "skip-yes" && state) {
          skipMyTurn();
        } else if (btn.dataset.turn === "open" && state) {
          if (state.view !== "game" || state.gameId !== draft().game.espn_game_id) {
            location.hash = groupHash(`game/${encodeURIComponent(draft().game.espn_game_id)}`);
          }
        }
      });
      document.body.appendChild(el);
      this.el = el;
      return el;
    },

    unlock() {
      try {
        if (!this.audio) {
          const Ctx = window.AudioContext || window.webkitAudioContext;
          if (!Ctx) return;
          this.audio = new Ctx();
        }
        if (this.audio.state === "suspended") this.audio.resume();
      } catch (e) { /* no audio */ }
    },

    tick(final) {
      if (!this.soundOn || !this.audio || this.audio.state !== "running") return;
      const ctx = this.audio;
      const t = ctx.currentTime;
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "square";
      osc.frequency.value = final ? 1320 : 1040;
      gain.gain.setValueAtTime(0.0001, t);
      gain.gain.exponentialRampToValueAtTime(0.16, t + 0.004);
      gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.05);
      osc.connect(gain).connect(ctx.destination);
      osc.start(t);
      osc.stop(t + 0.06);
    },

    ring(sec, total, size) {
      const r = size / 2 - 6;
      const c = 2 * Math.PI * r;
      return `<svg width="${size}" height="${size}" viewBox="0 0 ${size} ${size}" aria-hidden="true">
        <circle cx="${size / 2}" cy="${size / 2}" r="${r}" class="g-turn__track"/>
        <circle cx="${size / 2}" cy="${size / 2}" r="${r}" class="g-turn__prog" stroke-dasharray="${c.toFixed(1)}" stroke-dashoffset="${(c * (1 - sec / total)).toFixed(1)}" transform="rotate(-90 ${size / 2} ${size / 2})"/>
      </svg>`;
    },

    update(force = false) {
      const el = this.ensure();
      const d = draft();
      const show = mounted && d && d.status === "active" && d.current_user_id;
      document.body.classList.toggle("has-turn-alert", Boolean(show));
      if (!show) {
        if (!el.hidden) el.hidden = true;
        this.lastTick = null;
        document.title = state && state.data ? `${state.data.name} — Bluff` : document.title;
        return;
      }

      const sec = secondsLeft();
      const mine = d.your_turn;
      const total = d.pick_seconds || 60;
      const urgent = mine && sec > 0 && sec <= CONFIG.urgentSeconds;
      const mode = `${mine ? "you" : "other"}|${sec > 0 ? "live" : "up"}|${urgent}|${d.current_pick}|${this.soundOn}|${state.confirmSkip}|${state.busy}`;

      // Ticks: one per second boundary of the server deadline, final 15 seconds only.
      if (mine && sec > 0 && sec <= CONFIG.urgentSeconds) {
        if (this.lastTick !== sec) {
          if (this.lastTick !== null || sec <= CONFIG.urgentSeconds) this.tick(sec <= 3);
          this.lastTick = sec;
        }
      } else {
        this.lastTick = null;
      }

      document.title = mine && sec > 0 ? `● You're up — ${state.data.name}` : `${state.data.name} — Bluff`;

      const clock = `0:${String(sec).padStart(2, "0")}`;
      if (el.dataset.mode === mode && !force) {
        const t = el.querySelector("[data-turn-time]");
        if (t) t.textContent = sec > 0 ? clock : "0:00";
        const prog = el.querySelector(".g-turn__prog");
        if (prog) {
          const c = Number(prog.getAttribute("stroke-dasharray"));
          prog.setAttribute("stroke-dashoffset", (c * (1 - sec / total)).toFixed(1));
        }
        el.hidden = false;
        return;
      }
      el.dataset.mode = mode;

      const n = d.current_pick;
      const eyebrow = `Round ${roundOf(n)} · Pick ${n} of ${d.total_picks}`;
      const shortEyebrow = `Pick ${n} of ${d.total_picks}`;
      if (mine) {
        const sound = `<button class="g-turn__sound" type="button" data-turn="sound" aria-pressed="${this.soundOn}" title="${this.soundOn ? "Ticking sound on" : "Ticking sound off"}">${icon("signal")}<span class="visually-hidden">Ticking sound ${this.soundOn ? "on" : "off"}</span></button>`;
        const goto = state.view === "game" && state.gameId === d.game.espn_game_id
          ? ""
          : `<button class="g-turn__go" type="button" data-turn="open">Open ${esc(d.game.away_abbr)} @ ${esc(d.game.home_abbr)} lines${icon("chevron")}</button>`;
        el.className = `g-turn g-turn--you${urgent ? " is-urgent" : ""}${sec <= 0 ? " is-up" : ""}${Date.now() - this.entering < 900 ? " is-entering" : ""}`;
        el.setAttribute("role", "alert");
        el.innerHTML = `
          <div class="g-turn__ring">${this.ring(sec, total, 76)}<b data-turn-time>${sec > 0 ? clock : "0:00"}</b></div>
          <div class="g-turn__body">
            <span class="g-turn__eyebrow"><i></i>${sec > 0 ? "You're Up" : "Time's up"} · ${esc(shortEyebrow)}</span>
            <h2 class="g-turn__title">${sec > 0 ? "You're on the Clock..." : "Turn skipped"}</h2>
            ${sec > 0 ? `<span class="g-turn__acts">${goto}${skipControlHTML("alert")}</span>` : `<span class="g-turn__note">No pick, no penalty. The draft moves on.</span>`}
          </div>
          ${sound}`;
      } else {
        el.className = "g-turn g-turn--other";
        el.setAttribute("role", "status");
        el.innerHTML = `
          ${avatar(d.current_user_id, "g-av--sm")}
          <span class="g-turn__who"><b>${esc(nameOf(d.current_user_id))}</b> is Up</span>
          <span class="g-turn__meta">${esc(eyebrow)}</span>
          <b class="g-turn__clock" data-turn-time>${sec > 0 ? clock : "0:00"}</b>`;
      }
      el.hidden = false;
    }
  };

  // Browsers only allow sound after the person interacts with the page.
  ["pointerdown", "keydown"].forEach((type) => document.addEventListener(type, () => turnAlert.unlock(), { passive: true }));

  /* =======================================================
     8. SELECTIONS AND PICKS
     ======================================================= */
  function revalidateSelection() {
    const sel = state && state.selection;
    if (!sel) return true;
    if (sel.kind === "moneyline") {
      const option = gameMoneyline(sel.gameId).find((m) => m.team_abbr === sel.team_abbr);
      if (!option) { state.selection = null; toast("That moneyline is no longer offered."); return false; }
      if (option.odds !== sel.odds) { toast(`Odds updated: ${sel.team_abbr} is now ${fmtOdds(option.odds)}`); sel.odds = option.odds; }
      return true;
    }
    const player = findPlayer(sel.gameId, String(sel.player_id));
    const pair = player && marketOutcomes(player, sel.market);
    const outcome = pair ? pair[sel.side] : null;
    if (!outcome || !isNum(outcome.odds)) {
      state.selection = null;
      toast(`${sel.player_name}'s ${marketInfo(sel.market).label.toLowerCase()} line closed. Pick again.`);
      return false;
    }
    if (outcome.line !== sel.line || outcome.odds !== sel.odds) {
      sel.line = outcome.line;
      sel.odds = outcome.odds;
      toast(`Line updated: ${sel.player_name} ${sideName(sel.side)} ${sel.line} at ${fmtOdds(sel.odds)}`);
    }
    return true;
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
    if (sel && sel.kind === "prop" && String(sel.player_id) === key && sel.market !== market) state.selection = null;
    render();
  }

  function selectSide(gameId, key, side) {
    if (!canChoose() || !isDraftGame(gameId)) return;
    const player = findPlayer(gameId, key);
    if (!player) return;
    const market = selectedMarket(player, gameId);
    const pair = marketOutcomes(player, market);
    const outcome = pair && pair[side];
    if (!outcome || !isNum(outcome.odds) || claimFor(propKey(key, market, side))) return;

    const sel = state.selection;
    const same = sel && sel.kind === "prop" && String(sel.player_id) === key && sel.market === market && sel.side === side;
    state.selection = same ? null : {
      kind: "prop", key: propKey(key, market, side), gameId: String(gameId),
      player_id: player.player_id, player_name: player.player_name, espn_athlete_id: player.espn_athlete_id,
      team_abbr: player.team_abbr, market, side, line: outcome.line, odds: outcome.odds
    };
    render();
    focusWager();
  }

  function selectMoneyline(gameId, abbr) {
    if (!canChoose() || !isDraftGame(gameId)) return;
    const option = gameMoneyline(gameId).find((m) => m.team_abbr === abbr);
    if (!option || claimFor(mlKey(abbr))) return;
    const sel = state.selection;
    const same = sel && sel.kind === "moneyline" && sel.team_abbr === abbr;
    state.selection = same ? null : {
      kind: "moneyline", key: mlKey(abbr), gameId: String(gameId), team_abbr: abbr,
      team_name: option.team || TEAM_NAMES[abbr] || abbr, odds: option.odds
    };
    render();
    focusWager();
  }

  function focusWager() {
    const input = app() && app().querySelector("[data-key='wager']");
    if (input && window.matchMedia("(min-width: 761px)").matches) input.focus({ preventScroll: true });
  }

  function currentWager() {
    const lim = limits();
    const balance = data() ? data().you.balance : 0;
    const fallback = Math.max(lim.min_bet, Math.min(CONFIG.defaultWager, balance || lim.min_bet));
    return Number.isInteger(state.wager) ? state.wager : fallback;
  }

  function wagerProblem(wager) {
    const lim = limits();
    const balance = data() ? data().you.balance : 0;
    if (!Number.isInteger(wager)) return "Enter a whole number of credits.";
    if (wager < lim.min_bet) return `Minimum wager is ${fmtCredits(lim.min_bet)} credits.`;
    if (wager > lim.max_bet) return `Maximum wager is ${fmtCredits(lim.max_bet)} credits.`;
    if (wager > balance) return `You have ${fmtCredits(balance)} credits.`;
    return "";
  }

  async function skipMyTurn() {
    if (!myTurn()) return;
    state.confirmSkip = false;
    state.selection = null;
    await act("/drafts/current/skip", {}, "You skipped your turn.");
    turnAlert.update(true);
  }

  async function confirmSelection() {
    const sel = state.selection;
    if (!sel || !canChoose()) return;
    const wager = currentWager();
    const problem = wagerProblem(wager);
    if (problem) { toast(problem); return; }

    const body = sel.kind === "moneyline"
      ? { kind: "moneyline", team_abbr: sel.team_abbr, wager, expected_odds: sel.odds }
      : { kind: "prop", player_id: String(sel.player_id), market: sel.market, side: sel.side, wager, expected_line: sel.line, expected_odds: sel.odds };

    const label = sel.kind === "moneyline" ? `${sel.team_abbr} to win` : `${sel.player_name} ${sideName(sel.side)} ${sel.line} ${marketInfo(sel.market).label}`;
    const ahead = !myTurn();
    const result = ahead
      ? await act("/drafts/current/preselect", body, `Preselected: ${label} for ${fmtCredits(wager)} credits. It goes in when your turn comes, if it's still available.`, "PUT")
      : await act("/drafts/current/picks", body, `Pick in: ${label} for ${fmtCredits(wager)} credits`);
    if (result) {
      state.selection = null;
      if (auth()) auth().refresh();
      render();
    }
  }

  /* =======================================================
     9. VIEWS — groups list (#groups)
     ======================================================= */
  async function loadList() {
    if (!auth() || !auth().signedIn || !auth().verified) { renderList(); renderHomeGroup(); return; }
    if (listState.loading) return;
    listState.loading = true;
    try {
      listState.items = await auth().api("/api/groups");
      listState.loaded = true;
      listState.loadedAt = Date.now();
      listState.error = "";
    } catch (error) {
      listState.error = error.message;
    } finally {
      listState.loading = false;
      renderList();
      renderHomeGroup();
    }
  }

  /* Home page "Your group": the most recently active group, with medals. */
  function renderHomeGroup() {
    const root = document.getElementById("homeGroup");
    if (!root) return;
    const a = auth();
    const empty = (copy) => `
      <p class="empty__copy">${copy}</p>
      <div class="btn-row">
        <a class="btn btn--primary" href="#groups"><svg class="icon"><use href="#i-plus"/></svg>Create a group</a>
        <a class="btn btn--ghost" href="#groups"><svg class="icon"><use href="#i-link"/></svg>Join with code</a>
      </div>`;

    if (!a || !a.signedIn || !a.verified || (listState.loaded && !listState.items.length)) {
      root.innerHTML = empty("Start a private group of up to five. Draft game winners and player stat lines, bet your Credits, and climb your group's board.");
      return;
    }
    if (!listState.loaded) {
      root.innerHTML = `<p class="empty__copy">${listState.error ? esc(listState.error) : "Loading your group..."}</p>`;
      return;
    }

    const g = listState.items[0];
    const rows = g.standings.map((m) => `
      <li><span class="g-rank">${rankBadge(m)}</span>${avatarFor(m.user_id, m.username)}
        <span class="g-name">${esc(m.username)}<small>${m.wins}–${m.losses}${m.pending ? ` · ${m.pending} pending` : ""}</small></span>
        <b class="g-mono ${m.net >= 0 ? "gain" : "loss"}">${m.net >= 0 ? "+" : "−"}${Math.abs(m.net).toLocaleString()}</b></li>`).join("");
    const live = g.draft
      ? `<span class="g-pill${g.draft.your_turn ? "" : " g-pill--calm"}"><i></i>${g.draft.your_turn ? "Your turn" : `Draft live · ${esc(g.draft.current_username)} is up`}</span>`
      : "";
    root.innerHTML = `
      <a class="home-group__name" href="#groups/${encodeURIComponent(g.id)}">
        <b>${esc(g.name)}</b><span>${g.member_count} member${g.member_count === 1 ? "" : "s"}</span>${icon("chevron")}
      </a>
      ${live}
      <ol class="g-lbmini home-group__board" aria-label="${esc(g.name)} standings">${rows}</ol>
      ${listState.items.length > 1 ? `<a class="text-link" href="#groups">All your groups (${listState.items.length})</a>` : `<a class="text-link" href="#groups/${encodeURIComponent(g.id)}">Open group</a>`}`;
  }

  function renderList() {
    const root = document.getElementById("groupsHome");
    if (!root) return;
    const a = auth();

    if (!a || !a.signedIn) {
      root.innerHTML = `<div class="g-empty g-gate">${icon("groups")}<p><b>Log in to create or join a group.</b><span>Draft with up to four friends, bet your credits, and climb your group's board.</span></p>
        <div class="btn-row"><a class="btn btn--primary" href="#login" data-list="login">Log in</a><a class="btn btn--ghost" href="#register">Create an account</a></div></div>`;
      return;
    }
    if (!a.verified) {
      root.innerHTML = `<div class="g-empty g-gate">${icon("groups")}<p><b>Verify your email to use groups.</b><span>We sent a link to ${esc(a.user.email)}. You can resend it from your account page.</span></p>
        <div class="btn-row"><a class="btn btn--primary" href="#account">Open my account</a></div></div>`;
      return;
    }

    const f = listState.form;
    const form = f === "create"
      ? `<form class="g-inline" data-form="create"><label class="field"><span>Group name</span><input name="name" maxlength="40" required placeholder="NBA Friends" autocomplete="off" data-key="group-name"></label>
          <div class="btn-row"><button class="btn btn--accent" type="submit" ${listState.busy ? "disabled" : ""}>Create group</button><button class="btn btn--ghost" type="button" data-list="cancel">Cancel</button></div><p class="form-error" role="alert" hidden></p></form>`
      : f === "join"
        ? `<form class="g-inline" data-form="join"><label class="field"><span>Group code</span><input name="code" maxlength="12" required placeholder="A91F-30BC" autocomplete="off" autocapitalize="characters" spellcheck="false" data-key="group-code"></label>
          <div class="btn-row"><button class="btn btn--accent" type="submit" ${listState.busy ? "disabled" : ""}>Join group</button><button class="btn btn--ghost" type="button" data-list="cancel">Cancel</button></div><p class="form-error" role="alert" hidden></p></form>`
        : "";

    let list;
    if (!listState.loaded) {
      list = listState.error ? `<div class="g-empty">${esc(listState.error)}</div>` : `<div class="g-empty">Loading your groups...</div>`;
    } else if (!listState.items.length) {
      list = `<div class="g-empty">You're not in a group yet. Create one and share its code, or join a friend's group with theirs.</div>`;
    } else {
      list = `<div class="groups-list">${listState.items.map((g) => {
        const members = g.members.map((m) => `<div class="group-member">${avatarFor(m.user_id, m.username)}<span>${esc(m.username)}</span></div>`).join("");
        const live = g.draft
          ? `<span class="g-pill${g.draft.your_turn ? "" : " g-pill--calm"}"><i></i>${g.draft.your_turn ? "Your turn" : `Draft live · ${esc(g.draft.current_username)} is up`}</span>`
          : `<span class="g-faint g-small">Code ${esc(g.code)}</span>`;
        return `<a href="#groups/${encodeURIComponent(g.id)}" class="group-card">
          <div class="group-card__header"><h2>${esc(g.name)}</h2><span>${g.member_count} Member${g.member_count === 1 ? "" : "s"}</span></div>
          ${recordHTML(g.my_record)}
          <div class="group-card__members">${members}</div>
          <div class="group-card__foot">${live}${g.is_owner ? `<span class="g-role g-role--owner">Leader</span>` : ""}</div>
        </a>`;
      }).join("")}</div>`;
    }

    root.innerHTML = `
      <div class="groups-actions">
        <button class="groups-btn groups-btn--primary" type="button" data-list="create" aria-expanded="${f === "create"}">Create a Group</button>
        <button class="groups-btn" type="button" data-list="join" aria-expanded="${f === "join"}">Join a Group</button>
      </div>
      ${form}
      ${list}`;
    if (f) {
      const input = root.querySelector("input");
      if (input) input.focus();
    }
  }

  // Your own results in this group, from settled picks only. Nothing is shown until there are some.
  function sparkline(points) {
    if (!points || points.length < 2) return "";
    const w = 96, h = 28, pad = 2;
    const lo = Math.min(0, ...points), hi = Math.max(0, ...points);
    const span = hi - lo || 1;
    const x = (i) => pad + (i * (w - pad * 2)) / (points.length - 1);
    const y = (v) => h - pad - ((v - lo) * (h - pad * 2)) / span;
    const path = points.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join(" ");
    const up = points[points.length - 1] >= 0;
    return `<svg class="gc-spark ${up ? "is-up" : "is-down"}" viewBox="0 0 ${w} ${h}" role="img" aria-label="Net credits after each draft, ending at ${points[points.length - 1]}">
      <line x1="${pad}" x2="${w - pad}" y1="${y(0).toFixed(1)}" y2="${y(0).toFixed(1)}" class="gc-spark__zero"/>
      <path d="${path}"/><circle cx="${x(points.length - 1).toFixed(1)}" cy="${y(points[points.length - 1]).toFixed(1)}" r="2.2"/></svg>`;
  }

  function recordHTML(r) {
    if (!r) return `<div class="gc-stats gc-stats--empty">No settled picks yet. Your win rate and credits show up here after your first draft.</div>`;
    const net = Number(r.net) || 0;
    return `<div class="gc-stats">
      <div><small>Win rate</small><b>${r.win_pct == null ? "–" : `${Math.round(r.win_pct)}%`}</b><span>${r.wins}-${r.losses}</span></div>
      <div><small>Credits</small><b class="${net > 0 ? "is-up" : net < 0 ? "is-down" : ""}">${net > 0 ? "+" : ""}${net.toLocaleString()}</b><span>${r.drafts} draft${r.drafts === 1 ? "" : "s"}</span></div>
      ${sparkline(r.trend)}
    </div>`;
  }

  async function submitListForm(form) {
    const kind = form.dataset.form;
    const value = String(new FormData(form).get(kind === "create" ? "name" : "code") || "").trim();
    const errorEl = form.querySelector(".form-error");
    if (!value) return;
    listState.busy = true;
    form.querySelectorAll("button").forEach((b) => { b.disabled = true; });
    try {
      const result = kind === "create"
        ? await auth().api("/api/groups", { method: "POST", body: { name: value } })
        : await auth().api("/api/groups/join", { method: "POST", body: { code: value } });
      listState.form = null;
      listState.loaded = false;
      toast(kind === "create" ? `Group created. Share code ${result.code} with friends.` : result.already_member ? `You're already in ${result.name}.` : `You joined ${result.name}.`);
      location.hash = `#groups/${encodeURIComponent(result.id)}`;
    } catch (error) {
      errorEl.textContent = error.message;
      errorEl.hidden = false;
      form.querySelectorAll("button").forEach((b) => { b.disabled = false; });
    } finally {
      listState.busy = false;
    }
  }

  /* =======================================================
     10. VIEWS — group detail
     ======================================================= */
  function statusInfo() {
    if (draftActive()) return draft().your_turn ? { active: true, label: "Your turn" } : { active: true, label: "Draft active" };
    return { active: false, label: schedule() ? "Draft scheduled" : draft() ? "Draft complete" : "No draft yet" };
  }

  function headerHTML() {
    const g = data();
    const st = statusInfo();
    const activeTab = state.view === "game" ? "overview" : state.tab;
    const tabLabels = {
      overview: "Overview",
      draft: `Draft${st.active ? "<i aria-hidden=\"true\"></i>" : ""}`,
      leaderboard: "Leaderboard",
      members: `Members<small>${g.members.length}</small>`
    };
    const tabs = TABS.map((t) => `<button class="g-tab" role="tab" type="button" id="g-tab-${t}" aria-controls="g-panel" aria-selected="${activeTab === t}" data-action="tab" data-tab="${t}" data-key="tab-${t}">${tabLabels[t]}</button>`).join("");
    const menu = state.menuOpen ? `
      <div class="g-menu" role="menu">
        <button role="menuitem" type="button" data-action="copy-code">${icon("copy")}Copy group code</button>
        <button role="menuitem" type="button" data-invite-group="${esc(data().id)}">${icon("userplus")}Invite friends</button>
        <button role="menuitem" type="button" class="is-danger" data-action="leave">${icon("door")}Leave group</button>
      </div>` : "";

    return `
      <a class="g-back" href="#groups">${icon("chevron")}Your Groups</a>
      <div class="g-head">
        <div>
          <h1 class="g-head__title">${esc(g.name)}</h1>
          <div class="g-head__meta">
            <span><b>${g.members.length}</b> member${g.members.length === 1 ? "" : "s"}</span>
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

  function fmtClock(sec) {
    return `${String(Math.floor(sec / 60)).padStart(2, "0")}:${String(sec % 60).padStart(2, "0")}`;
  }

  function clockLabel() {
    if (!draftActive()) return "Done";
    return secondsLeft() > 0 ? "left" : "Time's up";
  }

  function ringHTML(size) {
    const total = draft() ? draft().pick_seconds : 60;
    const sec = secondsLeft();
    const c = 2 * Math.PI * 44;
    const off = c * (1 - sec / total);
    return `<div class="g-timer" data-clock style="width:${size}px;height:${size}px" role="timer" aria-label="Time remaining">
      <svg viewBox="0 0 100 100" aria-hidden="true"><circle class="track" cx="50" cy="50" r="44"/><circle class="prog" cx="50" cy="50" r="44" stroke-dasharray="${c.toFixed(1)}" stroke-dashoffset="${off.toFixed(1)}"/></svg>
      <div class="g-timer__text"><b style="font-size:${Math.round(size * 0.3)}px">${fmtClock(sec)}</b><span style="font-size:${Math.max(8, Math.round(size * 0.085))}px" data-clock-label>${clockLabel()}</span></div>
    </div>`;
  }

  function clockStateClass() {
    if (!draftActive()) return "is-done";
    const sec = secondsLeft();
    if (sec <= 0) return "is-expired";
    return sec <= CONFIG.urgentSeconds ? "is-low" : "";
  }

  function turnLabel() {
    if (secondsLeft() <= 0) return "Time's up";
    return draft().your_turn ? "You're up" : "On the clock";
  }

  /* ---------- Scheduled game + Begin Draft (leader) ---------- */
  function beginFormHTML() {
    const lim = limits();
    const rounds = Array.from({ length: lim.max_rounds }, (_, i) => i + 1)
      .map((r) => `<button class="segmented__btn" type="button" role="radio" aria-checked="${state.setup.rounds === r}" aria-selected="${state.setup.rounds === r}" data-action="rounds" data-rounds="${r}" data-key="rounds-${r}">${r}</button>`).join("");
    const drafting = schedule() && schedule().participants != null ? schedule().participants : data().members.length;
    const picks = state.setup.rounds * drafting;
    return `
      <form class="g-setup" data-form="begin">
        <div class="field"><span>Rounds</span><div class="segmented" role="radiogroup" aria-label="Rounds">${rounds}</div></div>
        <button class="btn btn--accent" type="submit" data-key="begin" ${state.busy || (schedule() && schedule().participants < (data().min_draft_members || 2)) ? "disabled" : ""}>${icon("play")}Begin Draft</button>
      </form>
      <p class="g-muted g-small">${picks} picks · ${lim.pick_seconds}s each · order drawn at random by the server</p>`;
  }

  function scheduledGameHTML(s) {
    const team = (abbr, name) => `<span class="g-sched__team"><img src="${logo(abbr)}" alt="">${esc(abbr)}<small>${esc(nickname(name, abbr))}</small></span>`;
    const game = findGame(s.espn_game_id);
    const when = game ? formatGameTime(game) : formatMoment(Date.parse(s.start));
    return `<div class="g-sched">${team(s.away_abbr, s.away_name)}<span class="g-sched__at">@</span>${team(s.home_abbr, s.home_name)}<span class="g-sched__when">${esc(when)}</span></div>`;
  }

  // What the group sees when no draft is running: the scheduled game and what happens next.
  function scheduleStatusHTML(inDraftTab) {
    const g = data();
    const s = schedule();
    const leader = esc(g.owner_id ? nameOf(g.owner_id) : "the leader");
    const lead = (html) => `<p class="g-muted g-sched__lead">${html}</p>`;

    if (!enoughMembers()) return `${s ? scheduledGameHTML(s) : ""}${needFriendsHTML()}`;

    if (!s) {
      if (!isOwner()) return lead(`Waiting for <b>${leader}</b> to schedule the next draft.`);
      return inDraftTab
        ? lead("Select a game below, then choose <b>Schedule Draft</b>. Everyone in the group is notified.")
        : `${lead("Pick the game for the next draft. Everyone in the group is notified.")}
           <div class="btn-row"><button class="btn btn--accent" type="button" data-action="tab" data-tab="draft">${icon("cal")}Choose a game</button></div>`;
    }

    const win = scheduleWindow(s);
    const lines = win === "open" && gameHasAnyLine(s.espn_game_id);
    const change = isOwner() && !inDraftTab ? ` <button class="g-linkbtn" type="button" data-action="tab" data-tab="draft">Change game</button>` : "";
    let next;
    if (win === "upcoming") {
      next = lead(`Picks open <b>${esc(formatMoment(Date.parse(s.picks_open)))}</b>, four hours before tipoff.${isOwner() ? " You can begin the draft then." : ""}${change}`);
    } else if (win === "open" && lines) {
      next = isOwner() ? `${lead(`Lines are open. Choose the rounds and begin.${change}`)}${beginFormHTML()}` : lead(`Lines are open. Waiting for <b>${leader}</b> to begin the draft.`);
    } else if (win === "open") {
      next = lead(`${playerPropsLoaded ? "Lines for this game aren't posted yet." : "Checking for lines..."} ${isOwner() ? "Begin Draft unlocks as soon as they are." : ""}${change}`);
    } else {
      next = lead(isOwner() ? `This game has started. Choose another game for the next draft.${change}` : `This game has started. Waiting for <b>${leader}</b> to choose another game.`);
    }
    return `${scheduledGameHTML(s)}${next}${win !== "closed" ? participationHTML() : ""}`;
  }

  /* ---------- Overview ---------- */
  function progressHTML() {
    const d = draft();
    const done = d.picks.length;
    return Array.from({ length: d.total_picks }, (_, i) => `<span class="${i < done ? "is-done" : i === done && draftActive() ? "is-now" : ""}"></span>`).join("");
  }

  function statusHTML() {
    const d = draft();
    if (!d || !draftActive()) {
      const last = d ? `<p class="g-muted" style="margin-top:var(--s-2)">Last draft: ${esc(d.game.away_abbr)} @ ${esc(d.game.home_abbr)} · ${d.picks.filter((p) => p.kind !== "skip").length} bets · ${d.ended_reason === "game_started" ? "closed at tipoff" : "complete"}. Bets settle after the final buzzer.</p>` : "";
      return `
        <section class="g-status is-waiting">
          <div class="g-status__row"><span class="g-pill g-pill--idle"><i></i>${schedule() ? "Draft scheduled" : d ? "Draft complete" : "No draft yet"}</span><span class="g-eyebrow">Snake draft · ${limits().pick_seconds}s per pick</span></div>
          <h2 class="g-status__big">Next draft</h2>
          ${scheduleStatusHTML(state.view === "tab" && state.tab === "draft")}
          ${last}
        </section>`;
    }

    const n = d.current_pick;
    const who = d.current_user_id;
    const next = upcomingPickers(3);
    return `
      <section class="g-status ${clockStateClass()}" data-clock-root>
        <div class="g-status__row"><span class="g-pill"><i></i>${d.your_turn ? "Your turn" : "Draft active"}</span><span class="g-eyebrow">${esc(d.game.away_abbr)} @ ${esc(d.game.home_abbr)} · Snake draft · ${d.rounds} round${d.rounds === 1 ? "" : "s"}</span></div>
        <div class="g-status__row g-status__row--end">
          <div>
            <h2 class="g-status__big">Round ${roundOf(n)} · Pick ${n} of ${d.total_picks}</h2>
            <div class="g-status__who">${avatar(who, "g-av--lg")}<div><span class="g-otc"><i></i>${turnLabel()}</span><b>${esc(nameOf(who))}</b></div></div>
          </div>
          ${ringHTML(92)}
        </div>
        <div class="g-progress">${progressHTML()}</div>
        <div class="g-status__foot">
          <span class="g-muted g-small">${d.picks.length} of ${d.total_picks} picks made${next.length ? ` · Up next: <b style="color:var(--text)">${esc(next[0])}</b>${next.slice(1).map((x) => ", " + esc(x)).join("")}` : ""}</span>
          <button class="btn btn--accent" type="button" data-action="tab" data-tab="draft">Draft board${icon("chevron")}</button>
        </div>
      </section>`;
  }

  function gameTag(game) {
    if (isDraftGame(game.id)) return { cls: "g-tag--open", text: "Drafting now" };
    if (isScheduled(game.id)) return { cls: "g-tag--open", text: "Draft scheduled" };
    const windowState = pickWindowState(game);
    if (windowState === "upcoming") return { cls: "", text: `Lines open ${formatMoment(pickWindow(game).opens)}` };
    if (windowState === "closed") return { cls: "g-tag--closed", text: isLiveGame(game) ? "Live · picks closed" : "Picks closed" };
    if (gameHasAnyLine(game.id)) return { cls: "g-tag--open", text: "Lines open" };
    if (!playerPropsLoaded) return { cls: "", text: playerPropsError ? "Lines unavailable" : "Loading lines" };
    return { cls: "", text: "Lines pending" };
  }

  function gameCardHTML(gm, selectable = false) {
    const team = (abbr, name) => `<div class="g-game__team"><img src="${logo(abbr)}" alt="">${esc(abbr)}<span>${esc(String(name).replace(/^(Los Angeles|LA) /, ""))}</span></div>`;
    const live = isLiveGame(gm);
    const score = live ? `<span class="g-game__score">${gm.awayScore} – ${gm.homeScore}</span>` : "";
    const tag = gameTag(gm);
    const lines = `href="${groupHash(`game/${encodeURIComponent(gm.id)}`)}"`;

    // Leader, Draft tab, no draft running: the card selects the game for the next draft.
    if (selectable && pickWindowState(gm) !== "closed") {
      const chosen = state.chosenGame === gm.id;
      const scheduled = isScheduled(gm.id);
      const cta = chosen ? `<div class="g-game__cta">
          ${scheduled
            ? `<span class="g-game__done">${icon("check")}Scheduled for the next draft</span>`
            : `<button class="btn btn--accent" type="button" data-action="schedule" data-game="${esc(gm.id)}" data-key="schedule" ${state.busy ? "disabled" : ""}>${icon("cal")}${schedule() ? "Schedule this game instead" : "Schedule Draft"}</button>`}
          <a class="g-linkbtn" ${lines}>View lines</a>
        </div>` : "";
      return `<div class="g-game is-selectable${chosen ? " is-chosen" : ""}${scheduled ? " is-drafting" : ""}" role="button" tabindex="0" aria-pressed="${chosen}" data-action="choose-game" data-game="${esc(gm.id)}" data-key="game-${esc(gm.id)}" aria-label="${esc(gm.awayName)} at ${esc(gm.homeName)}, ${esc(formatGameTime(gm))}. ${scheduled ? "Scheduled for the next draft." : "Select to schedule the draft."}">
        <div class="g-game__teams">${team(gm.away, gm.awayName)}${team(gm.home, gm.homeName)}</div>
        <div class="g-game__side"><span class="g-game__time">${esc(formatGameTime(gm))}</span>${score}<span class="g-tag ${tag.cls}">${esc(tag.text)}</span></div>
        ${cta}
      </div>`;
    }

    return `<a class="g-game${isDraftGame(gm.id) ? " is-drafting" : ""}" href="${groupHash(`game/${encodeURIComponent(gm.id)}`)}" aria-label="${esc(gm.awayName)} at ${esc(gm.homeName)}, ${esc(formatGameTime(gm))}. ${esc(tag.text)}. Open lines.">
      <div class="g-game__teams">${team(gm.away, gm.awayName)}${team(gm.home, gm.homeName)}</div>
      <div class="g-game__side"><span class="g-game__time">${esc(formatGameTime(gm))}</span>${score}<span class="g-tag ${tag.cls}">${esc(tag.text)}</span></div>
    </a>`;
  }

  function gamesGridHTML(games, selectable = false) {
    const list = games || getDisplayGames();
    if (list.length) return `<div class="g-games">${list.map((gm) => gameCardHTML(gm, selectable)).join("")}</div>`;
    if (gamesLoading && !gamesLoaded) return `<div class="g-empty">Loading NBA schedule...</div>`;
    if (gamesError && !gamesLoaded) return `<div class="g-empty">Unable to load the NBA schedule. We'll try again shortly.</div>`;
    return `<div class="g-empty">No upcoming games are currently available.</div>`;
  }

  function ranked() {
    return data().members.slice().sort((a, b) => a.place - b.place);
  }

  function overviewHTML() {
    const displayGames = getDisplayGames();
    const scheduleDate = displayGames.length ? formatScheduleDate(displayGames[0]) : gamesLoaded ? "Schedule updated" : "Loading schedule";
    const board = ranked().map((m) => `<li><span class="g-rank">${rankBadge(m)}</span>${avatarFor(m.user_id, m.username)}<span class="g-name">${esc(m.username)}<small>${m.wins}–${m.losses}${m.pending ? ` · ${m.pending} pending` : ""}</small></span><b class="g-mono">${fmtNet(m.net)}</b></li>`).join("");
    return `
      <div class="g-ov">
        <div class="g-col">
          ${statusHTML()}
          <section>
            <header class="block__head"><h2 class="block__title">Upcoming NBA games</h2><span class="g-muted g-small">${esc(scheduleDate)}</span></header>
            <p class="g-muted g-small g-games__hint">Pick a game to see each team's eight eligible players, their lines and the moneyline.</p>
            ${gamesGridHTML()}
          </section>
        </div>
        <div class="g-col">
          <section class="g-panel"><div class="g-panel__head"><h2 class="g-panel__title">Leaderboard</h2><button class="g-linkbtn" type="button" data-action="tab" data-tab="leaderboard">Full board</button></div><ol class="g-lbmini">${board}</ol></section>
          <section class="g-panel"><div class="g-panel__head"><h2 class="g-panel__title">Recent activity</h2></div>${feedHTML(10)}</section>
          ${groupInfoHTML()}
        </div>
      </div>`;
  }

  function groupInfoHTML() {
    const g = data();
    const leader = g.owner_id ? nameOf(g.owner_id) : "—";
    return `<section class="g-panel" aria-labelledby="g-info-title">
      <div class="g-panel__head"><h2 class="g-panel__title" id="g-info-title">Group info</h2></div>
      <dl class="g-info">
        <div class="g-info__item"><dt>Leader</dt><dd title="${esc(leader)}">${esc(leader)}</dd></div>
        <div class="g-info__item g-info__item--right"><dt>Created</dt><dd>${esc(fmtMonth(g.created_at))}</dd></div>
        <div class="g-info__item g-info__item--code"><dt>Group code</dt><dd>
          <button class="g-codecopy" type="button" data-action="copy-code" data-key="info-copy" aria-label="Copy group code ${esc(g.code)}" title="Copy code">
            <b class="g-mono">${esc(g.code)}</b><span class="g-codecopy__hint">${icon("copy")}Copy</span>
          </button></dd></div>
      </dl>
    </section>`;
  }

  function feedHTML(limit) {
    const items = data().activity.slice(0, limit);
    if (!items.length) return `<p class="g-faint g-small">Nothing yet.</p>`;
    return `<ul class="g-feed">${items.map((a) => {
      const pic = a.user_id ? avatar(a.user_id, "g-av--sm") : `<span class="g-sys">${icon("bolt")}</span>`;
      return `<li>${pic}<span>${esc(a.text)}</span><time>${timeAgo(a.at)}</time></li>`;
    }).join("")}</ul>`;
  }

  /* ---------- Draft ---------- */
  // Skip Turn asks once more in place (no browser pop-up), so a stray tap never skips.
  function skipControlHTML(where = "clock") {
    const off = state.busy || secondsLeft() <= 0 ? "disabled" : "";
    if (state.confirmSkip) {
      return `<span class="g-skipq" role="group" aria-label="Confirm skipping your turn"><span>Skip your turn? No bet, no credits.</span>
        <button class="g-mini g-mini--danger" type="button" data-action="skip-yes" data-turn="skip-yes" data-key="skip-yes-${where}" ${off}>Yes, skip</button>
        <button class="g-mini" type="button" data-action="skip-no" data-turn="skip-no" data-key="skip-no-${where}">Keep picking</button></span>`;
    }
    return `<button class="g-mini g-mini--skip" type="button" data-action="skip" data-turn="skip" data-key="skip${where === "clock" ? "" : `-${where}`}" ${off}>${icon("skip")}Skip Turn</button>`;
  }

  function draftClockHTML() {
    const d = draft();
    if (!draftActive()) return statusHTML();
    const n = d.current_pick;
    const who = d.current_user_id;
    const next = upcomingPickers(3);
    const note = secondsLeft() <= 0 ? `<span class="g-expired">${icon("clock")}Time's up · turn skipped</span>` : "";
    const ctl = d.your_turn ? skipControlHTML() : "";
    return `
      <section class="g-clock ${clockStateClass()}" data-clock-root aria-live="polite">
        <div class="g-clock__meta"><span class="g-eyebrow">Snake draft · ${esc(d.game.away_abbr)} @ ${esc(d.game.home_abbr)}</span><div class="g-rp">Round ${roundOf(n)} · Pick ${n} of ${d.total_picks}</div><p>${next.length ? `Up next: ${next.map(esc).join(" → ")}` : "Final pick of the draft"}</p></div>
        <div class="g-clock__who"><span class="g-otc"><i></i>${turnLabel()}</span>
          <div class="g-clock__name">${avatar(who, "g-av--xl")}<b>${esc(nameOf(who))}</b></div>
          ${note}</div>
        <div class="g-clock__right">${ringHTML(104)}
          <div class="g-clock__ctl">${ctl}<span class="g-mini">${d.pick_seconds}s per pick</span>${isOwner() ? `<button class="g-mini" type="button" data-action="end-draft">End draft</button>` : ""}</div>
        </div>
      </section>`;
  }

  function cellText(pk) {
    if (pk.kind === "skip") return { pl: pk.skip_reason === "expired" ? "TIME EXPIRED" : pk.skip_reason === "left" ? "LEFT" : "SKIPPED", pk: "No pick" };
    if (pk.kind === "moneyline") return { pl: pk.team_abbr, pk: `ML ${fmtOdds(pk.odds)} · ${fmtCredits(pk.wager)}` };
    const lastName = String(pk.player_name).split(" ").slice(1).join(" ") || pk.player_name;
    return { pl: lastName, pk: `${sideName(pk.side).charAt(0)} ${pk.line} ${marketInfo(pk.market).short} · ${fmtCredits(pk.wager)}` };
  }

  // A made pick, drawn like a pick in Your Predictions: headshot, name, the market and line with Over/Under,
  // credits, the progress bar toward the line and the game's state. Falls back to plain text if that page's
  // pieces aren't loaded.
  function pickCardHTML(pk, d, tag = "") {
    const P = window.BluffPickCard;
    if (!P) { const t = cellText(pk); return `${tag}<span class="g-cell__pl">${esc(t.pl)}</span><span class="g-cell__pk">${esc(t.pk)}</span>`; }
    const leg = { ...pk, game: pk.game || `${d.game.away_abbr} @ ${d.game.home_abbr}`, game_start: pk.game_start || d.game.start };
    const ml = pk.kind === "moneyline";
    const teamName = ml ? (pk.team_abbr === d.game.home_abbr ? d.game.home_name : pk.team_abbr === d.game.away_abbr ? d.game.away_name : "") || pk.team_abbr : "";
    const side = ml ? `<span class="g-pick__side is-ml">To win</span>`
      : `<span class="g-pick__side is-${pk.side === "under" ? "under" : "over"}">${P.sideMark[pk.side === "under" ? "under" : "over"]}${pk.side === "under" ? "Under" : "Over"}</span>`;
    const bet = ml ? `Moneyline ${esc(P.odds(pk.odds))}` : `<b>${esc(String(pk.line))}</b> ${esc(marketInfo(pk.market).short || "")} · ${esc(P.odds(pk.odds))}`;
    const chip = pk.status === "won" ? `<span class="sk-chip is-won">✓ Won</span>`
      : pk.status === "lost" ? `<span class="sk-chip is-lost">✕ Lost</span>`
      : pk.status === "push" ? `<span class="sk-chip">Push</span>`
      : pk.status === "void" ? `<span class="sk-chip">No action</span>`
      : leg.game_state === "live" ? `<span class="sk-chip is-live"><i></i>${esc(P.periodText(leg))}</span>`
      : leg.game_state === "final" ? `<span class="sk-chip">Final</span>`
      : `<span class="sk-chip">Open</span>`;
    const money = pk.status === "won" ? `Won <b>+${fmtCredits((pk.payout || 0) - pk.wager)}</b>`
      : pk.status === "push" || pk.status === "void" ? `${fmtCredits(pk.wager)} returned`
      : pk.status === "lost" ? `Lost ${fmtCredits(pk.wager)}`
      : `To win <b>${fmtCredits(profitFor(pk.wager, pk.odds))}</b>`;
    const what = P.legWhat(leg).replace(/<[^>]+>/g, "");
    return `<div class="g-cell__top">${tag}${chip}</div>
      <div class="g-pick" title="${esc(what)}">
        ${P.legPic(leg)}
        <span class="g-pick__body">
          <b class="g-pick__name">${esc(ml ? teamName : pk.player_name)}</b>
          <span class="g-pick__bet">${side}<span>${bet}</span></span>
        </span>
      </div>
      ${P.progressHTML(leg, { compact: true })}
      <small class="g-pick__sub"><span>${fmtCredits(pk.wager)} credits</span><span>${money}</span></small>`;
  }

  function boardHTML() {
    const d = draft();
    if (!d) return "";
    const len = d.order.length;
    const head = `<div class="g-board__row"><div class="g-board__lab"><span>DRAFT BOARD</span></div>${d.order.map((o, i) => `<div class="g-board__hd">${avatarFor(o.user_id, o.username, "g-av--sm")}${esc(o.username)}<small>#${i + 1}</small></div>`).join("")}</div>`;
    let rows = "";
    for (let r = 1; r <= d.rounds; r++) {
      const forward = r % 2 === 1;
      const first = (r - 1) * len + 1;
      rows += `<div class="g-board__row"><div class="g-board__lab"><b>RD ${r}</b><span>${forward ? "→" : "←"} ${first}–${first + len - 1}</span></div>`;
      d.order.forEach((o, col) => {
        const n = (r - 1) * len + (forward ? col + 1 : len - col);
        const pk = pickByNumber(n);
        const tag = `<span class="no">${r}.${((n - 1) % len) + 1} · #${n}</span>`;
        if (pk && pk.kind !== "skip") {
          rows += `<div class="g-cell g-cell--pick is-${esc(pk.status || "pending")}${n === freshPick ? " is-fresh" : ""}">${pickCardHTML(pk, d, tag)}</div>`;
        } else if (pk) {
          const t = cellText(pk);
          rows += `<div class="g-cell is-skip${n === freshPick ? " is-fresh" : ""}">${tag}<span class="g-cell__pl">${esc(t.pl)}</span><span class="g-cell__pk">${esc(t.pk)}</span></div>`;
        } else if (draftActive() && n === d.current_pick) {
          rows += `<div class="g-cell is-now">${tag}<span class="g-cell__pl">${secondsLeft() <= 0 ? "TIME EXPIRED" : "ON THE CLOCK"}</span><span class="g-cell__pk">${esc(o.username)}</span></div>`;
        } else {
          rows += `<div class="g-cell is-next">${tag}<span class="g-cell__pl">${draftActive() ? "Upcoming" : "—"}</span></div>`;
        }
      });
      rows += "</div>";
    }
    return `<div class="g-boardwrap"><div class="g-board" style="--cols:${len}" role="table" aria-label="Snake draft board">${head}${rows}</div></div>`;
  }

  function wagerHTML(sel) {
    const wager = currentWager();
    const lim = limits();
    const balance = data().you.balance;
    const toWin = profitFor(wager, sel.odds);
    const chips = [50, 100, 250, 500, 1000].filter((v) => v >= lim.min_bet && v <= lim.max_bet)
      .map((v) => `<button class="g-chip" type="button" data-action="wager" data-amount="${v}" ${v > balance ? "disabled" : ""} aria-pressed="${wager === v}">${v}</button>`).join("");
    const problem = wagerProblem(wager);
    return `<div class="g-wager">
      <label class="g-wager__field"><span>Wager</span><input type="number" inputmode="numeric" min="${lim.min_bet}" max="${Math.min(lim.max_bet, balance)}" step="1" value="${wager}" data-key="wager" aria-describedby="g-wager-note"></label>
      <div class="g-wager__chips">${chips}<button class="g-chip" type="button" data-action="wager" data-amount="max" ${balance < lim.min_bet ? "disabled" : ""}>Max</button></div>
      <p class="g-wager__note" id="g-wager-note">${problem ? `<span class="loss">${esc(problem)}</span>` : `To win <b data-towin>${fmtCredits(toWin)}</b> · returns ${fmtCredits(wager + toWin)}`} · Balance ${fmtCredits(balance)}</p>
    </div>`;
  }

  function slipHTML(context) {
    const d = draft();
    if (!draftActive()) {
      if (!d) return `<div class="g-slip g-slip--hint">Lines are shown for browsing. Picks open when the leader begins a draft.</div>`;
      return `<div class="g-slip g-slip--hint">The draft is over. Lines are shown for browsing only.</div>`;
    }
    const gameRef = `<a class="g-linkbtn" href="${groupHash(`game/${encodeURIComponent(d.game.espn_game_id)}`)}">${esc(d.game.away_abbr)} @ ${esc(d.game.home_abbr)}</a>`;
    if (!d.your_turn) {
      const sel = state.selection;
      const mineNext = youId() ? nextPickFor(youId()) : null;
      if (sel && canPreselect()) {
        const label = sel.kind === "moneyline"
          ? `<b>${esc(sel.team_name)} · <em>TO WIN</em> · ${fmtOdds(sel.odds)}</b>`
          : `<b>${esc(sel.player_name)} · <em>${sel.side.toUpperCase()} ${esc(sel.line)} ${marketInfo(sel.market).label}</em> · ${fmtOdds(sel.odds)}</b>`;
        const pic = sel.kind === "moneyline" ? `<img class="g-slip__logo" src="${logo(sel.team_abbr)}" alt="">` : headshot(sel, true);
        return `<div class="g-slip g-slip--bet g-slip--pre" role="region" aria-label="Preselect a pick">${pic}
          <div class="g-slip__txt"><span class="g-pre__tag">Preselect · pick ${mineNext}</span>${label}<p>Goes in automatically when your turn comes, if nobody takes it first and the line holds.</p>${wagerHTML(sel)}</div>
          <div class="g-slip__btns"><button class="btn btn--ghost" type="button" data-action="cancel" data-key="cancel">Cancel</button><button class="btn btn--accent" type="button" data-action="confirm" data-key="preselect" ${canPreselect() && !wagerProblem(currentWager()) ? "" : "disabled"}>${icon("check")}${state.busy ? "Saving..." : d.your_preselect ? "Replace preselection" : "Preselect pick"}</button></div></div>`;
      }
      const pre = d.your_preselect;
      if (pre) {
        const status = pre.available
          ? `<span class="g-pre__ok">${icon("check")}Still available</span>`
          : `<span class="g-pre__bad">Not available: ${esc(pre.reason || "taken")}. Choose another, or pick on your turn.</span>`;
        return `<div class="g-slip g-slip--pre${pre.available ? "" : " is-gone"}" role="status" aria-label="Your preselected pick">
          <div class="g-slip__txt"><span class="g-pre__tag">Preselected for pick ${mineNext ?? "—"}</span><b>${esc(pre.label)} · ${fmtOdds(pre.odds)}</b><p>${fmtCredits(pre.wager)} credits · ${esc(nameOf(d.current_user_id))} is picking now</p>${status}</div>
          <div class="g-slip__btns"><button class="btn btn--ghost" type="button" data-action="clear-preselect" data-key="clear-preselect">Clear</button></div></div>`;
      }
      const tip = canPreselect() && (context !== "game" || state.gameId === d.game.espn_game_id)
        ? " You can choose your next pick now: it goes in automatically when your turn comes."
        : context === "game" && state.gameId !== d.game.espn_game_id ? ` This draft is for ${gameRef}.` : " Taken picks lock for everyone as they happen.";
      return `<div class="g-slip g-slip--hint">${esc(nameOf(d.current_user_id))} is picking.${tip}</div>`;
    }
    if (secondsLeft() <= 0) return `<div class="g-slip g-slip--hint">Time's up. Your turn was skipped with no penalty.</div>`;

    const sel = state.selection;
    if (sel) {
      const label = sel.kind === "moneyline"
        ? `<b>${esc(sel.team_name)} · <em>TO WIN</em> · ${fmtOdds(sel.odds)}</b>`
        : `<b>${esc(sel.player_name)} · <em>${sel.side.toUpperCase()} ${esc(sel.line)} ${marketInfo(sel.market).label}</em> · ${fmtOdds(sel.odds)}</b>`;
      const pic = sel.kind === "moneyline" ? `<img class="g-slip__logo" src="${logo(sel.team_abbr)}" alt="">` : headshot(sel, true);
      return `<div class="g-slip g-slip--bet" role="region" aria-label="Pick slip">${pic}
        <div class="g-slip__txt">${label}<p>${sel.kind === "moneyline" ? "Moneyline" : esc(sel.team_abbr || "")} · Pick ${d.current_pick} · Listed odds</p>${wagerHTML(sel)}</div>
        <div class="g-slip__btns"><button class="btn btn--ghost" type="button" data-action="cancel" data-key="cancel">Cancel</button><button class="btn btn--accent" type="button" data-action="confirm" data-key="confirm" ${canPick() && !wagerProblem(currentWager()) ? "" : "disabled"}>${icon("check")}${state.busy ? "Placing..." : "Confirm pick"}</button></div></div>`;
    }
    if (context === "game" && state.gameId !== d.game.espn_game_id) return `<div class="g-slip g-slip--hint">You're up, but this draft is for ${gameRef}. Open it to make your pick.</div>`;
    if (context === "game") return `<div class="g-slip g-slip--hint">You're up. Choose a team to win, or a player stat and Over or Under, then set your wager.</div>`;
    return `<div class="g-slip g-slip--hint">You're up. Open ${gameRef} to choose your pick.</div>`;
  }

  function draftHTML() {
    const d = draft();
    const order = d ? d.order.map((o, i) => {
      const made = d.picks.filter((p) => p.user_id === o.user_id && p.kind !== "skip").length;
      const nxt = nextPickFor(o.user_id);
      const isNow = draftActive() && d.current_user_id === o.user_id;
      let note;
      if (isNow) note = secondsLeft() <= 0 ? "Time expired" : "On the clock";
      else if (nxt === null) note = `Done · ${made} of ${d.rounds}`;
      else if (nxt === d.current_pick + 1) note = `Next · pick ${nxt}`;
      else note = `Pick ${nxt}`;
      const you = o.user_id === youId() ? ` <span class="you">· You</span>` : "";
      const online = member(o.user_id) && member(o.user_id).online ? `<i class="g-online" title="Online"></i>` : "";
      return `<li class="${isNow ? "is-now" : nxt === null ? "is-dim" : ""}"><span class="pos">${i + 1}</span>${avatarFor(o.user_id, o.username)}
        <span class="nm">${esc(o.username)}${you}${online}<small>${note}</small></span><span class="g-faint" style="font-size:12px">${made}/${d.rounds}</span></li>`;
    }).join("") : `<li class="g-faint">The order is drawn at random when the draft begins.</li>`;

    const hist = d && d.picks.length
      ? d.picks.slice().reverse().map((pk) => `<li>
          <span class="no">#${pk.n}</span>
          <span>${esc(pickLabel(pk))}${pk.kind === "prop" ? ` <span class="g-muted">${esc(pk.team_abbr || "")}</span>` : ""}<br>
            <span class="who">${esc(pk.username)}${pk.kind !== "skip" ? ` · ${fmtCredits(pk.wager)} credits` : ""}</span></span>
          <span class="odds">${pk.kind === "skip" ? "—" : fmtOdds(pk.odds)}${resultTag(pk)}</span>
        </li>`).join("")
      : `<li class="g-faint">No picks yet.</li>`;

    const games = d ? [findGame(d.game.espn_game_id)].filter(Boolean) : undefined;
    const lim = limits();
    return `
      ${draftClockHTML()}
      ${boardHTML()}
      <div class="g-draft">
        <div>
          ${draftActive()
            ? `<div class="g-sectionhead"><div><h2 class="block__title">Make a pick</h2><p class="g-muted g-small">Wager ${fmtCredits(lim.min_bet)}–${fmtCredits(lim.max_bet)} credits per pick · Each outcome can be claimed by one member</p></div></div>
               ${slipHTML("draft")}
               ${gamesGridHTML(games)}`
            : !enoughMembers()
              ? `<div class="g-sectionhead"><div><h2 class="block__title">Upcoming NBA games</h2></div></div>
               ${needFriendsHTML()}
               ${gamesGridHTML(getDisplayGames(8), false)}`
              : `<div class="g-sectionhead"><div><h2 class="block__title">${isOwner() ? "Choose a game for the next draft" : "Upcoming NBA games"}</h2><p class="g-muted g-small">${isOwner() ? "Select a game to schedule it. Picks open four hours before tipoff." : "The leader chooses the game for the next draft."}</p></div>
                 ${isOwner() ? `<button class="g-mini g-mini--clear" type="button" data-action="clear-draft-games" data-key="clear-selections" ${schedule() && !state.busy ? "" : "disabled"} title="${schedule() ? "Remove the game selected for the next draft" : "No game is selected"}">${icon("trash")}Clear Selections</button>` : ""}</div>
               ${gamesGridHTML(getDisplayGames(8), isOwner())}`}
        </div>
        <aside class="g-col g-col--tight">
          <section class="g-panel"><div class="g-panel__head g-panel__head--stack"><h2 class="g-panel__title">Draft order</h2><span class="g-snake">${icon("snake")}Snake · reverses each round</span></div><ol class="g-order">${order}</ol></section>
          <section class="g-panel"><div class="g-panel__head"><h2 class="g-panel__title">Pick history</h2><span class="g-faint" style="font-size:12px">${d ? d.picks.length : 0} pick${d && d.picks.length === 1 ? "" : "s"}</span></div><ol class="g-hist">${hist}</ol></section>
        </aside>
      </div>`;
  }

  /* ---------- Game: player predictions and moneyline ---------- */
  function draftBarHTML() {
    const d = draft();
    if (!draftActive()) {
      return `<div class="g-dbar is-done"><span class="g-otc"><i></i>${d ? "Draft complete" : "No draft running"}</span><span class="g-muted g-small">${d ? "Picks are locked." : "Lines are for browsing until the leader begins a draft."}</span><button class="g-linkbtn" type="button" data-action="tab" data-tab="${d ? "draft" : "overview"}">${d ? "Draft board" : "Overview"}</button></div>`;
    }
    const n = d.current_pick;
    return `<div class="g-dbar ${clockStateClass()}" data-clock-root>
      ${avatar(d.current_user_id)}
      <span class="g-dbar__who"><span class="g-otc"><i></i>${turnLabel()}</span><b>${esc(nameOf(d.current_user_id))}</b></span>
      <span class="g-dbar__meta g-muted g-small">Round ${roundOf(n)} · Pick ${n} of ${d.total_picks}</span>
      <button class="g-linkbtn" type="button" data-action="tab" data-tab="draft">Draft board</button>
      ${ringHTML(48)}
    </div>`;
  }

  function matchHeaderHTML(gm) {
    const live = isLiveGame(gm);
    const win = pickWindow(gm);
    const windowState = pickWindowState(gm);
    const windowText = windowState === "open" ? `Picks close ${formatMoment(win.closes)}` : windowState === "upcoming" ? `Picks open ${formatMoment(win.opens)}` : "Picks closed";
    const team = (abbr, name, score, home) => `<div class="g-match__team${home ? " g-match__team--home" : ""}">
        <img src="${logo(abbr)}" alt=""><span><b>${esc(abbr)}</b><small>${esc(name)}</small></span>
        ${live ? `<strong class="g-match__score">${score}</strong>` : ""}</div>`;
    return `<section class="g-match" aria-label="${esc(gm.awayName)} at ${esc(gm.homeName)}">
      <div class="g-match__teams">${team(gm.away, gm.awayName, gm.awayScore, false)}<span class="g-match__at" aria-hidden="true">@</span>${team(gm.home, gm.homeName, gm.homeScore, true)}</div>
      <div class="g-match__meta"><span class="g-game__time">${esc(formatGameTime(gm))}</span><span class="g-tag${live ? " g-tag--live" : ""}">${gameStatusLabel(gm)}</span><span class="g-muted g-small">${esc(windowText)}</span></div>
    </section>`;
  }

  function moneylineHTML(gm) {
    const options = gameMoneyline(gm.id);
    if (!options.length) return "";
    const pickable = canChoose() && isDraftGame(gm.id);
    const order = [gm.away, gm.home];
    const buttons = order.map((abbr) => {
      const o = options.find((m) => m.team_abbr === abbr);
      if (!o) return "";
      const claim = claimFor(mlKey(abbr));
      const sel = state.selection && state.selection.kind === "moneyline" && state.selection.team_abbr === abbr;
      const name = abbr === gm.home ? gm.homeName : gm.awayName;
      const preHere = !claim && preselectKey(draft() && draft().your_preselect) === mlKey(abbr);
      return `<button class="g-ml${claim ? " is-claimed" : ""}${preHere ? " is-pre" : ""}" type="button" data-action="ml" data-team="${esc(abbr)}" data-key="ml-${esc(abbr)}" aria-pressed="${Boolean(sel)}" ${pickable && !claim ? "" : "disabled"} aria-label="${esc(name)} to win, odds ${fmtOdds(o.odds)}${claim ? `, taken by ${esc(claim.username)}` : ""}">
        <img src="${logo(abbr)}" alt=""><span class="g-ml__team"><b>${esc(abbr)}</b><small>${preHere ? "Your preselection" : esc(name)}</small></span>
        ${claim ? `<span class="g-ml__taken">${avatarFor(claim.user_id, claim.username, "g-av--sm")}${esc(claim.username)}</span>` : `<b class="g-ml__odds">${fmtOdds(o.odds)}</b>`}
      </button>`;
    }).join("");
    return `<section class="g-mlwrap" aria-label="Game winner"><div class="g-sectionhead"><div><h2 class="block__title">Game winner</h2><p class="g-muted g-small">Moneyline · one member per team</p></div></div><div class="g-mls">${buttons}</div></section>`;
  }

  function teamSwitchHTML(teams, selected, gameId) {
    const buttons = teams.map((t) => {
      const preview = !propsGame(gameId) && previewFor(gameId);
      const pool = propsGame(gameId) ? gamePlayers(gameId) : preview && preview.players ? preview.players : [];
      const count = pool.filter((p) => p.team_abbr === t.abbr).length;
      return `<button class="g-teambtn" type="button" data-action="team" data-team="${esc(t.abbr)}" data-key="team-${esc(t.abbr)}" aria-pressed="${t.abbr === selected}">
        <img src="${logo(t.abbr)}" alt=""><span class="g-teambtn__name">${esc(t.name)}</span><small>${count ? `${count} player${count === 1 ? "" : "s"}` : esc(t.abbr)}</small></button>`;
    }).join("");
    return `<div class="g-teamswitch" role="group" aria-label="Choose a team">${buttons}</div>`;
  }

  // Before lines open: the player is shown, every betting control is disabled.
  function lockedCardHTML(player, opensText) {
    const allowed = state && state.data && Array.isArray(state.data.markets) ? state.data.markets : MARKETS.map((m) => m.key);
    const markets = MARKETS.filter((m) => allowed.includes(m.key));
    const sub = [player.team_abbr, player.position, player.role ? cap(String(player.role)) : ""].filter(Boolean).map(esc).join(" · ");
    const stats = markets.map((m) => `<button class="g-stat is-na" type="button" disabled aria-label="${m.label}, not available until lines open">${m.short}</button>`).join("");
    const side = (s) => `<button class="g-side g-side--${s} is-locked" type="button" disabled aria-label="${s === "over" ? "Over" : "Under"}, not available until lines open"><span><i aria-hidden="true">${s === "over" ? "▲" : "▼"}</i>${s.toUpperCase()}</span><b>—</b></button>`;
    return `<article class="g-pcard is-locked" data-player-id="${esc(playerKey(player))}" aria-label="${esc(player.player_name)}, lines not open yet">
      <div class="g-pcard__head">${headshot(player)}
        <div class="g-pcard__who"><span class="g-pcard__name">${esc(player.player_name || "Unknown player")}</span><span class="g-pcard__sub">${sub}</span></div>
        <div class="g-pcard__line"><span>Lines</span><em>${esc(opensText)}</em></div></div>
      ${markets.length ? `<div class="g-stats" role="group" aria-label="Stats (not available yet)" style="--n:${markets.length}">${stats}</div>` : ""}
      <div class="g-sides" role="group" aria-label="Over or Under (not available yet)">${side("over")}${side("under")}</div>
    </article>`;
  }

  function playerCardHTML(gameId, player) {
    const key = playerKey(player);
    const markets = gameMarkets(gameId);
    const market = selectedMarket(player, gameId);
    const info = marketInfo(market);
    const pair = marketOutcomes(player, market);
    const anyLines = hasLines(player, gameId);
    const sel = state.selection;
    const selSide = sel && sel.kind === "prop" && String(sel.player_id) === key && sel.market === market ? sel.side : null;
    const pickable = canChoose() && isDraftGame(gameId);
    const sub = [player.team_abbr, player.position, player.role ? cap(String(player.role)) : ""].filter(Boolean).map(esc).join(" · ");
    const linesDiffer = pair && pair.over && pair.under && pair.over.line !== pair.under.line;

    const stats = markets.map((m) => {
      const available = Boolean(marketOutcomes(player, m.key));
      return `<button class="g-stat${available ? "" : " is-na"}" type="button" data-action="stat" data-player="${esc(key)}" data-market="${m.key}" data-key="stat-${esc(key)}-${m.key}" aria-pressed="${m.key === market}" aria-label="${m.label}${available ? "" : ", no line available"}" title="${m.label}${available ? "" : " · no line"}">${m.short}</button>`;
    }).join("");

    const line = pair ? `<span>${info.label}</span><b>${esc((pair.over || pair.under).line)}</b>` : `<span>${info.label}</span><em>${anyLines ? "No line" : "No lines yet"}</em>`;

    const side = (s) => {
      const o = pair && pair[s];
      const label = s === "over" ? "Over" : "Under";
      const claim = o ? claimFor(propKey(key, market, s)) : null;
      const disabled = !pickable || !o || !isNum(o.odds) || Boolean(claim);
      const aria = claim ? `${label} ${o.line} ${info.label}, taken by ${claim.username}` : o ? `${label} ${o.line} ${info.label}, odds ${fmtOdds(o.odds)}` : `${label}, no ${info.label.toLowerCase()} line`;
      const right = claim ? `<span class="g-side__taken">${avatarFor(claim.user_id, claim.username, "g-av--sm")}${esc(claim.username)}</span>` : `<b>${o ? fmtOdds(o.odds) : "—"}</b>`;
      const preHere = !claim && o && preselectKey(draft() && draft().your_preselect) === propKey(key, market, s);
      return `<button class="g-side g-side--${s}${claim ? " is-claimed" : ""}${preHere ? " is-pre" : ""}" title="${preHere ? "Your preselected pick" : ""}" type="button" data-action="side" data-player="${esc(key)}" data-side="${s}" data-key="side-${esc(key)}-${s}" aria-pressed="${selSide === s}" aria-label="${esc(aria)}" ${disabled ? "disabled" : ""}><span><i aria-hidden="true">${s === "over" ? "▲" : "▼"}</i>${label.toUpperCase()}${linesDiffer && o ? ` ${esc(o.line)}` : ""}</span>${right}</button>`;
    };

    const note = !anyLines ? "No lines are available for this player right now." : !pair ? `No ${info.label.toLowerCase()} line right now.` : "";
    return `<article class="g-pcard${selSide ? " is-selected" : ""}${anyLines ? "" : " is-off"}" data-player-id="${esc(key)}">
      <div class="g-pcard__head">${headshot(player)}
        <div class="g-pcard__who"><span class="g-pcard__name">${esc(player.player_name || "Unknown player")}</span><span class="g-pcard__sub">${sub}</span></div>
        <div class="g-pcard__line">${line}</div></div>
      ${markets.length ? `<div class="g-stats" role="group" aria-label="Stat for ${esc(player.player_name || "player")}" style="--n:${markets.length}">${stats}</div>` : ""}
      <div class="g-sides" role="group" aria-label="Over or Under">${side("over")}${side("under")}</div>
      ${note ? `<p class="g-pcard__note">${esc(note)}</p>` : ""}
    </article>`;
  }

  function playersHTML(gm, abbr, teamName) {
    const game = propsGame(gm.id);
    if (!game) {
      if (!playerPropsLoaded) return playerPropsError ? `<div class="g-empty">Unable to load player lines right now. We'll try again shortly.</div>` : `<div class="g-empty">Loading lines...</div>`;
      const windowState = pickWindowState(gm);
      if (windowState === "closed") return `<div class="g-empty">Picks for this game are closed.</div>`;

      // Lines aren't open (or aren't posted yet): show the expected players, locked.
      const opens = pickWindow(gm).opens;
      const preview = previewFor(gm.id);
      const players = preview && Array.isArray(preview.players) ? preview.players.filter((p) => p.team_abbr === abbr) : [];
      let message;
      if (windowState === "upcoming") {
        const after = preview && preview.preview_available === false
          ? " Each team's eligible players appear on game day."
          : players.length ? " Until then, here are each team's expected eligible players." : "";
        message = `Lines for this game open at <b>${esc(formatMoment(opens))}</b>, four hours before tipoff.${after}`;
      } else {
        message = `Lines for this game aren't posted yet. Betting unlocks here as soon as they are; no need to refresh.`;
      }
      const opensText = windowState === "upcoming" ? `Open ${formatMoment(opens)}` : "Not posted";
      const grid = players.length
        ? `<div class="g-pgrid">${players.map((p) => lockedCardHTML(p, opensText)).join("")}</div>`
        : preview && preview.preview_available !== false && !preview.players.length
          ? `<div class="g-empty">${esc(teamName)}'s expected players aren't available yet.</div>`
          : "";
      return `<div class="g-lock" role="status">${icon("clock")}<p>${message}</p></div>${grid}`;
    }
    const players = game.players.filter((p) => p.team_abbr === abbr);
    if (!players.length) return `<div class="g-empty">No eligible ${esc(teamName)} players right now.</div>`;
    const withLines = players.filter((p) => hasLines(p, gm.id)).length;
    return `
      <p class="g-muted g-small g-pgrid__meta">${players.length} eligible player${players.length === 1 ? "" : "s"} · ${withLines} with lines${pickWindowState(gm) === "closed" ? " · Picks closed" : ""}</p>
      <div class="g-pgrid">${players.map((p) => playerCardHTML(gm.id, p)).join("")}</div>`;
  }

  function gameHTML() {
    const back = `<a class="g-back g-back--game" href="${groupHash("overview")}">${icon("chevron")}All games</a>`;
    const gm = findGame(state.gameId);
    if (!gm) {
      if (!gamesLoaded) return `${back}<div class="g-empty">Loading game...</div>`;
      return `${back}<div class="g-empty">This game isn't on the current schedule.</div>`;
    }
    const teams = [{ abbr: gm.away, name: gm.awayName }, { abbr: gm.home, name: gm.homeName }];
    const chosen = state.teamByGame[gm.id];
    const selected = teams.some((t) => t.abbr === chosen) ? chosen : teams[0].abbr;
    const selectedTeam = teams.find((t) => t.abbr === selected);
    return `
      ${back}
      ${matchHeaderHTML(gm)}
      ${draftSelectHTML(gm)}
      ${draftBarHTML()}
      ${slipHTML("game")}
      ${moneylineHTML(gm)}
      ${teamSwitchHTML(teams, selected, gm.id)}
      ${playersHTML(gm, selected, selectedTeam.name)}`;
  }

  /* ---------- Leaderboard ---------- */
  function leaderboardHTML() {
    const list = ranked();
    const winPct = (m) => (m.wins + m.losses ? (m.wins / (m.wins + m.losses)) * 100 : 0);
    const pod = (place) => {
      const m = list[place - 1];
      if (!m) return `<div class="g-pod g-pod--${place} is-empty"></div>`;
      return `<div class="g-pod g-pod--${place}">${rankBadge(m, true)}${avatarFor(m.user_id, m.username, "g-av--xl")}
        <p class="g-pod__name">${esc(m.username)}</p><p class="g-pod__net">${fmtNet(m.net)} <small>CR</small></p>
        <p class="g-pod__rec">${m.wins}–${m.losses} · ${winPct(m).toFixed(1)}%</p></div>`;
    };
    const rows = list.map((m, i) => `
      <tr class="${i === 0 ? "is-first" : ""}">
        <td class="rk">${rankBadge(m)}</td>
        <td><span class="g-who">${avatarFor(m.user_id, m.username)}${esc(m.username)}${m.user_id === youId() ? "<small>You</small>" : ""}</span></td>
        <td class="r net">${fmtNet(m.net)}</td><td class="r">${m.wins}</td><td class="r">${m.losses}</td>
        <td class="r"><span class="g-winbar"><i style="--w:${winPct(m).toFixed(0)}%"></i>${winPct(m).toFixed(1)}%</span></td>
        <td class="r">${m.pending ? `${m.pending} · ${fmtCredits(m.at_risk)}` : "—"}</td>
      </tr>`).join("");
    return `
      <div class="g-sectionhead" style="margin-bottom:var(--s-5)">
        <div><h2 class="block__title">Group standings</h2><p class="g-muted g-small">Ranked by net credits won and lost in this group · settled from final box scores</p></div>
      </div>
      <div class="g-podium">${pod(2)}${pod(1)}${pod(3)}</div>
      <div class="g-lbwrap"><table class="g-lb"><caption class="visually-hidden">Group leaderboard</caption>
        <thead><tr><th scope="col">Rank</th><th scope="col">Member</th><th scope="col" class="r">Net Credits</th><th scope="col" class="r">W</th><th scope="col" class="r">L</th><th scope="col" class="r">Win %</th><th scope="col" class="r">Pending</th></tr></thead>
        <tbody>${rows}</tbody></table></div>
      <p class="g-note">Winning bets earn credits based on the listed odds. If a player doesn't play, or the game is postponed, the wager is refunded.</p>`;
  }

  /* ---------- Members ---------- */
  function membersHTML() {
    const g = data();
    const rows = g.members.map((m) => `
      <li>${avatarFor(m.user_id, m.username, "g-av--lg")}
        <span class="nm">${m.user_id === youId() ? `${esc(m.username)}<small>You</small>` : `<a class="g-mlink" href="#users/${encodeURIComponent(m.user_id)}">${esc(m.username)}</a>${m.nickname ? `<small title="Only you see this nickname">@${esc(m.handle || "")}</small>` : ""}`}<span>${m.online ? `<i class="g-online"></i>Online` : "Offline"} · ${m.wins}–${m.losses}</span></span>
        <span class="g-role${m.role === "Owner" ? " g-role--owner" : ""}">${m.role === "Owner" ? "Leader" : "Member"}</span>
        <span class="g-muted g-small g-joined">${esc(fmtDate(m.joined_at))}</span>
        <span class="bal">${fmtNet(m.net)} <small>NET</small></span>
      </li>`).join("");
    return `
      <div class="g-mem">
        <section>
          <header class="block__head"><h2 class="block__title">Members</h2><span class="g-muted g-small">${g.members.length} of ${g.max_members} spots filled</span></header>
          <ul class="g-mlist"><li class="g-mlist__hd"><span></span><span>Member</span><span>Role</span><span>Joined</span><span style="text-align:right">Net</span></li>${rows}</ul>
        </section>
        <aside class="g-col g-col--tight">
          <section class="g-panel"><div class="g-panel__head"><h2 class="g-panel__title">Invite friends</h2></div>
            <button class="btn btn--accent g-invite-btn" type="button" data-invite-group="${esc(g.id)}" ${g.members.length >= g.max_members ? "disabled" : ""}><svg class="icon" aria-hidden="true"><use href="#i-plus"/></svg>Invite Friends</button>
            <p class="g-muted g-small" style="margin:var(--s-3) 0">They get an invitation in their Inbox and join only if they accept. Or share the code; anyone can join from Groups → Join a Group. Groups hold up to ${g.max_members} members.</p>
            <div class="g-code"><b>${esc(g.code)}</b><button class="btn btn--ghost" type="button" data-action="copy-code" data-key="copy">${icon("copy")}Copy</button></div>
          </section>
          <section class="g-panel"><div class="g-panel__head"><h2 class="g-panel__title">Group settings</h2></div>
            <div class="g-act">
              <span class="btn btn--ghost is-static">${icon("clock")}Draft clock<span class="g-faint">${limits().pick_seconds}s per pick</span></span>
              <span class="btn btn--ghost is-static">${icon("coin")}Wagers<span class="g-faint">${fmtCredits(limits().min_bet)}–${fmtCredits(limits().max_bet)}</span></span>
              <button class="btn btn--danger" type="button" data-action="leave">${icon("door")}Leave group</button>
            </div>
          </section>
        </aside>
      </div>`;
  }

  /* ---------- Render ---------- */
  function gateHTML() {
    const a = auth();
    if (!a || !a.signedIn) {
      return `<div class="g-missing"><a class="g-back" href="#groups">${icon("chevron")}Your Groups</a><h1 class="page-title">Log in to open this group</h1><p class="page-lede">Groups and drafts need a Bluff account.</p><div class="btn-row"><a class="btn btn--primary" href="#login" data-action="login">Log in</a></div></div>`;
    }
    if (!a.verified) {
      return `<div class="g-missing"><a class="g-back" href="#groups">${icon("chevron")}Your Groups</a><h1 class="page-title">Verify your email first</h1><p class="page-lede">Open the link we emailed to ${esc(a.user.email)}, then come back.</p><div class="btn-row"><a class="btn btn--primary" href="#account">Open my account</a></div></div>`;
    }
    return "";
  }

  function render() {
    const root = app();
    if (!mounted || !root || !state) return;

    const gate = gateHTML();
    if (gate) { root.innerHTML = gate; turnAlert.update(); return; }
    if (state.notFound) {
      root.innerHTML = `<div class="g-missing"><a class="g-back" href="#groups">${icon("chevron")}Your Groups</a><h1 class="page-title">Group not found</h1><p class="page-lede">This group doesn't exist, or you're not a member. Ask a member for the group code.</p></div>`;
      return;
    }
    if (!state.data) {
      root.innerHTML = `<a class="g-back" href="#groups">${icon("chevron")}Your Groups</a><div class="g-empty">${state.error ? esc(state.error) : "Loading group..."}</div>`;
      return;
    }

    const active = document.activeElement;
    const focusKey = active && root.contains(active) ? active.dataset.key : null;

    const panels = { overview: overviewHTML, draft: draftHTML, leaderboard: leaderboardHTML, members: membersHTML };
    const body = state.view === "game" ? gameHTML() : panels[state.tab]();
    const labelledBy = state.view === "game" ? "g-tab-overview" : `g-tab-${state.tab}`;
    root.innerHTML = `${headerHTML()}<div id="g-panel" role="tabpanel" aria-labelledby="${labelledBy}">${body}</div>`;
    freshPick = 0;
    document.title = `${data().name} — Bluff`;

    if (focusKey) {
      const el = root.querySelector(`[data-key="${focusKey}"]`);
      if (el && !el.disabled) el.focus({ preventScroll: true });
    }
    turnAlert.update(true);
  }

  function updateClocks() {
    const root = app();
    if (!mounted || !root || !draft()) return;
    const sec = secondsLeft();
    const total = draft().pick_seconds || 60;
    const c = 2 * Math.PI * 44;
    root.querySelectorAll("[data-clock]").forEach((el) => {
      const text = el.querySelector(".g-timer__text b");
      const progress = el.querySelector(".prog");
      const label = el.querySelector("[data-clock-label]");
      if (text) text.textContent = fmtClock(sec);
      if (progress) progress.setAttribute("stroke-dashoffset", (c * (1 - sec / total)).toFixed(1));
      if (label) label.textContent = clockLabel();
    });
    const cls = clockStateClass();
    root.querySelectorAll("[data-clock-root]").forEach((el) => {
      el.classList.remove("is-low", "is-expired");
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
    toastTimer = setTimeout(() => toastEl.classList.remove("is-on"), 3200);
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

  function copyCode() {
    const code = data().code;
    const done = () => toast(`Group code ${code} copied`);
    if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(code).then(done, () => toast(`Group code: ${code}`));
    else toast(`Group code: ${code}`);
  }

  async function scheduleGame(gameId) {
    const gm = findGame(gameId);
    const result = await act("/schedule", { espn_game_id: gameId }, null);
    if (result) {
      state.chosenGame = null;
      toast(gm ? `Draft scheduled for ${gm.away} @ ${gm.home}. Your group was notified.` : "Draft scheduled. Your group was notified.");
      render();
    }
  }

  async function leaveGroup() {
    if (!window.confirm(`Leave ${data().name}? Your bets stay active and still settle. You can rejoin with the code if there's room.`)) return;
    try {
      await auth().api(`/api/groups/${encodeURIComponent(state.groupId)}/leave`, { method: "POST" });
      toast(`You left ${data().name}.`);
      listState.loaded = false;
      live.close();
      location.hash = "#groups";
    } catch (error) {
      toast(error.message);
    }
  }

  /* =======================================================
     11. EVENTS
     ======================================================= */
  function setTab(tab) {
    if (!TABS.includes(tab)) return;
    state.view = "tab";
    state.gameId = null;
    state.tab = tab;
    state.menuOpen = false;
    state.chosenGame = null;
    history.replaceState(null, "", groupHash(tab));
    render();
    const tabs = app().querySelector(".g-tabs");
    if (tabs) {
      const top = tabs.getBoundingClientRect().top + window.scrollY - 80;
      if (window.scrollY > top) window.scrollTo({ top });
    }
  }

  document.addEventListener("click", (e) => {
    // Groups list page
    const listBtn = e.target.closest("[data-list]");
    if (listBtn && document.getElementById("groupsHome") && document.getElementById("groupsHome").contains(listBtn)) {
      const a = listBtn.dataset.list;
      if (a === "create" || a === "join") { listState.form = listState.form === a ? null : a; renderList(); }
      else if (a === "cancel") { listState.form = null; renderList(); }
      else if (a === "login" && auth()) { e.preventDefault(); auth().requireLogin("#groups"); }
      return;
    }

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
    else if (a === "ml") selectMoneyline(state.gameId, el.dataset.team);
    else if (a === "cancel") { state.selection = null; render(); }
    else if (a === "confirm") confirmSelection();
    else if (a === "wager") {
      const balance = data().you.balance;
      state.wager = el.dataset.amount === "max" ? Math.min(limits().max_bet, balance) : Number(el.dataset.amount);
      render();
    }
    else if (a === "rounds") { state.setup.rounds = Number(el.dataset.rounds); render(); }
    else if (a === "choose-game") { state.chosenGame = state.chosenGame === el.dataset.game ? null : el.dataset.game; render(); }
    else if (a === "schedule") scheduleGame(el.dataset.game);
    else if (a === "add-draft-game") {
      const other = schedule();
      const gm = findGame(el.dataset.game);
      if (!other || window.confirm(`Replace ${other.away_abbr} @ ${other.home_abbr} with ${gm ? `${gm.away} @ ${gm.home}` : "this game"} as the next draft's game?`)) scheduleGame(el.dataset.game);
    }
    else if (a === "remove-draft-game") {
      if (window.confirm("Remove this game from the next draft? No draft will be scheduled until you pick another game.")) act("/schedule", null, "Removed from the next draft.", "DELETE");
    }
    else if (a === "clear-draft-games") {
      const s = schedule();
      if (s && window.confirm(`Clear the selected game (${s.away_abbr} @ ${s.home_abbr})? This only changes the next draft. Running and past drafts aren't affected.`)) {
        state.chosenGame = null;
        act("/schedule", null, "Selections cleared.", "DELETE");
      }
    }
    else if (a === "participate") {
      const joining = el.dataset.in === "1";
      if (joining || window.confirm("Sit out this draft? You stay in the group and can join future drafts. You can change your mind until the draft begins.")) {
        act("/schedule/participation", { participating: joining }, joining ? "You're back in this draft." : "You're sitting this draft out.");
      }
    }
    else if (a === "skip") { state.confirmSkip = true; render(); turnAlert.update(true); }
    else if (a === "skip-no") { state.confirmSkip = false; render(); turnAlert.update(true); }
    else if (a === "skip-yes") skipMyTurn();
    else if (a === "clear-preselect") act("/drafts/current/preselect", null, "Preselection cleared.", "DELETE");
    else if (a === "end-draft") {
      if (window.confirm("End the draft for everyone? Bets already placed stay active.")) act("/drafts/current/end", {}, "Draft ended.");
    }
    else if (a === "copy-code") { state.menuOpen = false; render(); copyCode(); }
    else if (a === "leave") { state.menuOpen = false; render(); leaveGroup(); }
    else if (a === "login") { e.preventDefault(); auth().requireLogin(location.hash); }
  });

  document.addEventListener("input", (e) => {
    if (!mounted || !state || e.target.dataset.key !== "wager") return;
    const value = e.target.value.trim();
    state.wager = /^\d+$/.test(value) ? Number(value) : NaN;
    // Update the payout text and button without redrawing the input.
    const sel = state.selection;
    const note = app().querySelector("#g-wager-note");
    const problem = wagerProblem(state.wager);
    if (note && sel) {
      const toWin = profitFor(state.wager, sel.odds);
      note.innerHTML = `${problem ? `<span class="loss">${esc(problem)}</span>` : `To win <b data-towin>${fmtCredits(toWin)}</b> · returns ${fmtCredits(state.wager + toWin)}`} · Balance ${fmtCredits(data().you.balance)}`;
    }
    const confirm = app().querySelector("[data-key='confirm']");
    if (confirm) confirm.disabled = Boolean(problem) || !canPick();
    app().querySelectorAll("[data-action='wager']").forEach((chip) => chip.setAttribute("aria-pressed", String(Number(chip.dataset.amount) === state.wager)));
  });

  document.addEventListener("submit", (e) => {
    const form = e.target;
    if (form.dataset.form === "create" || form.dataset.form === "join") {
      e.preventDefault();
      submitListForm(form);
    } else if (form.dataset.form === "begin" && mounted && state) {
      e.preventDefault();
      act("/drafts", { rounds: state.setup.rounds }, null).then((result) => {
        if (result) setTab("draft");
      });
    } else if (e.target.closest && e.target.closest("#groupApp") && mounted) {
      e.preventDefault();
    }
  });

  document.addEventListener("keydown", (e) => {
    if (!mounted || !state) return;
    if (e.key === "Escape" && state.menuOpen) { state.menuOpen = false; render(); }
    if (e.key === "Enter" && e.target.dataset && e.target.dataset.key === "wager") { e.preventDefault(); confirmSelection(); }
    if ((e.key === "Enter" || e.key === " ") && e.target.dataset && e.target.dataset.action === "choose-game") {
      e.preventDefault();
      e.target.click();
    }
    if ((e.key === "ArrowRight" || e.key === "ArrowLeft") && e.target.classList && e.target.classList.contains("g-tab")) {
      const current = state.view === "game" ? "overview" : state.tab;
      const i = TABS.indexOf(current) + (e.key === "ArrowRight" ? 1 : -1);
      setTab(TABS[(i + TABS.length) % TABS.length]);
      app().querySelector(`#g-tab-${state.tab}`).focus();
    }
  });

  // Clock: the server's deadline is the truth; this only draws it.
  setInterval(() => {
    if (!state || !mounted || !state.data) return;
    updateClocks();
    turnAlert.update();
    const d = draft();
    if (d && d.status === "active" && secondsLeft() <= 0 && state.reloadForPick !== `${d.id}:${d.current_pick}`) {
      // The server skips the turn within a second; fetch the new state.
      state.reloadForPick = `${d.id}:${d.current_pick}`;
      state.selection = null;
      render();
      setTimeout(loadGroup, 1200);
    }
  }, 100);

  // Watch the open game and the scheduled game: when the 4-hour window opens,
  // fetch the lines and redraw, so betting unlocks without a refresh.
  function watchWindows() {
    if (!mounted || !state || document.hidden) return;
    const ids = new Set();
    if (state.view === "game" && state.gameId) ids.add(String(state.gameId));
    if (schedule()) ids.add(String(schedule().espn_game_id));
    let redraw = false;
    ids.forEach((id) => {
      const gm = findGame(id);
      if (!gm) return;
      const now = pickWindowState(gm);
      const before = state.windows[id];
      state.windows[id] = now;
      if (before && before !== now) {
        redraw = true;
        if (now === "open") { state.openedAt[id] = Date.now(); fetchPlayerProps(true); previewByGameId.delete(id); }
      }
      // Open but no lines yet: the browser and server clocks can differ by a
      // moment, so check every 8 seconds right after opening, then every minute.
      // (These hit Bluff's cached copy of the lines, not PropLine.)
      const justOpened = state.openedAt[id] && Date.now() - state.openedAt[id] < 120000;
      const retryMs = justOpened ? 8000 : 60000;
      if (now === "open" && !propsGame(id) && !playerPropsRequest && Date.now() - playerPropsLastUpdated > retryMs) fetchPlayerProps(true);
    });
    if (redraw) render();
  }
  setInterval(watchWindows, 1000);
  document.addEventListener("visibilitychange", watchWindows);

  // Polling backs up the WebSocket (and replaces it if the socket can't connect).
  setInterval(() => {
    if (!mounted || !state || document.hidden) return;
    const every = live.open() ? CONFIG.pollWithSocketMs : CONFIG.pollWithoutSocketMs;
    if (Date.now() - state.lastLoad >= every) loadGroup();
  }, 1000);

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && mounted && state) {
      loadGroup();
      if (!live.open()) live.connect(state.groupId);
    }
  });

  setInterval(() => {
    if (mounted && (!gamesLastUpdated || Date.now() - gamesLastUpdated >= CONFIG.gamesRefreshSeconds * 1000)) fetchGames();
  }, CONFIG.gamesRefreshSeconds * 1000);

  setInterval(() => { if (mounted) fetchPlayerProps(); }, 60 * 1000);

  /* =======================================================
     12. ROUTING (#groups, #groups/<id>[/<tab>], #groups/<id>/game/<gameId>)
     ======================================================= */
  function isHomeRoute() {
    const h = (location.hash || "").slice(1);
    return h === "" || h === "home";
  }

  function parseHash() {
    const parts = (location.hash || "").slice(1).split("/");
    if (parts[0] !== "groups") return null;
    if (!parts[1]) return { list: true };
    const groupId = decodeURIComponent(parts[1]);
    if (parts[2] === "game" && parts[3]) return { groupId, view: "game", tab: "overview", gameId: decodeURIComponent(parts[3]) };
    return { groupId, view: "tab", tab: TABS.includes(parts[2]) ? parts[2] : "overview", gameId: null };
  }

  function onRoute() {
    const route = parseHash();
    const root = app();

    if (!route || route.list) {
      mounted = false;
      live.close();
      turnAlert.update();
      if (route && route.list) {
        renderList();
        loadList();
      } else if (isHomeRoute()) {
        renderHomeGroup();
        if (!listState.loaded || !listState.loadedAt || Date.now() - listState.loadedAt > 15000) loadList();
      }
      return;
    }
    if (!root) return;

    if (!state || state.groupId !== route.groupId) {
      createState(route.groupId);
      live.close();
    }
    if (state.view === "game" && route.view !== "game") state.selection = null;
    state.view = route.view;
    state.tab = route.tab;
    state.gameId = route.gameId;
    state.menuOpen = false;
    mounted = true;

    render();

    if (auth() && auth().verified) {
      loadGroup();
      live.connect(route.groupId);
    }
    if (!gamesLoaded || !gamesLastUpdated || Date.now() - gamesLastUpdated >= CONFIG.gamesRefreshSeconds * 1000) fetchGames();
    fetchPlayerProps();
  }

  window.addEventListener("hashchange", onRoute);
  window.addEventListener("bluff:auth", () => {
    listState.loaded = false;
    listState.loadedAt = 0;
    if (!(auth() && auth().signedIn)) { live.close(); if (state) state.data = null; }
    onRoute();
  });
  onRoute();
})();
