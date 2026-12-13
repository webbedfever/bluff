/* Bluff — global search for teams and players.
 *
 * The browser downloads one small index (/api/search/index: 30 teams and
 * every rostered player) once per visit and searches it locally, so typing
 * never sends a request per keystroke. Your own player nicknames are
 * searchable too (only for you). Up to six suggestions are shown.
 */
(function () {
  "use strict";

  const box = document.getElementById("globalSearch");
  const input = document.getElementById("globalSearchInput");
  const list = document.getElementById("globalSearchList");
  if (!box || !input || !list) return;

  const N = () => window.BluffNBA;
  const API = () => (window.BluffAuth && window.BluffAuth.API_BASE) || "";
  const MAX = 6;
  const MIN_CHARS = 2;

  // Common ways people refer to teams, beyond city, name and abbreviation.
  const TEAM_ALIASES = {
    PHI: ["sixers"], CLE: ["cavs"], DAL: ["mavs"], MIN: ["wolves", "t-wolves", "twolves"], POR: ["blazers", "rip city"],
    GSW: ["dubs", "gs", "golden state"], NYK: ["ny", "knicks"], NOP: ["pels", "no", "nola"], SAS: ["sa"], OKC: ["okc"],
    LAL: ["la lakers"], LAC: ["la clippers", "clips"], UTA: ["utah"], WAS: ["wiz", "dc"], BKN: ["brooklyn"], MEM: ["grizz"],
  };

  let index = null;
  let loading = null;
  let items = [];
  let active = -1;
  let timer = null;

  function norm(s) {
    return String(s || "").normalize("NFKD").replace(/[̀-ͯ]/g, "").toLowerCase().replace(/[^a-z0-9 ]+/g, " ").replace(/\s+/g, " ").trim();
  }

  async function loadIndex() {
    if (index) return index;
    if (loading) return loading;
    loading = (async () => {
      let data = null;
      try {
        const cached = JSON.parse(sessionStorage.getItem("bluff_search_index_v2") || "null");
        if (cached && Date.now() - cached.at < 30 * 60000) data = cached.data;
      } catch (e) { /* storage unavailable */ }
      if (!data) {
        const r = await fetch(`${API()}/api/search/index`, { cache: "no-store" });
        if (!r.ok) throw new Error("index");
        data = await r.json();
        try { sessionStorage.setItem("bluff_search_index_v2", JSON.stringify({ at: Date.now(), data })); } catch (e) { /* full */ }
      }
      index = {
        teams: data.teams.map(([abbr, name, location, nickname]) => ({
          kind: "team", id: abbr, name, sub: "Team",
          keys: [abbr, name, nickname, location, ...(TEAM_ALIASES[abbr] || [])].map(norm),
        })),
        players: data.players.map(([id, name, team, pos, pop]) => ({
          kind: "player", id, name, team, pos, pop: Number(pop) || 0, sub: [team, pos].filter(Boolean).join(" · "), keys: [norm(name)],
        })),
      };
      return index;
    })().finally(() => { loading = null; });
    return loading;
  }

  function scoreKey(key, q) {
    if (!key) return 0;
    if (key === q) return 1000;
    if (key.startsWith(q)) return 800 - Math.min(100, key.length);
    const words = key.split(" ");
    if (words.some((w) => w.startsWith(q))) return 600 - Math.min(100, key.length);
    if (q.length >= 3 && key.includes(q)) return 300;
    // "lebron jam" style: every typed word starts some word of the name.
    const parts = q.split(" ");
    if (parts.length > 1 && parts.every((p) => words.some((w) => w.startsWith(p)))) return 550;
    return 0;
  }

  // Players: exact name > first/last name > start of the name > start of any word > anywhere,
  // then popularity (searches on Bluff and this season's scoring) as one factor, so "Luka"
  // lists Doncic before Garza while "Luka Garza" still finds Garza first.
  function playerScore(key, q) {
    if (!key) return 0;
    if (key === q) return 1000;
    const words = key.split(" ");
    if (words[words.length - 1] === q || (words.length > 2 && words.slice(1).join(" ") === q)) return 720;
    if (words[0] === q) return 700;
    if (key.startsWith(q)) return 650;
    if (words.some((w) => w.startsWith(q))) return 500;
    const parts = q.split(" ");
    if (parts.length > 1 && parts.every((p) => words.some((w) => w.startsWith(p)))) return 550;
    if (q.length >= 3 && key.includes(q)) return 250;
    return 0;
  }

  function search(raw) {
    const q = norm(raw);
    if (q.length < MIN_CHARS || !index) return [];
    const f = N() ? N().follows : { items: [], nicknames: {} };
    const followed = new Set(f.items.map((x) => `${x.kind}:${x.id}`));
    const nicknames = f.nicknames || {};
    const results = new Map();

    const consider = (entry, score, extra = {}) => {
      if (score <= 0) return;
      const key = `${entry.kind}:${entry.id}`;
      let s = score;
      if (followed.has(key)) s += 60;
      if (entry.kind === "team" && q.length <= 3) s += 20;
      if (entry.kind === "player") s += Math.min(100, entry.pop || 0) * 1.5;
      const prev = results.get(key);
      if (!prev || prev.score < s) results.set(key, { ...entry, ...extra, score: s });
    };

    index.teams.forEach((t) => consider(t, Math.max(...t.keys.map((k) => scoreKey(k, q)))));
    index.players.forEach((p) => consider(p, playerScore(p.keys[0], q)));
    // Your own nicknames point at the same player.
    Object.entries(nicknames).forEach(([id, nick]) => {
      const p = index.players.find((x) => x.id === id);
      const s = scoreKey(norm(nick), q);
      if (p && s) consider(p, s + 50, { nickname: nick });
    });
    return [...results.values()].sort((a, b) => b.score - a.score || a.name.length - b.name.length || a.name.localeCompare(b.name)).slice(0, MAX);
  }

  function render() {
    const nba = N();
    const esc = nba ? nba.esc : (s) => s;
    if (!items.length) {
      const q = norm(input.value);
      if (q && q.length < MIN_CHARS) {
        list.innerHTML = `<li class="search__hint" role="presentation">Keep typing…</li>`;
      } else if (q) {
        list.innerHTML = `<li class="search__hint" role="presentation">${index ? "No teams or players match." : "Loading…"}</li>`;
      } else {
        list.innerHTML = "";
      }
      list.hidden = !q;
      input.setAttribute("aria-expanded", String(!list.hidden));
      return;
    }
    list.innerHTML = items.map((it, i) => {
      const pic = it.kind === "team"
        ? `<img class="search__logo" src="${nba.logo(it.id)}" alt="">`
        : `<span class="search__shot"><img src="${nba.headshot(it.id)}" alt="" loading="lazy" onerror="this.remove()"></span>`;
      const title = it.nickname ? `${esc(it.nickname)} <small class="search__nick">(${esc(it.name)})</small>` : esc(it.name);
      return `<li id="gs-opt-${i}" class="search__item${i === active ? " is-active" : ""}" role="option" aria-selected="${i === active}" data-i="${i}">
        ${pic}<span class="search__text"><b>${title}</b><small>${it.kind === "team" ? "Team" : esc(it.sub)}${it.nickname ? " · your nickname" : ""}</small></span></li>`;
    }).join("");
    list.hidden = false;
    input.setAttribute("aria-expanded", "true");
    input.setAttribute("aria-activedescendant", active >= 0 ? `gs-opt-${active}` : "");
  }

  async function update() {
    const q = input.value;
    if (norm(q).length >= MIN_CHARS) {
      try { await loadIndex(); } catch (e) { /* shown as no results */ }
    }
    if (q !== input.value) return;   // the person kept typing
    items = search(q);
    active = items.length ? 0 : -1;
    render();
  }

  function choose(it) {
    if (!it) return;
    close();
    input.value = "";
    input.blur();
    try {
      fetch(`${API()}/api/search/click`, { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ kind: it.kind, target_id: String(it.id) }), keepalive: true });
    } catch (e) { /* popularity is best-effort */ }
    location.hash = it.kind === "team" ? `#teams/${encodeURIComponent(it.id)}` : `#players/${encodeURIComponent(it.id)}`;
  }

  function close() {
    items = [];
    active = -1;
    list.hidden = true;
    list.innerHTML = "";
    input.setAttribute("aria-expanded", "false");
  }

  input.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(update, 90);   // debounce: searching is local, this just avoids flicker
  });
  input.addEventListener("focus", () => { loadIndex().catch(() => {}); if (input.value) update(); });
  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" && items.length) { e.preventDefault(); active = (active + 1) % items.length; render(); }
    else if (e.key === "ArrowUp" && items.length) { e.preventDefault(); active = (active - 1 + items.length) % items.length; render(); }
    else if (e.key === "Enter") { e.preventDefault(); choose(items[active >= 0 ? active : 0]); }
    else if (e.key === "Escape") { close(); input.blur(); }
  });
  list.addEventListener("mousedown", (e) => {
    const li = e.target.closest("[data-i]");
    if (li) { e.preventDefault(); choose(items[Number(li.dataset.i)]); }
  });
  document.addEventListener("click", (e) => { if (!box.contains(e.target)) close(); });
  document.addEventListener("keydown", (e) => {
    if (e.key === "/" && !/input|textarea|select/i.test(document.activeElement.tagName) && !document.activeElement.isContentEditable) {
      e.preventDefault();
      input.focus();
    }
  });

  // Phones: the search box is a button until it's opened across the top bar.
  const closeBtn = document.getElementById("globalSearchClose");
  const compact = () => window.matchMedia("(max-width: 760px)").matches;
  function openBar() {
    if (box.classList.contains("is-open")) return;
    box.classList.add("is-open");
    input.focus({ preventScroll: true });
  }
  function closeBar() {
    box.classList.remove("is-open");
    close();
    input.value = "";
    input.blur();
  }
  box.addEventListener("click", (e) => {
    if (e.target.closest("#globalSearchClose, #globalSearchList")) return;
    if (compact()) openBar();
  });
  input.addEventListener("focus", () => { if (compact()) box.classList.add("is-open"); });
  if (closeBtn) closeBtn.addEventListener("click", (e) => { e.preventDefault(); closeBar(); });
  input.addEventListener("keydown", (e) => { if (e.key === "Escape" && compact()) closeBar(); });
  document.addEventListener("click", (e) => { if (compact() && !box.contains(e.target) && !input.value) box.classList.remove("is-open"); });
  window.addEventListener("hashchange", () => { if (box.classList.contains("is-open")) closeBar(); });
  window.matchMedia("(max-width: 760px)").addEventListener("change", (m) => { if (!m.matches) box.classList.remove("is-open"); });

  window.BluffSearch = { search: (q) => { items = search(q); return items; }, loadIndex };
})();
