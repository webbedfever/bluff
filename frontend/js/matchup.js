/* Bluff — NBA 2K Matchups (#matchup). Unlocked per account with a code in the Promo code box;
 * the server refuses every matchup request from an account without the unlock, so this page
 * only shows what the server allows.
 *
 * The draw itself happens on the server (backend/matchups.py, using matchmaking.py's teams and tiers).
 * Player photos: assets/2k-photos/<team-slug>/*.webp, listed in assets/2k-photos/manifest.json with
 * which way each player faces. Add photos there; nothing here needs to change. */
(function () {
  "use strict";

  const FEATURE = "2k_matchups";
  const root = document.getElementById("matchupRoot");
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
    try { st.photos = (await (await fetch("assets/2k-photos/manifest.json", { cache: "no-cache" })).json()).teams || {}; }
    catch (e) { st.photos = {}; }
    return st.photos;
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
    return { ...p, src: `assets/2k-photos/${slug}/${p.file}` };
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
      ? `<img class="mx-player" src="${esc(photo.src)}" alt="${esc(photo.player)}" decoding="async">`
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
    if (!a || !a.signedIn || !unlocked()) {
      root.innerHTML = `<h1 class="page-title">NBA 2K Matchups</h1>
        <div class="g-panel mx-locked">
          <svg class="icon icon--lg" aria-hidden="true"><use href="#i-lock"/></svg>
          <div><h2 class="g-panel__title">Locked</h2>
          <p class="acct-hint">2K Matchups is unlocked with a code. Got one? Enter it in <b>Promo codes</b>${a && a.signedIn ? "" : " after you log in"}.</p>
          <a class="btn btn--accent" href="${a && a.signedIn ? "#settings" : "#login"}">${a && a.signedIn ? "Enter a code" : "Log in"}</a></div>
        </div>`;
      return;
    }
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
  }

  /* ---------- The draw: like the command-line version, team one, then VS, then team two ---------- */
  async function roll() {
    if (st.rolling) return;
    st.rolling = true; st.error = ""; st.result = null; st.phase = "rolling"; st.ticker = [null, null];
    render();
    try {
      if (!st.teams) st.teams = (await auth().api("/api/matchups/teams")).teams;
      await loadPhotos();
      const res = await auth().api("/api/matchups/roll", { method: "POST", body: { balanced: st.balanced } });
      const photos = [pickPhoto(res.teams[0].slug, "left"), pickPhoto(res.teams[1].slug, "right")];
      const ready = preload(photos.map((p) => p && p.src));
      const spin = async (side, ms) => {                  // flick through teams, slowing down
        const end = Date.now() + ms;
        let step = 55;
        while (Date.now() < end) {
          st.ticker[side] = st.teams[Math.floor(Math.random() * st.teams.length)];
          render();
          await wait(step);
          step = Math.min(170, step * 1.09);
        }
      };
      await spin(0, 1100);
      st.result = { teams: [res.teams[0], null], photos };
      st.ticker = [res.teams[0], null];
      st.phase = "first";
      render();
      await spin(1, 900);
      await ready;
      st.result = { teams: res.teams, photos };
      st.phase = "revealed";
    } catch (e) {
      st.error = e.status === 403 ? "2K Matchups is locked on this account." : e.message;
      st.phase = "idle"; st.result = null; st.ticker = [null, null];
      if (e.status === 403 && auth() && auth().refresh) auth().refresh();
    }
    st.rolling = false;
    render();
  }

  if (root) {
    root.addEventListener("click", (e) => { if (e.target.closest("[data-mx=roll]")) roll(); });
    root.addEventListener("change", (e) => { if (e.target.matches("[data-mx=balanced]")) st.balanced = e.target.checked; });
  }

  // The Tools link appears only for accounts with the unlock.
  function nav() {
    const link = document.getElementById("navMatchup");
    if (link) link.hidden = !unlocked();
    const head = document.getElementById("navTools");
    if (head) head.hidden = !document.querySelector("[data-tool]:not([hidden])");
  }
  function onRoute() { nav(); render(); }
  window.addEventListener("hashchange", onRoute);
  window.addEventListener("bluff:auth", onRoute);
  window.addEventListener("bluff:account-changed", onRoute);
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", onRoute); else onRoute();
  window.BluffMatchups = { pickPhoto, lightOf, loadPhotos };
})();
