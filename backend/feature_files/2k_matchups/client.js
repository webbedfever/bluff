/* Bluff — NBA 2K Matchups (#matchup). Private: served by the API only to accounts that unlocked it
 * (backend/matchups.py); js/features.js loads it. This script adds its own Tools link and page,
 * and removes them again if the account signs out.
 *
 * The draw happens on the server (matchups.py, using matchmaking.py's teams and tiers).
 * Player photos: backend/feature_files/2k_matchups/photos/<team-slug>/*.webp, listed in
 * photos/manifest.json with which way each player faces. They're fetched with the account's
 * session, so they are never public either. */
(function () {
  "use strict";

  const FEATURE = "2k_matchups";
  let root = null;
  const auth = () => window.BluffAuth;
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const unlocked = () => { const a = auth(); return Boolean(a && a.user && (a.user.features || []).includes(FEATURE)); };
  const st = { teams: null, photos: null, result: null, rolling: false, balanced: false, error: "", phase: "idle", ticker: [null, null] };
  const reduceMotion = () => window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const wait = (ms) => new Promise((r) => setTimeout(r, reduceMotion() ? Math.min(ms, 120) : ms));

  /* ---------- Colors: each side lit by its team, never washing the screen out ---------- */
  function hexToRgb(hex) {
    const h = String(hex || "").replace("#", "");
    if (!/^[0-9a-f]{6}$/i.test(h)) return [196, 206, 212];
    return [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16));
  }
  function vivid([r, g, b]) {                       // saturation x brightness: how much a color "glows"
    const max = Math.max(r, g, b), min = Math.min(r, g, b);
    return max === 0 ? 0 : ((max - min) / max) * (max / 255);
  }
  // The light color for a side: the team's more vivid color, or a cool silver for black/white teams.
  function lightOf(team) {
    const c = [hexToRgb(team.color), hexToRgb(team.alt_color)].sort((a, b) => vivid(b) - vivid(a))[0];
    const rgb = vivid(c) < 0.12 ? [196, 206, 212] : c;
    const max = Math.max(...rgb);                   // keep it from blowing out: cap the brightest channel
    return max > 235 ? rgb.map((v) => Math.round(v * 0.85)) : rgb;
  }
  const rgba = (rgb, a) => `rgba(${rgb[0]}, ${rgb[1]}, ${rgb[2]}, ${a})`;

  /* ---------- Player photos ---------- */
  async function loadPhotos() {
    if (st.photos) return st.photos;
    try { const d = await auth().api("/api/matchups/photos"); st.photos = d.teams || {}; st.photoVersion = d.version || 1; }
    catch (e) { st.photos = {}; }
    return st.photos;
  }
  // Photos need the session, so they're fetched and shown from memory (blob: URLs), kept for the visit.
  const blobs = new Map();
  function photoURL(path) {
    if (!blobs.has(path)) {
      const a = auth();
      blobs.set(path, fetch(`${a.API_BASE}${path}`, { headers: { Authorization: `Bearer ${a.token}` } })
        .then((res) => (res.ok ? res.blob() : Promise.reject(new Error(String(res.status)))))
        .then((b) => URL.createObjectURL(b))
        .catch((e) => { blobs.delete(path); return null; }));
    }
    return blobs.get(path);
  }
  // One of the team's photos, at random among those that face the middle (or straight ahead);
  // only if none do, any of them. Photos are never mirrored: jersey lettering would read backwards.
  function pickPhoto(slug, side) {
    const all = (st.photos && st.photos[slug]) || [];
    if (!all.length) return null;
    const outward = side === "left" ? "left" : "right";
    const good = all.filter((p) => p.faces !== outward);
    const pool = good.length ? good : all;
    const p = pool[Math.floor(Math.random() * pool.length)];
    return { ...p, path: `/api/matchups/photos/${slug}/${p.file}?v=${st.photoVersion || 1}` };
  }
  function preload(srcs, timeout = 1600) {
    return Promise.race([
      Promise.all(srcs.filter(Boolean).map((src) => new Promise((res) => { const i = new Image(); i.onload = i.onerror = () => res(); i.src = src; }))),
      wait(timeout),
    ]);
  }

  /* ---------- Rendering ---------- */
  function sideHTML(side, team, photo, phase) {
    if (!team) {
      return `<div class="mx-side mx-side--${side} is-empty"><div class="mx-side__light"></div>
        <div class="mx-side__ph"><span class="mx-q">?</span></div></div>`;
    }
    const light = lightOf(team);
    const base = hexToRgb(team.color);
    const style = `--mx-light:${rgba(light, 0.85)};--mx-light-soft:${rgba(light, 0.32)};--mx-base:${rgba(base, 0.55)}`;
    const shown = phase === "revealed";
    const player = photo
      ? `<img class="mx-player${photo.framing === "original" ? " mx-player--original" : ""}" src="${esc(photo.src)}" alt="${esc(photo.player)}" decoding="async">`
      : `<img class="mx-player mx-player--logo" src="assets/logos/${esc(team.slug)}.svg" alt="${esc(team.name)} logo">`;
    return `<div class="mx-side mx-side--${side}${shown ? " is-shown" : ""}${phase === "rolling" ? " is-rolling" : ""}" style="${style}" data-team="${esc(team.slug)}">
        <div class="mx-side__light"></div>
        <img class="mx-logo" src="assets/logos/${esc(team.slug)}.svg" alt="" aria-hidden="true">
        ${shown ? `<div class="mx-side__ph">${player}</div>` : ""}
        <div class="mx-plate">
          <span class="mx-tier mx-tier--${esc(team.tier.toLowerCase())}">${esc(team.tier)}</span>
          <b class="mx-name">${esc(team.name)}</b>
          ${shown && photo ? `<small class="mx-who">${esc(photo.player)}</small>` : ""}
        </div>
      </div>`;
  }

  function stageHTML() {
    const r = st.result;
    const [a, b] = r ? r.teams : st.ticker;
    const pa = r && st.phase === "revealed" ? r.photos[0] : null;
    const pb = r && st.phase === "revealed" ? r.photos[1] : null;
    const phaseA = r && st.phase !== "rolling" ? "revealed" : a ? "rolling" : "idle";
    const phaseB = r && st.phase === "revealed" ? "revealed" : b ? "rolling" : "idle";
    return `<div class="mx-stage${st.phase === "revealed" ? " is-revealed" : ""}" aria-live="polite">
        <div class="mx-floor" aria-hidden="true"></div>
        ${sideHTML("left", a, pa, st.phase === "revealed" ? "revealed" : phaseA)}
        ${sideHTML("right", b, pb, phaseB)}
        <div class="mx-vs" aria-hidden="true"><span>VS</span></div>
        ${st.phase === "revealed" && r ? `<p class="visually-hidden">${esc(r.teams[0].name)} (${esc(r.teams[0].tier)}) versus ${esc(r.teams[1].name)} (${esc(r.teams[1].tier)})</p>` : ""}
      </div>`;
  }

  function render() {
    if (!root || ((location.hash || "").slice(1).split(/[/?]/)[0] !== "matchup")) return;
    const a = auth();
    if (!a || !a.signedIn || !unlocked()) return;
    root.innerHTML = `
      <div class="mx-head">
        <div><h1 class="page-title">NBA 2K Matchups</h1>
          <p class="page-lede">Draw two teams for your next NBA 2K game.</p></div>
        <div class="mx-controls">
          <label class="mx-toggle"><input type="checkbox" data-mx="balanced" ${st.balanced ? "checked" : ""} ${st.rolling ? "disabled" : ""}>
            <span>Same tier</span></label>
          <button class="btn btn--accent mx-roll" type="button" data-mx="roll" ${st.rolling ? "disabled" : ""}>
            <svg class="icon" aria-hidden="true"><use href="#i-shuffle"/></svg>${st.rolling ? "Rolling…" : st.result ? "Roll again" : "Roll matchup"}</button>
        </div>
      </div>
      ${stageHTML()}
      ${st.error ? `<p class="form-error" role="alert">${esc(st.error)}</p>` : ""}
      <p class="acct-hint mx-note">Tiers: Good, Mid and Bad, by full rosters. "Same tier" draws two teams from one tier.</p>`;
    fitNames();
  }


  /* ---------- The draw: like the command-line version, team one, then VS, then team two ---------- */
  // Long team names ("Minnesota Timberwolves" on a phone) shrink until every word fits its half.
  function fitName(el) {
    el.style.fontSize = "";
    let size = parseFloat(getComputedStyle(el).fontSize);
    while (size > 12 && el.scrollWidth > el.clientWidth + 1) {
      size -= 1;
      el.style.fontSize = `${size}px`;
    }
  }
  function fitNames() { root.querySelectorAll(".mx-name").forEach(fitName); }
  window.addEventListener("resize", () => { if (root) fitNames(); });

  // The spin changes one side in place: same elements, new colors, logo and name. Rebuilding the whole
  // arena on every tick (as before) made each logo a fresh image that had to decode and fade in again,
  // which is what made the logos jitter.
  const logoURL = (team) => `assets/logos/${team.slug}.svg`;
  function paintSide(i, team) {
    const el = root && root.querySelectorAll(".mx-side")[i];
    if (!el || !team) return;
    if (!el.querySelector(".mx-logo")) {                    // the "?" placeholder: build this side once
      el.outerHTML = sideHTML(i ? "right" : "left", team, null, "rolling");
      fitName(root.querySelectorAll(".mx-side")[i].querySelector(".mx-name"));
      return;
    }
    const light = lightOf(team), base = hexToRgb(team.color);
    el.style.setProperty("--mx-light", rgba(light, 0.85));
    el.style.setProperty("--mx-light-soft", rgba(light, 0.32));
    el.style.setProperty("--mx-base", rgba(base, 0.55));
    el.dataset.team = team.slug;
    el.querySelector(".mx-logo").src = logoURL(team);
    const tier = el.querySelector(".mx-tier");
    tier.className = `mx-tier mx-tier--${team.tier.toLowerCase()}`;
    tier.textContent = team.tier;
    const name = el.querySelector(".mx-name");
    name.textContent = team.name;
    fitName(name);
  }
  const logos = new Map();
  function preloadLogos(teams) {                            // decoded once, so swapping them is instant
    return Promise.all(teams.map((t) => {
      if (!logos.has(t.slug)) {
        const img = new Image();
        img.src = logoURL(t);
        logos.set(t.slug, (img.decode ? img.decode() : Promise.resolve()).catch(() => null).then(() => img));
      }
      return logos.get(t.slug);
    }));
  }

  async function roll() {
    if (st.rolling) return;
    st.rolling = true; st.error = ""; st.result = null; st.phase = "rolling"; st.ticker = [null, null];
    render();
    try {
      if (!st.teams) st.teams = (await auth().api("/api/matchups/teams")).teams;
      await Promise.all([loadPhotos(), preloadLogos(st.teams)]);
      const res = await auth().api("/api/matchups/roll", { method: "POST", body: { balanced: st.balanced } });
      const photos = [pickPhoto(res.teams[0].slug, "left"), pickPhoto(res.teams[1].slug, "right")];
      const ready = Promise.all(photos.map(async (p) => {               // fetch, then decode, both in the spin's time
        if (!p) return;
        p.src = await photoURL(p.path);
        if (p.src) await preload([p.src]); else photos[photos.indexOf(p)] = null;
      }));
      const spin = async (side, ms) => {                  // flick through teams, slowing down
        const end = Date.now() + ms;
        let step = 55;
        while (Date.now() < end) {
          st.ticker[side] = st.teams[Math.floor(Math.random() * st.teams.length)];
          paintSide(side, st.ticker[side]);
          await wait(step);
          step = Math.min(170, step * 1.09);
        }
      };
      await spin(0, 1100);
      st.result = { teams: [res.teams[0], null], photos };
      st.ticker = [res.teams[0], null];
      st.phase = "first";
      paintSide(0, res.teams[0]);
      root.querySelectorAll(".mx-side")[0].classList.remove("is-rolling");
      await spin(1, 900);
      await Promise.race([ready, wait(2500)]);
      st.result = { teams: res.teams, photos: photos.map((p) => (p && p.src ? p : null)) };
      st.phase = "revealed";
    } catch (e) {
      st.error = e.message;
      st.phase = "idle"; st.result = null; st.ticker = [null, null];
      if (e.status === 404 && auth() && auth().refresh) auth().refresh();
    }
    st.rolling = false;
    render();
  }

  /* ---------- Its own Tools link and page, only while this account has it ---------- */
  function mount() {
    if (document.getElementById("navMatchup")) return;
    const nav = document.querySelector(".sidebar .nav") || document.querySelector("nav.nav");
    if (nav) nav.insertAdjacentHTML("beforeend", `<p class="nav__group" id="navTools">Tools</p>
        <a class="nav__item" href="#matchup" data-route="matchup" id="navMatchup">
          <svg class="icon"><use href="#i-shuffle"/></svg><span>2K Matchups</span></a>`);
    const tabbar = document.querySelector(".tabbar");     // phones: at the end of the bottom bar
    if (tabbar) tabbar.insertAdjacentHTML("beforeend", `<a class="tabbar__item" href="#matchup" data-route="matchup" id="tabMatchup">
          <svg class="icon"><use href="#i-shuffle"/></svg><span>2K</span></a>`);
    const main = document.getElementById("main");
    const anchor = main && main.querySelector('[data-view="notfound"]');
    const section = document.createElement("section");
    section.className = "view view--matchup"; section.dataset.view = "matchup"; section.hidden = true;
    section.innerHTML = `<div id="matchupRoot"></div>`;
    if (anchor) anchor.before(section); else if (main) main.appendChild(section);
    root = section.firstElementChild;
    root.addEventListener("click", (e) => { if (e.target.closest("[data-mx=roll]")) roll(); });
    root.addEventListener("change", (e) => { if (e.target.matches("[data-mx=balanced]")) st.balanced = e.target.checked; });
    if (window.BluffRoutes) window.BluffRoutes.add("matchup", "2K Matchups");
  }
  function unmount() {
    ["navTools", "navMatchup", "tabMatchup"].forEach((id) => { const el = document.getElementById(id); if (el) el.remove(); });
    const view = document.querySelector('[data-view="matchup"]');
    if (view) view.remove();
    root = null;
    blobs.forEach((p) => p.then((u) => u && URL.revokeObjectURL(u)));
    blobs.clear(); st.photos = null; st.teams = null; st.result = null; st.phase = "idle";
    if (window.BluffRoutes) window.BluffRoutes.remove("matchup");
  }
  function onRoute() {
    if (unlocked()) { mount(); render(); } else unmount();
  }
  window.addEventListener("hashchange", onRoute);
  window.addEventListener("bluff:auth", onRoute);
  window.addEventListener("bluff:account-changed", onRoute);
  onRoute();
  window.BluffMatchups = { pickPhoto, lightOf, loadPhotos };
})();
