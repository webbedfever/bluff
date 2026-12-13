/* Bluff — people, the Inbox and the header bell.
 *
 * BluffSocial is shared by the Friends tab, people's profiles, group invites
 * and the Inbox page. Every request (accept, decline, mark read) goes to the
 * server, then a "bluff:inbox" event tells every open view to refresh from
 * the server, so the bell, the Inbox and the Friends tab never disagree.
 *
 * Presence: while the page is visible, a heartbeat every 60 seconds tells
 * the server you're online (friends see "online" for 150 seconds after).
 */
(function () {
  "use strict";

  const auth = () => window.BluffAuth;
  const API = () => (auth() && auth().API_BASE) || "";
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  /* ---------- Small shared helpers ---------- */
  function initials(name) {
    const parts = String(name || "?").trim().split(/\s+/);
    return (parts[0][0] + (parts.length > 1 ? parts[parts.length - 1][0] : "")).toUpperCase();
  }

  // A person's picture (or initials), with an optional online dot.
  function avatarHTML(person, size = "md", { dot = false } = {}) {
    const p = person || {};
    const pic = p.avatar ? `<img src="${esc(API() + p.avatar)}" alt="" loading="lazy" onerror="this.remove()">` : `<b aria-hidden="true">${esc(initials(p.name || p.username))}</b>`;
    const status = dot && p.online != null ? `<i class="pav__dot${p.online ? " is-on" : ""}" title="${p.online ? "Online" : "Offline"}"></i>` : "";
    return `<span class="pav pav--${size}">${pic}${status}</span>`;
  }

  function nameHTML(person) {
    const p = person || {};
    const extra = p.name && p.username && p.name !== p.username ? `<small>@${esc(p.username)}</small>` : "";
    return `<span class="pname"><b>${esc(p.name || p.username || "Someone")}</b>${extra}</span>`;
  }

  function ago(iso) {
    const t = Date.parse(iso);
    if (Number.isNaN(t)) return "";
    const s = Math.max(0, (Date.now() - t) / 1000);
    if (s < 60) return "now";
    if (s < 3600) return `${Math.floor(s / 60)}m`;
    if (s < 86400) return `${Math.floor(s / 3600)}h`;
    if (s < 7 * 86400) return `${Math.floor(s / 86400)}d`;
    return new Date(t).toLocaleDateString([], { month: "short", day: "numeric" });
  }

  function toast(message) { if (auth() && auth().toast) auth().toast(message); }

  function changed(what) { window.dispatchEvent(new CustomEvent("bluff:inbox", { detail: { what } })); }

  /* ---------- Requests: accept or decline from anywhere ---------- */
  async function act(kind, id, yes) {
    const path = kind === "friend_request"
      ? `/api/friends/requests/${id}/${yes ? "accept" : "decline"}`
      : `/api/invites/${id}/${yes ? "accept" : "decline"}`;
    try {
      const data = await auth().api(path, { method: "POST" });
      if (kind === "group_invite" && yes && data && data.group_id) toast(`You joined ${data.name}.`);
      else toast(yes ? (kind === "friend_request" ? "Friend added." : "Invitation accepted.") : "Declined.");
      return data;
    } catch (e) {
      toast(e.message);
      return null;
    } finally {
      await inbox.load(true);
      changed(kind);
      if (auth().refresh) auth().refresh();
    }
  }

  /* ---------- Notification sound ---------- */
  // Browsers can't play the device's own notification sound from a web page, so this is a short, quiet
  // two-note chime made with Web Audio. It needs one tap or key press on the page first (autoplay rules),
  // plays once per new notification batch, never for ones already seen (also across tabs), and can be
  // turned off in Settings (saved on this device).
  const sound = {
    KEY: "bluff.notifySound", LAST: "bluff.notifySoundLast", ctx: null,
    get on() { try { return localStorage.getItem(this.KEY) !== "off"; } catch (e) { return true; } },
    set(on) { try { localStorage.setItem(this.KEY, on ? "on" : "off"); } catch (e) { /* private mode */ } },
    unlock() {
      if (this.ctx || !(window.AudioContext || window.webkitAudioContext)) return;
      try { this.ctx = new (window.AudioContext || window.webkitAudioContext)(); } catch (e) { this.ctx = null; }
    },
    chime(id, force = false) {
      if (!force) {
        if (!this.on) return;
        let last = 0;
        try { last = Number(localStorage.getItem(this.LAST) || 0); } catch (e) { /* ignore */ }
        if (id && id <= last) return;                     // another tab already played it
        try { if (id) localStorage.setItem(this.LAST, String(id)); } catch (e) { /* ignore */ }
      }
      const ctx = this.ctx;
      if (!ctx) return;                                    // no tap yet: the browser wouldn't allow sound
      if (ctx.state === "suspended") ctx.resume().catch(() => {});
      const t = ctx.currentTime + 0.02;
      [[880, 0], [1318.5, 0.11]].forEach(([freq, at]) => {
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = "sine";
        osc.__chime = true;                                  // not a draft-clock tick
        osc.frequency.value = freq;
        gain.gain.setValueAtTime(0, t + at);
        gain.gain.linearRampToValueAtTime(0.09, t + at + 0.015);
        gain.gain.exponentialRampToValueAtTime(0.0001, t + at + 0.32);
        osc.connect(gain).connect(ctx.destination);
        osc.start(t + at);
        osc.stop(t + at + 0.34);
      });
      sound.played = (sound.played || 0) + 1;
    },
  };
  ["pointerdown", "keydown"].forEach((type) => document.addEventListener(type, () => sound.unlock(), { once: true, capture: true }));

  /* ---------- Inbox data ---------- */
  const inbox = {
    items: [], unread: 0, pending: 0, loaded: false, more: false, loading: null, seenMax: 0, peeked: null,
    async load(force = false) {
      if (!auth() || !auth().verified) { this.items = []; this.unread = 0; this.pending = 0; this.loaded = false; this.seenMax = 0; this.peeked = null; renderBell(); return; }
      if (this.loading && !force) return this.loading;
      this.loading = (async () => {
        try {
          const data = await auth().api("/api/inbox?limit=40");
          const first = !this.loaded;
          this.items = data.items; this.unread = data.unread; this.pending = data.pending_actions; this.more = data.more; this.loaded = true;
          const top = data.items.reduce((m, n) => Math.max(m, n.id), 0);
          // Only what arrived after this page opened counts as new: no sound for what was already there.
          if (!first) {
            const fresh = data.items.filter((n) => n.id > this.seenMax && !n.read);
            if (fresh.length) sound.chime(Math.max(...fresh.map((n) => n.id)));
          }
          this.seenMax = Math.max(this.seenMax || 0, top);
          this.peeked = { unread: data.unread, latest: top };
        } catch (e) { /* keep what we had */ }
        this.loading = null;
        renderBell();
        renderPage();
      })();
      return this.loading;
    },
    async markRead(ids) {
      const unread = ids ? ids.filter((id) => this.items.some((n) => n.id === id && !n.read)) : null;
      if (unread && !unread.length) return;
      try { await auth().api("/api/inbox/read", { method: "POST", body: unread ? { ids: unread } : { all: true } }); } catch (e) { return; }
      this.items.forEach((n) => { if (!unread || unread.includes(n.id)) n.read = true; });
      this.unread = unread ? Math.max(0, this.unread - unread.length) : 0;
      renderBell(); renderPage();
      if (auth().refresh) auth().refresh();
    },
    async dismiss(id) {
      try { await auth().api(`/api/inbox/${id}/dismiss`, { method: "POST" }); }
      catch (e) { toast(e.message); return; }
      this.items = this.items.filter((n) => n.id !== id);
      renderBell(); renderPage();
    },
  };

  /* ---------- One notification ---------- */
  const ICONS = { friend_requests: "i-friends", group_invites: "i-groups", slip_outcomes: "i-predict", announcements: "i-bell", referrals: "i-gift" };
  // A team logo, player headshot or article picture when the notification has one; the category icon otherwise.
  function pictureHTML(n, size) {
    const iconId = ICONS[n.category] || (/^draft_|^group/.test(String(n.kind || "")) ? "i-groups" : "i-inbox");
    const icon = `<span class="pav pav--${size} pav--icon"><svg class="icon" aria-hidden="true"><use href="#${iconId}"/></svg></span>`;
    const img = String(n.image || "");
    const fallback = `onerror="this.parentNode.replaceWith(Object.assign(document.createElement('span'),{className:'pav pav--${size} pav--icon',innerHTML:'<svg class=&quot;icon&quot; aria-hidden=&quot;true&quot;><use href=&quot;#${iconId}&quot;/></svg>'}))"`;
    if (img.startsWith("team:")) {
      const abbr = img.slice(5);
      const file = (window.BluffTeamLogos || {})[abbr];
      return file ? `<span class="pav pav--${size} nt-pic nt-pic--logo" title="${esc(abbr)}"><img src="assets/logos/${esc(file)}" alt="${esc(abbr)}" ${fallback}></span>` : icon;
    }
    if (img.startsWith("player:")) {
      const id = img.slice(7);
      const url = window.BluffNBA ? window.BluffNBA.headshot(id) : `https://a.espncdn.com/i/headshots/nba/players/full/${encodeURIComponent(id)}.png`;
      return `<span class="pav pav--${size} nt-pic nt-pic--player"><img src="${esc(url)}" alt="" loading="lazy" ${fallback}></span>`;
    }
    if (/^https:\/\//.test(img)) {
      return `<span class="pav pav--${size} nt-pic nt-pic--article"><img src="${esc(img)}" alt="" loading="lazy" ${fallback}></span>`;
    }
    return icon;
  }

  /* ---------- Article previews (their own template: css/inbox-preview.css) ----------
     News alerts carry the article's own picture, often a wide graphic (two team logos on split
     colors). It's shown whole at 16:9 beside the headline instead of being cropped into a square
     avatar. This is only for the Inbox; story posters and other graphics are separate. */
  const ARTICLE_KINDS = { team_news: "Team news", player_news: "Player news" };
  const isArticle = (n) => /^https:\/\//.test(String(n.image || "")) && !n.actor && !n.action;
  function sourceOf(link) {
    try { const h = new URL(link).hostname.replace(/^www\./, ""); return /espn\./.test(h) ? "ESPN" : h; } catch (e) { return ""; }
  }
  function articleHTML(n, { compact = false } = {}) {
    const open = n.link ? `data-nt="open" data-href="${esc(n.link)}" role="link" tabindex="0"` : "";
    const kicker = [ARTICLE_KINDS[n.category] || "Article", sourceOf(n.link)].filter(Boolean).join(" · ");
    return `<li class="nt nt--article${n.read ? "" : " is-unread"}${compact ? " nt--compact" : ""}" data-nid="${n.id}">
      <div class="nt__main ibx-preview" ${open}>
        <span class="ibx-preview__media"><img src="${esc(n.image)}" alt="" loading="lazy" decoding="async"
          onerror="this.parentNode.classList.add('is-missing');this.remove()"></span>
        <span class="ibx-preview__text">
          <span class="ibx-preview__kicker">${esc(kicker)}</span>
          <b class="ibx-preview__title">${esc(n.title)}</b>
          ${n.body && !compact ? `<span class="ibx-preview__desc">${esc(n.body)}</span>` : ""}
          <time class="ibx-preview__time" datetime="${esc(n.created_at)}">${esc(ago(n.created_at))}</time>
        </span>
      </div>
      ${!compact ? `<button class="nt__dismiss" type="button" data-nt="dismiss" data-nid="${n.id}" aria-label="Remove from Inbox" title="Remove">×</button>` : ""}
    </li>`;
  }

  function itemHTML(n, { compact = false } = {}) {
    if (isArticle(n)) return articleHTML(n, { compact });
    const a = n.action;
    const pending = a && a.status === "pending";
    const statusText = a && !pending ? { accepted: "Accepted", declined: "Declined", expired: "Expired", canceled: "Canceled" }[a.status] || a.status : "";
    const who = n.actor ? avatarHTML(n.actor, compact ? "sm" : "md") : pictureHTML(n, compact ? "sm" : "md");
    const actions = pending
      ? `<span class="nt__acts">
          <button class="nt__yes" type="button" data-nt="yes" data-kind="${esc(a.kind)}" data-id="${a.id}" aria-label="Accept"><svg class="icon" aria-hidden="true"><use href="#i-check"/></svg></button>
          <button class="nt__no" type="button" data-nt="no" data-kind="${esc(a.kind)}" data-id="${a.id}" aria-label="Decline"><svg class="icon" aria-hidden="true"><use href="#i-x"/></svg></button></span>`
      : statusText ? `<span class="nt__status is-${esc(a.status)}">${esc(statusText)}</span>` : "";
    const open = n.link && !pending ? `data-nt="open" data-href="${esc(n.link)}"` : "";
    return `<li class="nt${n.read ? "" : " is-unread"}${compact ? " nt--compact" : ""}" data-nid="${n.id}">
      <div class="nt__main" ${open} ${open ? 'role="link" tabindex="0"' : ""}>
        ${who}
        <span class="nt__text">${n.kind === "announcement" ? `<em class="nt__tag">Announcement</em>` : ""}<b>${esc(n.title)}</b>${n.body ? `<span>${esc(n.body)}</span>` : ""}<time datetime="${esc(n.created_at)}">${esc(ago(n.created_at))}</time></span>
      </div>
      ${actions}
      ${!compact && !pending ? `<button class="nt__dismiss" type="button" data-nt="dismiss" data-nid="${n.id}" aria-label="Remove from Inbox" title="Remove">×</button>` : ""}
    </li>`;
  }

  /* ---------- Header bell ---------- */
  const bell = document.getElementById("inboxBell");
  const bellBtn = document.getElementById("inboxBellButton");
  const drop = document.getElementById("inboxDrop");
  let dropOpen = false;

  function renderBell() {
    if (!bell) return;
    const signedIn = Boolean(auth() && auth().verified);
    bell.hidden = !signedIn;
    const count = document.getElementById("inboxBellCount");
    const n = inbox.unread;
    if (count) { count.hidden = !n; count.textContent = n > 9 ? "9+" : String(n); }
    const label = document.getElementById("inboxBellLabel");
    if (label) label.textContent = n ? `Notifications, ${n} unread` : "Notifications";
    const badge = document.getElementById("friendsBadge");
    const friendReqs = inbox.items.filter((x) => x.action && x.action.kind === "friend_request" && x.action.status === "pending").length;
    if (badge) { badge.hidden = !friendReqs; badge.textContent = String(friendReqs); }
    if (dropOpen) renderDrop();
  }

  function renderDrop() {
    if (!drop) return;
    // Requests waiting for an answer first, then the newest.
    const items = [...inbox.items].sort((a, b) => (Boolean(b.action && b.action.status === "pending") - Boolean(a.action && a.action.status === "pending")) || b.id - a.id).slice(0, 6);
    drop.innerHTML = `
      <div class="hb__head"><b>Notifications</b>${inbox.unread ? `<button class="g-linkbtn" type="button" data-nt="read-all">Mark all read</button>` : ""}</div>
      ${!inbox.loaded ? `<p class="hb__empty">Loading…</p>` : items.length ? `<ul class="nt-list">${items.map((n) => itemHTML(n, { compact: true })).join("")}</ul>` : `<p class="hb__empty">You're all caught up.</p>`}
      <a class="hb__all" href="#notifications" data-nt="close">Open Notifications</a>`;
  }

  function openDrop(open) {
    dropOpen = open;
    if (!drop) return;
    drop.hidden = !open;
    bellBtn.setAttribute("aria-expanded", String(open));
    if (open) {
      renderDrop();
      inbox.load(true);
    }
  }

  if (bellBtn) bellBtn.addEventListener("click", (e) => { e.stopPropagation(); openDrop(!dropOpen); });
  document.addEventListener("click", (e) => {
    if (dropOpen && !e.target.closest("#inboxBell")) openDrop(false);
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && dropOpen) { openDrop(false); bellBtn.focus(); } });

  // Actions inside the bell and the Inbox page.
  document.addEventListener("click", async (e) => {
    const el = e.target.closest("[data-nt]");
    if (!el) return;
    const what = el.dataset.nt;
    if (what === "yes" || what === "no") {
      e.preventDefault();
      el.closest(".nt__acts").querySelectorAll("button").forEach((b) => { b.disabled = true; });
      await act(el.dataset.kind, Number(el.dataset.id), what === "yes");
    } else if (what === "open") {
      const li = el.closest("[data-nid]");
      if (li) inbox.markRead([Number(li.dataset.nid)]);
      openDrop(false);
      const href = el.dataset.href;
      if (/^https?:\/\//.test(href)) window.open(href, "_blank", "noopener");
      else location.hash = href;
    } else if (what === "read-all") {
      inbox.markRead(null);
    } else if (what === "dismiss") {
      inbox.dismiss(Number(el.dataset.nid));
    } else if (what === "close") {
      openDrop(false);
    } else if (what === "more") {
      inbox.load(true);
    }
  });
  document.addEventListener("keydown", (e) => {
    if ((e.key === "Enter" || e.key === " ") && e.target.matches && e.target.matches("[data-nt=open]")) { e.preventDefault(); e.target.click(); }
  });

  /* ---------- Inbox page (#notifications) ---------- */
  const pageRoot = document.getElementById("inboxRoot");
  const pageState = { filter: "all" };

  function renderPage() {
    if (!pageRoot || location.hash.slice(1) !== "notifications") return;
    const a = auth();
    if (!a || !a.signedIn) {
      pageRoot.innerHTML = `<h1 class="page-title">Inbox</h1><p class="page-lede">Log in to see your notifications.</p><div class="btn-row"><a class="btn btn--accent" href="#login">Log in</a></div>`;
      return;
    }
    const tabs = a.accountTabsHTML ? a.accountTabsHTML("notifications") : "";
    if (!a.verified) {
      pageRoot.innerHTML = `<h1 class="page-title">Inbox</h1>${tabs}<p class="g-muted">Verify your email to get notifications.</p>`;
      return;
    }
    const filters = [["all", "All"], ["requests", "Requests"], ["unread", "Unread"]];
    let items = inbox.items;
    if (pageState.filter === "requests") items = items.filter((n) => n.action);
    if (pageState.filter === "unread") items = items.filter((n) => !n.read);
    pageRoot.innerHTML = `
      <h1 class="page-title">Inbox</h1>
      <p class="page-lede">Friend requests, group invitations, finished slips and the alerts you turned on. Choose what you get in <a class="text-link" href="#settings">Settings</a>.</p>
      ${tabs}
      <section class="g-panel inbox-panel">
        <div class="inbox-tools">
          <div class="segmented segmented--sm" role="tablist" aria-label="Show">${filters.map(([k, l]) => `<button class="segmented__btn" role="tab" type="button" aria-selected="${pageState.filter === k}" data-inbox-filter="${k}">${l}${k === "requests" && inbox.pending ? ` · ${inbox.pending}` : ""}</button>`).join("")}</div>
          ${inbox.unread ? `<button class="g-linkbtn" type="button" data-nt="read-all">Mark all read</button>` : ""}
        </div>
        ${!inbox.loaded ? `<p class="g-muted">Loading…</p>` : items.length ? `<ul class="nt-list nt-list--page">${items.map((n) => itemHTML(n)).join("")}</ul>` : `<p class="inbox-empty">${pageState.filter === "requests" ? "No requests right now." : pageState.filter === "unread" ? "Nothing unread." : "Nothing here yet."}</p>`}
      </section>`;
  }
  if (pageRoot) pageRoot.addEventListener("click", (e) => {
    const f = e.target.closest("[data-inbox-filter]");
    if (f) { pageState.filter = f.dataset.inboxFilter; renderPage(); }
  });

  /* ---------- Presence heartbeat and polling ---------- */
  let beat = null;
  let poll = null;
  let nudgeTimer = null;
  // New notifications show up without a refresh: a tiny request (two numbers) every 15 seconds while
  // Bluff is on screen, every minute in a background tab; the full Inbox loads only when something changed.
  const PEEK_VISIBLE_MS = 15000;
  const PEEK_HIDDEN_MS = 60000;
  let peeking = false;
  function schedulePeek(ms) {
    clearTimeout(poll);
    poll = setTimeout(peek, ms);
  }
  async function peek() {
    clearTimeout(poll);
    if (!auth() || !auth().verified) return;
    if (peeking) { schedulePeek(2000); return; }
    peeking = true;
    try {
      const p = await auth().api("/api/inbox/peek");
      const known = inbox.peeked;
      if (!inbox.loaded || !known || p.latest_id !== known.latest || p.unread !== inbox.unread) {
        const unreadChanged = !known || p.unread !== inbox.unread;
        await inbox.load(true);
        changed("poll");
        if (unreadChanged && auth().refresh) auth().refresh();   // the avatar's unread dot and the Inbox tab count
      }
    } catch (e) { /* offline or signed out: try again later */ }
    peeking = false;
    if (auth() && auth().verified) schedulePeek(document.hidden ? PEEK_HIDDEN_MS : PEEK_VISIBLE_MS);
  }
  // Signed-in accounts (verified or not) say "still here" once a minute while the page is visible:
  // Friends' online dot, and the admin Analytics activity numbers (only what's due is written).
  async function heartbeat() {
    if (document.hidden || !auth() || !auth().token) return;
    try { await auth().api("/api/presence", { method: "POST" }); } catch (e) { /* offline */ }
  }
  function start() {
    clearInterval(beat); clearTimeout(poll);
    if (!auth() || !auth().verified) {
      inbox.load();
      if (auth() && auth().token) { heartbeat(); beat = setInterval(heartbeat, 60000); }
      return;
    }
    heartbeat();
    inbox.load(true);
    beat = setInterval(heartbeat, 60000);
    schedulePeek(PEEK_VISIBLE_MS);
  }
  document.addEventListener("visibilitychange", () => { if (!document.hidden) { heartbeat(); peek(); } });
  window.addEventListener("bluff:nudge", () => { clearTimeout(nudgeTimer); nudgeTimer = setTimeout(peek, 800); });

  let lastUser = null;
  window.addEventListener("bluff:auth", (e) => {
    const id = e.detail && e.detail.user ? e.detail.user.id + String(e.detail.user.verified) : null;
    if (id !== lastUser) { lastUser = id; start(); }
    renderBell();
  });
  window.addEventListener("hashchange", () => {
    if (location.hash.slice(1) === "notifications") { renderPage(); inbox.load(true); }
  });

  window.BluffSocial = { avatarHTML, nameHTML, esc, ago, inbox, act, changed, toast, itemHTML, initials, sound, peek };
  renderBell();
  if (location.hash.slice(1) === "notifications") renderPage();
})();
