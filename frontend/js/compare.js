/* Bluff — side-by-side comparisons.
 *
 * #compare/players/<A id>/<B id>   player vs player
 * #compare/teams/<A abbr>/<B abbr> team vs team
 *
 * A's numbers sit in the left column and B's in the right, with the stat names
 * between them. A small triangle points at whoever leads a row (none on ties).
 * "Hide identity" is a picking mode: press it, then click a player's (or team's)
 * picture to hide that side only, both its name and its picture (official,
 * custom or nickname alike). Click the hidden side again, or its Reveal button,
 * to show it. "Hide settings" hides the controls for a clean screenshot. Both
 * only change what's on screen; the comparison itself never changes.
 */
(function () {
  "use strict";

  const root = document.getElementById("compareRoot");
  if (!root) return;
  const N = () => window.BluffNBA;

  const st = { kind: null, a: null, b: null, period: "current", season: null, data: null, error: "",
    hidden: { a: false, b: false }, picking: false, hideSettings: false };
  let timer = null;

  function savePrefs() { /* display choices last for this comparison only */ }

  function url() {
    if (st.kind === "teams") return `/api/nba/compare/teams?a=${encodeURIComponent(st.a)}&b=${encodeURIComponent(st.b)}`;
    const qs = new URLSearchParams({ a: st.a, b: st.b, period: st.period });
    if (st.period === "season" && st.season) qs.set("season", st.season);
    return `/api/nba/compare/players?${qs}`;
  }

  async function load(force = false) {
    const nba = N();
    const key = `${st.kind}|${st.a}|${st.b}|${st.period}|${st.season}`;
    try {
      if (force) nba.forget("/api/nba/compare/");
      const data = await nba.getJSON(url(), { maxAge: 30000 });
      if (key !== `${st.kind}|${st.a}|${st.b}|${st.period}|${st.season}`) return;
      st.data = data;
      st.error = "";
      if (st.kind === "players" && !st.season && data.seasons.length) st.season = data.seasons[0].year;
      document.title = `${data.a.name || data.a.abbr} vs ${data.b.name || data.b.abbr} — Bluff`;
      // Older seasons' game logs and awards arrive in the background: check back while they do.
      clearTimeout(timer);
      const waiting = data.awards_loading || (data.head_to_head && !data.head_to_head.complete)
        || (st.kind === "players" && (!data.a.ready || !data.b.ready));
      if (waiting) timer = setTimeout(() => load(true), 5000);
    } catch (e) {
      st.error = e.status === 404 ? "One of these couldn't be found." : e.status === 400 ? "Pick two different ones to compare." : "This comparison couldn't be loaded right now.";
    }
    render();
  }

  /* ---------- Formatting ---------- */
  function value(row, side) {
    const nba = N();
    const v = row[side];
    if (!nba.isNum(v)) return "–";
    if (row.percent) return `${Number(v).toFixed(1)}%`;
    if (row.key === "gp" || row.integer) return String(Math.round(v));
    return Number(v).toFixed(1);
  }

  function rowHTML(label, a, b, leader, { note = "", sub = "" } = {}) {
    const nba = N();
    return `<div class="cmp-row">
      <span class="cmp-val cmp-val--a${leader === "a" ? " is-lead" : ""}">${a}</span>
      <span class="cmp-label">${leader === "a" ? `<i class="cmp-tri cmp-tri--a" aria-label="${nba.esc(sideName("a"))} leads">◀</i>` : `<i class="cmp-tri"></i>`}
        <span>${nba.esc(label)}${note}${sub ? `<small>${sub}</small>` : ""}</span>
        ${leader === "b" ? `<i class="cmp-tri cmp-tri--b" aria-label="${nba.esc(sideName("b"))} leads">▶</i>` : `<i class="cmp-tri"></i>`}</span>
      <span class="cmp-val cmp-val--b${leader === "b" ? " is-lead" : ""}">${b}</span></div>`;
  }

  function sideName(side) {
    const d = st.data;
    if (!d) return side.toUpperCase();
    if (st.hidden[side]) return st.kind === "teams" ? `Team ${side.toUpperCase()}` : `Player ${side.toUpperCase()}`;
    return d[side].name || d[side].abbr;
  }

  function leaderOf(a, b) {
    if (!N().isNum(a) || !N().isNum(b) || a === b) return null;
    return a > b ? "a" : "b";
  }

  /* ---------- Sections ---------- */
  const SILHOUETTE = `<svg class="cmp-id__ghost" viewBox="0 0 40 40" aria-hidden="true"><circle cx="20" cy="15.5" r="7"/><path d="M6.5 38c1.6-8 6.8-12 13.5-12s11.9 4 13.5 12"/></svg>`;

  function identityHTML(side) {
    const nba = N();
    const p = st.data[side];
    const hidden = st.hidden[side];
    const label = sideName(side);
    // The picture is the click target while picking (and to reveal a hidden side).
    const pickable = st.picking || hidden;
    const shotAttrs = pickable
      ? `role="button" tabindex="0" data-cmp="pick" data-side="${side}" aria-label="${hidden ? `Show ${nba.esc(label)}` : `Hide ${nba.esc(label)}`}" title="${hidden ? "Click to reveal" : "Click to hide this identity"}"`
      : "";
    const teams = st.kind === "teams";
    const pic = hidden ? SILHOUETTE : teams ? `<img src="${nba.logo(p.abbr)}" alt="">`
      : `<img src="${nba.esc(p.headshot || nba.officialHeadshot(p.id))}" alt="" onerror="this.parentNode.classList.add('is-empty');this.remove()">`;
    const style = hidden ? "" : nba.teamStyle(teams ? p : p.team);
    const name = hidden
      ? `<b>${nba.esc(label)}</b>${st.hideSettings ? "" : `<button class="cmp-reveal" type="button" data-cmp="pick" data-side="${side}">Reveal</button>`}`
      : teams ? `<a href="#teams/${encodeURIComponent(p.abbr)}"><b>${nba.esc(p.name)}</b></a><small>${nba.esc(p.record || "")}</small>`
      : `<a href="#players/${encodeURIComponent(p.id)}"><b>${nba.esc(p.name || "…")}</b></a>
        <small>${p.team ? `<img src="${nba.logo(p.team.abbr)}" alt="">${nba.esc(p.team.abbr)}` : ""}</small>`;
    return `<div class="cmp-id cmp-id--${side}${hidden ? " is-hidden" : ""}${st.picking ? " is-picking" : ""}" style="${style}">
      <span class="cmp-id__shot${teams ? " cmp-id__shot--team" : ""}${hidden ? " is-ghost" : ""}" ${shotAttrs}>${pic}${st.picking && !hidden ? `<span class="cmp-id__cue" aria-hidden="true">Hide</span>` : ""}</span>
      ${name}
    </div>`;
  }

  function controlsHTML() {
    const nba = N();
    const d = st.data;
    const toggles = `
      <button class="cmp-mode${st.picking ? " is-on" : ""}" type="button" data-cmp="identity" aria-pressed="${st.picking}">
        <span class="cmp-mode__box" aria-hidden="true"></span>${st.picking ? "Click a picture to hide…" : "Hide identity"}</button>
      ${st.hidden.a || st.hidden.b ? `<button class="g-linkbtn" type="button" data-cmp="reveal-all">Show ${st.hidden.a && st.hidden.b ? "both" : "hidden"}</button>` : ""}
      <label class="cmp-switch"><input type="checkbox" data-cmp="settings"><span>Hide settings</span></label>`;
    if (st.kind === "teams") {
      return `<div class="cmp-controls"><span class="nba-note nba-note--small">This season</span><span class="cmp-controls__spacer"></span>${toggles}
        <button class="g-linkbtn" type="button" data-cmp="swap">Swap sides</button></div>`;
    }
    const periods = [["current", "This season"], ["season", "Season"], ["career", "Career"], ["last5", "Last 5"], ["last10", "Last 10"]];
    const seasons = (d.seasons || []).map((s) => `<option value="${s.year}"${Number(st.season) === s.year ? " selected" : ""}>${nba.esc(s.label)}</option>`).join("");
    return `<div class="cmp-controls">
      <div class="pp-periods" role="tablist" aria-label="Period">
        ${periods.map(([k, l]) => k === "season"
          ? `<span class="pp-season${st.period === "season" ? " is-on" : ""}"><button class="segmented__btn" role="tab" type="button" aria-selected="${st.period === k}" data-cmp="period" data-v="${k}">${l}</button>
              ${seasons ? `<select data-cmp="season" aria-label="Choose a season">${seasons}</select>` : ""}</span>`
          : `<button class="segmented__btn" role="tab" type="button" aria-selected="${st.period === k}" data-cmp="period" data-v="${k}">${l}</button>`).join("")}
      </div>
      <span class="cmp-controls__spacer"></span>${toggles}
      <button class="g-linkbtn" type="button" data-cmp="swap">Swap sides</button>
    </div>`;
  }

  function statsHTML() {
    return st.data.stats.map((row) => rowHTML(row.label, value(row, "a"), value(row, "b"), row.leader,
      { note: row.calculated ? `<sup class="ts-calc" title="Calculated by Bluff">✱</sup>` : "",
        sub: row.a_rank || row.b_rank ? `${row.a_rank ? N().ordinal(row.a_rank) : "–"} · ${row.b_rank ? N().ordinal(row.b_rank) : "–"}` : "" })).join("");
  }

  function h2hHTML() {
    const h = st.data.head_to_head || {};
    const rec = (r, side) => (r ? String(side === "a" ? r.a_wins : r.b_wins) : "–");
    const lead = (r) => (r ? leaderOf(r.a_wins, r.b_wins) : null);
    const loading = !h.complete ? `<p class="nba-note nba-note--small">Adding older seasons… (${h.seasons_loaded} of ${h.seasons})</p>` : "";
    return `${rowHTML("Regular season wins", rec(h.regular, "a"), rec(h.regular, "b"), lead(h.regular), { sub: h.regular ? `${h.regular.games} games` : "" })}
      ${rowHTML("Playoff wins", rec(h.playoffs, "a"), rec(h.playoffs, "b"), lead(h.playoffs), { sub: h.playoffs ? `${h.playoffs.games} games` : "" })}
      ${loading}`;
  }

  function awardsHTML() {
    const rows = st.data.awards || [];
    return rows.map((r) => rowHTML(r.label, r.a == null ? "–" : String(r.a), r.b == null ? "–" : String(r.b), leaderOf(r.a, r.b),
      { note: r.available ? "" : `<sup class="ts-calc" title="Not in Bluff's data source yet">?</sup>` })).join("");
  }

  function render() {
    if (!st.kind) return;
    const nba = N();
    const back = `<a class="g-back" href="#stats">‹ Stats</a>`;
    if (st.error && !st.data) { root.innerHTML = `${back}<p class="nba-note">${nba.esc(st.error)}</p>`; return; }
    if (!st.data) { root.innerHTML = `${back}<p class="nba-note">Loading comparison…</p>`; return; }
    const d = st.data;
    const players = st.kind === "players";
    const periodLabel = players ? ({ current: "This season", career: "Career (regular season)", last5: "Last 5 games", last10: "Last 10 games" }[st.period]
      || `${(d.seasons.find((s) => s.year === Number(st.season)) || {}).label || ""} regular season`) : "This season";
    root.innerHTML = `
      <div class="cmp${st.hideSettings ? " is-clean" : ""}">
        ${st.hideSettings ? `<button class="cmp-restore" type="button" data-cmp="settings-show" aria-label="Show settings" title="Show settings">⚙</button>` : `${back}${controlsHTML()}`}
        <section class="cmp-card" aria-label="Comparison">
          <div class="cmp-head">${identityHTML("a")}<span class="cmp-head__vs">${nba.esc(periodLabel)}</span>${identityHTML("b")}</div>
          <div class="cmp-rows">${statsHTML()}</div>
          ${players || d.head_to_head ? `<h3 class="cmp-sec">Head to head</h3><div class="cmp-rows">${h2hHTML()}</div>` : ""}
          ${players ? `<h3 class="cmp-sec">Awards</h3><div class="cmp-rows">${awardsHTML()}</div>` : ""}
        </section>
        ${st.hideSettings ? "" : `<ul class="nba-note nba-note--small cmp-notes">${(d.notes || []).map((n) => `<li>${nba.esc(n)}</li>`).join("")}
          ${players ? "<li>“–” means Bluff doesn't have that number, not zero.</li>" : ""}</ul>`}
      </div>`;
  }

  root.addEventListener("click", (e) => {
    const el = e.target.closest("[data-cmp]");
    if (!el || el.tagName === "SELECT" || el.tagName === "INPUT") return;
    const what = el.dataset.cmp;
    if (what === "period") { st.period = el.dataset.v; st.data && render(); load(); }
    else if (what === "swap") { location.hash = `#compare/${st.kind}/${encodeURIComponent(st.b)}/${encodeURIComponent(st.a)}`; }
    else if (what === "settings-show") { st.hideSettings = false; savePrefs(); render(); }
    else if (what === "identity") { st.picking = !st.picking; render(); focusPick(); }
    else if (what === "pick") { togglePick(el.dataset.side); }
    else if (what === "reveal-all") { st.hidden = { a: false, b: false }; st.picking = false; render(); }
  });
  root.addEventListener("keydown", (e) => {
    const el = e.target.closest && e.target.closest('[data-cmp="pick"][role="button"]');
    if (el && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); togglePick(el.dataset.side); }
  });

  function togglePick(side) {
    if (side !== "a" && side !== "b") return;
    st.hidden[side] = !st.hidden[side];
    st.picking = false;   // one picture per press, so the mode never lingers by surprise
    render();
    const again = root.querySelector('[data-cmp="identity"]');
    if (again) again.focus();
  }

  function focusPick() {
    if (!st.picking) return;
    const first = root.querySelector('.cmp-id:not(.is-hidden) [data-cmp="pick"]');
    if (first) first.focus();
  }
  root.addEventListener("change", (e) => {
    const what = e.target.dataset.cmp;
    if (what === "season") { st.season = Number(e.target.value); st.period = "season"; load(); }
    else if (what === "settings") { st.hideSettings = e.target.checked; savePrefs(); render(); }
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && st.kind && st.picking) { st.picking = false; render(); return; }
    if (e.key === "Escape" && st.kind && st.hideSettings) { st.hideSettings = false; savePrefs(); render(); }
  });

  function onRoute() {
    const [section, kind, a, b] = (location.hash || "").slice(1).split("/");
    clearTimeout(timer);
    if (section !== "compare" || !["players", "teams"].includes(kind) || !a || !b) { st.kind = null; return; }
    const A = decodeURIComponent(a);
    const B = decodeURIComponent(b);
    if (kind !== st.kind || A !== st.a || B !== st.b) {
      // Swap sides keeps each hidden identity with its player; anything else starts visible.
      const swapped = kind === st.kind && A === st.b && B === st.a;
      const hidden = swapped ? { a: st.hidden.b, b: st.hidden.a } : { a: false, b: false };
      Object.assign(st, { kind, a: A, b: B, data: null, error: "", hidden, picking: false });
      if (kind === "teams") st.period = "current";
    }
    render();
    load();
  }
  window.addEventListener("hashchange", onRoute);
  N().onShots(() => { if (st.kind && st.data) render(); });
  onRoute();
})();
