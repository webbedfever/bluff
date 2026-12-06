/* Bluff — Scores tab.
 *
 * #scores          the day's games
 * #scores/<id>     one game: header, play-by-play by period, live box score
 *
 * All data comes from Bluff's backend caches (/api/games and
 * /api/games/<id>/view). The page asks with ?since=<stamp>, so while nothing
 * has changed the server answers with a few bytes. Switching teams in the box
 * score uses data already on the page: no network request.
 */
(function () {
  "use strict";

  const root = document.getElementById("scoresRoot");
  if (!root) return;

  const API = () => (window.BluffAuth && window.BluffAuth.API_BASE) || "";
  const logo = (abbr) => `assets/logos/${(window.BluffTeamLogos || {})[abbr] || ""}`;
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  // PF (fouls) sits with the main numbers so foul trouble is visible without scrolling the table sideways.
  const MAIN_STATS = ["PTS", "REB", "AST", "STL", "BLK", "PF"];
  const SHOOTING = ["FG", "3PT", "FT"];
  const STAT_TITLES = {
    MIN: "Minutes", PTS: "Points", REB: "Rebounds", AST: "Assists", STL: "Steals", BLK: "Blocks",
    FG: "Field goals", "3PT": "Three-pointers", FT: "Free throws", OREB: "Offensive rebounds",
    DREB: "Defensive rebounds", TO: "Turnovers", PF: "Personal fouls", "+/-": "Plus/minus"
  };

  const st = {
    mode: null,            // "list" | "game"
    gameId: null,
    view: null,            // last full payload
    team: null,            // "away" | "home"
    period: null,          // selected period number, or "all"
    periodPinned: false,   // the person picked a period themselves
    day: 0,
    error: ""
  };
  let timer = null;
  let inFlight = false;

  /* ---------- Helpers ---------- */
  function periodName(n, short = false) {
    if (n <= 4) return short ? `Q${n}` : ["", "1st Quarter", "2nd Quarter", "3rd Quarter", "4th Quarter"][n];
    const ot = n - 4;
    return short ? (ot === 1 ? "OT" : `${ot}OT`) : (ot === 1 ? "Overtime" : `Overtime ${ot}`);
  }

  function statusText(h) {
    if (!h) return "";
    if (h.postponed) return "Postponed";
    if (h.status_state === "final") return h.period > 4 ? `Final/${periodName(h.period, true)}` : "Final";
    if (h.status_state === "scheduled") {
      const t = new Date(h.scheduled_start);
      if (window.BluffTime && window.BluffTime.startingSoon(h.scheduled_start, h.status_state, h.postponed)) return window.BluffTime.LABEL;
      return isNaN(t) ? "Upcoming" : t.toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" });
    }
    if (h.clock === "Halftime") return "Halftime";
    if (h.clock === "End of Period") return `End of ${periodName(h.period, true)}`;
    return `${periodName(h.period, true)} · ${h.clock || ""}`;
  }

  function hex(c, fallback) { return /^[0-9a-f]{6}$/i.test(String(c || "")) ? `#${c}` : fallback; }

  function shooting(value) {
    const m = String(value || "").match(/^(\d+)-(\d+)$/);
    if (!m) return { text: value ?? "—", pct: "" };
    const made = Number(m[1]); const att = Number(m[2]);
    return { text: `${made}/${att}`, pct: att ? `${Math.round((made * 1000) / att) / 10}%` : "—" };
  }

  function nickname(name) {
    const words = String(name || "").split(" ");
    return words[words.length - 1] === "Blazers" ? words.slice(-2).join(" ") : words[words.length - 1];
  }

  /* ---------- List ---------- */
  function localDate(offset) {
    const d = new Date();
    d.setDate(d.getDate() + offset);
    return [d.getFullYear(), String(d.getMonth() + 1).padStart(2, "0"), String(d.getDate()).padStart(2, "0")].join("-");
  }

  function renderList() {
    const games = ((window.BluffGames && window.BluffGames.list) || []).filter((g) => g.date === localDate(st.day));
    const days = [[-1, "Yesterday"], [0, "Today"], [1, "Tomorrow"]].map(([d, label]) =>
      `<button class="segmented__btn" role="tab" type="button" aria-selected="${st.day === d}" data-sc="day" data-day="${d}">${label}</button>`).join("");
    // Cards in the game banner's style: each side tinted with its team color.
    const rows = games.map((g) => {
      const h = { status_state: g.status_state, period: g.period, clock: g.time, scheduled_start: g.scheduled_start, postponed: g.postponed };
      const live = g.status_state === "in_progress";
      const showScore = g.status_state !== "scheduled";
      const as = Number(g.visitor_team_score) || 0;
      const hs = Number(g.home_team_score) || 0;
      const winner = g.status_state === "final" && as !== hs ? (as > hs ? "away" : "home") : null;
      const side = (key, abbr, name, score) => `<span class="sc-card__team sc-card__team--${key}${winner && winner !== key ? " is-loser" : ""}">
          <img src="${logo(abbr)}" alt="">
          <span class="sc-card__name"><b>${esc(nickname(name))}</b><small>${esc(abbr || "")}</small></span>
          ${showScore ? `<span class="sc-card__score">${score}</span>` : ""}</span>`;
      return `<a class="sc-card${live ? " is-live" : ""}" href="#scores/${encodeURIComponent(g.id)}" style="--away:${hex(g.visitor_color, "#333333")};--home:${hex(g.home_color, "#333333")}">
        ${side("away", g.visitor_abbreviation, g.visitor_team, as)}
        <span class="sc-card__mid">
          ${live ? `<span class="live-indicator"><span class="live-indicator__dot"></span>LIVE</span>` : ""}
          <span class="sc-card__status">${esc(statusText(h))}</span>
          ${g.special && g.special.label ? `<span class="special-tag">* ${esc(g.special.label)}</span>` : ""}
          <span class="sc-card__at">@</span>
        </span>
        ${side("home", g.home_abbreviation, g.home_team, hs)}
      </a>`;
    }).join("");
    root.innerHTML = `
      <div class="sc-listhead">
        <h1 class="page-title" id="scoresTitle">Scores</h1>
        <div class="segmented" role="tablist" aria-label="Choose day">${days}</div>
      </div>
      ${games.length ? `<div class="sc-cards">${rows}</div>` : `<p class="sc-note">${window.BluffGames ? "No games on this day." : "Loading games…"}</p>`}`;
  }

  /* ---------- Game page ---------- */
  async function loadView() {
    if (inFlight || !st.gameId) return;
    inFlight = true;
    const id = st.gameId;
    try {
      const since = st.view && st.view.game_id === id ? `?since=${encodeURIComponent(st.view.stamp)}` : "";
      const r = await fetch(`${API()}/api/games/${encodeURIComponent(id)}/view${since}`, { cache: "no-store" });
      if (id !== st.gameId) return;
      if (r.status === 404) { st.error = "This game couldn't be found."; st.view = null; render(); return; }
      if (!r.ok) throw new Error(String(r.status));
      const data = await r.json();
      if (data.unchanged) return;
      if (data.pending) { st.view = null; st.error = "Loading this game's box score… older games take a few seconds the first time."; st.pendingRetry = true; render(); return; }
      st.pendingRetry = false;
      const firstLoad = !st.view;
      st.view = data;
      st.error = "";
      if (firstLoad) st.team = "away";
      render();
    } catch (e) {
      if (!st.view) { st.error = "Couldn't load this game. Retrying…"; render(); }
    } finally {
      inFlight = false;
      schedule();
    }
  }

  // Live games refresh every 7 seconds (the server's own refresh rate);
  // others slowly, and a finished game stops once its final box score is in.
  function schedule() {
    clearTimeout(timer);
    if (st.mode !== "game") return;
    const h = st.view && st.view.header;
    let wait = 7000;
    if (!st.view && st.error) wait = st.pendingRetry ? 4000 : 60000;
    if (h && h.status_state === "scheduled") wait = 60000;
    if (h && h.status_state === "final") { if (st.view.summary_available) return; wait = 20000; }
    timer = setTimeout(() => { if (document.hidden) schedule(); else loadView(); }, wait);
  }

  function headerHTML(v) {
    const h = v.header;
    const awayColor = hex(h.away.color, "#333333");
    const homeColor = hex(h.home.color, "#333333");
    const showScore = h.status_state !== "scheduled";
    const winner = h.status_state === "final" && h.away.score !== h.home.score ? (Number(h.away.score) > Number(h.home.score) ? "away" : "home") : null;
    const side = (t, key) => `
      <div class="sc-team sc-team--${key}${winner && winner !== key ? " is-loser" : ""}">
        <img class="sc-team__logo" src="${logo(t.abbr)}" alt="${esc(t.name)} logo">
        <div class="sc-team__name"><b>${esc(nickname(t.name))}</b><span>${esc(t.name)}${t.record ? ` · ${esc(t.record)}` : ""}</span></div>
        ${showScore ? `<span class="sc-team__score">${Number(t.score) || 0}</span>` : ""}
      </div>`;
    const periods = Math.max(4, (h.away.linescores || []).length, (h.home.linescores || []).length);
    const cols = Array.from({ length: periods }, (_, i) => i + 1);
    const line = (t) => `<tr><th scope="row">${esc(t.abbr)}</th>${cols.map((n) => `<td>${t.linescores[n - 1] ?? "–"}</td>`).join("")}<td class="sc-lines__t">${showScore ? Number(t.score) || 0 : "–"}</td></tr>`;
    return `
      <a class="g-back" href="#scores">‹ All scores</a>
      <header class="sc-head" style="--away:${awayColor};--home:${homeColor}">
        ${side(h.away, "away")}
        <div class="sc-mid">
          ${h.status_state === "in_progress" ? `<span class="live-indicator"><span class="live-indicator__dot"></span>LIVE</span>` : ""}
          <span class="sc-mid__status">${esc(statusText(h))}</span>
          ${h.special && h.special.label ? `<span class="special-tag">* ${esc(h.special.label)}</span>` : ""}
          <span class="sc-mid__at">@</span>
        </div>
        ${side(h.home, "home")}
      </header>
      ${showScore ? `<div class="sc-lines-wrap"><table class="sc-lines" aria-label="Points by period">
        <thead><tr><th scope="col"><span class="visually-hidden">Team</span></th>${cols.map((n) => `<th scope="col">${periodName(n, true)}</th>`).join("")}<th scope="col">T</th></tr></thead>
        <tbody>${line(h.away)}${line(h.home)}</tbody></table></div>` : ""}`;
  }

  function playsHTML(v) {
    const h = v.header;
    if (!v.plays.length) {
      return `<p class="sc-note">${h.status_state === "scheduled" ? "Play-by-play starts at tipoff." : h.status_state === "final" ? "The final play-by-play is loading." : "Waiting for the first plays…"}</p>`;
    }
    const periods = [...new Set(v.plays.map((p) => p.period))].filter(Boolean).sort((a, b) => a - b);
    const current = periods[periods.length - 1];
    if (!st.periodPinned || (st.period !== "all" && !periods.includes(st.period))) st.period = current;
    const chosen = st.period === "all" ? v.plays : v.plays.filter((p) => p.period === st.period);
    const away = h.away.abbr; const home = h.home.abbr;
    const tabs = [...periods.map((n) => [n, periodName(n, true)]), ["all", "All"]].map(([n, label]) =>
      `<button class="pr-chip${st.period === n ? " is-on" : ""}" type="button" data-sc="period" data-period="${n}" aria-pressed="${st.period === n}">${label}</button>`).join("");
    // Newest first, grouped under period headings.
    const list = [...chosen].reverse();
    let lastPeriod = null;
    const rows = list.map((p) => {
      const heading = st.period === "all" && p.period !== lastPeriod ? `<li class="sc-pbp__period">${esc(periodName(p.period))}</li>` : "";
      lastPeriod = p.period;
      return `${heading}<li class="sc-pbp__play${p.scoring ? " is-scoring" : ""}">
        <span class="sc-pbp__clock">${esc(p.clock)}</span>
        <span class="sc-pbp__team">${p.team ? `<img src="${logo(p.team)}" alt="${esc(p.team)}">` : ""}</span>
        <span class="sc-pbp__text">${esc(p.text)}</span>
        <span class="sc-pbp__score">${p.away_score != null ? `${p.away_score}–${p.home_score}` : ""}</span>
      </li>`;
    }).join("");
    return `
      <div class="sc-pbp__tabs" role="group" aria-label="Choose period">${tabs}</div>
      <div class="sc-pbp__legend"><span>${esc(away)}–${esc(home)}</span></div>
      <ol class="sc-pbp" tabindex="0" aria-label="Play-by-play, newest first">${rows}</ol>`;
  }

  const s_pf = (p) => (p && p.stats && p.stats.PF != null && p.stats.PF !== "" ? p.stats.PF : NaN);
  // 5 fouls: one more and they're out (NBA). 6: fouled out.
  const foulClass = (v) => { const n = Number(v); return n >= 6 ? " is-fouled-out" : n === 5 ? " is-foul-trouble" : ""; };

  function boxHTML(v, teamKey = st.team, opts = {}) {
    const h = v.header;
    if (!v.box.length) {
      return `<p class="sc-note">${h.status_state === "scheduled" ? "Player stats appear once the game starts." : v.archived ? "No box score is available for this game." : "Player stats are loading."}</p>`;
    }
    const abbr = teamKey === "home" ? h.home.abbr : h.away.abbr;
    const team = v.box.find((t) => t.team === abbr) || v.box[0];
    const action = opts.action || "data-sc";
    const toggle = [["away", h.away], ["home", h.home]].map(([key, t]) =>
      `<button class="segmented__btn" role="tab" type="button" aria-selected="${teamKey === key}" ${action}="team" data-team="${key}"><img src="${logo(t.abbr)}" alt="">${esc(nickname(t.name))}</button>`).join("");

    const extra = team.columns.filter((c) => !MAIN_STATS.includes(c) && !SHOOTING.includes(c));
    const head = `<tr><th scope="col" class="sc-box__player">Player</th>
      ${MAIN_STATS.map((c) => `<th scope="col"><abbr title="${STAT_TITLES[c]}">${c}</abbr></th>`).join("")}
      ${SHOOTING.map((c) => `<th scope="col" class="sc-box__shoot"><abbr title="${STAT_TITLES[c]}: made/attempted and percentage">${c}</abbr></th>`).join("")}
      ${extra.map((c) => `<th scope="col"><abbr title="${esc(STAT_TITLES[c] || c)}">${esc(c)}</abbr></th>`).join("")}</tr>`;

    let benchStarted = false;
    const rows = team.players.map((p) => {
      let divider = "";
      if (!p.starter && !benchStarted) { benchStarted = true; divider = `<tr class="sc-box__divider"><td colspan="${1 + MAIN_STATS.length + SHOOTING.length + extra.length}">Bench</td></tr>`; }
      // Name and headshot open the player's Bluff profile (by ESPN athlete id, never by name).
      const tag = p.id ? "a" : "span";
      const href = p.id ? ` href="#players/${encodeURIComponent(p.id)}" title="Open ${esc(p.name)}'s profile"` : "";
      const fouls = Number(s_pf(p));
      const who = `<th scope="row" class="sc-box__player"><${tag} class="sc-p${p.id ? " sc-p--link" : ""}"${href}>
          <span class="pr-shot">${p.headshot || p.id ? `<img src="${esc(p.id && window.BluffNBA ? window.BluffNBA.headshot(p.id) : p.headshot || `https://a.espncdn.com/i/headshots/nba/players/full/${encodeURIComponent(p.id)}.png`)}" alt="" loading="lazy" onerror="this.parentNode.classList.add('is-empty');this.remove()">` : ""}</span>
          <span><b>${esc(p.name)}</b><small>${esc(p.position || "")}${p.jersey ? ` · #${esc(p.jersey)}` : ""}${p.starter ? " · Starter" : ""}${p.ejected ? " · Ejected" : fouls >= 6 ? " · Fouled out" : ""}</small></span></${tag}></th>`;
      if (p.dnp) {
        return `${divider}<tr class="is-dnp${opts.highlight === p.id ? " is-me" : ""}">${who}<td colspan="${MAIN_STATS.length + SHOOTING.length + extra.length}" class="sc-box__dnp">${esc(p.reason ? `DNP · ${p.reason.toLowerCase()}` : "Did not play")}</td></tr>`;
      }
      const s = p.stats;
      return `${divider}<tr${opts.highlight === p.id ? ` class="is-me"` : ""}>${who}
        ${MAIN_STATS.map((c) => `<td class="sc-box__main${c === "PF" ? foulClass(s[c]) : ""}">${esc(s[c] ?? "—")}</td>`).join("")}
        ${SHOOTING.map((c) => { const x = shooting(s[c]); return `<td class="sc-box__shoot">${esc(x.text)}<small>${esc(x.pct)}</small></td>`; }).join("")}
        ${extra.map((c) => `<td>${esc(s[c] ?? "—")}</td>`).join("")}
      </tr>`;
    }).join("");

    const t = team.totals || {};
    const totals = `<tr class="sc-box__totals"><th scope="row" class="sc-box__player">Team</th>
      ${MAIN_STATS.map((c) => `<td>${esc(t[c] ?? "—")}</td>`).join("")}
      ${SHOOTING.map((c) => { const x = shooting(t[c]); return `<td class="sc-box__shoot">${esc(x.text)}<small>${esc(x.pct)}</small></td>`; }).join("")}
      ${extra.map((c) => `<td>${esc(t[c] ?? "")}</td>`).join("")}</tr>`;

    return `
      <div class="segmented sc-teamtoggle" role="tablist" aria-label="Choose team">${toggle}</div>
      <div class="sc-box-wrap"><table class="sc-box">
        <thead>${head}</thead><tbody>${rows}</tbody><tfoot>${totals}</tfoot>
      </table></div>
      <p class="sc-note sc-note--small">FG, 3PT and FT show makes/attempts and percentage. Stats come from the official box score as it updates; a player listed "DNP" did not play.</p>`;
  }

  function renderGame() {
    if (st.error && !st.view) {
      root.innerHTML = `<a class="g-back" href="#scores">‹ All scores</a><p class="sc-note">${esc(st.error)}</p>`;
      return;
    }
    if (!st.view) { root.innerHTML = `<a class="g-back" href="#scores">‹ All scores</a><p class="sc-note">Loading game…</p>`; return; }
    const v = st.view;

    // Keep the play list's scroll position across live refreshes.
    const pbp = root.querySelector(".sc-pbp");
    const scroll = pbp ? pbp.scrollTop : 0;
    const boxWrap = root.querySelector(".sc-box-wrap");
    const boxScroll = boxWrap ? boxWrap.scrollLeft : 0;

    root.innerHTML = `
      <h1 class="visually-hidden" id="scoresTitle">${esc(v.header.away.name)} at ${esc(v.header.home.name)}</h1>
      ${headerHTML(v)}
      <div class="sc-grid">
        <section class="sc-panel sc-panel--box" aria-labelledby="scBoxTitle">
          <header class="sc-panel__head"><h2 id="scBoxTitle">Box score</h2>${v.header.status_state === "in_progress" ? `<span class="sc-live">Updates live</span>` : ""}</header>
          ${boxHTML(v)}
        </section>
        <section class="sc-panel sc-panel--pbp" aria-labelledby="scPbpTitle">
          <header class="sc-panel__head"><h2 id="scPbpTitle">Play-by-play</h2><span class="sc-count">${v.plays.length} plays</span></header>
          ${playsHTML(v)}
        </section>
      </div>`;

    const newPbp = root.querySelector(".sc-pbp");
    if (newPbp) newPbp.scrollTop = scroll;
    const newBox = root.querySelector(".sc-box-wrap");
    if (newBox) newBox.scrollLeft = boxScroll;
  }

  function render() {
    if (st.mode === "list") renderList();
    else if (st.mode === "game") renderGame();
  }

  /* ---------- Events ---------- */
  root.addEventListener("click", (e) => {
    const el = e.target.closest("[data-sc]");
    if (!el) return;
    const what = el.dataset.sc;
    if (what === "day") { st.day = Number(el.dataset.day); renderList(); }
    else if (what === "team") { st.team = el.dataset.team; renderGame(); }
    else if (what === "period") {
      st.period = el.dataset.period === "all" ? "all" : Number(el.dataset.period);
      st.periodPinned = true;
      const pbp = root.querySelector(".sc-pbp");
      if (pbp) pbp.scrollTop = 0;
      renderGame();
      const again = root.querySelector(".sc-pbp");
      if (again) again.scrollTop = 0;
    }
  });

  function onRoute() {
    const [section, detail] = (location.hash || "#home").slice(1).split("/");
    clearTimeout(timer);
    if (section !== "scores") { st.mode = null; return; }
    if (detail) {
      const id = decodeURIComponent(detail);
      if (st.gameId !== id) {
        st.gameId = id;
        st.view = null;
        st.error = "";
        st.period = null;
        st.periodPinned = false;
        st.team = "away";
      }
      st.mode = "game";
      render();
      loadView();
    } else {
      st.mode = "list";
      st.gameId = null;
      render();
    }
  }

  window.addEventListener("hashchange", onRoute);
  window.addEventListener("bluff:games", () => { if (st.mode === "list") renderList(); });
  document.addEventListener("visibilitychange", () => { if (!document.hidden && st.mode === "game") loadView(); });
  onRoute();
  // The player profile's Last Game section reuses the box score table.
  window.BluffScores = { boxHTML: (v, teamKey, opts) => boxHTML(v, teamKey, { action: "data-pp", ...(opts || {}) }), statusText, periodName };
})();
