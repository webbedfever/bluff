/* Bluff — Top Stories (home), every story (#stories) and one story (#stories/<slug>).
 *
 * Everything here comes from Bluff's own backend: stories the Content Studio published to X.
 * Drafts, rejected, failed, archived and expired stories are never returned by /api/stories.
 * Posts on X are text only. On the website a story shows its graphic (js/story-art.js) when it has one,
 * otherwise the post text; older stories keep the poster that was posted with them.
 * Admins also get Pin / Unpin / Delete on a story's page (the backend checks they are admins).
 */
(function () {
  "use strict";

  const API = () => (window.BluffAuth && window.BluffAuth.API_BASE) || "";
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const when = (iso) => {
    const t = Date.parse(iso);
    if (Number.isNaN(t)) return "";
    const mins = Math.round((Date.now() - t) / 60000);
    if (mins < 60) return `${Math.max(1, mins)}m ago`;
    if (mins < 1440) return `${Math.round(mins / 60)}h ago`;
    return new Date(t).toLocaleDateString([], { month: "short", day: "numeric", year: new Date(t).getFullYear() === new Date().getFullYear() ? undefined : "numeric" });
  };
  const full = (iso) => { const t = Date.parse(iso); return Number.isNaN(t) ? "" : new Date(t).toLocaleString([], { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }); };
  const link = (s) => `#stories/${encodeURIComponent(s.slug)}`;
  // Older stories have the poster that went out with them; newer posts are text only, so the post itself is shown.
  const art = (s) => (s.art && window.BluffStoryArt ? window.BluffStoryArt.html(s.art) : "");
  const img = (s, cls = "") => s.poster ? `<img class="${cls}" src="${esc(API() + s.poster)}" alt="${esc(s.headline)}" loading="lazy" decoding="async">`
    : art(s) || (s.post_text ? `<span class="post-card" aria-hidden="true">${esc(s.post_text)}</span>` : "");
  const tag = (s) => (s.pinned ? `<span class="story-tag--pin">Pinned</span> · ` : "");
  const isAdmin = () => !!(window.BluffAuth && window.BluffAuth.user && window.BluffAuth.user.is_admin);
  const who = (s) => [...(s.players || []).map((p) => p.name), ...(s.teams || [])].slice(0, 3).join(" · ");

  async function getJSON(path) {
    const r = await fetch(API() + path, { cache: "no-store" });
    if (!r.ok) { const e = new Error(r.status === 404 ? "This story isn't available." : "Stories couldn't be loaded right now."); e.status = r.status; throw e; }
    return r.json();
  }

  /* ---------- Home: Top Stories ---------- */
  const home = { stories: null, at: 0 };

  async function loadHome(force = false) {
    if (!force && home.stories && Date.now() - home.at < 60000) { renderHome(); return; }
    // The homepage shows at most home_limit stories (set in the Content Studio); #stories has all of them.
    try { home.stories = (await getJSON("/api/stories?home=true")).stories; home.at = Date.now(); }
    catch (e) { /* keep the placeholder: the homepage never breaks if stories can't load */ return; }
    renderHome();
  }

  function renderHome() {
    const block = document.querySelector(".block--stories");
    if (!block || !home.stories) return;
    const head = block.querySelector(".block__head .text-link");
    if (head) { head.textContent = "All stories"; head.setAttribute("href", "#stories"); }
    const note = block.querySelector(".block__note");
    const list = block.querySelector(".headlines");
    if (!home.stories.length) {
      if (note) note.textContent = "Stories from the Bluff Sportsroom appear here once they're published.";
      return;
    }
    const [lead, ...rest] = home.stories;
    const current = block.querySelector(".feature");
    current.outerHTML = `<article class="feature feature--story${lead.pinned ? " feature--pinned" : ""}">
      <a class="feature__media feature__media--poster" href="${link(lead)}">${img(lead)}</a>
      <div class="feature__body">
        <span class="story-tag">${tag(lead)}${esc(lead.category)}</span>
        <h3 class="feature__title"><a href="${link(lead)}">${esc(lead.headline)}</a></h3>
        <p class="feature__excerpt">${esc(lead.excerpt)}</p>
        <span class="story-meta">${esc(who(lead))}${who(lead) ? " · " : ""}<time datetime="${esc(lead.published_at)}">${esc(when(lead.published_at))}</time></span>
      </div></article>`;
    list.setAttribute("aria-label", "More stories");
    list.innerHTML = rest.length ? rest.map((s) => `<li class="headline headline--story"><a class="headline__link" href="${link(s)}">
        <span class="headline__thumb headline__thumb--poster">${img(s)}</span>
        <span class="headline__text"><b>${esc(s.headline)}</b><small>${esc(s.category)} · <time datetime="${esc(s.published_at)}">${esc(when(s.published_at))}</time></small></span></a></li>`).join("")
      : "";
    if (note) note.remove();
  }

  /* ---------- #stories and #stories/<slug> ---------- */
  const root = document.getElementById("storiesRoot");
  const page = { list: [], more: false, loading: false, slug: null, story: null, error: "" };

  async function loadList(more = false) {
    if (page.loading) return;
    page.loading = true;
    try {
      const data = await getJSON(`/api/stories?limit=12&offset=${more ? page.list.length : 0}`);
      page.list = more ? page.list.concat(data.stories) : data.stories;
      page.more = data.more; page.error = "";
    } catch (e) { page.error = e.message; }
    page.loading = false;
    render();
  }

  async function loadStory(slug) {
    page.story = null; page.error = "";
    render();
    try { page.story = await getJSON(`/api/stories/${encodeURIComponent(slug)}`); }
    catch (e) { page.error = e.message; }
    render();
  }

  function cardHTML(s) {
    return `<li class="st-card"><a href="${link(s)}">
      <span class="st-card__img">${img(s)}</span>
      <span class="st-card__body"><span class="story-tag">${tag(s)}${esc(s.category)}</span>
        <b>${esc(s.headline)}</b><small>${esc(who(s))}${who(s) ? " · " : ""}${esc(when(s.published_at))}</small></span></a></li>`;
  }

  function refLinks(s) {
    const players = (s.players || []).map((p) => `<a class="st-ref" href="#players/${encodeURIComponent(p.id)}">${esc(p.name)}</a>`);
    const teams = (s.teams || []).map((t) => `<a class="st-ref" href="#teams/${encodeURIComponent(t)}">${esc(t)}</a>`);
    return [...players, ...teams].join("");
  }

  function storyHTML(s) {
    const stats = (s.stats || []).map((r) => `<tr><th scope="row">${esc(r.label)}</th><td>${esc(r.value)}</td></tr>`).join("");
    return `<a class="g-back" href="#stories">‹ All stories</a>
      ${isAdmin() ? adminHTML(s) : ""}
      <article class="st-page">
        <header class="st-page__head">
          <span class="story-tag">${esc(s.category)}${s.data_state === "live" ? " · Live" : ""}</span>
          <h1 class="st-page__title">${esc(s.headline)}</h1>
          <p class="story-meta"><time datetime="${esc(s.published_at)}">${esc(full(s.published_at))}</time>${s.archived ? " · Archived" : ""}</p>
        </header>
        ${s.poster ? `<figure class="st-page__poster">${img(s)}${s.photo_credit ? `<figcaption>Photo: ${esc(s.photo_credit)}</figcaption>` : ""}</figure>`
          : `${art(s) ? `<figure class="st-page__art">${art(s)}</figure>` : ""}${s.post_text ? `<figure class="st-page__post"><figcaption>The post on X</figcaption><p>${esc(s.post_text)}</p></figure>` : ""}`}
        <div class="st-page__grid">
          <div>
            <p class="st-page__desc">${esc(s.description)}</p>
            ${refLinks(s) ? `<div class="st-refs">${refLinks(s)}</div>` : ""}
            ${s.x_url ? `<a class="btn btn--ghost st-x" href="${esc(s.x_url)}" target="_blank" rel="noopener noreferrer"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M17.8 3H21l-7 8 8.2 10h-6.4l-5-6.1L5 21H1.8l7.5-8.6L1.4 3h6.6l4.5 5.6L17.8 3Zm-1.1 16.1h1.8L7.4 4.8H5.5l11.2 14.3Z"/></svg>View the post on X</a>` : ""}
          </div>
          ${stats ? `<aside class="g-panel st-stats"><h2 class="g-panel__title">The numbers</h2><table>${stats}</table>
            ${s.game_id ? `<a class="g-linkbtn" href="#scores/${encodeURIComponent(s.game_id)}">Box score and plays</a>` : ""}</aside>` : ""}
        </div>
        ${(s.related || []).length ? `<section class="st-related"><h2 class="block__title">More stories</h2><ul class="st-grid">${s.related.map(cardHTML).join("")}</ul></section>` : ""}
      </article>`;
  }

  /* ---------- Admin: pin, unpin, delete (checked again by the backend) ---------- */
  const admin = { confirming: false, busy: false, note: "" };

  function adminHTML(s) {
    return `<div class="st-admin" data-st-admin>
      <span class="st-admin__label">Admin${s.pinned ? " · This is the pinned Top Story" : ""}</span>
      ${s.pinned ? `<button class="btn btn--ghost btn--sm" type="button" data-st-act="unfeature" ${admin.busy ? "disabled" : ""}>Unpin</button>`
        : `<button class="btn btn--ghost btn--sm" type="button" data-st-act="feature" ${admin.busy ? "disabled" : ""}>Pin as Top Story</button>`}
      <button class="btn btn--ghost btn--sm" type="button" data-st-act="ask-delete" ${admin.busy || admin.confirming ? "disabled" : ""}>Delete story</button>
      ${admin.confirming ? `<div class="st-admin__confirm" role="alert">Delete this story from Bluff for good? It leaves Top Stories, the Stories page and its own page. Its X post stays on X.
        <button class="btn btn--danger btn--sm" type="button" data-st-act="delete">Yes, delete it</button>
        <button class="btn btn--ghost btn--sm" type="button" data-st-act="cancel">Cancel</button></div>` : ""}
      ${admin.note ? `<span class="acct-hint">${esc(admin.note)}</span>` : ""}
    </div>`;
  }

  async function adminAct(what) {
    const s = page.story;
    if (!s || !window.BluffAuth) return;
    if (what === "ask-delete" || what === "cancel") { admin.confirming = what === "ask-delete"; render(); return; }
    admin.busy = true; admin.note = ""; render();
    try {
      if (what === "delete") {
        await window.BluffAuth.api(`/api/studio/stories/${s.id}?confirm=true`, { method: "DELETE" });
        home.stories = null; admin.confirming = false;
        location.hash = "#stories";
      } else {
        await window.BluffAuth.api(`/api/studio/stories/${s.id}/decision`, { method: "POST", body: { action: what } });
        home.stories = null;
        admin.note = what === "feature" ? "Pinned: it now leads Top Stories (any other pin was replaced)." : "Unpinned.";
        page.story = await getJSON(`/api/stories/${encodeURIComponent(page.slug)}`);
      }
    } catch (e) { admin.note = e.message || "That didn't work."; }
    admin.busy = false; render();
  }

  function render() {
    if (!root) return;
    if (page.slug) {
      root.innerHTML = page.error ? `<a class="g-back" href="#stories">‹ All stories</a><p class="nba-note">${esc(page.error)}</p>`
        : page.story ? storyHTML(page.story) : `<p class="nba-note">Loading story…</p>`;
      if (page.story) document.title = `${page.story.headline} — Bluff`;
      return;
    }
    root.innerHTML = `<h1 class="page-title">Stories</h1>
      <p class="page-lede">Performances, results and nights worth talking about, from the Bluff Sportsroom.</p>
      ${page.error ? `<p class="nba-note">${esc(page.error)}</p>` : !page.list.length ? `<p class="nba-note">${page.loading ? "Loading…" : "No stories yet."}</p>`
        : `<ul class="st-grid">${page.list.map(cardHTML).join("")}</ul>`}
      ${page.more ? `<div class="btn-row"><button class="btn btn--ghost" type="button" data-st-more ${page.loading ? "disabled" : ""}>See more</button></div>` : ""}`;
  }

  if (root) root.addEventListener("click", (e) => {
    if (e.target.closest("[data-st-more]")) loadList(true);
    const act = e.target.closest("[data-st-act]");
    if (act) adminAct(act.dataset.stAct);
  });

  function onRoute() {
    const [section, slug] = (location.hash || "#home").slice(1).split("/");
    if (section === "stories") {
      page.slug = slug ? decodeURIComponent(slug) : null;
      admin.confirming = false; admin.note = "";
      if (page.slug) loadStory(page.slug); else { render(); loadList(); }
    } else if (section === "home" || section === "") loadHome();
  }

  window.addEventListener("hashchange", onRoute);
  // New stories show up on the open homepage without a refresh.
  setInterval(() => { const h = (location.hash || "#home").slice(1); if (!document.hidden && (h === "home" || h === "")) loadHome(true); }, 120000);
  onRoute();
  if (!(location.hash || "").startsWith("#stories")) loadHome();

  window.BluffStories = { loadHome };
})();
