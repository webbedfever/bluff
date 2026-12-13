/* Bluff — team page (#teams/MEM). One template for all 30 teams, filled from /api/nba/teams/<abbr>. */
(function () {
  "use strict";

  // The API sends ESPN's "Eastern"/"Western"; pages say "Eastern Conference".
  const confName = (c) => !c ? "" : /conference$/i.test(c) ? c : `${c} Conference`;

  const root = document.getElementById("teamRoot");
  if (!root) return;
  const N = () => window.BluffNBA;
  const TABS = [["overview", "Overview"], ["schedule", "Schedule"], ["roster", "Roster"], ["stats", "Stats"], ["news", "News"]];
  const st = { abbr: null, data: null, standings: null, tab: "overview", error: "", busy: false, full: null, showFull: false };
  let timer = null;

  async function load(force = false) {
    const nba = N();
    const abbr = st.abbr;
    try {
      if (force) nba.forget(`/api/nba/teams/${abbr}`);
      const [data, standings] = await Promise.all([
        nba.getJSON(`/api/nba/teams/${encodeURIComponent(abbr)}`, { maxAge: 60000 }),
        nba.getJSON("/api/standings", { maxAge: 5 * 60000 }).catch(() => []),
      ]);
      if (abbr !== st.abbr) return;
      st.data = data;
      st.standings = standings;
      st.error = "";
      document.title = `${data.team.name} — Bluff`;
    } catch (e) {
      if (abbr !== st.abbr) return;
      st.error = e.status === 404 ? "That team isn't in Bluff's NBA list." : "This team couldn't be loaded right now.";
    }
    render();
  }

  /* ---------- Derived from real results ---------- */
  function splits(recentAll) {
    // Home/road and streak from completed games in the schedule.
    const done = (st.data.recent || []);
    let streak = "";
    if (done.length && done[0].won != null) {
      const kind = done[0].won ? "W" : "L";
      let n = 0;
      for (const g of done) { if ((g.won ? "W" : "L") === kind) n += 1; else break; }
      streak = `${kind}${n}`;
    }
    return { streak, recentAll };
  }

  function gameTime(g) {
    const d = new Date(g.date);
    if (isNaN(d)) return "";
    if (window.BluffTime && window.BluffTime.startingSoon(d.getTime(), g.state, g.postponed)) return window.BluffTime.LABEL;
    const today = new Date();
    const sameDay = d.toDateString() === today.toDateString();
    const t = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    return sameDay ? `Tonight · ${t}` : `${d.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" })} · ${t}`;
  }

  /* ---------- Sections ---------- */
  function heroHTML() {
    const nba = N();
    const { team } = st.data;
    const following = nba.isFollowing("team", team.abbr);
    const facts = [];
    if (team.record) facts.push(`<span class="fact"><b>${nba.esc(team.record)}</b>Record</span>`);
    if (team.conference_rank && team.conference) facts.push(`<span class="fact"><b>${nba.ordinal(team.conference_rank)}</b>in the ${team.conference.startsWith("East") ? "East" : "West"}</span>`);
    const divPlace = (team.standing || "").match(/^(\d+)(?:st|nd|rd|th) in (?:the )?(\w+) Division/i);
    if (divPlace) facts.push(`<span class="fact"><b>${nba.ordinal(Number(divPlace[1]))}</b>${nba.esc(divPlace[2])}</span>`);
    const { streak } = splits();
    if (streak) facts.push(`<span class="fact${streak.startsWith("W") ? " is-w" : " is-l"}"><b>${streak}</b>Streak</span>`);
    const next = (st.data.upcoming || [])[0];
    const nextHTML = next ? (() => {
      const opp = next.opponent;
      const live = next.state === "in";
      const opensAt = new Date(Date.parse(next.date) - 4 * 3600000);
      return `<div class="th-next"><span class="th-next__label${live ? " is-live" : ""}">${live ? "Live now" : "Next game"}</span>
        <img src="${nba.logo(opp)}" alt=""><b>${next.at_home ? "vs." : "@"} ${nba.esc(opp)}</b>
        <span>${live ? `${nba.esc(st.data.team.abbr)} ${next.at_home ? next.home_score : next.away_score} – ${next.at_home ? next.away_score : next.home_score} ${nba.esc(opp)}` : nba.esc(gameTime(next))}</span>
        ${!live && opensAt > new Date() ? `<span class="th-next__note">· Predictions open ${opensAt.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}</span>` : ""}
        <a class="th-next__link" href="#scores/${encodeURIComponent(next.id)}">Game page</a></div>`;
    })() : "";
    return `
      <nav class="crumb" aria-label="Breadcrumb"><a href="#stats">Teams</a> › ${nba.esc(confName(team.conference) || "NBA")} › <span>${nba.esc(team.name)}</span></nav>
      <section class="th" style="${nba.teamStyle(team)}">
        <img class="th__wm" src="${nba.logo(team.abbr)}" alt="" aria-hidden="true">
        <div class="th__row">
          <img class="th__logo" src="${nba.logo(team.abbr)}" alt="${nba.esc(team.name)} logo">
          <div class="th__id">
            <span class="th__eyebrow">${nba.esc([confName(team.conference), team.division && `${team.division} Division`].filter(Boolean).join(" · "))}</span>
            <h1 class="th__name"><span>${nba.esc(team.location)}</span>${nba.esc(team.nickname || team.short)}</h1>
            <div class="th__facts">${facts.join("") || `<span class="fact">Record loading…</span>`}</div>
          </div>
          <div class="th__cta">
            ${nba.compareButton("team", team.abbr, team.name, team.abbr)}
            ${window.BluffFollowing ? window.BluffFollowing.bellHTML("team", team.abbr, team.name) : ""}
            <button class="btn ${following ? "btn--ghost" : "btn--accent"} th__follow" type="button" data-tm="follow" aria-pressed="${following}" ${st.busy ? "disabled" : ""}>
              <svg class="icon" aria-hidden="true"><use href="#i-star"/></svg>${following ? "Following" : "Follow Team"}</button>
            <span class="th__cta-note">${following ? "Pinned under Following in your sidebar" : "Adds the team to Following in your sidebar"}</span>
          </div>
        </div>
        ${nextHTML}
      </section>
      <nav class="tm-tabs" role="tablist" aria-label="Team sections">
        ${TABS.map(([k, l]) => `<button class="tm-tab${st.tab === k ? " is-on" : ""}" role="tab" type="button" aria-selected="${st.tab === k}" data-tm="tab" data-v="${k}">${l}</button>`).join("")}
      </nav>`;
  }

  function gameCard(g) {
    const nba = N();
    const me = st.data.team.abbr;
    const done = g.state === "post";
    const live = g.state === "in";
    const myScore = g.at_home ? g.home_score : g.away_score;
    const oppScore = g.at_home ? g.away_score : g.home_score;
    const d = new Date(g.date);
    return `<a class="tg${done ? "" : live ? " is-live" : " is-up"}" href="#scores/${encodeURIComponent(g.id)}">
      <span class="tg__top"><span>${live ? `<span class="live-indicator"><span class="live-indicator__dot"></span>LIVE</span>` : isNaN(d) ? "" : nba.esc(d.toLocaleDateString([], { month: "short", day: "numeric" }))}</span>
        ${done && g.won != null ? `<span class="tg__res ${g.won ? "is-w" : "is-l"}">${g.won ? "W" : "L"}</span>` : !done && !live && !isNaN(d) ? `<span>${nba.esc(d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }))}</span>` : ""}</span>
      <span class="tg__team"><img src="${nba.logo(g.opponent)}" alt="">${g.at_home ? "vs" : "@"} ${nba.esc(g.opponent)}${done || live ? `<b>${oppScore ?? ""}</b>` : ""}</span>
      <span class="tg__team"><img src="${nba.logo(me)}" alt="">${nba.esc(me)}${done || live ? `<b>${myScore ?? ""}</b>` : ""}</span>
      ${g.special && g.special.label ? `<span class="special-tag">* ${nba.esc(g.special.label)}</span>` : ""}
    </a>`;
  }

  function gamesHTML(limitRecent = 3, limitUp = 2) {
    const recent = (st.data.recent || []).slice(0, limitRecent).reverse();
    const up = (st.data.upcoming || []).slice(0, limitUp);
    const all = [...recent, ...up];
    if (!all.length) return `<p class="nba-note">The schedule is still loading on the server.</p>`;
    return `<div class="tg-row">${all.map(gameCard).join("")}</div>`;
  }

  function leadersHTML() {
    const nba = N();
    const L = st.data.leaders || {};
    const cards = [["pts", "Points"], ["reb", "Rebounds"], ["ast", "Assists"]].map(([k, label]) => {
      const p = L[k];
      if (!p) return `<div class="tl is-empty"><small>${label}</small><b>—</b><span>Not enough games yet</span></div>`;
      return `<a class="tl" href="#players/${encodeURIComponent(p.id)}"><span class="pr-shot tl__shot"><img src="${nba.headshot(p.id)}" alt="" loading="lazy" onerror="this.remove()"></span>
        <span><small>${label}</small><b>${nba.fmt(p.value)}</b><span>${nba.esc(p.name)}</span></span></a>`;
    }).join("");
    return `<div class="tl-row">${cards}</div>`;
  }

  function rosterHTML(limit) {
    const nba = N();
    const players = st.data.roster || [];
    if (!players.length) return `<p class="nba-note">The roster is still loading on the server.</p>`;
    const rows = players.slice(0, limit || players.length).map((p) => {
      const s = p.season || {};
      const inj = p.injury && p.injury.status;
      const following = nba.isFollowing("player", p.id);
      return `<tr>
        <th scope="row"><a class="rs-player" href="#players/${encodeURIComponent(p.id)}"><span class="pr-shot"><img src="${nba.headshot(p.id)}" alt="" loading="lazy" onerror="this.remove()"></span>
          <span><b>${nba.esc(p.name)}</b><small>${p.jersey ? `#${nba.esc(p.jersey)}` : ""}</small></span></a></th>
        <td>${nba.esc((p.positions || []).join("/") || "—")}</td>
        <td>${s.gp ?? "—"}</td><td>${nba.fmt(s.min)}</td><td class="rs-main">${nba.fmt(s.pts)}</td><td>${nba.fmt(s.reb)}</td><td>${nba.fmt(s.ast)}</td>
        <td>${nba.pct(s.fg_pct)}</td><td>${nba.pct(s.fg3_pct)}</td>
        <td>${inj ? `<span class="rs-tag is-out" title="${nba.esc(p.injury.detail || "")}">${nba.esc(inj)}</span>` : `<span class="rs-tag">Active</span>`}</td>
        <td><button class="rs-star${following ? " is-on" : ""}" type="button" data-tm="follow-player" data-id="${nba.esc(p.id)}" aria-pressed="${following}" aria-label="${following ? "Unfollow" : "Follow"} ${nba.esc(p.name)}"><svg class="icon" aria-hidden="true"><use href="#i-star"/></svg></button></td>
      </tr>`;
    }).join("");
    return `<div class="rs-wrap"><table class="rs-table">
      <thead><tr><th scope="col">Player</th><th scope="col">POS</th><th scope="col">GP</th><th scope="col">MIN</th><th scope="col">PTS</th><th scope="col">REB</th><th scope="col">AST</th><th scope="col">FG%</th><th scope="col">3P%</th><th scope="col">Status</th><th scope="col"><span class="visually-hidden">Follow</span>★</th></tr></thead>
      <tbody>${rows}</tbody></table></div>`;
  }

  function standingsHTML() {
    const nba = N();
    const team = st.data.team;
    const rows = (st.standings || []).filter((r) => r.conference === team.conference).sort((a, b) => a.conference_rank - b.conference_rank);
    if (!rows.length) return `<p class="nba-note">Standings are loading.</p>`;
    const me = rows.findIndex((r) => (r.team || {}).abbreviation === team.abbr);
    const start = Math.max(0, Math.min(me - 3, rows.length - 7));
    return `<table class="st-table"><thead><tr><th scope="col">Team</th><th scope="col">W</th><th scope="col">L</th><th scope="col">PCT</th></tr></thead><tbody>
      ${rows.slice(start, start + 7).map((r) => `<tr class="${(r.team || {}).abbreviation === team.abbr ? "is-me" : ""}${r.conference_rank === 7 || r.conference_rank === 11 ? " is-cut" : ""}">
        <td><a class="st-team" href="#teams/${encodeURIComponent((r.team || {}).abbreviation)}"><img src="${nba.logo((r.team || {}).abbreviation)}" alt="">${r.conference_rank} ${nba.esc(String((r.team || {}).name || "").split(" ").slice(-1)[0])}</a></td>
        <td>${r.wins}</td><td>${r.losses}</td><td>${Number(r.win_pct || 0).toFixed(3).replace(/^0/, "")}</td></tr>`).join("")}
    </tbody></table>`;
  }

  // Every stat shows its league rank among all 30 teams; trophies for the top 3 only.
  // Bars only for shooting percentages, where the bar is the percentage itself.
  // Rank bars (Per game and Advanced): where the team stands among all 30, not the stat itself.
  // 1st is a full bar and last an empty one, evenly in between; ties share a rank, so they share a bar.
  // The rank already accounts for direction (lowest is 1st for DRTG, points allowed, turnovers, TOV%).
  function rankFill(x) {
    if (!x.rank || !x.of) return null;
    return x.of > 1 ? ((x.of - x.rank) / (x.of - 1)) * 100 : 100;
  }

  function statRow(x, { rankBar = false } = {}) {
    const nba = N();
    const value = x.kind === "pct" ? nba.pct(x.value) : x.kind === "ratio" ? Number(x.value).toFixed(3).replace(/^0/, "") : nba.fmt(x.value);
    const tip = `${x.label}: ${nba.ordinal(x.rank)} of ${x.of} teams${x.higher_is_better ? "" : " (lower is better)"}`;
    const fill = rankBar && !x.bar ? rankFill(x) : null;
    return `<div class="ts-row${x.bar || fill !== null ? " has-bar" : ""}" title="${nba.esc(tip)}">
      <span>${nba.esc(x.label)}${x.calculated ? `<sup class="ts-calc" title="Calculated by Bluff">✱</sup>` : ""}</span>
      <b>${value}</b><em>${nba.rankBadge({ rank: x.rank, of: x.of })}</em>
      ${x.bar ? `<span class="ts-bar" aria-hidden="true"><i style="width:${Math.max(0, Math.min(100, x.value))}%"></i></span>` : ""}
      ${fill !== null ? `<span class="ts-bar ts-bar--rank" role="img" aria-label="${nba.esc(`${nba.ordinal(x.rank)} of ${x.of} in the league`)}" data-rank="${x.rank}" data-of="${x.of}"><i style="width:${fill.toFixed(1)}%"></i></span>` : ""}</div>`;
  }

  function teamStatsHTML(full) {
    const nba = N();
    const list = st.data.team_stats || [];
    if (!list.length) return `<p class="nba-note">Team stats are loading.</p>`;
    if (!full) {
      const pick = ["ppg", "opp_ppg", "fg_pct", "fg3_pct", "ft_pct", "net_rtg"];
      return `<div class="ts-list">${pick.map((k) => list.find((x) => x.key === k)).filter(Boolean).map(statRow).join("")}</div>`;
    }
    const groups = [
      ["Per game", list.filter((x) => x.kind === "count"), true],
      ["Shooting", list.filter((x) => x.bar), false],
      ["Advanced", list.filter((x) => x.calculated && !x.bar), true],
    ].filter(([, rows]) => rows.length);
    return groups.map(([title, rows, rankBar]) => `<h3 class="ts-group">${title}</h3>
        ${rankBar ? `<p class="ts-note">Bars show league standing among all ${rows[0].of} teams (1st full, last empty), not the stat itself.</p>` : ""}
        <div class="ts-list">${rows.map((x) => statRow(x, { rankBar })).join("")}</div>`).join("")
      + `<details class="ts-help"><summary>How the ✱ stats are calculated</summary>
        <p>${nba.esc(st.data.team_stats_note || "")}</p>
        <ul><li>Possessions ≈ FGA − OREB + TOV + 0.44 × FTA (team and opponents, averaged)</li>
          <li>ORTG = 100 × points ÷ possessions · DRTG = 100 × points allowed ÷ possessions · NetRtg = ORTG − DRTG</li>
          <li>Pace = possessions per game · TOV% = 100 × turnovers ÷ possessions · STL% = 100 × steals ÷ opponent possessions</li>
          <li>eFG% = (FGM + 0.5 × 3PM) ÷ FGA · TS% = points ÷ (2 × (FGA + 0.44 × FTA))</li>
          <li>OREB% = OREB ÷ (OREB + opponent DREB) · DREB% = DREB ÷ (DREB + opponent OREB) · AST% = assists ÷ FGM</li>
          <li>FTr = FTA ÷ FGA · 3PAr = 3PA ÷ FGA. Ranks: 1st is best (for DRTG, points allowed and turnovers, lowest is best). Ties share a place.</li></ul></details>`;
  }

  /* ---------- Full season schedule ---------- */
  async function loadFull() {
    const nba = N();
    const abbr = st.abbr;
    try {
      const data = await nba.getJSON(`/api/nba/teams/${encodeURIComponent(abbr)}/schedule`, { maxAge: 60000 });
      if (abbr === st.abbr) st.full = data;
    } catch (e) { if (abbr === st.abbr) st.full = { error: true, events: [] }; }
    render();
  }

  function fullScheduleHTML() {
    const nba = N();
    const data = st.full;
    if (!data) return `<p class="nba-note">Loading the full season…</p>`;
    if (data.error) return `<p class="nba-note">The full schedule couldn't be loaded right now.</p>`;
    if (!data.events.length) return `<p class="nba-note">The schedule is still loading on the server.</p>`;
    const me = st.data.team.abbr;
    const cup = `<svg class="fs-cup" viewBox="0 0 24 24" aria-label="Winner"><path d="M7 3.5h10v5a5 5 0 0 1-10 0z"/><path d="M12 13.5v4M8.5 20.5h7M10 17.5h4l.5 3h-5z"/></svg>`;
    let month = "";
    const rows = data.events.map((g) => {
      const d = new Date(g.date);
      const m = isNaN(d) ? "" : d.toLocaleDateString([], { month: "long", year: "numeric" });
      const head = m && m !== month ? `<li class="fs-month">${nba.esc((month = m))}</li>` : "";
      const live = g.state === "in";
      const done = Boolean(g.result);
      const side = (abbr, score) => `<span class="fs-team${g.winner === abbr ? " is-winner" : ""}"><img src="${nba.logo(abbr)}" alt="">${nba.esc(abbr)}${done || live ? `<b>${score ?? "–"}</b>` : ""}${g.winner === abbr ? cup : ""}</span>`;
      const status = live ? `<span class="live-indicator"><span class="live-indicator__dot"></span>LIVE</span>`
        : done ? `<span class="fs-res ${g.result === "W" ? "is-w" : "is-l"}">${g.result}</span>`
        : `<span class="fs-time">${isNaN(d) ? nba.esc(g.detail || "") : nba.esc(d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }))}</span>`;
      return `${head}<li><a class="fs-row${done ? (g.result === "W" ? " is-w" : " is-l") : live ? " is-live" : ""}" href="#scores/${encodeURIComponent(g.id)}">
        <span class="fs-date">${isNaN(d) ? "" : nba.esc(d.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" }))}</span>
        <span class="fs-match">${side(g.away, g.away_score)}<span class="fs-at">@</span>${side(g.home, g.home_score)}</span>
        ${status}</a></li>`;
    }).join("");
    return `<p class="fs-summary"><b>${data.wins}-${data.losses}</b> in ${data.wins + data.losses} games played · ${data.events.length - data.wins - data.losses} to go · results from ${nba.esc(me)}'s side</p>
      <ol class="fs-list">${rows}</ol>`;
  }

  function newsHTML(limit) {
    const nba = N();
    const items = (st.data.news || []).slice(0, limit || 6);
    if (!items.length) return `<p class="nba-note">No recent stories tagged with this team.</p>`;
    return `<div class="tn-list">${items.map((a) => `
      <a class="tn" href="${nba.esc(a.url || "#")}" target="_blank" rel="noopener">
        <span class="tn__img">${a.image ? `<img src="${nba.esc(a.image)}" alt="" loading="lazy" onerror="this.remove()">` : ""}</span>
        <span><b>${nba.esc(a.headline)}</b><small>${nba.esc(a.type || "")}${a.published ? ` · ${nba.esc(nba.timeAgo(a.published))}` : ""} · ESPN</small></span></a>`).join("")}</div>`;
  }

  const panel = (title, body, link) => `<section class="nba-panel"><header class="nba-panel__head"><h2>${title}</h2>${link || ""}</header>${body}</section>`;
  const tabLink = (tab, label) => `<button class="g-linkbtn" type="button" data-tm="tab" data-v="${tab}">${label}</button>`;

  function bodyHTML() {
    const nba = N();
    const u = st.data.updated || {};
    if (st.tab === "schedule" && st.showFull) {
      return panel("Full season schedule", fullScheduleHTML(), `<button class="g-linkbtn" type="button" data-tm="full-close">Back</button>`)
        + `<p class="nba-note nba-note--small">${nba.updatedNote(u.schedule)} Tap any game for its box score.</p>`;
    }
    if (st.tab === "schedule") {
      return `<div class="nba-col">${panel("Recent results", (st.data.recent || []).length ? `<div class="tg-row tg-row--wrap">${st.data.recent.map(gameCard).join("")}</div>` : `<p class="nba-note">No completed games yet.</p>`)}
        ${panel("Upcoming", (st.data.upcoming || []).length ? `<div class="tg-row tg-row--wrap">${st.data.upcoming.map(gameCard).join("")}</div>` : `<p class="nba-note">No upcoming games listed.</p>`,
          `<button class="btn btn--ghost btn--sm" type="button" data-tm="full">Full Schedule</button>`)}
        <p class="nba-note nba-note--small">${nba.updatedNote(u.schedule)}</p></div>`;
    }
    if (st.tab === "roster") return `${panel("Roster", rosterHTML(), nba.updatedNote(u.roster))}<p class="nba-note nba-note--small">Positions come from the team's depth chart; season averages are this season's regular season.</p>`;
    if (st.tab === "stats") return panel("Team stats · league ranks of 30", teamStatsHTML(true), nba.updatedNote(u.team_stats)) + panel("Team leaders", leadersHTML());
    if (st.tab === "news") return panel("News", newsHTML(6), nba.updatedNote(u.news));
    return `<div class="nba-grid">
      <div class="nba-col">
        ${panel("Games", gamesHTML(), `<button class="g-linkbtn" type="button" data-tm="full">Full schedule</button>`)}
        ${panel("Team leaders", leadersHTML(), tabLink("stats", "All stats"))}
        ${panel("Roster", rosterHTML(8), tabLink("roster", "Full roster"))}
      </div>
      <div class="nba-col">
        ${panel(`${nba.esc((st.data.team.conference || "Conference").replace(" Conference", ""))} standings`, standingsHTML(), `<a class="g-linkbtn" href="#stats">All teams</a>`)}
        ${panel("Team stats", teamStatsHTML(false), tabLink("stats", "All stats"))}
        ${panel("News", newsHTML(3), tabLink("news", "All news"))}
      </div>
    </div>`;
  }

  function render() {
    if (!st.abbr) return;
    if (st.error && !st.data) { root.innerHTML = `<nav class="crumb"><a href="#stats">Teams</a></nav><p class="nba-note">${N().esc(st.error)}</p>`; return; }
    if (!st.data) { root.innerHTML = `<nav class="crumb"><a href="#stats">Teams</a></nav><p class="nba-note">Loading team…</p>`; return; }
    root.innerHTML = heroHTML() + `<div class="tm-body" role="tabpanel">${bodyHTML()}</div>`;
  }

  async function toggleFollow(kind, id) {
    const nba = N();
    if (!window.BluffAuth || !window.BluffAuth.signedIn) { window.BluffAuth.requireLogin(location.hash); return; }
    st.busy = true;
    render();
    try { await nba.setFollow(kind, id, !nba.isFollowing(kind, id)); }
    catch (e) { alert(e.message); }   // eslint-disable-line no-alert
    st.busy = false;
    render();
  }

  root.addEventListener("click", (e) => {
    const el = e.target.closest("[data-tm]");
    if (!el) return;
    const what = el.dataset.tm;
    if (what === "full") { st.tab = "schedule"; st.showFull = true; render(); loadFull(); window.scrollTo({ top: root.querySelector(".tm-tabs").getBoundingClientRect().top + window.scrollY - 80, behavior: "smooth" }); return; }
    if (what === "full-close") { st.showFull = false; render(); return; }
    if (what === "tab") { st.tab = el.dataset.v; st.showFull = false; render(); window.scrollTo({ top: root.querySelector(".tm-tabs").getBoundingClientRect().top + window.scrollY - 80, behavior: "smooth" }); }
    else if (what === "follow") toggleFollow("team", st.data.team.abbr);
    else if (what === "follow-player") toggleFollow("player", el.dataset.id);
  });

  function onRoute() {
    const [section, detail] = (location.hash || "").slice(1).split("/");
    clearInterval(timer);
    if (section !== "teams" || !detail) { st.abbr = null; return; }
    const abbr = decodeURIComponent(detail).toUpperCase();
    if (abbr !== st.abbr) { st.abbr = abbr; st.data = null; st.error = ""; st.tab = "overview"; st.full = null; st.showFull = false; }
    render();
    N().loadFollows();
    load();
    timer = setInterval(() => { if (!document.hidden) { load(true); if (st.showFull) { N().forget(`/api/nba/teams/${st.abbr}/schedule`); loadFull(); } } }, 60000);
  }
  window.addEventListener("hashchange", onRoute);
  N().onFollows(() => { if (st.abbr && st.data) render(); });
  window.addEventListener("bluff:compare", () => { if (st.abbr && st.data) render(); });
  onRoute();
})();
