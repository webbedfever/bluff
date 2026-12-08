/* Bluff — Content Studio (#studio, #studio/<id>), admins only.
 *
 * Review what the Sportsroom drafted, edit it, approve it, publish it to X (text-only posts),
 * and manage what's live in Top Stories. Every rule is enforced by the server; this page just asks.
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
  const postMax = () => (st.overview && st.overview.config && st.overview.config.x_long_posts ? 25000 : 280);   // X Premium: long posts
  const xLen = (text) => [...text].reduce((n, ch) => n + (ch.codePointAt(0) > 0x10ff ? 2 : 1), 0);

  const TABS = [["draft", "Pending"], ["approved", "Approved"], ["published", "Published"], ["failed", "Failed"],
    ["rejected", "Rejected"], ["archived", "Archived"], ["expired", "Expired"], ["events", "Detected"], ["news", "News"], ["graphics", "Graphics"]];
  const KIND = { triple_double: "Triple-double", scoring: "Scoring", breakout: "Breakout", efficient: "Efficiency", big_double: "Double-double",
    comeback: "Comeback", streak: "Streak", blowout: "Blowout", offense: "Offense", defense: "Defense", night: "Nightly leaders", manual: "Manual",
    stretch: "Multi-game", injury: "Injury", return: "Return", roster_move: "Roster move", news_transaction: "Trade (news)",
    news_signing: "Signing (news)", news_coaching: "Coaching (news)", news_injury: "Injury (news)", news_return: "Return (news)", news_other: "News", injury_report: "Injury report",
    statline: "Statline", duo: "Two-player night", live_statline: "Live milestone", matchup_injury_report: "Injury report", player_status: "Player status", player_available: "Available tonight", lineup: "Lineup alert", tournament: "Tournament",
    standings: "Standings", records: "Records" };

  const st = { tab: "draft", overview: null, list: null, events: null, id: null, story: null, error: "", busy: false,
    notice: null, form: null, showSettings: false, settingsTab: "general", samples: null, showX: false, news: null, creating: false, preview: "x", xNotice: null };

  function toast(msg) { if (auth() && auth().toast) auth().toast(msg); }

  async function call(path, opts = {}) {
    try { return await auth().api(path, opts); }
    catch (e) { throw new Error(e.message || "Something went wrong."); }
  }

  /* ---------- Loading ---------- */
  async function loadOverview() {
    try { st.overview = await call("/api/studio/overview"); } catch (e) { st.error = e.message; }
  }

  // Refreshing keeps what's on screen until the new data arrives (no flash of "Loading…", no collapsing
  // page); only a tab switch clears the list, and the list area keeps a minimum height while it loads.
  let listSeq = 0;
  async function loadList({ fresh = false } = {}) {
    const seq = ++listSeq;
    const tab = st.tab;
    if (fresh) { st.list = null; st.events = null; st.news = null; render(); }
    let list = st.list, events = st.events, news = st.news, error = "";
    try {
      if (tab === "events") events = (await call("/api/studio/events")).events;
      else if (tab === "news") news = await call("/api/studio/news");
      else if (tab === "graphics") st.samples = st.samples || (await call("/api/studio/art-samples")).samples;
      else list = (await call(`/api/studio/stories?status=${tab}`)).stories;
    } catch (e) { error = e.message; }
    if (seq !== listSeq || tab !== st.tab || st.id) return;     // a newer load or another view took over
    Object.assign(st, { list, events, news, error });
    render();
  }

  async function loadStory({ keepEdits = false } = {}) {
    const id = st.id;
    let story, error = "";
    try { story = await call(`/api/studio/stories/${id}`); } catch (e) { error = e.message; }
    if (st.id !== id) return;
    st.error = error;
    if (story) {
      // Don't throw away what the admin is typing when the same story is re-fetched in the background.
      if (!(keepEdits && st.form && st.story && st.story.id === story.id && Object.keys(changed()).length)) st.form = null;
      st.story = story;
    } else if (!keepEdits) st.story = null;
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
        <button class="sr-pill sr-pill--btn ${x && x.connected ? (x.handle_mismatch ? "is-warn" : "is-ok") : "is-off"}" type="button" data-sr="x-panel" title="X account">${x && x.connected ? `X connected${x.account || x.handle ? ` · @${esc(x.account || x.handle)}` : ""}` : "Connect X"}</button>
        <span class="sr-pill">Writer: ${esc(w ? (w.using === "template" ? "Bluff templates (free)" : w.using === "anthropic" ? "Claude" : "OpenAI") : "…")}</span>
        ${o && o.paused ? `<button class="sr-pill sr-pill--btn is-danger" type="button" data-sr="open-auto" id="srPaused">Automatic posting paused</button>` : ""}
        ${o && o.pinned ? `<a class="sr-pill sr-pill--btn" href="#studio/${o.pinned.id}" title="The pinned Top Story">Pinned: ${esc(o.pinned.headline.slice(0, 40))}${o.pinned.headline.length > 40 ? "…" : ""}</a>` : ""}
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
      <span class="sr-card__body">
        <span class="sr-card__top"><span class="story-tag">${esc(KIND[s.kind] || s.kind)}</span>${s.pinned ? `<span class="sr-pill is-ok">Pinned</span>` : ""}${s.needs_check ? `<span class="sr-pill is-warn">Check X</span>` : ""}${s.auto ? `<span class="sr-pill is-ok">Auto-published</span>` : ""}${s.stale ? `<span class="sr-pill is-warn" title="${esc(s.stale)}">Stale</span>` : ""}${s.problems && s.problems.length ? `<span class="sr-pill is-warn">${s.problems.length} to fix</span>` : ""}</span>
        <b>${esc(s.headline)}</b>
        <small>${esc(s.writer === "manual" ? "Manual" : s.writer.startsWith("template") ? "Template" : "AI")} · ${esc(ago(s.status === "published" ? s.published_at : s.updated_at))}</small>
      </span></a></li>`;
  }

  function eventsHTML() {
    if (!st.events) return `<p class="g-muted sr-loading">Loading…</p>`;
    if (!st.events.length) return `<p class="g-muted">Nothing detected yet. The Sportsroom checks finished games every 10 minutes.</p>`;
    return `<table class="sr-events"><thead><tr><th>Score</th><th>Event</th><th>Who</th><th>Line</th><th>Status</th><th></th></tr></thead><tbody>
      ${st.events.map((e) => `<tr><td><b>${e.score}</b></td><td>${esc(KIND[e.kind] || e.kind)}<small>${esc(e.date)}</small></td><td>${esc(e.who || "")}</td>
        <td>${e.line ? `${e.line.pts}/${e.line.reb}/${e.line.ast}` : ""}</td>
        <td>${esc(e.status)}${e.reason ? `<small>${esc(e.reason)}</small>` : ""}</td>
        <td>${e.story_id ? `<a class="g-linkbtn" href="#studio/${e.story_id}">Open</a>` : e.status !== "drafting" ? `<button class="g-linkbtn" type="button" data-sr="draft-event" data-id="${e.id}">Draft it</button>` : ""}</td></tr>`).join("")}
    </tbody></table>`;
  }

  function settingsHTML() {
    const o = st.overview;
    const c = o && o.config;
    if (!c) return "";
    const num = (path, label, hint) => {
      const v = path.split(".").reduce((o, k) => o[k], c);
      return `<label class="sr-field"><span>${label}</span><input class="acct-input" type="number" data-cfg="${path}" value="${esc(v)}">${hint ? `<small>${hint}</small>` : ""}</label>`;
    };
    const tabBtn = (k, label) => `<button class="acct-tab${st.settingsTab === k ? " is-active" : ""}" type="button" data-sr="settings-tab" data-v="${k}" ${st.settingsTab === k ? 'aria-current="page"' : ""}>${label}</button>`;
    return `<section class="g-panel sr-settings" id="srSettings">
      <div class="g-panel__head"><h2 class="g-panel__title">Sportsroom settings</h2><button class="g-linkbtn" type="button" data-sr="settings">Close</button></div>
      <nav class="acct-tabs sr-settings__tabs" aria-label="Settings sections">${tabBtn("general", "General")}${tabBtn("auto", "Automatic posting")}</nav>
      ${st.settingsTab === "auto" ? autoHTML() : `<div class="sr-settings__grid">
        <label class="sr-field"><span>Writer</span><select data-cfg="writer">${["auto", "anthropic", "openai", "template"].map((v) => `<option value="${v}" ${c.writer === v ? "selected" : ""}>${{ auto: "Auto (AI if a key is set)", anthropic: "Claude", openai: "OpenAI", template: "Templates only (free)" }[v]}</option>`).join("")}</select></label>
        <label class="sr-field sr-field--check"><input type="checkbox" data-cfg="enabled" ${c.enabled ? "checked" : ""}><span>Look for stories automatically</span></label>
        ${num("performance.min_rating", "Performance rating needed for review", "See the formula in sportsroom/performance.py; 30+ points is always reviewed")}
        <label class="sr-field sr-field--check"><input type="checkbox" data-cfg="performance.duos" ${c.performance.duos ? "checked" : ""}><span>Combine two teammates' big nights into one story</span></label>
        <label class="sr-field sr-field--check"><input type="checkbox" data-cfg="performance.live" ${c.performance.live ? "checked" : ""}><span>In-game milestones (40 points, 50 points, triple-doubles)</span></label>
        ${num("min_score", "Priority needed for a draft", "Higher = pickier")}
        ${num("player.scoring_abs", "Points that are always a story")}
        ${num("player.breakout_over_avg", "Breakout: points above season average")}
        ${num("player.breakout_min", "Breakout: at least this many points")}
        ${num("team.blowout_margin", "Blowout margin")}
        ${num("team.comeback_deficit", "Comeback deficit")}
        <label class="sr-field sr-field--check"><input type="checkbox" data-cfg="x_long_posts" ${c.x_long_posts ? "checked" : ""}><span>Bluff's X account has Premium (posts longer than 280 characters)</span></label>
        <label class="sr-field sr-field--check"><input type="checkbox" data-cfg="injury_report.enabled" ${c.injury_report.enabled ? "checked" : ""}><span>Team vs. team injury report before each game</span></label>
        ${num("injury_report.hours_before_tip", "Injury report: hours before tip-off")}
        <label class="sr-field sr-field--check"><input type="checkbox" data-cfg="player_status.enabled" ${c.player_status.enabled ? "checked" : ""}><span>Player status updates (game day, every rostered player, each its own post)</span></label>
        <label class="sr-field sr-field--check"><input type="checkbox" data-cfg="lineups.enabled" ${c.lineups.enabled ? "checked" : ""}><span>Confirmed lineup alerts</span></label>
        <label class="sr-field sr-field--check"><input type="checkbox" data-cfg="tournament.enabled" ${c.tournament.enabled ? "checked" : ""}><span>NBA Cup, Play-In and playoff updates</span></label>
        <label class="sr-field sr-field--check"><input type="checkbox" data-cfg="standings.enabled" ${c.standings.enabled ? "checked" : ""}><span>New No. 1 seeds</span></label>
        <label class="sr-field sr-field--check"><input type="checkbox" data-cfg="records.enabled" ${c.records.enabled ? "checked" : ""}><span>Surprising team stretches</span></label>
        <label class="sr-field sr-field--check"><input type="checkbox" data-cfg="stretch.enabled" ${c.stretch.enabled ? "checked" : ""}><span>Multi-game recaps</span></label>
        ${num("stretch.min_avg_pts", "Recap: points per game over the stretch")}
        <label class="sr-field sr-field--check"><input type="checkbox" data-cfg="availability.enabled" ${c.availability.enabled ? "checked" : ""}><span>Injury, return and roster-move stories</span></label>
        ${num("availability.min_ppg", "Injury/return stories: player scores at least (PPG)")}
        <label class="sr-field sr-field--check"><input type="checkbox" data-cfg="news.enabled" ${c.news.enabled ? "checked" : ""}><span>News sources (X API, ~$0.005 per post read)</span></label>
        ${num("news.min_relevance", "News: relevance needed for a draft")}
        ${num("news.monthly_read_cap", "News: most posts read per month", "Reading stops here (cost control)")}
        <label class="sr-field sr-field--check"><input type="checkbox" data-cfg="tournament.previews" ${c.tournament.previews ? "checked" : ""}><span>Tournament game previews (as the games approach)</span></label>
        ${num("tournament.preview_hours_before", "Tournament previews: hours before the first tip-off")}
        ${num("home_limit", "Stories on the homepage", "The pinned story leads; every story stays on the Stories page")}
        ${num("story_ttl_hours", "Stories leave the site after (hours)", "Upcoming-game stories stay until the games are played")}
        ${num("max_event_age_hours", "Old news: ignore developments older than (hours)")}
      </div>
      <div class="sr-fresh"><p class="acct-hint">Fresh start: ${o && o.baseline ? `detection has counted only what happened since ${esc(new Date(o.baseline).toLocaleString())}.` : "not set yet (it's set when the server starts)."}
        Starting fresh again sets aside everything detected so far and any unreviewed Sportsroom drafts (published stories are kept).</p>
        <button class="btn btn--ghost btn--sm" type="button" data-sr="fresh-start">Start fresh from now</button></div>
      <div class="btn-row"><button class="btn btn--accent btn--sm" type="button" data-sr="save-settings">Save settings</button></div>`}
    </section>`;
  }

  // Automatic posting: a Kill Switch over everything, then one switch per category. Both save the moment
  // they're flipped (no redeploy). A story only publishes itself after passing every check (verified data,
  // fact check, nothing missing, fits one post, still timely); otherwise it waits for approval.
  function autoHTML() {
    const o = st.overview || {};
    const paused = !!o.paused;
    const cats = o.categories || [];
    const badge = (c) => c.locked ? ["Always needs approval", ""]
      : paused && c.auto ? ["Paused (Kill Switch)", "is-danger"] : c.auto ? ["Auto-publish", "is-ok"] : ["Manual approval", ""];
    return `<div class="sr-auto${paused ? " is-paused" : ""}" id="srAuto">
      <div class="sr-kill${paused ? " is-on" : ""}">
        <div><h3 class="sr-auto__title">Kill Switch</h3>
          <p class="acct-hint">${paused ? "<b>On: nothing is being posted automatically.</b> New stories are still detected and drafted, and wait for your approval. Turn it off to go back to the category choices below (they're kept as they are)."
            : "Off: categories set to Auto-publish post by themselves once every check passes. Turn this on to stop all automatic posting immediately."}</p></div>
        <button class="btn ${paused ? "btn--accent" : "btn--danger"}" type="button" data-sr="kill" data-v="${paused ? "off" : "on"}" id="srKill" aria-pressed="${paused}">${paused ? "Resume automatic posting" : "Stop all automatic posting"}</button>
      </div>
      <h3 class="sr-auto__title">By category</h3>
      <p class="acct-hint">Auto-publish: new posts go to X by themselves once every check passes; anything that fails a check waits for you. Manual approval: you approve and publish as usual.${paused ? " The Kill Switch is on, so nothing posts by itself right now." : ""}</p>
      <ul class="sr-auto__list">${cats.map((c) => { const [label, tone] = badge(c); return `<li class="sr-auto__row${c.auto && !paused ? " is-auto" : ""}${c.auto && paused ? " is-held" : ""}">
        <label class="sr-field--check"><input type="checkbox" data-auto-cat="${esc(c.key)}" ${c.auto ? "checked" : ""} ${c.locked ? "disabled" : ""}>
          <span>${esc(c.label)}</span></label>
        <span class="sr-pill ${tone}" data-auto-badge>${label}</span></li>`; }).join("")}</ul>
    </div>`;
  }

  // Graphics: the website's story graphics drawn from sample stories (never published, never sent to X).
  function graphicsHTML() {
    if (!st.samples) return `<p class="g-muted sr-loading">Loading…</p>`;
    const A = window.BluffStoryArt;
    return `<p class="acct-hint">How story graphics look on Bluff's website (Top Stories, the Stories page, story pages). Sample data, drawn by the same code as real stories.
      These graphics are for the website only: posts on X stay text-only.</p>
      <div class="sr-samples">${st.samples.map((x) => `<figure class="sr-sample" data-sample="${esc(x.key)}"><figcaption><b>${esc(x.label)}</b><small>${esc(x.note)}</small></figcaption>
        <div class="sr-sample__art">${A ? A.html(x.art) : ""}</div></figure>`).join("")}</div>`;
  }

  function newHTML() {
    return `<section class="g-panel sr-new">
      <div class="g-panel__head"><h2 class="g-panel__title">New story</h2><button class="g-linkbtn" type="button" data-sr="new">Close</button></div>
      <form data-sr-form="new" class="sr-form">
        <label class="sr-field"><span>Headline</span><input class="acct-input" name="headline" maxlength="90" required></label>
        <label class="sr-field"><span>Description (website)</span><textarea class="acct-input" name="description" rows="3" maxlength="1200"></textarea></label>
        <label class="sr-field"><span>X post (text only)</span><textarea class="acct-input" name="caption" rows="5" required></textarea></label>
        <label class="sr-field"><span>Hashtags (optional)</span><input class="acct-input" name="hashtags" value=""></label>
        <p class="acct-hint">Manual stories aren't fact-checked against Bluff's data, so double-check every number before you approve.</p>
        <div class="btn-row"><button class="btn btn--accent" type="submit">Create draft</button></div>
      </form></section>`;
  }

  function xPanelHTML() {
    const x = (st.overview && st.overview.x) || {};
    const note = st.xNotice ? `<p class="${st.xNotice.tone === "error" ? "form-error" : "acct-ok"}">${esc(st.xNotice.text)}</p>` : "";
    let body;
    if (x.auth === "oauth1") body = `<p>Bluff posts with the OAuth 1.0a keys in the server environment${x.handle ? ` as <b>@${esc(x.handle)}</b>` : ""}.</p>`;
    else if (x.connected) body = `<p>Posting as <b>@${esc(x.account || x.handle || "?")}</b>${x.connected_at ? ` · connected ${esc(ago(x.connected_at))}` : ""}.
        Posts are text only.</p>
        ${x.handle_mismatch ? `<p class="form-error">This is not @${esc(x.handle)} (X_ACCOUNT_HANDLE). Disconnect and sign in to X as @${esc(x.handle)}.</p>` : ""}
        <div class="btn-row"><button class="btn btn--ghost btn--sm" type="button" data-sr="x-connect">Reconnect</button>
        <button class="btn btn--ghost btn--sm" type="button" data-sr="x-disconnect">Disconnect</button></div>`;
    else if (x.can_connect) body = `<p>Sign in to X once as <b>@${esc(x.handle || "your Bluff account")}</b> and approve Bluff. Bluff then posts the stories you approve, as text. The sign-in stays on the server and refreshes itself.</p>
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
    if (!n) return `<p class="g-muted sr-loading">Loading…</p>`;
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

  function listHTML() {
    return `${header()}${st.showX ? xPanelHTML() : ""}${st.showSettings ? settingsHTML() : ""}${st.creating ? newHTML() : ""}${tabs()}
      ${st.error ? `<p class="form-error">${esc(st.error)}</p>` : ""}
      ${st.tab === "events" ? eventsHTML() : st.tab === "news" ? newsHTML() : st.tab === "graphics" ? graphicsHTML() : !st.list ? `<p class="g-muted sr-loading">Loading…</p>` : st.list.length ? `<ul class="sr-grid">${st.list.map(card).join("")}</ul>`
        : `<p class="g-muted sr-empty">${{ draft: "No drafts waiting. Scan for stories, or write one.", approved: "Nothing approved and waiting.", published: "Nothing published yet.",
          failed: "No failed publishes.", rejected: "Nothing rejected.", archived: "Nothing archived.", expired: "No expired stories. Stories leave the site 72 hours after publishing (upcoming-game stories once the games are played)." }[st.tab]}</p>`}`;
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
      ${s.follow_up && s.x_thread_mode === "reply" && s.follow_up.x_post_id ? `<p class="sr-x__reply">Replying to @${esc((st.overview && st.overview.x && st.overview.x.handle) || "bluff")} · under “${esc(s.follow_up.headline)}”</p>` : ""}
      <p class="sr-x__text">${esc(text).replace(/(#\w+)/g, '<span class="sr-x__tag">$1</span>')}</p>
      <div class="sr-x__foot">${counter(text, postMax())} <span>${xLen(text) <= postMax() ? "Text-only post · fits" : "Too long for X"}</span></div></div>`;
  }

  function homePreview(s, f) {
    return `<div class="sr-homeprev">${s.art ? `<p class="acct-hint">The graphic is for Bluff's website only. The X post is text only.</p>` : ""}<article class="feature feature--story">
      <span class="feature__media feature__media--post">${s.art && window.BluffStoryArt ? window.BluffStoryArt.html(s.art) : `<span class="post-card">${esc(f.caption)}</span>`}</span>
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

  function followUpHTML(s) {
    const f = s.follow_up;
    if (!f) return "";
    const editable = ["draft", "approved", "failed"].includes(s.status);
    const onX = !!f.x_post_id;
    return `<section class="g-panel"><h2 class="g-panel__title">Follow-up</h2>
      <p>Updates <a href="#studio/${f.id}">“${esc(f.headline)}”</a>${f.x_url ? ` · <a href="${esc(f.x_url)}" target="_blank" rel="noopener noreferrer">Bluff's post on X</a>` : ""}.</p>
      ${onX ? `<div class="sr-seg" role="radiogroup" aria-label="How to post on X">
          <label class="sr-field--check"><input type="radio" name="thread" value="reply" data-sr-thread ${s.x_thread_mode === "reply" ? "checked" : ""} ${editable ? "" : "disabled"}><span>Reply under the earlier post (keeps the story in one thread)</span></label>
          <label class="sr-field--check"><input type="radio" name="thread" value="standalone" data-sr-thread ${s.x_thread_mode === "standalone" ? "checked" : ""} ${editable ? "" : "disabled"}><span>Post on its own</span></label></div>
        <p class="acct-hint">X only allows quote posts through its API on the Enterprise plan. To quote instead: approve this story, quote Bluff's earlier post yourself on X with this text, then paste your post's link here so Bluff records it as published.</p>
        ${s.status === "approved" ? `<form class="acct-inline" data-sr-form="record"><input class="acct-input" name="url" placeholder="https://x.com/…/status/…" aria-label="Link to your quote post"><button class="btn btn--ghost btn--sm" type="submit">I quoted it: save the link</button></form>` : ""}`
        : `<p class="acct-hint">The earlier story wasn't posted to X, so this one posts on its own.</p>`}</section>`;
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
      out.push(s.pinned ? b("unfeature", "Unpin") : b("feature", "Pin as Top Story"));
      out.push(s.archived ? b("unarchive", "Show in Top Stories again") : b("archive", "Archive (hide from Top Stories)"));
      if (s.x_url) out.push(`<a class="btn btn--ghost" href="${esc(s.x_url)}" target="_blank" rel="noopener noreferrer">Open on X</a>`);
      out.push(`<a class="btn btn--ghost" href="#stories/${encodeURIComponent(s.slug)}">Open story page</a>`);
    }
    if (["published", "expired", "failed", "approved"].includes(s.status)) out.push(b("delete-story", "Delete story", "btn--ghost sr-danger"));
    return out.join("");
  }

  function editorHTML() {
    const s = st.story;
    if (!s) return `<a class="g-back" href="#studio">‹ Content Studio</a><p class="g-muted">${esc(st.error || "Loading…")}</p>`;
    const f = st.form || (st.form = { headline: s.headline, description: s.description, caption: s.caption, hashtags: s.hashtags });
    const editable = ["draft", "approved", "failed"].includes(s.status);
    const dis = editable ? "" : "disabled";
    const check = s.needs_check ? `<div class="sr-alert"><b>A publish attempt may have reached X.</b> Open the Bluff account and look for this post before doing anything else.
        <form class="acct-inline" data-sr-form="record"><input class="acct-input" name="url" placeholder="https://x.com/…/status/…" aria-label="Post link"><button class="btn btn--ghost btn--sm" type="submit">It posted: save the link</button></form>
        <button class="g-linkbtn" type="button" data-sr="publish-confirm">It didn't post: publish again</button></div>` : "";
    return `<a class="g-back" href="#studio">‹ Content Studio</a>
      <div class="sr-edit__head"><span class="story-tag">${esc(KIND[s.kind] || s.kind)}</span><span class="sr-pill sr-pill--${esc(s.status)}">${esc(s.status)}${s.archived ? " · archived" : ""}</span>
        ${s.pinned ? `<span class="sr-pill is-ok">Pinned Top Story</span>` : ""}
        ${s.stale ? `<span class="sr-pill is-warn" data-stale>Stale</span>` : ""}
        <small class="g-muted">Created ${esc(ago(s.created_at))}${s.published_at ? ` · Published ${esc(ago(s.published_at))}` : ""}${s.expires_at && s.status === "published" ? ` · Leaves the site ${esc(new Date(s.expires_at).toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" }))}` : ""}</small></div>
      ${st.notice ? `<p class="sr-notice ${st.notice.tone === "error" ? "is-error" : ""}" role="status">${esc(st.notice.text)}</p>` : ""}
      ${check}
      ${s.stale ? `<p class="sr-notice is-error" data-stale-warning role="status">${esc(s.stale)}. It won't be posted automatically; approving or publishing it asks you to confirm first.</p>` : ""}
      ${s.problems.length ? `<ul class="sr-problems">${s.problems.map((p) => `<li>${esc(p)}</li>`).join("")}</ul>` : ""}
      ${(s.review || []).length ? `<ul class="sr-review">${s.review.map((r, i) => `<li class="${r.resolved ? "is-done" : r.blocking ? "is-blocking" : ""}">
        ${r.blocking && !r.resolved ? "<b>Must review:</b> " : ""}${esc(r.text)}${r.resolved ? " <small>(reviewed)</small>" : editable ? ` <button class="g-linkbtn" type="button" data-sr="resolve" data-v="${i}">Mark reviewed</button>` : ""}</li>`).join("")}</ul>` : ""}
      <div class="sr-edit">
        <div class="sr-edit__main">
          <div class="sr-form">
            <label class="sr-field"><span>Headline ${counter(f.headline, 90)}</span><input class="acct-input" data-f="headline" maxlength="90" value="${esc(f.headline)}" ${dis}></label>
            <label class="sr-field"><span>Description (website)</span><textarea class="acct-input" data-f="description" rows="4" ${dis}>${esc(f.description)}</textarea></label>
            <label class="sr-field"><span>X post <small class="g-muted">Text only. No links: a post with a link costs $0.20 instead of $0.015</small></span><textarea class="acct-input sr-caption" data-f="caption" rows="9" ${dis}>${esc(f.caption)}</textarea></label>
            <label class="sr-field"><span>Hashtags <small class="g-muted">Optional, off by default</small></span><input class="acct-input" data-f="hashtags" value="${esc(f.hashtags)}" ${dis}></label>
          </div>
          <div class="btn-row sr-actions">${actionsHTML(s)}${editable && s.kind !== "manual" ? `<button class="btn btn--ghost" type="button" data-sr="regen-text" ${st.busy ? "disabled" : ""}>Rewrite text</button>` : ""}</div>
          ${s.attempts.length ? `<section class="sr-attempts"><h3>Publishing attempts</h3><ul>${s.attempts.map((a) => `<li><b>${esc(a.status)}</b> · ${esc(ago(a.started_at))}${a.post_url ? ` · <a href="${esc(a.post_url)}" target="_blank" rel="noopener noreferrer">post</a>` : ""}${a.error ? `<small>${esc(a.error)}</small>` : ""}</li>`).join("")}</ul></section>` : ""}
        </div>
        <aside class="sr-edit__side">
          <div class="segmented segmented--sm sr-prev-tabs" role="tablist">${[["x", "X preview"], ["home", "Homepage preview"]].map(([k, l]) => `<button class="segmented__btn" role="tab" type="button" aria-selected="${st.preview === k}" data-sr="preview" data-v="${k}">${l}</button>`).join("")}</div>
          <div data-preview>${st.preview === "x" ? xPreview(s, f) : homePreview(s, f)}</div>
          ${followUpHTML(s)}
          ${sourcesHTML(s)}
          ${factsHTML(s)}
          <details class="sr-history"><summary>History (${(s.history || []).length})</summary><ul>${(s.history || []).map((h) => `<li><b>${esc(h.action)}</b>${h.field ? ` · ${esc(h.field)}` : ""} · ${esc(ago(h.at))}${h.after && h.action === "edit" ? `<small>${esc(String(h.after).slice(0, 120))}</small>` : ""}</li>`).join("")}</ul></details>
        </aside>
      </div>`;
  }

  function render() {
    const a = auth();
    if (!a || !a.signedIn) { lastHTML = ""; root.innerHTML = `<h1 class="page-title">Content Studio</h1><p class="page-lede">Log in with an admin account.</p>`; return; }
    if (!a.user || !a.user.is_admin) { lastHTML = ""; root.innerHTML = `<h1 class="page-title">Content Studio</h1><p class="page-lede">This area is for Bluff admins.</p>`; return; }
    const html = st.id ? editorHTML() : listHTML();
    if (html === lastHTML) return;              // nothing changed: leave the DOM (and the caret, scroll, open panels) alone
    lastHTML = html;
    const active = document.activeElement && root.contains(document.activeElement) ? document.activeElement : null;
    const focus = active ? active.dataset.f : null;
    const caret = focus ? [active.selectionStart, active.selectionEnd, active.scrollTop] : null;
    const openDetails = [...root.querySelectorAll("details[open]")].map((d) => d.className);
    const y = window.scrollY;
    root.innerHTML = html;
    openDetails.forEach((c) => { const d = root.querySelector(`details.${c.split(" ")[0]}`); if (d) d.open = true; });
    if (focus) { const el = root.querySelector(`[data-f="${focus}"]`); if (el) { el.focus({ preventScroll: true }); try { el.setSelectionRange(caret[0], caret[1]); el.scrollTop = caret[2]; } catch (e) { /* ignore */ } } }
    if (window.scrollY !== y) window.scrollTo(0, y);
  }
  let lastHTML = "";

  function refreshPreview() {
    const box = root.querySelector("[data-preview]");
    if (box && st.story) box.innerHTML = st.preview === "x" ? xPreview(st.story, st.form) : homePreview(st.story, st.form);
    const head = root.querySelector('[data-f="headline"]');
    if (head) { const c = head.parentElement.querySelector(".sr-count"); if (c) c.outerHTML = counter(st.form.headline, 90); }
  }

  /* ---------- Actions ---------- */
  // One render when the action ends. While it runs, only the buttons are disabled in place, so the page
  // doesn't re-draw (and jump) twice for every click.
  async function act(fn, ok) {
    st.busy = true; st.notice = null;
    root.querySelectorAll("button, input, textarea, select").forEach((el) => { if (!el.disabled) { el.disabled = true; el.dataset.busy = "1"; } });
    try { const r = await fn(); if (r && r.id) { st.story = r; st.form = null; } if (ok) st.notice = { tone: "ok", text: typeof ok === "function" ? ok(r) : ok }; }
    catch (e) { st.notice = { tone: "error", text: e.message }; }
    st.busy = false;
    lastHTML = "";
    render();
    loadOverview().then(render);
  }

  function changed() {
    const s = st.story, f = st.form;
    const out = {};
    ["headline", "description", "caption", "hashtags"].forEach((k) => { if ((f[k] || "") !== (s[k] || "")) out[k] = f[k]; });
    return out;
  }

  root.addEventListener("input", (e) => {
    const k = e.target.dataset.f;
    if (k && st.form) { st.form[k] = e.target.value; refreshPreview(); }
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
    }
  });

  root.addEventListener("change", async (e) => {
    if (e.target.matches("[data-auto-cat]")) {        // saved the moment it's flipped; takes effect on the next scan
      const key = e.target.dataset.autoCat, on = e.target.checked;
      e.target.disabled = true;
      try { await call("/api/studio/config", { method: "PUT", body: { auto_publish: { [key]: on } } }); await loadOverview();
        toast(`${on ? "Auto-publish" : "Manual approval"}: ${e.target.closest("label").textContent.trim()}`); }
      catch (err) { toast(err.message); }
      render();
      return;
    }
    if (e.target.matches("[data-sr-thread]")) {
      await act(() => call(`/api/studio/stories/${st.id}/thread`, { method: "POST", body: { mode: e.target.value } }),
        e.target.value === "reply" ? "Will post as a reply under the earlier post." : "Will post on its own.");
      return;
    }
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
    // A story past its moment (last night's performance, a report after tip-off) asks first: the admin
    // sees why it's stale and confirms before it's approved, restored or posted.
    const staleRetry = async (send) => {
      try { return await send(false); }
      catch (err) {
        if (!/^STALE:/.test(err.message)) throw err;
        if (!confirm(err.message.replace(/^STALE:\s*/, "") + "\n\nThis is a stale story. Continue anyway?")) throw new Error("Left as is: the story is stale.");
        return send(true);
      }
    };
    const decision = (action, reason) => staleRetry((override_stale) => call(`/api/studio/stories/${id}/decision`, { method: "POST", body: { action, reason, override_stale } }));
    if (what === "tab") { if (st.tab !== el.dataset.v) { st.tab = el.dataset.v; loadList({ fresh: true }); } }
    else if (what === "settings") { st.showSettings = !st.showSettings; render(); }
    else if (what === "settings-tab") { st.settingsTab = el.dataset.v; render(); }
    else if (what === "open-auto") { st.showSettings = true; st.settingsTab = "auto"; if (st.id) location.hash = "#studio"; render(); }
    else if (what === "kill") {
      const on = el.dataset.v === "on";
      try { await call("/api/studio/config", { method: "PUT", body: { auto_publish_paused: on } });
        toast(on ? "Automatic posting stopped. New stories wait for approval." : "Automatic posting resumed (category choices unchanged).");
        await loadOverview(); render(); }
      catch (err) { toast(err.message); }
    }
    else if (what === "fresh-start") {
      if (!confirm("Start fresh from now? Everything detected so far and any unreviewed Sportsroom drafts are set aside. Published stories stay.")) return;
      try { const r = await call("/api/studio/fresh-start", { method: "POST" }); toast(`Fresh start: ${r.events} events and ${r.drafts} drafts set aside.`); await loadOverview(); loadList({ fresh: true }); }
      catch (err) { toast(err.message); }
    }
    else if (what === "delete-story") {
      if (!confirm("Delete this story from Bluff for good? It leaves Top Stories, the Stories page and its own page. Its X post stays on X.")) return;
      try { await call(`/api/studio/stories/${id}?confirm=true`, { method: "DELETE" }); toast("Story deleted."); location.hash = "#studio"; }
      catch (err) { st.notice = { tone: "error", text: err.message }; render(); }
    }
    else if (what === "resolve") {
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
      root.querySelectorAll("#srSettings [data-cfg]:not(:disabled)").forEach((i) => {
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
      const msg = what === "publish-confirm" ? "You checked the Bluff account and this post is NOT there. Publish it now?" : "Post this story to Bluff's X account now (text only)? It will also appear in Top Stories.";
      if (!confirm(msg)) return;
      await act(() => staleRetry((override_stale) => call(`/api/studio/stories/${id}/publish`, { method: "POST", body: { confirm_retry: what === "publish-confirm", override_stale } })), "Published to X and added to Top Stories.");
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
      if (q.get("x") === "connected") st.xNotice = { tone: "ok", text: `Connected${q.get("account") ? ` as @${q.get("account")}` : ""}. Approved stories can now be published to X.` };
      else if (q.get("x") === "error") st.xNotice = { tone: "error", text: q.get("msg") || "X sign-in didn't finish." };
      if (q.get("x")) st.showX = true;
      history.replaceState(null, "", "#studio");
    }
    if (id) {
      const same = String(st.id) === id && st.story;
      if (!same) { st.id = Number(id); st.story = null; st.form = null; }
      render(); loadStory({ keepEdits: same });
    } else {
      const fresh = st.id !== null || !st.list;
      st.id = null; st.story = null;
      render(); loadList({ fresh });
    }
    loadOverview().then(render);
  }

  function syncMenu() {
    const item = document.getElementById("menuStudio");
    if (item) item.hidden = !(auth() && auth().user && auth().user.is_admin);
  }

  window.addEventListener("hashchange", onRoute);
  // bluff:auth fires on every account refresh (inbox polling, credits, tab focus). Only a real change of who is
  // signed in (or of admin rights) should reload the Studio; anything else used to blank and redraw the whole page.
  let who = null;
  const whoNow = () => { const a = auth(); return a && a.user ? `${a.user.id}:${a.user.is_admin ? 1 : 0}` : "-"; };
  window.addEventListener("bluff:auth", () => {
    syncMenu();
    const now = whoNow();
    if (now === who) return;
    who = now;
    if ((location.hash || "").startsWith("#studio")) { lastHTML = ""; onRoute(); }
  });
  syncMenu();
  who = whoNow();
  onRoute();
})();
