/* Bluff — Predictions: build slips, follow them live, cash out.
 *
 * #predictions                the board, the slip builder and Your Predictions
 * #predictions/slip/<id>      one slip, expanded: legs, graphs, play-by-play, payout math
 * #predictions/history        every slip you've placed (Slip History)
 *
 * Slips: a Parlay is one stake on up to 8 legs that must all hit; Singles turns
 * every pick into its own 1-leg slip. Once confirmed a slip can't be cancelled
 * or refunded. The server re-checks every leg, works out every payout, settles
 * on final box scores and moves credits only when you Cash Out (or after 48
 * hours on its own). Numbers shown here before confirming are a preview; the
 * server's own quote is what Review shows.
 *
 * Data: /api/games and /api/player-props come from Bluff's caches; this page
 * never reaches a sportsbook or ESPN directly.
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
  const MODE_KEY = "bluff.slipMode";

  const st = {
    games: [], gamesLoaded: false,
    props: new Map(), propsLoaded: false, propsError: "",
    gameId: null, team: "all", query: "",
    slip: [],                 // picks in the builder
    mode: "parlay",           // "parlay" | "singles"
    stake: 100,               // parlay stake
    reviewing: false, quote: null, clientKey: null,
    busy: false, message: null,
    mine: null,               // GET /api/slips
    limits: { min_bet: 50, max_bet: 10000, max_legs: 8, max_singles: 20, multipliers: [1, 1.25, 1.7, 2.5, 3.25, 4, 4.75, 5.5], claim_hours: 48 },
    view: "board", slipId: null,
    detail: null, detailError: "", cameFrom: null, historyScroll: 0,   // expanded slip; where it was opened from
    history: null, historyBusy: false,
    claiming: {}
  };
  try { const m = localStorage.getItem(MODE_KEY); if (m === "singles" || m === "parlay") st.mode = m; } catch (e) { /* default */ }

  let timer = null;
  let active = false;

  /* ---------- Formatting ---------- */
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const cr = (n) => Number(n || 0).toLocaleString();
  const signed = (n) => (n > 0 ? `+${cr(n)}` : n < 0 ? `−${cr(-n)}` : "0");
  const isNum = (n) => typeof n === "number" && Number.isFinite(n);
  const odds = (n) => (isNum(n) ? (n > 0 ? `+${n}` : `${n}`) : "—");
  const logo = (abbr) => `assets/logos/${(window.BluffTeamLogos || {})[abbr] || ""}`;
  const now = () => (auth() && auth().now ? auth().now() : Date.now());
  const nick = (name) => String(name || "").split(" ").slice(-1)[0];
  const mult = (n) => `${Number(n).toFixed(2)}x`;

  function lineText(value) {
    return String(Number(value).toFixed(2)).replace(/0+$/, "").replace(/\.$/, "");
  }

  function profit(wager, o) {
    wager = Math.floor(Number(wager) || 0);
    if (wager <= 0 || !isNum(o)) return 0;
    return o >= 100 ? Math.floor((wager * o) / 100) : Math.floor((wager * 100) / -o);
  }

  // Preview of the server's formula (slips.calculate): Σ single profits × leg
  // multiplier, capped at what a true parlay at these odds would win.
  function calc(stake, oddsList) {
    stake = Math.floor(Number(stake) || 0);
    const n = oddsList.length;
    if (!n || stake <= 0) return { legs: n, stake, base: 0, multiplier: null, boosted: 0, cap: 0, profit: 0, payout: stake, capped: false };
    const base = oddsList.reduce((t, o) => t + profit(stake, o), 0);
    const m100 = Math.round((st.limits.multipliers[n - 1] || 1) * 100);
    const boosted = Math.floor((base * m100) / 100);
    let num = BigInt(stake), den = 1n;
    oddsList.forEach((o) => { if (o > 0) { num *= BigInt(100 + o); den *= 100n; } else { num *= BigInt(100 - o); den *= BigInt(-o); } });
    const cap = Number(num / den) - stake;
    const p = Math.min(boosted, cap);
    return { legs: n, stake, base, multiplier: m100 / 100, boosted, cap, profit: p, payout: stake + p, capped: cap < boosted };
  }

  function timeLabel(start) {
    const d = new Date(start);
    const today = new Date(now());
    const t = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    return d.toDateString() === today.toDateString() ? t : `${d.toLocaleDateString([], { weekday: "short" })} ${t}`;
  }

  /* ---------- Games and lines ---------- */
  function normalizeGame(g) {
    return {
      id: String(g.id), start: Date.parse(g.scheduled_start), status: String(g.status_state || "").toLowerCase(),
      postponed: Boolean(g.postponed), home: g.home_abbreviation, away: g.visitor_abbreviation,
      homeName: g.home_team || g.home_abbreviation, awayName: g.visitor_team || g.visitor_abbreviation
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
    return st.games.filter((g) => windowState(g) !== "closed").sort((a, b) => a.start - b.start).slice(0, 12);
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
    } catch (e) { /* keep */ }
    st.gamesLoaded = true;
  }

  async function loadProps() {
    try {
      const r = await fetch(`${API_BASE()}/api/player-props`, { cache: "no-store" });
      if (!r.ok) throw new Error(String(r.status));
      const data = await r.json();
      st.props = new Map((Array.isArray(data) ? data : []).filter((g) => g && g.espn_game_id != null).map((g) => [String(g.espn_game_id), g]));
      st.propsError = "";
      refreshSlipPrices();
    } catch (e) {
      st.propsError = "Lines couldn't be loaded right now.";
    }
    st.propsLoaded = true;
  }

  async function loadMine() {
    if (!auth() || !auth().verified) { st.mine = null; return; }
    try {
      st.mine = await auth().api("/api/slips");
      if (st.mine.limits) st.limits = st.mine.limits;
    } catch (e) { /* keep what we had */ }
  }

  async function loadDetail() {
    if (!st.slipId) return;
    try { st.detail = await auth().api(`/api/slips/${encodeURIComponent(st.slipId)}`); st.detailError = ""; }
    catch (e) { st.detailError = e.message; }
  }

  async function loadHistory(more = false) {
    if (st.historyBusy) return;
    st.historyBusy = true;
    try {
      const before = more && st.history && st.history.next_before ? `&before=${st.history.next_before}` : "";
      // A refresh reloads as many slips as are already shown, so "Load more" pages aren't lost.
      const limit = more || !st.history ? 30 : Math.min(100, Math.max(30, st.history.slips.length));
      const data = await auth().api(`/api/slips/history?limit=${limit}${before}`);
      if (more && st.history) {
        st.history.slips = st.history.slips.concat(data.slips);
        st.history.legacy = data.legacy.length ? data.legacy : st.history.legacy;
        st.history.next_before = data.next_before;
      } else st.history = data;
    } catch (e) { st.history = st.history || { slips: [], legacy: [], error: e.message }; }
    st.historyBusy = false;
  }

  function entryFor(gameId) { return st.props.get(String(gameId)) || null; }

  /* ---------- Building a slip ---------- */
  function placedKeys() {
    const keys = new Set();
    ((st.mine && st.mine.slips) || []).forEach((s) => s.legs.forEach((l) => {
      keys.add(`${l.espn_game_id}|${l.kind === "moneyline" ? `ml:${l.team_abbr}` : `prop:${l.player_id}:${l.market}:${l.side}`}`);
    }));
    return keys;
  }

  const inSlip = (key) => st.slip.find((s) => s.key === key);
  const maxPicks = () => (st.mode === "parlay" ? st.limits.max_legs : st.limits.max_singles);

  function toggleSelection(sel) {
    if (inSlip(sel.key)) st.slip = st.slip.filter((s) => s.key !== sel.key);
    else {
      if (st.slip.length >= maxPicks()) {
        st.message = { tone: "error", text: st.mode === "parlay" ? `A parlay can have up to ${st.limits.max_legs} legs.` : `Singles hold up to ${st.limits.max_singles} picks at a time.` };
        render(); return;
      }
      const last = st.slip[st.slip.length - 1];
      st.slip.push({ ...sel, wager: last ? last.wager : 100, error: "", moved: false });
    }
    st.reviewing = false; st.quote = null; st.message = null;
    render();
  }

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

  function slipTotals() {
    if (st.mode === "parlay") {
      const c = calc(st.stake, st.slip.map((s) => s.odds));
      return { total: Math.floor(Number(st.stake)) || 0, payout: c.payout, calc: c };
    }
    const total = st.slip.reduce((n, s) => n + (Math.floor(Number(s.wager)) || 0), 0);
    const payout = st.slip.reduce((n, s) => n + (s.wager ? calc(s.wager, [s.odds]).payout : 0), 0);
    return { total, payout, calc: null };
  }

  function slipProblems() {
    const lim = st.limits;
    const balance = auth() && auth().user ? auth().user.balance : 0;
    const { total } = slipTotals();
    const okStake = (v) => Number.isInteger(Number(v)) && v >= lim.min_bet && v <= lim.max_bet;
    if (st.mode === "parlay" && st.slip.length > lim.max_legs) return `A parlay can have up to ${lim.max_legs} legs. Remove ${st.slip.length - lim.max_legs}.`;
    if (st.mode === "parlay" ? !okStake(st.stake) : st.slip.some((s) => !okStake(s.wager))) return `Stakes are ${cr(lim.min_bet)}–${cr(lim.max_bet)} credits${st.mode === "singles" ? " each" : ""}.`;
    if (total > balance) return `This needs ${cr(total)} credits. You have ${cr(balance)}.`;
    if (st.slip.some((s) => s.error)) return "Remove the picks marked below to continue.";
    return "";
  }

  function legsBody() {
    return st.slip.map((s) => {
      const body = { espn_game_id: s.espn_game_id, kind: s.kind, expected_odds: s.odds };
      if (st.mode === "singles") body.wager = Math.floor(Number(s.wager));
      if (s.kind === "moneyline") body.team_abbr = s.team_abbr;
      else Object.assign(body, { player_id: s.player_id, market: s.market, side: s.side, expected_line: Number(s.line) });
      return body;
    });
  }

  async function review() {
    st.reviewing = true; st.message = null; st.quote = null;
    st.clientKey = Array.from(crypto.getRandomValues(new Uint8Array(12)), (b) => (b % 36).toString(36)).join("");
    render();
    try {
      const body = { mode: st.mode, legs: legsBody() };
      if (st.mode === "parlay") body.stake = Math.floor(Number(st.stake));
      st.quote = await auth().api("/api/slips/quote", { method: "POST", body });
    } catch (e) { st.quote = { error: e.message }; }
    render();
  }

  async function placeSlip() {
    if (st.busy || !st.slip.length) return;
    st.busy = true; st.message = null; render();
    const body = { mode: st.mode, legs: legsBody(), client_key: st.clientKey };
    if (st.mode === "parlay") body.stake = Math.floor(Number(st.stake));
    try {
      const result = await auth().api("/api/slips", { method: "POST", body });
      const made = result.slips || [];
      st.message = { tone: "ok", text: st.mode === "parlay" && made[0]
        ? `${made[0].legs_count}-leg parlay placed for ${cr(made[0].stake)} credits. Pays ${cr(made[0].potential ? made[0].potential.payout : 0)} if every leg hits.`
        : `${made.length} slip${made.length === 1 ? "" : "s"} placed for ${cr(result.total_stake || made.reduce((n, s) => n + s.stake, 0))} credits.` };
      st.slip = []; st.reviewing = false; st.quote = null; st.clientKey = null;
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
            s.moved = true; s.error = "";
          } else s.error = err.message;
        });
        st.message = { tone: "error", text: detail.message };
      } else st.message = { tone: "error", text: e.message || "Something went wrong. Nothing was placed." };
      st.reviewing = false; st.clientKey = null;
    } finally {
      st.busy = false;
      render();
    }
  }

  async function claimSlip(id) {
    if (st.claiming[id]) return;
    st.claiming[id] = true; render();
    try {
      const r = await auth().api(`/api/slips/${id}/claim`, { method: "POST" });
      const s = r.slip;
      toast(s.claim_kind === "dismiss" ? "Slip dismissed." : `Cashed out ${signed(s.payout)} credits.`);
      if (st.detail && st.detail.id === s.id) st.detail = { ...st.detail, ...s, legs: st.detail.legs };
      await Promise.all([auth().refresh(), loadMine(), st.history ? loadHistory() : null]);
      if (window.BluffSocial) window.BluffSocial.changed("slip");
    } catch (e) { toast(e.message); await loadMine(); }
    delete st.claiming[id];
    render();
  }

  function toast(text) { if (auth() && auth().toast) auth().toast(text); }

  /* ---------- Shared pieces ---------- */
  function shot(id, cls = "") {
    const url = !id ? "" : window.BluffNBA ? window.BluffNBA.headshot(id) : `https://a.espncdn.com/i/headshots/nba/players/full/${encodeURIComponent(id)}.png`;
    return `<span class="pr-shot${cls}${url ? "" : " is-empty"}">${url ? `<img src="${esc(url)}" alt="" loading="lazy" onerror="this.parentNode.classList.add('is-empty');this.remove()">` : ""}</span>`;
  }
  const legPic = (l, cls = "") => l.kind === "moneyline" ? `<span class="pr-shot pr-shot--logo${cls}"><img src="${logo(l.team_abbr)}" alt=""></span>` : shot(l.espn_athlete_id, cls);

  const legWhat = (l) => l.kind === "moneyline" ? `${esc(l.team_abbr)} to win`
    : `${esc(l.player_name)} ${l.side === "over" ? "Over" : "Under"} ${esc(lineText(l.line))} ${esc((MARKET[l.market] || {}).short || l.stat || "")}`;

  function slipTitle(s) {
    return s.legs_count === 1 && s.legs[0] ? legWhat(s.legs[0]) : `${s.legs_count}-leg parlay`;
  }

  function statusChip(s) {
    if (s.status === "pending") return s.live ? `<span class="sk-chip is-live"><i></i>Live</span>` : `<span class="sk-chip">Open</span>`;
    const label = { won: "Won", lost: "Lost", void: "No action" }[s.status] || s.status;
    return `<span class="sk-chip is-${s.status}">${s.status === "won" ? "✓ " : s.status === "lost" ? "✕ " : ""}${label}</span>`;
  }

  // Progress toward the line. Same rules as settlement (settlement.grade): Over wins when the stat ends
  // above the line, Under when it ends below; exactly on a whole-number line is a push.
  // The bar runs from 0 to the first whole number past the line, where Over is won and Under is lost:
  //   Over:  the fill grows toward the goal; a full bar means the Over is in.
  //   Under: the end of the bar is where the Under is lost (tinted red); staying short of it is winning.
  // The dot shows the player's stat right now and is the only marker; it never pokes out of the bar.
  // Before tipoff, or with no live stats, there's no fill and no dot.
  function progressHTML(l, { compact = false } = {}) {
    const final = l.status !== "pending";
    const mark = l.status === "won" ? `<i class="pg-res is-won" aria-label="Hit">✓</i>` : l.status === "lost" ? `<i class="pg-res is-lost" aria-label="Missed">✕</i>`
      : l.status === "push" ? `<i class="pg-res" title="Exactly on the line">Push</i>` : l.status === "void" ? `<i class="pg-res" title="Didn't play or game called off">No action</i>` : "";
    const started = l.game_state === "live" || l.game_state === "final" || final;
    const notYet = () => {
      const start = Date.parse(l.game_start);
      const now = window.BluffAuth && window.BluffAuth.now ? window.BluffAuth.now() : Date.now();
      return Number.isFinite(start) && now >= start ? "Starting soon…" : `Starts ${timeLabel(start)}`;
    };
    if (l.kind === "moneyline") {
      const score = l.actual ? esc(String(l.actual).replace("-", "–")) : "";
      const state = l.game_state === "live" ? `${score} · ${esc(periodText(l))}` : l.game_state === "final" ? score || "Final" : esc(notYet());
      return `<div class="pg pg--ml${compact ? " pg--compact" : ""}"><span class="pg-ml">${esc(l.team_abbr)} ${state ? `· ${state}` : ""}</span>${mark}</div>`;
    }
    const line = Number(l.line);
    const actual = l.actual == null || l.actual === "" ? null : Number(l.actual);
    const unit = (MARKET[l.market] || {}).short || l.stat || "";
    const under = l.side === "under";
    const label = `<span class="pg-lbl">${under ? "▼" : "▲"} ${esc(lineText(line))} ${esc(unit)}</span>`;
    if (!started || actual == null || !Number.isFinite(actual) || !Number.isFinite(line)) {
      const why = !started ? notYet() : l.status === "void" ? "Didn't play" : "Live stats aren't available yet";
      return `<div class="pg is-waiting${under ? " pg--under" : ""}${compact ? " pg--compact" : ""}"><span class="pg-bar" aria-hidden="true"></span>${label}${mark}<small class="pg-why">${esc(why)}</small></div>`;
    }
    const goal = Math.floor(line) + 1;                    // first whole number past the line
    const pct = Math.max(0, Math.min(100, (actual / goal) * 100));
    const winning = under ? actual < line : actual > line;
    const tone = final ? (l.status === "won" ? "is-won" : l.status === "lost" ? "is-lost" : "")
      : winning ? "is-ahead" : under && actual > line ? "is-lost" : "";
    let need = "";
    if (!final) {
      if (under) need = actual < line ? `${lineText(line - actual)} under the line` : actual === line ? "On the line (push so far)" : "Past the line";
      else need = actual > line ? "Over the line" : `${lineText(goal - actual)} more to go over`;
    }
    // Personal fouls (live box score): always in the full view; in compact cards from 3 on, when they matter.
    const pf = l.fouls == null || l.fouls === "" ? null : Number(l.fouls);
    const pfTone = pf >= 6 ? " is-out" : pf >= 5 ? " is-trouble" : "";
    const pfHTML = pf == null || !Number.isFinite(pf) || (compact && pf < 3) ? ""
      : `<span class="pg-pf${pfTone}" title="Personal fouls${pf >= 6 ? ": fouled out" : ""}">${pf} PF${pf >= 6 ? " · out" : ""}</span>`;
    const pctText = pct.toFixed(1);
    const title = `${l.player_name || ""}: ${lineText(actual)} ${unit} · ${under ? "Under" : "Over"} ${lineText(line)}${need ? ` · ${need}` : ""}`;
    return `<div class="pg ${tone}${under ? " pg--under" : ""}${compact ? " pg--compact" : ""}" title="${esc(title)}">
      <span class="pg-bar"><span class="pg-fill" style="width:${pctText}%"></span><b class="pg-now" style="left:${pctText}%;transform:translate(-${pctText}%,-50%)">${esc(lineText(actual))}</b></span>
      ${label}${mark}${(need && !compact) || pfHTML ? `<small class="pg-why">${need && !compact ? esc(need) : ""}${pfHTML}</small>` : ""}</div>`;
  }

  function periodText(l) {
    if (!l.period) return "Live";
    const q = l.period > 4 ? `OT${l.period > 5 ? l.period - 4 : ""}` : `Q${l.period}`;
    return `${q} ${l.clock || ""}`.trim();
  }

  function actionButton(s, big = false) {
    if (s.claimed_at) {
      return `<span class="sk-done">${s.claim_kind === "dismiss" ? "Dismissed" : `Cashed out ${signed(s.payout)}`}${s.claim_kind === "auto" ? " · automatic" : ""}</span>`;
    }
    if (!s.needs_action) {
      return s.potential ? `<span class="sk-pays">Pays <b>${cr(s.potential.payout)}</b></span>` : "";
    }
    const busy = st.claiming[s.id] ? "disabled" : "";
    if (s.action === "dismiss") {
      return `<button class="sk-act sk-act--lose${big ? " sk-act--big" : ""}" type="button" data-pr="claim" data-id="${s.id}" ${busy}><span>Dismiss</span><b>−${cr(s.stake)}</b></button>`;
    }
    return `<button class="sk-act sk-act--win${big ? " sk-act--big" : ""}" type="button" data-pr="claim" data-id="${s.id}" ${busy}><span>Cash Out</span><b>+${cr(s.payout)}</b></button>`;
  }

  function multipliersTip() {
    return `<span class="pr-tip"><button class="pr-tip__btn" type="button" aria-label="How the multiplier works" aria-describedby="multTip">?</button>
      <span class="pr-tip__pop" role="tooltip" id="multTip"><b>Leg multipliers</b>
        <span class="pr-tip__grid">${st.limits.multipliers.map((m, i) => `<span>${i + 1} leg${i ? "s" : ""}</span><em>${mult(m)}</em>`).join("")}</span>
        <small>Each leg's win at its own odds, added up, times the multiplier for how many legs count. Never more than the same legs would pay as a straight parlay. Pushed or voided legs drop out.</small></span></span>`;
  }

  /* ---------- Board ---------- */
  function signedOutHTML() {
    const a = auth();
    if (!a || !a.signedIn) {
      return `<div class="pr-gate"><p>Log in to make your own predictions with Credits.</p>
        <div class="btn-row"><button class="btn btn--accent" type="button" data-pr="login">Log in</button><a class="btn btn--ghost" href="#register">Create an account</a></div></div>`;
    }
    return `<div class="pr-gate"><p>Verify your email to start making predictions. Open the link we emailed you.</p></div>`;
  }

  function summaryHTML() {
    const r = (st.mine && st.mine.record) || { open_count: 0, open_stake: 0, won: 0, lost: 0, net: 0 };
    const bal = auth().user ? auth().user.balance : 0;
    return `<div class="pr-stats">
      <div><small>Balance</small><b>${cr(bal)}</b></div>
      <div><small>Open</small><b>${r.open_count}</b><em>${cr(r.open_stake)} at stake</em></div>
      <div><small>Record</small><b>${r.won}–${r.lost}</b><a class="pr-stats__more" href="#predictions/history">See Full</a></div>
      <div class="${r.net > 0 ? "is-up" : r.net < 0 ? "is-down" : ""}"><small>Net</small><b>${signed(r.net)}</b></div>
    </div>`;
  }

  function gameStripHTML(games) {
    if (!games.length) return `<p class="pr-note">${st.gamesLoaded ? "No upcoming games right now. Predictions open 4 hours before each tipoff." : "Loading games…"}</p>`;
    return `<div class="pr-games" role="tablist" aria-label="Games">${games.map((g) => {
      const ws = windowState(g);
      const pressed = g.id === st.gameId;
      const tag = ws === "open" ? `<span class="pr-tag is-open">Open</span>` : `<span class="pr-tag">Opens ${esc(new Date(g.start - OPENS_MS).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }))}</span>`;
      return `<button class="pr-game${pressed ? " is-on" : ""}" role="tab" type="button" aria-selected="${pressed}" data-pr="game" data-id="${esc(g.id)}">
        <span class="pr-game__teams"><img src="${logo(g.away)}" alt="">${esc(g.away)}<i>@</i><img src="${logo(g.home)}" alt="">${esc(g.home)}</span>
        <span class="pr-game__meta">${esc(window.BluffTime && window.BluffTime.startingSoon(g.start, g.status, g.postponed) ? window.BluffTime.LABEL : timeLabel(g.start))}${tag}</span></button>`;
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
        <img src="${logo(abbr)}" alt=""><span><b>${esc(nick(name))}</b><small>${done ? "On a slip" : "to win"}</small></span><em>${ok ? odds(o.odds) : "—"}</em></button>`;
    }).join("")}</div>`;
  }

  const SIDE_MARK = {
    over: `<svg class="pr-mark" viewBox="0 0 10 10" aria-hidden="true"><path d="M1.5 6.75 5 3.25l3.5 3.5"/></svg>`,
    under: `<svg class="pr-mark" viewBox="0 0 10 10" aria-hidden="true"><path d="M1.5 3.25 5 6.75l3.5-3.5"/></svg>`,
  };
  const validOdds = (n) => isNum(n) && Number.isInteger(n) && Math.abs(n) >= 100;

  function cellHTML(game, player, market, placed) {
    const over = outcomeFor(player, market.key, "over");
    const under = outcomeFor(player, market.key, "under");
    if (!over && !under) return `<td class="pr-cell is-empty"><span>—</span></td>`;
    const line = lineText((over || under).line);
    const overOnly = Boolean(over && over.milestone && !under);
    const side = (sideName, o) => {
      if (!o || !validOdds(o.odds)) {
        const why = overOnly && sideName === "under" ? "DraftKings only offers the Over on this stat" : `No ${sideName} line`;
        return `<button class="pr-side is-na" type="button" disabled title="${why}" aria-label="${esc(player.player_name)} ${sideName}: ${why}">${SIDE_MARK[sideName]}<b>—</b></button>`;
      }
      const key = `${game.id}|prop:${player.player_id}:${market.key}:${sideName}`;
      const on = Boolean(inSlip(key));
      const done = placed.has(key);
      return `<button class="pr-side${on ? " is-on" : ""}${done ? " is-placed" : ""}" type="button" data-pr="prop" data-player="${esc(player.player_id)}" data-market="${market.key}" data-side="${sideName}" aria-pressed="${on}" ${done ? "disabled" : ""}
        aria-label="${esc(player.player_name)} ${sideName} ${line} ${market.label}, ${odds(o.odds)}${done ? ", already on a slip" : ""}">${SIDE_MARK[sideName]}<b>${odds(o.odds)}</b></button>`;
    };
    return `<td class="pr-cell"><span class="pr-line"${overOnly ? ` title="DraftKings posts only a ${Math.round(over.line + 0.5)}+ line here, so it's Over only"` : ""}>${line}${overOnly ? "<sup>+</sup>" : ""}</span><span class="pr-sides">${side("over", over)}${side("under", under)}</span></td>`;
  }

  function boardHTML(game) {
    if (windowState(game) === "upcoming") {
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
        ${MARKETS.map((m) => cellHTML(game, p, m, placed)).join("")}</tr>`).join("") : `<tr><td colspan="${MARKETS.length + 1}" class="pr-note">No players match.</td></tr>`;
    return `
      <div class="pr-sub"><h3>Game winner</h3></div>
      ${moneylineHTML(game, entry, placed)}
      <div class="pr-sub pr-sub--tools"><h3>Player lines</h3>
        <div class="pr-tools"><div class="pr-chips">${filters}</div>
          <input class="pr-search" type="search" placeholder="Find a player" value="${esc(st.query)}" data-pr-input="search" aria-label="Find a player"></div></div>
      <div class="pr-tablewrap"><table class="pr-table">
        <thead><tr><th scope="col">Player</th>${MARKETS.map((m) => `<th scope="col"><abbr title="${m.label}">${m.short}</abbr></th>`).join("")}</tr></thead>
        <tbody>${rows}</tbody></table></div>
      <p class="pr-note pr-note--small"><span class="pr-legend">${SIDE_MARK.over} Over</span> <span class="pr-legend">${SIDE_MARK.under} Under</span>. Lines refresh about every 15 minutes. If a price moves before you place, you'll be asked to confirm the new one.</p>`;
  }

  /* ---------- Builder ("Slips") ---------- */
  function ticketHTML(s, i) {
    const what = s.kind === "moneyline" ? `<b>${esc(s.team_abbr)} to win</b>`
      : `<b>${esc(s.player_name)}</b><span>${s.side === "over" ? "Over" : "Under"} ${esc(s.line)} ${MARKET[s.market].label}</span>`;
    const single = st.mode === "singles";
    return `<li class="pr-ticket${s.error ? " has-error" : ""}${s.moved ? " has-moved" : ""}">
      <div class="pr-ticket__top">
        ${s.kind === "moneyline" ? `<span class="pr-shot pr-shot--logo pr-shot--sm"><img src="${logo(s.team_abbr)}" alt=""></span>` : shot(s.espn_athlete_id, " pr-shot--sm")}
        <div class="pr-ticket__what">${what}<small>${esc(s.game)}</small></div>
        <span class="pr-ticket__odds">${odds(s.odds)}</span>
        <button class="pr-x" type="button" data-pr="remove" data-i="${i}" aria-label="Remove this pick">×</button>
      </div>
      ${s.moved ? `<p class="pr-ticket__flag">Price updated to ${odds(s.odds)}${s.kind === "prop" ? ` at ${esc(s.line)}` : ""}. Placing confirms the new price.</p>` : ""}
      ${s.error ? `<p class="pr-ticket__err">${esc(s.error)}</p>` : ""}
      ${single ? `<div class="pr-ticket__wager">
        <label><span class="visually-hidden">Stake</span><input type="number" inputmode="numeric" min="${st.limits.min_bet}" max="${st.limits.max_bet}" step="1" value="${esc(s.wager)}" data-pr-input="wager" data-i="${i}"></label>
        <span class="pr-quick">${QUICK.map((q) => `<button type="button" data-pr="quick" data-i="${i}" data-v="${q}">${q}</button>`).join("")}</span>
        <span class="pr-ticket__ret">Pays <b data-ret="${i}">${cr(s.wager ? calc(s.wager, [s.odds]).payout : 0)}</b></span></div>` : ""}
    </li>`;
  }

  function parlayFootHTML() {
    const t = slipTotals();
    const c = t.calc;
    const n = st.slip.length;
    return `<div class="pr-parlay">
      <div class="pr-ticket__wager">
        <label><span class="pr-parlay__lbl">Stake</span><input type="number" inputmode="numeric" min="${st.limits.min_bet}" max="${st.limits.max_bet}" step="1" value="${esc(st.stake)}" data-pr-input="stake"></label>
        <span class="pr-quick">${QUICK.map((q) => `<button type="button" data-pr="stake" data-v="${q}">${q}</button>`).join("")}</span>
      </div>
      <p class="pr-parlay__mult"><span>${n} leg${n === 1 ? "" : "s"} · <b>${mult(st.limits.multipliers[Math.min(n, st.limits.max_legs) - 1] || 1)}</b> multiplier</span>${multipliersTip()}</p>
      <p class="pr-parlay__math" data-calc>${calcLine(c)}</p>
    </div>`;
  }

  function calcLine(c) {
    if (!c || !c.legs) return "";
    return `Win ${cr(c.base)} × ${mult(c.multiplier)} = ${cr(c.boosted)}${c.capped ? ` <span class="pr-cap">capped at ${cr(c.cap)}</span>` : ""}`;
  }

  function quoteHTML() {
    if (!st.quote) return `<p class="pr-note pr-note--small">Checking the payout…</p>`;
    if (st.quote.error) return `<p class="pr-slip__warn">${esc(st.quote.error)}</p>`;
    if (st.quote.calc) {
      const c = st.quote.calc;
      return `<p class="pr-review__calc">If all ${c.legs} hit: ${cr(c.stake)} stake + ${cr(c.profit)} win = <b>${cr(c.payout)}</b></p>`;
    }
    const payout = st.quote.calcs.reduce((n, c) => n + c.payout, 0);
    return `<p class="pr-review__calc">If every pick hits, they pay <b>${cr(payout)}</b> in total.</p>`;
  }

  function builderHTML() {
    const modeSwitch = `<div class="segmented segmented--sm pr-mode" role="radiogroup" aria-label="Slip type">
      ${[["parlay", "Parlay"], ["singles", "Singles"]].map(([v, l]) => `<button class="segmented__btn" type="button" role="radio" aria-checked="${st.mode === v}" aria-selected="${st.mode === v}" data-pr="mode" data-v="${v}">${l}</button>`).join("")}</div>`;
    const modeNote = st.mode === "parlay"
      ? `One stake, up to ${st.limits.max_legs} legs. Every leg has to hit; more legs, bigger multiplier.`
      : "Every pick becomes its own slip with its own stake.";
    if (!st.slip.length) {
      return `<section class="pr-slip"><header class="pr-slip__head"><h2>Slips</h2><span>0 picks</span></header>
        ${modeSwitch}<p class="pr-note pr-note--small">${modeNote}</p>
        <p class="pr-note">Tap a price on the left to add it.</p>${messageHTML()}</section>`;
    }
    const problem = slipProblems();
    const t = slipTotals();
    const count = st.slip.length;
    const what = st.mode === "parlay" ? `a ${count}-leg parlay` : `${count} single${count === 1 ? "" : "s"}`;
    const foot = st.reviewing
      ? `<div class="pr-review" role="group" aria-label="Review">
          <p>Place ${what} for <b>${cr(t.total)}</b> credits? Confirmed slips can't be cancelled or refunded.</p>
          ${quoteHTML()}
          <div class="btn-row"><button class="btn btn--accent" type="button" data-pr="confirm" ${st.busy || !st.quote || st.quote.error ? "disabled" : ""}>${st.busy ? "Placing…" : "Confirm"}</button>
          <button class="btn btn--ghost" type="button" data-pr="back" ${st.busy ? "disabled" : ""}>Edit</button></div></div>`
      : `<button class="btn btn--accent pr-slip__go" type="button" data-pr="review" ${problem ? "disabled" : ""}>Review ${what}</button>
         ${problem ? `<p class="pr-slip__warn">${esc(problem)}</p>` : ""}`;
    return `<section class="pr-slip">
      <header class="pr-slip__head"><h2>Slips</h2><span>${count}${st.mode === "parlay" ? `/${st.limits.max_legs}` : ""} pick${count === 1 ? "" : "s"}</span><button class="g-linkbtn" type="button" data-pr="clear">Clear</button></header>
      ${modeSwitch}<p class="pr-note pr-note--small">${modeNote}</p>
      ${messageHTML()}
      <ol class="pr-tickets">${st.slip.map(ticketHTML).join("")}</ol>
      ${st.mode === "parlay" ? parlayFootHTML() : ""}
      <div class="pr-slip__totals"><span>Stake <b data-total>${cr(t.total)}</b></span><span>Pays <b data-total-ret>${cr(t.payout)}</b></span></div>
      ${foot}
    </section>`;
  }

  function messageHTML() {
    if (!st.message) return "";
    return `<p class="pr-msg pr-msg--${st.message.tone}" role="${st.message.tone === "error" ? "alert" : "status"}">${esc(st.message.text)}</p>`;
  }

  /* ---------- Your Predictions ---------- */
  function picsHTML(s) {
    const legs = s.legs.slice(0, 3);
    if (legs.length === 1) return legPic(legs[0]);
    return `<span class="sk-pics">${legs.map((l) => legPic(l, " pr-shot--sm")).join("")}${s.legs.length > 3 ? `<span class="sk-more">+${s.legs.length - 3}</span>` : ""}</span>`;
  }

  function slipCardHTML(s) {
    const legs = s.legs.slice(0, 3);
    return `<li class="sk sk--${s.status}${s.needs_action ? " needs-action" : ""}${s.claimed_at ? " is-claimed" : ""}">
      <a class="sk-main" href="#predictions/slip/${s.id}" aria-label="Open slip ${s.id}: ${esc(slipTitle(s).replace(/<[^>]+>/g, ""))}">
        ${picsHTML(s)}
        <span class="sk-body">
          <span class="sk-top"><b>${slipTitle(s)}</b>${statusChip(s)}</span>
          <small class="sk-sub">${cr(s.stake)} credits${s.legs_count > 1 ? ` · ${mult((s.calc || s.potential || {}).multiplier || 1)}` : ""} · ${esc(s.legs[0] ? s.legs[0].game : "")}${s.legs_count > 1 && new Set(s.legs.map((l) => l.game)).size > 1 ? " +" : ""}</small>
          ${legs.map((l) => `<span class="sk-leg">${s.legs_count > 1 ? `<span class="sk-leg__who">${esc(l.kind === "moneyline" ? `${l.team_abbr} ML` : nick(l.player_name))}</span>` : ""}${progressHTML(l, { compact: true })}</span>`).join("")}
          ${s.legs.length > 3 ? `<small class="sk-sub">+${s.legs.length - 3} more leg${s.legs.length - 3 === 1 ? "" : "s"}</small>` : ""}
        </span>
      </a>
      <div class="sk-side" data-note="${s.needs_action && s.claim_deadline ? `Claim by ${esc(new Date(s.claim_deadline).toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" }))}` : ""}">${actionButton(s)}</div>
    </li>`;
  }

  function mineHTML() {
    const list = (st.mine && st.mine.slips) || [];
    const waiting = list.filter((s) => s.needs_action).length;
    return `<section class="pr-mine" id="yourPredictions">
      <header class="pr-slip__head"><h2>Your predictions</h2>${waiting ? `<span class="sk-waiting">${waiting} to review</span>` : ""}<a class="g-linkbtn" href="#predictions/history">History</a></header>
      ${!st.mine ? `<p class="pr-note">Loading…</p>` : list.length ? `<ul class="sk-list">${list.map(slipCardHTML).join("")}</ul>`
        : `<p class="pr-note">No slips right now. Finished slips wait here for you to Cash Out or Dismiss (automatically after ${st.limits.claim_hours} hours).</p>`}
    </section>`;
  }

  /* ---------- Expanded slip ---------- */
  // Points over game time for a points leg (from the player's scoring plays).
  function pointsGraph(l) {
    if (l.market !== "player_points" || !Array.isArray(l.plays) || !l.plays.length) return "";
    // The clock is "10:51" above a minute and "26.0" (seconds) under one; reading "26.0" as 26 minutes put
    // late baskets before earlier ones and made the line run backwards. Elapsed game time, clamped to the period.
    const minute = (p) => {
      const c = String(p.clock || "0:00");
      const left = c.includes(":") ? Number(c.split(":")[0]) + Number(c.split(":")[1] || 0) / 60 : Number(c) / 60;
      const len = p.period <= 4 ? 12 : 5;
      const into = len - Math.min(len, Math.max(0, Number.isFinite(left) ? left : 0));
      return p.period <= 4 ? (p.period - 1) * 12 + into : 48 + (p.period - 5) * 5 + into;
    };
    const mine = l.plays.map((p, i) => ({ p, i }))
      .filter(({ p }) => p.scoring && p.points && String((p.athletes || [])[0]) === String(l.espn_athlete_id))
      .sort((a, b) => minute(a.p) - minute(b.p) || b.i - a.i)      // oldest first (the list is newest first)
      .map(({ p }) => p);
    const periods = Math.max(4, ...l.plays.map((p) => p.period || 0));
    const total = 48 + Math.max(0, periods - 4) * 5;
    const end = l.game_state === "final" ? total : Math.max(...l.plays.map(minute), 1);
    let pts = 0;
    const steps = [[0, 0]];
    mine.forEach((p) => { const x = minute(p); steps.push([x, pts]); pts += p.points; steps.push([x, pts]); });
    steps.push([end, pts]);
    const line = Number(l.line);
    const top = Math.max(line * 1.25, pts + 2, 4);
    const W = 320, H = 96, X = (x) => (Math.min(total, Math.max(0, x)) / total) * W, Y = (y) => H - (y / top) * H;
    const path = steps.map(([x, y], i) => `${i ? "L" : "M"}${X(x).toFixed(1)},${Y(y).toFixed(1)}`).join("");
    const qs = [12, 24, 36].map((q) => `<line x1="${X(q)}" x2="${X(q)}" y1="0" y2="${H}" class="gr-q"/>`).join("");
    return `<figure class="gr"><svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="${esc(l.player_name)} points over the game: ${pts} so far, line ${lineText(line)}">
        ${qs}<line x1="0" x2="${W}" y1="${Y(line)}" y2="${Y(line)}" class="gr-line"/><path d="${path}" class="gr-path"/></svg>
      <figcaption><span>Q1</span><span>Q2</span><span>Q3</span><span>Q4</span><em>— line ${esc(lineText(line))}</em></figcaption></figure>`;
  }

  function playsHTML(l) {
    if (l.kind !== "prop") return "";
    if (l.plays === null) return `<p class="pr-note pr-note--small">Play-by-play is loading…</p>`;
    if (!l.plays || !l.plays.length) return `<p class="pr-note pr-note--small">${l.game_state === "scheduled" || !l.game_state ? "Plays show up once the game starts." : `No plays involving ${esc(nick(l.player_name))} yet.`}</p>`;
    // Every play in one box, newest at the top. The box is as tall as the five newest plays;
    // older ones are a scroll away (sized in fitPlays after rendering).
    const more = l.plays.length > 5;
    return `<div class="sl-plays">
      <div class="sl-plays__head"><b>Play-by-play</b><small>${l.plays.length} play${l.plays.length === 1 ? "" : "s"} · newest first${more ? " · scroll for more" : ""}</small></div>
      <div class="sl-plays__scroll${more ? " is-scrollable" : ""}" data-plays-leg="${l.id}" ${more ? `tabindex="0" aria-label="Play-by-play for ${esc(nick(l.player_name))}, newest first. Scroll for older plays."` : ""}>
        <ol class="sl-plays__list">${l.plays.map((p) => `<li><span class="sl-plays__t">${esc(p.period > 4 ? "OT" : `Q${p.period}`)} ${esc(p.clock)}</span><span>${esc(p.text)}</span>${p.scoring ? `<em>+${p.points}</em>` : ""}</li>`).join("")}</ol>
      </div>
    </div>`;
  }

  function legDetailHTML(l) {
    const state = l.game_state === "live" ? `<span class="sk-chip is-live"><i></i>${esc(periodText(l))}</span>`
      : l.game_state === "final" ? `<span class="sk-chip">Final</span>` : `<span class="sk-chip">${esc(timeLabel(Date.parse(l.game_start)))}</span>`;
    return `<li class="sl-leg sl-leg--${l.status}">
      <div class="sl-leg__head">${legPic(l)}<span class="sl-leg__what"><b>${legWhat(l)}</b><small>${esc(l.game)} · ${odds(l.odds)}</small></span>${state}</div>
      ${progressHTML(l)}
      ${pointsGraph(l)}
      ${playsHTML(l)}
    </li>`;
  }

  function payoutHTML(s) {
    const c = s.calc || s.potential;
    if (s.status === "void") return `<p class="sl-calc__eq">Every leg was voided, so your ${cr(s.stake)} stake comes back on Cash Out.</p>`;
    if (!c || !c.legs) return "";
    const legs = s.legs.filter((l) => !["push", "void"].includes(l.status));
    const lines = legs.map((l) => `<li><span>${legWhat(l)}</span><span>${cr(s.stake)} at ${odds(l.odds)} wins ${cr(profit(s.stake, l.odds))}</span></li>`).join("");
    return `<section class="sl-calc g-panel" aria-label="Payout">
      <header class="sl-calc__head"><h2>Payout</h2>${multipliersTip()}</header>
      ${c.legs > 1 ? `<ul class="sl-calc__legs">${lines}</ul>` : ""}
      <p class="sl-calc__eq">${cr(c.base)} × ${mult(c.multiplier)} = <b>${cr(c.boosted)}</b>${c.capped ? `<br><small>Capped at ${cr(c.cap)}, what these legs pay as a straight parlay.</small>` : ""}</p>
      <p class="sl-calc__total">${cr(c.stake)} stake + ${cr(c.profit)} = <b>${cr(c.payout)}</b>${s.status === "pending" ? " if every leg hits" : s.status === "lost" ? " (missed)" : ""}</p>
      ${s.legs.length !== legs.length && s.status !== "pending" ? `<p class="pr-note pr-note--small">${s.legs.length - legs.length} leg${s.legs.length - legs.length === 1 ? "" : "s"} pushed or voided and didn't count.</p>` : ""}
    </section>`;
  }

  function detailHTML() {
    const back = `<a class="g-back" href="#predictions" data-pr="slip-back">‹ Back</a>`;
    if (st.detailError) return `${back}<p class="pr-note">${esc(st.detailError)}</p>`;
    const s = st.detail;
    if (!s || String(s.id) !== String(st.slipId)) return `${back}<p class="pr-note">Loading slip…</p>`;
    const placed = new Date(s.created_at).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
    const deadline = s.needs_action && s.claim_deadline ? `Claim by ${new Date(s.claim_deadline).toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" })} or it's done for you.` : "";
    return `${back}
      <div class="sl">
        <header class="sl-head">
          ${picsHTML(s)}
          <div><h1 class="page-title sl-title">${slipTitle(s)}</h1>
            <p class="sl-meta">${statusChip(s)}<span>Slip #${s.id} · ${cr(s.stake)} credits · placed ${esc(placed)}</span></p></div>
        </header>
        <ol class="sl-legs">${s.legs.map(legDetailHTML).join("")}</ol>
        ${payoutHTML(s)}
        <div class="sl-foot">${actionButton(s, true)}${deadline ? `<p class="pr-note pr-note--small">${esc(deadline)}</p>` : ""}</div>
      </div>`;
  }

  /* ---------- Slip History ---------- */
  function historyRowHTML(s) {
    const when = new Date(s.created_at).toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" });
    const result = s.status === "pending" ? `<span class="sh-net">Open</span>` : `<span class="sh-net ${s.net > 0 ? "is-up" : s.net < 0 ? "is-down" : ""}">${signed(s.net)}</span>`;
    const inner = `<span class="sh-when">${esc(when)}</span><span class="sh-what"><b>${slipTitle(s)}</b><small>${s.legs_count > 1 ? s.legs.map((l) => `${l.status === "won" ? "✓" : l.status === "lost" ? "✕" : "·"} ${legWhat(l)}`).join(" &nbsp; ") : esc(s.legs[0] ? s.legs[0].game : "")}</small></span>
      <span class="sh-stake">${cr(s.stake)}</span>${statusChip(s)}${result}`;
    return s.legacy ? `<li class="sh-row is-legacy" title="Placed before slips">${inner}</li>` : `<li><a class="sh-row" href="#predictions/slip/${s.id}">${inner}</a></li>`;
  }

  function historyHTML() {
    const back = `<a class="g-back" href="#predictions">‹ Predictions</a>`;
    const h = st.history;
    if (!h) return `${back}<h1 class="page-title">Slip history</h1><p class="pr-note">Loading…</p>`;
    const r = h.record || { won: 0, lost: 0, net: 0, total: 0 };
    const rows = h.slips.concat(h.next_before ? [] : h.legacy || []);
    return `${back}
      <h1 class="page-title">Slip history</h1>
      <p class="page-lede">Every slip you've placed. Stakes and cash-outs match your <a class="text-link" href="#account">credit history</a>.</p>
      <div class="pr-stats pr-stats--3">
        <div><small>Slips</small><b>${cr(r.total)}</b></div>
        <div><small>Record</small><b>${r.won}–${r.lost}</b></div>
        <div class="${r.net > 0 ? "is-up" : r.net < 0 ? "is-down" : ""}"><small>Net</small><b>${signed(r.net)}</b></div>
      </div>
      ${rows.length ? `<ul class="sh-list"><li class="sh-row sh-row--hd" aria-hidden="true"><span>Date</span><span>Slip</span><span>Stake</span><span>Status</span><span>Net</span></li>${rows.map(historyRowHTML).join("")}</ul>`
        : `<p class="pr-note">No slips yet. Build one on the <a class="text-link" href="#predictions">Predictions</a> board.</p>`}
      ${h.next_before ? `<div class="btn-row"><button class="btn btn--ghost" type="button" data-pr="more" ${st.historyBusy ? "disabled" : ""}>${st.historyBusy ? "Loading…" : "Load more"}</button></div>` : ""}`;
  }

  // Each play box shows exactly the five newest plays; the rest scroll inside it.
  function fitPlays(kept = {}) {
    root.querySelectorAll(".sl-plays__scroll.is-scrollable").forEach((box) => {
      const fifth = box.querySelectorAll("li")[4];
      if (fifth) box.style.maxHeight = `${fifth.offsetTop - box.querySelector("ol").offsetTop + fifth.offsetHeight + 1}px`;
      if (kept[box.dataset.playsLeg]) box.scrollTop = kept[box.dataset.playsLeg];
    });
  }
  window.addEventListener("resize", () => { if (active && st.view === "slip") fitPlays(); });

  /* ---------- Render ---------- */
  function render() {
    if (!active) return;
    const a = auth();
    const view = root.closest(".view");
    if (view) view.classList.toggle("is-sub", st.view !== "board");
    if (!a || !a.verified) { root.innerHTML = signedOutHTML(); return; }
    if (st.view === "slip") {
      const kept = {};                                   // live refreshes keep each play box where it was
      root.querySelectorAll("[data-plays-leg]").forEach((el) => { kept[el.dataset.playsLeg] = el.scrollTop; });
      root.innerHTML = detailHTML();
      fitPlays(kept);
      return;
    }
    if (st.view === "history") { root.innerHTML = historyHTML(); return; }

    const games = upcomingGames();
    if (!st.gameId || !games.some((g) => g.id === st.gameId)) {
      const firstOpen = games.find((g) => windowState(g) === "open");
      st.gameId = (firstOpen || games[0] || {}).id || null;
    }
    const game = games.find((g) => g.id === st.gameId);
    const focused = document.activeElement;
    const focusKey = focused && root.contains(focused) && focused.dataset.prInput === "search" ? "search" : null;
    const caret = focusKey ? focused.selectionStart : null;

    root.innerHTML = `
      ${summaryHTML()}
      <div class="pr-layout">
        <div class="pr-main">
          ${gameStripHTML(games)}
          ${game ? `<section class="pr-board" aria-label="${esc(game.awayName)} at ${esc(game.homeName)}">
            <header class="pr-board__head"><img src="${logo(game.away)}" alt=""><h2>${esc(nick(game.awayName))} <i>@</i> ${esc(nick(game.homeName))}</h2><img src="${logo(game.home)}" alt=""><span>${esc(timeLabel(game.start))}</span></header>
            ${boardHTML(game)}</section>` : ""}
        </div>
        <aside class="pr-side-col">${builderHTML()}${mineHTML()}</aside>
      </div>`;
    if (focusKey) {
      const el = root.querySelector('[data-pr-input="search"]');
      if (el) { el.focus(); try { el.setSelectionRange(caret, caret); } catch (e) { /* ignore */ } }
    }
  }

  // Typing a stake updates numbers in place so the field keeps focus.
  function updateTotals() {
    st.slip.forEach((s, i) => {
      const el = root.querySelector(`[data-ret="${i}"]`);
      if (el) el.textContent = cr(s.wager ? calc(s.wager, [s.odds]).payout : 0);
    });
    const t = slipTotals();
    const problem = slipProblems();
    const set = (sel, v) => { const el = root.querySelector(sel); if (el) el.innerHTML = v; };
    set("[data-total]", cr(t.total));
    set("[data-total-ret]", cr(t.payout));
    set("[data-calc]", calcLine(t.calc));
    const go = root.querySelector('[data-pr="review"]');
    if (go) go.disabled = Boolean(problem);
    let warn = root.querySelector(".pr-slip__warn");
    if (problem && !warn && go) { warn = document.createElement("p"); warn.className = "pr-slip__warn"; go.after(warn); }
    if (warn) { if (problem) warn.textContent = problem; else warn.remove(); }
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
    if (action === "mode") {
      st.mode = el.dataset.v === "singles" ? "singles" : "parlay";
      try { localStorage.setItem(MODE_KEY, st.mode); } catch (err) { /* ignore */ }
      st.reviewing = false; st.quote = null; st.message = null; render(); return;
    }
    if (action === "clear") { st.slip = []; st.reviewing = false; st.message = null; render(); return; }
    if (action === "remove") { st.slip.splice(Number(el.dataset.i), 1); st.reviewing = false; st.quote = null; render(); return; }
    if (action === "quick") { const s = st.slip[Number(el.dataset.i)]; if (s) { s.wager = Number(el.dataset.v); st.reviewing = false; render(); } return; }
    if (action === "stake") { st.stake = Number(el.dataset.v); st.reviewing = false; render(); return; }
    if (action === "review") { review(); return; }
    if (action === "back") { st.reviewing = false; st.quote = null; render(); return; }
    if (action === "confirm") { st.slip.forEach((s) => { s.moved = false; }); placeSlip(); return; }
    if (action === "claim") { e.preventDefault(); claimSlip(Number(el.dataset.id)); return; }
    if (action === "slip-back") {
      e.preventDefault();
      // Back to wherever the slip was opened from (Slip History, the board, a group...), with
      // the browser's own history; opened straight from a link, there's nowhere to go back to: the board.
      if (st.cameFrom) history.back(); else location.hash = "#predictions";
      return;
    }
    if (action === "more") { loadHistory(true).then(render); render(); return; }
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
        team_abbr: player.team_abbr, market: el.dataset.market, side: el.dataset.side, line: lineText(o.line), odds: o.odds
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
      st.reviewing = false; updateTotals();
    } else if (el.dataset.prInput === "stake") {
      st.stake = el.value === "" ? 0 : Math.floor(Number(el.value));
      st.reviewing = false; updateTotals();
    }
  });

  /* ---------- Lifecycle ---------- */
  async function refresh() {
    if (st.view === "slip") await Promise.all([loadDetail(), loadMine()]);
    else if (st.view === "history") await loadHistory();
    else await Promise.all([loadGames(), loadProps(), loadMine()]);
    render();
  }

  let lastHash = null;                     // the in-app page before this one (null right after the page loads)
  // Where Slip History was scrolled to, kept as you scroll (the router scrolls to the top before onRoute runs).
  window.addEventListener("scroll", () => { if (active && st.view === "history") st.historyScroll = window.scrollY; }, { passive: true });
  function onRoute() {
    const previous = lastHash;
    lastHash = location.hash || "#home";
    const parts = (location.hash || "").slice(1).split("/");
    const isHere = parts[0] === "predictions";
    if (!isHere) {
      if (active) { active = false; clearInterval(timer); timer = null; }
      return;
    }
    const view = parts[1] === "slip" && parts[2] ? "slip" : parts[1] === "history" ? "history" : "board";
    const returning = view === "history" && st.view === "slip" && st.history && previous && previous.startsWith("#predictions/slip/");
    if (view === "slip" && previous !== location.hash) st.cameFrom = previous;
    const changed = !active || view !== st.view || (view === "slip" && parts[2] !== st.slipId);
    st.view = view;
    st.slipId = view === "slip" ? decodeURIComponent(parts[2]) : null;
    if (view === "slip" && (!st.detail || String(st.detail.id) !== st.slipId)) { st.detail = null; st.detailError = ""; }
    if (!active) {
      active = true;
      timer = setInterval(() => {
        if (document.hidden) return;
        // Live slips refresh faster; the board every 30 seconds.
        if (st.view !== "history") refresh();
      }, 20000);
    }
    if (changed) {
      render(); refresh();
      // Back from a slip to Slip History: the same place in the list, with the pages already loaded.
      if (returning) { const y = st.historyScroll || 0; requestAnimationFrame(() => window.scrollTo(0, y)); }
      else window.scrollTo(0, 0);
    }
  }

  // The pick pieces Your Predictions uses, shared so other pages (the group Draft Board) show picks the same way.
  window.BluffPickCard = { legPic, legWhat, progressHTML, periodText, timeLabel, odds, sideMark: SIDE_MARK };

  window.addEventListener("hashchange", onRoute);
  window.addEventListener("bluff:auth", () => { if (active) { if (!st.mine) refresh(); else render(); } });
  window.addEventListener("bluff:inbox", () => { if (active && st.view === "board") loadMine().then(render); });
  onRoute();
})();
