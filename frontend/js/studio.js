/* Bluff — Content Studio (#studio, #studio/<id>), admins only.
 *
 * Review what the Sportsroom drafted, edit it, approve it, publish it to X, and manage
 * what's live in Top Stories. Every rule is enforced by the server; this page just asks.
 * Nothing is ever published without pressing Publish to X and confirming.
 */
(function () {
  "use strict";

  const root = document.getElementById("studioRoot");
  if (!root) return;
  const auth = () => window.BluffAuth;
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const ago = (iso) => { const t = Date.parse(iso); if (Number.isNaN(t)) return ""; const m = Math.round((Date.now() - t) / 60000);
    return m < 60 ? `${Math.max(1, m)}m ago` : m < 1440 ? `${Math.round(m / 60)}h ago` : new Date(t).toLocaleDateString([], { month: "short", day: "numeric" }); };
  const xLen = (text) => [...text].reduce((n, ch) => n + (ch.codePointAt(0) > 0x10ff ? 2 : 1), 0);

  const TABS = [["draft", "Pending"], ["approved", "Approved"], ["published", "Published"], ["failed", "Failed"],
    ["rejected", "Rejected"], ["archived", "Archived"], ["events", "Detected"], ["news", "News"], ["photos", "Photos"]];
  const KIND = { triple_double: "Triple-double", scoring: "Scoring", breakout: "Breakout", efficient: "Efficiency", big_double: "Double-double",
    comeback: "Comeback", streak: "Streak", blowout: "Blowout", offense: "Offense", defense: "Defense", night: "Nightly leaders", manual: "Manual",
    stretch: "Multi-game", injury: "Injury", return: "Return", roster_move: "Roster move", news_transaction: "Trade (news)",
    news_signing: "Signing (news)", news_coaching: "Coaching (news)", news_injury: "Injury (news)", news_return: "Return (news)", news_other: "News" };

  const st = { tab: "draft", overview: null, list: null, events: null, id: null, story: null, error: "", busy: false,
    notice: null, form: null, showSettings: false, showX: false, news: null, photos: null, pick: null, picks: [], creating: false, preview: "x", xNotice: null };
  const posters = new Map();      // admin poster URL -> blob URL (admin posters need the sign-in token)

  function toast(msg) { if (auth() && auth().toast) auth().toast(msg); }

  async function call(path, opts = {}) {
    try { return await auth().api(path, opts); }
    catch (e) { throw new Error(e.message || "Something went wrong."); }
  }

  async function posterSrc(url) {
    if (!url) return "";
    if (posters.has(url)) return posters.get(url);
    const r = await fetch(auth().API_BASE + url, { headers: { Authorization: `Bearer ${auth().token}` }, cache: "no-store" });
    if (!r.ok) return "";
    const blob = URL.createObjectURL(await r.blob());
    posters.set(url, blob);
    return blob;
  }

  async function fillPosters() {
    for (const el of root.querySelectorAll("img[data-poster]")) {
      const src = await posterSrc(el.dataset.poster);
      if (src && el.isConnected) el.src = src;
    }
  }

  /* ---------- Loading ---------- */
  async function loadOverview() {
    try { st.overview = await call("/api/studio/overview"); } catch (e) { st.error = e.message; }
  }

  async function loadList() {
    st.list = null; st.events = null; st.news = null; st.photos = null; render();
    try {
      if (st.tab === "events") st.events = (await call("/api/studio/events")).events;
      else if (st.tab === "news") st.news = await call("/api/studio/news");
      else if (st.tab === "photos") st.photos = (await call("/api/studio/photos")).photos;
      else st.list = (await call(`/api/studio/stories?status=${st.tab}`)).stories;
    } catch (e) { st.error = e.message; }
    render();
  }

  async function loadStory() {
    try { st.story = await call(`/api/studio/stories/${st.id}`); st.form = null; st.error = ""; }
    catch (e) { st.error = e.message; st.story = null; }
    render();
  }

  /* ---------- Rendering ---------- */
  function header() {
    const o = st.overview;
    const x = o && o.x;
    const w = o && o.writer;
    return `<div class="sr-head">
      <div><h1 class="page-title">Content Studio</h1>
        <p class="page-lede">The Sportsroom finds stories in Bluff's NBA data and drafts them. Nothing goes out until you approve it and press Publish.</p></div>
      <div class="sr-status">
        <button class="sr-pill sr-pill--btn ${x && x.connected ? (x.images === false || x.handle_mismatch ? "is-warn" : "is-ok") : "is-off"}" type="button" data-sr="x-panel" title="X account">${x && x.connected ? `X connected${x.account || x.handle ? ` · @${esc(x.account || x.handle)}` : ""}` : "Connect X"}</button>
        <span class="sr-pill">Writer: ${esc(w ? (w.using === "template" ? "Bluff templates (free)" : w.using === "anthropic" ? "Claude" : "OpenAI") : "…")}</span>
        <button class="btn btn--ghost btn--sm" type="button" data-sr="scan" ${st.busy ? "disabled" : ""}>Scan for stories</button>
        <button class="btn btn--ghost btn--sm" type="button" data-sr="settings">Settings</button>
        <button class="btn btn--accent btn--sm" type="button" data-sr="new">New story</button>
      </div></div>`;
  }

  function tabs() {
    const c = (st.overview && st.overview.counts) || {};
    const ev = (st.overview && st.overview.events) || {};
    return `<nav class="acct-tabs sr-tabs" aria-label="Story status">${TABS.map(([k, label]) => {
      const n = k === "events" ? (ev.new || 0) + (ev.skipped || 0) : c[k] || 0;
      return `<button class="acct-tab${st.tab === k ? " is-active" : ""}" type="button" data-sr="tab" data-v="${k}" ${st.tab === k ? 'aria-current="page"' : ""}>${label}${n ? `<span class="acct-tab__count${k === "draft" || k === "failed" ? "" : " is-muted"}">${n}</span>` : ""}</button>`;
    }).join("")}</nav>`;
  }

  function card(s) {
    return `<li><a class="sr-card" href="#studio/${s.id}">
      <span class="sr-card__img">${s.poster ? `<img data-poster="${esc(s.poster)}" alt="">` : ""}</span>
      <span class="sr-card__body">
        <span class="sr-card__top"><span class="story-tag">${esc(KIND[s.kind] || s.kind)}</span>${s.featured ? `<span class="sr-pill is-ok">Featured</span>` : ""}${s.needs_check ? `<span class="sr-pill is-warn">Check X</span>` : ""}${s.problems && s.problems.length ? `<span class="sr-pill is-warn">${s.problems.length} to fix</span>` : ""}</span>
        <b>${esc(s.headline)}</b>
        <small>${esc(s.writer === "manual" ? "Manual" : s.writer.startsWith("template") ? "Template" : "AI")} · ${esc(ago(s.status === "published" ? s.published_at : s.updated_at))}</small>
      </span></a></li>`;
  }

  function eventsHTML() {
    if (!st.events) return `<p class="g-muted">Loading…</p>`;
    if (!st.events.length) return `<p class="g-muted">Nothing detected yet. The Sportsroom checks finished games every 10 minutes.</p>`;
    return `<table class="sr-events"><thead><tr><th>Score</th><th>Event</th><th>Who</th><th>Line</th><th>Status</th><th></th></tr></thead><tbody>
      ${st.events.map((e) => `<tr><td><b>${e.score}</b></td><td>${esc(KIND[e.kind] || e.kind)}<small>${esc(e.date)}</small></td><td>${esc(e.who || "")}</td>
        <td>${e.line ? `${e.line.pts}/${e.line.reb}/${e.line.ast}` : ""}</td>
        <td>${esc(e.status)}${e.reason ? `<small>${esc(e.reason)}</small>` : ""}</td>
        <td>${e.story_id ? `<a class="g-linkbtn" href="#studio/${e.story_id}">Open</a>` : e.status !== "drafting" ? `<button class="g-linkbtn" type="button" data-sr="draft-event" data-id="${e.id}">Draft it</button>` : ""}</td></tr>`).join("")}
    </tbody></table>`;
  }

  function settingsHTML() {
    const c = st.overview && st.overview.config;
    if (!c) return "";
    const num = (path, label, hint) => {
      const v = path.split(".").reduce((o, k) => o[k], c);
      return `<label class="sr-field"><span>${label}</span><input class="acct-input" type="number" data-cfg="${path}" value="${esc(v)}">${hint ? `<small>${hint}</small>` : ""}</label>`;
    };
    return `<section class="g-panel sr-settings">
      <div class="g-panel__head"><h2 class="g-panel__title">Sportsroom settings</h2><button class="g-linkbtn" type="button" data-sr="settings">Close</button></div>
      <div class="sr-settings__grid">
        <label class="sr-field"><span>Writer</span><select data-cfg="writer">${["auto", "anthropic", "openai", "template"].map((v) => `<option value="${v}" ${c.writer === v ? "selected" : ""}>${{ auto: "Auto (AI if a key is set)", anthropic: "Claude", openai: "OpenAI", template: "Templates only (free)" }[v]}</option>`).join("")}</select></label>
        <label class="sr-field sr-field--check"><input type="checkbox" data-cfg="enabled" ${c.enabled ? "checked" : ""}><span>Look for stories automatically</span></label>
        <label class="sr-field sr-field--check"><input type="checkbox" data-cfg="ai_backgrounds" ${c.ai_backgrounds ? "checked" : ""}><span>AI poster backgrounds (paid, needs OPENAI_API_KEY)</span></label>
        ${num("daily_cap", "Drafts per day", "The best stories win")}
        ${num("min_score", "Priority needed for a draft", "Higher = pickier")}
        ${num("player.scoring_abs", "Points that are always a story")}
        ${num("player.breakout_over_avg", "Breakout: points above season average")}
        ${num("player.breakout_min", "Breakout: at least this many points")}
        ${num("team.blowout_margin", "Blowout margin")}
        ${num("team.comeback_deficit", "Comeback deficit")}
        <label class="sr-field"><span>Poster shape for new stories</span><select data-cfg="poster_format">${[["portrait", "Portrait 1080×1350 (photo-led)"], ["landscape", "Landscape 1600×900"], ["square", "Square 1080×1080"]].map(([v, l]) => `<option value="${v}" ${c.poster_format === v ? "selected" : ""}>${l}</option>`).join("")}</select></label>
        <label class="sr-field sr-field--check"><input type="checkbox" data-cfg="stretch.enabled" ${c.stretch.enabled ? "checked" : ""}><span>Multi-game recaps</span></label>
        ${num("stretch.min_avg_pts", "Recap: points per game over the stretch")}
        <label class="sr-field sr-field--check"><input type="checkbox" data-cfg="availability.enabled" ${c.availability.enabled ? "checked" : ""}><span>Injury, return and roster-move stories</span></label>
        ${num("availability.min_ppg", "Injury/return stories: player scores at least (PPG)")}
        <label class="sr-field sr-field--check"><input type="checkbox" data-cfg="photo_vision" ${c.photo_vision ? "checked" : ""}><span>Read the uniform on new photos (OpenAI, ~$0.001 each)</span></label>
        <label class="sr-field sr-field--check"><input type="checkbox" data-cfg="news.enabled" ${c.news.enabled ? "checked" : ""}><span>News sources (X API, ~$0.005 per post read)</span></label>
        ${num("news.min_relevance", "News: relevance needed for a draft")}
        ${num("news.monthly_read_cap", "News: most posts read per month", "Reading stops here (cost control)")}
      </div>
      <div class="btn-row"><button class="btn btn--accent btn--sm" type="button" data-sr="save-settings">Save settings</button></div>
    </section>`;
  }

  function newHTML() {
    return `<section class="g-panel sr-new">
      <div class="g-panel__head"><h2 class="g-panel__title">New story</h2><button class="g-linkbtn" type="button" data-sr="new">Close</button></div>
      <form data-sr-form="new" class="sr-form">
        <label class="sr-field"><span>Headline</span><input class="acct-input" name="headline" maxlength="90" required></label>
        <label class="sr-field"><span>Poster title (the banner on the poster)</span><input class="acct-input" name="poster_title" maxlength="40" value="Bluff Sportsroom"></label>
        <label class="sr-field"><span>Description (website)</span><textarea class="acct-input" name="description" rows="3" maxlength="1200"></textarea></label>
        <label class="sr-field"><span>X caption</span><textarea class="acct-input" name="caption" rows="4" maxlength="600" required></textarea></label>
        <label class="sr-field"><span>Hashtags</span><input class="acct-input" name="hashtags" value="#NBA"></label>
        <p class="acct-hint">Manual stories aren't fact-checked against Bluff's data, so double-check every number before you approve.</p>
        <div class="btn-row"><button class="btn btn--accent" type="submit">Create draft</button></div>
      </form></section>`;
  }

  function xPanelHTML() {
    const x = (st.overview && st.overview.x) || {};
    const note = st.xNotice ? `<p class="${st.xNotice.tone === "error" ? "form-error" : "acct-ok"}">${esc(st.xNotice.text)}</p>` : "";
    let body;
    if (x.auth === "oauth1") body = `<p>Bluff posts with the OAuth 1.0a keys in the server environment${x.handle ? ` as <b>@${esc(x.handle)}</b>` : ""}. Images are supported.</p>`;
    else if (x.connected) body = `<p>Posting as <b>@${esc(x.account || x.handle || "?")}</b>${x.connected_at ? ` · connected ${esc(ago(x.connected_at))}` : ""}.
        ${x.images === false ? `<br><b>Images aren't allowed</b> by this sign-in (media.write is missing). Reconnect to fix it.` : " Posts include the poster image."}</p>
        ${x.handle_mismatch ? `<p class="form-error">This is not @${esc(x.handle)} (X_ACCOUNT_HANDLE). Disconnect and sign in to X as @${esc(x.handle)}.</p>` : ""}
        <div class="btn-row"><button class="btn btn--ghost btn--sm" type="button" data-sr="x-connect">Reconnect</button>
        <button class="btn btn--ghost btn--sm" type="button" data-sr="x-disconnect">Disconnect</button></div>`;
    else if (x.can_connect) body = `<p>Sign in to X once as <b>@${esc(x.handle || "your Bluff account")}</b> and approve Bluff. Bluff then posts approved stories with their posters. The sign-in stays on the server and refreshes itself.</p>
        <p class="acct-hint">Before you start, make sure you're signed in to X as the Bluff account (not your personal one) in this browser.</p>
        <div class="btn-row"><button class="btn btn--accent btn--sm" type="button" data-sr="x-connect">Connect X account</button></div>`;
    else body = `<p>Add <code>X_CLIENT_ID</code> and <code>X_CLIENT_SECRET</code> to the backend environment (Render → bluff-api → Environment), then come back here to connect.</p>`;
    return `<section class="g-panel sr-settings" id="srX">
      <div class="g-panel__head"><h2 class="g-panel__title">X account</h2><button class="g-linkbtn" type="button" data-sr="x-panel">Close</button></div>
      ${note}${body}
      <p class="acct-hint">News sources (reading other accounts' public posts): ${x.news_reader ? "X_BEARER_TOKEN is set." : "add X_BEARER_TOKEN to turn them on."}</p></section>`;
  }

  const STATUS_LABEL = { queued: "Waiting to draft", drafted: "Drafted", merged: "Merged", filtered: "Filtered out", skipped: "Skipped", error: "Error" };

  function newsHTML() {
    const n = st.news;
    if (!n) return `<p class="g-muted">Loading…</p>`;
    const off = !n.enabled ? `<p class="sr-notice">News sources are off. Turn them on in Settings (they need <code>X_BEARER_TOKEN</code>; reading costs about $0.005 per post).</p>` : "";
    const nokey = n.enabled && !n.reader ? `<p class="sr-notice is-error">Add <code>X_BEARER_TOKEN</code> to the backend environment to read sources.</p>` : "";
    const sources = n.sources.map((x) => `<li class="sr-source"><label class="sr-field--check"><input type="checkbox" data-sr-source="${x.id}" ${x.enabled ? "checked" : ""}>
        <span><b>${esc(x.name)}</b> <small class="g-muted">@${esc(x.handle)} · every ${x.poll_minutes} min · ${x.reads_this_month} posts read this month${x.last_polled_at ? ` · checked ${esc(ago(x.last_polled_at))}` : ""}</small></span></label>
        ${x.last_error ? `<small class="form-error">${esc(x.last_error)}</small>` : ""}</li>`).join("");
    const rows = n.items.length ? n.items.map((i) => `<tr><td><span class="sr-pill ${i.status === "drafted" || i.status === "merged" ? "is-ok" : i.status === "queued" ? "" : "is-off"}">${esc(STATUS_LABEL[i.status] || i.status)}</span>
        <small>${esc(i.category)}${i.stage ? ` · ${esc(i.stage)}` : ""}${i.relevance ? ` · ${i.relevance}` : ""}</small></td>
        <td><p class="sr-quote">${esc(i.text)}</p><small><a href="${esc(i.url)}" target="_blank" rel="noopener noreferrer">@${esc(i.handle)} on X</a>${i.published_at ? ` · posted ${esc(ago(i.published_at))}` : ""} · seen ${esc(ago(i.detected_at))}</small>
        ${i.reason ? `<small>${esc(i.reason)}</small>` : ""}</td>
        <td>${i.story_id ? `<a class="g-linkbtn" href="#studio/${i.story_id}">Open story</a>` : ""}</td></tr>`).join("")
      : `<tr><td colspan="3" class="g-muted">No posts read yet.</td></tr>`;
    return `${off}${nokey}<section class="g-panel"><div class="g-panel__head"><h2 class="g-panel__title">Sources</h2>
        <button class="btn btn--ghost btn--sm" type="button" data-sr="news-poll" ${st.busy || !n.enabled ? "disabled" : ""}>Check now</button></div>
      <ul class="sr-sources">${sources}</ul>
      <form class="acct-inline" data-sr-form="source"><input class="acct-input" name="handle" placeholder="@handle" aria-label="X handle" required>
        <input class="acct-input" name="name" placeholder="Reporter name" aria-label="Reporter name" required><button class="btn btn--ghost btn--sm" type="submit">Add source</button></form>
      <p class="acct-hint">Promotions, TV spots, commentary and rumors are filtered out. Everything else becomes a draft that waits for your approval, credited to the reporter.</p></section>
      <table class="sr-events sr-news"><thead><tr><th>Decision</th><th>Post</th><th></th></tr></thead><tbody>${rows}</tbody></table>`;
  }

  function photosHTML() {
    const list = st.photos;
    const pick = st.pick;
    const form = `<section class="g-panel"><h2 class="g-panel__title">Add a licensed photo</h2>
      <form class="sr-form sr-photo-form" data-sr-form="photo">
        <div class="sr-settings__grid">
          <label class="sr-field"><span>Player</span><input class="acct-input" name="who" autocomplete="off" placeholder="Search Bluff's rosters" data-sr-search value="${esc(pick ? pick.name : "")}">
            ${st.picks.length && !pick ? `<span class="sr-picks">${st.picks.map((p, i) => `<button type="button" class="g-linkbtn" data-sr="pick" data-v="${i}">${esc(p.name)} · ${esc(p.team)} #${esc(p.jersey || "?")}</button>`).join("")}</span>` : ""}
            ${pick ? `<small>Bluff's roster: ${esc(pick.team)} #${esc(pick.jersey || "?")}</small>` : ""}</label>
          <label class="sr-field"><span>Uniform in the photo (team)</span><input class="acct-input" name="team" maxlength="4" required value="${esc(pick ? pick.team : "")}"></label>
          <label class="sr-field"><span>Jersey number in the photo</span><input class="acct-input" name="jersey" maxlength="3" required value="${esc(pick ? pick.jersey || "" : "")}"></label>
          <label class="sr-field"><span>Season</span><input class="acct-input" name="season" placeholder="2026-27"></label>
          <label class="sr-field"><span>Date taken</span><input class="acct-input" name="taken_on" type="date"></label>
          <label class="sr-field"><span>Credit (as the license requires)</span><input class="acct-input" name="credit" required placeholder="Photographer / Agency"></label>
          <label class="sr-field"><span>License note</span><input class="acct-input" name="license_note" placeholder="Agency, license id, what it covers"></label>
          <label class="sr-field"><span>Photo (at least 700×1000)</span><input class="acct-input" name="file" type="file" accept="image/jpeg,image/png,image/webp" required></label>
        </div>
        <label class="sr-field sr-field--check"><input type="checkbox" name="rights" required><span>Bluff holds a license to publish this photo on the website and on Bluff's X account.</span></label>
        <div class="btn-row"><button class="btn btn--accent btn--sm" type="submit" ${st.busy ? "disabled" : ""}>Add to library</button></div>
        <p class="acct-hint">Only photos Bluff has licensed. Publicly reachable pictures (ESPN, NBA.com, team sites, Google) are not licensed. A photo is used only while its team and number match Bluff's roster and box-score data.</p>
      </form></section>`;
    if (!list) return form + `<p class="g-muted">Loading…</p>`;
    const cards = list.map((p) => `<li class="sr-photo${p.active ? "" : " is-off"}"><img data-poster="${esc(p.url)}" alt="">
      <span><b>${esc(p.player_name || p.team)}</b> <small>${esc(p.team)}${p.jersey ? ` #${esc(p.jersey)}` : ""}${p.season ? ` · ${esc(p.season)}` : ""}</small>
      <small>${esc(p.credit)}</small>
      ${p.note ? `<small class="sr-warn">${esc(p.note)}</small>` : ""}
      ${p.check_status === "mismatch" ? `<small class="form-error">Uniform check: ${esc(p.check_note)} <button class="g-linkbtn" type="button" data-sr="photo-override" data-id="${p.id}">I checked it, it's right</button></small>`
        : p.check_status === "match" ? `<small class="g-muted">${esc(p.check_note)}</small>` : ""}
      <span class="btn-row"><button class="g-linkbtn" type="button" data-sr="photo-toggle" data-id="${p.id}" data-v="${p.active ? "0" : "1"}">${p.active ? "Switch off" : "Switch on"}</button>
        <button class="g-linkbtn sr-danger" type="button" data-sr="photo-delete" data-id="${p.id}">Delete</button></span></span></li>`).join("");
    return form + (list.length ? `<ul class="sr-photos">${cards}</ul>` : `<p class="g-muted sr-empty">No photos yet. Posters use Bluff's designed graphics until you add licensed ones.</p>`);
  }

  function listHTML() {
    return `${header()}${st.showX ? xPanelHTML() : ""}${st.showSettings ? settingsHTML() : ""}${st.creating ? newHTML() : ""}${tabs()}
      ${st.error ? `<p class="form-error">${esc(st.error)}</p>` : ""}
      ${st.tab === "events" ? eventsHTML() : st.tab === "news" ? newsHTML() : st.tab === "photos" ? photosHTML() : !st.list ? `<p class="g-muted">Loading…</p>` : st.list.length ? `<ul class="sr-grid">${st.list.map(card).join("")}</ul>`
        : `<p class="g-muted sr-empty">${{ draft: "No drafts waiting. Scan for stories, or write one.", approved: "Nothing approved and waiting.", published: "Nothing published yet.",
          failed: "No failed publishes.", rejected: "Nothing rejected.", archived: "Nothing archived." }[st.tab]}</p>`}`;
  }

  function counter(text, max) {
    const n = xLen(text);
    return `<small class="sr-count${n > max ? " is-over" : ""}">${n}/${max}</small>`;
  }

  function xPreview(s, f) {
    const tags = (f.hashtags || "").split(/\s+/).filter(Boolean).filter((t) => !f.caption.toLowerCase().includes(t.toLowerCase()));
    const text = f.caption + (tags.length ? `\n\n${tags.join(" ")}` : "");
    return `<div class="sr-x">
      <div class="sr-x__head"><span class="sr-x__avatar">b</span><span><b>Bluff</b> <small>@${esc((st.overview && st.overview.x && st.overview.x.handle) || "bluff")} · now</small></span></div>
      <p class="sr-x__text">${esc(text).replace(/(#\w+)/g, '<span class="sr-x__tag">$1</span>')}</p>
      ${s.poster ? `<img class="sr-x__img" data-poster="${esc(s.poster)}" alt="">` : ""}
      <div class="sr-x__foot">${counter(text, 280)} <span>${xLen(text) <= 280 ? "Fits in one post" : "Too long for X"}</span></div></div>`;
  }

  function homePreview(s, f) {
    return `<div class="sr-homeprev"><article class="feature feature--story">
      <span class="feature__media feature__media--poster">${s.poster ? `<img data-poster="${esc(s.poster)}" alt="">` : ""}</span>
      <div class="feature__body"><span class="story-tag">${esc(s.category)}</span><h3 class="feature__title">${esc(f.headline)}</h3>
        <p class="feature__excerpt">${esc((f.description || "").slice(0, 220))}</p><span class="story-meta">Just now</span></div></article></div>`;
  }

  function factsHTML(s) {
    const rows = (s.stats || []).map((r) => `<tr><th scope="row">${esc(r.label)}</th><td>${esc(r.value)}</td></tr>`).join("");
    const refs = [...(s.players || []).map((p) => `<a href="#players/${encodeURIComponent(p.id)}">${esc(p.name)}</a>`), ...(s.teams || []).map((t) => `<a href="#teams/${encodeURIComponent(t)}">${esc(t)}</a>`)].join(" · ");
    return `<section class="g-panel"><h2 class="g-panel__title">Verified data</h2>
      ${rows ? `<table class="sr-facts">${rows}</table>` : `<p class="g-muted g-small">Manual story: no source data.</p>`}
      ${refs ? `<p class="sr-refs">${refs}</p>` : ""}
      <p class="acct-hint">${(s.source_items || []).length ? "Built on the credited report above and Bluff's rosters." : ["injury", "return", "roster_move"].includes(s.kind) ? "Built on Bluff's roster and injury-report data." : s.data_state === "final" ? "Built on final box scores." : "Built on live numbers."} Written by ${esc(s.writer)}. Every number in an AI draft is checked against this data.</p></section>`;
  }

  function sourcesHTML(s) {
    const items = s.source_items || [];
    if (!items.length) return "";
    const text = (s.facts && s.facts.source_text) || "";
    return `<section class="g-panel"><h2 class="g-panel__title">Original report${items.length > 1 ? "s" : ""}</h2>
      ${text ? `<p class="sr-quote">${esc(text)}</p>` : ""}
      <ul class="sr-sourcelist">${items.map((x) => `<li><a href="${esc(x.url)}" target="_blank" rel="noopener noreferrer">${esc(x.reporter)} (@${esc(x.handle)})</a>
        <small>${x.published_at ? `posted ${esc(ago(x.published_at))}` : ""}${x.detected_at ? ` · seen by Bluff ${esc(ago(x.detected_at))}` : ""}</small></li>`).join("")}</ul>
      <p class="acct-hint">For your review only: Bluff publishes its own wording with credit, never the report itself.</p></section>`;
  }

  function actionsHTML(s) {
    const b = (act, label, cls = "btn--ghost", extra = "") => `<button class="btn ${cls}" type="button" data-sr="${act}" ${st.busy ? "disabled" : ""} ${extra}>${label}</button>`;
    const editable = ["draft", "approved", "failed"].includes(s.status);
    const out = [];
    if (editable) out.push(b("save", "Save changes", "btn--ghost"));
    if (s.status === "draft") out.push(b("approve", "Approve", "btn--accent", s.problems.length ? 'title="Fix the problems first"' : ""));
    if (s.status === "approved") out.push(b("unapprove", "Back to draft"));
    if (s.status === "approved" || (s.status === "failed" && s.approved_at)) out.push(b("publish", s.status === "failed" ? "Retry publish to X" : "Publish to X", "btn--accent sr-publish"));
    if (editable) out.push(b("reject", "Reject", "btn--ghost sr-danger"));
    if (s.status === "rejected") out.push(b("restore", "Restore to drafts"));
    if (["draft", "rejected"].includes(s.status)) out.push(b("delete", "Delete", "btn--ghost sr-danger"));
    if (s.status === "published") {
      out.push(s.featured ? b("unfeature", "Unpin from top") : b("feature", "Pin to top"));
      out.push(s.archived ? b("unarchive", "Show in Top Stories again") : b("archive", "Archive (hide from Top Stories)"));
      if (s.x_url) out.push(`<a class="btn btn--ghost" href="${esc(s.x_url)}" target="_blank" rel="noopener noreferrer">Open on X</a>`);
      out.push(`<a class="btn btn--ghost" href="#stories/${encodeURIComponent(s.slug)}">Open story page</a>`);
    }
    return out.join("");
  }

  function editorHTML() {
    const s = st.story;
    if (!s) return `<a class="g-back" href="#studio">‹ Content Studio</a><p class="g-muted">${esc(st.error || "Loading…")}</p>`;
    const f = st.form || (st.form = { headline: s.headline, description: s.description, caption: s.caption, hashtags: s.hashtags, poster_title: s.poster_title || "" });
    const editable = ["draft", "approved", "failed"].includes(s.status);
    const dis = editable ? "" : "disabled";
    const check = s.needs_check ? `<div class="sr-alert"><b>A publish attempt may have reached X.</b> Open the Bluff account and look for this post before doing anything else.
        <form class="acct-inline" data-sr-form="record"><input class="acct-input" name="url" placeholder="https://x.com/…/status/…" aria-label="Post link"><button class="btn btn--ghost btn--sm" type="submit">It posted: save the link</button></form>
        <button class="g-linkbtn" type="button" data-sr="publish-confirm">It didn't post: publish again</button></div>` : "";
    return `<a class="g-back" href="#studio">‹ Content Studio</a>
      <div class="sr-edit__head"><span class="story-tag">${esc(KIND[s.kind] || s.kind)}</span><span class="sr-pill sr-pill--${esc(s.status)}">${esc(s.status)}${s.archived ? " · archived" : ""}</span>
        <small class="g-muted">Created ${esc(ago(s.created_at))}${s.published_at ? ` · Published ${esc(ago(s.published_at))}` : ""}</small></div>
      ${st.notice ? `<p class="sr-notice ${st.notice.tone === "error" ? "is-error" : ""}" role="status">${esc(st.notice.text)}</p>` : ""}
      ${check}
      ${s.problems.length ? `<ul class="sr-problems">${s.problems.map((p) => `<li>${esc(p)}</li>`).join("")}</ul>` : ""}
      ${(s.review || []).length ? `<ul class="sr-review">${s.review.map((r, i) => `<li class="${r.resolved ? "is-done" : r.blocking ? "is-blocking" : ""}">
        ${r.blocking && !r.resolved ? "<b>Must review:</b> " : ""}${esc(r.text)}${r.resolved ? " <small>(reviewed)</small>" : editable ? ` <button class="g-linkbtn" type="button" data-sr="resolve" data-v="${i}">Mark reviewed</button>` : ""}</li>`).join("")}</ul>` : ""}
      <div class="sr-edit">
        <div class="sr-edit__main">
          <figure class="sr-poster">${s.poster ? `<img data-poster="${esc(s.poster)}" alt="Poster">` : `<span class="g-muted">No poster yet</span>`}</figure>
          <div class="sr-poster__tools">
            <label class="sr-field sr-field--inline"><span>Poster title</span><input class="acct-input" data-f="poster_title" maxlength="40" value="${esc(f.poster_title)}" ${dis}></label>
            ${editable ? `<button class="btn btn--ghost btn--sm" type="button" data-sr="regen-poster">New poster design</button>
            ${st.overview && st.overview.config.ai_backgrounds ? `<button class="btn btn--ghost btn--sm" type="button" data-sr="regen-bg">New AI background</button>` : ""}
            <label class="btn btn--ghost btn--sm sr-upload">Licensed photo…<input type="file" accept="image/jpeg,image/png,image/webp" data-sr-file="photo"></label>
            ${s.has_photo ? `<button class="g-linkbtn" type="button" data-sr="remove-photo">Remove photo</button>` : ""}` : ""}
          </div>
          ${s.has_photo ? `<p class="acct-hint">Photo: ${esc(s.photo_credit || "")}</p>` : `<p class="acct-hint">Posters use team colors and Bluff's design, never ESPN or NBA photos or logos. Add a photo only if Bluff holds a license for it.</p>`}
          ${s.photo_note ? `<p class="acct-hint">${esc(s.photo_note)}</p>` : ""}
          <div class="sr-form">
            <label class="sr-field"><span>Headline ${counter(f.headline, 90)}</span><input class="acct-input" data-f="headline" maxlength="90" value="${esc(f.headline)}" ${dis}></label>
            <label class="sr-field"><span>Description (website)</span><textarea class="acct-input" data-f="description" rows="4" ${dis}>${esc(f.description)}</textarea></label>
            <label class="sr-field"><span>X caption <small class="g-muted">No links: a post with a link costs $0.20 instead of $0.015</small></span><textarea class="acct-input" data-f="caption" rows="5" ${dis}>${esc(f.caption)}</textarea></label>
            <label class="sr-field"><span>Hashtags</span><input class="acct-input" data-f="hashtags" value="${esc(f.hashtags)}" ${dis}></label>
          </div>
          <div class="btn-row sr-actions">${actionsHTML(s)}${editable && s.kind !== "manual" ? `<button class="btn btn--ghost" type="button" data-sr="regen-text" ${st.busy ? "disabled" : ""}>Rewrite text</button>` : ""}</div>
          ${s.attempts.length ? `<section class="sr-attempts"><h3>Publishing attempts</h3><ul>${s.attempts.map((a) => `<li><b>${esc(a.status)}</b> · ${esc(ago(a.started_at))}${a.post_url ? ` · <a href="${esc(a.post_url)}" target="_blank" rel="noopener noreferrer">post</a>` : ""}${a.error ? `<small>${esc(a.error)}</small>` : ""}</li>`).join("")}</ul></section>` : ""}
        </div>
        <aside class="sr-edit__side">
          <div class="segmented segmented--sm sr-prev-tabs" role="tablist">${[["x", "X preview"], ["home", "Homepage preview"]].map(([k, l]) => `<button class="segmented__btn" role="tab" type="button" aria-selected="${st.preview === k}" data-sr="preview" data-v="${k}">${l}</button>`).join("")}</div>
          <div data-preview>${st.preview === "x" ? xPreview(s, f) : homePreview(s, f)}</div>
          ${sourcesHTML(s)}
          ${factsHTML(s)}
          <details class="sr-history"><summary>History (${(s.history || []).length})</summary><ul>${(s.history || []).map((h) => `<li><b>${esc(h.action)}</b>${h.field ? ` · ${esc(h.field)}` : ""} · ${esc(ago(h.at))}${h.after && h.action === "edit" ? `<small>${esc(String(h.after).slice(0, 120))}</small>` : ""}</li>`).join("")}</ul></details>
        </aside>
      </div>`;
  }

  function render() {
    const a = auth();
    if (!a || !a.signedIn) { root.innerHTML = `<h1 class="page-title">Content Studio</h1><p class="page-lede">Log in with an admin account.</p>`; return; }
    if (!a.user || !a.user.is_admin) { root.innerHTML = `<h1 class="page-title">Content Studio</h1><p class="page-lede">This area is for Bluff admins.</p>`; return; }
    const focus = document.activeElement && root.contains(document.activeElement) ? document.activeElement.dataset.f : null;
    const caret = focus ? document.activeElement.selectionStart : null;
    root.innerHTML = st.id ? editorHTML() : listHTML();
    if (focus) { const el = root.querySelector(`[data-f="${focus}"]`); if (el) { el.focus(); try { el.setSelectionRange(caret, caret); } catch (e) { /* ignore */ } } }
    fillPosters();
  }

  function refreshPreview() {
    const box = root.querySelector("[data-preview]");
    if (box && st.story) { box.innerHTML = st.preview === "x" ? xPreview(st.story, st.form) : homePreview(st.story, st.form); fillPosters(); }
    const head = root.querySelector('[data-f="headline"]');
    if (head) { const c = head.parentElement.querySelector(".sr-count"); if (c) c.outerHTML = counter(st.form.headline, 90); }
  }

  /* ---------- Actions ---------- */
  async function act(fn, ok) {
    st.busy = true; st.notice = null; render();
    try { const r = await fn(); if (r && r.id) { st.story = r; st.form = null; } if (ok) st.notice = { tone: "ok", text: typeof ok === "function" ? ok(r) : ok }; }
    catch (e) { st.notice = { tone: "error", text: e.message }; }
    st.busy = false;
    loadOverview();
    render();
  }

  function changed() {
    const s = st.story, f = st.form;
    const out = {};
    ["headline", "description", "caption", "hashtags", "poster_title"].forEach((k) => { if ((f[k] || "") !== (s[k] || "")) out[k] = f[k]; });
    return out;
  }

  root.addEventListener("input", (e) => {
    const k = e.target.dataset.f;
    if (k && st.form) { st.form[k] = e.target.value; refreshPreview(); }
  });

  root.addEventListener("change", async (e) => {
    if (e.target.dataset.srFile === "photo") {
      const file = e.target.files[0];
      if (!file) return;
      const credit = prompt("Photo credit (photographer / agency):");
      if (!credit) return;
      if (!confirm("Confirm Bluff holds a license to use this photo on its website and social accounts.")) return;
      const p = st.story && st.story.facts && st.story.facts.player;
      if (p && !confirm(`Confirm the photo shows ${p.name} in the ${p.team} uniform${p.jersey ? `, #${p.jersey}` : ""} (his team and number in this story).`)) return;
      await act(async () => {
        const r = await fetch(`${auth().API_BASE}/api/studio/stories/${st.id}/photo`, { method: "PUT", body: file,
          headers: { Authorization: `Bearer ${auth().token}`, "Content-Type": "application/octet-stream", "X-Photo-Credit": credit, "X-Rights-Confirmed": "yes", "X-Identity-Confirmed": "yes" } });
        const data = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(data.detail || "The photo couldn't be used.");
        return data;
      }, "Photo added to the poster.");
    }
  });

  root.addEventListener("submit", async (e) => {
    const form = e.target.closest("[data-sr-form]");
    if (!form) return;
    e.preventDefault();
    const data = Object.fromEntries(new FormData(form));
    if (form.dataset.srForm === "new") {
      await act(async () => {
        const s = await call("/api/studio/stories", { method: "POST", body: data });
        st.creating = false;
        location.hash = `#studio/${s.id}`;
        return s;
      });
    } else if (form.dataset.srForm === "record") {
      await act(() => call(`/api/studio/stories/${st.id}/record-post`, { method: "POST", body: { url: data.url } }), "Saved. The story is now published.");
    } else if (form.dataset.srForm === "source") {
      try { await call("/api/studio/news/sources", { method: "POST", body: { handle: data.handle, name: data.name } }); toast("Source added (switched off until you turn it on)."); loadList(); }
      catch (err) { toast(err.message); }
    } else if (form.dataset.srForm === "photo") {
      const file = form.querySelector('input[name="file"]').files[0];
      if (!file) return;
      if (!st.pick) { toast("Pick the player from Bluff's rosters first."); return; }
      const q = new URLSearchParams({ subject: "player", player_id: st.pick.id, team: data.team.trim().toUpperCase(), jersey: data.jersey.trim(),
        season: data.season.trim(), taken_on: data.taken_on, license_note: data.license_note.trim() });
      st.busy = true; render();
      try {
        const r = await fetch(`${auth().API_BASE}/api/studio/photos?${q}`, { method: "POST", body: file,
          headers: { Authorization: `Bearer ${auth().token}`, "Content-Type": "application/octet-stream", "X-Photo-Credit": data.credit, "X-Rights-Confirmed": data.rights ? "yes" : "no" } });
        const out = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(out.detail || "The photo couldn't be added.");
        toast(out.note ? `Added. ${out.note}` : "Added. New drafts of this player will use it.");
        st.pick = null; st.picks = [];
      } catch (err) { toast(err.message); }
      st.busy = false;
      loadList();
    }
  });

  let searchTimer = null;
  root.addEventListener("input", (e) => {
    if (!e.target.matches("[data-sr-search]")) return;
    st.pick = null;
    const q = e.target.value.trim();
    clearTimeout(searchTimer);
    searchTimer = setTimeout(async () => {
      try { st.picks = q.length < 2 ? [] : (await call(`/api/studio/players?q=${encodeURIComponent(q)}`)).players; } catch (err) { st.picks = []; }
      const box = root.querySelector(".sr-photo-form");
      if (box) {          // redraw only the list under the search box, keeping what's typed
        const field = e.target.closest(".sr-field");
        let list = field.querySelector(".sr-picks");
        if (!list) { list = document.createElement("span"); list.className = "sr-picks"; field.appendChild(list); }
        list.innerHTML = st.picks.map((p, i) => `<button type="button" class="g-linkbtn" data-sr="pick" data-v="${i}">${esc(p.name)} · ${esc(p.team)} #${esc(p.jersey || "?")}</button>`).join("");
      }
    }, 250);
  });

  root.addEventListener("change", async (e) => {
    const sid = e.target.dataset.srSource;
    if (!sid) return;
    try { await call(`/api/studio/news/sources/${sid}`, { method: "PATCH", body: { enabled: e.target.checked } }); toast(e.target.checked ? "Source on." : "Source off."); }
    catch (err) { toast(err.message); e.target.checked = !e.target.checked; }
  });

  root.addEventListener("click", async (e) => {
    const el = e.target.closest("[data-sr]");
    if (!el) return;
    const what = el.dataset.sr;
    const id = st.id;
    const decision = (action, reason) => call(`/api/studio/stories/${id}/decision`, { method: "POST", body: { action, reason } });
    if (what === "tab") { st.tab = el.dataset.v; loadList(); }
    else if (what === "settings") { st.showSettings = !st.showSettings; render(); }
    else if (what === "pick") {
      const form = root.querySelector(".sr-photo-form");
      const keep = form ? Object.fromEntries(["season", "taken_on", "credit", "license_note"].map((k) => [k, form.querySelector(`[name="${k}"]`).value])) : {};
      st.pick = st.picks[Number(el.dataset.v)]; st.picks = []; render();
      const again = root.querySelector(".sr-photo-form");
      if (again) Object.entries(keep).forEach(([k, v]) => { again.querySelector(`[name="${k}"]`).value = v; });
    } else if (what === "news-poll") {
      st.busy = true; render();
      try { const r = await call("/api/studio/news/poll", { method: "POST" }); toast(`Read ${r.read} new post${r.read === 1 ? "" : "s"}, ${r.queued} worth a story, drafted ${r.drafted}.${r.errors.length ? " " + r.errors[0] : ""}`); }
      catch (err) { toast(err.message); }
      st.busy = false; await loadOverview(); loadList();
    } else if (what === "photo-toggle" || what === "photo-override") {
      const body = what === "photo-toggle" ? { active: el.dataset.v === "1" } : { override_check: true };
      try { await call(`/api/studio/photos/${el.dataset.id}`, { method: "PATCH", body }); loadList(); } catch (err) { toast(err.message); }
    } else if (what === "photo-delete") {
      if (!confirm("Delete this photo from the library?")) return;
      try { await call(`/api/studio/photos/${el.dataset.id}`, { method: "DELETE" }); toast("Deleted."); loadList(); } catch (err) { toast(err.message); }
    } else if (what === "resolve") {
      await act(() => call(`/api/studio/stories/${id}/review/${el.dataset.v}/resolve`, { method: "POST" }), "Marked as reviewed.");
    }
    else if (what === "x-panel") { st.showX = !st.showX; if (!st.showX) st.xNotice = null; render(); }
    else if (what === "x-connect") {
      try { const r = await call("/api/studio/x/connect", { method: "POST" }); location.href = r.url; }   // off to X; it sends us back to #studio
      catch (err) { st.xNotice = { tone: "error", text: err.message }; render(); }
    } else if (what === "x-disconnect") {
      if (!confirm("Disconnect Bluff's X account? Publishing stops until you connect again.")) return;
      try { await call("/api/studio/x/disconnect", { method: "POST" }); toast("X disconnected."); await loadOverview(); render(); }
      catch (err) { toast(err.message); }
    }
    else if (what === "new") { st.creating = !st.creating; render(); }
    else if (what === "preview") { st.preview = el.dataset.v; render(); }
    else if (what === "scan") {
      st.busy = true; render();
      try { const r = await call("/api/studio/scan", { method: "POST" }); toast(`Found ${r.recorded} new event${r.recorded === 1 ? "" : "s"}, drafted ${r.drafted}.`); }
      catch (err) { toast(err.message); }
      st.busy = false; await loadOverview(); loadList();
    } else if (what === "save-settings") {
      const body = {};
      root.querySelectorAll("[data-cfg]").forEach((i) => {
        const path = i.dataset.cfg.split(".");
        const v = i.type === "checkbox" ? i.checked : i.type === "number" ? Number(i.value) : i.value;
        let o = body; path.slice(0, -1).forEach((k) => { o = o[k] = o[k] || {}; }); o[path[path.length - 1]] = v;
      });
      try { await call("/api/studio/config", { method: "PUT", body }); toast("Settings saved."); st.showSettings = false; await loadOverview(); render(); }
      catch (err) { toast(err.message); }
    } else if (what === "draft-event") {
      try { const s = await call(`/api/studio/events/${el.dataset.id}/draft`, { method: "POST" }); location.hash = `#studio/${s.id}`; }
      catch (err) { toast(err.message); }
    } else if (what === "save") {
      const body = changed();
      if (!Object.keys(body).length) { st.notice = { tone: "ok", text: "Nothing changed." }; render(); return; }
      await act(() => call(`/api/studio/stories/${id}`, { method: "PATCH", body }), "Saved.");
    } else if (what === "regen-text") {
      if (Object.keys(changed()).length && !confirm("Rewriting replaces the headline, description and caption, including your unsaved edits. Continue?")) return;
      await act(() => call(`/api/studio/stories/${id}/regenerate`, { method: "POST", body: { what: "text" } }), (r) => r.notes && r.notes.length ? `Rewritten. ${r.notes.join(" ")}` : "Rewritten.");
    } else if (what === "regen-poster" || what === "regen-bg") {
      await act(() => call(`/api/studio/stories/${id}/regenerate`, { method: "POST", body: { what: "poster", new_background: what === "regen-bg" } }), (r) => r.notes && r.notes.length ? r.notes.join(" ") : "New poster ready.");
    } else if (what === "remove-photo") {
      await act(() => call(`/api/studio/stories/${id}/photo`, { method: "DELETE" }), "Photo removed.");
    } else if (what === "approve") {
      const body = changed();
      await act(async () => { if (Object.keys(body).length) await call(`/api/studio/stories/${id}`, { method: "PATCH", body }); return decision("approve"); }, "Approved. Publish it when you're ready.");
    } else if (["unapprove", "restore", "feature", "unfeature", "archive", "unarchive"].includes(what)) {
      await act(() => decision(what), { unapprove: "Back in drafts.", restore: "Restored to drafts.", feature: "Pinned to the top of Top Stories.", unfeature: "Unpinned.", archive: "Hidden from Top Stories.", unarchive: "Back in Top Stories." }[what]);
    } else if (what === "reject") {
      const reason = prompt("Why reject it? (optional, helps tune the Sportsroom)");
      if (reason === null) return;
      await act(() => decision("reject", reason || undefined), "Rejected.");
    } else if (what === "delete") {
      if (!confirm("Delete this story for good?")) return;
      try { await call(`/api/studio/stories/${id}`, { method: "DELETE" }); toast("Deleted."); location.hash = "#studio"; }
      catch (err) { st.notice = { tone: "error", text: err.message }; render(); }
    } else if (what === "publish" || what === "publish-confirm") {
      if (Object.keys(changed()).length) { st.notice = { tone: "error", text: "Save or undo your changes first (saving sends it back for approval)." }; render(); return; }
      const msg = what === "publish-confirm" ? "You checked the Bluff account and this post is NOT there. Publish it now?" : "Post this story and poster to Bluff's X account now? It will also appear in Top Stories.";
      if (!confirm(msg)) return;
      await act(() => call(`/api/studio/stories/${id}/publish`, { method: "POST", body: { confirm_retry: what === "publish-confirm" } }), "Published to X and added to Top Stories.");
      if (window.BluffStories) window.BluffStories.loadHome(true);
    }
  });

  /* ---------- Routing ---------- */
  function onRoute() {
    const [path, query] = (location.hash || "").slice(1).split("?");
    const [section, id] = path.split("/");
    if (section !== "studio") return;
    st.notice = null;
    if (query) {            // back from the X sign-in
      const q = new URLSearchParams(query);
      if (q.get("x") === "connected") st.xNotice = { tone: "ok", text: `Connected${q.get("account") ? ` as @${q.get("account")}` : ""}. Approved stories can now be published with their posters.` };
      else if (q.get("x") === "error") st.xNotice = { tone: "error", text: q.get("msg") || "X sign-in didn't finish." };
      if (q.get("x")) st.showX = true;
      history.replaceState(null, "", "#studio");
    }
    if (id) { if (String(st.id) !== id) { st.id = Number(id); st.story = null; st.form = null; } render(); loadStory(); }
    else { st.id = null; st.story = null; render(); loadList(); }
    loadOverview().then(render);
  }

  function syncMenu() {
    const item = document.getElementById("menuStudio");
    if (item) item.hidden = !(auth() && auth().user && auth().user.is_admin);
  }

  window.addEventListener("hashchange", onRoute);
  window.addEventListener("bluff:auth", () => { syncMenu(); if ((location.hash || "").startsWith("#studio")) onRoute(); });
  syncMenu();
  onRoute();
})();
