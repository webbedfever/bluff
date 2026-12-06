/* Bluff — Following (#following), the alerts bell for one team or player,
 * and the Home page's "Your teams" card.
 *
 * Following a team or player never turns on notifications. The bell next to
 * the Follow button (here, on team pages and on player pages) lets someone
 * pick exactly which updates they want for that one team or player.
 */
(function () {
  "use strict";

  const N = () => window.BluffNBA;
  const auth = () => window.BluffAuth;
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  const LABELS = {
    game_start: "Game start", quarter_scores: "Quarter scores", final_scores: "Final score",
    team_news: "Team news", impressive_statlines: "Big statlines", final_statlines: "Final statline",
    injuries: "Injury status", player_news: "Player news",
  };
  const OPTIONS = {
    team: ["game_start", "quarter_scores", "final_scores", "team_news"],
    player: ["game_start", "impressive_statlines", "final_statlines", "injuries", "player_news"],
  };

  /* ---------- The bell (a small popover of checkboxes) ---------- */
  function bellHTML(kind, id, name) {
    const f = N().followFor(kind, id);
    if (!f) return "";
    const on = (f.alerts || []).length;
    return `<span class="ab" data-ab-wrap="${kind}:${esc(id)}">
      <button class="ab__btn${on ? " is-on" : ""}" type="button" data-ab="toggle" data-kind="${kind}" data-id="${esc(id)}" aria-haspopup="true" aria-expanded="false"
        title="${on ? `${on} alert${on === 1 ? "" : "s"} on` : "Notifications for " + esc(name || "this")}" aria-label="Notifications for ${esc(name || "this")}${on ? `, ${on} on` : ", off"}">
        <svg class="icon" aria-hidden="true"><use href="#i-inbox"/></svg>${on ? `<span class="ab__n">${on}</span>` : ""}</button>
    </span>`;
  }

  let open = null;   // {kind, id, el}
  function popHTML(kind, id) {
    const f = N().followFor(kind, id);
    const chosen = new Set((f && f.alerts) || []);
    return `<div class="ab__pop" role="dialog" aria-label="Choose updates">
      <p class="ab__title">Notify me about<button class="ab__close" type="button" data-ab="close" aria-label="Close">×</button></p>
      ${OPTIONS[kind].map((k) => `<label class="ab__opt"><input type="checkbox" data-ab="opt" value="${k}" ${chosen.has(k) ? "checked" : ""}><span>${LABELS[k]}</span></label>`).join("")}
      <p class="ab__hint">Following alone sends nothing. Turn whole categories off or on email in <a href="#settings">Settings</a>.</p>
    </div>`;
  }

  function closePop() {
    if (!open) return;
    const pop = open.wrap.querySelector(".ab__pop");
    if (pop) pop.remove();
    const btn = open.wrap.querySelector(".ab__btn");
    if (btn) btn.setAttribute("aria-expanded", "false");
    open = null;
  }

  document.addEventListener("click", async (e) => {
    const t = e.target.closest("[data-ab=toggle]");
    if (t) {
      e.preventDefault();
      const wrap = t.closest("[data-ab-wrap]");
      const same = open && open.wrap === wrap;
      closePop();
      if (same) return;
      wrap.insertAdjacentHTML("beforeend", popHTML(t.dataset.kind, t.dataset.id));
      t.setAttribute("aria-expanded", "true");
      open = { wrap, kind: t.dataset.kind, id: t.dataset.id };
      const first = wrap.querySelector(".ab__pop input");
      if (first) first.focus();
      return;
    }
    if (open && e.target.closest("[data-ab=close]")) { const b = open.wrap.querySelector(".ab__btn"); closePop(); if (b) b.focus(); return; }
    // A click inside the menu (or on a box the page just redrew) never closes it; outside does.
    if (open && e.target.isConnected && !e.target.closest(".ab__pop") && !e.target.closest("[data-ab-wrap]")) closePop();
  });
  document.addEventListener("change", async (e) => {
    if (!e.target.matches || !e.target.matches("[data-ab=opt]") || !open) return;
    const { kind, id } = open;
    open.focus = e.target.value;
    const alerts = [...open.wrap.querySelectorAll("[data-ab=opt]")].filter((i) => i.checked).map((i) => i.value);
    try { await N().setAlerts(kind, id, alerts); }
    catch (err) { if (auth().toast) auth().toast(err.message); }
    if (!open) return;
    reattach();
    // Show exactly what was saved, and the count on the button; the menu stays open.
    const saved = new Set((N().followFor(kind, id) || {}).alerts || alerts);
    open.wrap.querySelectorAll("[data-ab=opt]").forEach((i) => { i.checked = saved.has(i.value); });
    const btn = open.wrap.querySelector(".ab__btn");
    if (btn) {
      btn.classList.toggle("is-on", alerts.length > 0);
      const n = btn.querySelector(".ab__n");
      if (alerts.length && !n) btn.insertAdjacentHTML("beforeend", `<span class="ab__n">${alerts.length}</span>`);
      else if (n) { if (alerts.length) n.textContent = String(alerts.length); else n.remove(); }
    }
  });
  // Team and player pages redraw themselves (after a setting is saved, and on their live refresh), which
  // replaces the bell. Keep the menu open: put it back on the new bell, with the same box focused.
  function reattach() {
    if (!open || open.wrap.isConnected) return;
    const fresh = document.querySelector(`[data-ab-wrap="${CSS.escape(`${open.kind}:${open.id}`)}"]`);
    if (!fresh) { open = null; return; }
    const focused = document.activeElement && document.activeElement.matches && document.activeElement.matches("[data-ab=opt]") ? document.activeElement.value : open.focus;
    const scroll = open.scroll || 0;
    if (!fresh.querySelector(".ab__pop")) fresh.insertAdjacentHTML("beforeend", popHTML(open.kind, open.id));
    const btn = fresh.querySelector(".ab__btn");
    if (btn) btn.setAttribute("aria-expanded", "true");
    open.wrap = fresh;
    const pop = fresh.querySelector(".ab__pop");
    if (pop) pop.scrollTop = scroll;
    const box = focused && fresh.querySelector(`[data-ab=opt][value="${CSS.escape(focused)}"]`);
    if (box) box.focus({ preventScroll: true });
  }
  new MutationObserver(() => { if (open && !open.wrap.isConnected) reattach(); })
    .observe(document.body, { childList: true, subtree: true });
  document.addEventListener("focusin", (e) => { if (open && e.target.matches && e.target.matches("[data-ab=opt]")) open.focus = e.target.value; });

  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && open) { const b = open.wrap.querySelector(".ab__btn"); closePop(); if (b) b.focus(); } });

  /* ---------- Following page ---------- */
  const root = document.getElementById("followingRoot");

  function teamRow(f) {
    const nba = N();
    return `<li class="fw-row">
      <a class="fw-who" href="#teams/${encodeURIComponent(f.id)}"><img class="fw-logo" src="${nba.logo(f.id)}" alt="">
        <span><b>${esc(f.name)}</b><small>${[f.record, f.conference_rank ? `${nba.ordinal(f.conference_rank)} in the ${esc(f.conference || "")}` : ""].filter(Boolean).join(" · ") || "Team"}</small></span></a>
      <span class="fw-acts">${bellHTML("team", f.id, f.name)}
        <button class="btn btn--ghost btn--sm" type="button" data-fw="unfollow" data-kind="team" data-id="${esc(f.id)}">Following</button></span>
    </li>`;
  }

  function playerRow(f) {
    const nba = N();
    const line = f.line && nba.isNum(f.line.pts) ? `${nba.fmt(f.line.pts)} PTS · ${nba.fmt(f.line.reb)} REB · ${nba.fmt(f.line.ast)} AST` : "";
    return `<li class="fw-row">
      <a class="fw-who" href="#players/${encodeURIComponent(f.id)}"><span class="fw-shot"><img src="${nba.headshot(f.id)}" alt="" loading="lazy" onerror="this.remove()"></span>
        <span><b>${esc(f.name)}</b>${f.nickname ? `<em class="fw-nick">“${esc(f.nickname)}”</em>` : ""}<small>${[f.team, f.position, line].filter(Boolean).map(esc).join(" · ")}</small></span></a>
      <span class="fw-acts">${bellHTML("player", f.id, f.name)}
        <button class="btn btn--ghost btn--sm" type="button" data-fw="unfollow" data-kind="player" data-id="${esc(f.id)}">Following</button></span>
    </li>`;
  }

  function render() {
    if (!root || location.hash.slice(1) !== "following") return;
    const a = auth();
    if (!a || !a.signedIn) {
      root.innerHTML = `<h1 class="page-title">Following</h1><p class="page-lede">Log in to follow teams and players.</p><div class="btn-row"><a class="btn btn--accent" href="#login">Log in</a></div>`;
      return;
    }
    const nba = N();
    const items = nba.follows.items;
    const teams = items.filter((f) => f.kind === "team");
    const players = items.filter((f) => f.kind === "player");
    root.innerHTML = `
      <h1 class="page-title">Following</h1>
      <p class="page-lede">Every team and player you follow, in one place. Use the bell to choose updates for each one.</p>
      ${a.accountTabsHTML ? a.accountTabsHTML("following") : ""}
      <div class="nba-grid fw-grid">
        <section class="nba-panel"><header class="nba-panel__head"><h2>Teams</h2><span class="nba-note nba-note--small">${teams.length}</span></header>
          ${!nba.follows.loaded ? `<p class="nba-note">Loading…</p>` : teams.length ? `<ul class="fw-list">${teams.map(teamRow).join("")}</ul>` : `<p class="nba-note">No teams yet. Open any team from <a class="text-link" href="#stats">Stats</a> and press Follow.</p>`}
        </section>
        <section class="nba-panel"><header class="nba-panel__head"><h2>Players</h2><span class="nba-note nba-note--small">${players.length}</span></header>
          ${!nba.follows.loaded ? `<p class="nba-note">Loading…</p>` : players.length ? `<ul class="fw-list">${players.map(playerRow).join("")}</ul>` : `<p class="nba-note">No players yet. Search for one at the top and press Follow.</p>`}
        </section>
      </div>`;
  }

  if (root) root.addEventListener("click", async (e) => {
    const el = e.target.closest("[data-fw=unfollow]");
    if (!el) return;
    el.disabled = true;
    try { await N().setFollow(el.dataset.kind, el.dataset.id, false); } catch (err) { if (auth().toast) auth().toast(err.message); }
  });

  /* ---------- Home: Your teams ---------- */
  const home = { data: null, loading: false };

  async function loadHome() {
    const a = auth();
    if (!a || !a.signedIn) { home.data = null; renderHome(); return; }
    if (home.loading) return;
    home.loading = true;
    try { home.data = await a.api("/api/follows/top-teams"); } catch (e) { /* keep */ }
    home.loading = false;
    renderHome();
  }

  function renderHome() {
    const card = document.querySelector('[aria-labelledby="followTitle"]');
    if (!card) return;
    const body = card.querySelector(".yt-body") || (() => {
      const empty = card.querySelector(".empty");
      const div = document.createElement("div");
      div.className = "yt-body";
      if (empty) empty.replaceWith(div); else card.appendChild(div);
      return div;
    })();
    const head = card.querySelector(".block__head");
    const d = home.data;
    if (!d || !d.teams.length) {
      body.innerHTML = `<div class="empty">
        <div class="empty__logos" aria-hidden="true"><span></span><span></span><span></span></div>
        <p class="empty__copy">Follow teams and players to see their next game, latest result and news first.</p>
        <button class="btn btn--primary" type="button" data-action="follow"><svg class="icon"><use href="#i-star"/></svg>Follow teams</button></div>`;
      const more = head && head.querySelector(".yt-more");
      if (more) more.remove();
      return;
    }
    const nba = N();
    const score = (g) => g.at_home ? `${g.home_score}–${g.away_score}` : `${g.away_score}–${g.home_score}`;
    const vs = (g) => `${g.at_home ? "vs" : "@"} ${esc(g.opponent || "TBD")}`;
    const when = (g) => {
      const t = Date.parse(g.date);
      if (Number.isNaN(t)) return esc(g.detail || "");
      const d = new Date(t), today = new Date();
      const tomorrow = new Date(today); tomorrow.setDate(today.getDate() + 1);
      const day = d.toDateString() === today.toDateString() ? "Today" : d.toDateString() === tomorrow.toDateString() ? "Tomorrow" : d.toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" });
      return `${day} ${d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}`;
    };
    const nextLine = (g) => !g ? "" : g.state === "in"
      ? `<span class="yt-live"><i></i>Live ${vs(g)} · ${g.home_score != null ? score(g) : ""} ${esc(g.detail || "")}</span>`
      : `<span>Next: ${vs(g)} · ${when(g)}</span>`;
    const lastLine = (g) => !g || !g.result ? "" : `<span>Last: <b class="${g.result === "W" ? "yt-w" : "yt-l"}">${g.result}</b> ${score(g)} ${vs(g)}</span>`;
    body.innerHTML = `<ul class="yt-list">${d.teams.map((t) => `<li><a class="yt-team" href="#teams/${encodeURIComponent(t.abbr)}" style="${nba.teamStyle(t)}">
        <img src="${nba.logo(t.abbr)}" alt=""><span><b>${esc(t.name)}</b><small>${[t.record, t.conference_rank ? `${nba.ordinal(t.conference_rank)} in the ${esc(String(t.conference || "").replace(/ Conference$/, ""))}` : ""].filter(Boolean).join(" · ")}</small>
        <small class="yt-games">${nextLine(t.next_game)}${lastLine(t.last_game)}</small></span>
        <svg class="icon yt-go" aria-hidden="true"><use href="#i-chevron"/></svg></a></li>`).join("")}</ul>`;
    if (head && !head.querySelector(".yt-more")) head.insertAdjacentHTML("beforeend", `<a class="text-link yt-more" href="#following"></a>`);
    const more = head && head.querySelector(".yt-more");
    if (more) more.textContent = d.total > d.teams.length ? `Show all ${d.total}` : "Go to Followed";
  }

  // Count visits to followed teams and players (for "most interacted with"), once per page view.
  let lastVisit = "";
  function countVisit() {
    const [section, detail] = (location.hash || "").slice(1).split("/");
    const kind = section === "teams" ? "team" : section === "players" ? "player" : null;
    if (!kind || !detail || !auth() || !auth().signedIn) return;
    const id = decodeURIComponent(detail);
    const key = `${kind}:${id}`;
    if (key === lastVisit || !N().isFollowing(kind, kind === "team" ? id.toUpperCase() : id)) return;
    lastVisit = key;
    auth().api("/api/follows/visit", { method: "POST", body: { kind, target_id: id } }).catch(() => {});
  }

  window.addEventListener("hashchange", () => {
    const route = (location.hash || "#home").slice(1);
    if (route === "following") render();
    if (route === "home" || route === "") loadHome();
    countVisit();
  });
  window.addEventListener("bluff:auth", () => { loadHome(); render(); });
  N().onFollows(() => { render(); loadHome(); countVisit(); });
  render();
  loadHome();

  window.BluffFollowing = { bellHTML };
})();
