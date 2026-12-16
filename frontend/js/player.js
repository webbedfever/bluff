/* Bluff — player profile (#players/<ESPN id>).
 *
 * History, career and last-5 data come from the server's background cache;
 * switching between those views never refetches. Live stats and the
 * player's plays come from the existing 7-second game cache.
 */
(function () {
  "use strict";

  const root = document.getElementById("playerRoot");
  if (!root) return;
  const N = () => window.BluffNBA;
  const auth = () => window.BluffAuth;

  const CORE = [["pts", "PTS", "Points"], ["reb", "REB", "Rebounds"], ["ast", "AST", "Assists"], ["blk", "BLK", "Blocks"], ["stl", "STL", "Steals"]];
  const SHOOT = [["fg_pct", "FG%", "Field goal %"], ["fg3_pct", "3P%", "Three-point %"], ["ft_pct", "FT%", "Free throw %"], ["ts_pct", "TS%", "True shooting %"]];
  const st = { id: null, data: null, error: "", view: "season", season: "now", lastN: 5, live: null, nickEdit: false, nickError: "", busy: false,
    gameId: null, game: null, gameTeam: null, shotBusy: false, shotError: "" };
  let gameTimer = null;
  let pollTimer = null;
  let liveTimer = null;
  let refreshTimer = null;

  async function load(force = false) {
    const nba = N();
    const id = st.id;
    try {
      if (force) nba.forget(`/api/nba/players/${id}`);
      const data = await nba.getJSON(`/api/nba/players/${encodeURIComponent(id)}`, { maxAge: 30000 });
      if (id !== st.id) return;
      st.data = data;
      st.live = data.live;
      st.error = "";
      document.title = `${data.name} — Bluff`;
      // Profile still arriving from the background cache: check again shortly.
      clearTimeout(pollTimer);
      if (!data.profile_ready) pollTimer = setTimeout(() => load(true), 6000);
      scheduleLive();
    } catch (e) {
      if (id !== st.id) return;
      st.error = e.status === 404 ? "That player isn't on a current NBA roster." : "This player couldn't be loaded right now.";
    }
    render();
  }

  function scheduleLive() {
    clearInterval(liveTimer);
    if (!st.data || !st.data.live) return;
    liveTimer = setInterval(async () => {
      if (document.hidden || !st.id) return;
      try {
        const r = await fetch(`${auth().API_BASE}/api/nba/players/${encodeURIComponent(st.id)}/live`, { cache: "no-store" });
        if (!r.ok) return;
        const data = await r.json();
        st.live = data.live;
        if (!st.live) { clearInterval(liveTimer); render(); return; }
        renderLive();
      } catch (e) { /* keep the last values */ }
    }, 7000);
  }

  /* ---------- Header ---------- */
  // Big two-line name: first name small on top, the rest below ("Jaren" / "Jackson Jr.").
  function nameHTML(d) {
    const nba = N();
    const full = String(d.name || "");
    const first = String(d.first || "");
    if (first && full.startsWith(`${first} `)) {
      return `<span>${nba.esc(first)}</span>${nba.esc(full.slice(first.length + 1))}`;
    }
    return nba.esc(full);
  }

  function headerHTML() {
    const nba = N();
    const d = st.data;
    const team = d.team;
    const nickname = nba.follows.nicknames[d.id];
    const following = nba.isFollowing("player", d.id);
    const birth = d.birth && d.birth.country ? d.birth : null;
    const facts = [
      team ? `<a class="fact fact--link" href="#teams/${encodeURIComponent(team.abbr)}"><img src="${nba.logo(team.abbr)}" alt="">${nba.esc(team.name)}</a>` : `<span class="fact">Free agent</span>`,
      d.positions.length ? `<span class="fact"><b>${nba.esc(d.positions.join("/"))}</b></span>` : "",
      d.jersey ? `<span class="fact"><b>#${nba.esc(d.jersey)}</b></span>` : "",
      d.bio.height ? `<span class="fact">${nba.esc(nba.height(d.bio.height))}${d.bio.weight ? ` · ${nba.esc(nba.weight(d.bio.weight))}` : ""}</span>` : "",
      birth && birth.flag ? `<span class="fact fact--birth" title="Born in ${nba.esc(birth.country || birth.text)}"><span class="flag" role="img" aria-label="Born in ${nba.esc(birth.country)}">${birth.flag}</span></span>` : "",
      d.bio.age ? `<span class="fact">Age ${nba.esc(d.bio.age)}</span>` : "",
      d.injury && d.injury.status ? `<span class="fact fact--inj" title="${nba.esc(d.injury.detail || "")}">${nba.esc(d.injury.status)}</span>` : "",
    ].join("");
    const nickHTML = following ? (st.nickEdit
      ? `<form class="pp-nick" data-pp-form="nick">
          <label class="visually-hidden" for="ppNick">Nickname for ${nba.esc(d.name)}</label>
          <input id="ppNick" name="nickname" maxlength="24" value="${nba.esc(nickname || "")}" placeholder="e.g. Trip" autocomplete="off">
          <button class="btn btn--accent" type="submit" ${st.busy ? "disabled" : ""}>Save</button>
          ${nickname ? `<button class="btn btn--ghost" type="button" data-pp="nick-clear" ${st.busy ? "disabled" : ""}>Remove</button>` : ""}
          <button class="g-linkbtn" type="button" data-pp="nick-cancel">Cancel</button>
          <p class="pp-nick__help">Only you see this nickname. It works in search too. Emojis are fine; keep it friendly.</p>
          ${st.nickError ? `<p class="form-error" role="alert">${nba.esc(st.nickError)}</p>` : ""}
        </form>`
      : `<button class="g-linkbtn pp-nick-btn" type="button" data-pp="nick-edit">${nickname ? "Edit your nickname" : "Give a nickname"}</button>`) : "";
    return `
      <nav class="crumb" aria-label="Breadcrumb"><a href="#stats">Teams</a> › ${team ? `<a href="#teams/${encodeURIComponent(team.abbr)}">${nba.esc(team.short || team.name)}</a> › ` : ""}<span>${nba.esc(d.name)}</span></nav>
      <section class="ph" style="${nba.teamStyle(team)}">
        ${team ? `<img class="ph__wm" src="${nba.logo(team.abbr)}" alt="" aria-hidden="true">` : ""}
        <div class="ph__shot">
          <img src="${nba.esc(nba.hasCustomShot(d.id) ? nba.headshot(d.id) : d.headshot)}" alt="${nba.esc(d.name)}" onerror="this.parentNode.classList.add('is-empty');this.remove()">
          ${shotControlsHTML(following)}
        </div>
        <div class="ph__id">
          ${team ? `<img class="ph__team" src="${nba.logo(team.abbr)}" alt="">` : ""}
          ${nickname ? `<span class="ph__nicklabel">Your nickname</span><h1 class="ph__name">${nba.esc(nickname)}</h1><p class="ph__official">Official name: <b>${nba.esc(d.name)}</b></p>`
                     : `<h1 class="ph__name">${nameHTML(d)}</h1>`}
          <div class="th__facts">${facts}</div>
          ${nickHTML}
        </div>
        <div class="ph__cta">
          ${nba.compareButton("player", d.id, d.name, team && team.abbr)}
          ${window.BluffFollowing ? window.BluffFollowing.bellHTML("player", d.id, d.name) : ""}
          <button class="btn ${following ? "btn--ghost" : "btn--accent"}" type="button" data-pp="follow" aria-pressed="${following}" ${st.busy ? "disabled" : ""}>
            <svg class="icon" aria-hidden="true"><use href="#i-star"/></svg>${following ? "Following" : "Follow Player"}</button>
        </div>
      </section>
      ${st.shotError ? `<p class="form-error pp-shot-error" role="alert">${nba.esc(st.shotError)}</p>` : ""}`;
  }

  // Followers can give a player their own picture (only they see it). ↩ goes back to the official one.
  function shotControlsHTML(following) {
    const nba = N();
    if (!following || !auth() || !auth().signedIn) return "";
    const custom = nba.hasCustomShot(st.id);
    if (!nba.shots.enabled && !custom) return "";
    return `<div class="ph__shotctl">
      ${nba.shots.enabled ? `<label class="ph__shotbtn" title="Use your own picture (only you see it)">
        <input type="file" accept="image/jpeg,image/png,image/webp" data-pp="shot-file" ${st.shotBusy ? "disabled" : ""}>
        <svg class="icon" aria-hidden="true"><use href="#i-camera"/></svg><span class="visually-hidden">Change photo</span></label>` : ""}
      ${custom ? `<button class="ph__shotbtn" type="button" data-pp="shot-revert" title="Back to the official headshot" aria-label="Revert to the official headshot" ${st.shotBusy ? "disabled" : ""}>↩</button>` : ""}
    </div>`;
  }

  /* ---------- Live ---------- */
  function liveHTML() {
    const nba = N();
    const L = st.live;
    if (!L) return "";
    const opp = L.home === (st.data.team && st.data.team.abbr) ? L.away : L.home;
    const period = Number(L.period) > 4 ? (Number(L.period) === 5 ? "OT" : `${Number(L.period) - 4}OT`) : `Q${L.period}`;
    const clock = L.clock === "Halftime" ? "Halftime" : L.clock === "End of Period" ? `End of ${period}` : `${period} · ${L.clock || ""}`;
    const head = `<div class="pl-head">
      <span class="pl-badge${L.state === "playing" ? "" : " is-quiet"}">${L.state === "playing" ? `<span class="live-indicator__dot"></span>Playing now` : L.state === "dnp" ? "Not playing today" : "In today's game"}</span>
      <a class="pl-game" href="#scores/${encodeURIComponent(L.game_id)}"><img src="${nba.logo(L.away)}" alt="">${nba.esc(L.away)} ${L.away_score ?? ""} – ${L.home_score ?? ""} ${nba.esc(L.home)}<img src="${nba.logo(L.home)}" alt=""></a>
      <span class="pl-clock">${nba.esc(clock)}</span>
      <a class="g-linkbtn" href="#scores/${encodeURIComponent(L.game_id)}">Full game</a></div>`;
    if (L.state === "dnp") return `<section class="pl" data-live>${head}<p class="nba-note">${nba.esc(L.dnp_reason ? `Out: ${L.dnp_reason.toLowerCase()}` : "Listed as not playing.")} ${nba.esc(opp ? `vs ${opp}` : "")}</p></section>`;
    if (!L.stats || L.state === "bench") return `<section class="pl" data-live>${head}<p class="nba-note">${L.state === "no_data" ? "Live box score is loading." : "Hasn't checked in yet."}</p></section>`;
    const s = L.stats;
    const cells = [["PTS", s.PTS], ["REB", s.REB], ["AST", s.AST], ["STL", s.STL], ["BLK", s.BLK], ["MIN", s.MIN], ["FG", s.FG], ["3PT", s["3PT"]], ["FT", s.FT], ["TO", s.TO], ["PF", s.PF], ["+/-", s["+/-"]]]
      .filter(([, v]) => v != null && v !== "");
    const per = (n) => (n > 4 ? (n === 5 ? "OT" : `${n - 4}OT`) : `Q${n}`);
    // A preview only: the full play-by-play lives in the Last Game section.
    const preview = (L.plays || []).slice(0, 3).map((p) => `<li class="${p.scoring ? "is-scoring" : ""}"><span class="pl-time">${per(p.period)} ${nba.esc(p.clock)}</span><span>${nba.esc(p.text)}</span></li>`).join("");
    return `<section class="pl" data-live>${head}
      <div class="pl-grid">
        <div class="pl-stats">${cells.map(([k, v]) => `<div><small>${k}</small><b>${nba.esc(v)}</b></div>`).join("")}</div>
        <a class="pl-preview" href="#players/${encodeURIComponent(st.id)}/last-game/${encodeURIComponent(L.game_id)}">
          <h3>${nba.esc((st.data.last || st.data.name))}'s plays <small>${(L.plays || []).length}</small></h3>
          ${preview ? `<ol>${preview}</ol>` : `<p class="nba-note">No plays involving this player yet.</p>`}
          <span class="pl-preview__more">Open full play-by-play ›</span></a>
      </div></section>`;
  }

  function renderLive() {
    const el = root.querySelector("[data-live]");
    const html = liveHTML();
    if (el) {
      el.outerHTML = html || "";
    } else if (html) {
      render();
    }
  }

  /* ---------- Stats ---------- */
  // Season (the current one by default, or any past one), Career, or Last N games (2 to 20, default 5).
  function lastInfo() {
    const v = st.data.views;
    const last = v.last || { min: 5, max: v.last10 && v.last10.games ? v.last10.games.length : 0, by_count: { 5: v.last5.stats, 10: (v.last10 || {}).stats }, games: (v.last10 || {}).games || v.last5.games };
    const n = Math.max(last.min || 2, Math.min(st.lastN, last.max || 0));
    return { last, n };
  }

  function currentView() {
    const v = st.data.views;
    if (st.view === "season") {
      const currentLabel = v.current && v.current.label;
      if (st.season === "now" || !st.season) return { stats: v.current.stats, ranks: v.current.ranks, ranksReady: true, label: `${currentLabel} season` };
      const rows = v.seasons.filter((s) => s.year === st.season);
      if (!rows.length) return { stats: null };
      const row = rows[rows.length - 1];
      return { stats: row.stats, ranks: row.ranks, ranksReady: row.ranks_ready, label: `${row.label}${rows.length > 1 ? " (last team)" : ""}`, team: row.team, multi: rows };
    }
    if (st.view === "career") return { stats: v.career.stats, ranks: v.career.ranks, ranksReady: v.career.ranks_ready, label: "Career (regular season)", career: true };
    if (st.view === "last") {
      const { last, n } = lastInfo();
      return { stats: (last.by_count || {})[String(n)] || null, ranks: null, noRanks: true, label: `Last ${n} games`, games: (last.games || []).slice(0, n), lastN: n };
    }
    return { stats: null };
  }

  function tile(key, short, label, view, isPct) {
    const nba = N();
    const value = view.stats ? view.stats[key] : null;
    const rank = !view.noRanks && view.ranks ? view.ranks[key] : null;
    const top = rank && rank.rank <= 3;
    return `<div class="pp-tile${top ? ` is-rank${rank.rank}` : ""}" title="${label}${rank ? ` · ${nba.ordinal(rank.rank)} of ${rank.of} qualified players` : ""}">
      <small>${short}</small><b>${isPct ? nba.pct(value) : nba.fmt(value)}</b>${rank ? nba.rankBadge(rank, { of: false }) : ""}</div>`;
  }

  function statsHTML() {
    const nba = N();
    const d = st.data;
    const v = d.views;
    const view = currentView();
    const currentLabel = v.current && v.current.label;
    const past = v.seasons.map((x) => x.year).filter((y, i, a) => a.indexOf(y) === i).reverse()
      .map((y) => v.seasons.find((x) => x.year === y)).filter((x) => x.label !== currentLabel);
    const seasonOptions = `<option value="now"${st.season === "now" ? " selected" : ""}>${nba.esc(currentLabel || "This season")}</option>`
      + past.map((x) => `<option value="${x.year}"${st.season === x.year ? " selected" : ""}>${nba.esc(x.label)}</option>`).join("");
    const { last, n } = lastInfo();
    const lastOptions = Array.from({ length: Math.max(0, (last.max || 0) - (last.min || 2) + 1) }, (_, i) => i + (last.min || 2))
      .map((k) => `<option value="${k}"${k === n ? " selected" : ""}>Last ${k} games</option>`).join("");
    const advancedHref = `#players/${encodeURIComponent(st.id)}/advanced`;
    const tabs = `
      <div class="pp-filterbar">
        <div class="pp-periods" role="tablist" aria-label="Stats period">
          <button class="segmented__btn" role="tab" type="button" aria-selected="${st.view === "season"}" data-pp="view" data-v="season">Season</button>
          <button class="segmented__btn" role="tab" type="button" aria-selected="${st.view === "career"}" data-pp="view" data-v="career" ${v.career.stats ? "" : "disabled"}>Career</button>
          <button class="segmented__btn" role="tab" type="button" aria-selected="${st.view === "last"}" data-pp="view" data-v="last" ${lastOptions ? "" : "disabled"}>Last</button>
        </div>
        <a class="pp-advanced" href="${advancedHref}">Advanced <svg class="icon" aria-hidden="true"><use href="#i-chevron"/></svg></a>
      </div>`;
    // The period line above the stats: the season or the game count is the picker (a ▾ says so).
    const picker = (kind, options, label) => `<label class="pp-pick"><span class="visually-hidden">${label}</span>
        <select data-pp="${kind}" aria-label="${label}">${options}</select><svg class="pp-pick__caret" viewBox="0 0 10 6" aria-hidden="true"><path d="M0 0h10L5 6z"/></svg></label>`;
    const periodLine = st.view === "season"
      ? `<p class="pp-viewlabel">${picker("season", seasonOptions, "Choose a season")}${view.label && /\(last team\)/.test(view.label) ? " (last team)" : ""}${view.team ? ` · ${nba.esc(view.team)}` : ""}</p>`
      : st.view === "last" ? `<p class="pp-viewlabel">${picker("last", lastOptions, "How many recent games")}</p>`
      : `<p class="pp-viewlabel">${nba.esc(view.label)}</p>`;
    if (!view.stats) {
      return `${tabs}${periodLine}<p class="nba-note">${d.profile_ready ? "No stats for this period." : "Loading this player's history… it usually takes under a minute."}</p>`;
    }
    const s = view.stats;
    const pair = (m, a) => (nba.isNum(s[m]) && nba.isNum(s[a]) ? `${nba.fmt(s[m])}–${nba.fmt(s[a])}` : "—");
    const details = [
      ["Games", s.gp != null ? Math.round(s.gp) : "—"], ["Starts", s.gs != null ? Math.round(s.gs) : "—"], ["Minutes", nba.fmt(s.min)],
      ["FGM-FGA", pair("fgm", "fga")], ["3PM-3PA", pair("fg3m", "fg3a")], ["FTM-FTA", pair("ftm", "fta")],
      ["Off. reb", nba.fmt(s.oreb)], ["Def. reb", nba.fmt(s.dreb)], ["Turnovers", nba.fmt(s.to)], ["Fouls", nba.fmt(s.pf)],
    ].filter(([, val]) => val !== "—");
    let note;
    if (view.noRanks) note = "Recent-game averages aren't ranked.";
    else if (view.career && !view.ranksReady) note = "Career rankings appear once Bluff has every active player's history.";
    else if (view.career) note = "Career rank among active players with 400+ games.";
    else if (!view.ranksReady) note = "League rankings for this season are loading.";
    else note = "Each stat shows its league rank among qualified players (70% of games; minimum makes for shooting percentages); trophies mark the top 3, and ties share a place.";
    const games = view.games ? `<table class="pp-games"><thead><tr><th scope="col">Date</th><th scope="col">Opp</th><th scope="col">Result</th><th scope="col">MIN</th><th scope="col">PTS</th><th scope="col">REB</th><th scope="col">AST</th><th scope="col">FG</th><th scope="col">3PT</th></tr></thead><tbody>
      ${view.games.map((g) => `<tr><td><a href="#players/${encodeURIComponent(st.id)}/last-game/${encodeURIComponent(g.event_id)}">${nba.esc(new Date(g.date).toLocaleDateString([], { month: "short", day: "numeric" }))}</a></td><td>${g.at_vs === "@" ? "@" : "vs"} ${nba.esc(g.opponent || "")}</td>
        <td class="${g.result === "W" ? "is-w" : g.result === "L" ? "is-l" : ""}">${nba.esc(g.result || "")} ${nba.esc(g.score || "")}</td><td>${nba.fmt(g.stats.min, 0)}</td><td><b>${nba.fmt(g.stats.pts, 0)}</b></td><td>${nba.fmt(g.stats.reb, 0)}</td><td>${nba.fmt(g.stats.ast, 0)}</td>
        <td>${nba.isNum(g.stats.fgm) ? `${g.stats.fgm}-${g.stats.fga}` : "—"}</td><td>${nba.isNum(g.stats.fg3m) ? `${g.stats.fg3m}-${g.stats.fg3a}` : "—"}</td></tr>`).join("")}</tbody></table>` : "";
    const traded = view.multi && view.multi.length > 1 ? `<p class="nba-note nba-note--small">Played for ${view.multi.map((r) => nba.esc(r.team || "?")).join(" and ")} this season; showing the last stint.</p>` : "";
    return `${tabs}
      ${periodLine}
      <div class="pp-tiles">${CORE.map(([k, a, b]) => tile(k, a, b, view, false)).join("")}</div>
      <div class="pp-tiles pp-tiles--shoot">${SHOOT.map(([k, a, b]) => tile(k, a, b, view, true)).join("")}</div>
      <dl class="pp-details">${details.map(([k, val]) => `<div><dt>${k}</dt><dd>${nba.esc(val)}</dd></div>`).join("")}</dl>
      ${traded}${games}
      <p class="nba-note nba-note--small">${note} TS% = points ÷ (2 × (FGA + 0.44 × FTA)), calculated by Bluff.</p>`;
  }

  function infoHTML() {
    const nba = N();
    const d = st.data;
    const draft = d.draft;
    const draftHTML = draft
      ? `<div class="pp-draft"><b>${draft.year} NBA Draft</b>
          <dl><div><dt>Round</dt><dd>${draft.round}</dd></div>
          ${draft.pick_in_round ? `<div><dt>Pick in round</dt><dd>${draft.pick_in_round}</dd></div>` : ""}
          <div><dt>Overall pick</dt><dd>${draft.overall}</dd></div>
          ${draft.team ? `<div><dt>Selected by</dt><dd><a href="#teams/${encodeURIComponent(draft.team)}"><img src="${nba.logo(draft.team)}" alt="">${nba.esc(draft.team)}</a></dd></div>` : ""}</dl></div>`
      : `<p class="nba-note">${d.profile_ready ? "No draft record is listed for this player (they may have gone undrafted)." : "Loading…"}</p>`;
    // Where they came from: their college, or (for players who came up through pro clubs abroad) their country.
    const birth = d.birth && d.birth.country ? d.birth : null;
    let origin;
    if (d.bio.college) {
      origin = ["School", `<span class="pp-school">${d.college_logo ? `<img src="${nba.esc(d.college_logo)}" alt="" loading="lazy" onerror="this.remove()">` : ""}${nba.esc(d.bio.college)}</span>`];
    } else if (birth && birth.country !== "USA") {
      origin = ["Country", `<span class="pp-school">${birth.flag ? `<span class="flag" aria-hidden="true">${birth.flag}</span>` : ""}${nba.esc(birth.country)}</span>`];
    } else {
      origin = ["School", nba.esc(d.profile_ready ? "Not listed" : "…")];
    }
    // Born: the country only (with its flag), so the card always fits. Year: ESPN's "8th Season".
    // (No country known: no Born card, rather than guessing whether "Zibo" is a city or a country.)
    const bornCountry = d.birth && d.birth.country ? d.birth.country : "";
    const rows = [origin, ["Born", bornCountry ? `${d.birth && d.birth.flag ? `<span class="flag" aria-hidden="true">${d.birth.flag}</span> ` : ""}${nba.esc(bornCountry)}` : ""], ["Birthday", nba.esc(d.bio.dob || "")],
      ["Year", nba.esc(d.bio.experience || "")], ["Height", nba.esc(nba.height(d.bio.height))], ["Weight", nba.esc(nba.weight(d.bio.weight))]].filter(([, val]) => val);
    return `<section class="nba-panel"><header class="nba-panel__head"><h2>Player info</h2></header>
      ${draftHTML}
      <dl class="pp-info">${rows.map(([k, val]) => `<div><dt>${k}</dt><dd>${val}</dd></div>`).join("")}</dl>
      ${d.positions_from_depth_chart ? `<p class="nba-note nba-note--small">Positions from the team's current depth chart.</p>` : ""}
    </section>`;
  }

  /* ---------- Last game ---------- */
  const per = (n) => (n > 4 ? (n === 5 ? "OT" : `${n - 4}OT`) : `Q${n}`);

  function lineText(s) {
    if (!s) return "";
    const n = (v) => (N().isNum(v) ? Math.round(v) : null);
    return [[n(s.pts), "PTS"], [n(s.reb), "REB"], [n(s.ast), "AST"], [n(s.stl) >= 2 ? n(s.stl) : null, "STL"], [n(s.blk) >= 2 ? n(s.blk) : null, "BLK"]]
      .filter(([v]) => v != null).map(([v, k]) => `${v} ${k}`).join(", ");
  }

  // Elsewhere on the profile the last game is a small card that opens the full section.
  function lastGamePreviewHTML() {
    const nba = N();
    const g = st.data.last_game;
    if (!g) return "";
    const d = new Date(g.date);
    return `<a class="lg-preview" href="#players/${encodeURIComponent(st.id)}/last-game/${encodeURIComponent(g.event_id)}">
      <span class="lg-preview__head"><small>Last game</small><span>${isNaN(d) ? "" : nba.esc(d.toLocaleDateString([], { month: "short", day: "numeric" }))}</span></span>
      <span class="lg-preview__match"><img src="${nba.logo(g.opponent)}" alt="">${g.at_vs === "@" ? "@" : "vs"} ${nba.esc(g.opponent || "")}
        <span class="${g.result === "W" ? "is-w" : g.result === "L" ? "is-l" : ""}">${nba.esc(g.result || "")} ${nba.esc(g.score || "")}</span></span>
      <b>${nba.esc(lineText(g.stats))}</b>
      <span class="lg-preview__more">Box score and every play ›</span></a>`;
  }

  async function loadGame() {
    const id = st.id;
    const gameId = st.gameId;
    clearTimeout(gameTimer);
    if (!gameId) return;
    try {
      const data = await N().getJSON(`/api/nba/players/${encodeURIComponent(id)}/games/${encodeURIComponent(gameId)}`, { maxAge: 5000 });
      if (id !== st.id || gameId !== st.gameId) return;
      st.game = data;
      if (!st.gameTeam && data.team && data.header) st.gameTeam = data.header.home && data.header.home.abbr === data.team ? "home" : "away";
      const live = data.header && data.header.state === "in";
      if (data.pending || live) gameTimer = setTimeout(() => { N().forget(`/api/nba/players/${id}/games/`); loadGame(); }, data.pending ? 4000 : 7000);
    } catch (e) {
      if (id === st.id) st.game = { error: true };
    }
    render();
  }

  function lastGameHTML() {
    const nba = N();
    const back = `<a class="g-back" href="#players/${encodeURIComponent(st.id)}">‹ Profile</a>`;
    const g = st.game;
    if (!g) return `<section class="lg nba-panel">${back}<p class="nba-note">Loading the game…</p></section>`;
    if (g.error) return `<section class="lg nba-panel">${back}<p class="nba-note">This game couldn't be loaded right now.</p></section>`;
    if (g.pending) return `<section class="lg nba-panel">${back}<p class="nba-note">Getting this game's box score… it takes a few seconds the first time.</p></section>`;
    const h = g.header || {};
    const home = h.home || {};
    const away = h.away || {};
    const d = h.date ? new Date(h.date) : new Date(NaN);
    const view = {
      header: { status_state: h.state === "post" ? "final" : h.state === "in" ? "in_progress" : "scheduled",
        home: { abbr: home.abbr, name: home.name || home.abbr }, away: { abbr: away.abbr, name: away.name || away.abbr } },
      box: g.box || [],
    };
    const line = g.line && !g.line.dnp ? g.line.stats : null;
    const cells = line ? [["MIN", line.MIN], ["PTS", line.PTS], ["REB", line.REB], ["AST", line.AST], ["STL", line.STL], ["BLK", line.BLK],
      ["FG", line.FG], ["3PT", line["3PT"]], ["FT", line.FT], ["TO", line.TO], ["PF", line.PF], ["+/-", line["+/-"]]].filter(([, v]) => v != null && v !== "") : [];
    const plays = (g.plays || []).map((p) => `<li class="${p.scoring ? "is-scoring" : ""}"><span class="pl-time">${per(p.period)} ${nba.esc(p.clock)}</span><span>${nba.esc(p.text)}</span>${p.away_score != null ? `<span class="pl-score">${p.away_score}–${p.home_score}</span>` : ""}</li>`).join("");
    const box = window.BluffScores ? window.BluffScores.boxHTML(view, st.gameTeam || "away", { highlight: String(st.id) }) : "";
    return `<section class="lg nba-panel" aria-labelledby="lgTitle">
      ${back}
      <header class="lg__head">
        <h2 id="lgTitle">${h.state === "in" ? "Live game" : "Last game"}</h2>
        <a class="lg__score" href="#scores/${encodeURIComponent(g.game_id)}"><img src="${nba.logo(away.abbr)}" alt="">${nba.esc(away.abbr || "")} ${away.score ?? ""}
          <span>@</span> ${nba.esc(home.abbr || "")} ${home.score ?? ""}<img src="${nba.logo(home.abbr)}" alt=""></a>
        <span class="nba-note nba-note--small">${[isNaN(d) ? "" : d.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric", year: "numeric" }), h.state === "in" && h.period ? `Q${h.period}` : "", h.detail || ""].filter(Boolean).map(nba.esc).join(" · ")}</span>
      </header>
      ${cells.length ? `<div class="pl-stats lg__line">${cells.map(([k, v]) => `<div><small>${k}</small><b>${nba.esc(v)}</b></div>`).join("")}</div>`
        : `<p class="nba-note">${g.line && g.line.dnp ? nba.esc(g.line.reason ? `Did not play · ${g.line.reason.toLowerCase()}` : "Did not play.") : "No box-score line for this player in this game."}</p>`}
      <div class="lg__grid">
        <div class="lg__box"><h3>Box score</h3>${box}</div>
        <div class="pl-plays lg__plays"><h3>${nba.esc(st.data.last || st.data.name)}'s plays <small>${(g.plays || []).length}</small></h3>
          ${plays ? `<ol tabindex="0" aria-label="Every play involving ${nba.esc(st.data.name)}">${plays}</ol>` : `<p class="nba-note">No plays involving this player in this game.</p>`}</div>
      </div>
    </section>`;
  }

  function newsHTML() {
    const nba = N();
    const items = st.data.news || [];
    const body = items.length ? `<div class="tn-list">${items.map((a) => `
      <a class="tn" href="${nba.esc(a.url || "#")}" target="_blank" rel="noopener">
        <span class="tn__img">${a.image ? `<img src="${nba.esc(a.image)}" alt="" loading="lazy" onerror="this.remove()">` : ""}</span>
        <span><b>${nba.esc(a.headline)}</b><small>${nba.esc(a.type || "")}${a.published ? ` · ${nba.esc(nba.timeAgo(a.published))}` : ""} · ESPN</small></span></a>`).join("")}</div>`
      : `<p class="nba-note">No recent stories about ${nba.esc(st.data.name)} in the last two weeks.</p>`;
    return `<section class="nba-panel"><header class="nba-panel__head"><h2>Player news</h2>${nba.updatedNote(st.data.news_updated)}</header>${body}</section>`;
  }

  function render() {
    if (!st.id) return;
    const nba = N();
    if (st.error && !st.data) { root.innerHTML = `<nav class="crumb"><a href="#stats">Teams</a></nav><p class="nba-note">${nba.esc(st.error)}</p>`; return; }
    if (!st.data) { root.innerHTML = `<nav class="crumb"><a href="#stats">Teams</a></nav><p class="nba-note">Loading player…</p>`; return; }
    const focused = document.activeElement && document.activeElement.id === "ppNick";
    const nickValue = focused ? document.activeElement.value : null;
    const boxWrap = root.querySelector(".lg .sc-box-wrap");
    const boxScroll = boxWrap ? boxWrap.scrollLeft : 0;
    if (st.advanced) { renderAdvanced(); return; }
    root.innerHTML = `${headerHTML()}${st.gameId ? lastGameHTML() : liveHTML()}
      <div class="nba-grid pp-grid">
        <div class="nba-col">
          <section class="nba-panel"><header class="nba-panel__head"><h2>Stats</h2>${nba.updatedNote(st.data.updated.profile || st.data.updated.league)}</header>${statsHTML()}</section>
          ${newsHTML()}
        </div>
        <div class="nba-col">
          ${st.gameId ? "" : lastGamePreviewHTML()}
          ${infoHTML()}
        </div>
      </div>`;
    const newBox = root.querySelector(".lg .sc-box-wrap");
    if (newBox) newBox.scrollLeft = boxScroll;
    if (focused) { const el = document.getElementById("ppNick"); if (el) { el.value = nickValue; el.focus(); } }
  }

  /* ---------- Advanced (admins get a preview; the API itself refuses everyone else) ---------- */
  let advancedJob = null;
  function loadAdvancedPreview() {
    if (window.BluffAdvancedPreview) return Promise.resolve(true);
    if (advancedJob) return advancedJob;
    const a = window.BluffAuth;
    const get = async (path) => {
      const res = await fetch(`${a.API_BASE}${path}`, { headers: { Authorization: `Bearer ${a.token}` }, cache: "no-store" });
      if (!res.ok) throw new Error(String(res.status));
      return res.text();
    };
    advancedJob = Promise.all([get("/api/advanced/preview/client.css"), get("/api/advanced/preview/client.js")]).then(([css, js]) => {
      const style = document.createElement("style"); style.dataset.feature = "advanced"; style.textContent = css; document.head.appendChild(style);
      const script = document.createElement("script"); script.dataset.feature = "advanced"; script.textContent = js; document.body.appendChild(script);
      return Boolean(window.BluffAdvancedPreview);
    }).catch(() => { advancedJob = null; return false; });
    return advancedJob;
  }

  function renderAdvanced() {
    const a = window.BluffAuth;
    const back = `<nav class="crumb"><a href="#players/${encodeURIComponent(st.id)}">Back to ${N().esc(st.data.name)}</a></nav>`;
    const soon = `<section class="nba-panel pp-adv"><header class="nba-panel__head"><h2>Advanced</h2></header>
      <p class="pp-adv__soon">This feature is soon to be implemented. Stay tuned!</p></section>`;
    if (root.querySelector("[data-adv-mounted]")) return;     // already showing the preview
    const admin = Boolean(a && a.token && a.user && a.user.is_admin);
    root.innerHTML = `${back}<h1 class="page-title pp-adv__title">${N().esc(st.data.name)} · Advanced</h1><div class="pp-adv__body">${admin ? `<p class="nba-note">Loading the preview…</p>` : soon}</div>`;
    if (!admin) return;
    loadAdvancedPreview().then((ok) => {
      const body = root.querySelector(".pp-adv__body");
      if (!st.advanced || !body) return;
      if (!ok) { body.innerHTML = soon; return; }
      body.dataset.advMounted = "1";
      window.BluffAdvancedPreview.mount(body, { api: (path) => a.api(path), player: { id: st.id, name: st.data.name } });
    });
  }

  /* ---------- Events ---------- */
  root.addEventListener("click", async (e) => {
    const el = e.target.closest("[data-pp]");
    if (!el || el.tagName === "SELECT") return;
    const nba = N();
    const what = el.dataset.pp;
    if (what === "view") { st.view = el.dataset.v; render(); return; }
    if (what === "team") { st.gameTeam = el.dataset.team; render(); return; }
    if (what === "shot-revert") {
      st.shotBusy = true; st.shotError = ""; render();
      try { await nba.revertShot(st.id); } catch (err) { st.shotError = err.message; }
      st.shotBusy = false; render();
      return;
    }
    if (what === "nick-edit") { st.nickEdit = true; st.nickError = ""; render(); const i = document.getElementById("ppNick"); if (i) i.focus(); return; }
    if (what === "nick-cancel") { st.nickEdit = false; st.nickError = ""; render(); return; }
    if (what === "nick-clear") {
      st.busy = true; render();
      try { await nba.setNickname(st.id, ""); st.nickEdit = false; } catch (err) { st.nickError = err.message; }
      st.busy = false; render();
      return;
    }
    if (what === "follow") {
      if (!auth() || !auth().signedIn) { auth().requireLogin(location.hash); return; }
      st.busy = true; render();
      try { await nba.setFollow("player", st.id, !nba.isFollowing("player", st.id)); } catch (err) { alert(err.message); }   // eslint-disable-line no-alert
      st.busy = false; st.nickEdit = false; render();
    }
  });
  root.addEventListener("change", async (e) => {
    if (e.target.dataset.pp === "season") { st.season = e.target.value === "now" ? "now" : Number(e.target.value); st.view = "season"; render(); }
    if (e.target.dataset.pp === "last") {
      const k = Number(e.target.value);
      if (Number.isInteger(k) && k >= 2 && k <= 20) { st.lastN = k; st.view = "last"; render(); }
    }
    if (e.target.dataset.pp === "shot-file") {
      const file = e.target.files && e.target.files[0];
      if (!file) return;
      st.shotBusy = true; st.shotError = ""; render();
      try { await N().uploadShot(st.id, file); N().toast("Your headshot is saved. Only you can see it."); }
      catch (err) { st.shotError = err.message; }
      st.shotBusy = false; render();
    }
  });
  root.addEventListener("submit", async (e) => {
    const form = e.target.closest("[data-pp-form='nick']");
    if (!form) return;
    e.preventDefault();
    const value = String(new FormData(form).get("nickname") || "").trim();
    if (!value) { st.nickError = "Enter a nickname, or use Remove."; render(); return; }
    st.busy = true; st.nickError = ""; render();
    try { await N().setNickname(st.id, value); st.nickEdit = false; }
    catch (err) { st.nickError = err.message; }
    st.busy = false;
    render();
  });

  function onRoute() {
    const [section, detail, sub, subId] = (location.hash || "").slice(1).split("/");
    clearTimeout(pollTimer);
    clearInterval(liveTimer);
    clearInterval(refreshTimer);
    clearTimeout(gameTimer);
    if (section !== "players" || !detail) { st.id = null; return; }
    const id = decodeURIComponent(detail);
    if (id !== st.id) { Object.assign(st, { id, data: null, error: "", view: "season", season: "now", lastN: 5, live: null, nickEdit: false, nickError: "", shotError: "" }); }
    const gameId = sub === "last-game" && subId ? decodeURIComponent(subId) : null;
    const advanced = sub === "advanced";
    if (advanced !== st.advanced) { st.advanced = advanced; window.scrollTo({ top: 0 }); }
    if (gameId !== st.gameId) { st.gameId = gameId; st.game = null; st.gameTeam = null; }
    render();
    if (st.gameId) { loadGame(); window.scrollTo({ top: 0 }); }
    N().loadFollows();
    load();
    // Picks up a game starting (Playing Now) and fresh stats while the page stays open.
    refreshTimer = setInterval(() => { if (!document.hidden && !st.nickEdit) load(true); }, 60000);
  }
  window.addEventListener("hashchange", onRoute);
  N().onFollows(() => { if (st.id && st.data && !st.busy) render(); });
  N().onShots(() => { if (st.id && st.data && !st.shotBusy) render(); });
  N().onUnits(() => { if (st.id && st.data) render(); });
  window.addEventListener("bluff:compare", () => { if (st.id && st.data) render(); });
  onRoute();
})();
