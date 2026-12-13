/* Bluff — Stats hub: popular players, today's top players, league leaders, all 30 teams. */
(function () {
  "use strict";

  // "Eastern", "Eastern Conference", "East" → "east" (the API sends ESPN's "Eastern"/"Western").
  const confKey = (c) => { const v = String(c || "").trim().toLowerCase(); return v.startsWith("east") ? "east" : v.startsWith("west") ? "west" : ""; };

  const root = document.getElementById("statsRoot");
  if (!root) return;
  const N = () => window.BluffNBA;

  const STATS = [
    ["pts", "PTS", "Points"], ["reb", "REB", "Rebounds"], ["ast", "AST", "Assists"], ["stl", "STL", "Steals"],
    ["blk", "BLK", "Blocks"], ["fg_pct", "FG%", "Field goal %"], ["fg3_pct", "3P%", "Three-point %"],
    ["ft_pct", "FT%", "Free throw %"], ["ts_pct", "TS%", "True shooting %"],
  ];
  const st = {
    conference: "all", stat: "pts", position: "", healthy: false,
    teams: null, popular: null, top: null, leaders: null, error: "",
  };
  let active = false;
  let timer = null;
  let liveTimer = null;

  // While a game is on, refresh just the Today's Top Players section every 30 seconds (the rest of the
  // page, and anything being typed in it, is left alone).
  async function refreshTop() {
    const t = st.top;
    if (!active || document.hidden || !t || !(t.games_started > t.games_final)) return;
    try { st.top = await N().getJSON("/api/nba/top-players", { maxAge: 20000 }); } catch (e) { return; }
    const sec = root.querySelector('[aria-labelledby="soTitle"]');
    if (!sec) return;
    const head = sec.querySelector(".nba-sec__head");
    sec.innerHTML = "";
    sec.appendChild(head);
    sec.insertAdjacentHTML("beforeend", topHTML());
    const note = head.querySelector(".nba-note");
    if (note) note.textContent = st.top.players.some((p) => p.live) ? "Updating live" : "Best all-around lines of today's games";
  }

  async function load() {
    const nba = N();
    const results = await Promise.allSettled([
      nba.getJSON("/api/nba/teams", { maxAge: 5 * 60000 }),
      nba.getJSON("/api/nba/popular-players", { maxAge: 5 * 60000 }),
      nba.getJSON("/api/nba/top-players", { maxAge: 20000 }),
    ]);
    if (results[0].status === "fulfilled") st.teams = results[0].value.teams;
    if (results[1].status === "fulfilled") st.popular = results[1].value;
    if (results[2].status === "fulfilled") st.top = results[2].value;
    st.error = results[0].status === "rejected" ? "Teams couldn't be loaded right now." : "";
    await Promise.all([loadLeaders(), loadRivals()]);
    render();
  }

  async function loadLeaders() {
    const qs = new URLSearchParams({ stat: st.stat, position: st.position, healthy: st.healthy ? "true" : "false", limit: "10" });
    try { st.leaders = await N().getJSON(`/api/nba/leaders?${qs}`, { maxAge: 5 * 60000 }); }
    catch (e) { st.leaders = { leaders: [] }; }
  }

  function popularHTML() {
    const nba = N();
    const data = st.popular;
    if (!data) return `<p class="nba-note">Loading players…</p>`;
    if (!data.players.length) return `<p class="nba-note">Player data is still loading on the server. Check back in a few minutes.</p>`;
    return `<div class="pop-grid">${data.players.map((p) => {
      const s = p.season || {};
      return `<a class="pop-card" href="#players/${encodeURIComponent(p.id)}" style="${nba.teamStyle(p.team)}">
        <span class="pop-card__shot"><img src="${nba.headshot(p.id)}" alt="" loading="lazy" onerror="this.remove()"></span>
        ${p.team ? `<img class="pop-card__logo" src="${nba.logo(p.team.abbr)}" alt="">` : ""}
        <span class="pop-card__body"><b>${nba.esc(p.name)}</b><small>${nba.esc([p.team && p.team.name, (p.positions || []).join("/")].filter(Boolean).join(" · "))}</small>
          <span class="pop-card__line"><span><em>${nba.fmt(s.pts)}</em>PTS</span><span><em>${nba.fmt(s.reb)}</em>REB</span><span><em>${nba.fmt(s.ast)}</em>AST</span></span></span>
      </a>`;
    }).join("")}</div>`;
  }

  // Today's Top Players: the 3 best lines of the current NBA day, ranked on the server by Game Score
  // (efficiency, defense and turnovers count, not just points) plus small bonuses for rare feats.
  // Live games count with their current numbers and the list refreshes while a game is on.
  function topHTML() {
    const nba = N();
    const t = st.top;
    if (t === null) return `<p class="nba-note">Loading…</p>`;
    const players = (t && t.players) || [];
    if (!players.length) {
      const msg = !t.games_today ? "No NBA games today. Today's top players appear here once games tip off."
        : !t.games_started ? "Today's games haven't tipped off yet. The top players appear here as soon as they do."
        : "No box scores yet. The top players appear as soon as the first stats come in.";
      return `<p class="nba-note">${msg}</p>`;
    }
    const cards = players.map((s) => `
      <a class="so-card${s.live ? " is-live" : ""}" href="#players/${encodeURIComponent(s.player_id)}/last-game/${encodeURIComponent(s.game_id)}">
        <span class="so-card__shot"><img src="${nba.headshot(s.player_id)}" alt="" loading="lazy" onerror="this.remove()"></span>
        <span class="so-card__body">
          <span class="so-card__eyebrow"><img src="${nba.logo(s.team)}" alt="">${nba.esc(s.team)} vs ${nba.esc(s.opponent)} · ${s.live ? `<span class="so-live">Live ${nba.esc(s.clock.replace(/^Final$/, ""))}</span>` : "Final"}</span>
          <b>${nba.esc(s.headline)}</b><span class="so-card__name">${nba.esc(s.name)}</span><small>${nba.esc(s.statline)}</small>
        </span>
      </a>`).join("");
    const fewer = players.length < 3 ? `<p class="nba-note nba-note--small">Only ${players.length} player${players.length === 1 ? " has" : "s have"} played so far today. More appear as games tip off.</p>` : "";
    return `<div class="so-grid">${cards}</div>${fewer}`;
  }

  function leadersHTML() {
    const nba = N();
    const statInfo = STATS.find((x) => x[0] === st.stat);
    const chips = STATS.map(([key, short, label]) => `<button class="pr-chip${st.stat === key ? " is-on" : ""}" type="button" data-st="stat" data-v="${key}" aria-pressed="${st.stat === key}" title="${label}">${short}</button>`).join("");
    const rows = (st.leaders && st.leaders.leaders) || [];
    const isPct = st.stat.endsWith("_pct");
    const body = rows.length ? rows.map((r) => `<tr>
        <td class="ld-rank">${r.rank <= 3 ? nba.trophy({ rank: r.rank }) : `<span class="ld-num">${r.rank}</span>`}</td>
        <th scope="row"><a class="ld-player" href="#players/${encodeURIComponent(r.id)}"><span class="pr-shot"><img src="${nba.headshot(r.id)}" alt="" loading="lazy" onerror="this.remove()"></span>
          <span><b>${nba.esc(r.name)}</b><small>${nba.esc(r.team || "")}${(r.positions || []).length ? ` · ${nba.esc(r.positions.join("/"))}` : ""}${r.injured ? ` · <span class="ld-inj">Injured</span>` : ""}</small></span></a></th>
        <td class="ld-gp">${r.gp ?? "—"}</td>
        <td class="ld-val">${isPct ? nba.pct(r.value) : nba.fmt(r.value)}</td></tr>`).join("")
      : `<tr><td colspan="4" class="nba-note">${st.leaders ? "No qualified players match these filters yet." : "Loading…"}</td></tr>`;
    return `
      <div class="ld-tools">
        <div class="pr-chips" role="group" aria-label="Stat">${chips}</div>
        <div class="ld-filters">
          <label class="ld-select"><span class="visually-hidden">Position</span>
            <select data-st="position">
              ${[["", "All positions"], ["G", "Guards"], ["F", "Forwards"], ["C", "Centers"]].map(([v, l]) => `<option value="${v}"${st.position === v ? " selected" : ""}>${l}</option>`).join("")}
            </select></label>
          <label class="ld-toggle"><input type="checkbox" data-st="healthy" ${st.healthy ? "checked" : ""}> Hide injured</label>
        </div>
      </div>
      <div class="ld-wrap"><table class="ld-table">
        <caption class="visually-hidden">${statInfo[2]} leaders</caption>
        <thead><tr><th scope="col">Rank</th><th scope="col">Player</th><th scope="col">GP</th><th scope="col">${statInfo[1]}</th></tr></thead>
        <tbody>${body}</tbody></table></div>
      <p class="nba-note nba-note--small">Qualified players only, using the NBA's leaderboard minimums (70% of games; minimum makes for shooting percentages). ${nba.updatedNote(st.leaders && st.leaders.updated)}</p>`;
  }

  function teamCard(t) {
    const nba = N();
    return `<a class="team-card" href="#teams/${encodeURIComponent(t.abbr)}" style="${nba.teamStyle(t)}">
      <img class="team-card__logo" src="${nba.logo(t.abbr)}" alt="">
      <span class="team-card__body"><small>${nba.esc(t.location)}</small><b>${nba.esc(t.short)}</b>
        <span class="team-card__meta">${t.record ? nba.esc(t.record) : ""}${t.conference_rank ? ` · ${nba.ordinal(t.conference_rank)} ${t.conference && t.conference.startsWith("East") ? "East" : "West"}` : ""}</span></span>
    </a>`;
  }

  function teamsHTML() {
    if (!st.teams) return `<p class="nba-note">${st.error || "Loading teams…"}</p>`;
    if (!st.teams.length) return `<p class="nba-note">The team list is still loading on the server.</p>`;
    const groups = [["Eastern Conference", "east"], ["Western Conference", "west"]];
    const toggle = [["all", "All teams"], ["east", "East"], ["west", "West"]].map(([v, l]) =>
      `<button class="segmented__btn" role="tab" type="button" aria-selected="${st.conference === v}" data-st="conf" data-v="${v}">${l}</button>`).join("");
    const sections = groups.filter(([, key]) => st.conference === "all" || st.conference === key).map(([label, key]) => {
      const teams = st.teams.filter((t) => confKey(t.conference) === key).sort((a, b) => (a.conference_rank || 99) - (b.conference_rank || 99) || a.name.localeCompare(b.name));
      const unknown = st.teams.filter((t) => !confKey(t.conference));
      return `<section class="conf"><h3 class="conf__title">${label}<small>${teams.length} teams</small></h3>
        <div class="team-grid">${teams.map(teamCard).join("")}</div>
        ${label === "Western Conference" && unknown.length ? `<div class="team-grid">${unknown.map(teamCard).join("")}</div>` : ""}</section>`;
    }).join("");
    return `<div class="segmented" role="tablist" aria-label="Conference">${toggle}</div>${sections}`;
  }

  // After pressing Compare on a profile: who's selected, and a list to pick the rival from.
  // Cards open profiles; the comparison starts from the rival's own Compare button.
  function compareHTML() {
    const nba = N();
    const sel = nba.compareSelection();
    if (!sel) return "";
    const isTeam = sel.kind === "team";
    let list = "";
    if (isTeam) {
      list = `<div class="cmp-pick">${(st.teams || []).filter((t) => t.abbr !== sel.id).map((t) => `
        <a class="cmp-pick__item" href="#teams/${encodeURIComponent(t.abbr)}"><img src="${nba.logo(t.abbr)}" alt=""><span>${nba.esc(t.short || t.name)}</span></a>`).join("")}</div>`;
    } else {
      const followed = nba.follows.items.filter((f) => f.kind === "player" && String(f.id) !== String(sel.id)).map((f) => ({ id: f.id, name: f.nickname || f.name, team: f.team }));
      const scorers = ((st.rivals && st.rivals.leaders) || []).filter((r) => String(r.id) !== String(sel.id)).map((r) => ({ id: r.id, name: r.name, team: r.team }));
      const seen = new Set();
      const people = [...followed, ...scorers].filter((p) => (seen.has(String(p.id)) ? false : seen.add(String(p.id)))).slice(0, 12);
      list = people.length ? `<div class="cmp-pick">${people.map((p) => `
        <a class="cmp-pick__item" href="#players/${encodeURIComponent(p.id)}"><span class="pr-shot"><img src="${nba.headshot(p.id)}" alt="" loading="lazy" onerror="this.remove()"></span><span>${nba.esc(p.name)}<small>${nba.esc(p.team || "")}</small></span></a>`).join("")}</div>`
        : `<p class="nba-note">Search for a player at the top, then press Compare on their profile.</p>`;
    }
    return `<section class="cmp-banner" aria-live="polite">
      <div class="cmp-banner__head">
        ${isTeam ? `<img class="cmp-banner__img" src="${nba.logo(sel.id)}" alt="">` : `<span class="pr-shot cmp-banner__img"><img src="${nba.headshot(sel.id)}" alt="" onerror="this.remove()"></span>`}
        <div><b>Selection saved: ${nba.esc(sel.name)}</b><span>Select rival ${isTeam ? "team" : "player"}: open their ${isTeam ? "team page" : "profile"} and press Compare.</span></div>
        <button class="btn btn--ghost btn--sm" type="button" data-compare="cancel">Cancel</button>
      </div>
      <p class="cmp-banner__sub">${isTeam ? "All teams" : "Players you follow, then the league's top scorers"}</p>
      ${list}
    </section>`;
  }

  async function loadRivals() {
    try { st.rivals = await N().getJSON("/api/nba/leaders?stat=pts&position=&healthy=false&limit=12", { maxAge: 5 * 60000 }); }
    catch (e) { st.rivals = { leaders: [] }; }
  }

  function render() {
    if (!active) return;
    root.innerHTML = `
      <div class="nba-hero">
        <h1 class="page-title" id="statsTitle">Stats</h1>
        <p class="page-lede">League leaders, today's best performances and every NBA team. Search any team or player from the bar at the top.</p>
      </div>
      ${compareHTML()}
      <section class="nba-sec" aria-labelledby="popTitle">
        <header class="nba-sec__head"><h2 class="block__title" id="popTitle">${st.popular && st.popular.source === "searches" ? "Most searched players" : "Popular players"}</h2></header>
        ${popularHTML()}
      </section>
      <section class="nba-sec" aria-labelledby="soTitle">
        <header class="nba-sec__head"><h2 class="block__title" id="soTitle">Today's Top Players</h2><span class="nba-note nba-note--small" title="Ranked by Game Score: points, efficiency, rebounds, assists, steals, blocks, turnovers and fouls, plus bonuses for rare feats">${st.top && st.top.players && st.top.players.some((p) => p.live) ? "Updating live" : "Best all-around lines of today's games"}</span></header>
        ${topHTML()}
      </section>
      <section class="nba-sec" aria-labelledby="ldTitle">
        <header class="nba-sec__head"><h2 class="block__title" id="ldTitle">League leaders</h2></header>
        ${leadersHTML()}
      </section>
      <section class="nba-sec" aria-labelledby="teamsTitle">
        <header class="nba-sec__head"><h2 class="block__title" id="teamsTitle">NBA teams</h2></header>
        ${teamsHTML()}
      </section>`;
  }

  root.addEventListener("click", async (e) => {
    const el = e.target.closest("[data-st]");
    if (!el || el.tagName === "SELECT" || el.tagName === "INPUT") return;
    if (el.dataset.st === "conf") { st.conference = el.dataset.v; render(); }
    if (el.dataset.st === "stat") { st.stat = el.dataset.v; st.leaders = null; render(); await loadLeaders(); render(); }
  });
  root.addEventListener("change", async (e) => {
    const el = e.target;
    if (el.dataset.st === "position") st.position = el.value;
    else if (el.dataset.st === "healthy") st.healthy = el.checked;
    else return;
    st.leaders = null;
    render();
    await loadLeaders();
    render();
  });

  function onRoute() {
    const here = (location.hash || "").slice(1).split("/")[0] === "stats";
    if (here && !active) {
      active = true;
      document.title = "Stats — Bluff";
      render();
      load();
      timer = setInterval(() => { if (!document.hidden) load(); }, 5 * 60000);
      liveTimer = setInterval(refreshTop, 30000);
    } else if (!here && active) {
      active = false;
      clearInterval(timer);
      clearInterval(liveTimer);
    }
  }
  window.addEventListener("hashchange", onRoute);
  window.addEventListener("bluff:compare", () => { if (active) render(); });
  onRoute();
})();
