/* Bluff — Advanced stats for one player (admins only; served by /api/advanced/preview/client.js).
 *
 * Every chart uses REAL data from /api/advanced/players/{id} (backend/advanced_player.py lists each
 * source and formula): ESPN game log, ESPN play-by-play from Bluff's game archive, ESPN season
 * averages and team totals. Nothing here is sample or estimated data; where data isn't there yet
 * (being fetched) or doesn't exist (tracking stats), the page says so instead of drawing anything.
 * The last section runs the play-by-play engine on any one game. */
(function () {
  "use strict";

  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const round = (x, d = 1) => Math.round(x * 10 ** d) / 10 ** d;
  const fmt = (v, suffix = "") => (v == null ? "—" : `${v}${suffix}`);

  /* ---------- Small chart kit (inline SVG, responsive by viewBox) ---------- */
  function niceTicks(min, max, n = 5) {
    const span = max - min || 1;
    const step0 = span / n;
    const mag = 10 ** Math.floor(Math.log10(step0));
    const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => span / s <= n) || 10 * mag;
    const lo = Math.floor(min / step) * step;
    const hi = Math.ceil(max / step) * step;
    const out = [];
    for (let v = lo; v <= hi + step / 2; v += step) out.push(round(v, 4));
    return out;
  }
  const el = (tag, attrs = {}, kids = "") => `<${tag} ${Object.entries(attrs).map(([k, v]) => `${k}="${esc(v)}"`).join(" ")}>${kids}</${tag}>`;

  function frame({ w = 640, h = 340, m = { t: 16, r: 18, b: 46, l: 52 }, x, y, xLabel, yLabel, xTicks, yTicks, xFmt = (v) => v, yFmt = (v) => v }) {
    const X = (v) => m.l + ((v - x[0]) / (x[1] - x[0])) * (w - m.l - m.r);
    const Y = (v) => h - m.b - ((v - y[0]) / (y[1] - y[0])) * (h - m.t - m.b);
    let g = "";
    yTicks.forEach((t) => { g += el("line", { class: "av-grid", x1: m.l, x2: w - m.r, y1: Y(t), y2: Y(t) }) + el("text", { class: "av-tick", x: m.l - 8, y: Y(t) + 4, "text-anchor": "end" }, esc(yFmt(t))); });
    (xTicks || []).forEach((t) => { g += el("text", { class: "av-tick", x: X(t), y: h - m.b + 18, "text-anchor": "middle" }, esc(xFmt(t))); });
    g += el("line", { class: "av-axis", x1: m.l, x2: w - m.r, y1: h - m.b, y2: h - m.b });
    g += el("text", { class: "av-axislabel", x: m.l + (w - m.l - m.r) / 2, y: h - 6, "text-anchor": "middle" }, esc(xLabel));
    g += el("text", { class: "av-axislabel", transform: `translate(14 ${m.t + (h - m.t - m.b) / 2}) rotate(-90)`, "text-anchor": "middle" }, esc(yLabel));
    return { X, Y, w, h, m, grid: g };
  }

  function card({ id, title, chart, legend = [], description, table, source }) {
    const leg = legend.length ? `<ul class="av-legend">${legend.map((l) => `<li><span class="av-key av-key--${l.shape || "line"}" style="--c:${l.color}"></span>${esc(l.label)}</li>`).join("")}</ul>` : "";
    return `<figure class="av-card" id="${id}">
      <figcaption class="av-card__head"><h3>${esc(title)}</h3><span class="av-sample av-sample--real" title="Where this comes from">${esc(source || "Real data")}</span></figcaption>
      ${leg}
      <div class="av-plot">${chart}<div class="av-tip" role="status" aria-live="polite" hidden></div></div>
      <p class="av-desc">${description}</p>
      <details class="av-table"><summary>Data table</summary>${table}</details>
    </figure>`;
  }

  const tableHTML = (cols, rows) => `<div class="av-table__wrap"><table><thead><tr>${cols.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => `<tr>${r.map((v) => `<td>${esc(v)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;


  /* ---------- 1. Line: points per game and the 5-game rolling average (ESPN game log) ---------- */
  function lineChart(d) {
    const g = d.games;
    if (!g.length) return null;
    const n = g.length, pts = g.map((x) => x.pts || 0), roll = g.map((x) => x.rolling5);
    const avg = d.season_stats && d.season_stats.pts;
    const yT = niceTicks(0, Math.max(...pts, avg || 0) + 2);
    const f = frame({ x: [1, Math.max(2, n)], y: [yT[0], yT[yT.length - 1]], xTicks: [...new Set([1, Math.ceil(n / 2), n])], yTicks: yT,
      xLabel: `Game (oldest → newest, last ${n})`, yLabel: "Points" });
    const path = (arr) => arr.map((v, i) => `${i ? "L" : "M"}${f.X(i + 1).toFixed(1)} ${f.Y(v).toFixed(1)}`).join(" ");
    const dots = pts.map((v, i) => `<circle class="av-pt" cx="${f.X(i + 1).toFixed(1)}" cy="${f.Y(v).toFixed(1)}" r="3.5" style="--c:var(--av-1)"/>`).join("");
    const ref = avg != null ? `<line class="av-ref" x1="${f.m.l}" x2="${f.w - f.m.r}" y1="${f.Y(avg)}" y2="${f.Y(avg)}"/><text class="av-tick" x="${f.w - f.m.r}" y="${f.Y(avg) - 6}" text-anchor="end">Season avg ${avg}</text>` : "";
    const svg = `<svg viewBox="0 0 ${f.w} ${f.h}" class="av-svg" role="img" aria-label="Points per game and 5-game average, last ${n} games" data-chart="line">
      ${f.grid}${ref}
      <path class="av-line av-line--thin" d="${path(pts)}" style="--c:var(--av-1)"/>${dots}
      <path class="av-line" d="${path(roll)}" style="--c:var(--av-2)"/>
      <line class="av-cross" x1="0" x2="0" y1="${f.m.t}" y2="${f.h - f.m.b}" visibility="hidden"/>
      <rect class="av-hit" x="${f.m.l}" y="${f.m.t}" width="${f.w - f.m.l - f.m.r}" height="${f.h - f.m.t - f.m.b}"/>
    </svg>`;
    const when = (x) => (x.date ? new Date(x.date).toLocaleDateString(undefined, { month: "short", day: "numeric" }) : "");
    return {
      html: card({ id: "avLine", title: `Points per game, last ${n} games`, chart: svg, source: d.sources.games,
        legend: [{ label: "Points that game", color: "var(--av-1)", shape: "dot" }, { label: "5-game average", color: "var(--av-2)" }],
        description: `Each game from ${esc(d.player.name || "the player")}'s ESPN game log this season. The 5-game average is that game and the four before it, so one big night doesn't spike the line. Dashed: season average.`,
        table: tableHTML(["Date", "Opp", "PTS", "MIN", "FG", "TS%", "5-game avg"], g.map((x) => [when(x), `${x.at_vs || ""} ${x.opponent || ""}`.trim(), x.pts, x.min, `${fmt(x.fgm)}-${fmt(x.fga)}`, fmt(x.ts, "%"), x.rolling5])) }),
      wire(root) {
        const svgEl = root.querySelector("#avLine svg"), tip = root.querySelector("#avLine .av-tip"), cross = svgEl.querySelector(".av-cross");
        const hit = svgEl.querySelector(".av-hit");
        hit.addEventListener("pointermove", (e) => {
          const pt = svgEl.createSVGPoint(); pt.x = e.clientX; pt.y = e.clientY;
          const p = pt.matrixTransform(svgEl.getScreenCTM().inverse());
          const i = Math.max(0, Math.min(n - 1, Math.round(((p.x - f.m.l) / (f.w - f.m.l - f.m.r)) * (Math.max(2, n) - 1))));
          const x = f.X(i + 1);
          cross.setAttribute("x1", x); cross.setAttribute("x2", x); cross.setAttribute("visibility", "visible");
          showTip(tip, svgEl, x, f.Y(Math.max(pts[i], roll[i])), `<b>${esc(when(g[i]))} ${esc(g[i].at_vs || "")} ${esc(g[i].opponent || "")}</b><br>${pts[i]} points · ${esc(fmt(g[i].fgm))}-${esc(fmt(g[i].fga))} FG<br>5-game average: ${roll[i]}`);
        });
        hit.addEventListener("pointerleave", () => { cross.setAttribute("visibility", "hidden"); tip.hidden = true; });
      },
    };
  }

  /* ---------- 2. Bar: FG% by shot distance (ESPN play-by-play) ---------- */
  function barChart(d) {
    const s = d.shots;
    if (!s || !s.games_used) return null;
    const rows = s.bands.filter((b) => b.FGA > 0).map((b) => ({ band: b.band.replace("Unknown distance (2PT)", "2PT, no distance"), fgm: b.FGM, fga: b.FGA, pct: b["FG%"] == null ? 0 : b["FG%"] }));
    if (!rows.length) return null;
    const f = frame({ x: [0, rows.length], y: [0, 100], yTicks: [0, 25, 50, 75, 100], xTicks: [], xLabel: "Shot distance (ESPN's distance in feet; threes separate)", yLabel: "FG%", yFmt: (v) => `${v}%` });
    const bw = (f.w - f.m.l - f.m.r) / rows.length;
    let bars = "";
    rows.forEach((r, i) => {
      const x = f.m.l + i * bw + bw * 0.22, w = bw * 0.56, y = f.Y(r.pct), h = f.Y(0) - y, rr = Math.min(4, w / 2, h);
      bars += h > 0 ? `<path class="av-bar" data-i="${i}" style="--c:var(--av-1)" d="M${x} ${f.Y(0)}V${y + rr}Q${x} ${y} ${x + rr} ${y}H${x + w - rr}Q${x + w} ${y} ${x + w} ${y + rr}V${f.Y(0)}Z"/>` : "";
      bars += el("text", { class: "av-tick", x: x + w / 2, y: f.h - f.m.b + 18, "text-anchor": "middle" }, esc(r.band));
      bars += el("text", { class: "av-barval", x: x + w / 2, y: y - 6, "text-anchor": "middle" }, `${r.pct}%`);
      bars += `<rect class="av-hit av-hit--bar" data-i="${i}" x="${f.m.l + i * bw}" y="${f.m.t}" width="${bw}" height="${f.h - f.m.t - f.m.b}"/>`;
    });
    const svg = `<svg viewBox="0 0 ${f.w} ${f.h}" class="av-svg" role="img" aria-label="Field goal percentage by shot distance" data-chart="bar">${f.grid}${bars}</svg>`;
    const ft = s.free_throws || {};
    return {
      html: card({ id: "avBar", title: `Field-goal % by shot distance, last ${s.games_used} game${s.games_used === 1 ? "" : "s"}`, chart: svg, source: d.sources.shots,
        description: `Made shots ÷ attempts in each band, from ESPN's play-by-play (kept in Bluff's game archive) of the player's ${s.games_used} most recent game${s.games_used === 1 ? "" : "s"} in Bluff's archive${s.games_used < s.games_wanted ? ` (${s.games_wanted - s.games_used} more being fetched)` : ""}. Bands use the distance ESPN writes in each play ("23-foot jumper"); ESPN doesn't say paint vs. not, so no paint zone is claimed. End-of-quarter heaves are left out, as in ESPN's box score. Free throws: ${fmt(ft.FTM)}-${fmt(ft.FTA)}.`,
        table: tableHTML(["Band", "FGM", "FGA", "FG%"], rows.map((r) => [r.band, r.fgm, r.fga, `${r.pct}%`])) }),
      wire(root) {
        const svgEl = root.querySelector("#avBar svg"), tip = root.querySelector("#avBar .av-tip");
        svgEl.querySelectorAll(".av-hit--bar").forEach((h) => {
          h.addEventListener("pointerenter", () => {
            const r = rows[+h.dataset.i];
            svgEl.querySelectorAll(".av-bar").forEach((b) => b.classList.toggle("is-dim", b.dataset.i !== h.dataset.i));
            showTip(tip, svgEl, f.m.l + (+h.dataset.i + 0.5) * bw, f.Y(r.pct), `<b>${esc(r.band)}</b><br>${r.fgm} of ${r.fga} · ${r.pct}%`);
          });
          h.addEventListener("pointerleave", () => { svgEl.querySelectorAll(".av-bar").forEach((b) => b.classList.remove("is-dim")); tip.hidden = true; });
        });
      },
    };
  }

  /* ---------- 3 & 4. Scatter plots: the player against every qualified player ---------- */
  function scatter(d, { id, title, xKey, yKey, xLabel, yLabel, xFmt, yFmt, description, filter }) {
    const me = d.season_stats;
    const pool = d.group.players.filter((p) => p[xKey] != null && p[yKey] != null && (!filter || filter(p)) && p.id !== d.player.id);
    const all = me && me[xKey] != null && me[yKey] != null ? pool.concat([{ ...me, me: true }]) : pool;
    if (all.length < 3) return null;
    const xs = all.map((p) => p[xKey]), ys = all.map((p) => p[yKey]);
    const xT = niceTicks(Math.min(...xs), Math.max(...xs)), yT = niceTicks(Math.min(...ys), Math.max(...ys));
    const f = frame({ x: [xT[0], xT[xT.length - 1]], y: [yT[0], yT[yT.length - 1]], xTicks: xT, yTicks: yT, xLabel, yLabel, xFmt, yFmt });
    const avgX = xs.reduce((a, b) => a + b, 0) / xs.length, avgY = ys.reduce((a, b) => a + b, 0) / ys.length;
    let dots = `<line class="av-ref" x1="${f.X(avgX)}" x2="${f.X(avgX)}" y1="${f.m.t}" y2="${f.h - f.m.b}"/><line class="av-ref" x1="${f.m.l}" x2="${f.w - f.m.r}" y1="${f.Y(avgY)}" y2="${f.Y(avgY)}"/>`;
    all.forEach((p, i) => {
      if (p.me) return;
      dots += `<circle class="av-pt" data-i="${i}" cx="${f.X(p[xKey]).toFixed(1)}" cy="${f.Y(p[yKey]).toFixed(1)}" r="4.5" style="--c:var(--av-pool)"/>`;
    });
    const mi = all.findIndex((p) => p.me);
    if (mi >= 0) {
      const p = all[mi];
      dots += `<circle class="av-pt av-pt--hl" data-i="${mi}" cx="${f.X(p[xKey]).toFixed(1)}" cy="${f.Y(p[yKey]).toFixed(1)}" r="8" style="--c:var(--av-1)"/>`;
      dots += el("text", { class: "av-endlabel", x: f.X(p[xKey]) + 12, y: f.Y(p[yKey]) + 4 }, p.name);
    }
    const svg = `<svg viewBox="0 0 ${f.w} ${f.h}" class="av-svg" role="img" aria-label="${esc(title)}, scatter plot" data-chart="scatter">${f.grid}${dots}</svg>`;
    return {
      html: card({ id, title, chart: svg, source: d.sources.season,
        legend: [{ label: d.player.name || "This player", color: "var(--av-1)", shape: "dot" }, { label: `Others (${d.group.label})`, color: "var(--av-pool)", shape: "dot" }],
        description: `${description} From ESPN's season averages and each team's season totals. Dashed lines mark the group's averages.${mi < 0 ? " This player isn't in the group yet (fewer games or minutes), so only the group is shown." : ""}`,
        table: tableHTML(["Player", "Team", xLabel, yLabel], all.slice().sort((a, b) => b[xKey] - a[xKey]).map((p) => [p.name, p.team, xFmt(p[xKey]), yFmt(p[yKey])])) }),
      wire(root) {
        const svgEl = root.querySelector(`#${id} svg`), tip = root.querySelector(`#${id} .av-tip`);
        svgEl.querySelectorAll(".av-pt").forEach((c) => {
          c.addEventListener("pointerenter", () => { const p = all[+c.dataset.i]; c.classList.add("is-hover"); showTip(tip, svgEl, +c.getAttribute("cx"), +c.getAttribute("cy"), `<b>${esc(p.name)}</b> ${esc(p.team || "")}<br>${esc(xLabel)}: ${xFmt(p[xKey])}<br>${esc(yLabel)}: ${yFmt(p[yKey])}`); });
          c.addEventListener("pointerleave", () => { c.classList.remove("is-hover"); tip.hidden = true; });
        });
      },
    };
  }

  /* ---------- 5. Radar: percentiles within the qualified group ---------- */
  function radar(d) {
    const metrics = (d.radar || []).filter((m) => m.percentile != null);
    if (metrics.length < 3) return null;
    const w = 640, h = 430, cx = w / 2, cy = h / 2 + 4, rMax = 158;
    const ang = (i) => -Math.PI / 2 + (i * 2 * Math.PI) / metrics.length;
    const pt = (i, v) => [cx + Math.cos(ang(i)) * rMax * (v / 100), cy + Math.sin(ang(i)) * rMax * (v / 100)];
    let g = "";
    [25, 50, 75, 100].forEach((lvl) => { g += `<polygon class="av-grid${lvl === 50 ? " av-grid--mid" : ""}" points="${metrics.map((_, i) => pt(i, lvl).join(",")).join(" ")}"/>`; const a = -Math.PI / 2 + Math.PI / metrics.length;
      g += el("text", { class: "av-tick", x: cx + Math.cos(a) * rMax * lvl / 100 + 3, y: cy + Math.sin(a) * rMax * lvl / 100 - 3 }, String(lvl)); });
    metrics.forEach((m, i) => { const [x, y] = pt(i, 100); const [lx, ly] = pt(i, 118); g += `<line class="av-grid" x1="${cx}" y1="${cy}" x2="${x}" y2="${y}"/>`; g += el("text", { class: "av-axislabel", x: lx, y: ly + 4, "text-anchor": Math.abs(lx - cx) < 8 ? "middle" : lx > cx ? "start" : "end" }, m.label); });
    const v = metrics.map((m) => m.percentile);
    const poly = `<polygon class="av-area" points="${v.map((x, i) => pt(i, x).join(",")).join(" ")}" style="--c:var(--av-1)"/>` + v.map((x, i) => `<circle class="av-pt av-pt--hl" data-i="${i}" cx="${pt(i, x)[0].toFixed(1)}" cy="${pt(i, x)[1].toFixed(1)}" r="6" style="--c:var(--av-1)"/>`).join("");
    const svg = `<svg viewBox="0 0 ${w} ${h}" class="av-svg" role="img" aria-label="Radar chart of percentiles" data-chart="radar">${g}${poly}</svg>`;
    const show = (m) => (m.key === "usg" || m.key === "ts" ? fmt(m.value, "%") : fmt(m.value));
    return {
      html: card({ id: "avRadar", title: `${d.player.name || "Player"}: profile by percentile`, chart: svg, source: d.sources.season,
        legend: [{ label: d.player.name || "This player", color: "var(--av-1)", shape: "area" }],
        description: `Each spoke is a percentile within ${esc(d.group.label)}: 100 = highest in the group, 50 (the bolder ring) = the middle. Per-game averages for assists, rebounds, steals and blocks.${d.qualified ? "" : " This player isn't in the group yet, so these percentiles compare him with it from outside."}`,
        table: tableHTML(["Stat", "Value", "Percentile"], metrics.map((m) => [m.label, show(m), m.percentile])) }),
      wire(root) {
        const svgEl = root.querySelector("#avRadar svg"), tip = root.querySelector("#avRadar .av-tip");
        svgEl.querySelectorAll(".av-pt").forEach((c) => {
          c.addEventListener("pointerenter", () => { const m = metrics[+c.dataset.i]; showTip(tip, svgEl, +c.getAttribute("cx"), +c.getAttribute("cy"), `<b>${esc(m.label)}</b><br>${esc(show(m))} · percentile ${m.percentile}`); });
          c.addEventListener("pointerleave", () => { tip.hidden = true; });
        });
      },
    };
  }

  /* ---------- Season numbers, sources, and what isn't available ---------- */
  function seasonHTML(d) {
    const s = d.season_stats;
    if (!s) return `<section class="av-card"><div class="av-card__head"><h3>Season numbers</h3></div><p class="av-desc">ESPN has no season averages for this player yet this season.</p></section>`;
    const rows = [["Games / minutes", `${fmt(s.gp)} / ${fmt(s.min)}`, "ESPN"], ["Usage %", fmt(s.usg, "%"), d.formulas.usg],
      ["True shooting %", fmt(s.ts, "%"), d.formulas.ts], ["Effective FG %", fmt(s.efg, "%"), d.formulas.efg],
      ["Assist-to-turnover", fmt(s.ast_to), "AST ÷ TOV"], ["3-point attempt rate", fmt(s.three_rate, "%"), "3PA ÷ FGA"], ["Free-throw rate", fmt(s.ft_rate, "%"), "FTA ÷ FGA"]];
    return `<section class="av-card av-season">
      <div class="av-card__head"><h3>Season numbers, ${esc(String(d.season - 1))}-${esc(String(d.season).slice(2))}</h3><span class="av-sample av-sample--real">${esc(d.sources.season)}</span></div>
      ${tableHTML(["Stat", "Value", "How it's worked out"], rows)}
    </section>`;
  }

  function unavailableHTML(d) {
    return `<details class="av-card av-missing"><summary><b>Not shown: needs data Bluff doesn't have</b></summary>
      <ul>${d.unavailable.map((u) => `<li><b>${esc(u.stat)}.</b> ${esc(u.why)}</li>`).join("")}</ul>
      <p class="av-desc">These come from the NBA's player-tracking cameras (nba.com/stats), which isn't an official API Bluff can use. Nothing is estimated in their place.</p></details>`;
  }

  function showTip(tip, svgEl, x, y, html) {
    const box = svgEl.getBoundingClientRect(), vb = svgEl.viewBox.baseVal, s = box.width / vb.width;
    tip.innerHTML = html; tip.hidden = false;
    const left = Math.max(4, Math.min(box.width - tip.offsetWidth - 4, x * s - tip.offsetWidth / 2));
    const top = Math.max(0, y * s - tip.offsetHeight - 12);
    tip.style.left = `${left}px`; tip.style.top = `${top}px`;
  }

  /* ---------- Real play-by-play analytics (one game) ---------- */
  function realHTML() {
    return `<section class="av-card av-real">
      <div class="av-card__head"><h3>Real play-by-play check (one game)</h3><span class="av-sample av-sample--real">Real data</span></div>
      <p class="av-desc">Runs Bluff's play-by-play engine on a finished game: clutch box, on/off, five-man units, shot distances, and whether the play-by-play adds up to ESPN's box score. Enter an ESPN game id (the number in a Bluff game link).</p>
      <form class="av-form" data-av="game"><input name="game" inputmode="numeric" pattern="[0-9]+" placeholder="ESPN game id" aria-label="ESPN game id" required><button class="btn btn--primary" type="submit">Run</button></form>
      <div class="av-out" aria-live="polite"></div>
    </section>`;
  }

  function realResult(d) {
    const n = (v) => (v == null ? "—" : v);
    const check = d.box_score_check.length ? `<p class="av-warn">Play-by-play differs from the box score in ${d.box_score_check.length} place(s): ${d.box_score_check.slice(0, 6).map((i) => `${esc(i.player)} ${esc(i.stat)} ${esc(i.box)} vs ${esc(i.plays)}`).join("; ")}</p>` : `<p class="av-ok">Play-by-play matches ESPN's box score for every player.</p>`;
    const c = d.clutch;
    const clutch = c.clutch ? `<h4>Clutch (from ${esc(c.started.clock)} in period ${c.started.period}, ${c.minutes} min)</h4>${tableHTML(["Team", "PTS", "FG", "3P", "FT", "REB", "AST", "STL", "BLK", "TOV", "ORTG", "DRTG", "NET", "W/L"],
      ["away", "home"].map((s) => { const t = c.teams[s]; return [t.abbr, t.PTS, `${t.FGM}-${t.FGA}`, `${t["3PM"]}-${t["3PA"]}`, `${t.FTM}-${t.FTA}`, t.REB, t.AST, t.STL, t.BLK, t.TOV, n(t.ORTG), n(t.DRTG), n(t.NET), n(t.result)]; }))}`
      : "<h4>Clutch</h4><p class=\"av-desc\">This game never reached clutch time.</p>";
    const oo = d.on_off;
    const onoff = `<h4>On/off (coverage ${Math.round(oo.coverage * 100)}% of the game)</h4>${tableHTML(["Player", "Team", "Min on", "On ORTG", "On DRTG", "On NET", "Off NET", "On − off"],
      oo.players.filter((p) => p.on.minutes > 0).map((p) => [p.name, p.team, p.on.minutes, n(p.on.ortg), n(p.on.drtg), n(p.on.net), n(p.off.net), n(p.on_minus_off.net)]))}${oo.problems.length ? `<p class="av-warn">${oo.problems.map(esc).join("<br>")}</p>` : ""}`;
    return `${check}${clutch}${onoff}<p class="av-desc">${oo.notes.map(esc).join(" ")}</p>`;
  }

  function mount(root, ctx) {
    const player = ctx.player || {};
    root.innerHTML = `<div class="av"><p class="av-desc">Loading ${esc(player.name || "the player")}'s numbers…</p></div>`;
    let tries = 0;
    async function load() {
      let d;
      try { d = await ctx.api(`/api/advanced/players/${encodeURIComponent(player.id)}`); }
      catch (err) { root.innerHTML = `<div class="av"><p class="av-warn">${esc(err.message || "Couldn't load the numbers.")}</p>${realHTML()}</div>`; wireForm(); return; }
      if (!document.body.contains(root)) return;
      d.player.name = d.player.name || player.name;
      const parts = [lineChart(d), barChart(d),
        scatter(d, { id: "avScatter1", title: "Usage vs. true shooting", xKey: "usg", yKey: "ts", xLabel: "Usage %", yLabel: "True shooting %", xFmt: (v) => `${v}%`, yFmt: (v) => `${v}%`,
          description: "Up and to the right is high volume with high efficiency. Usage % is the share of team plays a player ends (shot, free throws or turnover) while on the floor." }),
        scatter(d, { id: "avScatter2", title: "Three-point volume vs. accuracy", xKey: "fg3a", yKey: "fg3_pct", xLabel: "3PA per game", yLabel: "3P%", xFmt: (v) => v, yFmt: (v) => `${v}%`,
          description: "How many threes each player takes a game against how often they go in (players taking at least 1 a game).", filter: (p) => p.fg3a >= 1 }),
        radar(d)].filter(Boolean);
      const pending = d.pending.length ? `<p class="av-note">Fetching ${esc(d.pending.join(" and "))} from ESPN (once; kept afterwards). This page fills in by itself.</p>`
        : d.shots && !d.shots.games_used ? `<p class="av-note">No shot-distance chart: ESPN has no play-by-play for this player's recent games.</p>` : "";
      root.innerHTML = `<div class="av">
        <p class="av-banner"><b>Admin preview, real data.</b> Every chart below is ${esc(d.player.name || "this player")}'s real ESPN numbers; sources and formulas are under each chart. Only admins can load this page.</p>
        ${pending}
        ${seasonHTML(d)}
        <div class="av-grid2">${parts.map((p) => p.html).join("")}</div>
        ${parts.length ? "" : `<p class="av-desc">No charts yet: ESPN has no games for this player this season.</p>`}
        ${unavailableHTML(d)}
        ${realHTML()}
      </div>`;
      parts.forEach((p) => p.wire(root));
      wireForm();
      if (d.pending.length && tries < 6) { tries += 1; setTimeout(() => { if (document.body.contains(root)) load(); }, 6000); }
    }
    function wireForm() {
      const form = root.querySelector("[data-av='game']");
      if (!form) return;
      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const id = String(new FormData(form).get("game") || "").trim();
        const out = root.querySelector(".av-out");
        if (!/^\d+$/.test(id)) { out.innerHTML = `<p class="av-warn">Enter the game's number.</p>`; return; }
        out.innerHTML = `<p class="av-desc">Working…</p>`;
        try { out.innerHTML = realResult(await ctx.api(`/api/advanced/games/${id}`)); }
        catch (err) { out.innerHTML = `<p class="av-warn">${esc(err.message || "Couldn't run it.")}</p>`; }
      });
    }
    load();
  }

  window.BluffAdvancedPreview = { mount };
})();
