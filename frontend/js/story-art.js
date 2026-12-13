/* Bluff — website story graphics (Top Stories, the Stories page, story pages and the Studio's previews).
 *
 * Draws the "art" description the backend attaches to a published story: team logos and colors, the
 * player's headshot, and the right trophy for tournament games. WEBSITE ONLY: X posts stay text-only and
 * nothing here is ever sent to X.
 *
 * Formats (add new ones to FORMATS):
 *   tournament  premium matchup card: trophy in the middle, visitor left, home right; 1 or 2 games
 *   champion    NBA Cup Final winner: the team's logo and colors with the Cup trophy
 *   trade       both teams' colors and logos with a swap mark and a TRADE chip
 *   matchup     two teams split on the diagonal (injury reports)
 *   player      headshot on the team's color with its logo (status updates, statline performances)
 *
 * Every graphic is 16:9 and sized in container units, so the same markup works from a 190px thumbnail
 * to the large lead story. Missing pictures fall back gracefully (a logo shows the team's abbreviation,
 * a headshot shows a plain silhouette).
 */
(function () {
  "use strict";

  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const hex = (c, fb) => (/^[0-9a-f]{6}$/i.test(String(c || "")) ? `#${c}` : fb);
  // The official Bluff logo file (white on black): drawn as-is, never redrawn; "screen" drops its black background.
  // Inside a fixed box (bottom-right, sized to the poster) so page-level image rules can never stretch or move it.
  const BRAND = `<span class="sa-brand"><img src="assets/bluff-logos/full_bluff_logo.jpg" alt="Bluff" decoding="async"></span>`;
  const TROPHIES = { "nba-cup": "assets/trophies/nba-cup.webp", "larry-obrien": "assets/trophies/larry-obrien.webp" };

  function luminance(h) {
    const n = parseInt(h.slice(1), 16);
    const ch = [(n >> 16) & 255, (n >> 8) & 255, n & 255].map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; });
    return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2];
  }
  // The team's main color, unless it's nearly black (then its second color, so the panel still reads as the team).
  function teamColor(t) {
    const a = hex(t && t.color, "#2a2d36");
    const b = hex(t && t.alt_color, a);
    return luminance(a) < 0.012 && luminance(b) > luminance(a) ? b : a;
  }
  function logoSrc(abbr) {
    const file = (window.BluffTeamLogos || {})[abbr];
    return file ? `assets/logos/${file}` : "";
  }
  function logo(t, cls) {
    const src = logoSrc(t.abbr);
    return `<span class="sa-logo ${cls || ""}${src ? "" : " is-missing"}"><b class="sa-logo__abbr">${esc(t.abbr)}</b>${src
      ? `<img src="${esc(src)}" alt="${esc(t.name)}" loading="lazy" decoding="async" onerror="this.parentNode.classList.add('is-missing');this.remove()">` : ""}</span>`;
  }
  // ESPN's official headshot, sized down for the web (the original PNG is ~200 KB).
  function headshotSrc(id) {
    return `https://a.espncdn.com/combiner/i?img=/i/headshots/nba/players/full/${encodeURIComponent(id)}.png&w=640&h=465&cquality=90`;
  }
  const SILHOUETTE = `<svg class="sa-player__silhouette" viewBox="0 0 120 100" aria-hidden="true"><circle cx="60" cy="36" r="20"/><path d="M18 100c2-24 20-38 42-38s40 14 42 38z"/></svg>`;

  /* ---------- tournament ---------- */
  function gameRow(g, single) {
    const away = teamColor(g.away), home = teamColor(g.home);
    const mid = g.final
      ? `<span class="sa-t__score"><b>${esc(g.away.score)}</b><i>–</i><b>${esc(g.home.score)}</b></span><span class="sa-t__time">Final</span>`
      : `<span class="sa-t__at">@</span><span class="sa-t__time">${esc(g.time)}</span>`;
    return `<div class="sa-t__game${single ? " sa-t__game--single" : ""}" style="--away:${away};--home:${home}">
      <div class="sa-t__team sa-t__team--away">${logo(g.away, "sa-logo--t")}<span class="sa-t__name">${esc(g.away.short || g.away.name)}</span></div>
      <div class="sa-t__mid">${mid}</div>
      <div class="sa-t__team sa-t__team--home">${logo(g.home, "sa-logo--t")}<span class="sa-t__name">${esc(g.home.short || g.home.name)}</span></div>
    </div>`;
  }

  function tournament(a) {
    const games = (a.games || []).slice(0, 2);
    if (!games.length) return "";
    const single = games.length === 1;
    const g0 = games[0];
    const trophy = TROPHIES[a.trophy];
    return `<div class="sa sa--tournament sa--t${games.length}" style="--away:${teamColor(g0.away)};--home:${teamColor(g0.home)}" role="img"
        aria-label="${esc([a.competition, a.stage, a.date, ...games.map((g) => `${g.away.name} at ${g.home.name}`)].join(", "))}">
      <span class="sa-t__wash" aria-hidden="true"></span>
      ${trophy ? `<span class="sa-t__trophywrap sa-t__trophywrap--${esc(a.trophy)}" aria-hidden="true"><img class="sa-t__trophy" src="${esc(trophy)}" alt="" decoding="async"></span>` : ""}
      <span class="sa-t__frame" aria-hidden="true"></span>
      <header class="sa-t__head">
        <span class="sa-t__comp">${esc(a.competition)}</span>
        <span class="sa-t__stage">${esc(a.stage)}</span>
      </header>
      ${a.date ? `<span class="sa-t__date">${esc(a.date)}</span>` : ""}
      <div class="sa-t__games">${games.map((g) => gameRow(g, single)).join("")}</div>
      ${BRAND}
    </div>`;
  }

  /* ---------- champion (NBA Cup Final): the winner's logo, colors and the competition's trophy ---------- */
  function champion(a) {
    const t = a.team, trophy = TROPHIES[a.trophy];
    return `<div class="sa sa--champion" style="--team:${teamColor(t)};--team2:${hex(t.alt_color, "#f4c35d")}" role="img"
        aria-label="${esc(`${t.name}, ${a.competition} ${a.title}. Final: ${t.name} ${a.score.split("-")[0]}, ${a.opponent.name} ${a.score.split("-")[1]}`)}">
      <span class="sa-c__wash" aria-hidden="true"></span>
      <span class="sa-c__rays" aria-hidden="true"></span>
      <span class="sa-c__mark" aria-hidden="true">${logo(t, "sa-logo--cbg")}</span>
      ${trophy ? `<span class="sa-c__trophy" aria-hidden="true"><img src="${esc(trophy)}" alt="" decoding="async"></span>` : ""}
      <span class="sa-c__crest">${logo(t, "sa-logo--c")}</span>
      <div class="sa-c__text">
        <span class="sa-c__comp">${esc(a.competition)}</span>
        <span class="sa-c__title">${esc(a.title)}</span>
        <span class="sa-c__team">${esc(t.name)}</span>
        <span class="sa-c__final">FINAL <b>${esc(t.abbr)} ${esc(a.score.split("-")[0])}</b> · ${esc(a.opponent.abbr)} ${esc(a.score.split("-")[1])}</span>
      </div>
      <span class="sa-t__frame" aria-hidden="true"></span>
      ${BRAND}
    </div>`;
  }

  /* ---------- trade: both teams, a swap mark and the TRADE chip (who moves is in the story text) ---------- */
  function trade(a) {
    return `<div class="sa sa--matchup sa--trade" style="--away:${teamColor(a.away)};--home:${teamColor(a.home)}" role="img"
        aria-label="${esc(`Trade between the ${a.away.name} and the ${a.home.name}`)}">
      <span class="sa-m__side sa-m__side--away"><i class="sa-m__abbr">${esc(a.away.abbr)}</i>${logo(a.away, "sa-logo--m")}</span>
      <span class="sa-m__side sa-m__side--home"><i class="sa-m__abbr">${esc(a.home.abbr)}</i>${logo(a.home, "sa-logo--m")}</span>
      <span class="sa-m__at sa-m__swap" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M5 8h13l-3.5-3.5M19 16H6l3.5 3.5"/></svg></span>
      <span class="sa-chip">${esc(a.label || "TRADE")}${a.date ? ` <em>${esc(a.date)}</em>` : ""}</span>
      ${BRAND}
    </div>`;
  }

  /* ---------- matchup (injury reports) ---------- */
  function matchup(a) {
    return `<div class="sa sa--matchup" style="--away:${teamColor(a.away)};--home:${teamColor(a.home)}" role="img"
        aria-label="${esc(`${a.label || ""} ${a.away.name} at ${a.home.name}`)}">
      <span class="sa-m__side sa-m__side--away"><i class="sa-m__abbr">${esc(a.away.abbr)}</i>${logo(a.away, "sa-logo--m")}</span>
      <span class="sa-m__side sa-m__side--home"><i class="sa-m__abbr">${esc(a.home.abbr)}</i>${logo(a.home, "sa-logo--m")}</span>
      <span class="sa-m__at" aria-hidden="true">@</span>
      ${a.label ? `<span class="sa-chip">${esc(a.label)}${a.date ? ` <em>${esc(a.date)}</em>` : ""}</span>` : ""}
      ${BRAND}
    </div>`;
  }

  /* ---------- lineup (one team's starting five) ---------- */
  function lineup(a) {
    return `<div class="sa sa--lineup" style="--team:${teamColor(a.team)}" role="img" aria-label="${esc(`${a.team.name} starting lineup${a.date ? `, ${a.date}` : ""}`)}">
      <i class="sa-l__abbr" aria-hidden="true">${esc(a.team.abbr)}</i>
      ${logo(a.team, "sa-logo--l")}
      <span class="sa-chip sa-chip--l">STARTING LINEUP${a.date ? ` <em>${esc(a.date)}</em>` : ""}</span>
      ${BRAND}
    </div>`;
  }

  /* ---------- the game, on performance posters: both teams and the score (only when confirmed) ---------- */
  function scorebar(g) {
    if (!g || !g.away || !g.home) return "";
    const side = (t) => `<span class="sa-s__team">${logo(t, "sa-logo--s")}<b>${esc(t.score)}</b></span>`;
    return `<span class="sa-score" aria-hidden="true">${side(g.away)}<span class="sa-s__state">${esc(g.state || "")}</span>${side(g.home)}</span>`;
  }

  /* ---------- player (status updates, statlines) ---------- */
  function player(a) {
    const color = teamColor(a.team);
    return `<div class="sa sa--player" style="--team:${color}" role="img" aria-label="${esc(`${a.player.name}, ${a.team.name}${a.label ? `, ${a.label}` : ""}`)}">
      <span class="sa-p__mark" aria-hidden="true">${logoSrc(a.team.abbr) ? `<img src="${esc(logoSrc(a.team.abbr))}" alt="" decoding="async">` : ""}</span>
      ${a.game ? scorebar(a.game) : logo(a.team, "sa-logo--badge")}
      <span class="sa-player">${SILHOUETTE}<img class="sa-player__shot" src="${esc(headshotSrc(a.player.id))}" alt="" loading="lazy" decoding="async"
        onload="this.parentNode.classList.add('has-shot')" onerror="this.remove()"></span>
      <span class="sa-p__info"><b class="sa-p__name">${esc(a.player.name)}</b>${a.label ? `<span class="sa-chip sa-chip--p">${esc(a.label)}</span>` : ""}</span>
      ${BRAND}
    </div>`;
  }

  /* ---------- duo (two teammates' nights in one story) ---------- */
  function duo(a) {
    const color = teamColor(a.team);
    const one = (p, side) => `<span class="sa-d__p sa-d__p--${side}"><span class="sa-player sa-player--d">${SILHOUETTE}<img class="sa-player__shot" src="${esc(headshotSrc(p.id))}" alt=""
        loading="lazy" decoding="async" onload="this.parentNode.classList.add('has-shot')" onerror="this.remove()"></span>
      <span class="sa-d__info"><b class="sa-p__name">${esc(p.name)}</b><span class="sa-chip sa-chip--p">${esc(p.label)}</span></span></span>`;
    return `<div class="sa sa--player sa--duo" style="--team:${color}" role="img" aria-label="${esc(a.players.map((p) => `${p.name}, ${p.label}`).join("; "))}">
      <span class="sa-p__mark" aria-hidden="true">${logoSrc(a.team.abbr) ? `<img src="${esc(logoSrc(a.team.abbr))}" alt="" decoding="async">` : ""}</span>
      ${a.game ? scorebar(a.game) : logo(a.team, "sa-logo--badge")}${one(a.players[0], "a")}${one(a.players[1], "b")}
      ${BRAND}
    </div>`;
  }

  const FORMATS = { tournament, matchup, player, duo, lineup, champion, trade };

  function html(art) {
    if (!art || !FORMATS[art.type]) return "";
    try { return FORMATS[art.type](art); } catch (e) { return ""; }
  }

  window.BluffStoryArt = { html, FORMATS, teamColor, headshotSrc };
})();
