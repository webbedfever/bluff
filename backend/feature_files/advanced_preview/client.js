/* Bluff — Advanced stats preview (admins only; served by /api/advanced/preview/client.js).
 *
 * Every number in the charts is SAMPLE DATA made up for layout ("Player A", "Player B", "Sample
 * player 1…"), never real stats, and each chart says so. The last section calls the real,
 * admin-only play-by-play analytics endpoint for one game. */
(function () {
  "use strict";

  const SVGNS = "http://www.w3.org/2000/svg";
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  /* ---------- Sample data (deterministic, clearly fake) ---------- */
  function rng(seed) {
    let a = seed >>> 0;
    return () => { a |= 0; a = (a + 0x6d2b79f5) | 0; let t = Math.imul(a ^ (a >>> 15), 1 | a); t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
  }
  const R = rng(20261208);
  const round = (x, d = 1) => Math.round(x * 10 ** d) / 10 ** d;

  const games = Array.from({ length: 20 }, (_, i) => i + 1);
  const ptsA = games.map(() => round(24 + (R() - 0.5) * 18, 0));
  const ptsB = games.map(() => round(19 + (R() - 0.5) * 16, 0));
  const rolling = (arr, w = 5) => arr.map((_, i) => { const s = arr.slice(Math.max(0, i - w + 1), i + 1); return round(s.reduce((a, b) => a + b, 0) / s.length); });

  const bands = [
    { band: "0–4 ft", fga: 112, fgm: 74 }, { band: "5–9 ft", fga: 61, fgm: 27 }, { band: "10–15 ft", fga: 48, fgm: 21 },
    { band: "16 ft–3PT", fga: 39, fgm: 16 }, { band: "3PT", fga: 141, fgm: 52 },
  ];

  const pool = Array.from({ length: 34 }, (_, i) => ({
    name: `Sample player ${i + 1}`,
    usg: round(14 + R() * 20), ts: round(51 + R() * 13),
    tpa: round(1 + R() * 9), tpp: round(28 + R() * 16),
    ast: round(1 + R() * 9), reb: round(2 + R() * 10), stl: round(0.3 + R() * 1.6), blk: round(0.1 + R() * 1.8),
  }));
  const A = { name: "Player A", usg: 31.8, ts: 61.4, tpa: 8.6, tpp: 37.9, ast: 6.4, reb: 5.1, stl: 1.6, blk: 0.8 };
  const B = { name: "Player B", usg: 27.2, ts: 64.7, tpa: 2.1, tpp: 30.4, ast: 9.1, reb: 11.8, stl: 1.3, blk: 0.9 };
  const everyone = pool.concat([A, B]);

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

  function card({ id, title, chart, legend = [], description, table }) {
    const leg = legend.length ? `<ul class="av-legend">${legend.map((l) => `<li><span class="av-key av-key--${l.shape || "line"}" style="--c:${l.color}"></span>${esc(l.label)}</li>`).join("")}</ul>` : "";
    return `<figure class="av-card" id="${id}">
      <figcaption class="av-card__head"><h3>${esc(title)}</h3><span class="av-sample">Sample data</span></figcaption>
      ${leg}
      <div class="av-plot">${chart}<div class="av-tip" role="status" aria-live="polite" hidden></div></div>
      <p class="av-desc">${description}</p>
      <details class="av-table"><summary>Data table</summary>${table}</details>
    </figure>`;
  }

  const tableHTML = (cols, rows) => `<div class="av-table__wrap"><table><thead><tr>${cols.map((c) => `<th>${esc(c)}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => `<tr>${r.map((v) => `<td>${esc(v)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;

  /* ---------- 1. Line: rolling scoring ---------- */
  function lineChart() {
    const ra = rolling(ptsA), rb = rolling(ptsB);
    const yT = niceTicks(Math.min(...ra, ...rb) - 2, Math.max(...ra, ...rb) + 2);
    const f = frame({ x: [1, 20], y: [yT[0], yT[yT.length - 1]], xTicks: [1, 5, 10, 15, 20], yTicks: yT, xLabel: "Game (oldest → newest)", yLabel: "Points, 5-game average" });
    const path = (arr) => arr.map((v, i) => `${i ? "L" : "M"}${f.X(i + 1).toFixed(1)} ${f.Y(v).toFixed(1)}`).join(" ");
    const svg = `<svg viewBox="0 0 ${f.w} ${f.h}" class="av-svg" role="img" aria-label="Line chart of 5-game scoring averages, sample data" data-chart="line">
      ${f.grid}
      <path class="av-line" d="${path(ra)}" style="--c:var(--av-1)"/>
      <path class="av-line" d="${path(rb)}" style="--c:var(--av-2)"/>
      <text class="av-endlabel" x="${f.X(20) - 4}" y="${f.Y(ra[19]) - 8}" text-anchor="end">A</text>
      <text class="av-endlabel" x="${f.X(20) - 4}" y="${f.Y(rb[19]) + 16}" text-anchor="end">B</text>
      <line class="av-cross" x1="0" x2="0" y1="${f.m.t}" y2="${f.h - f.m.b}" visibility="hidden"/>
      <circle class="av-dot" r="4.5" style="--c:var(--av-1)" visibility="hidden"/><circle class="av-dot" r="4.5" style="--c:var(--av-2)" visibility="hidden"/>
      <rect class="av-hit" x="${f.m.l}" y="${f.m.t}" width="${f.w - f.m.l - f.m.r}" height="${f.h - f.m.t - f.m.b}"/>
    </svg>`;
    return {
      html: card({ id: "avLine", title: "Scoring trend, last 20 games", chart: svg,
        legend: [{ label: "Player A", color: "var(--av-1)" }, { label: "Player B", color: "var(--av-2)" }],
        description: "Each point is the average of that game and the four before it, so one big night doesn't spike the line. The real version would use each player's ESPN game log.",
        table: tableHTML(["Game", "A pts", "A 5-game avg", "B pts", "B 5-game avg"], games.map((g, i) => [g, ptsA[i], ra[i], ptsB[i], rb[i]])) }),
      wire(root) {
        const svgEl = root.querySelector("#avLine svg"), tip = root.querySelector("#avLine .av-tip");
        const cross = svgEl.querySelector(".av-cross"), dots = svgEl.querySelectorAll(".av-dot");
        const move = (e) => {
          const pt = svgEl.createSVGPoint(); pt.x = e.clientX; pt.y = e.clientY;
          const p = pt.matrixTransform(svgEl.getScreenCTM().inverse());
          const i = Math.max(0, Math.min(19, Math.round(((p.x - f.m.l) / (f.w - f.m.l - f.m.r)) * 19)));
          const x = f.X(i + 1);
          cross.setAttribute("x1", x); cross.setAttribute("x2", x); cross.setAttribute("visibility", "visible");
          [ra[i], rb[i]].forEach((v, k) => { dots[k].setAttribute("cx", x); dots[k].setAttribute("cy", f.Y(v)); dots[k].setAttribute("visibility", "visible"); });
          showTip(tip, svgEl, x, f.Y(Math.max(ra[i], rb[i])), `<b>Game ${i + 1}</b><br>Player A: ${ra[i]} (scored ${ptsA[i]})<br>Player B: ${rb[i]} (scored ${ptsB[i]})`);
        };
        const hit = svgEl.querySelector(".av-hit");
        hit.addEventListener("pointermove", move);
        hit.addEventListener("pointerleave", () => { cross.setAttribute("visibility", "hidden"); dots.forEach((d) => d.setAttribute("visibility", "hidden")); tip.hidden = true; });
      },
    };
  }

  /* ---------- 2. Bar: FG% by shot distance ---------- */
  function barChart() {
    const rows = bands.map((b) => ({ ...b, pct: round((100 * b.fgm) / b.fga) }));
    const f = frame({ x: [0, rows.length], y: [0, 80], yTicks: [0, 20, 40, 60, 80], xTicks: [], xLabel: "Shot distance (ESPN's distance in feet; threes separate)", yLabel: "FG%", yFmt: (v) => `${v}%` });
    const bw = (f.w - f.m.l - f.m.r) / rows.length;
    let bars = "";
    rows.forEach((r, i) => {
      const x = f.m.l + i * bw + bw * 0.22, w = bw * 0.56, y = f.Y(r.pct), h = f.Y(0) - y, rr = Math.min(4, w / 2, h);
      bars += `<path class="av-bar" data-i="${i}" style="--c:var(--av-1)" d="M${x} ${f.Y(0)}V${y + rr}Q${x} ${y} ${x + rr} ${y}H${x + w - rr}Q${x + w} ${y} ${x + w} ${y + rr}V${f.Y(0)}Z"/>`;
      bars += el("text", { class: "av-tick", x: x + w / 2, y: f.h - f.m.b + 18, "text-anchor": "middle" }, esc(r.band));
      bars += el("text", { class: "av-barval", x: x + w / 2, y: y - 6, "text-anchor": "middle" }, `${r.pct}%`);
      bars += `<rect class="av-hit av-hit--bar" data-i="${i}" x="${f.m.l + i * bw}" y="${f.m.t}" width="${bw}" height="${f.h - f.m.t - f.m.b}"/>`;
    });
    const svg = `<svg viewBox="0 0 ${f.w} ${f.h}" class="av-svg" role="img" aria-label="Bar chart of field goal percentage by shot distance, sample data" data-chart="bar">${f.grid}${bars}</svg>`;
    return {
      html: card({ id: "avBar", title: "Player A: field-goal % by shot distance", chart: svg,
        description: "Made shots ÷ attempts in each distance band. Bands come from the distance ESPN writes in each play (\"23-foot jumper\"); ESPN's text doesn't say paint vs. not, so no paint zone is claimed. Free throws are kept out.",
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

  /* ---------- 3 & 4. Scatter plots ---------- */
  function scatter({ id, title, xKey, yKey, xLabel, yLabel, xFmt, yFmt, description }) {
    const xs = everyone.map((p) => p[xKey]), ys = everyone.map((p) => p[yKey]);
    const xT = niceTicks(Math.min(...xs), Math.max(...xs)), yT = niceTicks(Math.min(...ys), Math.max(...ys));
    const f = frame({ x: [xT[0], xT[xT.length - 1]], y: [yT[0], yT[yT.length - 1]], xTicks: xT, yTicks: yT, xLabel, yLabel, xFmt, yFmt });
    const avgX = xs.reduce((a, b) => a + b, 0) / xs.length, avgY = ys.reduce((a, b) => a + b, 0) / ys.length;
    let dots = `<line class="av-ref" x1="${f.X(avgX)}" x2="${f.X(avgX)}" y1="${f.m.t}" y2="${f.h - f.m.b}"/><line class="av-ref" x1="${f.m.l}" x2="${f.w - f.m.r}" y1="${f.Y(avgY)}" y2="${f.Y(avgY)}"/>`;
    everyone.forEach((p, i) => {
      const hl = p === A ? 1 : p === B ? 2 : 0;
      dots += `<circle class="av-pt${hl ? " av-pt--hl" : ""}" data-i="${i}" cx="${f.X(p[xKey]).toFixed(1)}" cy="${f.Y(p[yKey]).toFixed(1)}" r="${hl ? 7 : 5}" style="--c:${hl ? `var(--av-${hl})` : "var(--av-pool)"}"/>`;
      if (hl) dots += el("text", { class: "av-endlabel", x: f.X(p[xKey]) + 10, y: f.Y(p[yKey]) + 4 }, p.name);
    });
    const svg = `<svg viewBox="0 0 ${f.w} ${f.h}" class="av-svg" role="img" aria-label="${esc(title)}, scatter plot, sample data" data-chart="scatter">${f.grid}${dots}</svg>`;
    return {
      html: card({ id, title, chart: svg,
        legend: [{ label: "Player A", color: "var(--av-1)", shape: "dot" }, { label: "Player B", color: "var(--av-2)", shape: "dot" }, { label: "Other sample players", color: "var(--av-pool)", shape: "dot" }],
        description: `${description} Dashed lines mark the sample group's averages.`,
        table: tableHTML(["Player", xLabel, yLabel], everyone.map((p) => [p.name, p[xKey], p[yKey]])) }),
      wire(root) {
        const svgEl = root.querySelector(`#${id} svg`), tip = root.querySelector(`#${id} .av-tip`);
        svgEl.querySelectorAll(".av-pt").forEach((c) => {
          c.addEventListener("pointerenter", () => { const p = everyone[+c.dataset.i]; c.classList.add("is-hover"); showTip(tip, svgEl, +c.getAttribute("cx"), +c.getAttribute("cy"), `<b>${esc(p.name)}</b><br>${esc(xLabel)}: ${xFmt(p[xKey])}<br>${esc(yLabel)}: ${yFmt(p[yKey])}`); });
          c.addEventListener("pointerleave", () => { c.classList.remove("is-hover"); tip.hidden = true; });
        });
      },
    };
  }

  /* ---------- 5. Radar: two-player comparison, normalized ---------- */
  function radar() {
    const metrics = [["usg", "Usage %"], ["ts", "TS%"], ["ast", "Assists"], ["reb", "Rebounds"], ["stl", "Steals"], ["blk", "Blocks"]];
    // Percentile among the sample group: share of players with a lower value (ties count half).
    const pctile = (key, v) => { const all = everyone.map((p) => p[key]); const below = all.filter((x) => x < v).length, same = all.filter((x) => x === v).length; return round((100 * (below + 0.5 * (same - 1))) / (all.length - 1), 0); };
    const w = 640, h = 430, cx = w / 2, cy = h / 2 + 4, rMax = 158;
    const ang = (i) => -Math.PI / 2 + (i * 2 * Math.PI) / metrics.length;
    const pt = (i, v) => [cx + Math.cos(ang(i)) * rMax * (v / 100), cy + Math.sin(ang(i)) * rMax * (v / 100)];
    let g = "";
    [25, 50, 75, 100].forEach((lvl) => { g += `<polygon class="av-grid" points="${metrics.map((_, i) => pt(i, lvl).join(",")).join(" ")}"/>`; const a = -Math.PI / 2 + Math.PI / metrics.length;     // ring labels sit between two spokes, clear of the data
      g += el("text", { class: "av-tick", x: cx + Math.cos(a) * rMax * lvl / 100 + 3, y: cy + Math.sin(a) * rMax * lvl / 100 - 3 }, String(lvl)); });
    metrics.forEach(([, label], i) => { const [x, y] = pt(i, 100); const [lx, ly] = pt(i, 118); g += `<line class="av-grid" x1="${cx}" y1="${cy}" x2="${x}" y2="${y}"/>`; g += el("text", { class: "av-axislabel", x: lx, y: ly + 4, "text-anchor": Math.abs(lx - cx) < 8 ? "middle" : lx > cx ? "start" : "end" }, label); });
    const vals = (p) => metrics.map(([k]) => pctile(k, p[k]));
    const va = vals(A), vb = vals(B);
    const poly = (v, c, k) => `<polygon class="av-area" points="${v.map((x, i) => pt(i, x).join(",")).join(" ")}" style="--c:${c}"/>` + v.map((x, i) => `<circle class="av-pt av-pt--hl" data-p="${k}" data-i="${i}" cx="${pt(i, x)[0].toFixed(1)}" cy="${pt(i, x)[1].toFixed(1)}" r="6" style="--c:${c}"/>`).join("");
    const svg = `<svg viewBox="0 0 ${w} ${h}" class="av-svg" role="img" aria-label="Radar chart comparing Player A and Player B by percentile, sample data" data-chart="radar">${g}${poly(va, "var(--av-1)", "A")}${poly(vb, "var(--av-2)", "B")}</svg>`;
    return {
      html: card({ id: "avRadar", title: "Player A vs. Player B profile", chart: svg,
        legend: [{ label: "Player A", color: "var(--av-1)", shape: "area" }, { label: "Player B", color: "var(--av-2)", shape: "area" }],
        description: "Each spoke is a percentile (0–100) within the same comparison group, so stats on different scales (Usage % vs. blocks) share one ring scale: 100 = best in the group, 50 = middle. The real version should compare players against one fixed group (e.g. all players with 20+ games) and name that group on the chart.",
        table: tableHTML(["Stat", "A value", "A percentile", "B value", "B percentile"], metrics.map(([k, l], i) => [l, A[k], va[i], B[k], vb[i]])) }),
      wire(root) {
        const svgEl = root.querySelector("#avRadar svg"), tip = root.querySelector("#avRadar .av-tip");
        svgEl.querySelectorAll(".av-pt").forEach((c) => {
          c.addEventListener("pointerenter", () => { const p = c.dataset.p === "A" ? A : B, i = +c.dataset.i, [k, l] = metrics[i]; showTip(tip, svgEl, +c.getAttribute("cx"), +c.getAttribute("cy"), `<b>${p.name} · ${esc(l)}</b><br>${p[k]} (percentile ${(c.dataset.p === "A" ? va : vb)[i]})`); });
          c.addEventListener("pointerleave", () => { tip.hidden = true; });
        });
      },
    };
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
    const parts = [lineChart(), barChart(),
      scatter({ id: "avScatter1", title: "Usage vs. true shooting", xKey: "usg", yKey: "ts", xLabel: "Usage %", yLabel: "True shooting %", xFmt: (v) => `${v}%`, yFmt: (v) => `${v}%`,
        description: "Up and to the right is high volume with high efficiency. Usage % is the share of team plays a player ends while on the floor." }),
      scatter({ id: "avScatter2", title: "Three-point volume vs. accuracy", xKey: "tpa", yKey: "tpp", xLabel: "3PA per game", yLabel: "3P%", xFmt: (v) => v, yFmt: (v) => `${v}%`,
        description: "How many threes each player takes against how often they go in." }),
      radar()];
    root.innerHTML = `<div class="av">
      <p class="av-banner"><b>Admin preview.</b> Charts use <b>sample data</b> (Player A, Player B, Sample player 1…) to show the layout; none of it is real. Only admins can load this page.</p>
      <div class="av-grid2">${parts.map((p) => p.html).join("")}</div>
      ${realHTML()}
    </div>`;
    parts.forEach((p) => p.wire(root));
    const form = root.querySelector("[data-av='game']");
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

  window.BluffAdvancedPreview = { mount };
})();
