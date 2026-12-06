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

  /* ---------- Inbox data ---------- */
  const inbox = {
    items: [], unread: 0, pending: 0, loaded: false, more: false, loading: null,
    async load(force = false) {
      if (!auth() || !auth().verified) { this.items = []; this.unread = 0; this.pending = 0; this.loaded = false; renderBell(); return; }
      if (this.loading && !force) return this.loading;
      this.loading = (async () => {
        try {
          const data = await auth().api("/api/inbox?limit=40");
          this.items = data.items; this.unread = data.unread; this.pending = data.pending_actions; this.more = data.more; this.loaded = true;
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
  const ICONS = { friend_requests: "i-friends", group_invites: "i-groups", slip_outcomes: "i-predict" };
  function itemHTML(n, { compact = false } = {}) {
    const a = n.action;
    const pending = a && a.status === "pending";
    const statusText = a && !pending ? { accepted: "Accepted", declined: "Declined", expired: "Expired", canceled: "Canceled" }[a.status] || a.status : "";
    const who = n.actor ? avatarHTML(n.actor, compact ? "sm" : "md") : `<span class="pav pav--${compact ? "sm" : "md"} pav--icon"><svg class="icon" aria-hidden="true"><use href="#${ICONS[n.category] || "i-inbox"}"/></svg></span>`;
    const actions = pending
      ? `<span class="nt__acts">
          <button class="nt__yes" type="button" data-nt="yes" data-kind="${esc(a.kind)}" data-id="${a.id}" aria-label="Accept"><svg class="icon" aria-hidden="true"><use href="#i-check"/></svg></button>
          <button class="nt__no" type="button" data-nt="no" data-kind="${esc(a.kind)}" data-id="${a.id}" aria-label="Decline"><svg class="icon" aria-hidden="true"><use href="#i-x"/></svg></button></span>`
      : statusText ? `<span class="nt__status is-${esc(a.status)}">${esc(statusText)}</span>` : "";
    const open = n.link && !pending ? `data-nt="open" data-href="${esc(n.link)}"` : "";
    return `<li class="nt${n.read ? "" : " is-unread"}${compact ? " nt--compact" : ""}" data-nid="${n.id}">
      <div class="nt__main" ${open} ${open ? 'role="link" tabindex="0"' : ""}>
        ${who}
        <span class="nt__text"><b>${esc(n.title)}</b>${n.body ? `<span>${esc(n.body)}</span>` : ""}<time datetime="${esc(n.created_at)}">${esc(ago(n.created_at))}</time></span>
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
  async function heartbeat() {
    if (document.hidden || !auth() || !auth().verified) return;
    try { await auth().api("/api/presence", { method: "POST" }); } catch (e) { /* offline */ }
  }
  function start() {
    clearInterval(beat); clearInterval(poll);
    if (!auth() || !auth().verified) { inbox.load(); return; }
    heartbeat();
    inbox.load(true);
    beat = setInterval(heartbeat, 60000);
    // The Inbox count: every 45 seconds while the page is visible.
    poll = setInterval(() => { if (!document.hidden) inbox.load(true).then(() => changed("poll")); }, 45000);
  }
  document.addEventListener("visibilitychange", () => { if (!document.hidden) { heartbeat(); inbox.load(true); } });

  let lastUser = null;
  window.addEventListener("bluff:auth", (e) => {
    const id = e.detail && e.detail.user ? e.detail.user.id + String(e.detail.user.verified) : null;
    if (id !== lastUser) { lastUser = id; start(); }
    renderBell();
  });
  window.addEventListener("hashchange", () => {
    if (location.hash.slice(1) === "notifications") { renderPage(); inbox.load(true); }
  });

  window.BluffSocial = { avatarHTML, nameHTML, esc, ago, inbox, act, changed, toast, itemHTML, initials };
  renderBell();
  if (location.hash.slice(1) === "notifications") renderPage();
})();
