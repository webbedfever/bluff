/* =========================================================
   Bluff — accounts
   Login, sign-up, email verification, account page, credits
   and the signed-in state of the top bar.
   The server decides everything; this file only displays it.
   Other scripts can use window.BluffAuth.api(...) for signed-in requests
   and listen for the "bluff:auth" event.
   ========================================================= */
(function () {
  "use strict";

  const API_BASE =
    window.location.hostname === "localhost" ||
    window.location.hostname === "127.0.0.1"
      ? "http://127.0.0.1:8000"
      : "https://bluff-api.onrender.com";

  const TOKEN_KEY = "bluff_session";
  const KIND_LABELS = {
    initial: "Welcome credits",
    daily_reward: "Daily login reward",
    admin_adjustment: "Credit adjustment",
    wager: "Wager placed",
    winnings: "Winnings",
    refund: "Refund",
    loss: "Loss"
  };

  let token = readToken();
  let me = null;
  let serverOffset = 0;
  let lastRefresh = 0;
  let history = { items: [], more: false, loading: false, loaded: false };
  let notifications = { items: [], loaded: false };
  let bets = { items: [], loaded: false, loading: false };
  const MARKET_LABELS = { player_points: "Points", player_rebounds: "Rebounds", player_assists: "Assists", player_steals: "Steals", player_blocks: "Blocks" };
  const BET_STATUS = { pending: "Pending", won: "Won", lost: "Lost", push: "Push · refunded", void: "No action · refunded" };
  let usernameEdit = { open: false, confirm: null, error: "" };
  let pwEdit = { open: false, error: "", busy: false };

  // Same rules the server enforces (security.PASSWORD_RULES); the server has the final say.
  const PW_RULES = [
    ["length", "8+ characters", "at least 8 characters", (p) => p.length >= 8],
    ["upper", "Uppercase letter", "an uppercase letter", (p) => /\p{Lu}/u.test(p)],
    ["lower", "Lowercase letter", "a lowercase letter", (p) => /\p{Ll}/u.test(p)],
    ["number", "Number", "a number", (p) => /\p{Nd}/u.test(p)],
    ["symbol", "Symbol (! ? # $ @ …)", "a symbol (like ! ? # $ or @)", (p) => /[^\p{L}\p{N}\s]/u.test(p)]
  ];
  function passwordProblem(p) {
    const missing = PW_RULES.filter((r) => !r[3](p || "")).map((r) => r[2]);
    if (!missing.length) return "";
    return `Your password needs ${missing.length === 1 ? missing[0] : `${missing.slice(0, -1).join(", ")} and ${missing[missing.length - 1]}`}.`;
  }
  function pwRulesHTML(value = "", id = "") {
    return `<ul class="pw-rules"${id ? ` id="${id}"` : ""} aria-label="Password requirements">${PW_RULES.map(([key, label, , ok]) =>
      `<li data-rule="${key}" class="${value && ok(value) ? "is-ok" : ""}"><i aria-hidden="true"></i>${label}<span class="visually-hidden">${value && ok(value) ? " (done)" : " (missing)"}</span></li>`).join("")}</ul>`;
  }
  function updatePwRules(list, value) {
    if (!list) return;
    PW_RULES.forEach(([key, , , ok]) => {
      const li = list.querySelector(`[data-rule="${key}"]`);
      if (!li) return;
      const done = Boolean(value) && ok(value);
      li.classList.toggle("is-ok", done);
      const sr = li.querySelector(".visually-hidden");
      if (sr) sr.textContent = done ? " (done)" : " (missing)";
    });
  }
  let admin = { user: null, error: "", busy: false };
  const promo = { value: "", message: "", ok: false, busy: false };
  const profile = { editing: false, busy: false, error: "" };

  /* ---------- Helpers ---------- */
  function readToken() {
    try { return localStorage.getItem(TOKEN_KEY); } catch (e) { return null; }
  }

  function storeToken(value) {
    token = value;
    try {
      if (value) localStorage.setItem(TOKEN_KEY, value);
      else localStorage.removeItem(TOKEN_KEY);
    } catch (e) { /* private mode: stays signed in for this tab only */ }
  }

  function esc(s) {
    return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  const fmtCredits = (n) => Number(n || 0).toLocaleString();
  // This page's address (without the #route), so email links come back here.
  const appUrl = () => `${location.origin}${location.pathname}`;
  const now = () => Date.now() + serverOffset;
  const $ = (sel, root = document) => root.querySelector(sel);

  function fmtLeft(iso) {
    const ms = Date.parse(iso) - now();
    if (!Number.isFinite(ms) || ms <= 0) return "now";
    const mins = Math.ceil(ms / 60000);
    const d = Math.floor(mins / 1440);
    const h = Math.floor((mins % 1440) / 60);
    const m = mins % 60;
    if (d) return `${d}d ${h}h`;
    if (h) return `${h}h ${m}m`;
    return `${m}m`;
  }

  function fmtDate(iso) {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "";
    return d.toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
  }

  // "Dec 4, 2026": the day the account was created (no time of day).
  function fmtDay(iso) {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "";
    return d.toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" });
  }

  function errorMessage(data, status) {
    const detail = data && data.detail;
    if (typeof detail === "string") return detail;
    if (detail && typeof detail.message === "string") return detail.message;
    if (Array.isArray(detail) && detail.length) {
      const first = detail[0];
      const field = Array.isArray(first.loc) ? first.loc[first.loc.length - 1] : "";
      if (field === "email") return "Enter a valid email address.";
      if (field === "password" || field === "new_password") return "Passwords can be up to 128 characters.";
      if (field === "username") return "Usernames are 3–20 characters: letters, numbers and underscores.";
      return first.msg || "Please check the form.";
    }
    if (status === 429) return "Too many attempts. Please wait a moment and try again.";
    return "Something went wrong. Please try again.";
  }

  async function api(path, { method = "GET", body, signedIn = true } = {}) {
    const headers = { Accept: "application/json" };
    if (body !== undefined) headers["Content-Type"] = "application/json";
    if (signedIn && token) headers.Authorization = `Bearer ${token}`;

    let response;
    try {
      response = await fetch(`${API_BASE}${path}`, {
        method,
        headers,
        body: body !== undefined ? JSON.stringify(body) : undefined,
        cache: "no-store"
      });
    } catch (e) {
      const error = new Error("Can't reach Bluff right now. Check your connection and try again.");
      error.status = 0;
      throw error;
    }

    let data = null;
    if (response.status !== 204) {
      try { data = await response.json(); } catch (e) { data = null; }
    }

    if (response.status === 401 && signedIn && token) {
      storeToken(null);
      setMe(null);
    }

    if (!response.ok) {
      const error = new Error(errorMessage(data, response.status));
      error.status = response.status;
      error.data = data;
      throw error;
    }

    return data;
  }

  // Picture uploads (profile picture, custom headshots). Gives a real reason on failure instead of the
  // browser's "Failed to fetch", and retries once if the connection dropped (e.g. the server was waking up).
  async function upload(path, file, { method = "PUT", headers = {} } = {}) {
    if (!file) throw new Error("Choose a picture to upload.");
    if (file.size > 5 * 1024 * 1024) throw new Error("That picture is over 5 MB.");
    if (!/^image\/(jpeg|png|webp)$/.test(file.type)) throw new Error("Use a JPG, PNG or WebP picture. (iPhone HEIC photos: choose \"Most Compatible\" or take a screenshot.)");
    const send = () => fetch(`${API_BASE}${path}`, {
      method, body: file, cache: "no-store",
      headers: { ...headers, Authorization: `Bearer ${token}`, "Content-Type": "application/octet-stream" }
    });
    let response;
    try { response = await send(); }
    catch (e) {
      await new Promise((r) => setTimeout(r, 2500));
      try { response = await send(); }
      catch (e2) { throw new Error("Couldn't reach Bluff to upload the picture. Check your connection and try again in a minute."); }
    }
    let data = null;
    try { data = await response.json(); } catch (e) { data = null; }
    if (response.status === 401) { storeToken(null); setMe(null); }
    if (!response.ok) {
      const error = new Error(response.status === 413 ? "That picture is over 5 MB."
        : response.status === 429 ? "Too many uploads. Try again later."
        : response.status >= 500 && !(data && data.detail) ? "Bluff's server had a problem saving the picture. Please try again."
        : errorMessage(data, response.status));
      error.status = response.status;
      throw error;
    }
    return data;
  }

  function setMe(user) {
    me = user;
    if (user && user.server_time) serverOffset = Date.parse(user.server_time) - Date.now();
    lastRefresh = Date.now();
    renderChrome();
    renderAccount();
    window.dispatchEvent(new CustomEvent("bluff:auth", { detail: { user } }));
  }

  async function refresh() {
    if (!token) { setMe(null); return null; }
    try {
      const user = await api("/api/auth/me");
      setMe(user);
      return user;
    } catch (e) {
      if (e.status !== 401) renderChrome();
      return me;
    }
  }

  /* ---------- Toast ---------- */
  let toastEl = null;
  let toastTimer = null;
  function toast(msg) {
    if (!toastEl) {
      toastEl = document.createElement("div");
      toastEl.className = "g-toast";
      toastEl.setAttribute("role", "status");
      document.body.appendChild(toastEl);
    }
    toastEl.innerHTML = `<svg class="icon" aria-hidden="true"><use href="#i-check"/></svg><span>${esc(msg)}</span>`;
    toastEl.classList.add("is-on");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toastEl.classList.remove("is-on"), 3200);
  }

  /* ---------- Top bar, profile menu and verify banner ---------- */
  function renderChrome() {
    const chip = $("#creditChip");
    const login = $("#topbarLogin");
    const name = $("#menuName");
    const sub = $("#menuSub");
    const credits = $("#menuCredits");
    const authButton = $("#menuAuthButton");
    const avatarButton = $("#profileButton");

    if (chip) chip.hidden = !me;
    if (login) login.hidden = Boolean(me) || Boolean(token);
    if ($("#creditChipValue")) $("#creditChipValue").textContent = me ? fmtCredits(me.balance) : "0";
    if (name) name.textContent = me ? (me.display_name || me.username) : "Guest";
    document.querySelectorAll("#profileButton, .menu__head .avatar").forEach((el) => {
      let img = el.querySelector("img.avatar__img");
      if (me && me.avatar) {
        if (!img) { img = document.createElement("img"); img.className = "avatar__img"; img.alt = ""; el.prepend(img); }
        img.src = API_BASE + me.avatar;
      } else if (img) img.remove();
      el.classList.toggle("has-photo", Boolean(me && me.avatar));
    });
    if (sub) sub.textContent = me ? (me.verified ? me.email : "Email not verified") : "Not signed in";
    if (credits) credits.textContent = me ? fmtCredits(me.balance) : "—";
    if (authButton) {
      authButton.dataset.mode = me ? "logout" : "login";
      authButton.lastChild.textContent = me ? "Sign out" : "Log in";
    }
    if (avatarButton) avatarButton.classList.toggle("has-unread", Boolean(me && me.unread_notifications));

    const banner = $("#authBanner");
    if (banner) {
      const onAccount = (location.hash || "").slice(1) === "account";
      const show = Boolean(me && !me.verified && !onAccount);
      banner.hidden = !show;
      if (show) {
        banner.innerHTML = `
          <span class="verify-note__icon" aria-hidden="true"><svg class="icon"><use href="#i-signal"/></svg></span>
          <p><b>Verify your email</b> to unlock Groups, Predictions and daily credits. We sent a link to <span class="verify-note__email">${esc(me.email)}</span> (check Spam or Junk if it isn't in your inbox) · deleted in ${esc(fmtLeft(me.deletes_at))} if unverified.</p>
          <button class="btn btn--ghost" type="button" data-auth-action="resend">Resend email</button>`;
      }
    }
  }

  /* ---------- Login and sign-up forms ---------- */
  function formError(form, message) {
    const el = form.querySelector(".form-error");
    if (!el) return;
    el.textContent = message || "";
    el.hidden = !message;
  }

  function setBusy(form, busy) {
    form.querySelectorAll("input, button").forEach((el) => { el.disabled = busy; });
  }

  async function onLogin(form) {
    const data = new FormData(form);
    formError(form, "");
    setBusy(form, true);
    try {
      const result = await api("/api/auth/login", {
        method: "POST",
        signedIn: false,
        body: { email: String(data.get("email") || "").trim(), password: String(data.get("password") || "") }
      });
      storeToken(result.token);
      resetPrivateState();
      setMe(result.user);
      form.reset();
      hidePasswords(form);
      afterSignIn();
    } catch (e) {
      formError(form, e.message);
    } finally {
      setBusy(form, false);
    }
  }

  async function onRegister(form) {
    const data = new FormData(form);
    const password = String(data.get("password") || "");
    formError(form, "");

    const nameProblem = usernameProblem(data.get("username"));
    if (nameProblem) {
      formError(form, nameProblem);
      form.querySelector("[name=username]").focus();
      return;
    }

    const pwProblem = passwordProblem(password);
    if (pwProblem) {
      formError(form, pwProblem);
      form.querySelector("[name=password]").focus();
      return;
    }

    if (password !== String(data.get("confirm") || "")) {
      formError(form, "Passwords don't match.");
      return;
    }

    setBusy(form, true);
    try {
      const result = await api("/api/auth/register", {
        method: "POST",
        signedIn: false,
        body: {
          email: String(data.get("email") || "").trim(),
          username: String(data.get("username") || "").trim(),
          password,
          app_url: appUrl(),
          referral_code: String(data.get("referral_code") || "").trim() || null
        }
      });
      try { sessionStorage.removeItem("bluff_ref_code"); } catch (e) { /* ignore */ }
      storeToken(result.token);
      resetPrivateState();
      setMe(result.user);
      form.reset();
      location.hash = "#account";
      toast("Account created. Check your email to verify it.");
    } catch (e) {
      formError(form, e.message);
    } finally {
      setBusy(form, false);
    }
  }

  function afterSignIn() {
    const target = sessionStorage.getItem("bluff_after_login");
    sessionStorage.removeItem("bluff_after_login");
    location.hash = target || "#home";
  }

  async function logout() {
    // Stop push notifications to this device for the account that's signing out (js/engage.js), while the token still works.
    try { if (window.BluffEngage && window.BluffEngage.pushSignOut) await window.BluffEngage.pushSignOut(); } catch (e) { /* never blocks sign-out */ }
    try { await api("/api/auth/logout", { method: "POST" }); } catch (e) { /* already signed out */ }
    storeToken(null);
    resetPrivateState();
    setMe(null);
    location.hash = "#home";
    toast("Signed out.");
  }

  function resetPrivateState() {
    history = { items: [], more: false, loading: false, loaded: false };
    notifications = { items: [], loaded: false };
    bets = { items: [], loaded: false, loading: false };
    usernameEdit = { open: false, confirm: null, error: "" };
    admin = { user: null, error: "", busy: false };
  }

  /* ---------- Email verification link (#verify:<token>) ---------- */
  function verifyTokenFromHash() {
    const hash = location.hash || "";
    return hash.startsWith("#verify:") ? hash.slice("#verify:".length) : null;
  }

  async function handleVerifyLink(verifyToken) {
    location.replace("#account");
    try {
      const result = await api("/api/auth/verify", { method: "POST", signedIn: false, body: { token: verifyToken } });
      toast(result && result.already_verified ? "Your email is already verified." : "Email verified. Groups and drafts are unlocked.");
      notifications.loaded = false;
      await refresh();
    } catch (e) {
      toast(me && me.verified ? "Your email is already verified." : e.message);
    }
  }

  /* ---------- Daily reward (claimed only when the person clicks) ----------
     The server decides: it records the claim time and refuses a second claim
     within 20 hours, whatever the device clock says. */
  let claiming = null;
  function claimDaily({ quiet = false } = {}) {
    if (claiming) return claiming;
    if (!me || !me.verified) return Promise.resolve(null);
    claiming = (async () => {
      try {
        const result = await api("/api/credits/daily", { method: "POST" });
        history.loaded = false;
        setMe(result.user);
        if (!quiet) toast(`+${result.transaction.amount} daily login credits`);
        return result;
      } catch (e) {
        if (e.status === 409) await refresh();
        else if (!quiet) toast(e.message);
        return null;
      } finally {
        claiming = null;
      }
    })();
    return claiming;
  }

  /* ---------- Username rules (same wording as the server) ---------- */
  function usernameProblem(raw) {
    const value = String(raw || "").trim();
    if (!value) return "";
    if (/\s/.test(value)) {
      const suggestion = value.split(/\s+/).join("_");
      const hint = /^[A-Za-z0-9_]{3,20}$/.test(suggestion) ? ` Try ${suggestion}.` : "";
      return `Spaces aren't allowed in usernames. Use an underscore instead.${hint}`;
    }
    if (value.length < 3) return "Usernames need at least 3 characters.";
    if (value.length > 20) return `Usernames can be at most 20 characters (yours has ${value.length}).`;
    const bad = [...new Set([...value].filter((ch) => !/[A-Za-z0-9_]/.test(ch)))];
    if (bad.length) return `Usernames can only use letters, numbers and underscores. Remove: ${bad.slice(0, 5).join(" ")}`;
    return "";
  }

  const USERNAME_HELP = "3–20 characters: letters, numbers and underscores (_). No spaces. You can change it up to 3 times.";
  function showUsernameHint(input) {
    const hint = input.id === "registerUsername" ? $("#usernameHint") : input.closest("form") && input.closest("form").querySelector(".field-hint");
    if (!hint) return;
    const problem = usernameProblem(input.value);
    // Short names are still being typed: only flag them once the field loses focus.
    const typing = document.activeElement === input && problem.startsWith("Usernames need at least");
    const show = problem && !typing;
    hint.textContent = show ? problem : (input.id === "registerUsername" ? USERNAME_HELP : hint.dataset.help || USERNAME_HELP);
    hint.classList.toggle("is-error", Boolean(show));
    input.setAttribute("aria-invalid", show ? "true" : "false");
  }

  /* ---------- Show / hide password ---------- */
  function togglePassword(button) {
    const input = button.parentElement.querySelector("input");
    if (!input) return;
    const reveal = input.type === "password";
    const start = input.selectionStart;
    const end = input.selectionEnd;
    input.type = reveal ? "text" : "password";
    button.setAttribute("aria-pressed", String(reveal));
    button.setAttribute("aria-label", reveal ? "Hide password" : "Show password");
    button.querySelector("use").setAttribute("href", reveal ? "#i-eye" : "#i-eye-off");
    // Keep the cursor where it was so typing carries on normally.
    if (document.activeElement === input || document.activeElement === button) {
      input.focus({ preventScroll: true });
      try { input.setSelectionRange(start, end); } catch (err) { /* some inputs don't support it */ }
    }
  }

  // Forms are reset after sign-in; put every password box back to hidden.
  function hidePasswords(root) {
    root.querySelectorAll("[data-pw-toggle][aria-pressed='true']").forEach(togglePassword);
  }

  /* ---------- Account page ---------- */
  async function loadHistory(more = false) {
    if (!me || history.loading) return;
    history.loading = true;
    const before = more && history.items.length ? `&before=${history.items[history.items.length - 1].id}` : "";
    try {
      const data = await api(`/api/credits/transactions?limit=20${before}`);
      history.items = more ? history.items.concat(data.transactions) : data.transactions;
      history.more = data.transactions.length === 20;
      history.loaded = true;
    } catch (e) {
      history.loaded = true;
    } finally {
      history.loading = false;
      renderAccount();
    }
  }

  async function loadNotifications() {
    if (!me) return;
    try {
      notifications.items = await api("/api/notifications");
      notifications.loaded = true;
      renderAccount();
      if (notifications.items.some((n) => !n.read)) {
        await api("/api/notifications/read", { method: "POST", body: {} });
        me.unread_notifications = 0;
        renderChrome();
      }
    } catch (e) {
      notifications.loaded = true;
      renderAccount();
    }
  }

  function accountRoot() {
    return document.getElementById("accountApp");
  }

  function onAccountPage() {
    return (location.hash || "").slice(1) === "account";
  }

  function guestAccountHTML() {
    return `
      <h1 class="page-title">Account</h1>
      <p class="page-lede">Log in to see your credits, groups and notifications.</p>
      <div class="btn-row"><a class="btn btn--accent" href="#login">Log in</a><a class="btn btn--ghost" href="#register">Create an account</a></div>`;
  }

  function verifyPanelHTML() {
    if (me.verified) return "";
    return `
      <section class="acct-verify g-panel" aria-labelledby="verifyTitle">
        <span class="acct-verify__icon" aria-hidden="true"><svg class="icon"><use href="#i-signal"/></svg></span>
        <div class="acct-verify__body">
          <span class="acct-eyebrow">Action needed</span>
          <h2 id="verifyTitle">Verify your email</h2>
          <p>Open the link in the email we sent you to unlock Groups, Predictions and daily credits. Check your spam folder if you don't see it.</p>
          <div class="acct-verify__meta">
            <span><small>Sent to</small><b>${esc(me.email)}</b></span>
            <span><small>Account deleted in</small><b>${esc(fmtLeft(me.deletes_at))}</b></span>
          </div>
        </div>
        <button class="btn btn--accent" type="button" data-auth-action="resend">Resend email</button>
      </section>`;
  }

  function creditsPanelHTML() {
    const daily = me.daily_reward;
    let reward;
    if (!me.verified) reward = `<span class="g-muted">Verify your email to collect the daily ${daily.amount}.</span>`;
    else if (daily.available) reward = `<button class="btn btn--accent" type="button" data-auth-action="claim">Claim ${daily.amount}</button>`;
    else reward = `<span class="g-muted">Next daily reward in <b class="acct-strong">${esc(fmtLeft(daily.available_at))}</b></span>`;

    const rows = history.items.map((t) => `
      <li>
        <span><b>${esc(t.description || KIND_LABELS[t.kind] || t.kind)}</b><small>${esc(fmtDate(t.created_at))}</small></span>
        <span class="acct-amount ${t.amount > 0 ? "is-plus" : "is-minus"}">${t.amount > 0 ? "+" : "−"}${fmtCredits(Math.abs(t.amount))}</span>
        <span class="acct-after">${fmtCredits(t.balance_after)}</span>
      </li>`).join("");

    return `
      <section class="g-panel acct-panel">
        <div class="g-panel__head"><h2 class="g-panel__title">Credits</h2></div>
        <div class="acct-balance"><svg class="icon" aria-hidden="true"><use href="#i-coin"/></svg><b>${fmtCredits(me.balance)}</b><span>CR</span></div>
        <div class="acct-reward"><span>Daily login reward · ${daily.amount} CR every 20 hours</span>${reward}</div>
        ${promoFormHTML()}
        <h3 class="acct-subhead">History <small>Newest first</small></h3>
        ${!history.loaded ? `<p class="g-muted g-small">Loading…</p>` : rows
          ? `<div class="acct-scroll" data-keep-scroll="credits" tabindex="0" aria-label="Credit history, newest first. Scroll for older activity."><ul class="acct-history">${rows}</ul>
              ${history.more ? `<button class="g-linkbtn acct-more" type="button" data-auth-action="more-history">${history.loading ? "Loading…" : "Load older"}</button>` : ""}</div>`
          : `<p class="g-muted g-small">No credit activity yet.</p>`}
      </section>`;
  }

  /* ---------- Bet history (wins, losses, pushes, pending) ---------- */
  async function loadBets() {
    if (!me || !me.verified || bets.loading) return;
    bets.loading = true;
    try {
      bets.items = await api("/api/bets?limit=30");
    } catch (e) {
      bets.items = [];
    } finally {
      bets.loaded = true;
      bets.loading = false;
      renderAccount();
    }
  }

  function betLabel(b) {
    if (b.kind === "moneyline") return `${b.team_abbr} to win`;
    return `${b.player_name} ${String(b.side || "").replace(/^./, (c) => c.toUpperCase())} ${b.line} ${MARKET_LABELS[b.market] || b.market}`;
  }

  function betsPanelHTML() {
    if (!me.verified) return "";
    const rows = bets.items.map((b) => {
      const odds = b.odds > 0 ? `+${b.odds}` : `${b.odds}`;
      const net = b.status === "won" ? b.payout - b.wager : b.status === "lost" ? -b.wager : 0;
      const amount = b.status === "pending"
        ? `<span class="acct-amount">${fmtCredits(b.wager)} at risk</span>`
        : `<span class="acct-amount ${net > 0 ? "is-plus" : net < 0 ? "is-minus" : ""}">${net > 0 ? "+" : net < 0 ? "−" : "±"}${fmtCredits(Math.abs(net))}</span>`;
      return `<li>
        <span><b>${esc(betLabel(b))} · ${esc(odds)}</b><small>${esc(b.group_name || "Solo prediction")} · ${esc(b.game)} · ${fmtCredits(b.wager)} wagered${b.actual ? ` · final ${esc(b.actual)}` : ""}</small></span>
        ${amount}
        <span class="acct-after">${esc(BET_STATUS[b.status] || b.status)}</span>
      </li>`;
    }).join("");
    return `
      <section class="g-panel acct-panel">
        <div class="g-panel__head"><h2 class="g-panel__title">Bets</h2></div>
        ${!bets.loaded ? `<p class="g-muted g-small">Loading…</p>` : rows ? `<ul class="acct-history">${rows}</ul>` : `<p class="g-muted g-small">No bets yet. Join a group and draft to place one.</p>`}
      </section>`;
  }

  // Promo codes: typed here or in Settings. The server decides everything (exact code, once per account).
  function promoFormHTML(id = "promoInput") {
    if (!me.verified) return "";
    return `
      <form class="acct-promo" data-auth-form="promo" novalidate>
        <label class="acct-label" for="${id}">Promo code</label>
        <div class="acct-inline">
          <input class="acct-input acct-input--code" id="${id}" name="code" placeholder="XXXX-0000" maxlength="9" autocomplete="off" autocapitalize="characters" spellcheck="false" value="${esc(promo.value)}">
          <button class="btn btn--accent" type="submit" ${promo.busy ? "disabled" : ""}>${promo.busy ? "Checking…" : "Redeem"}</button>
        </div>
        ${promo.message ? `<p class="${promo.ok ? "acct-promo__ok" : "form-error"}" role="${promo.ok ? "status" : "alert"}">${esc(promo.message)}</p>` : ""}
      </form>`;
  }

  async function redeemPromo(form) {
    const code = String(new FormData(form).get("code") || "").trim();
    promo.value = code;
    if (!/^[A-Za-z]{4}-\d{4}$/.test(code)) {
      promo.ok = false; promo.message = "Codes look like XXXX-0000 (four letters, a hyphen, four digits).";
      rerenderAll(); return;
    }
    promo.busy = true; promo.message = ""; rerenderAll();
    try {
      const data = await api("/api/promos/redeem", { method: "POST", body: { code } });
      promo.ok = true; promo.message = data.message; promo.value = "";
      history.loaded = false;
      await refresh();
      if (onAccountPage()) loadHistory();
    } catch (e) {
      promo.ok = false; promo.message = e.message;
    }
    promo.busy = false;
    rerenderAll();
  }

  function rerenderAll() {
    renderAccount();
    window.dispatchEvent(new CustomEvent("bluff:account-changed"));
  }

  /* ---------- Profile picture and display name ---------- */
  async function uploadAvatar(file) {
    if (!file) return;
    profile.busy = true; renderAccount();
    try {
      await upload("/api/profile/avatar", file);
      toast("Profile picture updated.");
      await refresh();
    } catch (e) { toast(e.message); }
    profile.busy = false; renderAccount();
  }

  async function revertAvatar() {
    profile.busy = true; renderAccount();
    try { await api("/api/profile/avatar", { method: "DELETE" }); toast("Back to the default picture."); await refresh(); }
    catch (e) { toast(e.message); }
    profile.busy = false; renderAccount();
  }

  async function saveDisplayName(form) {
    const value = String(new FormData(form).get("display_name") || "").trim();
    profile.busy = true; profile.error = ""; renderAccount();
    try {
      await api("/api/profile/display-name", { method: "PUT", body: { display_name: value } });
      profile.editing = false;
      toast(value ? "Display name saved." : "Display name removed. Your username shows instead.");
      await refresh();
    } catch (e) { profile.error = e.message; }
    profile.busy = false; renderAccount();
  }

  function avatarBlockHTML() {
    const pic = me.avatar ? `<img src="${esc(API_BASE + me.avatar)}" alt="">` : `<svg viewBox="0 0 40 40" aria-hidden="true"><circle cx="20" cy="15.5" r="6.5"/><path d="M7.5 35c1.6-7 6.4-10.5 12.5-10.5S30.9 28 32.5 35"/></svg>`;
    return `<div class="acct-field"><span class="acct-label">Profile picture</span>
      <div class="acct-row acct-avatar-row">
        <span class="acct-avatar${me.avatar ? " has-photo" : ""}">${pic}</span>
        ${me.pictures_enabled === false ? "" : `<label class="btn btn--ghost acct-upload${profile.busy ? " is-busy" : ""}">
          <input type="file" accept="image/jpeg,image/png,image/webp" data-auth-file="avatar" ${profile.busy ? "disabled" : ""}>${me.avatar ? "Change" : "Upload"}</label>`}
        ${me.avatar ? `<button class="btn btn--ghost" type="button" data-auth-action="revert-avatar" ${profile.busy ? "disabled" : ""} title="Back to the default picture">↩ Revert</button>` : ""}
      </div>
      <p class="acct-hint">${me.pictures_enabled === false ? "Picture uploads are turned off on Bluff right now. Your display name and username can still be changed." : "JPG, PNG or WebP, up to 5 MB. Pictures are checked before they're saved and must be safe for work."}</p></div>`;
  }

  function displayNameHTML() {
    if (profile.editing) {
      return `<div class="acct-field"><span class="acct-label">Display name</span>
        <form class="acct-inline" data-auth-form="display-name" novalidate>
          <input class="acct-input" name="display_name" value="${esc(me.display_name || "")}" maxlength="24" placeholder="${esc(me.username)}" autocomplete="off" aria-label="Display name">
          <button class="btn btn--accent" type="submit" ${profile.busy ? "disabled" : ""}>Save</button>
          <button class="btn btn--ghost" type="button" data-auth-action="cancel-display">Cancel</button>
        </form>
        ${profile.error ? `<p class="form-error" role="alert">${esc(profile.error)}</p>` : ""}
        <p class="acct-hint">What friends and groups see. Up to 24 characters, emoji welcome. Leave it empty to show your username.</p></div>`;
    }
    return `<div class="acct-field"><span class="acct-label">Display name</span>
      <div class="acct-row"><b class="acct-big">${esc(me.display_name || me.username)}</b><button class="btn btn--ghost" type="button" data-auth-action="edit-display">Change</button></div>
      <p class="acct-hint">${me.display_name ? `Your username stays <b>@${esc(me.username)}</b>.` : "Shown to friends and groups. Right now it's your username."}</p></div>`;
  }

  function accountTabsHTML(active) {
    const unread = me && me.unread_notifications;
    const tab = (route, label, extra = "") => `<a class="acct-tab${active === route ? " is-active" : ""}" href="#${route}" ${active === route ? 'aria-current="page"' : ""}>${label}${extra}</a>`;
    return `<nav class="acct-tabs" aria-label="Account">${tab("account", "Profile")}${tab("notifications", "Inbox", unread ? `<span class="acct-tab__count">${unread > 99 ? "99+" : unread}</span>` : "")}${tab("settings", "Settings")}</nav>`;
  }

  function passwordBlockHTML() {
    if (!pwEdit.open) {
      return `<div class="acct-row"><span class="acct-dots" aria-label="Hidden">••••••••</span><button class="btn btn--ghost" type="button" data-auth-action="edit-password">Change password</button></div>`;
    }
    const pw = (name, label, auto) => `<label class="field"><span>${label}</span><span class="pw-field"><input class="acct-input" type="password" name="${name}" autocomplete="${auto}" maxlength="128" required ${name === "new_password" ? "data-pw-new" : ""}><button class="pw-toggle" type="button" aria-label="Show password" aria-pressed="false" data-pw-toggle><svg class="icon" aria-hidden="true"><use href="#i-eye-off"/></svg></button></span></label>`;
    return `<form class="acct-pwform" data-auth-form="password" novalidate>
        ${pw("current_password", "Current password", "current-password")}
        ${pw("new_password", "New password", "new-password")}
        ${pwRulesHTML("", "changePwRules")}
        ${pw("confirm", "Confirm new password", "new-password")}
        ${pwEdit.error ? `<p class="form-error" role="alert">${esc(pwEdit.error)}</p>` : ""}
        <div class="btn-row"><button class="btn btn--accent" type="submit" ${pwEdit.busy ? "disabled" : ""}>${pwEdit.busy ? "Saving…" : "Save password"}</button>
          <button class="btn btn--ghost" type="button" data-auth-action="cancel-password">Cancel</button></div>
        <p class="acct-hint">Changing your password signs you out everywhere else.</p>
      </form>`;
  }

  async function submitPassword(form) {
    const data = new FormData(form);
    const current = String(data.get("current_password") || "");
    const next = String(data.get("new_password") || "");
    // Errors are shown in place (no redraw), so what was typed stays in the boxes.
    const button = form.querySelector("button[type=submit]");
    const fail = (msg) => {
      pwEdit.error = msg;
      let el = form.querySelector(".form-error");
      if (!el) { el = document.createElement("p"); el.className = "form-error"; el.setAttribute("role", "alert"); form.querySelector(".btn-row").before(el); }
      el.textContent = msg;
    };
    if (!current) return fail("Enter your current password.");
    const problem = passwordProblem(next);
    if (problem) return fail(problem);
    if (next !== String(data.get("confirm") || "")) return fail("The new passwords don't match.");
    pwEdit.busy = true; pwEdit.error = "";
    if (button) { button.disabled = true; button.textContent = "Saving…"; }
    try {
      await api("/api/auth/password", { method: "POST", body: { current_password: current, new_password: next } });
      pwEdit = { open: false, error: "", busy: false };
      renderAccount();
      toast("Password changed. Other devices have been signed out.");
    } catch (e) {
      pwEdit.busy = false;
      if (button) { button.disabled = false; button.textContent = "Save password"; }
      fail(e.message);
    }
  }

  function profilePanelHTML() {
    const left = me.username_changes_left;
    let username;

    if (usernameEdit.confirm) {
      username = `
        <div class="acct-confirm" role="alertdialog" aria-label="Confirm username change">
          <p>Change your username to <b>${esc(usernameEdit.confirm)}</b>? This uses 1 of your ${left} remaining change${left === 1 ? "" : "s"}${left - 1 === 0 ? " — you won't be able to change it again" : `, leaving ${left - 1}`}.</p>
          <div class="btn-row"><button class="btn btn--accent" type="button" data-auth-action="confirm-username">Confirm change</button><button class="btn btn--ghost" type="button" data-auth-action="cancel-username">Cancel</button></div>
        </div>`;
    } else if (usernameEdit.open) {
      username = `
        <form class="acct-inline" data-auth-form="username" novalidate>
          <input class="acct-input" name="username" value="${esc(me.username)}" maxlength="20" autocomplete="off" autocapitalize="none" spellcheck="false" aria-label="New username" data-username-input>
          <button class="btn btn--accent" type="submit">Continue</button>
          <button class="btn btn--ghost" type="button" data-auth-action="cancel-username">Cancel</button>
        </form>
        ${usernameEdit.error ? `<p class="form-error" role="alert">${esc(usernameEdit.error)}</p>` : ""}
        <p class="acct-hint field-hint" aria-live="polite" data-help="3–20 characters: letters, numbers and underscores. No spaces.">3–20 characters: letters, numbers and underscores. No spaces.</p>
        <p class="acct-hint">You have ${left} username change${left === 1 ? "" : "s"} left, and each change is permanent.</p>`;
    } else {
      username = `
        <div class="acct-row"><b class="acct-big">${esc(me.username)}</b>
          ${left > 0 ? `<button class="btn btn--ghost" type="button" data-auth-action="edit-username">Change</button>` : ""}</div>
        <p class="acct-hint">${left > 0 ? `${left} of 3 username changes left.` : "You've used all 3 username changes."}</p>`;
    }

    return `
      <section class="g-panel acct-panel">
        <div class="g-panel__head"><h2 class="g-panel__title">Profile</h2></div>
        ${me.verified ? avatarBlockHTML() + displayNameHTML() : ""}
        <div class="acct-field"><span class="acct-label">Username</span>${username}</div>
        <div class="acct-field"><span class="acct-label">Password</span>${passwordBlockHTML()}</div>
        <div class="acct-field"><span class="acct-label">Email</span>
          <div class="acct-row"><span>${esc(me.email)}</span><span class="acct-badge ${me.verified ? "is-ok" : ""}">${me.verified ? "Verified" : "Not verified"}</span></div></div>
        <div class="acct-field"><span class="acct-label">User ID</span>
          <div class="acct-row"><code class="acct-id">${esc(me.id)}</code><button class="btn btn--ghost" type="button" data-auth-action="copy-id">Copy</button></div></div>
        <div class="acct-field"><span class="acct-label">Member since</span><span>${esc(fmtDay(me.created_at))}</span></div>
        <button class="btn btn--danger acct-logout" type="button" data-auth-action="logout">Sign out</button>
      </section>`;
  }

  // Display settings saved to the account (heights and weights are converted for display only).
  function settingsPanelHTML() {
    const nba = window.BluffNBA;
    const units = nba ? nba.units.value : "imperial";
    const opt = (v, label, hint) => `<button class="segmented__btn" role="radio" type="button" aria-checked="${units === v}" aria-selected="${units === v}" data-auth-action="units" data-v="${v}">${label}<small>${hint}</small></button>`;
    return `
      <section class="g-panel acct-panel">
        <div class="g-panel__head"><h2 class="g-panel__title">Settings</h2></div>
        <div class="acct-field"><span class="acct-label" id="unitsLabel">Measurements</span>
          <div class="segmented acct-units" role="radiogroup" aria-labelledby="unitsLabel">${opt("imperial", "Imperial", "6' 8\" · 230 lbs")}${opt("metric", "Metric", "2.03 m · 104 kg")}</div>
          <p class="acct-hint">Used for player heights and weights everywhere in Bluff.</p></div>
      </section>`;
  }

  function notificationsPanelHTML() {
    const items = notifications.items.map((n) => `
      <li class="${n.read ? "" : "is-unread"}"><b>${esc(n.title)}</b>${n.body ? `<p>${esc(n.body)}</p>` : ""}<time>${esc(fmtDate(n.created_at))}</time></li>`).join("");
    return `
      <section class="g-panel acct-panel">
        <div class="g-panel__head"><h2 class="g-panel__title">Notifications</h2></div>
        ${!notifications.loaded ? `<p class="g-muted g-small">Loading…</p>` : items ? `<ul class="acct-notes">${items}</ul>` : `<p class="g-muted g-small">No notifications.</p>`}
      </section>`;
  }

  function adminPanelHTML() {
    if (!me.is_admin) return "";
    const target = admin.user;
    return `
      <section class="g-panel acct-panel acct-admin">
        <div class="g-panel__head"><h2 class="g-panel__title">Admin · Credits</h2></div>
        <form class="acct-inline" data-auth-form="admin-lookup" novalidate>
          <input class="acct-input" name="userId" placeholder="User ID" autocomplete="off" aria-label="User ID" value="${esc(target ? target.id : "")}">
          <button class="btn btn--ghost" type="submit" ${admin.busy ? "disabled" : ""}>Look up</button>
        </form>
        ${admin.error ? `<p class="form-error" role="alert">${esc(admin.error)}</p>` : ""}
        ${target ? `
          <div class="acct-admin__user">
            <b>${esc(target.username)}</b><span class="g-muted g-small">${esc(target.email)} · ${target.verified ? "verified" : "not verified"}</span>
            <span class="acct-admin__bal">${fmtCredits(target.balance)} CR</span>
          </div>
          <form class="acct-inline" data-auth-form="admin-adjust" novalidate>
            <input class="acct-input acct-input--num" name="amount" type="number" min="1" step="1" placeholder="Amount" aria-label="Amount">
            <input class="acct-input" name="reason" maxlength="150" placeholder="Reason (optional)" aria-label="Reason">
            <button class="btn btn--accent" type="submit" data-sign="1" ${admin.busy ? "disabled" : ""}>Grant</button>
            <button class="btn btn--ghost" type="submit" data-sign="-1" ${admin.busy ? "disabled" : ""}>Deduct</button>
          </form>` : ""}
        <p class="acct-hint">Only accounts listed in ADMIN_EMAILS on the server can use this.</p>
      </section>`;
  }

  function renderAccount() {
    const root = accountRoot();
    if (!root) return;

    if (!me) {
      root.innerHTML = token ? `<p class="g-muted">Loading your account…</p>` : guestAccountHTML();
      return;
    }

    if (onAccountPage()) {
      if (!history.loaded && !history.loading) loadHistory();
      if (!notifications.loaded) { notifications.loaded = true; loadNotifications(); }
      if (!bets.loaded && !bets.loading) loadBets();
    }

    const focusName = document.activeElement && root.contains(document.activeElement) ? document.activeElement.name : null;
    const scrolls = {};                                          // keep inner scroll areas where they were
    root.querySelectorAll("[data-keep-scroll]").forEach((el) => { scrolls[el.dataset.keepScroll] = el.scrollTop; });

    root.innerHTML = `
      <h1 class="page-title">${esc(me.display_name || me.username)}</h1>
      <p class="page-lede">${me.display_name ? `@${esc(me.username)} · ` : ""}Your account, credits and profile.</p>
      ${accountTabsHTML("account")}
      ${verifyPanelHTML()}
      <div class="acct-grid acct-grid--top">
        <div class="acct-col acct-col--credits">${creditsPanelHTML()}</div>
        <div class="acct-col">${profilePanelHTML()}</div>
      </div>
      <div class="acct-grid acct-grid--rest">
        <div class="acct-col">${betsPanelHTML()}${adminPanelHTML()}<div id="promoAdmin"></div></div>
      </div>`;
    root.querySelectorAll("[data-keep-scroll]").forEach((el) => { if (scrolls[el.dataset.keepScroll]) el.scrollTop = scrolls[el.dataset.keepScroll]; });
    window.dispatchEvent(new CustomEvent("bluff:account-rendered"));

    if (focusName) {
      const el = root.querySelector(`[name="${focusName}"]`);
      if (el) el.focus({ preventScroll: true });
    } else if (usernameEdit.open && !usernameEdit.confirm) {
      const input = root.querySelector('[name="username"]');
      if (input) { input.focus(); input.select(); }
    }
  }

  /* ---------- Account page actions ---------- */
  async function resend() {
    try {
      await api("/api/auth/resend-verification", { method: "POST", body: { app_url: appUrl() } });
      toast(`Verification email sent to ${me.email}.`);
    } catch (e) {
      toast(e.message);
    }
  }

  async function submitUsername(form) {
    const value = String(new FormData(form).get("username") || "").trim();
    const problem = usernameProblem(value) || (value ? "" : "Enter a username.");
    if (problem) {
      usernameEdit.error = problem;
      renderAccount();
      return;
    }
    if (value === me.username) {
      usernameEdit = { open: false, confirm: null, error: "" };
      renderAccount();
      return;
    }
    usernameEdit.error = "";
    usernameEdit.confirm = value;
    renderAccount();
  }

  async function confirmUsername() {
    const value = usernameEdit.confirm;
    try {
      const user = await api("/api/auth/username", { method: "PATCH", body: { username: value } });
      usernameEdit = { open: false, confirm: null, error: "" };
      setMe(user);
      toast(`Username changed to ${user.username}. ${user.username_changes_left} change${user.username_changes_left === 1 ? "" : "s"} left.`);
    } catch (e) {
      usernameEdit = { open: true, confirm: null, error: e.message };
      renderAccount();
    }
  }

  async function adminLookup(form) {
    const id = String(new FormData(form).get("userId") || "").trim();
    if (!id) return;
    admin = { user: null, error: "", busy: true };
    renderAccount();
    try {
      admin.user = await api(`/api/admin/users/${encodeURIComponent(id)}`);
    } catch (e) {
      admin.error = e.message;
    }
    admin.busy = false;
    renderAccount();
  }

  async function adminAdjust(form, sign) {
    const data = new FormData(form);
    const amount = Math.floor(Number(data.get("amount")));
    if (!Number.isFinite(amount) || amount <= 0) {
      admin.error = "Enter a whole number of credits.";
      renderAccount();
      return;
    }
    admin.busy = true;
    admin.error = "";
    renderAccount();
    try {
      admin.user = await api(`/api/admin/users/${encodeURIComponent(admin.user.id)}/credits`, {
        method: "POST",
        body: { amount: sign * amount, reason: String(data.get("reason") || "").trim() }
      });
      toast(`${sign > 0 ? "Granted" : "Deducted"} ${fmtCredits(amount)} CR ${sign > 0 ? "to" : "from"} ${admin.user.username}.`);
      if (admin.user.id === me.id) { history.loaded = false; refresh(); }
    } catch (e) {
      admin.error = e.message;
    }
    admin.busy = false;
    renderAccount();
  }

  /* ---------- Events ---------- */
  document.addEventListener("submit", (e) => {
    const form = e.target;
    if (form.id === "loginForm") { e.preventDefault(); onLogin(form); }
    else if (form.id === "registerForm") { e.preventDefault(); onRegister(form); }
    else if (form.dataset.authForm === "username") { e.preventDefault(); submitUsername(form); }
    else if (form.dataset.authForm === "admin-lookup") { e.preventDefault(); adminLookup(form); }
    else if (form.dataset.authForm === "promo") { e.preventDefault(); redeemPromo(form); }
    else if (form.dataset.authForm === "display-name") { e.preventDefault(); saveDisplayName(form); }
    else if (form.dataset.authForm === "password") { e.preventDefault(); submitPassword(form); }
    else if (form.dataset.authForm === "admin-adjust") {
      e.preventDefault();
      const sign = e.submitter && e.submitter.dataset.sign === "-1" ? -1 : 1;
      adminAdjust(form, sign);
    }
  });

  document.addEventListener("change", (e) => {
    if (e.target.matches && e.target.matches("[data-auth-file=avatar]")) uploadAvatar(e.target.files && e.target.files[0]);
  });

  // Promo codes: XXXX-0000. The dash goes in by itself after the first four characters, whether the
  // code is typed or pasted; the caret stays where it was. The server normalizes and checks the code itself.
  function formatPromo(raw) {
    const clean = String(raw || "").toUpperCase().replace(/[^A-Z0-9]/g, "").slice(0, 8);
    return clean.length > 4 ? `${clean.slice(0, 4)}-${clean.slice(4)}` : clean;
  }
  function reformatPromo(input) {
    const before = input.value;
    const caret = input.selectionStart == null ? before.length : input.selectionStart;
    const kept = before.slice(0, caret).toUpperCase().replace(/[^A-Z0-9]/g, "").length;   // characters left of the caret
    const next = formatPromo(before);
    if (next === before) return;
    input.value = next;
    let pos = 0, seen = 0;
    while (pos < next.length && seen < kept) { if (next[pos] !== "-") seen++; pos++; }
    if (next[pos] === "-" && kept === 4 && before.length >= next.length) pos++;    // typed the 5th: jump past the dash
    try { input.setSelectionRange(pos, pos); } catch (err) { /* not focused */ }
  }
  const isPromoInput = (el) => el && el.matches && el.matches(".acct-promo [name=code]");
  document.addEventListener("keydown", (e) => {
    const el = e.target;
    if (!isPromoInput(el) || el.selectionStart !== el.selectionEnd) return;
    const at = el.selectionStart;
    // Backspace right after the dash (or Delete right before it) removes the character on the other side.
    if (e.key === "Backspace" && at > 0 && el.value[at - 1] === "-") {
      e.preventDefault();
      el.value = el.value.slice(0, at - 2) + el.value.slice(at);
      el.setSelectionRange(at - 2, at - 2);
      reformatPromo(el);
    } else if (e.key === "Delete" && el.value[at] === "-") {
      e.preventDefault();
      el.value = el.value.slice(0, at + 1) + el.value.slice(at + 2);
      el.setSelectionRange(at, at);
      reformatPromo(el);
    }
  });
  document.addEventListener("paste", (e) => {
    const el = e.target;
    if (!isPromoInput(el)) return;
    const text = (e.clipboardData || window.clipboardData).getData("text");
    e.preventDefault();
    const start = el.selectionStart, end = el.selectionEnd;
    el.value = el.value.slice(0, start) + text + el.value.slice(end);
    const caret = start + text.length;
    el.setSelectionRange(caret, caret);
    reformatPromo(el);
    promo.value = el.value;
  });

  document.addEventListener("input", (e) => {
    if (isPromoInput(e.target)) { reformatPromo(e.target); promo.value = e.target.value; }
    if (e.target.id === "registerUsername" || e.target.matches("[data-username-input]")) showUsernameHint(e.target);
    if (e.target.id === "registerPassword") updatePwRules(document.getElementById("registerPwRules"), e.target.value);
    if (e.target.matches && e.target.matches("[data-pw-new]")) updatePwRules(document.getElementById("changePwRules"), e.target.value);
  });
  document.addEventListener("focusout", (e) => {
    if (e.target.id === "registerUsername" || (e.target.matches && e.target.matches("[data-username-input]"))) {
      setTimeout(() => showUsernameHint(e.target), 0);
    }
  });
  // mousedown keeps focus (and the caret) in the password box.
  document.addEventListener("mousedown", (e) => {
    if (e.target.closest("[data-pw-toggle]")) e.preventDefault();
  });

  document.addEventListener("click", (e) => {
    const pwToggle = e.target.closest("[data-pw-toggle]");
    if (pwToggle) { togglePassword(pwToggle); return; }

    const authButton = e.target.closest("#menuAuthButton");
    if (authButton) {
      if (authButton.dataset.mode === "logout") logout();
      else location.hash = "#login";
      return;
    }

    const el = e.target.closest("[data-auth-action]");
    if (!el) return;
    const action = el.dataset.authAction;

    if (action === "resend") resend();
    else if (action === "claim") claimDaily();
    else if (action === "more-history") loadHistory(true);
    else if (action === "edit-password") { pwEdit = { open: true, error: "", busy: false }; renderAccount(); const f = document.querySelector("[data-auth-form=password] [name=current_password]"); if (f) f.focus(); }
    else if (action === "cancel-password") { pwEdit = { open: false, error: "", busy: false }; renderAccount(); }
    else if (action === "edit-username") { usernameEdit = { open: true, confirm: null, error: "" }; renderAccount(); }
    else if (action === "cancel-username") { usernameEdit = { open: false, confirm: null, error: "" }; renderAccount(); }
    else if (action === "confirm-username") confirmUsername();
    else if (action === "logout") logout();
    else if (action === "edit-display") { profile.editing = true; profile.error = ""; renderAccount(); const i = accountRoot().querySelector('[name="display_name"]'); if (i) i.focus(); }
    else if (action === "cancel-display") { profile.editing = false; profile.error = ""; renderAccount(); }
    else if (action === "revert-avatar") revertAvatar();
    else if (action === "units" && window.BluffNBA) {
      window.BluffNBA.saveUnits(el.dataset.v).then(() => { renderAccount(); toast(el.dataset.v === "metric" ? "Showing metric measurements." : "Showing imperial measurements."); })
        .catch((err) => { renderAccount(); toast(err.message); });
      renderAccount();
    }
    else if (action === "copy-id") {
      const done = () => toast("User ID copied.");
      if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(me.id).then(done, () => toast(me.id));
      else toast(me.id);
    }
  });

  window.addEventListener("hashchange", () => {
    const verifyToken = verifyTokenFromHash();
    if (verifyToken) { handleVerifyLink(verifyToken); return; }
    const route = (location.hash || "").slice(1);
    if ((route === "login" || route === "register") && me) { location.replace("#account"); return; }
    if (route === "account") {
      history.loaded = false;
      bets.loaded = false;
      notifications.loaded = false;
      if (me) refresh();
    }
    renderChrome();
    renderAccount();
  });

  // Keep the balance and countdowns current when the tab regains focus.
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && token && Date.now() - lastRefresh > 30000) refresh();
  });
  setInterval(() => { if (me) { renderChrome(); if (onAccountPage() && !usernameEdit.open && !admin.busy) renderAccount(); } }, 60000);

  // Credit history: older activity loads as you scroll to the bottom of its box.
  document.addEventListener("scroll", (e) => {
    const el = e.target;
    if (!el || !el.dataset || el.dataset.keepScroll !== "credits") return;
    if (history.more && !history.loading && el.scrollTop + el.clientHeight > el.scrollHeight - 80) loadHistory(true);
  }, true);

  /* ---------- Public API for other scripts (group.js, later stages) ---------- */
  window.BluffAuth = {
    API_BASE,
    api,
    upload,
    refresh,
    get user() { return me; },
    get signedIn() { return Boolean(me); },
    get verified() { return Boolean(me && me.verified); },
    get token() { return token; },
    /** Current time by the server's clock (ms). */
    now,
    claimDaily,
    usernameProblem,
    accountTabsHTML,
    promoFormHTML,
    toast,
    requireLogin(returnHash) {
      sessionStorage.setItem("bluff_after_login", returnHash || location.hash || "#home");
      location.hash = "#login";
    }
  };

  /* ---------- Start ---------- */
  renderChrome();
  renderAccount();
  const startToken = verifyTokenFromHash();
  if (startToken) {
    refresh().then(() => handleVerifyLink(startToken));
  } else {
    refresh();
  }
})();