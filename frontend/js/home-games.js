/* Bluff — homepage game cards: the "Receive Updates" bell and the latest-plays panel.
 *
 * Both read from Bluff's own backend caches:
 *  - /api/games/<id>/recent-plays is built from the summary the server
 *    already refreshes every 7 seconds for live games (no provider requests);
 *  - /api/games/<id>/updates turns update emails on or off for one game.
 */
(function () {
  "use strict";

  const rail = document.getElementById("boardRail");
  const panel = document.getElementById("homePlays");
  if (!rail || !panel) return;

  const auth = () => window.BluffAuth;
  const API = () => (window.BluffAuth && window.BluffAuth.API_BASE) || "";
  const logo = (abbr) => `assets/logos/${(window.BluffTeamLogos || {})[abbr] || ""}`;
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  let following = new Set();
  let followLoaded = false;
  let selectedId = null;
  let plays = null;            // { status_state, available, plays }
  let seenIds = new Set();
  let pollTimer = null;
  let loading = false;

  const gameById = (id) => ((window.BluffGames && window.BluffGames.list) || []).find((g) => String(g.id) === String(id));

  /* ---------- Bell ---------- */
  async function loadFollowing() {
    const a = auth();
    if (!a || !a.signedIn) { following = new Set(); followLoaded = true; decorate(); return; }
    try {
      const data = await a.api("/api/game-updates");
      following = new Set(data.games || []);
    } catch (e) { /* keep what we had */ }
    followLoaded = true;
    decorate();
  }

  // All three labels sit in the same grid cell and only one is visible,
  // so the button keeps the same size whatever it says.
  function setBell(button, on) {
    button.setAttribute("aria-pressed", String(on));
    button.classList.toggle("is-on", on);
    button.setAttribute("aria-label", on ? "Updates on for this game. Turn off" : "Receive email updates for this game");
  }

  function flashBell(button, text) {
    button.querySelector('[data-bell-text="note"]').textContent = text;
    button.classList.add("is-note");
    clearTimeout(button._noteTimer);
    button._noteTimer = setTimeout(() => button.classList.remove("is-note"), 2600);
  }

  async function toggleBell(button) {
    const card = button.closest("[data-game-id]");
    const id = card && card.dataset.gameId;
    const a = auth();
    if (!id || !a) return;
    if (!a.signedIn) { a.requireLogin("#home"); return; }
    if (!a.verified) { flashBell(button, "Verify email"); return; }

    const on = !following.has(id);
    // Show the change right away; undo it if the server says no.
    if (on) following.add(id); else following.delete(id);
    setBell(button, on);
    if (on) {
      button.classList.remove("is-ringing");
      void button.offsetWidth;   // restart the sway
      button.classList.add("is-ringing");
      setTimeout(() => button.classList.remove("is-ringing"), 1100);
    }
    button.disabled = true;
    try {
      await a.api(`/api/games/${encodeURIComponent(id)}/updates`, { method: "PUT", body: { on } });
    } catch (e) {
      if (on) following.delete(id); else following.add(id);
      setBell(button, !on);
      flashBell(button, e.status === 409 ? "Game is over" : "Try again");
    } finally {
      button.disabled = false;
    }
  }

  /* ---------- Cards ---------- */
  function decorate() {
    rail.querySelectorAll("[data-game-id]").forEach((card) => {
      const game = gameById(card.dataset.gameId);
      const bell = card.querySelector("[data-bell]");
      const over = !game || game.status_state === "final" || game.postponed;
      if (bell) {
        bell.hidden = over;
        if (!over) setBell(bell, following.has(card.dataset.gameId));
      }
      const tag = card.querySelector('[data-field="special"]');
      const special = game && game.special && game.special.label;
      if (tag) {
        tag.hidden = !special;
        if (special && tag.textContent !== `* ${special}`) {
          tag.textContent = `* ${special}`;
          tag.title = special;
          tag.dataset.kind = game.special.kind || "";
        }
      }
      const selected = card.dataset.gameId === selectedId;
      card.classList.add("slot--clickable");
      card.classList.toggle("is-selected", selected);
      card.setAttribute("tabindex", "0");
      card.setAttribute("role", "button");
      card.setAttribute("aria-expanded", String(selected));
      card.setAttribute("aria-controls", "homePlays");
      if (game) card.setAttribute("aria-label", `${game.visitor_team} at ${game.home_team}. Show the latest plays.`);
    });

    // The selected game left the board (other day or filter): close the panel.
    if (selectedId && !rail.querySelector(`[data-game-id="${CSS.escape(selectedId)}"]`)) close();
    else if (selectedId) renderPanel();
  }

  function select(id) {
    if (selectedId === id) { close(); return; }
    selectedId = id;
    plays = null;
    seenIds = new Set();
    decorate();
    renderPanel();
    fetchPlays();
    clearInterval(pollTimer);
    pollTimer = setInterval(() => { if (!document.hidden) fetchPlays(); }, 7000);
  }

  function close() {
    selectedId = null;
    plays = null;
    clearInterval(pollTimer);
    pollTimer = null;
    panel.hidden = true;
    panel.innerHTML = "";
    rail.querySelectorAll(".is-selected").forEach((c) => { c.classList.remove("is-selected"); c.setAttribute("aria-expanded", "false"); });
  }

  async function fetchPlays() {
    const id = selectedId;
    const game = gameById(id);
    if (!id || loading) return;
    // Nothing to fetch before tipoff; a finished game only needs one load.
    if (game && game.status_state === "scheduled") { plays = { available: false, plays: [] }; renderPanel(); return; }
    if (game && game.status_state === "final" && plays && plays.available) return;
    loading = true;
    try {
      const r = await fetch(`${API()}/api/games/${encodeURIComponent(id)}/recent-plays?limit=5`, { cache: "no-store" });
      if (r.ok && id === selectedId) {
        plays = await r.json();
        renderPanel();
      }
    } catch (e) {
      /* keep the last plays on screen */
    } finally {
      loading = false;
    }
  }

  function statusLine(game) {
    if (!game) return "";
    if (game.status_state === "final") return "Final";
    if (game.status_state === "scheduled") {
      const t = new Date(game.scheduled_start);
      if (window.BluffTime && window.BluffTime.startingSoon(game.scheduled_start, game.status_state, game.postponed)) return window.BluffTime.LABEL;
      return isNaN(t) ? "Upcoming" : `Tipoff ${t.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}`;
    }
    const p = Number(game.period);
    const label = p > 4 ? (p === 5 ? "OT" : `OT${p - 4}`) : `Q${p}`;
    if (game.time === "Halftime") return "Halftime";
    if (game.time === "End of Period") return `End of ${label}`;
    return `${label} · ${game.time || ""}`;
  }

  function renderPanel() {
    const game = gameById(selectedId);
    if (!selectedId || !game) return;
    panel.hidden = false;
    const away = game.visitor_abbreviation;
    const home = game.home_abbreviation;
    const live = game.status_state === "in_progress";

    let body;
    if (!plays) {
      body = `<p class="hp-note">Loading plays…</p>`;
    } else if (!plays.available || !plays.plays.length) {
      body = `<p class="hp-note">${game.status_state === "scheduled"
        ? "Play-by-play starts at tipoff. Turn on the bell to get an email at each quarter."
        : game.status_state === "final" ? "The final play-by-play is loading. It appears within a minute of the final buzzer." : "Waiting for the first plays…"}</p>`;
    } else {
      body = `<ol class="hp-list">${plays.plays.map((p) => {
        const fresh = seenIds.size > 0 && !seenIds.has(p.id);
        const score = p.away_score != null && p.home_score != null ? `<span class="hp-score">${esc(away)} ${p.away_score}<i>–</i>${p.home_score} ${esc(home)}</span>` : "";
        const period = p.period > 4 ? (p.period === 5 ? "OT" : `OT${p.period - 4}`) : `Q${p.period}`;
        return `<li class="hp-play${p.scoring ? " is-scoring" : ""}${fresh ? " is-new" : ""}">
          <span class="hp-team">${p.team ? `<img src="${logo(p.team)}" alt="${esc(p.team)}">` : ""}</span>
          <span class="hp-text">${esc(p.text)}${p.scoring && p.points ? ` <b class="hp-pts">+${p.points}</b>` : ""}</span>
          <span class="hp-time">${period} ${esc(p.clock)}</span>
          ${score}
        </li>`;
      }).join("")}</ol>`;
      plays.plays.forEach((p) => seenIds.add(p.id));
    }

    panel.innerHTML = `
      <header class="hp-head">
        <div class="hp-title">
          <span class="hp-eyebrow">${live ? `<span class="live-indicator"><span class="live-indicator__dot"></span>LIVE</span>` : "Latest plays"}</span>
          <h2><img src="${logo(away)}" alt="">${esc(away)} <b>${Number(game.visitor_team_score) || 0}</b> <i>@</i> <b>${Number(game.home_team_score) || 0}</b> ${esc(home)}<img src="${logo(home)}" alt=""></h2>
          <span class="hp-status">${esc(statusLine(game))}</span>
        </div>
        <div class="hp-actions">
          <a class="btn btn--accent" href="#scores/${encodeURIComponent(selectedId)}">Full Scoreboard</a>
          <button class="hp-close" type="button" data-hp-close aria-label="Close latest plays">×</button>
        </div>
      </header>
      ${body}`;
  }

  /* ---------- Events ---------- */
  rail.addEventListener("click", (e) => {
    const bell = e.target.closest("[data-bell]");
    if (bell) { e.stopPropagation(); toggleBell(bell); return; }
    const card = e.target.closest("[data-game-id]");
    if (card) select(card.dataset.gameId);
  });
  rail.addEventListener("keydown", (e) => {
    if ((e.key === "Enter" || e.key === " ") && e.target.matches("[data-game-id]")) {
      e.preventDefault();
      select(e.target.dataset.gameId);
    }
  });
  panel.addEventListener("click", (e) => {
    if (e.target.closest("[data-hp-close]")) {
      const id = selectedId;
      close();
      const card = id && rail.querySelector(`[data-game-id="${CSS.escape(id)}"]`);
      if (card) card.focus();
    }
  });

  window.addEventListener("bluff:games-rendered", () => {
    decorate();
    // The scoreboard just refreshed: a finished game may now have its final plays.
    if (selectedId && plays && !plays.available) fetchPlays();
  });
  window.addEventListener("bluff:auth", () => {
    const a = auth();
    const key = a && a.user ? a.user.id : "";
    if (key !== loadFollowing.lastUser) { loadFollowing.lastUser = key; loadFollowing(); }
  });
  window.addEventListener("hashchange", () => {
    if ((location.hash || "#home").slice(1) !== "home") { clearInterval(pollTimer); pollTimer = null; }
    else if (selectedId && !pollTimer) {
      fetchPlays();
      pollTimer = setInterval(() => { if (!document.hidden) fetchPlays(); }, 7000);
    }
  });

  if (!followLoaded) loadFollowing();
})();
