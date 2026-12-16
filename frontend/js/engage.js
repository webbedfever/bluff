/* Bluff — referrals, announcements and how people are reached.
 *   Friends page       your referral code and link, under Add a friend (#invite now opens #friends)
 *   #register          fills in a friend's code from ?ref= (links look like /?ref=ABCD2345#register)
 *   #announcements     admins: write once, pick channels, preview, send; history and results
 *   #announcements/<id> anyone who received it: read the whole announcement
 *   #unsubscribe?u=&k=  the link in announcement emails (no sign-in needed)
 *   Settings            the "Push on this device" panel (filled into #deliveryPanels)
 * Every rule (limits, admin-only, consent) is enforced by the server; this file only shows it. */
(function () {
  "use strict";

  const auth = () => window.BluffAuth;
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const route = () => (location.hash || "#home").slice(1).split("?")[0].split("/");
  const toast = (m) => { if (auth() && auth().toast) auth().toast(m); };
  const fmtDate = (iso) => iso ? new Date(iso).toLocaleString([], { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" }) : "";
  async function copy(text, label) {
    try { await navigator.clipboard.writeText(text); toast(`${label} copied.`); }
    catch (e) { window.prompt(`Copy your ${label.toLowerCase()}:`, text); }
  }

  /* =========================================================
     Sign-up: a friend's code from the link
     ========================================================= */
  const REF_KEY = "bluff_ref_code";
  (function rememberRef() {
    const params = new URLSearchParams(location.search);
    const ref = (params.get("ref") || "").replace(/[^A-Za-z0-9]/g, "").slice(0, 12).toUpperCase();
    if (!ref) return;
    try { sessionStorage.setItem(REF_KEY, ref); } catch (e) { /* private mode */ }
    params.delete("ref");
    try { history.replaceState(null, "", location.pathname + (params.toString() ? `?${params}` : "") + (location.hash || "#register")); } catch (e) { /* ignore */ }
    if (!location.hash || location.hash === "#home") location.hash = "#register";
  })();

  async function fillRegister() {
    const input = document.getElementById("registerReferral");
    const note = document.getElementById("registerReferralNote");
    if (!input) return;
    let ref = "";
    try { ref = sessionStorage.getItem(REF_KEY) || ""; } catch (e) { /* ignore */ }
    if (ref && !input.value) input.value = ref;
    if (!note) return;
    const code = input.value.replace(/[^A-Za-z0-9]/g, "");
    if (!code) { note.textContent = "Got a code from a friend? You both get credits when you verify your email."; note.className = "field-hint"; return; }
    try {
      const r = await auth().api(`/api/referrals/check/${encodeURIComponent(code)}`, { signedIn: false });
      note.textContent = `Invited by @${r.username}. You both get credits once you verify your email.`;
      note.className = "field-hint is-ok";
    } catch (e) { note.textContent = "That code doesn't exist. Check it, or leave it empty."; note.className = "field-hint is-error"; }
  }
  document.addEventListener("change", (e) => { if (e.target.id === "registerReferral") fillRegister(); });

  /* =========================================================
     Friends page: your referral code (under "Add a friend")
     ========================================================= */
  const inv = { data: null, error: "", loading: false };

  async function loadReferral() {
    if (inv.loading) return;
    inv.loading = true;
    try { inv.data = await auth().api("/api/referrals/me"); inv.error = ""; } catch (e) { inv.error = e.message; }
    inv.loading = false;
    renderReferral();
  }

  function renderReferral() {
    const box = document.getElementById("friendsReferral");
    if (!box) return;
    const a = auth();
    if (!a || !a.signedIn) { box.innerHTML = ""; return; }
    const d = inv.data;
    if (!d) { box.innerHTML = `<section class="g-panel fr-panel ref-panel"><div class="g-panel__head"><h2 class="g-panel__title">Invite friends to Bluff</h2></div><p class="g-muted g-small">${esc(inv.error || "Loading…")}</p></section>`; return; }
    const statusClass = { rewarded: "is-ok", pending: "", not_rewarded: "is-off" };
    const hist = d.history.length ? `<ul class="acct-history ref-history">${d.history.map((h) => `<li>
        <span><b>@${esc(h.username)}</b><small>Joined ${esc(new Date(h.joined_at).toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" }))}</small></span>
        <span class="acct-badge ${statusClass[h.status] || ""}">${esc(h.status === "rewarded" ? `+${d.rewards.referrer} CR` : h.status === "pending" ? "Pending" : "No reward")}</span>
        <span class="ref-history__why">${esc(h.status === "not_rewarded" && h.reason ? h.reason : h.label)}</span></li>`).join("")}</ul>` : "";
    box.innerHTML = `<section class="g-panel fr-panel ref-panel" aria-labelledby="refTitle">
        <div class="g-panel__head"><h2 class="g-panel__title" id="refTitle">Invite friends to Bluff</h2>
          <span class="g-muted g-small">${d.successful}/${d.successful_max} joined</span></div>
        <p class="acct-hint">When a friend signs up with your code and verifies their email, you get <b>${d.rewards.referrer} credits</b> and they get <b>${d.rewards.referred}</b>.</p>
        <div class="ref-code"><b class="acct-code" id="refCode">${esc(d.code)}</b>
          <button class="btn btn--ghost btn--sm" type="button" data-ref="copy-code"><svg class="icon" aria-hidden="true"><use href="#i-copy"/></svg>Copy code</button></div>
        <div class="acct-inline"><input class="acct-input" id="refLink" value="${esc(d.link)}" readonly aria-label="Your referral link">
          <button class="btn btn--ghost" type="button" data-ref="copy-link"><svg class="icon" aria-hidden="true"><use href="#i-link"/></svg>Copy link</button></div>
        <div class="ref-stats">
          <span><b>${d.successful}<small>/${d.successful_max}</small></b>Friends joined</span>
          <span><b>${Number(d.credits_earned).toLocaleString()}</b>Credits earned</span>
        </div>
        ${d.pending ? `<p class="acct-hint">${d.pending} friend${d.pending === 1 ? " has" : "s have"} joined and still need${d.pending === 1 ? "s" : ""} to verify their email.</p>` : ""}
        ${hist}
        ${d.invited_by ? `<p class="acct-hint">You joined with @${esc(d.invited_by.username)}'s code.</p>` : ""}
      </section>`;
  }

  document.addEventListener("click", (e) => {
    const el = e.target.closest("[data-ref]");
    if (!el || !inv.data) return;
    if (el.dataset.ref === "copy-code") copy(inv.data.code, "Code");
    else if (el.dataset.ref === "copy-link") copy(inv.data.link, "Link");
  });

  /* =========================================================
     #announcements — admin editor and history; #announcements/<id> — reader
     ========================================================= */
  const annRoot = document.getElementById("announcementsRoot");
  const CH_LABEL = { inbox: "Website Inbox", email: "Email", sms: "Text message (SMS)", push: "Push notification" };
  const ann = { list: null, channels: null, audienceAll: 0, error: "", preview: null, busy: false, form: null, sendKey: null, reader: null };
  const newKey = () => (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random().toString(16).slice(2)).slice(0, 36);

  async function loadAdmin() {
    try {
      const r = await auth().api("/api/admin/announcements");
      ann.list = r.announcements; ann.channels = r.channels; ann.audienceAll = r.audience_all; ann.error = "";
    } catch (e) { ann.error = e.message; }
    renderAnnouncements();
  }

  async function loadReader(id) {
    ann.reader = null;
    renderAnnouncements();
    try { ann.reader = await auth().api(`/api/announcements/${encodeURIComponent(id)}`); }
    catch (e) { ann.reader = { error: e.message }; }
    renderAnnouncements();
    window.dispatchEvent(new CustomEvent("bluff:inbox", { detail: { what: "read" } }));
  }

  function bodyHTML(text) {
    return String(text || "").split(/\n\s*\n/).map((p) => `<p>${esc(p).replace(/\n/g, "<br>")}</p>`).join("");
  }

  function ctaHTML(link) {
    if (!link) return "";
    const ext = /^https:\/\//.test(link);
    return `<p><a class="btn btn--accent" href="${esc(link)}" ${ext ? 'target="_blank" rel="noopener"' : ""}>${ext ? "Learn more" : "Open in Bluff"}</a></p>`;
  }

  function readerHTML() {
    const r = ann.reader;
    if (!r) return `<p class="g-muted">Loading…</p>`;
    if (r.error) return `<h1 class="page-title">Announcement</h1><p class="page-lede">${esc(r.error)}</p><div class="btn-row"><a class="btn btn--ghost" href="#notifications">Back to Inbox</a></div>`;
    return `<article class="g-panel ann-read">
        <span class="acct-eyebrow">Announcement from Bluff</span>
        <h1 class="page-title">${esc(r.title)}</h1>
        <time class="ann-read__date" datetime="${esc(r.published_at)}">${esc(fmtDate(r.published_at))}</time>
        <div class="ann-read__body">${bodyHTML(r.body)}</div>
        ${ctaHTML(r.link)}
      </article>
      <div class="btn-row"><a class="btn btn--ghost" href="#notifications">Back to Inbox</a></div>`;
  }

  function formValues() {
    const f = document.getElementById("annForm");
    if (!f) return ann.form || {};
    const data = new FormData(f);
    return {
      title: String(data.get("title") || ""), body: String(data.get("body") || ""), link: String(data.get("link") || ""),
      audience: String(data.get("audience") || "all"), usernames: String(data.get("usernames") || ""),
      include_admins: data.get("include_admins") === "on", channels: data.getAll("channels").map(String),
    };
  }

  function requestBody(v, extra = {}) {
    return { title: v.title, body: v.body, link: v.link.trim() || null, audience: v.audience,
      usernames: v.audience === "users" ? v.usernames.split(/[\s,]+/).filter(Boolean) : [],
      include_admins: v.include_admins, channels: v.channels, send_key: ann.sendKey || (ann.sendKey = newKey()), ...extra };
  }

  function resultText(results, ch) {
    const r = (results || {})[ch];
    if (!r) return "Waiting…";
    const parts = [];
    if (r.sent) parts.push(`${r.sent} sent`);
    if (r.pending || r.sending) parts.push(`${(r.pending || 0) + (r.sending || 0)} sending`);
    if (r.failed) parts.push(`<b class="ann-fail">${r.failed} failed</b>`);
    if (r.skipped) parts.push(`${r.skipped} skipped`);
    return parts.join(" · ") || "Nobody";
  }

  function adminHTML() {
    const v = ann.form || { title: "", body: "", link: "", audience: "all", usernames: "", include_admins: false, channels: ["inbox"] };
    const chs = ann.channels || {};
    const box = (ch) => {
      const st = chs[ch] || { available: ch === "inbox" };
      return `<label class="ann-ch${st.available ? "" : " is-off"}"><input type="checkbox" name="channels" value="${ch}" ${v.channels.includes(ch) ? "checked" : ""} ${st.available ? "" : "disabled"}>
        <span><b>${esc(CH_LABEL[ch])}</b><small>${st.available ? (st.note ? esc(st.note) : ch === "inbox" ? "Everyone's Inbox (unless they turned it off)" : ch === "email" ? "Only people who turned on email announcements" : ch === "sms" ? "Only people who confirmed a phone number" : "Only devices with push turned on") : esc(st.note || "Not set up")}</small></span></label>`;
    };
    const p = ann.preview;
    const preview = p ? `<section class="g-panel acct-panel ann-preview" aria-live="polite">
        <div class="g-panel__head"><h2 class="g-panel__title">Preview</h2></div>
        <div class="ann-preview__inbox"><span class="pav pav--md pav--icon"><svg class="icon" aria-hidden="true"><use href="#i-bell"/></svg></span>
          <span><b>${esc(p.title)}</b><span>${esc(p.body.slice(0, 160))}${p.body.length > 160 ? "…" : ""}</span><small>Announcement · now</small></span></div>
        ${p.channels.includes("push") ? `<p class="acct-hint"><b>Push:</b> ${esc(p.push.title)} — ${esc(p.push.body)}</p>` : ""}
        <ul class="ann-reach">${p.channels.map((c) => `<li><span>${esc(CH_LABEL[c])}</span><b>${p.reach[c]} of ${p.audience}</b></li>`).join("")}</ul>
        ${Object.keys(p.unavailable || {}).length ? `<p class="form-error">${esc(Object.values(p.unavailable).join(" "))}</p>` : ""}
        <div class="btn-row"><button class="btn btn--accent" type="button" data-ann="send" ${ann.busy ? "disabled" : ""}>Send to ${p.audience} ${p.audience === 1 ? "person" : "people"}</button>
          <button class="btn btn--ghost" type="button" data-ann="edit">Keep editing</button></div>
        <p class="acct-hint">Emails, texts and pushes can't be taken back once sent.</p>
      </section>` : "";
    const rows = (ann.list || []).map((a) => `<li class="ann-item">
        <div class="ann-item__head"><b>${esc(a.title)}</b><small>${esc(fmtDate(a.published_at))} · ${a.audience === "all" ? "All users" : `${a.recipients} selected`}${a.include_admins ? " + admins" : ""}</small></div>
        <ul class="ann-results">${a.channels.map((c) => `<li><span>${esc(CH_LABEL[c])}</span><span>${resultText(a.results, c)}</span></li>`).join("")}</ul>
        <div class="ann-item__acts"><a class="g-linkbtn" href="#announcements/${a.id}">Open</a>
          ${Object.values(a.results || {}).some((r) => r.failed) ? `<button class="g-linkbtn" type="button" data-ann="retry" data-id="${a.id}">Retry failed</button>` : ""}
          <button class="g-linkbtn" type="button" data-ann="refresh">Refresh</button>
          <button class="g-linkbtn fr-remove" type="button" data-ann="archive" data-id="${a.id}">Archive</button></div></li>`).join("");
    return `
      <h1 class="page-title">Announcements</h1>
      <p class="page-lede">Write a message once and choose how it reaches people. Admins only.</p>
      <div class="acct-grid">
        <div class="acct-col">
          <form class="g-panel acct-panel ann-form" id="annForm" novalidate>
            <div class="g-panel__head"><h2 class="g-panel__title">New announcement</h2></div>
            <label class="field"><span>Title</span><input class="acct-input" name="title" maxlength="120" required value="${esc(v.title)}"></label>
            <label class="field"><span>Message</span><textarea class="acct-input ann-body" name="body" maxlength="2000" rows="6" required>${esc(v.body)}</textarea></label>
            <label class="field"><span>Link (optional)</span><input class="acct-input" name="link" maxlength="300" placeholder="https://… or #groups" value="${esc(v.link)}"></label>
            <fieldset class="ann-fs"><legend>Audience</legend>
              <label class="ann-radio"><input type="radio" name="audience" value="all" ${v.audience === "all" ? "checked" : ""}> All verified users <small>(${ann.audienceAll})</small></label>
              <label class="ann-radio"><input type="radio" name="audience" value="users" ${v.audience === "users" ? "checked" : ""}> Specific users</label>
              <input class="acct-input" name="usernames" placeholder="Usernames, e.g. Carlos, Caleb" value="${esc(v.usernames)}" ${v.audience === "users" ? "" : "hidden"}>
              <label class="ann-radio"><input type="checkbox" name="include_admins" ${v.include_admins ? "checked" : ""}> Include admin accounts</label>
            </fieldset>
            <fieldset class="ann-fs"><legend>Send through</legend>${["inbox", "email", "push"].map(box).join("")}</fieldset>
            ${ann.error ? `<p class="form-error" role="alert">${esc(ann.error)}</p>` : ""}
            <button class="btn btn--accent" type="submit" ${ann.busy ? "disabled" : ""}>Preview</button>
          </form>
          ${preview}
        </div>
        <div class="acct-col">
          <section class="g-panel acct-panel">
            <div class="g-panel__head"><h2 class="g-panel__title">Sent</h2></div>
            ${ann.list === null ? `<p class="g-muted">Loading…</p>` : rows ? `<ul class="ann-list">${rows}</ul>` : `<p class="g-muted g-small">Nothing sent yet.</p>`}
            <p class="acct-hint">Archive takes an announcement out of everyone's Inbox. It doesn't recall emails, texts or pushes.</p>
          </section>
        </div>
      </div>`;
  }

  function renderAnnouncements() {
    if (!annRoot || route()[0] !== "announcements") return;
    const a = auth();
    if (!a || !a.signedIn) { annRoot.innerHTML = `<h1 class="page-title">Announcements</h1><p class="page-lede">Log in to read announcements.</p><div class="btn-row"><a class="btn btn--accent" href="#login">Log in</a></div>`; return; }
    if (route()[1]) { annRoot.innerHTML = readerHTML(); return; }
    if (!a.user || !a.user.is_admin) { annRoot.innerHTML = `<h1 class="page-title">Announcements</h1><p class="page-lede">Announcements from Bluff arrive in your <a class="text-link" href="#notifications">Inbox</a>.</p>`; return; }
    annRoot.innerHTML = adminHTML();
  }

  if (annRoot) {
    annRoot.addEventListener("change", (e) => {
      if (e.target.name === "audience") { ann.form = formValues(); ann.preview = null; renderAnnouncements(); }
    });
    annRoot.addEventListener("input", () => { if (ann.preview) { ann.form = formValues(); ann.preview = null; ann.sendKey = null; renderAnnouncements(); } });
    annRoot.addEventListener("submit", async (e) => {
      if (e.target.id !== "annForm") return;
      e.preventDefault();
      ann.form = formValues(); ann.error = "";
      if (!ann.form.title.trim() || !ann.form.body.trim()) { ann.error = "Add a title and a message."; renderAnnouncements(); return; }
      if (!ann.form.channels.length) { ann.error = "Pick at least one channel."; renderAnnouncements(); return; }
      ann.busy = true; renderAnnouncements();
      try { ann.preview = await auth().api("/api/admin/announcements/preview", { method: "POST", body: requestBody(ann.form) }); ann.sendKey = newKey(); }
      catch (err) { ann.error = err.message; }
      ann.busy = false; renderAnnouncements();
    });
    annRoot.addEventListener("click", async (e) => {
      const el = e.target.closest("[data-ann]");
      if (!el) return;
      const what = el.dataset.ann;
      if (what === "edit") { ann.preview = null; renderAnnouncements(); return; }
      if (what === "refresh") { loadAdmin(); return; }
      if (what === "send") {
        ann.busy = true; renderAnnouncements();
        const go = async (extra) => auth().api("/api/admin/announcements", { method: "POST", body: requestBody(ann.form, extra) });
        try {
          try { await go(); }
          catch (err) {
            if (err.data && err.data.detail && err.data.detail.code === "duplicate" || /less than 30 minutes ago/.test(err.message)) {
              if (!confirm(err.message)) throw new Error("Not sent.");
              await go({ confirm_duplicate: true });
            } else throw err;
          }
          toast("Announcement sent. Results update as it goes out.");
          ann.form = null; ann.preview = null; ann.sendKey = null;
          setTimeout(loadAdmin, 2500);
        } catch (err) { ann.error = err.message; }
        ann.busy = false;
        loadAdmin();
        return;
      }
      if (what === "retry") { try { await auth().api(`/api/admin/announcements/${el.dataset.id}/retry`, { method: "POST" }); toast("Retrying failed deliveries."); } catch (err) { ann.error = err.message; } setTimeout(loadAdmin, 1500); }
      if (what === "archive") {
        if (!confirm("Archive this announcement? It leaves everyone's Inbox. Emails, texts and pushes already sent stay sent.")) return;
        try { await auth().api(`/api/admin/announcements/${el.dataset.id}/archive`, { method: "POST" }); } catch (err) { ann.error = err.message; }
        loadAdmin();
      }
    });
  }

  /* =========================================================
     #unsubscribe — the email link
     ========================================================= */
  const unsubRoot = document.getElementById("unsubscribeRoot");
  async function renderUnsubscribe() {
    if (!unsubRoot || route()[0] !== "unsubscribe") return;
    const q = new URLSearchParams((location.hash.split("?")[1] || ""));
    unsubRoot.innerHTML = `<h1 class="page-title">Unsubscribe</h1><p class="page-lede">Working…</p>`;
    try {
      await auth().api("/api/email/unsubscribe", { method: "POST", signedIn: false, body: { u: q.get("u") || "", k: q.get("k") || "" } });
      unsubRoot.innerHTML = `<h1 class="page-title">You're unsubscribed</h1><p class="page-lede">You won't get Bluff announcement emails anymore. Account and security emails still come. You can turn announcement emails back on in <a class="text-link" href="#settings">Settings</a>.</p>`;
    } catch (e) {
      unsubRoot.innerHTML = `<h1 class="page-title">Unsubscribe</h1><p class="page-lede">${esc(e.message)} You can also turn announcement emails off in <a class="text-link" href="#settings">Settings</a>.</p>`;
    }
  }

  /* =========================================================
     Settings: push notifications on this device
     =========================================================
     - The operating system's own prompt ("Bluff would like to send you notifications") appears only when
       someone taps Turn on, and only while the browser still allows asking (permission "default").
       Bluff never shows a look-alike prompt and never asks again after "Don't Allow".
     - The OS stays in charge: if notifications are switched off in the phone's or computer's settings,
       the next time Bluff opens it notices (sync below), tells the server to stop sending to this device,
       and the panel says how to switch them back on. Bluff can't override that.
     - Which notifications arrive as push is the Push column of the notification settings below.
     - Signing out turns push off for this device, so a shared phone doesn't get someone else's alerts. */
  const dl = { push: null, devices: [], busy: false, error: "", here: false, perm: "default" };
  const PUSH_KEY = "bluff_push_endpoint", PUSH_SYNC_KEY = "bluff_push_synced_at";
  const pushSupported = () => "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
  const standalone = () => (window.matchMedia && window.matchMedia("(display-mode: standalone)").matches) || navigator.standalone === true;
  const isIOS = () => /iPhone|iPad|iPod/.test(navigator.userAgent) || (/Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1);
  const isAndroid = () => /Android/.test(navigator.userAgent);
  const permission = () => (pushSupported() ? Notification.permission : "unsupported");
  const store = { get: (k) => { try { return localStorage.getItem(k); } catch (e) { return null; } },
    set: (k, v) => { try { localStorage.setItem(k, v); } catch (e) { /* private mode */ } },
    del: (k) => { try { localStorage.removeItem(k); } catch (e) { /* private mode */ } } };
  function deviceName() {
    const ua = navigator.userAgent;
    const kind = /iPhone/.test(ua) ? "iPhone" : /iPad/.test(ua) || isIOS() ? "iPad" : /Android/.test(ua) ? "Android" : /Mac/.test(ua) ? "Mac" : /Windows/.test(ua) ? "Windows" : "Browser";
    return `${kind} · ${standalone() ? "Bluff app" : "browser"}`;
  }
  const b64ToBytes = (s) => { const pad = "=".repeat((4 - (s.length % 4)) % 4); const raw = atob((s + pad).replace(/-/g, "+").replace(/_/g, "/")); return Uint8Array.from(raw, (c) => c.charCodeAt(0)); };

  // Where this device's own notification switch for Bluff lives (Bluff can't open these screens itself).
  function osSettingsHelp() {
    const ua = navigator.userAgent;
    if (isIOS()) return "iPhone Settings > Notifications > Bluff";
    if (isAndroid()) return standalone() ? "long-press the Bluff icon > App info > Notifications (or Settings > Apps > Bluff > Notifications)"
      : "Chrome's menu (⋮) > Settings > Site settings > Notifications > bluffsports.app";
    const browser = /Edg\//.test(ua) ? "Edge" : /Chrome\//.test(ua) ? "Chrome" : /Firefox\//.test(ua) ? "Firefox" : /Safari\//.test(ua) ? "Safari" : "your browser";
    const site = standalone() ? "the Bluff app's" : `${browser}'s`;
    if (/Mac/.test(ua)) return `${site} settings for bluffsports.app (the icon left of the address), and System Settings > Notifications > ${standalone() ? "Bluff" : browser}`;
    if (/Windows/.test(ua)) return `${site} settings for bluffsports.app (the icon left of the address), and Windows Settings > System > Notifications`;
    return `${site} settings for bluffsports.app (the icon left of the address)`;
  }

  async function currentSubscription() {
    if (!pushSupported()) return null;
    const reg = await navigator.serviceWorker.getRegistration();
    return reg ? reg.pushManager.getSubscription() : null;
  }

  async function sha16(text) {
    const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
    return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("").slice(0, 16);
  }

  /* Keep the server in step with what this device actually allows. Runs when Bluff opens, comes back to the
     front, or the permission changes. Never asks for permission. */
  let syncing = null;
  async function syncPush(force) {
    const a = auth();
    if (!a || !a.verified || !pushSupported()) return;
    if (syncing) return syncing;
    syncing = (async () => {
      const stored = store.get(PUSH_KEY);
      const sub = await currentSubscription().catch(() => null);
      if (Notification.permission !== "granted") {
        // Turned off in the OS or browser settings: stop the server sending here, and drop the dead subscription.
        if (stored) await a.api("/api/push/unsubscribe", { method: "POST", body: { endpoint: stored } }).catch(() => {});
        if (sub) await sub.unsubscribe().catch(() => {});
        store.del(PUSH_KEY); store.del(PUSH_SYNC_KEY);
        return;
      }
      if (!sub) {
        if (stored) { await a.api("/api/push/unsubscribe", { method: "POST", body: { endpoint: stored } }).catch(() => {}); store.del(PUSH_KEY); store.del(PUSH_SYNC_KEY); }
        return;
      }
      const last = Number(store.get(PUSH_SYNC_KEY) || 0);
      if (!force && stored === sub.endpoint && Date.now() - last < 24 * 3600 * 1000) return;
      // New or rotated subscription, or a daily re-check (the server drops devices the push service rejects).
      const json = sub.toJSON();
      try {
        await a.api("/api/push/subscriptions", { method: "POST", body: { endpoint: json.endpoint, keys: json.keys, device: deviceName() } });
        if (stored && stored !== sub.endpoint) await a.api("/api/push/unsubscribe", { method: "POST", body: { endpoint: stored } }).catch(() => {});
        store.set(PUSH_KEY, sub.endpoint); store.set(PUSH_SYNC_KEY, String(Date.now()));
      } catch (e) { /* push not set up on the server, or offline: try again next time */ }
    })();
    try { await syncing; } finally { syncing = null; }
  }

  async function loadDelivery() {
    const a = auth();
    if (!a || !a.verified) return;
    await syncPush().catch(() => {});
    try {
      const devices = await a.api("/api/push/subscriptions");
      dl.push = devices; dl.devices = devices.devices;
      const sub = await currentSubscription().catch(() => null);
      const mine = sub ? await sha16(sub.endpoint).catch(() => "") : "";
      dl.here = Boolean(sub) && devices.devices.some((d) => d.endpoint_hash === mine);
    } catch (e) { dl.error = e.message; }
    dl.perm = permission();
    renderDelivery();
  }

  function pushHTML() {
    const p = dl.push;
    const help = esc(osSettingsHelp());
    let body;
    if (!p) body = `<p class="g-muted g-small">Loading…</p>`;
    else if (!p.available) body = `<p class="acct-hint">Push notifications aren't set up on Bluff's server yet.</p>`;
    else if (!pushSupported()) {
      body = isIOS() && !standalone()
        ? `<p class="acct-hint" data-push-state="ios-browser">On iPhone and iPad, notifications work in the Bluff app on your Home Screen (iOS 16.4 or later), not in a Safari tab. <a class="text-link" href="#install">Add Bluff to your Home Screen</a>, open it from there, then turn push on here.</p>`
        : isIOS()
          ? `<p class="acct-hint" data-push-state="ios-old">Notifications need iOS 16.4 or later. Update your iPhone or iPad in Settings > General > Software Update, then open Bluff from your Home Screen again.</p>`
          : `<p class="acct-hint" data-push-state="unsupported">This browser can't receive push notifications. Try Bluff in Chrome, Edge, Firefox or Safari, or install it on your phone's Home Screen.</p>`;
    } else if (dl.perm === "denied") {
      body = `<p class="acct-hint" data-push-state="denied"><b>Notifications are blocked for Bluff on this device.</b> Bluff can't ask again or change that itself. To allow them, go to ${help}, then come back here and tap Turn on.</p>`;
    } else {
      const browserNote = !standalone() && !isIOS()
        ? `<small>You're in a browser tab: notifications come from this browser. <a class="text-link" href="#install">Install Bluff</a> to get them from the Bluff app.</small>` : "";
      const ask = dl.perm === "default" ? " Your device will ask you to allow notifications." : "";
      body = `<div class="acct-row ns-block" data-push-state="${dl.here ? "on" : "off"}"><span><b>${dl.here ? "On for this device" : "Off on this device"}</b>
            <small>${dl.here ? "You get the notifications you turned on in the Push column below, even when Bluff is closed." : `Get the notifications you choose in the Push column below, even when Bluff is closed.${ask}`}</small>${browserNote}</span>
          <button class="btn ${dl.here ? "btn--ghost" : "btn--accent"}" type="button" data-dl="${dl.here ? "push-off" : "push-on"}" ${dl.busy ? "disabled" : ""}>${dl.here ? "Turn off" : "Turn on"}</button></div>
        ${dl.here ? `<button class="g-linkbtn" type="button" data-dl="push-test">Send a test notification</button>
          <p class="acct-hint">To silence Bluff completely, you can also turn notifications off in ${help}. Bluff follows that setting.</p>` : ""}`;
    }
    const err = dl.error ? `<p class="acct-hint ann-fail" role="alert">${esc(dl.error)}</p>` : "";
    const others = dl.devices.length ? `<p class="acct-hint">Push is on for ${dl.devices.length} device${dl.devices.length === 1 ? "" : "s"}: ${dl.devices.map((d) => esc(d.device)).join(", ")}.</p>` : "";
    return `<section class="g-panel acct-panel" id="pushPanel"><div class="g-panel__head"><h2 class="g-panel__title">Push notifications</h2></div>${body}${err}${others}
      <p class="acct-hint">Turning push off never affects your Inbox.</p></section>`;
  }

  function renderDelivery() {
    const box = document.getElementById("deliveryPanels");
    if (!box) return;
    box.innerHTML = pushHTML();
  }

  async function pushOn() {
    const cfg = await auth().api("/api/push/config");
    if (!cfg.available) throw new Error("Push isn't set up on Bluff's server yet.");
    if (Notification.permission === "denied") throw new Error(`Notifications are blocked for Bluff. Allow them in ${osSettingsHelp()}.`);
    // The OS prompt, only after a tap and only while the browser may still ask.
    const result = Notification.permission === "granted" ? "granted" : await Notification.requestPermission();
    if (result !== "granted") throw new Error(result === "denied" ? "You chose not to allow notifications. You can change that later in your device's settings." : "Notifications weren't allowed.");
    const reg = await navigator.serviceWorker.register("sw.js", { scope: "./", updateViaCache: "none" });
    await navigator.serviceWorker.ready;
    let sub = await reg.pushManager.getSubscription();
    if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64ToBytes(cfg.public_key) });
    const json = sub.toJSON();
    await auth().api("/api/push/subscriptions", { method: "POST", body: { endpoint: json.endpoint, keys: json.keys, device: deviceName() } });
    store.set(PUSH_KEY, sub.endpoint); store.set(PUSH_SYNC_KEY, String(Date.now()));
  }

  async function pushOff() {
    const sub = await currentSubscription().catch(() => null);
    const endpoint = (sub && sub.endpoint) || store.get(PUSH_KEY);
    if (endpoint) await auth().api("/api/push/unsubscribe", { method: "POST", body: { endpoint } }).catch(() => {});
    if (sub) await sub.unsubscribe().catch(() => {});
    store.del(PUSH_KEY); store.del(PUSH_SYNC_KEY);
  }

  // Signing out: stop pushes to this device for the account that's leaving (called by auth.js).
  async function pushSignOut() {
    if (!pushSupported() || !store.get(PUSH_KEY)) return;
    await Promise.race([pushOff().catch(() => {}), new Promise((r) => setTimeout(r, 3000))]);
  }

  document.addEventListener("click", async (e) => {
    const el = e.target.closest("[data-dl]");
    if (!el) return;
    const what = el.dataset.dl;
    dl.busy = true; dl.error = ""; renderDelivery();
    try {
      if (what === "push-on") { await pushOn(); toast("Push notifications are on for this device."); }
      else if (what === "push-off") { await pushOff(); toast("Push is off for this device. Your Inbox is unchanged."); }
      else if (what === "push-test") { const r = await auth().api("/api/push/test", { method: "POST" }); toast(`Test sent to ${r.sent} of ${r.devices} device${r.devices === 1 ? "" : "s"}.`); }
    } catch (err) { dl.error = err.message; }
    dl.busy = false;
    await loadDelivery();
    window.dispatchEvent(new CustomEvent("bluff:account-changed"));
  });

  // Permission changed in the OS or browser settings while Bluff was open, or Bluff came back to the front.
  if (pushSupported() && navigator.permissions && navigator.permissions.query) {
    navigator.permissions.query({ name: "notifications" }).then((status) => {
      status.onchange = () => { syncPush(true).then(() => { if (document.getElementById("pushPanel")) loadDelivery(); }); };
    }).catch(() => {});
  }
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible") return;
    if (permission() !== dl.perm || document.getElementById("pushPanel")) { if (document.getElementById("pushPanel")) loadDelivery(); else syncPush(); }
  });
  window.addEventListener("bluff:auth", () => { syncPush().catch(() => {}); });

  /* =========================================================
     Routing and the admin menu link
     ========================================================= */
  function adminMenu() {
    const item = document.getElementById("menuAnnouncements");
    const a = auth();
    if (item) item.hidden = !(a && a.user && a.user.is_admin);
  }

  function onRoute() {
    const [r, id] = route();
    adminMenu();
    if (r === "register") fillRegister();
    if (r === "invite") { location.replace("#friends"); return; }        // the old Invite page lives on Friends now
    if (r === "announcements") {
      if (id) loadReader(id);
      else { renderAnnouncements(); if (auth() && auth().user && auth().user.is_admin) loadAdmin(); }
    }
    if (r === "unsubscribe") renderUnsubscribe();
  }
  window.addEventListener("hashchange", onRoute);
  window.addEventListener("bluff:auth", onRoute);
  window.addEventListener("bluff:settings-rendered", () => { renderDelivery(); if (!dl.push) loadDelivery(); });
  window.addEventListener("bluff:friends-rendered", () => { renderReferral(); if (!inv.data && auth() && auth().signedIn) loadReferral(); });
  window.addEventListener("bluff:account-changed", () => { inv.data = null; });
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", onRoute); else onRoute();
  // The account tabs scroll sideways on phones: keep the current one in view (Invite is near the end).
  let tabsQueued = false;
  function revealActiveTab() {
    tabsQueued = false;
    document.querySelectorAll(".acct-tabs").forEach((row) => {
      const tab = row.querySelector(".acct-tab.is-active");
      if (!tab) return;
      const left = tab.offsetLeft - row.offsetLeft, right = left + tab.offsetWidth;
      if (left < row.scrollLeft || right > row.scrollLeft + row.clientWidth) row.scrollLeft = Math.max(0, right - row.clientWidth + 24);
    });
  }
  const mainEl = document.getElementById("main");
  if (mainEl && window.MutationObserver) new MutationObserver(() => {
    if (!tabsQueued) { tabsQueued = true; requestAnimationFrame(revealActiveTab); }
  }).observe(mainEl, { childList: true, subtree: true });

  // A push notification tapped while Bluff is already open: the service worker asks this page to go there.
  if ("serviceWorker" in navigator) navigator.serviceWorker.addEventListener("message", (e) => {
    if (e.data && e.data.type === "bluff-open" && typeof e.data.url === "string" && e.data.url.startsWith(location.origin)) location.href = e.data.url;
  });
  window.BluffEngage = { reloadDelivery: loadDelivery, pushSignOut, syncPush };
})();
