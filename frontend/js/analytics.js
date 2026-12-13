/* Bluff — admin Analytics (#analytics): accounts and real activity.
 *
 * Admins only. The menu link is shown only to admins, and the API itself answers 404 to everyone else
 * (backend/admin_analytics.py), so typing #analytics or calling the API gets an ordinary account nothing.
 * Every number comes from what the server recorded; nothing here is estimated.
 */
(function () {
  "use strict";

  const root = document.getElementById("analyticsRoot");
  if (!root) return;
  const auth = () => window.BluffAuth;
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const isAdmin = () => Boolean(auth() && auth().token && auth().user && auth().user.is_admin);

  const st = { summary: null, list: null, q: "", status: "all", sort: "activity", dir: "desc", page: 1, per: 25, busy: false, error: "",
    tab: "accounts", res: null, range: "hourly" };
  let typing = null;

  const STATUS = { online: "Online now", active: "Active today", recent: "Recently active", inactive: "Inactive" };
  const num = (n) => (n == null ? "—" : Number(n).toLocaleString());

  function when(iso) {
    if (!iso) return null;
    const d = new Date(iso);
    const s = Math.round((Date.now() - d.getTime()) / 1000);
    if (s < 60) return "just now";
    if (s < 3600) return `${Math.round(s / 60)} min ago`;
    if (s < 86400) return `${Math.round(s / 3600)} h ago`;
    if (s < 86400 * 30) return `${Math.round(s / 86400)} d ago`;
    return d.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
  }
  const stamp = (iso, empty = "—") => (iso ? `<time datetime="${esc(iso)}" title="${esc(new Date(iso).toLocaleString())}">${esc(when(iso))}</time>` : `<span class="an-none">${empty}</span>`);
  const minutes = (m) => (m ? (m >= 60 ? `${Math.floor(m / 60)} h ${m % 60} min` : `${m} min`) : "0 min");

  function notFound() {
    // Same page an unknown address shows: nothing here says an admin page exists.
    root.innerHTML = `<h1 class="page-title">Not built yet</h1><p class="page-lede">This page is part of a later stage of Bluff.</p>
      <div class="soon"><a class="btn btn--primary" href="#home">Back to home</a></div>`;
  }

  function card(label, value, note, shown) {
    return `<div class="an-stat"><span class="an-stat__label">${esc(label)}</span><b class="an-stat__value">${esc(shown || num(value))}</b>${note ? `<span class="an-stat__note">${esc(note)}</span>` : ""}</div>`;
  }

  function dailyChart(daily) {
    const tracked = daily.filter((d) => d.users != null);
    if (!tracked.length) return `<p class="an-note">Daily activity starts filling in from today.</p>`;
    const max = Math.max(1, ...tracked.map((d) => d.users));
    const bars = daily.map((d) => {
      const label = new Date(`${d.day}T12:00:00Z`).toLocaleDateString(undefined, { month: "short", day: "numeric" });
      if (d.users == null) return `<li class="an-bar is-untracked" title="${esc(label)}: before tracking began"><em></em><span></span><small>${esc(label.split(" ")[1] || label)}</small></li>`;
      return `<li class="an-bar" title="${esc(label)}: ${d.users} account${d.users === 1 ? "" : "s"}, ${minutes(d.minutes)}">
        <em>${d.users || ""}</em><span style="height:${Math.round((d.users / max) * 100)}%"></span><small>${esc(label.split(" ")[1] || label)}</small></li>`;
    }).join("");
    return `<ol class="an-bars" aria-label="Accounts active each day, last 14 days">${bars}</ol>`;
  }

  function summaryHTML(s) {
    const since = s.tracking_since ? new Date(s.tracking_since).toLocaleString(undefined, { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" }) : null;
    return `
      <section class="an-block">
        <h2 class="an-h">Accounts</h2>
        <div class="an-stats">
          ${card("Registered", s.accounts.registered, "every account in the database")}
          ${card("Verified email", s.accounts.verified)}
          ${card("Not verified", s.accounts.unverified)}
          ${card("New, 24 hours", s.accounts.new_24h)}
          ${card("New, 7 days", s.accounts.new_7d)}
          ${card("New, 30 days", s.accounts.new_30d)}
        </div>
      </section>
      <section class="an-block">
        <h2 class="an-h">Activity</h2>
        <div class="an-stats">
          ${card("Online now", s.activity.online_now, "a page open in the last 2.5 min")}
          ${card("Active, 24 hours", s.activity.active_24h)}
          ${card("Active, 7 days", s.activity.active_7d)}
          ${card("Active, 30 days", s.activity.active_30d)}
          ${card("Inactive 7+ days", s.activity.inactive_7d, "includes no activity recorded")}
          ${card("No activity recorded", s.activity.never_recorded)}
          ${card("Signed-in devices", s.sessions.signed_in_devices, `${num(s.sessions.accounts_signed_in)} accounts`)}
          ${card("Time on Bluff, 7 days", null, `${num(s.time.users_7d)} accounts · ${minutes(s.time.minutes_today)} today`, minutes(s.time.minutes_7d))}
        </div>
        <h3 class="an-sub">Accounts active each day</h3>
        ${dailyChart(s.time.daily)}
      </section>
      <details class="an-about">
        <summary>Where these numbers come from</summary>
        <ul>
          <li><b>Registered, verified, new:</b> every account's sign-up date, complete history.</li>
          <li><b>Last activity:</b> the later of a sign-in and the "still here" signal a Bluff page sends once a minute while it's open and on screen. Verified accounts have sent it since Friends launched; unverified accounts only since ${since ? esc(since) : "activity tracking began"}.</li>
          <li><b>Last login, signed-in devices, time on Bluff:</b> recorded since ${since ? esc(since) : "activity tracking began"}. Earlier logins weren't kept; when a still-signed-in device shows one, it's marked "device".</li>
          <li><b>Online now</b> means heard from in the last 2.5 minutes. Someone who closes Bluff drops off within that time; nobody is labeled online without a recent signal.</li>
          <li>${Object.entries(s.definitions).map(([k, v]) => `<b>${esc(STATUS[k] || k)}:</b> ${esc(v)}`).join(" ")}</li>
        </ul>
      </details>`;
  }

  function rowHTML(u) {
    const name = u.display_name && u.display_name !== u.username ? `${esc(u.display_name)} <small>@${esc(u.username)}</small>` : `<span>@${esc(u.username)}</span>`;
    const login = u.last_login_at ? `${stamp(u.last_login_at)}${u.last_login_source === "device" ? ` <small class="an-tag" title="From a device that's still signed in; logins before tracking began weren't recorded">device</small>` : ""}` : `<span class="an-none">not recorded</span>`;
    return `<tr>
      <td class="an-user"><b>${name}</b><small>${esc(u.email)}${u.verified ? "" : " · not verified"}</small></td>
      <td><span class="an-status an-status--${esc(u.status)}">${esc(STATUS[u.status] || u.status)}</span></td>
      <td>${stamp(u.last_activity_at, "none recorded")}</td>
      <td>${login}</td>
      <td>${stamp(u.registered_at)}</td>
      <td class="an-num">${u.devices}</td>
      <td class="an-num" title="Today: ${esc(minutes(u.minutes_today))}">${esc(minutes(u.minutes_7d))}</td>
    </tr>`;
  }

  function sortHead(key, label) {
    const on = st.sort === key;
    const next = on && st.dir === "desc" ? "asc" : "desc";
    return `<th aria-sort="${on ? (st.dir === "desc" ? "descending" : "ascending") : "none"}"><button type="button" class="an-sort${on ? " is-on" : ""}" data-an-sort="${key}" data-an-dir="${next}">${esc(label)}${on ? (st.dir === "desc" ? " ↓" : " ↑") : ""}</button></th>`;
  }

  function listHTML(l) {
    const statuses = [["all", "All"], ["online", "Online now"], ["active", "Active today"], ["recent", "Recently active"], ["inactive", "Inactive"]];
    const from = l.total ? (l.page - 1) * l.per_page + 1 : 0, to = Math.min(l.total, l.page * l.per_page);
    return `
      <section class="an-block">
        <h2 class="an-h">Accounts</h2>
        <div class="an-tools">
          <label class="an-search"><span class="visually-hidden">Search accounts</span>
            <svg class="icon" aria-hidden="true"><use href="#i-search"/></svg>
            <input type="search" data-an="q" placeholder="Search name, username or email" value="${esc(st.q)}" autocomplete="off" spellcheck="false"></label>
          <div class="an-filters" role="radiogroup" aria-label="Show">${statuses.map(([k, t]) => `<button type="button" role="radio" aria-checked="${st.status === k}" class="chip${st.status === k ? " is-active" : ""}" data-an-status="${k}">${esc(t)}</button>`).join("")}</div>
        </div>
        <div class="an-table-wrap">
          <table class="an-table">
            <thead><tr>${sortHead("name", "Account")}<th>Status</th>${sortHead("activity", "Last activity")}${sortHead("login", "Last login")}${sortHead("registered", "Registered")}<th class="an-num" title="Devices signed in right now">Devices</th><th class="an-num" title="Minutes with Bluff open and on screen, last 7 days">Time, 7 d</th></tr></thead>
            <tbody>${l.users.length ? l.users.map(rowHTML).join("") : `<tr><td colspan="7" class="an-empty">No accounts match.</td></tr>`}</tbody>
          </table>
        </div>
        <div class="an-pager">
          <span>${l.total ? `${num(from)}–${num(to)} of ${num(l.total)}` : "0 accounts"}</span>
          <button type="button" class="btn btn--ghost btn--sm" data-an-page="${l.page - 1}" ${l.page <= 1 ? "disabled" : ""}>Previous</button>
          <span>Page ${l.page} of ${l.pages}</span>
          <button type="button" class="btn btn--ghost btn--sm" data-an-page="${l.page + 1}" ${l.page >= l.pages ? "disabled" : ""}>Next</button>
        </div>
      </section>`;
  }

  function render() {
    if (!isAdmin()) { notFound(); return; }
    const focused = document.activeElement && document.activeElement.dataset && document.activeElement.dataset.an === "q";
    const caret = focused ? document.activeElement.selectionStart : null;
    const tabs = `<nav class="an-tabs" aria-label="Analytics sections">
        <a href="#analytics" class="an-tab${st.tab === "accounts" ? " is-on" : ""}" ${st.tab === "accounts" ? 'aria-current="page"' : ""}>Accounts</a>
        <a href="#analytics/resources" class="an-tab${st.tab === "resources" ? " is-on" : ""}" ${st.tab === "resources" ? 'aria-current="page"' : ""}>Resources</a></nav>`;
    const lede = st.tab === "resources" ? "What Bluff uses of each service, and how close it is to each plan's limits. Admins only."
      : "Who has a Bluff account and who is actually using it. Admins only.";
    const body = st.tab === "resources"
      ? (st.res ? window.BluffResources.html(st.res, st.range) : `<p class="an-note">Loading…</p>`)
      : `${st.summary ? summaryHTML(st.summary) : `<p class="an-note">Loading…</p>`}${st.list ? listHTML(st.list) : ""}`;
    root.innerHTML = `<div class="an">
      <header class="an-head"><div><h1 class="page-title">Analytics</h1>
        <p class="page-lede">${esc(lede)}</p></div>
        <button class="btn btn--ghost btn--sm" type="button" data-an="refresh">Refresh</button></header>
      ${tabs}
      ${st.error ? `<p class="an-error" role="alert">${esc(st.error)}</p>` : ""}
      ${body}
    </div>`;
    if (focused) { const i = root.querySelector('[data-an="q"]'); if (i) { i.focus(); i.setSelectionRange(caret, caret); } }
  }

  async function loadSummary() {
    try { st.summary = await auth().api("/api/admin/analytics/summary"); st.error = ""; }
    catch (e) { if (/not found/i.test(e.message || "")) { notFound(); return false; } st.error = e.message || "Couldn't load Analytics."; }
    return true;
  }
  async function loadList() {
    const p = new URLSearchParams({ q: st.q, status: st.status, sort: st.sort, dir: st.dir, page: String(st.page), per_page: String(st.per) });
    try { st.list = await auth().api(`/api/admin/analytics/users?${p}`); st.error = ""; }
    catch (e) { st.error = e.message || "Couldn't load accounts."; }
  }
  async function loadResources() {
    try { st.res = await auth().api("/api/admin/analytics/resources"); st.error = ""; }
    catch (e) { if (/not found/i.test(e.message || "")) { notFound(); return false; } st.error = e.message || "Couldn't load resource usage."; }
    return true;
  }
  async function loadAll() {
    if (!isAdmin()) { notFound(); return; }
    render();
    if (st.tab === "resources") {
      if (await loadResources() === false) return;
      render();
      return;
    }
    if (await loadSummary() === false) return;
    await loadList();
    render();
  }

  root.addEventListener("click", async (e) => {
    const r = e.target.closest("[data-res-range]");
    if (r) { st.range = r.dataset.resRange; render(); return; }
    const t = e.target.closest("[data-an-status],[data-an-sort],[data-an-page],[data-an=refresh]");
    if (!t) return;
    if (st.tab === "resources") { if (t.dataset.an === "refresh") { await loadResources(); render(); } return; }
    if (t.dataset.anStatus) { st.status = t.dataset.anStatus; st.page = 1; }
    else if (t.dataset.anSort) { st.sort = t.dataset.anSort; st.dir = t.dataset.anDir; st.page = 1; }
    else if (t.dataset.anPage) { st.page = Math.max(1, Number(t.dataset.anPage)); }
    else if (t.dataset.an === "refresh") { await loadSummary(); }
    await loadList();
    render();
  });
  root.addEventListener("input", (e) => {
    if (e.target.dataset.an !== "q") return;
    st.q = e.target.value;
    clearTimeout(typing);
    typing = setTimeout(async () => { st.page = 1; await loadList(); render(); }, 250);
  });

  function menu() {
    const item = document.getElementById("menuAnalytics");
    if (item) item.hidden = !isAdmin();
  }
  function onRoute() {
    menu();
    const parts = (location.hash || "").replace(/^#/, "").split(/[/?]/);
    if (parts[0] !== "analytics") return;
    st.tab = parts[1] === "resources" ? "resources" : "accounts";
    loadAll();
  }
  window.addEventListener("hashchange", onRoute);
  window.addEventListener("bluff:auth", onRoute);
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", onRoute); else onRoute();
})();
