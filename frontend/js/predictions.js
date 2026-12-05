/* Bluff — Predictions tab: solo bets.
 *
 * No group, no draft order, no turns. Browse a game's lines, add as many
 * picks as you like to the slip, set a wager on each, review, and place them
 * together. The server checks every pick again (lines, odds, the pick window,
 * wager limits, balance, duplicates) and places the slip all-or-nothing.
 *
 * Data: /api/games and /api/player-props are both served from Bluff's
 * backend caches; this page never reaches a sportsbook or ESPN directly.
 */
(function () {
  "use strict";

  const root = document.getElementById("predictionsRoot");
  if (!root) return;

  const auth = () => window.BluffAuth;
  const API_BASE = () => (window.BluffAuth && window.BluffAuth.API_BASE) || "";

  const MARKETS = [
    { key: "player_points", label: "Points", short: "PTS" },
    { key: "player_rebounds", label: "Rebounds", short: "REB" },
    { key: "player_assists", label: "Assists", short: "AST" },
    { key: "player_steals", label: "Steals", short: "STL" },
    { key: "player_blocks", label: "Blocks", short: "BLK" }
  ];
  const MARKET = Object.fromEntries(MARKETS.map((m) => [m.key, m]));
  const OPENS_MS = 4 * 3600 * 1000;
  const CLOSES_MS = 3 * 60 * 1000;
  const QUICK = [50, 100, 250, 500];

  const st = {
    games: [],
    gamesLoaded: false,
    props: new Map(),
    propsLoaded: false,
    propsError: "",
    gameId: null,
    team: "all",
    query: "",
    slip: [],
    reviewing: false,
    busy: false,
    message: null,           // { tone: "ok" | "error", text }
    mine: null,              // { open, settled, summary, limits }
    mineTab: "open",
    limits: { min_bet: 50, max_bet: 10000, max_slip: 20 }
  };

  let timer = null;
  let active = false;

  /* ---------- Formatting ---------- */
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const cr = (n) => Number(n || 0).toLocaleString();
  const isNum = (n) => typeof n === "number" && Number.isFinite(n);
  const odds = (n) => (isNum(n) ? (n > 0 ? `+${n}` : `${n}`) : "—");
  const logo = (abbr) => `assets/logos/${(window.BluffTeamLogos || {})[abbr] || ""}`;
  const now = () => (auth() && auth().now ? auth().now() : Date.now());
  const nick = (name) => String(name || "").split(" ").slice(-1)[0];

  function lineText(value) {
    return String(Number(value).toFixed(2)).replace(/0+$/, "").replace(/\.$/, "");
  }

  function profit(wager, o) {
    wager = Math.floor(Number(wager) || 0);
    if (wager <= 0 || !isNum(o)) return 0;
    return o >= 100 ? Math.floor((wager * o) / 100) : Math.floor((wager * 100) / -o);
  }

  function timeLabel(game) {
    const d = new Date(game.start);
    const today = new Date(now());
    const sameDay = d.toDateString() === today.toDateString();
    const t = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    return sameDay ? t : `${d.toLocaleDateString([], { weekday: "short" })} ${t}`;
  }

  /* ---------- Games and lines ---------- */
  function normalizeGame(g) {
    return {
      id: String(g.id),
      start: Date.parse(g.scheduled_start),
      status: String(g.status_state || "").toLowerCase(),
      postponed: Boolean(g.postponed),
      home: g.home_abbreviation,
      away: g.visitor_abbreviation,
      homeName: g.home_team || g.home_abbreviation,
      awayName: g.visitor_team || g.visitor_abbreviation
    };
  }

  function windowState(game) {
    if (!Number.isFinite(game.start) || game.postponed || game.status === "final") return "closed";
    const t = now();
    if (t < game.start - OPENS_MS) return "upcoming";
    if (t > game.start + CLOSES_MS) return "closed";
    return "open";
  }

  function upcomingGames() {
    return st.games
      .filter((g) => windowState(g) !== "closed")
      .sort((a, b) => a.start - b.start)
      .slice(0, 12);
  }

  // Same choice of sportsbook outcome as the server (groups.market_outcome).
  function outcomeFor(player, market, side) {
    const list = ((player.props || {})[market] || []).filter((o) => o && o.sportsbook_key === "draftkings" && isNum(o.line));
    const overs = list.filter((o) => String(o.side || "").toLowerCase() === "over");
    const unders = list.filter((o) => String(o.side || "").toLowerCase() === "under");
    const over = overs[0] || null;
    if (side === "over") return over;
    if (over) {
      const same = unders.find((o) => o.line === over.line);
      if (same) return same;
    }
    return unders[0] || null;
  }

  async function loadGames() {
    try {
      const r = await fetch(`${API_BASE()}/api/games`, { cache: "no-store" });
      if (!r.ok) throw new Error(String(r.status));
      const data = await r.json();
      st.games = (Array.isArray(data) ? data : data.games || []).map(normalizeGame);
      st.gamesLoaded = true;
    } catch (e) {
      st.gamesLoaded = true;
    }
  }

  async function loadProps() {
    try {
      const r = await fetch(`${API_BASE()}/api/player-props`, { cache: "no-store" });
      if (!r.ok) throw new Error(String(r.status));
      const data = await r.json();
      st.props = new Map((Array.isArray(data) ? data : []).filter((g) => g && g.espn_game_id != null).map((g) => [String(g.espn_game_id), g]));
      st.propsLoaded = true;
      st.propsError = "";
      refreshSlipPrices();
    } catch (e) {
      st.propsLoaded = true;
      st.propsError = "Lines couldn't be loaded right now.";
    }
  }

  async function loadMine() {
    if (!auth() || !auth().verified) { st.mine = null; return; }
    try {
      st.mine = await auth().api("/api/predictions");
      if (st.mine.limits) st.limits = st.mine.limits;
    } catch (e) {
      st.mine = st.mine || null;
    }
  }

  function entryFor(gameId) { return st.props.get(String(gameId)) || null; }

  /* ---------- Slip ---------- */
  const keyFor = (gameId, sel) => sel.kind === "moneyline"
    ? `${gameId}|ml:${sel.team_abbr}`
    : `${gameId}|prop:${sel.player_id}:${sel.market}:${sel.side}`;

  function placedKeys() {
    const keys = new Set();
    ((st.mine && st.mine.open) || []).forEach((b) => keys.add(`${b.espn_game_id}|${b.outcome_key}`));
    return keys;
  }

  function inSlip(key) { return st.slip.find((s) => s.key === key); }

  function toggleSelection(sel) {
    const existing = inSlip(sel.key);
    if (existing) {
      st.slip = st.slip.filter((s) => s.key !== sel.key);
    } else {
      if (st.slip.length >= st.limits.max_slip) {
        st.message = { tone: "error", text: `A slip holds up to ${st.limits.max_slip} picks.` };
        render();
        return;
      }
      const last = st.slip[st.slip.length - 1];
      st.slip.push({ ...sel, wager: last ? last.wager : 100, error: "", moved: false });
    }
    st.reviewing = false;
    st.message = null;
    render();
  }

  // When lines refresh, keep the slip honest: show moved prices, flag pulled ones.
  function refreshSlipPrices() {
    st.slip.forEach((s) => {
      const entry = entryFor(s.espn_game_id);
      if (!entry) return;
      let o = null;
      if (s.kind === "moneyline") {
        o = (entry.moneyline || []).find((m) => m.team_abbr === s.team_abbr) || null;
        if (o && isNum(o.odds) && o.odds !== s.odds) { s.odds = o.odds; s.moved = true; }
      } else {
        const player = (entry.players || []).find((p) => String(p.player_id) === String(s.player_id));
        o = player ? outcomeFor(player, s.market, s.side) : null;
        if (o && (o.odds !== s.odds || lineText(o.line) !== s.line)) { s.odds = o.odds; s.line = lineText(o.line); s.moved = true; }
      }
      s.error = o ? s.error : "This line was taken down.";
    });
  }

  function slipProblems() {
    const lim = st.limits;
    const balance = auth() && auth().user ? auth().user.balance : 0;
    const total = st.slip.reduce((n, s) => n + (Math.floor(Number(s.wager)) || 0), 0);
    const bad = st.slip.filter((s) => !(Number.isInteger(Number(s.wager)) && s.wager >= lim.min_bet && s.wager <= lim.max_bet));
    if (bad.length) return { total, text: `Wagers are ${cr(lim.min_bet)}–${cr(lim.max_bet)} credits each.` };
    if (total > balance) return { total, text: `This slip needs ${cr(total)} credits. You have ${cr(balance)}.` };
    if (st.slip.some((s) => s.error)) return { total, text: "Remove the picks marked below to continue." };
    return { total, text: "" };
  }

  async function placeSlip() {
    if (st.busy || !st.slip.length) return;
    st.busy = true;
    st.message = null;
    render();
    const bets = st.slip.map((s) => {
      const body = { espn_game_id: s.espn_game_id, kind: s.kind, wager: Math.floor(Number(s.wager)), expected_odds: s.odds };
      if (s.kind === "moneyline") body.team_abbr = s.team_abbr;
      else Object.assign(body, { player_id: s.player_id, market: s.market, side: s.side, expected_line: Number(s.line) });
      return body;
    });
    try {
      const result = await auth().api("/api/predictions", { method: "POST", body: { bets } });
      const count = result.placed.length;
      st.slip = [];
      st.reviewing = false;
      st.mineTab = "open";
      st.message = { tone: "ok", text: `${count} prediction${count === 1 ? "" : "s"} placed for ${cr(result.total_wager)} credits.` };
      await Promise.all([auth().refresh(), loadMine()]);
    } catch (e) {
      const detail = e.data && e.data.detail;
      if (detail && Array.isArray(detail.errors)) {
        detail.errors.forEach((err) => {
          const s = st.slip[err.index];
          if (!s) return;
          if (err.code === "odds_changed") {
            if (isNum(err.odds)) s.odds = err.odds;
            if (isNum(err.line)) s.line = lineText(err.line);
            s.moved = true;
            s.error = "";
          } else {
            s.error = err.message;
          }
        });
        st.message = { tone: "error", text: detail.message };
      } else {
        st.message = { tone: "error", text: e.message || "Something went wrong. Nothing was placed." };
      }
      st.reviewing = false;
    } finally {
      st.busy = false;
      render();
    }
  }

  /* ---------- Rendering ---------- */
  function shot(id) {
    const url = id ? `https://a.espncdn.com/i/headshots/nba/players/full/${encodeURIComponent(id)}.png` : "";
    return `<span class="pr-shot${url ? "" : " is-empty"}">${url ? `<img src="${esc(url)}" alt="" loading="lazy" onerror="this.parentNode.classList.add('is-empty');this.remove()">` : ""}</span>`;
  }

  function signedOutHTML() {
    const a = auth();
    if (!a || !a.signedIn) {
      return `<div class="pr-gate"><p>Log in to make your own predictions with Credits.</p>
        <div class="btn-row"><button class="btn btn--accent" type="button" data-pr="login">Log in</button><a class="btn btn--ghost" href="#register">Create an account</a></div></div>`;
    }
    return `<div class="pr-gate"><p>Verify your email to start making predictions. Open the link we emailed you.</p></div>`;
  }

  function summaryHTML() {
    const s = (st.mine && st.mine.summary) || { open_count: 0, open_wager: 0, won: 0, lost: 0, net: 0 };
    const bal = auth().user ? auth().user.balance : 0;
    const net = s.net > 0 ? `+${cr(s.net)}` : cr(s.net);
    return `<div class="pr-stats">
      <div><small>Balance</small><b>${cr(bal)}</b></div>
      <div><small>Open</small><b>${s.open_count}</b><em>${cr(s.open_wager)} at stake</em></div>
      <div><small>Record</small><b>${s.won}–${s.lost}</b></div>
      <div class="${s.net > 0 ? "is-up" : s.net < 0 ? "is-down" : ""}"><small>Net</small><b>${net}</b></div>
    </div>`;
  }

  function gameStripHTML(games) {
    if (!games.length) {
      return `<p class="pr-note">${st.gamesLoaded ? "No upcoming games right now. Predictions open 4 hours before each tipoff." : "Loading games…"}</p>`;
    }
    return `<div class="pr-games" role="tablist" aria-label="Games">${games.map((g) => {
      const ws = windowState(g);
      const pressed = g.id === st.gameId;
      const tag = ws === "open" ? `<span class="pr-tag is-open">Open</span>` : `<span class="pr-tag">Opens ${esc(new Date(g.start - OPENS_MS).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }))}</span>`;
      return `<button class="pr-game${pressed ? " is-on" : ""}" role="tab" type="button" aria-selected="${pressed}" data-pr="game" data-id="${esc(g.id)}">
        <span class="pr-game__teams"><img src="${logo(g.away)}" alt="">${esc(g.away)}<i>@</i><img src="${logo(g.home)}" alt="">${esc(g.home)}</span>
        <span class="pr-game__meta">${esc(timeLabel(g))}${tag}</span>
      </button>`;
    }).join("")}</div>`;
  }

  function moneylineHTML(game, entry, placed) {
    const teams = [[game.away, game.awayName], [game.home, game.homeName]];
    return `<div class="pr-ml">${teams.map(([abbr, name]) => {
      const o = (entry.moneyline || []).find((m) => m.team_abbr === abbr);
      const key = `${game.id}|ml:${abbr}`;
      const done = placed.has(key);
      const on = Boolean(inSlip(key));
      const ok = o && isNum(o.odds);
      return `<button class="pr-ml__btn${on ? " is-on" : ""}${done ? " is-placed" : ""}" type="button" data-pr="ml" data-team="${esc(abbr)}" ${ok && !done ? "" : "disabled"} aria-pressed="${on}">
        <img src="${logo(abbr)}" alt=""><span><b>${esc(nick(name))}</b><small>${done ? "Placed" : "to win"}</small></span><em>${ok ? odds(o.odds) : "—"}</em>
      </button>`;
    }).join("")}</div>`;
  }

  function cellHTML(game, player, market, placed) {
    const over = outcomeFor(player, market.key, "over");
    const under = outcomeFor(player, market.key, "under");
    if (!over && !under) return `<td class="pr-cell is-empty"><span>—</span></td>`;
    const line = lineText((over || under).line);
    const side = (sideName, o) => {
      if (!o || !isNum(o.odds)) return `<button class="pr-side" type="button" disabled>${sideName[0]} —</button>`;
      const key = `${game.id}|prop:${player.player_id}:${market.key}:${sideName}`;
      const on = Boolean(inSlip(key));
      const done = placed.has(key);
      return `<button class="pr-side${on ? " is-on" : ""}${done ? " is-placed" : ""}" type="button" data-pr="prop" data-player="${esc(player.player_id)}" data-market="${market.key}" data-side="${sideName}" aria-pressed="${on}" ${done ? "disabled" : ""}
        aria-label="${esc(player.player_name)} ${sideName} ${line} ${market.label}, ${odds(o.odds)}${done ? ", already placed" : ""}">${sideName === "over" ? "O" : "U"} <b>${odds(o.odds)}</b></button>`;
    };
    return `<td class="pr-cell"><span class="pr-line">${line}</span><span class="pr-sides">${side("over", over)}${side("under", under)}</span></td>`;
  }

  function boardHTML(game) {
    const ws = windowState(game);
    if (ws === "upcoming") {
      return `<div class="pr-board__closed"><b>Predictions open ${esc(new Date(game.start - OPENS_MS).toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" }))}</b><p>Lines unlock 4 hours before tipoff and close 3 minutes after it.</p></div>`;
    }
    if (!st.propsLoaded) return `<p class="pr-note">Loading lines…</p>`;
    const entry = entryFor(game.id);
    if (!entry) return `<p class="pr-note">${esc(st.propsError || "Lines for this game aren't posted yet. They usually appear a few hours before tipoff.")}</p>`;

    const placed = placedKeys();
    const q = st.query.trim().toLowerCase();
    const players = (entry.players || [])
      .filter((p) => st.team === "all" || p.team_abbr === st.team)
      .filter((p) => !q || String(p.player_name || "").toLowerCase().includes(q))
      .filter((p) => MARKETS.some((m) => outcomeFor(p, m.key, "over") || outcomeFor(p, m.key, "under")));

    const filters = ["all", game.away, game.home].map((t) => `<button class="pr-chip${st.team === t ? " is-on" : ""}" type="button" data-pr="team" data-team="${esc(t)}" aria-pressed="${st.team === t}">${t === "all" ? "Both teams" : esc(t)}</button>`).join("");

    const rows = players.length ? players.map((p) => `<tr>
        <th scope="row"><span class="pr-player">${shot(p.espn_athlete_id)}<span><b>${esc(p.player_name)}</b><small>${esc(p.team_abbr || "")}${p.position ? ` · ${esc(p.position)}` : ""}</small></span></span></th>
        ${MARKETS.map((m) => cellHTML(game, p, m, placed)).join("")}
      </tr>`).join("") : `<tr><td colspan="${MARKETS.length + 1}" class="pr-note">No players match.</td></tr>`;

    return `
      <div class="pr-sub"><h3>Game winner</h3></div>
      ${moneylineHTML(game, entry, placed)}
      <div class="pr-sub pr-sub--tools"><h3>Player lines</h3>
        <div class="pr-tools"><div class="pr-chips">${filters}</div>
          <input class="pr-search" type="search" placeholder="Find a player" value="${esc(st.query)}" data-pr-input="search" aria-label="Find a player"></div></div>
      <div class="pr-tablewrap"><table class="pr-table">
        <thead><tr><th scope="col">Player</th>${MARKETS.map((m) => `<th scope="col"><abbr title="${m.label}">${m.short}</abbr></th>`).join("")}</tr></thead>
        <tbody>${rows}</tbody>
      </table></div>
      <p class="pr-note pr-note--small">O = Over, U = Under. Lines refresh about every 15 minutes. If a price moves before you place, you'll be asked to confirm the new one.</p>`;
  }

  function slipItemHTML(s, i) {
    const what = s.kind === "moneyline"
      ? `<b>${esc(s.team_abbr)} to win</b>`
      : `<b>${esc(s.player_name)}</b><span>${s.side === "over" ? "Over" : "Under"} ${esc(s.line)} ${MARKET[s.market].label}</span>`;
    const ret = s.wager ? profit(s.wager, s.odds) + Math.floor(s.wager) : 0;
    return `<li class="pr-ticket${s.error ? " has-error" : ""}${s.moved ? " has-moved" : ""}">
      <div class="pr-ticket__top">
        <div class="pr-ticket__what">${what}<small>${esc(s.game)}</small></div>
        <span class="pr-ticket__odds">${odds(s.odds)}</span>
        <button class="pr-x" type="button" data-pr="remove" data-i="${i}" aria-label="Remove this pick">×</button>
      </div>
      ${s.moved ? `<p class="pr-ticket__flag">Price updated to ${odds(s.odds)}${s.kind === "prop" ? ` at ${esc(s.line)}` : ""}. Placing confirms the new price.</p>` : ""}
      ${s.error ? `<p class="pr-ticket__err">${esc(s.error)}</p>` : ""}
      <div class="pr-ticket__wager">
        <label><span class="visually-hidden">Wager</span><input type="number" inputmode="numeric" min="${st.limits.min_bet}" max="${st.limits.max_bet}" step="1" value="${esc(s.wager)}" data-pr-input="wager" data-i="${i}"></label>
        <span class="pr-quick">${QUICK.map((q) => `<button type="button" data-pr="quick" data-i="${i}" data-v="${q}">${q}</button>`).join("")}</span>
        <span class="pr-ticket__ret">Returns <b data-ret="${i}">${cr(ret)}</b></span>
      </div>
    </li>`;
  }

  function slipHTML() {
    if (!st.slip.length) {
      return `<section class="pr-slip"><header class="pr-slip__head"><h2>Slip</h2><span>0 picks</span></header>
        <p class="pr-note">Tap a price on the left to add it. Add as many as you like, across any open games.</p>
        ${messageHTML()}</section>`;
    }
    const problems = slipProblems();
    const totalReturn = st.slip.reduce((n, s) => n + (s.wager ? Math.floor(s.wager) + profit(s.wager, s.odds) : 0), 0);
    const foot = st.reviewing
      ? `<div class="pr-review" role="group" aria-label="Review slip">
          <p>Place <b>${st.slip.length}</b> prediction${st.slip.length === 1 ? "" : "s"} for <b>${cr(problems.total)}</b> credits? Each settles on its own after the final buzzer.</p>
          <div class="btn-row"><button class="btn btn--accent" type="button" data-pr="confirm" ${st.busy ? "disabled" : ""}>${st.busy ? "Placing…" : "Confirm and place"}</button>
          <button class="btn btn--ghost" type="button" data-pr="back" ${st.busy ? "disabled" : ""}>Edit</button></div></div>`
      : `<button class="btn btn--accent pr-slip__go" type="button" data-pr="review" ${problems.text ? "disabled" : ""}>Review ${st.slip.length} pick${st.slip.length === 1 ? "" : "s"}</button>
         ${problems.text ? `<p class="pr-slip__warn">${esc(problems.text)}</p>` : ""}`;
    return `<section class="pr-slip">
      <header class="pr-slip__head"><h2>Slip</h2><span>${st.slip.length} pick${st.slip.length === 1 ? "" : "s"}</span><button class="g-linkbtn" type="button" data-pr="clear">Clear</button></header>
      ${messageHTML()}
      <ol class="pr-tickets">${st.slip.map(slipItemHTML).join("")}</ol>
      <div class="pr-slip__totals"><span>Total wager <b data-total>${cr(problems.total)}</b></span><span>Potential return <b data-total-ret>${cr(totalReturn)}</b></span></div>
      ${foot}
    </section>`;
  }

  function messageHTML() {
    if (!st.message) return "";
    return `<p class="pr-msg pr-msg--${st.message.tone}" role="${st.message.tone === "error" ? "alert" : "status"}">${esc(st.message.text)}</p>`;
  }

  function betRowHTML(b) {
    const what = b.kind === "moneyline" ? `${esc(b.team_abbr)} to win` : `${esc(b.player_name)} ${b.side === "over" ? "Over" : "Under"} ${esc(b.line)} ${(MARKET[b.market] || { label: b.market }).label}`;
    const status = {
      pending: `<span class="pr-status">Open</span>`,
      won: `<span class="pr-status is-won">Won +${cr(b.payout - b.wager)}</span>`,
      lost: `<span class="pr-status is-lost">Lost</span>`,
      push: `<span class="pr-status">Push · refunded</span>`,
      void: `<span class="pr-status">No action · refunded</span>`
    }[b.status] || "";
    const result = b.actual != null && b.kind === "prop" ? ` · finished with ${esc(b.actual)}` : b.actual ? ` · ${esc(b.actual)}` : "";
    return `<li class="pr-bet">
      ${b.kind === "moneyline" ? `<span class="pr-shot pr-shot--logo"><img src="${logo(b.team_abbr)}" alt=""></span>` : shot(b.espn_athlete_id)}
      <span class="pr-bet__what"><b>${what}</b><small>${esc(b.game)} · ${odds(b.odds)} · ${cr(b.wager)} credits${result}</small></span>
      ${status}
    </li>`;
  }

  function mineHTML() {
    const m = st.mine || { open: [], settled: [] };
    const list = st.mineTab === "open" ? m.open : m.settled;
    const tabs = [["open", `Open · ${m.open.length}`], ["settled", `Settled · ${m.settled.length}`]]
      .map(([k, label]) => `<button class="pr-chip${st.mineTab === k ? " is-on" : ""}" type="button" data-pr="mine" data-tab="${k}" aria-pressed="${st.mineTab === k}">${label}</button>`).join("");
    return `<section class="pr-mine">
      <header class="pr-slip__head"><h2>Your predictions</h2><span class="pr-chips">${tabs}</span></header>
      ${list.length ? `<ul class="pr-bets">${list.map(betRowHTML).join("")}</ul>` : `<p class="pr-note">${st.mineTab === "open" ? "No open predictions." : "Nothing settled yet. Bets settle after the final buzzer."}</p>`}
    </section>`;
  }

  function render() {
    if (!active) return;
    const a = auth();
    if (!a || !a.verified) { root.innerHTML = signedOutHTML(); return; }

    const games = upcomingGames();
    if (!st.gameId || !games.some((g) => g.id === st.gameId)) {
      const firstOpen = games.find((g) => windowState(g) === "open");
      st.gameId = (firstOpen || games[0] || {}).id || null;
    }
    const game = games.find((g) => g.id === st.gameId);

    // Keep focus and caret in the search box across re-renders.
    const focused = document.activeElement;
    const focusKey = focused && root.contains(focused) ? (focused.dataset.prInput === "search" ? "search" : null) : null;
    const caret = focusKey ? focused.selectionStart : null;

    root.innerHTML = `
      ${summaryHTML()}
      <div class="pr-layout">
        <div class="pr-main">
          ${gameStripHTML(games)}
          ${game ? `<section class="pr-board" aria-label="${esc(game.awayName)} at ${esc(game.homeName)}">
            <header class="pr-board__head"><img src="${logo(game.away)}" alt=""><h2>${esc(nick(game.awayName))} <i>@</i> ${esc(nick(game.homeName))}</h2><img src="${logo(game.home)}" alt=""><span>${esc(timeLabel(game))}</span></header>
            ${boardHTML(game)}
          </section>` : ""}
        </div>
        <aside class="pr-side-col">
          ${slipHTML()}
          ${mineHTML()}
        </aside>
      </div>`;

    if (focusKey) {
      const el = root.querySelector('[data-pr-input="search"]');
      if (el) { el.focus(); try { el.setSelectionRange(caret, caret); } catch (e) { /* ignore */ } }
    }
  }

  // Wager typing updates the numbers in place so the field keeps focus.
  function updateTotals() {
    st.slip.forEach((s, i) => {
      const el = root.querySelector(`[data-ret="${i}"]`);
      if (el) el.textContent = cr(s.wager ? Math.floor(s.wager) + profit(s.wager, s.odds) : 0);
    });
    const problems = slipProblems();
    const t = root.querySelector("[data-total]");
    const tr = root.querySelector("[data-total-ret]");
    if (t) t.textContent = cr(problems.total);
    if (tr) tr.textContent = cr(st.slip.reduce((n, s) => n + (s.wager ? Math.floor(s.wager) + profit(s.wager, s.odds) : 0), 0));
    const go = root.querySelector('[data-pr="review"]');
    if (go) go.disabled = Boolean(problems.text);
    let warn = root.querySelector(".pr-slip__warn");
    if (problems.text && !warn && go) {
      warn = document.createElement("p");
      warn.className = "pr-slip__warn";
      go.after(warn);
    }
    if (warn) { if (problems.text) warn.textContent = problems.text; else warn.remove(); }
  }

  /* ---------- Events ---------- */
  root.addEventListener("click", (e) => {
    const el = e.target.closest("[data-pr]");
    if (!el) return;
    const action = el.dataset.pr;
    const game = st.games.find((g) => g.id === st.gameId);

    if (action === "login") { auth().requireLogin("#predictions"); return; }
    if (action === "game") { st.gameId = el.dataset.id; st.team = "all"; render(); return; }
    if (action === "team") { st.team = el.dataset.team; render(); return; }
    if (action === "mine") { st.mineTab = el.dataset.tab; render(); return; }
    if (action === "clear") { st.slip = []; st.reviewing = false; st.message = null; render(); return; }
    if (action === "remove") { st.slip.splice(Number(el.dataset.i), 1); st.reviewing = false; render(); return; }
    if (action === "quick") { const s = st.slip[Number(el.dataset.i)]; if (s) { s.wager = Number(el.dataset.v); st.reviewing = false; render(); } return; }
    if (action === "review") { st.reviewing = true; st.message = null; render(); return; }
    if (action === "back") { st.reviewing = false; render(); return; }
    if (action === "confirm") {
      // Accepting moved prices happens here: the confirmed price is what's sent.
      st.slip.forEach((s) => { s.moved = false; });
      placeSlip();
      return;
    }
    if (!game) return;
    const entry = entryFor(game.id);
    if (!entry) return;
    const label = `${game.away} @ ${game.home}`;

    if (action === "ml") {
      const abbr = el.dataset.team;
      const o = (entry.moneyline || []).find((m) => m.team_abbr === abbr);
      if (!o) return;
      toggleSelection({ key: `${game.id}|ml:${abbr}`, espn_game_id: game.id, game: label, kind: "moneyline", team_abbr: abbr, odds: o.odds });
    } else if (action === "prop") {
      const player = (entry.players || []).find((p) => String(p.player_id) === el.dataset.player);
      if (!player) return;
      const o = outcomeFor(player, el.dataset.market, el.dataset.side);
      if (!o) return;
      toggleSelection({
        key: `${game.id}|prop:${player.player_id}:${el.dataset.market}:${el.dataset.side}`,
        espn_game_id: game.id, game: label, kind: "prop",
        player_id: String(player.player_id), player_name: player.player_name, espn_athlete_id: player.espn_athlete_id,
        team_abbr: player.team_abbr, market: el.dataset.market, side: el.dataset.side,
        line: lineText(o.line), odds: o.odds
      });
    }
  });

  root.addEventListener("input", (e) => {
    const el = e.target;
    if (el.dataset.prInput === "search") { st.query = el.value; render(); }
    else if (el.dataset.prInput === "wager") {
      const s = st.slip[Number(el.dataset.i)];
      if (!s) return;
      s.wager = el.value === "" ? 0 : Math.floor(Number(el.value));
      st.reviewing = false;
      updateTotals();
    }
  });

  /* ---------- Lifecycle ---------- */
  async function refreshAll() {
    await Promise.all([loadGames(), loadProps(), loadMine()]);
    render();
  }

  function onRoute() {
    const isHere = (location.hash || "").slice(1).split("/")[0] === "predictions";
    if (isHere && !active) {
      active = true;
      render();
      refreshAll();
      timer = setInterval(() => { if (!document.hidden) refreshAll(); }, 30000);
    } else if (!isHere && active) {
      active = false;
      clearInterval(timer);
      timer = null;
    }
  }

  window.addEventListener("hashchange", onRoute);
  window.addEventListener("bluff:auth", () => { if (active) { if (!st.mine) loadMine().then(render); else render(); } });
  onRoute();
})();
