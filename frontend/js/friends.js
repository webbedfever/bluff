/* Bluff — Friends tab (#friends), people's profiles (#users/<id>) and the
 * "Invite Friends" card on group pages. No messaging: just who you know,
 * whether they're online, and inviting them to groups. */
(function () {
  "use strict";

  const auth = () => window.BluffAuth;
  const S = () => window.BluffSocial;
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  /* =========================================================
     Friends tab
     ========================================================= */
  const root = document.getElementById("friendsRoot");
  const st = { data: null, block: null, error: "", query: "", results: null, searching: false, busy: {}, nick: null, nickError: "" };
  let searchTimer = null;

  async function load() {
    if (!auth() || !auth().verified) { render(); return; }
    const [friends, prefs] = await Promise.allSettled([auth().api("/api/friends"), auth().api("/api/settings/notifications")]);
    if (friends.status === "fulfilled") { st.data = friends.value; st.error = ""; } else st.error = friends.reason.message;
    if (prefs.status === "fulfilled") st.block = { on: prefs.value.block_requests, pending: prefs.value.pending_requests || 0 };
    render();
  }

  // Block All Requests (the same setting as before, saved through /api/settings/notifications).
  function blockHTML() {
    const b = st.block;
    if (!b) return "";
    return `<section class="g-panel fr-panel fr-block">
        <div class="acct-row ns-block"><span><b>Block all requests</b><small>No one can send you new friend requests or group invitations.${b.pending ? ` ${b.pending} already waiting stay in your Inbox and can still be answered.` : ""}</small></span>
          <label class="sw" title="Block all requests"><input type="checkbox" role="switch" data-fr-block ${b.on ? "checked" : ""} aria-label="Block all requests"><span aria-hidden="true"></span></label></div>
      </section>`;
  }

  async function search(q) {
    st.query = q;
    if (q.trim().length < 2) { st.results = null; render(); return; }
    st.searching = true;
    try { st.results = (await auth().api(`/api/users/search?q=${encodeURIComponent(q.trim())}`)).users; }
    catch (e) { st.results = []; }
    st.searching = false;
    render();
  }

  function relButton(p) {
    const rel = (p.relationship || {}).state;
    if (rel === "friends") return `<span class="fr-tag">Friends</span>`;
    if (rel === "sent") return `<span class="fr-tag">Request sent</span>`;
    if (rel === "received") return `<button class="btn btn--accent btn--sm" type="button" data-fr="accept" data-id="${p.relationship.request_id}">Accept</button>`;
    return `<button class="btn btn--accent btn--sm" type="button" data-fr="add" data-user="${esc(p.id)}" ${st.busy[p.id] ? "disabled" : ""}><svg class="icon" aria-hidden="true"><use href="#i-plus"/></svg>Add Friend</button>`;
  }

  function personRow(p, actions, { dot = true } = {}) {
    return `<li class="fr-row">
      <a class="fr-who" href="#users/${encodeURIComponent(p.id)}">${S().avatarHTML(p, "md", { dot })}${S().nameHTML(p)}
        ${dot && p.online != null ? `<span class="fr-status${p.online ? " is-on" : ""}">${p.online ? "Online" : "Offline"}</span>` : ""}</a>
      <span class="fr-acts">${actions}</span></li>`;
  }

  function render() {
    if (!root || location.hash.slice(1) !== "friends") return;
    const a = auth();
    if (!a || !a.signedIn) {
      root.innerHTML = `<h1 class="page-title">Friends</h1><p class="page-lede">Log in to add friends and invite them to your groups.</p><div class="btn-row"><a class="btn btn--accent" href="#login">Log in</a><a class="btn btn--ghost" href="#register">Create an account</a></div>`;
      return;
    }
    if (!a.verified) { root.innerHTML = `<h1 class="page-title">Friends</h1><p class="g-muted">Verify your email to add friends.</p>`; return; }
    const d = st.data;
    const results = st.results == null ? "" : st.searching ? `<p class="g-muted g-small">Searching…</p>`
      : st.results.length ? `<ul class="fr-list">${st.results.map((p) => personRow(p, relButton(p), { dot: false })).join("")}</ul>`
      : `<p class="g-muted g-small">No one matches “${esc(st.query)}”. Usernames and user IDs both work.</p>`;
    const incoming = d && d.incoming.length ? `
      <section class="g-panel fr-panel"><div class="g-panel__head"><h2 class="g-panel__title">Requests <span class="fr-count">${d.incoming.length}</span></h2></div>
        <ul class="fr-list">${d.incoming.map((r) => personRow({ ...r.user, online: null }, `
          <button class="nt__yes" type="button" data-fr="accept" data-id="${r.id}" aria-label="Accept ${esc(r.user.name)}"><svg class="icon" aria-hidden="true"><use href="#i-check"/></svg></button>
          <button class="nt__no" type="button" data-fr="decline" data-id="${r.id}" aria-label="Decline ${esc(r.user.name)}"><svg class="icon" aria-hidden="true"><use href="#i-x"/></svg></button>`, { dot: false })).join("")}</ul></section>` : "";
    const outgoing = d && d.outgoing.length ? `
      <h3 class="fr-sub">Sent</h3><ul class="fr-list">${d.outgoing.map((r) => personRow({ ...r.user, online: null }, `<button class="g-linkbtn" type="button" data-fr="cancel" data-id="${r.id}">Cancel</button>`, { dot: false })).join("")}</ul>` : "";
    const online = d ? d.friends.filter((f) => f.online).length : 0;
    const list = !d ? `<p class="g-muted">${esc(st.error || "Loading…")}</p>` : d.friends.length
      ? `<ul class="fr-list">${d.friends.map((f) => personRow(f, `
          ${st.nick === f.id ? `<form class="fr-nick" data-fr-form="nick" data-user="${esc(f.id)}"><input class="acct-input" name="nickname" maxlength="24" value="${esc(f.nickname || "")}" placeholder="Nickname only you see" aria-label="Nickname for ${esc(f.username)}"><button class="btn btn--accent btn--sm" type="submit">Save</button><button class="g-linkbtn" type="button" data-fr="nick-cancel">Cancel</button>${st.nickError ? `<span class="form-error">${esc(st.nickError)}</span>` : ""}</form>`
            : `<button class="g-linkbtn" type="button" data-fr="nick" data-user="${esc(f.id)}">${f.nickname ? "Edit nickname" : "Nickname"}</button>
               <button class="g-linkbtn fr-remove" type="button" data-fr="remove" data-user="${esc(f.id)}" data-name="${esc(f.name)}">Remove</button>`}`)).join("")}</ul>`
      : `<p class="fr-empty">No friends yet. Search for someone's username above, or open their profile from a group and press Add Friend.</p>`;
    root.innerHTML = `
      <h1 class="page-title">Friends</h1>
      <p class="page-lede">See who's online and invite friends to your groups without sharing codes.</p>
      <div class="fr-grid">
        <div class="nba-col">
          <section class="g-panel fr-panel">
            <div class="g-panel__head"><h2 class="g-panel__title">Your friends</h2>${d ? `<span class="g-muted g-small">${online} online · ${d.friends.length} total</span>` : ""}</div>
            ${list}
            ${outgoing}
          </section>
          ${blockHTML()}
        </div>
        <div class="nba-col">
          ${incoming}
          <section class="g-panel fr-panel">
            <div class="g-panel__head"><h2 class="g-panel__title">Add a friend</h2></div>
            <label class="visually-hidden" for="friendSearch">Username or user ID</label>
            <input class="acct-input fr-search" id="friendSearch" type="search" placeholder="Username or user ID" value="${esc(st.query)}" autocomplete="off" spellcheck="false">
            ${results}
            <p class="acct-hint">They'll get a request and choose whether to accept. Your user ID is on your <a class="text-link" href="#account">profile</a>.</p>
          </section>
          <div id="friendsReferral"></div>
        </div>
      </div>`;
    window.dispatchEvent(new CustomEvent("bluff:friends-rendered"));      // the referral card fills in (engage.js)
    const input = root.querySelector("#friendSearch");
    if (input && document.activeElement && document.activeElement.id === "friendSearch") { /* keep focus */ }
    if (input && st.keepFocus) { input.focus(); input.setSelectionRange(input.value.length, input.value.length); st.keepFocus = false; }
  }

  async function sendRequest(userId) {
    st.busy[userId] = true; render();
    try {
      const data = await auth().api("/api/friends/requests", { method: "POST", body: { user_id: userId } });
      const who = (st.results || []).find((p) => p.id === userId);
      S().toast(`${data.status === "friends" ? "You're now friends" : "Friend request sent"}${who ? ` with ${who.username}` : ""}.`.replace("sent with", "sent to"));
      st.data = data;
      // Done: clear the search box, ready for the next person. (On an error it stays as typed.)
      clearTimeout(searchTimer);
      st.query = ""; st.results = null; st.keepFocus = true;
    } catch (e) { S().toast(e.message); }
    delete st.busy[userId];
    render();
    S().changed("friends");
  }

  if (root) {
    root.addEventListener("change", async (e) => {
      if (!e.target.matches("[data-fr-block]")) return;
      const on = e.target.checked;
      try {
        const prefs = await auth().api("/api/settings/notifications", { method: "PUT", body: { block_requests: on } });
        st.block = { on: prefs.block_requests, pending: prefs.pending_requests || 0 };
        if (auth().toast) auth().toast(on ? "Requests blocked." : "Requests allowed.");
      } catch (err) { if (auth().toast) auth().toast(err.message); }
      render();
    });
    root.addEventListener("input", (e) => {
      if (e.target.id === "friendSearch") {
        clearTimeout(searchTimer);
        const q = e.target.value;
        st.keepFocus = true;
        searchTimer = setTimeout(() => search(q), 250);
      }
    });
    root.addEventListener("submit", async (e) => {
      const form = e.target.closest("[data-fr-form=nick]");
      if (!form) return;
      e.preventDefault();
      const nickname = String(new FormData(form).get("nickname") || "").trim();
      try {
        await auth().api(`/api/users/${encodeURIComponent(form.dataset.user)}/nickname`, { method: nickname ? "PUT" : "DELETE", body: nickname ? { nickname } : undefined });
        st.nick = null; st.nickError = "";
        await load();
      } catch (err) { st.nickError = err.message; render(); }
    });
    root.addEventListener("click", async (e) => {
      const el = e.target.closest("[data-fr]");
      if (!el) return;
      const what = el.dataset.fr;
      if (what === "add") sendRequest(el.dataset.user);
      else if (what === "accept" || what === "decline") { await S().act("friend_request", Number(el.dataset.id), what === "accept"); }
      else if (what === "cancel") { try { st.data = await auth().api(`/api/friends/requests/${el.dataset.id}`, { method: "DELETE" }); } catch (err) { S().toast(err.message); } render(); S().changed("friends"); }
      else if (what === "remove") {
        if (!confirm(`Remove ${el.dataset.name} from your friends?`)) return;
        try { st.data = await auth().api(`/api/friends/${encodeURIComponent(el.dataset.user)}`, { method: "DELETE" }); } catch (err) { S().toast(err.message); }
        render();
      }
      else if (what === "nick") { st.nick = el.dataset.user; st.nickError = ""; render(); const i = root.querySelector(".fr-nick input"); if (i) i.focus(); }
      else if (what === "nick-cancel") { st.nick = null; render(); }
    });
  }

  /* =========================================================
     Someone's profile (#users/<id>)
     ========================================================= */
  const userRoot = document.getElementById("userRoot");
  const ut = { id: null, data: null, error: "", editing: false, nickError: "" };

  async function loadUser() {
    if (!ut.id || !auth() || !auth().verified) { renderUser(); return; }
    try { ut.data = await auth().api(`/api/users/${encodeURIComponent(ut.id)}`); ut.error = ""; }
    catch (e) { ut.error = e.message; ut.data = null; }
    renderUser();
  }

  function renderUser() {
    if (!userRoot || !ut.id) return;
    const a = auth();
    if (!a || !a.signedIn) { userRoot.innerHTML = `<p class="g-muted">Log in to see profiles.</p>`; return; }
    if (ut.error) { userRoot.innerHTML = `<a class="g-back" href="#friends">‹ Friends</a><p class="g-muted">${esc(ut.error)}</p>`; return; }
    const p = ut.data;
    if (!p) { userRoot.innerHTML = `<p class="g-muted">Loading…</p>`; return; }
    const rel = p.relationship.state;
    let action = "";
    if (rel === "self") action = `<a class="btn btn--ghost" href="#account">Edit your profile</a>`;
    else if (rel === "friends") action = `<span class="fr-tag">Friends</span><button class="g-linkbtn fr-remove" type="button" data-ur="remove">Remove friend</button>`;
    else if (rel === "sent") action = `<span class="fr-tag">Request sent</span>`;
    else if (rel === "received") action = `<button class="btn btn--accent" type="button" data-ur="accept" data-id="${p.relationship.request_id}">Accept request</button><button class="btn btn--ghost" type="button" data-ur="decline" data-id="${p.relationship.request_id}">Decline</button>`;
    else action = `<button class="btn btn--accent" type="button" data-ur="add"><svg class="icon" aria-hidden="true"><use href="#i-plus"/></svg>Add Friend</button>`;
    const canNick = rel === "friends" || (p.groups_in_common || 0) > 0;
    userRoot.innerHTML = `
      <a class="g-back" href="#friends">‹ Friends</a>
      <section class="up-card g-panel">
        ${S().avatarHTML({ ...p, online: rel === "friends" ? p.online : null }, "xl", { dot: true })}
        <div class="up-info">
          <h1 class="page-title up-name">${esc(p.name)}</h1>
          <p class="up-handle">@${esc(p.username)}${p.nickname ? ` · <span title="Only you see this nickname">your nickname</span>` : ""}${p.display_name && p.display_name !== p.name ? ` · shows as ${esc(p.display_name)}` : ""}</p>
          <p class="g-muted g-small">Member since ${esc(new Date(p.member_since).toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" }))}${p.groups_in_common ? ` · ${p.groups_in_common} group${p.groups_in_common === 1 ? "" : "s"} together` : ""}${rel === "friends" ? ` · ${p.online ? "Online" : "Offline"}` : ""}</p>
          <div class="btn-row up-acts">${action}</div>
          ${canNick && rel !== "self" ? (ut.editing ? `<form class="fr-nick" data-ur-form="nick"><input class="acct-input" name="nickname" maxlength="24" value="${esc(p.nickname || "")}" placeholder="Nickname only you see" aria-label="Nickname"><button class="btn btn--accent btn--sm" type="submit">Save</button><button class="g-linkbtn" type="button" data-ur="nick-cancel">Cancel</button>${ut.nickError ? `<span class="form-error">${esc(ut.nickError)}</span>` : ""}</form>`
            : `<button class="g-linkbtn" type="button" data-ur="nick">${p.nickname ? "Edit your nickname for them" : "Give them a nickname only you see"}</button>`) : ""}
        </div>
      </section>`;
  }

  if (userRoot) {
    userRoot.addEventListener("click", async (e) => {
      const el = e.target.closest("[data-ur]");
      if (!el) return;
      const what = el.dataset.ur;
      if (what === "add") {
        try { const d = await auth().api("/api/friends/requests", { method: "POST", body: { user_id: ut.id } }); S().toast(d.status === "friends" ? "You're now friends." : "Friend request sent."); }
        catch (err) { S().toast(err.message); }
        loadUser(); S().changed("friends");
      } else if (what === "accept" || what === "decline") { await S().act("friend_request", Number(el.dataset.id), what === "accept"); loadUser(); }
      else if (what === "remove") {
        if (!confirm(`Remove ${ut.data.name} from your friends?`)) return;
        try { await auth().api(`/api/friends/${encodeURIComponent(ut.id)}`, { method: "DELETE" }); } catch (err) { S().toast(err.message); }
        loadUser();
      } else if (what === "nick") { ut.editing = true; renderUser(); const i = userRoot.querySelector(".fr-nick input"); if (i) i.focus(); }
      else if (what === "nick-cancel") { ut.editing = false; renderUser(); }
    });
    userRoot.addEventListener("submit", async (e) => {
      if (!e.target.closest("[data-ur-form=nick]")) return;
      e.preventDefault();
      const nickname = String(new FormData(e.target).get("nickname") || "").trim();
      try {
        await auth().api(`/api/users/${encodeURIComponent(ut.id)}/nickname`, { method: nickname ? "PUT" : "DELETE", body: nickname ? { nickname } : undefined });
        ut.editing = false; ut.nickError = "";
        loadUser();
      } catch (err) { ut.nickError = err.message; renderUser(); }
    });
  }

  /* =========================================================
     Invite Friends card (group pages)
     ========================================================= */
  let modal = null;
  const mt = { groupId: null, data: null, busy: {}, error: "" };

  function renderModal() {
    if (!modal) return;
    const d = mt.data;
    const rows = !d ? `<p class="g-muted">Loading…</p>` : d.friends.length ? `<ul class="fr-list">${d.friends.map((f) => {
      const state = f.invite;
      const btn = state === "member" ? `<span class="fr-tag">In group</span>`
        : state === "invited" ? `<span class="fr-tag is-pending">Invited · pending</span>`
        : state === "blocked" ? `<span class="fr-tag" title="They aren't accepting invitations">Not accepting</span>`
        : d.full ? `<span class="fr-tag">Group full</span>`
        : `<button class="iv-add" type="button" data-iv="invite" data-user="${esc(f.id)}" aria-label="Invite ${esc(f.name)}" ${mt.busy[f.id] ? "disabled" : ""}><svg class="icon" aria-hidden="true"><use href="#i-plus"/></svg></button>`;
      return `<li class="fr-row"><span class="fr-who">${S().avatarHTML(f, "md", { dot: true })}${S().nameHTML(f)}<span class="fr-status${f.online ? " is-on" : ""}">${f.online ? "Online" : "Offline"}</span></span><span class="fr-acts">${btn}</span></li>`;
    }).join("")}</ul>` : `<p class="fr-empty">No friends to invite yet. <a class="text-link" href="#friends">Add friends</a> first.</p>`;
    modal.innerHTML = `<div class="iv-card" role="dialog" aria-modal="true" aria-labelledby="ivTitle">
      <div class="iv-head"><h2 id="ivTitle">Invite friends${d ? ` to ${esc(d.group.name)}` : ""}</h2><button class="iv-close" type="button" data-iv="close" aria-label="Close">×</button></div>
      ${d ? `<p class="g-muted g-small">${d.group.members} of ${d.group.max_members} members. They join only if they accept.</p>` : ""}
      ${mt.error ? `<p class="form-error">${esc(mt.error)}</p>` : ""}
      ${rows}
    </div>`;
  }

  async function openInvites(groupId) {
    if (!modal) {
      modal = document.createElement("div");
      modal.className = "iv-backdrop";
      document.body.appendChild(modal);
      modal.addEventListener("click", async (e) => {
        if (e.target === modal) { closeInvites(); return; }
        const el = e.target.closest("[data-iv]");
        if (!el) return;
        if (el.dataset.iv === "close") closeInvites();
        if (el.dataset.iv === "invite") {
          const user = el.dataset.user;
          mt.busy[user] = true; renderModal();
          try {
            mt.data = await auth().api(`/api/groups/${encodeURIComponent(mt.groupId)}/invites`, { method: "POST", body: { user_id: user } });
            mt.error = ""; S().toast("Invitation sent.");
          } catch (err) { mt.error = err.message; }
          delete mt.busy[user]; renderModal();
        }
      });
      document.addEventListener("keydown", (e) => { if (e.key === "Escape" && modal && !modal.hidden) closeInvites(); });
    }
    mt.groupId = groupId; mt.data = null; mt.error = "";
    modal.hidden = false;
    renderModal();
    const close = modal.querySelector(".iv-close");
    if (close) close.focus();
    try { mt.data = await auth().api(`/api/groups/${encodeURIComponent(groupId)}/invitable`); }
    catch (e) { mt.error = e.message; }
    renderModal();
  }

  function closeInvites() { if (modal) modal.hidden = true; }

  document.addEventListener("click", (e) => {
    const el = e.target.closest("[data-invite-group]");
    if (el) { e.preventDefault(); openInvites(el.dataset.inviteGroup); }
  });

  /* ---------- Routing ---------- */
  function onRoute() {
    const [section, detail] = (location.hash || "").slice(1).split("/");
    if (section === "friends" && !detail) { render(); load(); }
    if (section === "users" && detail) {
      const id = decodeURIComponent(detail);
      if (id !== ut.id) { ut.id = id; ut.data = null; ut.error = ""; ut.editing = false; }
      renderUser(); loadUser();
    } else ut.id = null;
  }
  window.addEventListener("hashchange", onRoute);
  window.addEventListener("bluff:auth", onRoute);
  window.addEventListener("bluff:inbox", () => { if (location.hash.slice(1) === "friends") load(); if (ut.id) loadUser(); });
  setInterval(() => { if (!document.hidden && location.hash.slice(1) === "friends") load(); }, 60000);
  onRoute();

  window.BluffFriends = { openInvites };
})();
