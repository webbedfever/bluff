/* Bluff — admin Analytics, Resources tab (#analytics/resources).
 *
 * Draws what backend/admin_analytics.py /resources returns. Every figure says where it comes from:
 *   Provider  - the service's own API (Neon, Render, Brevo) or the quota headers it sends back
 *   Postgres  - measured by the database itself
 *   Bluff     - counted by Bluff's server since this tracking began (no history before that)
 *   Estimate  - worked out by Bluff (e.g. when the database was probably awake)
 * Charts: one bar per hour / day / month; periods before tracking began are drawn as an empty dashed
 * baseline, never as zero. Series colors are a validated colorblind-safe order (blue, orange, aqua,
 * yellow, magenta); single-series charts use Bluff's amber accent like the rest of Analytics.
 */
(function () {
  "use strict";

  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const num = (n) => (n == null ? "—" : Number(n).toLocaleString());
  const SERIES = ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b"];
  const ACCENT = "var(--accent)";
  const NAMES = { espn: "ESPN", propline: "PropLine", brevo: "Brevo", x: "X", azure: "Azure", openai: "OpenAI", anthropic: "Anthropic",
    api_sports: "API-Sports", push: "Web push", stripe: "Stripe", twilio: "Twilio", neon_api: "Neon API", render_api: "Render API", other: "Other" };

  function bytes(n) {
    if (n == null) return "—";
    const u = ["B", "KB", "MB", "GB", "TB"];
    let i = 0, v = Number(n);
    while (v >= 1024 && i < u.length - 1) { v /= 1024; i += 1; }
    return `${v >= 100 || i === 0 ? Math.round(v) : v.toFixed(v >= 10 ? 1 : 2)} ${u[i]}`;
  }
  const fmt = (v, unit) => (unit === "bytes" ? bytes(v) : unit === "MB" ? `${num(Math.round(v))} MB` : unit === "CU-hours" ? `${Number(v).toFixed(1)} CU-h` : num(v));

  function badge(source) {
    const kind = /api|provider|headers/i.test(source) ? "provider" : /postgres|sqlite/i.test(source) ? "db" : /estimate/i.test(source) ? "est" : "bluff";
    return `<span class="res-src res-src--${kind}" title="Where this number comes from">${esc(source)}</span>`;
  }

  // ---------- Meters ----------

  function meter(m, big) {
    const pct = m.pct == null ? null : Math.min(100, m.pct);
    const level = pct == null ? "" : pct >= 90 ? " is-crit" : pct >= 75 ? " is-warn" : "";
    const status = pct == null ? "" : pct >= 90 ? `<span class="res-flag res-flag--crit">⚠ Near the limit</span>` : pct >= 75 ? `<span class="res-flag res-flag--warn">▲ Over 75%</span>` : "";
    return `<div class="res-meter${big ? " res-meter--big" : ""}${level}">
      <div class="res-meter__top"><span class="res-meter__label">${esc(m.label)}</span>${badge(m.source)}</div>
      ${big ? `<div class="res-figs">
          <div><span>Used</span><b>${esc(fmt(m.used, m.unit))}</b></div>
          <div><span>Plan total</span><b>${esc(m.limit ? fmt(m.limit, m.unit) : "No cap")}</b></div>
          <div><span>Remaining</span><b>${esc(m.remaining != null ? fmt(m.remaining, m.unit) : "—")}</b></div>
          <div><span>% used</span><b>${pct == null ? "—" : `${m.pct}%`}</b></div></div>`
        : `<div class="res-meter__nums"><b>${esc(fmt(m.used, m.unit))}</b>${m.limit ? ` <span>of ${esc(fmt(m.limit, m.unit))}</span>` : ""}${pct != null ? ` <em>${m.pct}%</em>` : ""}</div>`}
      ${m.limit ? `<div class="res-bar" role="meter" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${pct || 0}" aria-label="${esc(m.label)}"><span style="width:${Math.max(pct || 0, 0.6)}%"></span></div>` : ""}
      ${status}${m.note ? `<small class="res-meter__note">${esc(m.note)}</small>` : ""}
    </div>`;
  }

  // ---------- Bar charts (SVG) ----------

  function niceMax(v) {
    if (v <= 0) return 1;
    const p = Math.pow(10, Math.floor(Math.log10(v)));
    for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= v) return m * p;
    return 10 * p;
  }
  function label(t, range) {
    if (range === "hourly") { const d = new Date(t); return d.toLocaleTimeString(undefined, { hour: "numeric" }); }
    if (range === "daily") { const d = new Date(`${t}T12:00:00Z`); return d.toLocaleDateString(undefined, { month: "short", day: "numeric" }); }
    const d = new Date(`${t}-15T12:00:00Z`); return d.toLocaleDateString(undefined, { month: "short", year: "2-digit" });
  }

  /* rows: [{t, recorded, ...}], series: [{key, label, color, get(row)}], opts: {title, note, source, unit, limit} */
  function chart(rows, series, opts, range) {
    const W = 600, H = 220, L = 48, R = 8, T = 12, B = 30;
    const pw = W - L - R, ph = H - T - B;
    const totals = rows.map((r) => (r.recorded ? series.reduce((a, s) => a + (s.get(r) || 0), 0) : 0));
    const maxV = Math.max(opts.unit === "MB" ? 1 : 2, niceMax(Math.max(opts.limit || 0, ...totals) * (opts.limit ? 1.05 : 1)));
    const n = rows.length, slot = pw / Math.max(n, 1), bw = Math.max(2, Math.min(28, slot * 0.7));
    const y = (v) => T + ph - (v / maxV) * ph;
    const grid = [0, 0.5, 1].map((f) => {
      const v = maxV * f, yy = y(v);
      return `<line x1="${L}" x2="${W - R}" y1="${yy}" y2="${yy}" class="res-grid"/><text x="${L - 6}" y="${yy + 5}" class="res-axis" text-anchor="end">${esc(num(Math.round(v * 10) / 10))}</text>`;
    }).join("");
    const every = Math.ceil(n / (range === "hourly" ? 8 : range === "daily" ? 8 : 12));
    let bars = "", xl = "";
    rows.forEach((r, i) => {
      const cx = L + slot * i + slot / 2, x = cx - bw / 2;
      if (i % every === 0 || i === n - 1) xl += `<text x="${cx}" y="${H - 9}" class="res-axis" text-anchor="middle">${esc(label(r.t, range))}</text>`;
      const tipLines = [`<b>${esc(label(r.t, range))}${range === "hourly" ? " (UTC hour)" : ""}</b>`];
      if (!r.recorded) {
        bars += `<g class="res-mark" data-tip="${esc(tipLines[0] + "<br>Not recorded (before tracking began, or the server was asleep)")}">
          <rect x="${cx - slot / 2}" y="${T}" width="${slot}" height="${ph}" fill="transparent"/>
          <line x1="${x}" x2="${x + bw}" y1="${y(0)}" y2="${y(0)}" class="res-untracked"/></g>`;
        return;
      }
      let base = 0, segs = "";
      series.forEach((s, k) => {
        const v = s.get(r) || 0;
        tipLines.push(`<span class="res-dot" style="background:${s.color}"></span>${esc(s.label)}: ${esc(opts.fmt ? opts.fmt(v) : num(Math.round(v * 10) / 10))}`);
        if (!v) return;
        const y0 = y(base), y1 = y(base + v);
        const top = k === series.length - 1 || series.slice(k + 1).every((t) => !(t.get(r) || 0));
        const h = Math.max(1, y0 - y1 - (base > 0 ? 2 : 0));   // 2px gap between stacked segments
        const rr = top ? Math.min(4, bw / 2, h) : 0;
        const yt = y0 - (base > 0 ? 2 : 0) - h;
        segs += rr
          ? `<path d="M${x},${yt + h} V${yt + rr} Q${x},${yt} ${x + rr},${yt} H${x + bw - rr} Q${x + bw},${yt} ${x + bw},${yt + rr} V${yt + h} Z" fill="${s.color}"/>`
          : `<rect x="${x}" y="${yt}" width="${bw}" height="${h}" fill="${s.color}"/>`;
        base += v;
      });
      (opts.extra || []).forEach((e) => tipLines.push(esc(e(r))));
      bars += `<g class="res-mark" data-tip="${esc(tipLines.join("<br>"))}"><rect x="${cx - slot / 2}" y="${T}" width="${slot}" height="${ph}" fill="transparent"/>${segs}</g>`;
    });
    const limit = opts.limit ? `<line x1="${L}" x2="${W - R}" y1="${y(opts.limit)}" y2="${y(opts.limit)}" class="res-limit"/>
      <text x="${W - R}" y="${y(opts.limit) - 5}" class="res-axis res-axis--limit" text-anchor="end">Plan limit ${esc(opts.fmt ? opts.fmt(opts.limit) : num(opts.limit))}</text>` : "";
    const legend = series.length > 1 ? `<ul class="res-legend">${series.map((s) => `<li><span class="res-dot" style="background:${s.color}"></span>${esc(s.label)}</li>`).join("")}</ul>` : "";
    const empty = !rows.some((r) => r.recorded);
    return `<figure class="res-chart">
      <figcaption><b>${esc(opts.title)}</b>${badge(opts.source)}</figcaption>
      ${legend}
      ${empty ? `<p class="an-note">Nothing recorded yet for this range. Bluff started recording when this version was deployed.</p>` : ""}
      <svg viewBox="0 0 ${W} ${H}" class="res-svg" role="img" aria-label="${esc(opts.title)}">${grid}${limit}${bars}<line x1="${L}" x2="${W - R}" y1="${y(0)}" y2="${y(0)}" class="res-base"/>${xl}</svg>
      ${opts.note ? `<small class="res-chart__note">${esc(opts.note)}</small>` : ""}
    </figure>`;
  }

  function charts(d, range) {
    const rows = d.series[range] || [];
    const outTotals = {};
    rows.forEach((r) => Object.entries(r.out || {}).forEach(([k, v]) => { outTotals[k] = (outTotals[k] || 0) + v.n; }));
    const top = Object.keys(outTotals).sort((a, b) => outTotals[b] - outTotals[a]).filter((k) => k !== "other").slice(0, 4);
    const outSeries = top.map((k, i) => ({ key: k, label: NAMES[k] || k, color: SERIES[i], get: (r) => ((r.out || {})[k] || {}).n || 0 }));
    if (Object.keys(outTotals).some((k) => !top.includes(k))) {
      outSeries.push({ key: "rest", label: "Other", color: SERIES[4], get: (r) => Object.entries(r.out || {}).filter(([k]) => !top.includes(k)).reduce((a, [, v]) => a + v.n, 0) });
    }
    const per = range === "hourly" ? "hour" : range === "daily" ? "day" : "month";
    return `
      <div class="res-charts">
        ${chart(rows, [{ key: "requests", label: "Requests", color: ACCENT, get: (r) => r.requests }],
          { title: `Requests to Bluff's API, per ${per}`, source: "Bluff", extra: [(r) => `Errors (5xx): ${num(r.errors)}`, (r) => `Average: ${r.avg_ms == null ? "—" : `${r.avg_ms} ms`}`, (r) => `Over 1 s: ${num(r.slow)}`] }, range)}
        ${chart(rows, [
          { key: "people", label: "From people's requests", color: SERIES[0], get: (r) => r.db_queries_people },
          { key: "bg", label: "From background jobs", color: SERIES[1], get: (r) => r.db_queries_background }],
          { title: `Database queries, per ${per}`, source: "Bluff",
            note: "Every query wakes Neon if it's asleep. Background jobs now skip the database when nothing is happening." }, range)}
        ${chart(rows, [{ key: "awake", label: "Minutes awake", color: ACCENT, get: (r) => r.db_active_min }],
          { title: `Database awake time, per ${per} (minutes)`, source: "Estimate", extra: [(r) => `Wake-ups: ${num(r.db_wakes)}`],
            note: "Bluff's estimate from its own queries: time between queries less than 5 minutes apart. Neon also stays up 5 minutes after the last query, so its own compute figure is a little higher." }, range)}
        ${chart(rows, outSeries.length ? outSeries : [{ key: "none", label: "Calls", color: ACCENT, get: () => 0 }],
          { title: `Calls to outside services, per ${per}`, source: "Bluff" }, range)}
        ${chart(rows, [{ key: "rss", label: "Peak memory (MB)", color: ACCENT, get: (r) => r.rss_max_mb || 0 }],
          { title: `Server memory, highest each ${per}`, source: "Bluff", unit: "MB", limit: d.render.meters[0] && d.render.meters[0].limit, fmt: (v) => `${Math.round(v)} MB`,
            extra: [(r) => `CPU time: ${num(r.cpu_s)} s`, (r) => `Server starts: ${num(r.startups)}`],
            note: "Measured inside the server process. Going over the plan's memory makes Render restart the server." }, range)}
      </div>`;
  }

  // ---------- Sections ----------

  function connectNote(name, vars, why) {
    return `<p class="res-connect">${esc(name)} isn't connected, so its own usage figures aren't shown. To show them, add ${vars.map((v) => `<code>${esc(v)}</code>`).join(" and ")} on Render (${esc(why)}). No paid plan needed.</p>`;
  }

  function neonHTML(n) {
    const size = n.meters.find((m) => /Database size/.test(m.label));
    const provider = n.meters.filter((m) => m !== size);
    const period = n.period && n.period.start ? `Billing period ${new Date(n.period.start).toLocaleDateString()} – ${n.period.end ? new Date(n.period.end).toLocaleDateString() : "now"}` : "";
    return `<section class="an-block">
      <h2 class="an-h">Database · ${esc(n.plan)}</h2>
      ${n.connected ? `<p class="an-note">${esc(period)}. Neon's own numbers, refreshed every 10 minutes.</p>` : connectNote("Neon", ["NEON_API_KEY", "NEON_PROJECT_ID"], "a read-only API key from Neon's console, and the project ID")}
      ${n.error ? `<p class="an-error">Neon's API answered: ${esc(n.error)}</p>` : ""}
      <div class="res-storage">${size ? meter(size, true) : ""}</div>
      ${provider.length ? `<div class="res-meters">${provider.map((m) => meter(m)).join("")}</div>` : ""}
      <div class="an-stats">
        <div class="an-stat"><span class="an-stat__label">Wake-ups this month ${badge("Estimate")}</span><b class="an-stat__value">${num(n.recorded.wakes_month)}</b><span class="an-stat__note">times a query came after 5+ quiet minutes</span></div>
        <div class="an-stat"><span class="an-stat__label">Awake this month ${badge("Estimate")}</span><b class="an-stat__value">${num(n.recorded.active_hours_month)} h</b><span class="an-stat__note">≈ ${num(n.recorded.estimated_cu_hours_month_at_0_25)} CU-hours at 0.25 CU (excludes Neon's 5-minute idle tail)</span></div>
      </div>
      ${n.tables && n.tables.length ? `<details class="an-about"><summary>Largest tables ${badge("Postgres")}</summary><ul>${n.tables.map((t) => `<li><b>${esc(t.table)}</b>: ${esc(bytes(t.bytes))}</li>`).join("")}</ul></details>` : ""}
    </section>`;
  }

  function renderHTML(r) {
    const p = r.provider;
    const up = r.process.uptime_s;
    const upText = up >= 86400 ? `${Math.floor(up / 86400)} d ${Math.floor((up % 86400) / 3600)} h` : up >= 3600 ? `${Math.floor(up / 3600)} h ${Math.floor((up % 3600) / 60)} min` : `${Math.floor(up / 60)} min`;
    return `<section class="an-block">
      <h2 class="an-h">Server · ${esc(r.plan)}</h2>
      ${r.connected ? "" : connectNote("Render", ["RENDER_API_KEY", "RENDER_SERVICE_ID"], "an API key from Render's account settings, and the API service's ID (srv-…)")}
      ${r.error ? `<p class="an-error">Render's API answered: ${esc(r.error)}</p>` : ""}
      <div class="res-meters">${r.meters.map((m) => meter(m)).join("")}</div>
      <div class="an-stats">
        <div class="an-stat"><span class="an-stat__label">Running for ${badge("Bluff")}</span><b class="an-stat__value">${esc(upText)}</b><span class="an-stat__note">since ${esc(new Date(r.process.started_at).toLocaleString())}</span></div>
        <div class="an-stat"><span class="an-stat__label">Server starts ${badge("Bluff")}</span><b class="an-stat__value">${num(r.startups_today)}</b><span class="an-stat__note">today · ${num(r.startups_month)} this month (deploys, restarts, wake-ups)</span></div>
        ${p ? `<div class="an-stat"><span class="an-stat__label">Peak memory, 24 h ${badge("Render API")}</span><b class="an-stat__value">${p.memory_max_mb == null ? "—" : `${num(p.memory_max_mb)} MB`}</b></div>
        <div class="an-stat"><span class="an-stat__label">Requests, 24 h ${badge("Render API")}</span><b class="an-stat__value">${num(p.requests_24h)}</b></div>
        <div class="an-stat"><span class="an-stat__label">Bandwidth, 24 h ${badge("Render API")}</span><b class="an-stat__value">${p.bandwidth_24h_mb == null ? "—" : `${num(p.bandwidth_24h_mb)} MB`}</b></div>` : ""}
      </div>
    </section>`;
  }

  function servicesHTML(list) {
    const rows = list.map((s) => {
      const quota = s.quota_headers ? `<details><summary>${badge("Provider headers")}</summary><code>${esc(Object.entries(s.quota_headers.headers).map(([k, v]) => `${k}: ${v}`).join(" · "))}</code></details>` : "";
      const brevo = s.provider ? `<div class="res-sub">${badge(s.provider.source)} ${(s.provider.plans || []).map((p) => `${esc(p.type)}: ${esc(num(p.credits))} ${esc(p.credits_type || "credits")} left`).join(" · ")}</div>` : "";
      return `<tr class="${s.configured ? "" : "is-off"}">
        <td><b>${esc(s.name)}</b><small>${esc(s.role)}</small></td>
        <td class="res-plan">${esc(s.plan)}${s.configured ? "" : `<small>Not set up on this server</small>`}</td>
        <td class="an-num">${num(s.calls_today)}</td>
        <td class="an-num">${num(s.calls_month)}${s.errors_month ? `<small>${num(s.errors_month)} failed${s.rate_limited_month ? ` · ${num(s.rate_limited_month)} rate-limited` : ""}</small>` : ""}</td>
        <td class="res-use">${s.meter ? meter(s.meter) : `<span class="an-none">No fixed quota</span>`}${brevo}${quota}</td>
      </tr>`;
    }).join("");
    return `<section class="an-block">
      <h2 class="an-h">Outside services</h2>
      <p class="an-note">Calls are Bluff's own count of the requests it made ${badge("Bluff")}. Where a service reports its quota, that's shown separately ${badge("Provider")}.</p>
      <div class="an-table-wrap"><table class="an-table res-table">
        <thead><tr><th>Service</th><th>Plan</th><th class="an-num">Calls today</th><th class="an-num">This month</th><th>Quota</th></tr></thead>
        <tbody>${rows}</tbody></table></div>
    </section>`;
  }

  function backgroundHTML(b) {
    const c = b.nba_cache || {};
    const gates = Object.entries(b.gates || {}).map(([k, g]) => `<li><b>${esc(k.replace(/_/g, " "))}:</b> ran ${num(g.runs)} times, skipped ${num(g.skipped)} quiet checks</li>`).join("");
    return `<details class="an-about">
      <summary>Background work since this server started ${badge("Bluff")}</summary>
      <ul>${gates || "<li>No background loops have run yet.</li>"}
        <li><b>Saved ESPN data:</b> ${num(c.in_memory)} entries in memory, ${num(c.on_demand)} saved ones read only when needed, ${num(c.unsaved)} waiting to be saved (saved in batches while the database is awake). Read from the database: ${esc(bytes(c.loaded_bytes))}; written: ${esc(bytes(c.saved_bytes))}.</li>
      </ul></details>`;
  }

  function html(d, range) {
    const since = d.recorded_since ? new Date(d.recorded_since).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric" }) : null;
    const ranges = [["hourly", "48 hours"], ["daily", "31 days"], ["monthly", "Months"]];
    return `
      <p class="res-legend-note">Sources: ${badge("Provider")} the service's own figure · ${badge("Postgres")} measured by the database · ${badge("Bluff")} counted by Bluff${since ? ` since ${esc(since)}` : ""} · ${badge("Estimate")} worked out by Bluff</p>
      ${neonHTML(d.neon)}
      ${renderHTML(d.render)}
      <section class="an-block">
        <div class="res-head"><h2 class="an-h">Over time</h2>
          <div class="an-filters" role="radiogroup" aria-label="Range">${ranges.map(([k, t]) => `<button type="button" role="radio" aria-checked="${range === k}" class="chip${range === k ? " is-active" : ""}" data-res-range="${k}">${esc(t)}</button>`).join("")}</div></div>
        ${charts(d, range)}
      </section>
      ${servicesHTML(d.services)}
      ${backgroundHTML(d.background)}`;
  }

  // ---------- Hover tooltip (one, shared) ----------
  let tip = null;
  function showTip(e) {
    const g = e.target.closest && e.target.closest(".res-mark");
    if (!g) { if (tip) tip.hidden = true; return; }
    if (!tip) { tip = document.createElement("div"); tip.className = "res-tip"; tip.setAttribute("role", "tooltip"); document.body.appendChild(tip); }
    tip.innerHTML = g.dataset.tip;
    tip.hidden = false;
    const pad = 12, w = tip.offsetWidth, h = tip.offsetHeight;
    let x = e.clientX + pad, y = e.clientY - h - pad;
    if (x + w > innerWidth - 8) x = e.clientX - w - pad;
    if (y < 8) y = e.clientY + pad;
    tip.style.left = `${x}px`; tip.style.top = `${y}px`;
    document.querySelectorAll(".res-mark.is-hot").forEach((m) => m !== g && m.classList.remove("is-hot"));
    g.classList.add("is-hot");
  }
  document.addEventListener("mousemove", (e) => { if (e.target.closest && (e.target.closest(".res-svg") || (tip && !tip.hidden))) showTip(e); });
  document.addEventListener("touchstart", (e) => { if (e.target.closest && e.target.closest(".res-svg")) { const t = e.touches[0]; if (t) showTip({ clientX: t.clientX, clientY: t.clientY, target: e.target }); } }, { passive: true });
  window.addEventListener("hashchange", () => { if (tip) tip.hidden = true; });

  window.BluffResources = { html, bytes };
})();
