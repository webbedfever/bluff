/* Bluff — shared helpers for team pages, player profiles, the Stats hub and search.
 *
 * All NBA data comes from Bluff's backend cache (/api/nba/...), which the
 * server refreshes in the background. Responses are kept here briefly so
 * moving between pages doesn't refetch the same thing.
 */
(function () {
  "use strict";

  const API = () => (window.BluffAuth && window.BluffAuth.API_BASE) || "";
  const auth = () => window.BluffAuth;
  const memo = new Map();   // url -> { at, data }

  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const logo = (abbr) => `assets/logos/${(window.BluffTeamLogos || {})[abbr] || ""}`;
  const hex = (c, fallback = "#333333") => (/^[0-9a-f]{6}$/i.test(String(c || "")) ? `#${c}` : fallback);
  const headshot = (id) => `https://a.espncdn.com/i/headshots/nba/players/full/${encodeURIComponent(id)}.png`;
  const isNum = (n) => typeof n === "number" && Number.isFinite(n);

  function fmt(value, digits = 1) {
    if (!isNum(value)) return "—";
    return Number(value).toFixed(digits);
  }
  function pct(value) { return isNum(value) ? `${Number(value).toFixed(1)}%` : "—"; }
  function ordinal(n) {
    const s = ["th", "st", "nd", "rd"];
    const v = n % 100;
    return `${n}${s[(v - 20) % 10] || s[v] || s[0]}`;
  }

  async function getJSON(path, { maxAge = 60000, signedIn = false } = {}) {
    const hit = memo.get(path);
    if (hit && Date.now() - hit.at < maxAge) return hit.data;
    let data;
    if (signedIn && auth()) {
      data = await auth().api(path);
    } else {
      const r = await fetch(`${API()}${path}`, { cache: "no-store" });
      if (!r.ok) {
        const err = new Error(r.status === 404 ? "Not found." : "Couldn't load this right now.");
        err.status = r.status;
        throw err;
      }
      data = await r.json();
    }
    memo.set(path, { at: Date.now(), data });
    return data;
  }

  // Gold/silver/bronze trophy for top-3 league ranks.
  function trophy(rank) {
    if (!rank || !rank.rank || rank.rank > 3) return "";
    const tone = ["gold", "silver", "bronze"][rank.rank - 1];
    return `<span class="nba-trophy nba-trophy--${tone}" title="${ordinal(rank.rank)} in the league">
      <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 3.5h10v5a5 5 0 0 1-10 0z"/><path d="M7 5.5H4.5c0 3.2 1.3 4.8 3.6 5.2M17 5.5h2.5c0 3.2-1.3 4.8-3.6 5.2" fill="none"/><path d="M12 13.5v4M8.5 20.5h7M10 17.5h4l.5 3h-5z"/></svg>
      <b>${ordinal(rank.rank)}</b></span>`;
  }

  // A league rank for any place ("12th of 30"); the top 3 get the trophy instead.
  function rankBadge(rank, { trophies = true, of = true } = {}) {
    if (!rank || !rank.rank) return "";
    if (trophies && rank.rank <= 3) return trophy(rank);
    return `<span class="nba-rank" title="${ordinal(rank.rank)}${rank.of ? ` of ${rank.of}` : ""} in the league">${ordinal(rank.rank)}${of && rank.of ? `<small>/${rank.of}</small>` : ""}</span>`;
  }

  function luminance(c) {
    const m = /^#?([0-9a-f]{6})$/i.exec(String(c || ""));
    if (!m) return 0;
    const n = parseInt(m[1], 16);
    return (0.2126 * ((n >> 16) & 255) + 0.7152 * ((n >> 8) & 255) + 0.0722 * (n & 255)) / 255;
  }

  // --team / --team2 are the official colors; --team-hi is whichever reads on black.
  function teamStyle(team) {
    if (!team) return "";
    const a = hex(team.color);
    const b = hex(team.alt_color, a);
    const bright = [a, b].sort((x, y) => luminance(y) - luminance(x))[0];
    const hi = luminance(bright) > 0.32 ? bright : "#ffb21a";
    return `--team:${a};--team2:${b};--team-hi:${hi}`;
  }

  function timeAgo(iso) {
    const t = Date.parse(iso);
    if (!Number.isFinite(t)) return "";
    const mins = Math.round((Date.now() - t) / 60000);
    if (mins < 60) return `${Math.max(1, mins)}m ago`;
    if (mins < 1440) return `${Math.round(mins / 60)}h ago`;
    return new Date(t).toLocaleDateString([], { month: "short", day: "numeric" });
  }

  function updatedNote(iso) {
    if (!iso) return "";
    return `<span class="nba-updated" title="${esc(new Date(iso).toLocaleString())}">Updated ${esc(timeAgo(iso))}</span>`;
  }

  /* ---------- Follows and nicknames (per signed-in user) ---------- */
  const follows = { items: [], nicknames: {}, loaded: false, listeners: new Set() };

  async function loadFollows(force = false) {
    const a = auth();
    if (!a || !a.signedIn) {
      follows.items = []; follows.nicknames = {}; follows.loaded = true;
      notify();
      return follows;
    }
    if (follows.loaded && !force) return follows;
    try {
      const data = await a.api("/api/follows");
      follows.items = data.follows || [];
      follows.nicknames = data.nicknames || {};
    } catch (e) { /* keep what we had */ }
    follows.loaded = true;
    notify();
    return follows;
  }

  function apply(data) {
    follows.items = data.follows || [];
    follows.nicknames = data.nicknames || {};
    follows.loaded = true;
    notify();
  }

  function notify() {
    renderSidebar();
    follows.listeners.forEach((fn) => { try { fn(follows); } catch (e) { /* ignore */ } });
  }

  const isFollowing = (kind, id) => follows.items.some((f) => f.kind === kind && String(f.id) === String(id));

  async function setFollow(kind, id, on) {
    const a = auth();
    if (!a || !a.signedIn) { a && a.requireLogin(location.hash); return null; }
    const data = await a.api("/api/follows", { method: "PUT", body: { kind, target_id: String(id), on } });
    apply(data);
    return data;
  }

  async function setAlerts(kind, id, alerts) {
    const a = auth();
    const data = await a.api(`/api/follows/${kind}/${encodeURIComponent(id)}/alerts`, { method: "PUT", body: { alerts } });
    apply(data);
    return data;
  }

  const followFor = (kind, id) => follows.items.find((f) => f.kind === kind && String(f.id) === String(id)) || null;

  async function setNickname(playerId, nickname) {
    const a = auth();
    const data = nickname
      ? await a.api(`/api/nicknames/${encodeURIComponent(playerId)}`, { method: "PUT", body: { nickname } })
      : await a.api(`/api/nicknames/${encodeURIComponent(playerId)}`, { method: "DELETE" });
    apply(data);
    return data;
  }

  function renderSidebar() {
    const box = document.getElementById("followingList");
    if (!box) return;
    if (!follows.items.length) {
      box.innerHTML = `<p class="sidebar__foot-title">Following</p>
        <p class="sidebar__foot-copy">Teams and players you follow get pinned here for one-click access.</p>
        <a class="text-link" href="#stats">Pick favorites</a>`;
      return;
    }
    const rows = follows.items.slice(0, 10).map((f) => {
      if (f.kind === "team") {
        return `<a class="follow-pin" href="#teams/${encodeURIComponent(f.id)}"><img src="${logo(f.id)}" alt="">${esc(f.short || f.name)}<small>Team</small></a>`;
      }
      const label = f.nickname || f.name;
      return `<a class="follow-pin" href="#players/${encodeURIComponent(f.id)}" title="${esc(f.name)}"><span class="follow-pin__shot"><img src="${headshotFor(f.id)}" alt="" loading="lazy" onerror="this.remove()"></span>${esc(label)}<small>${f.nickname ? "Nickname" : esc(f.team || "Player")}</small></a>`;
    }).join("");
    box.innerHTML = `<p class="sidebar__foot-title">Following</p><div class="follow-pins">${rows}</div>
      ${follows.items.length > 10 ? `<a class="text-link" href="#following">See all ${follows.items.length}</a>` : `<a class="text-link" href="#following">Manage</a>`}`;
  }

  window.addEventListener("bluff:auth", (e) => {
    const user = e.detail && e.detail.user;
    const key = user ? user.id : "";
    if (key !== loadFollows.user) { loadFollows.user = key; follows.loaded = false; loadFollows(true); }
  });

  // Homepage "Follow teams" button goes to the team directory.
  document.addEventListener("click", (e) => {
    const el = e.target.closest('[data-action="follow"]');
    if (el && !el.closest("#groupApp")) { e.preventDefault(); location.hash = "#stats"; }
  });

  /* ---------- Measurement units (saved to the account; imperial by default) ---------- */
  const units = { value: "imperial", listeners: new Set() };
  try { const saved = localStorage.getItem("bluff.units"); if (saved === "metric") units.value = "metric"; } catch (e) { /* private mode */ }

  function setUnitsLocal(value) {
    units.value = value === "metric" ? "metric" : "imperial";
    try { localStorage.setItem("bluff.units", units.value); } catch (e) { /* ignore */ }
    units.listeners.forEach((fn) => { try { fn(units.value); } catch (e) { /* ignore */ } });
  }

  async function loadUnits() {
    const a = auth();
    if (!a || !a.signedIn) return units.value;
    try { const data = await a.api("/api/settings"); if (data.units !== units.value) setUnitsLocal(data.units); } catch (e) { /* keep local */ }
    return units.value;
  }

  async function saveUnits(value) {
    const a = auth();
    const previous = units.value;
    setUnitsLocal(value);
    if (a && a.signedIn) {
      try { await a.api("/api/settings", { method: "PUT", body: { units: units.value } }); }
      catch (e) { setUnitsLocal(previous); throw e; }
    }
    return units.value;
  }

  // ESPN gives heights as 6' 8" (or 6-8) and weights as 230 lbs; those stay the source of truth.
  function inches(text) {
    const m = /(\d+)\s*(?:'|ft|-)\s*(\d+(?:\.\d+)?)?/.exec(String(text || ""));
    return m ? Number(m[1]) * 12 + Number(m[2] || 0) : null;
  }
  function height(text) {
    if (!text) return "";
    if (units.value !== "metric") return String(text);
    const i = inches(text);
    return i ? `${(i * 2.54 / 100).toFixed(2)} m` : String(text);
  }
  function weight(text) {
    if (!text) return "";
    if (units.value !== "metric") return String(text);
    const m = /(\d+(?:\.\d+)?)/.exec(String(text));
    return m ? `${Math.round(Number(m[1]) * 0.45359237)} kg` : String(text);
  }

  /* ---------- Custom headshots (private to the signed-in user) ----------
   * The pictures are fetched with the user's session and shown through
   * short-lived blob: URLs, so they never have a public address. Any ESPN
   * headshot of that player on any page is swapped for the custom one. */
  const shots = { enabled: false, versions: {}, urls: {}, listeners: new Set() };
  const SHOT_RE = /\/i\/headshots\/nba\/players\/full\/(\d+)\.png/;

  function headshotFor(id) { return shots.urls[String(id)] || sizedShot(encodeURIComponent(id), 160); }
  function hasCustomShot(id) { return Boolean(shots.urls[String(id)]); }

  function swapImg(img) {
    if (!img || img.tagName !== "IMG") return;
    const src = img.getAttribute("src") || "";
    if (src.startsWith("blob:")) { img.classList.toggle("is-custom-shot", Object.values(shots.urls).includes(src)); return; }
    const official = img.dataset.officialSrc || src;
    const m = SHOT_RE.exec(official);
    if (!m) return;
    const custom = shots.urls[m[1]];
    if (custom) {
      if (!img.dataset.officialSrc) img.dataset.officialSrc = official;
      if (img.getAttribute("src") !== custom) { img.setAttribute("src", custom); img.classList.add("is-custom-shot"); }
    } else if (img.dataset.officialSrc) {
      img.setAttribute("src", img.dataset.officialSrc);
      img.classList.remove("is-custom-shot");
      delete img.dataset.officialSrc;
    }
  }
  function swapAll(rootEl = document) { rootEl.querySelectorAll("img").forEach(swapImg); }

  const observer = new MutationObserver((records) => {
    if (!Object.keys(shots.urls).length && !document.querySelector("img[data-official-src]")) return;
    for (const r of records) {
      if (r.type === "attributes") swapImg(r.target);
      r.addedNodes && r.addedNodes.forEach((n) => { if (n.nodeType === 1) { if (n.tagName === "IMG") swapImg(n); else swapAll(n); } });
    }
  });
  observer.observe(document.documentElement, { subtree: true, childList: true, attributes: true, attributeFilter: ["src"] });

  /* Sized headshots. ESPN's originals are 600×436 PNGs (about 200 KB each), and
     most of Bluff shows them at 30–60 px. Each picture asks ESPN's resizer for
     the size it's actually shown at times the screen's pixel density, rounded
     up to a few shared sizes (so the browser cache is reused): sharp on 2×
     screens, cleanly downscaled on 1× screens, and far lighter to load. Big
     pictures keep the original. */
  const SHOT_ID = /\/i\/headshots\/nba\/players\/full\/(\d+)\.png(?:&w=(\d+))?/;
  const SHOT_SIZES = [96, 160, 240, 360];
  function sizedShot(id, w) {
    return `https://a.espncdn.com/combiner/i?img=/i/headshots/nba/players/full/${id}.png&w=${w}&h=${Math.round(w * 436 / 600)}&cquality=90`;
  }
  // Only ever upgrades (a picture shown bigger than its source gets a bigger one), so nothing loads twice for nothing.
  function fitShot(img) {
    if (img.dataset.officialSrc) return;                      // a custom headshot is showing
    const src = img.getAttribute("src") || "";
    if (!src.startsWith("https://a.espncdn.com/")) return;
    const m = SHOT_ID.exec(src);
    if (!m) return;
    const have = m[2] ? Number(m[2]) : 600;
    const shown = img.getBoundingClientRect().width;
    if (!shown || have >= 600) return;
    const need = shown * Math.min(window.devicePixelRatio || 1, 3);
    if (need <= have) return;
    const w = SHOT_SIZES.find((x) => x >= need);
    img.setAttribute("src", w ? sizedShot(m[1], w) : headshot(m[1]));
  }
  let fitQueued = false;
  function fitSoon() {
    if (fitQueued) return;
    fitQueued = true;
    requestAnimationFrame(() => { fitQueued = false; document.querySelectorAll('img[src^="https://a.espncdn.com/"]').forEach(fitShot); });
  }
  new MutationObserver(fitSoon).observe(document.documentElement, { subtree: true, childList: true });
  window.addEventListener("hashchange", fitSoon);

  async function fetchShot(id) {
    const a = auth();
    const r = await fetch(`${API()}/api/headshots/${encodeURIComponent(id)}`, { headers: { Authorization: `Bearer ${a.token}` }, cache: "no-store" });
    if (!r.ok) throw new Error("missing");
    const blob = await r.blob();
    if (!/^image\/(webp|png|jpeg)$/.test(blob.type)) throw new Error("bad type");
    return URL.createObjectURL(blob);
  }

  function clearShots() {
    Object.values(shots.urls).forEach((u) => URL.revokeObjectURL(u));
    shots.urls = {}; shots.versions = {}; shots.enabled = false;
    swapAll();
    shots.listeners.forEach((fn) => { try { fn(); } catch (e) { /* ignore */ } });
  }

  async function loadShots() {
    const a = auth();
    if (!a || !a.signedIn || !a.token) { clearShots(); return shots; }
    try {
      const data = await a.api("/api/headshots");
      shots.enabled = Boolean(data.enabled);
      const next = data.headshots || {};
      for (const id of Object.keys(shots.urls)) {
        if (!next[id]) { URL.revokeObjectURL(shots.urls[id]); delete shots.urls[id]; delete shots.versions[id]; }
      }
      await Promise.all(Object.entries(next).map(async ([id, version]) => {
        if (shots.versions[id] === version && shots.urls[id]) return;
        try {
          const url = await fetchShot(id);
          if (shots.urls[id]) URL.revokeObjectURL(shots.urls[id]);
          shots.urls[id] = url; shots.versions[id] = version;
        } catch (e) { /* show the official one */ }
      }));
    } catch (e) { /* keep what we had */ }
    swapAll();
    renderSidebar();
    shots.listeners.forEach((fn) => { try { fn(); } catch (e) { /* ignore */ } });
    return shots;
  }

  async function uploadShot(id, file) {
    const a = auth();
    if (!file) throw new Error("Choose a picture to upload.");
    if (file.size > 5 * 1024 * 1024) throw new Error("That picture is over 5 MB.");
    if (!/^image\/(jpeg|png|webp)$/.test(file.type)) throw new Error("Use a JPG, PNG or WebP picture.");
    const r = await fetch(`${API()}/api/headshots/${encodeURIComponent(id)}`, {
      method: "PUT", body: file, headers: { Authorization: `Bearer ${a.token}`, "Content-Type": "application/octet-stream" },
    });
    let data = {};
    try { data = await r.json(); } catch (e) { /* ignore */ }
    if (!r.ok) throw new Error(data.detail || (r.status === 429 ? "Too many uploads. Try again later." : "That picture couldn't be uploaded."));
    delete shots.versions[String(id)];
    await loadShots();
    return data;
  }

  async function revertShot(id) {
    const a = auth();
    await a.api(`/api/headshots/${encodeURIComponent(id)}`, { method: "DELETE" });
    await loadShots();
  }

  /* ---------- Compare selection (kept across pages and refreshes) ---------- */
  const COMPARE_KEY = "bluff.compare";
  function compareSelection() {
    try { const v = JSON.parse(localStorage.getItem(COMPARE_KEY) || "null"); return v && v.kind && v.id ? v : null; } catch (e) { return null; }
  }
  function setCompareSelection(sel) {
    try { if (sel) localStorage.setItem(COMPARE_KEY, JSON.stringify(sel)); else localStorage.removeItem(COMPARE_KEY); } catch (e) { /* ignore */ }
    window.dispatchEvent(new CustomEvent("bluff:compare", { detail: sel }));
  }
  // Compare button on a profile: first press saves, second (on another profile) opens the comparison.
  function compareButton(kind, id, name, team) {
    const sel = compareSelection();
    if (sel && sel.kind === kind && String(sel.id) === String(id)) {
      return `<button class="btn btn--ghost cmp-btn is-picked" type="button" data-compare="cancel" aria-pressed="true">
        <svg class="icon" aria-hidden="true"><use href="#i-compare"/></svg>Selected · Cancel</button>`;
    }
    const versus = sel && sel.kind === kind;
    return `<button class="btn btn--ghost cmp-btn" type="button" data-compare="${versus ? "go" : "pick"}" data-kind="${kind}" data-id="${esc(id)}" data-name="${esc(name)}" data-team="${esc(team || "")}">
      <svg class="icon" aria-hidden="true"><use href="#i-compare"/></svg>${versus ? `Compare with ${esc(sel.name)}` : "Compare"}</button>`;
  }
  document.addEventListener("click", (e) => {
    const el = e.target.closest("[data-compare]");
    if (!el) return;
    e.preventDefault();
    const what = el.dataset.compare;
    const sel = compareSelection();
    if (what === "cancel") { setCompareSelection(null); toast("Comparison cleared."); return; }
    if (what === "pick") {
      setCompareSelection({ kind: el.dataset.kind, id: el.dataset.id, name: el.dataset.name, team: el.dataset.team });
      toast(`Selection Saved. Select rival ${el.dataset.kind === "team" ? "team" : "player"}.`);
      if (location.hash === "#stats") window.dispatchEvent(new HashChangeEvent("hashchange"));
      else location.hash = "#stats";
      window.scrollTo({ top: 0, behavior: "smooth" });
      return;
    }
    if (what === "go" && sel) {
      if (sel.kind !== el.dataset.kind) { toast("Compare players with players and teams with teams."); return; }
      setCompareSelection(null);
      location.hash = `#compare/${sel.kind === "team" ? "teams" : "players"}/${encodeURIComponent(sel.id)}/${encodeURIComponent(el.dataset.id)}`;
    }
  });

  function toast(message) {
    let box = document.getElementById("nbaToast");
    if (!box) {
      box = document.createElement("div");
      box.id = "nbaToast";
      box.className = "nba-toast";
      box.setAttribute("role", "status");
      box.setAttribute("aria-live", "polite");
      document.body.appendChild(box);
    }
    box.textContent = message;
    box.classList.add("is-on");
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => box.classList.remove("is-on"), 3200);
  }

  window.addEventListener("bluff:auth", () => { loadShots(); loadUnits(); });

  window.BluffNBA = {
    esc, logo, hex, headshot: headshotFor, officialHeadshot: headshot, fmt, pct, ordinal, isNum, getJSON, trophy, rankBadge, teamStyle, timeAgo, updatedNote,
    follows, loadFollows, isFollowing, setFollow, setNickname, setAlerts, followFor,
    units, height, weight, saveUnits, loadUnits, onUnits(fn) { units.listeners.add(fn); },
    shots, loadShots, uploadShot, revertShot, hasCustomShot, onShots(fn) { shots.listeners.add(fn); },
    compareSelection, setCompareSelection, compareButton, toast,
    onFollows(fn) { follows.listeners.add(fn); },
    forget(prefix) { [...memo.keys()].forEach((k) => { if (k.startsWith(prefix)) memo.delete(k); }); }
  };
})();
