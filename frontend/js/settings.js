/* Bluff — Settings (#settings): measurements, promo codes, notification
 * settings (which categories, which channels) and Block All Requests.
 * The Inbox (#notifications) is separate: it's what you received.
 * Also the developers' promo code tools on the Profile page (admins only). */
(function () {
  "use strict";

  const auth = () => window.BluffAuth;
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const root = document.getElementById("settingsRoot");
  const st = { prefs: null, mine: null, error: "", saving: false };

  async function load() {
    const a = auth();
    if (!a || !a.verified) { render(); return; }
    try {
      const [prefs, mine] = await Promise.all([a.api("/api/settings/notifications"), a.api("/api/promos/mine")]);
      st.prefs = prefs; st.mine = mine; st.error = "";
    } catch (e) { st.error = e.message; }
    render();
  }

  function sw(name, on, { disabled = false, label = "" } = {}) {
    return `<label class="sw${disabled ? " is-disabled" : ""}" title="${esc(label)}"><input type="checkbox" role="switch" data-set="${esc(name)}" ${on ? "checked" : ""} ${disabled ? "disabled" : ""} aria-label="${esc(label)}"><span aria-hidden="true"></span></label>`;
  }

  function unitsHTML() {
    const nba = window.BluffNBA;
    const units = nba ? nba.units.value : "imperial";
    const opt = (v, label, hint) => `<button class="segmented__btn" role="radio" type="button" aria-checked="${units === v}" aria-selected="${units === v}" data-auth-action="units" data-v="${v}">${label}<small>${hint}</small></button>`;
    return `<section class="g-panel acct-panel">
      <div class="g-panel__head"><h2 class="g-panel__title">Measurements</h2></div>
      <div class="segmented acct-units" role="radiogroup" aria-label="Measurements">${opt("imperial", "Imperial", "6' 8\" · 230 lbs")}${opt("metric", "Metric", "2.03 m · 104 kg")}</div>
      <p class="acct-hint">Used for player heights and weights everywhere in Bluff. Saved to your account.</p>
    </section>`;
  }

  function promoHTML() {
    const a = auth();
    const mine = st.mine;
    const list = mine && mine.redeemed.length ? `<ul class="acct-history">${mine.redeemed.map((r) => `<li><span><b>${esc(r.code)}</b><small>${esc(new Date(r.at).toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" }))}</small></span>
      <span class="acct-amount is-plus">${r.reward_kind === "credits" ? `+${Number(r.reward_value).toLocaleString()} CR` : `${r.reward_value} days Premium`}</span><span></span></li>`).join("")}</ul>` : "";
    return `<section class="g-panel acct-panel">
      <div class="g-panel__head"><h2 class="g-panel__title">Promo codes</h2></div>
      <p class="acct-hint">Bluff sometimes shares codes for credits or Bluff Premium time. They look like <b>XXXX-0000</b>, work once per account and stop working when they expire.</p>
      ${a.promoFormHTML ? a.promoFormHTML("settingsPromo") : ""}
      ${mine && mine.premium_until ? `<p class="acct-promo__ok">Bluff Premium through ${esc(new Date(mine.premium_until).toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" }))}.</p>` : ""}
      ${list ? `<h3 class="acct-subhead">Redeemed</h3>${list}` : ""}
    </section>`;
  }

  function notificationsHTML() {
    const p = st.prefs;
    if (!p) return `<section class="g-panel acct-panel"><p class="g-muted">${esc(st.error || "Loading…")}</p></section>`;
    const channels = p.channels.filter((c) => c.key !== "sms");     // no text messages on the website
    const groups = [];
    p.categories.forEach((c) => { let g = groups.find((x) => x.name === c.group); if (!g) groups.push(g = { name: c.group, items: [] }); g.items.push(c); });
    const head = `<tr><th scope="col">Category</th>${channels.map((c) => `<th scope="col">${esc(c.label)}${c.available ? "" : `<small>${esc(c.note || "Not available")}</small>`}</th>`).join("")}</tr>`;
    const rows = groups.map((g) => `<tr class="ns-group"><th colspan="${channels.length + 1}" scope="rowgroup">${esc(g.name)}</th></tr>${g.items.map((c) => `<tr>
      <th scope="row">${esc(c.label)}${c.inbox_locked && (c.key === "friend_requests" || c.key === "group_invites") ? `<small>Always in your Inbox</small>` : ""}</th>
      ${channels.map((ch) => {
        const value = p.prefs[c.key][ch.key];
        if (c.channels && !c.channels.includes(ch.key)) return `<td class="ns-na" aria-label="${esc(`${c.label}: ${ch.label} not offered`)}">–</td>`;
        const locked = !ch.available || (ch.key === "inbox" && c.inbox_locked);
        return `<td>${sw(`${c.key}.${ch.key}`, value, { disabled: locked, label: `${c.label}: ${ch.label}` })}</td>`;
      }).join("")}</tr>`).join("")}`).join("");
    return `<section class="g-panel acct-panel">
      <div class="g-panel__head"><h2 class="g-panel__title">Notification settings</h2></div>
      <p class="acct-hint">Choose what you hear about and where. Your <a class="text-link" href="#notifications">Inbox</a> keeps what you received. Alerts for one team or player are picked with the bell on their page or in <a class="text-link" href="#following">Following</a>; following alone doesn't turn any on.</p>
      <div class="ns-wrap"><table class="ns-table">${head}${rows}</table></div>
      <p class="acct-hint">Push is for Announcements only and needs push turned on for this device (below). Announcement emails are off until you turn them on. Email goes to your verified address.</p>
    </section>
    <div id="deliveryPanels"></div>
    <section class="g-panel acct-panel">
      <div class="g-panel__head"><h2 class="g-panel__title">Sound</h2></div>
      <div class="acct-row ns-block"><span><b>Notification sound</b><small>A short chime when something new reaches your Inbox while Bluff is open. Saved on this device.</small></span>
        ${sw("sound", !window.BluffSocial || window.BluffSocial.sound.on, { label: "Notification sound" })}</div>
    </section>
    <section class="g-panel acct-panel">
      <div class="g-panel__head"><h2 class="g-panel__title">Requests</h2></div>
      <div class="acct-row ns-block"><span><b>Block all requests</b><small>No one can send you new friend requests or group invitations. ${p.pending_requests ? `${p.pending_requests} already waiting stay in your Inbox and can still be answered.` : ""}</small></span>
        ${sw("block_requests", p.block_requests, { label: "Block all requests" })}</div>
    </section>`;
  }

  function render() {
    if (!root || location.hash.slice(1) !== "settings") return;
    const a = auth();
    if (!a || !a.signedIn) {
      root.innerHTML = `<h1 class="page-title">Settings</h1><p class="page-lede">Log in to change your settings.</p><div class="btn-row"><a class="btn btn--accent" href="#login">Log in</a></div>`;
      return;
    }
    root.innerHTML = `
      <h1 class="page-title">Settings</h1>
      <p class="page-lede">Measurements, promo codes and notifications.</p>
      ${a.accountTabsHTML("settings")}
      <div class="acct-grid">
        <div class="acct-col">${a.verified ? notificationsHTML() : `<section class="g-panel acct-panel"><p class="g-muted">Verify your email to manage notifications.</p></section>`}</div>
        <div class="acct-col">${unitsHTML()}${a.verified ? promoHTML() : ""}</div>
      </div>`;
    window.dispatchEvent(new CustomEvent("bluff:settings-rendered"));
  }

  if (root) root.addEventListener("change", async (e) => {
    const name = e.target.dataset.set;
    if (!name) return;
    if (name === "sound") {
      const social = window.BluffSocial;
      if (social) { social.sound.set(e.target.checked); social.sound.unlock(); if (e.target.checked) social.sound.chime(0, true); }
      if (auth().toast) auth().toast(e.target.checked ? "Notification sound on." : "Notification sound off.");
      return;
    }
    const body = {};
    if (name === "block_requests") body.block_requests = e.target.checked;
    else {
      const [category, channel] = name.split(".");
      body.prefs = { [category]: { [channel]: e.target.checked } };
    }
    try {
      st.prefs = await auth().api("/api/settings/notifications", { method: "PUT", body });
      if (auth().toast) auth().toast("Saved.");
    } catch (err) { if (auth().toast) auth().toast(err.message); }
    render();
  });

  /* ---------- Developers: promo codes (Profile page, admins only) ---------- */
  const adm = { codes: null, dev: null, error: "", made: null, busy: false };

  async function loadAdmin() {
    try {
      const [list, dev] = await Promise.all([auth().api("/api/admin/promos"), auth().api("/api/admin/promos/dev-code")]);
      adm.codes = list.codes; adm.dev = dev; adm.error = "";
    } catch (e) { adm.error = e.message; }
    renderAdmin();
  }

  function renderAdmin() {
    const box = document.getElementById("promoAdmin");
    const a = auth();
    if (!box || !a || !a.user || !a.user.is_admin) return;
    const dev = adm.dev;
    const rows = (adm.codes || []).filter((c) => !c.rotating).map((c) => `<li>
      <span><b class="acct-code">${esc(c.code)}</b><small>${c.reward_kind === "credits" ? `${Number(c.reward_value).toLocaleString()} credits` : `${c.reward_value} Premium days`} · ${c.redemptions}${c.max_redemptions ? `/${c.max_redemptions}` : ""} used${c.expires_at ? ` · ends ${esc(new Date(c.expires_at).toLocaleDateString())}` : ""}</small></span>
      <span class="acct-badge ${c.active ? "is-ok" : ""}">${c.active ? "Active" : "Off"}</span>
      <span class="acct-admin__acts"><button class="g-linkbtn" type="button" data-pa="toggle" data-id="${c.id}" data-on="${c.active ? 0 : 1}">${c.active ? "Turn off" : "Turn on"}</button>
        <button class="g-linkbtn fr-remove" type="button" data-pa="remove" data-id="${c.id}" data-code="${esc(c.code)}">Remove</button></span></li>`).join("");
    box.innerHTML = `<section class="g-panel acct-panel acct-admin">
      <div class="g-panel__head"><h2 class="g-panel__title">Admin · Promo codes</h2></div>
      ${dev ? `<div class="pa-dev"><span><small>Testing code · 1,000 credits · any account, repeatable</small><b class="acct-code">${esc(dev.code)}</b><small>Rotates ${esc(new Date(dev.expires_at).toLocaleString([], { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }))}</small></span>
        <button class="btn btn--ghost btn--sm" type="button" data-pa="copy" data-code="${esc(dev.code)}">Copy</button></div>` : ""}
      <form class="pa-form" data-pa-form="create" novalidate>
        <input class="acct-input acct-input--code" name="code" placeholder="XMAS-2026 (empty = random)" maxlength="9" autocomplete="off" aria-label="Code">
        <select name="reward_kind" aria-label="Reward"><option value="credits">Credits</option><option value="premium_days">Premium days</option></select>
        <input class="acct-input acct-input--num" name="reward_value" type="number" min="1" step="1" value="1000" aria-label="Amount">
        <input class="acct-input" name="expires_at" type="date" aria-label="Expires (optional)" title="Expires (optional)">
        <input class="acct-input acct-input--num" name="max_redemptions" type="number" min="1" step="1" placeholder="Max uses" aria-label="Max total uses (optional)">
        <button class="btn btn--accent" type="submit" ${adm.busy ? "disabled" : ""}>Create</button>
      </form>
      ${adm.error ? `<p class="form-error" role="alert">${esc(adm.error)}</p>` : ""}
      ${adm.made ? `<p class="acct-promo__ok">Created <b class="acct-code">${esc(adm.made)}</b>.</p>` : ""}
      ${rows ? `<ul class="acct-history pa-list">${rows}</ul>` : `<p class="g-muted g-small">No codes yet.</p>`}
      <p class="acct-hint">Codes are matched exactly and never reused. Standard codes work once per account. Premium days are recorded now; nothing is gated on Premium yet.</p>
    </section>`;
  }

  document.addEventListener("submit", async (e) => {
    const form = e.target.closest("[data-pa-form=create]");
    if (!form) return;
    e.preventDefault();
    const f = new FormData(form);
    const body = { reward_kind: f.get("reward_kind"), reward_value: Number(f.get("reward_value")) };
    if (String(f.get("code") || "").trim()) body.code = String(f.get("code")).trim();
    if (f.get("expires_at")) body.expires_at = String(f.get("expires_at"));
    if (f.get("max_redemptions")) body.max_redemptions = Number(f.get("max_redemptions"));
    adm.busy = true; adm.error = ""; adm.made = null; renderAdmin();
    try { const made = await auth().api("/api/admin/promos", { method: "POST", body }); adm.made = made.code; }
    catch (err) { adm.error = err.message; }
    adm.busy = false;
    loadAdmin();
  });
  document.addEventListener("click", async (e) => {
    const el = e.target.closest("[data-pa]");
    if (!el) return;
    const what = el.dataset.pa;
    try {
      if (what === "toggle") await auth().api(`/api/admin/promos/${el.dataset.id}`, { method: "PATCH", body: { active: el.dataset.on === "1" } });
      else if (what === "remove") {
        if (!confirm(`Remove ${el.dataset.code} for good? It can never be redeemed again.`)) return;
        await auth().api(`/api/admin/promos/${el.dataset.id}`, { method: "DELETE" });
      } else if (what === "copy") {
        if (navigator.clipboard && window.isSecureContext) await navigator.clipboard.writeText(el.dataset.code);
        if (auth().toast) auth().toast(`Copied ${el.dataset.code}.`);
        return;
      }
    } catch (err) { adm.error = err.message; }
    loadAdmin();
  });

  window.addEventListener("bluff:account-rendered", () => {
    const a = auth();
    if (a && a.user && a.user.is_admin) { if (adm.codes) renderAdmin(); else loadAdmin(); }
  });
  window.addEventListener("bluff:account-changed", () => { if (location.hash.slice(1) === "settings") load(); });
  window.addEventListener("hashchange", () => { if (location.hash.slice(1) === "settings") { render(); load(); } });
  window.addEventListener("bluff:auth", () => { if (location.hash.slice(1) === "settings") { render(); if (!st.prefs) load(); } });
  if (window.BluffNBA) window.BluffNBA.onUnits(() => render());
  if (location.hash.slice(1) === "settings") { render(); load(); }
})();
