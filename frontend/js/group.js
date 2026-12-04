/* =========================================================
   Bluff — Group detail prototype
   Renders #groups/<groupId>[/<tab>] into #groupApp.
   Tabs: overview · draft · leaderboard · members

   Everything here runs on dummy data held in JavaScript state.
   To connect the backend later, replace the DATA section with
   API responses and call the engine functions (makePick,
   settleResults…) from server events instead of local timers.
   ========================================================= */
(function () {
  "use strict";

  /* =======================================================
     1. DATA (dummy) — swap these for API responses later
     ======================================================= */
  const CONFIG = {
    stake: 100,              // Credits risked per pick
    pickSeconds: 30,         // draft clock per pick
    rounds: 2,               // picks per member
    startingBalance: 10000,  // Credits each member started with
    autoPickDelay: 2500,     // ms to show "time expired" before auto-pick
    youId: "carlos"          // the signed-in member (until auth exists)
  };

  const GROUPS = {
    "nba-friends": {
      id: "nba-friends",
      name: "NBA Friends",
      created: "November 2026",
      ownerId: "carlos",
      inviteCode: "BLF-7Q4K",
      slate: "Tonight's slate",
      slateDate: "Fri, Dec 4",
      nextDraft: { when: "Sat, Dec 5 · 6:00 PM CT", label: "Weekend slate" }
    }
  };

  // hue = avatar color; photo = image URL when real profile pictures exist
  const MEMBERS = [
    { id: "carlos",   name: "Carlos",   hue: 32,  photo: null, role: "Owner",  joined: "Nov 2, 2026", net: 1250, wins: 18, losses: 9 },
    { id: "caleb",    name: "Caleb",    hue: 205, photo: null, role: "Member", joined: "Nov 2, 2026", net: 850,  wins: 15, losses: 10 },
    { id: "duffy",    name: "Duffy",    hue: 150, photo: null, role: "Member", joined: "Nov 3, 2026", net: 420,  wins: 13, losses: 11 },
    { id: "harrison", name: "Harrison", hue: 275, photo: null, role: "Member", joined: "Nov 9, 2026", net: -150, wins: 10, losses: 14 },
    { id: "limiting", name: "Limiting", hue: 355, photo: null, role: "Member", joined: "Nov 4, 2026", net: -600, wins: 7,  losses: 16 }
  ];

  const TEAM_NAMES = {
    BOS: "Boston Celtics", CLE: "Cleveland Cavaliers", DAL: "Dallas Mavericks", DEN: "Denver Nuggets",
    DET: "Detroit Pistons", GSW: "Golden State Warriors", LAL: "Los Angeles Lakers", MIN: "Minnesota Timberwolves",
    NYK: "New York Knicks", OKC: "Oklahoma City Thunder", PHX: "Phoenix Suns", SAS: "San Antonio Spurs"
  };

  const GAMES = [
    { id: "den-min", away: "DEN", home: "MIN", time: "7:00 PM CT" },
    { id: "nyk-bos", away: "NYK", home: "BOS", time: "6:30 PM CT" },
    { id: "sas-okc", away: "SAS", home: "OKC", time: "7:00 PM CT" },
    { id: "phx-gsw", away: "PHX", home: "GSW", time: "9:00 PM CT" },
    { id: "cle-det", away: "CLE", home: "DET", time: "6:00 PM CT" },
    { id: "dal-lal", away: "DAL", home: "LAL", time: "9:30 PM CT" }
  ];

  // Dummy lines and odds — not live sportsbook data.
  // headshot: set to an image URL once licensed player photos are available.
  const PROPS = [
    { id: "edwards-pts",  player: "Anthony Edwards",         team: "MIN", opp: "DEN", game: "den-min", stat: "pts", line: 27.5, over: -110, under: -110, last5: [32, 24, 29, 31, 26], headshot: null },
    { id: "tatum-reb",    player: "Jayson Tatum",            team: "BOS", opp: "NYK", game: "nyk-bos", stat: "reb", line: 8.5,  over: 105,  under: -125, last5: [10, 7, 11, 9, 8],   headshot: null },
    { id: "curry-ast",    player: "Stephen Curry",           team: "GSW", opp: "PHX", game: "phx-gsw", stat: "ast", line: 5.5,  over: -115, under: -105, last5: [7, 4, 8, 6, 5],     headshot: null },
    { id: "jokic-ast",    player: "Nikola Jokić",            team: "DEN", opp: "MIN", game: "den-min", stat: "ast", line: 10.5, over: -120, under: 100,  last5: [12, 9, 14, 11, 8],  headshot: null },
    { id: "sga-pts",      player: "Shai Gilgeous-Alexander", team: "OKC", opp: "SAS", game: "sas-okc", stat: "pts", line: 31.5, over: -115, under: -105, last5: [34, 29, 38, 31, 27], headshot: null },
    { id: "brunson-pts",  player: "Jalen Brunson",           team: "NYK", opp: "BOS", game: "nyk-bos", stat: "pts", line: 26.5, over: -110, under: -110, last5: [24, 31, 22, 28, 25], headshot: null },
    { id: "wemby-reb",    player: "Victor Wembanyama",       team: "SAS", opp: "OKC", game: "sas-okc", stat: "reb", line: 11.5, over: -105, under: -115, last5: [13, 10, 15, 12, 9],  headshot: null },
    { id: "luka-pts",     player: "Luka Dončić",             team: "LAL", opp: "DAL", game: "dal-lal", stat: "pts", line: 30.5, over: -110, under: -110, last5: [35, 28, 33, 26, 31], headshot: null },
    { id: "booker-pts",   player: "Devin Booker",            team: "PHX", opp: "GSW", game: "phx-gsw", stat: "pts", line: 25.5, over: 100,  under: -120, last5: [28, 22, 27, 30, 19], headshot: null },
    { id: "mitchell-pts", player: "Donovan Mitchell",        team: "CLE", opp: "DET", game: "cle-det", stat: "pts", line: 26.5, over: -110, under: -110, last5: [29, 24, 31, 22, 27], headshot: null },
    { id: "cade-ast",     player: "Cade Cunningham",         team: "DET", opp: "CLE", game: "cle-det", stat: "ast", line: 9.5,  over: -105, under: -115, last5: [11, 8, 10, 12, 7],  headshot: null },
    { id: "towns-reb",    player: "Karl-Anthony Towns",      team: "NYK", opp: "BOS", game: "nyk-bos", stat: "reb", line: 12.5, over: 110,  under: -130, last5: [14, 11, 13, 10, 15], headshot: null },
    { id: "murray-pts",   player: "Jamal Murray",            team: "DEN", opp: "MIN", game: "den-min", stat: "pts", line: 21.5, over: -115, under: -105, last5: [24, 18, 26, 20, 23], headshot: null },
    { id: "brown-pts",    player: "Jaylen Brown",            team: "BOS", opp: "NYK", game: "nyk-bos", stat: "pts", line: 24.5, over: -110, under: -110, last5: [27, 21, 26, 30, 22], headshot: null },
    { id: "holmgren-reb", player: "Chet Holmgren",           team: "OKC", opp: "SAS", game: "sas-okc", stat: "reb", line: 8.5,  over: -110, under: -110, last5: [9, 7, 11, 8, 10],   headshot: null },
    { id: "davis-reb",    player: "Anthony Davis",           team: "DAL", opp: "LAL", game: "dal-lal", stat: "reb", line: 11.5, over: -120, under: 100,  last5: [13, 12, 9, 14, 11], headshot: null }
  ];

  // The prototype opens mid-draft: 6 picks made, pick 7 on the clock.
  const SEED_DRAFT = {
    order: ["carlos", "caleb", "duffy", "harrison", "limiting"],   // round-1 order (randomized at draft start)
    startedMinutesAgo: 12,
    secondsLeft: 24,
    picks: [
      { propId: "edwards-pts", side: "over",  minutesAgo: 11 },
      { propId: "tatum-reb",   side: "under", minutesAgo: 9 },
      { propId: "jokic-ast",   side: "over",  minutesAgo: 6 },
      { propId: "sga-pts",     side: "over",  minutesAgo: 4 },
      { propId: "brunson-pts", side: "under", minutesAgo: 2 },
      { propId: "wemby-reb",   side: "over",  minutesAgo: 1 }
    ]
  };

  const SEED_HISTORY = [   // older activity, newest first
    { memberId: "duffy",    text: "<b>Duffy</b> moved into 3rd place", label: "Yesterday" },
    { memberId: "harrison", text: "<b>Harrison</b> joined the group",  label: "Nov 9" }
  ];

  const TABS = ["overview", "draft", "leaderboard", "members"];
  const STAT_LABEL = { pts: "Points", reb: "Rebounds", ast: "Assists" };
  const STAT_SHORT = { pts: "PTS", reb: "REB", ast: "AST" };

  /* =======================================================
     2. STATE
     ======================================================= */
  let state = null;
  let mounted = false;
  let expireTimer = null;
  let confirmTimer = null;
  let freshPick = 0;

  function createState(groupId) {
    const s = {
      groupId,
      tab: "overview",
      members: MEMBERS.map((m) => ({ ...m })),
      order: SEED_DRAFT.order.slice(),
      picks: [],
      selection: null,      // { propId, side }
      confirming: null,     // { propId, side, memberId }
      filter: "all",
      hideDrafted: false,
      clock: { endsAt: Date.now() + SEED_DRAFT.secondsLeft * 1000, pausedLeft: null, expired: false },
      activity: [],
      moves: {},
      menuOpen: false
    };
    state = s;

    SEED_DRAFT.picks.forEach((p, i) => {
      const n = i + 1;
      s.picks.push({ n, memberId: memberIdForPick(n), propId: p.propId, side: p.side, auto: false, result: null });
    });

    // Activity: newest first
    s.picks.slice().reverse().forEach((p, i) => {
      const seed = SEED_DRAFT.picks[p.n - 1];
      s.activity.push(activityItem(p.memberId, `<b>${memberName(p.memberId)}</b> drafted ${pickLabel(prop(p.propId), p.side)}`, Date.now() - seed.minutesAgo * 60000));
    });
    s.activity.push(activityItem(null, "<b>The group draft has started</b> · order randomized", Date.now() - SEED_DRAFT.startedMinutesAgo * 60000));
    SEED_HISTORY.forEach((h) => s.activity.push({ ...activityItem(h.memberId, h.text, null), label: h.label }));
    return s;
  }

  /* =======================================================
     3. HELPERS
     ======================================================= */
  const app = () => document.getElementById("groupApp");
  const group = () => GROUPS[state.groupId];
  const prop = (id) => PROPS.find((p) => p.id === id);
  const member = (id) => state.members.find((m) => m.id === id);
  const memberName = (id) => member(id).name;
  const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);
  const oddsFor = (p, side) => (side === "over" ? p.over : p.under);
  const fmtOdds = (n) => (n > 0 ? `+${n}` : `${n}`);
  const payout = (odds) => (odds > 0 ? Math.round(CONFIG.stake * odds / 100) : Math.round(CONFIG.stake * 100 / Math.abs(odds)));
  const pickLabel = (p, side) => `${p.player} ${cap(side)} ${p.line} ${STAT_LABEL[p.stat]}`;
  const ordinal = (n) => {
    const s = ["th", "st", "nd", "rd"];
    const v = n % 100;
    return n + (s[(v - 20) % 10] || s[v] || s[0]);
  };
  const logo = (abbr) => `assets/logos/${(window.BluffTeamLogos || {})[abbr] || ""}`;

  function esc(s) {
    return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  function fmtNet(n) {
    return `<span class="${n >= 0 ? "gain" : "loss"}">${n >= 0 ? "+" : "−"}${Math.abs(n).toLocaleString()}</span>`;
  }

  function activityItem(memberId, text, at) {
    return { memberId, text, at };
  }

  function addActivity(memberId, text) {
    state.activity.unshift(activityItem(memberId, text, Date.now()));
  }

  function timeAgo(item) {
    if (item.label) return item.label;
    const mins = Math.floor((Date.now() - item.at) / 60000);
    if (mins < 1) return "Just now";
    if (mins < 60) return `${mins}m`;
    return `${Math.floor(mins / 60)}h`;
  }

  function icon(name, cls = "") {
    return `<svg class="icon ${cls}" aria-hidden="true"><use href="#i-${name}"/></svg>`;
  }

  function avatar(id, size = "") {
    const m = member(id);
    const inner = m.photo ? `<img src="${esc(m.photo)}" alt="">` : esc(m.name.charAt(0));
    return `<span class="g-av ${size}" style="--h:${m.hue}" title="${esc(m.name)}" aria-hidden="true">${inner}</span>`;
  }

  function medal(place, large = false) {
    const tone = ["gold", "silver", "bronze"][place - 1];
    return `<svg class="g-medal g-medal--${tone}${large ? " g-medal--lg" : ""}" viewBox="0 0 32 40" role="img" aria-label="${cap(tone)} medal, ${ordinal(place)} place">
      <path class="rib" d="M5 0h8l6 15h-8z"/><path class="rib" d="M27 0h-8l-6 15h8z"/>
      <circle class="disc" cx="16" cy="27" r="12"/><circle class="ring" cx="16" cy="27" r="8.6"/>
      <path class="shine" d="M8.6 22.5a8.6 8.6 0 0 1 6-4.4l-.4 1.6a7 7 0 0 0-4.3 3.4z"/>
      <text x="16" y="31.2" text-anchor="middle">${place}</text></svg>`;
  }

  function headshot(p, small = false) {
    const img = p.headshot
      ? `<img src="${esc(p.headshot)}" alt="">`
      : `<svg viewBox="0 0 40 40" aria-hidden="true"><circle cx="20" cy="15" r="8"/><path d="M4 40c1.5-9 8-13.5 16-13.5S34.5 31 36 40z"/></svg>`;
    return `<div class="g-shotwrap"><div class="g-shot${small ? " g-shot--sm" : ""}">${img}</div>${small ? "" : `<img class="g-shot__team" src="${logo(p.team)}" alt="${p.team} logo">`}</div>`;
  }

  function ranked() {
    return state.members.slice().sort((a, b) => b.net - a.net || b.wins - a.wins);
  }

  function winPct(m) {
    const games = m.wins + m.losses;
    return games ? (m.wins / games) * 100 : 0;
  }

  /* =======================================================
     4. DRAFT ENGINE (snake order, clock, picks)
     ======================================================= */
  const totalPicks = () => state.order.length * CONFIG.rounds;
  const currentPickNo = () => state.picks.length + 1;
  const isComplete = () => state.picks.length >= totalPicks();
  const roundOf = (n) => Math.ceil(n / state.order.length);
  const pickInRound = (n) => ((n - 1) % state.order.length) + 1;
  const takenBy = (propId) => state.picks.find((p) => p.propId === propId);

  // Snake: odd rounds follow the order, even rounds reverse it.
  function memberIdForPick(n) {
    const len = state.order.length;
    const i = (n - 1) % len;
    return roundOf(n) % 2 === 1 ? state.order[i] : state.order[len - 1 - i];
  }

  function upcomingMembers(count) {
    const list = [];
    for (let n = currentPickNo() + 1; n <= totalPicks() && list.length < count; n++) list.push(memberIdForPick(n));
    return list;
  }

  function nextPickFor(memberId) {
    for (let n = currentPickNo(); n <= totalPicks(); n++) if (memberIdForPick(n) === memberId) return n;
    return null;
  }

  function secondsLeft() {
    if (isComplete()) return 0;
    if (state.clock.pausedLeft !== null) return state.clock.pausedLeft;
    return Math.max(0, Math.ceil((state.clock.endsAt - Date.now()) / 1000));
  }

  function restartClock() {
    clearTimeout(expireTimer);
    state.clock = { endsAt: Date.now() + CONFIG.pickSeconds * 1000, pausedLeft: null, expired: false };
  }

  function togglePause() {
    if (isComplete() || state.clock.expired || state.confirming) return;
    if (state.clock.pausedLeft === null) {
      state.clock.pausedLeft = secondsLeft();
    } else {
      state.clock.endsAt = Date.now() + state.clock.pausedLeft * 1000;
      state.clock.pausedLeft = null;
    }
    render();
  }

  function canPick() {
    return !isComplete() && !state.clock.expired && !state.confirming;
  }

  function selectSide(propId, side) {
    if (!canPick() || takenBy(propId)) return;
    const same = state.selection && state.selection.propId === propId && state.selection.side === side;
    state.selection = same ? null : { propId, side };
    render();
  }

  function confirmSelection() {
    if (!state.selection || !canPick()) return;
    const { propId, side } = state.selection;
    if (takenBy(propId)) { state.selection = null; render(); return; }
    state.confirming = { propId, side, memberId: memberIdForPick(currentPickNo()) };
    state.clock.pausedLeft = secondsLeft();   // freeze the clock during the confirmation beat
    render();
    clearTimeout(confirmTimer);
    confirmTimer = setTimeout(() => {
      state.confirming = null;
      makePick(propId, side, false);
    }, 1100);
  }

  function makePick(propId, side, auto) {
    if (isComplete() || takenBy(propId)) return;   // never draft the same prediction twice
    const n = currentPickNo();
    const memberId = memberIdForPick(n);
    state.picks.push({ n, memberId, propId, side, auto, result: null });
    freshPick = n;
    addActivity(memberId, `<b>${esc(memberName(memberId))}</b> ${auto ? "auto-drafted" : "drafted"} ${pickLabel(prop(propId), side)}`);
    state.selection = null;

    if (isComplete()) {
      clearTimeout(expireTimer);
      state.clock = { endsAt: 0, pausedLeft: 0, expired: false };
      addActivity(null, `<b>The draft is complete</b> · ${totalPicks()} picks locked`);
      toast("Draft complete. Simulate results from the Leaderboard tab.");
    } else {
      restartClock();
    }
    render();
  }

  // Auto-pick when the clock runs out: best available prop, side chosen by recent form.
  function autoPick() {
    const open = PROPS.filter((p) => !takenBy(p.id));
    if (!open.length) return;
    const p = open[0];
    const avg = p.last5.reduce((a, b) => a + b, 0) / p.last5.length;
    makePick(p.id, avg >= p.line ? "over" : "under", true);
  }

  function onExpire() {
    state.clock.expired = true;
    state.selection = null;
    const pickNo = currentPickNo();
    announce(`Time expired. ${memberName(memberIdForPick(pickNo))}'s turn ended.`);
    render();
    clearTimeout(expireTimer);
    expireTimer = setTimeout(() => {
      if (currentPickNo() === pickNo && state.clock.expired) autoPick();
    }, CONFIG.autoPickDelay);
  }

  function restartDraft() {
    clearTimeout(expireTimer);
    clearTimeout(confirmTimer);
    const order = state.order.slice();
    for (let i = order.length - 1; i > 0; i--) {   // Fisher–Yates shuffle → random draft order
      const j = Math.floor(Math.random() * (i + 1));
      [order[i], order[j]] = [order[j], order[i]];
    }
    state.order = order;
    state.picks = [];
    state.selection = null;
    state.confirming = null;
    restartClock();
    addActivity(null, `<b>A new draft has started</b> · order randomized (${order.map(memberName).join(", ")})`);
    toast(`New draft order: ${order.map(memberName).join(" → ")}`);
    render();
  }

  // Demo only: settle every drafted pick with a random result weighted by recent form.
  function simulateResults() {
    const open = state.picks.filter((p) => !p.result);
    if (!open.length) { toast("No unsettled picks yet. Draft some predictions first."); return; }

    const before = {};
    ranked().forEach((m, i) => { before[m.id] = i + 1; });

    open.forEach((pk) => {
      const p = prop(pk.propId);
      const m = member(pk.memberId);
      const overs = p.last5.filter((v) => v > p.line).length;
      const pOver = 0.35 + overs * 0.06;
      const won = Math.random() < (pk.side === "over" ? pOver : 1 - pOver);
      const delta = won ? payout(oddsFor(p, pk.side)) : -CONFIG.stake;
      pk.result = won ? "win" : "loss";
      m.net += delta;
      if (won) m.wins += 1; else m.losses += 1;
      addActivity(m.id, `<b>${esc(m.name)}</b> ${won ? "hit" : "missed"} ${pickLabel(p, pk.side)} · ${fmtNet(delta)}`);
    });

    state.moves = {};
    ranked().forEach((m, i) => {
      const move = before[m.id] - (i + 1);
      state.moves[m.id] = move;
      if (move > 0) addActivity(m.id, `<b>${esc(m.name)}</b> moved into ${ordinal(i + 1)} place`);
    });

    toast(`Settled ${open.length} pick${open.length === 1 ? "" : "s"}. Leaderboard updated.`);
    render();
  }

  /* =======================================================
     5. VIEWS
     ======================================================= */
  function statusInfo() {
    return isComplete()
      ? { active: false, label: "Waiting for draft" }
      : { active: true, label: "Draft active" };
  }

  function headerHTML() {
    const g = group();
    const st = statusInfo();
    const tabLabels = {
      overview: "Overview",
      draft: `Draft${st.active ? "<i aria-hidden=\"true\"></i>" : ""}`,
      leaderboard: "Leaderboard",
      members: `Members<small>${state.members.length}</small>`
    };
    const tabs = TABS.map((t) => `<button class="g-tab" role="tab" type="button" id="g-tab-${t}" aria-controls="g-panel" aria-selected="${state.tab === t}" data-action="tab" data-tab="${t}" data-key="tab-${t}">${tabLabels[t]}</button>`).join("");
    const menu = state.menuOpen ? `
      <div class="g-menu" role="menu">
        <button role="menuitem" type="button" data-action="copy-code">${icon("copy")}Copy invite code</button>
        <button role="menuitem" type="button" data-action="invite">${icon("userplus")}Invite members</button>
        <button role="menuitem" type="button" data-action="soon" data-msg="Group settings are coming soon.">${icon("settings")}Group settings</button>
        <button role="menuitem" type="button" class="is-danger" data-action="leave">${icon("door")}Leave group</button>
      </div>` : "";

    return `
      <a class="g-back" href="#groups">${icon("chevron")}Your Groups</a>
      <div class="g-head">
        <div>
          <h1 class="g-head__title">${esc(g.name)}</h1>
          <div class="g-head__meta">
            <span class="g-stack">${state.members.map((m) => avatar(m.id, "g-av--sm")).join("")}</span>
            <span><b>${state.members.length}</b> members</span>
            <span>Created <b>${esc(g.created)}</b></span>
            <span>Owner <b>${esc(memberName(g.ownerId))}</b></span>
          </div>
        </div>
        <div class="g-head__right">
          <span class="g-pill${st.active ? "" : " g-pill--idle"}"><i></i>${st.label}</span>
          <button class="g-iconbtn" type="button" aria-label="Group menu" aria-haspopup="menu" aria-expanded="${state.menuOpen}" data-action="menu" data-key="menu">${icon("dots")}</button>
          ${menu}
        </div>
      </div>
      <nav class="g-tabs" role="tablist" aria-label="Group sections">${tabs}</nav>`;
  }

  function ringHTML(size) {
    const sec = secondsLeft();
    const c = 2 * Math.PI * 44;
    const off = c * (1 - sec / CONFIG.pickSeconds);
    const label = state.clock.expired ? "Time's up" : state.clock.pausedLeft !== null && !isComplete() && !state.confirming ? "Paused" : "left";
    return `<div class="g-timer" data-clock style="width:${size}px;height:${size}px" role="timer" aria-label="Time remaining">
      <svg viewBox="0 0 100 100" aria-hidden="true"><circle class="track" cx="50" cy="50" r="44"/><circle class="prog" cx="50" cy="50" r="44" stroke-dasharray="${c.toFixed(1)}" stroke-dashoffset="${off.toFixed(1)}"/></svg>
      <div class="g-timer__text"><b style="font-size:${Math.round(size * 0.3)}px">${fmtClock(sec)}</b><span style="font-size:${Math.max(8, Math.round(size * 0.085))}px" data-clock-label>${label}</span></div>
    </div>`;
  }

  function fmtClock(sec) {
    return `${String(Math.floor(sec / 60)).padStart(2, "0")}:${String(sec % 60).padStart(2, "0")}`;
  }

  function clockStateClass() {
    if (isComplete()) return "is-done";
    if (state.clock.expired) return "is-expired";
    if (state.clock.pausedLeft !== null && !state.confirming) return "is-paused";
    return secondsLeft() <= 10 ? "is-low" : "";
  }

  /* ---------- Overview ---------- */
  function overviewHTML() {
    const g = group();
    const n = currentPickNo();
    const total = totalPicks();
    const progress = Array.from({ length: total }, (_, i) => `<span class="${i < state.picks.length ? "is-done" : i === state.picks.length ? "is-now" : ""}"></span>`).join("");

    let status;
    if (isComplete()) {
      status = `
        <section class="g-status">
          <div class="g-status__row"><span class="g-pill g-pill--idle"><i></i>Waiting for draft</span><span class="g-eyebrow">${esc(g.slate)} · picks locked</span></div>
          <h2 class="g-status__big">Draft complete</h2>
          <p class="g-muted" style="margin-top:var(--s-3)">All ${total} picks are in. Results settle after tonight's games.</p>
          <div class="g-progress">${progress}</div>
          <div class="g-status__foot"><span class="g-muted g-small">Next draft · ${esc(g.nextDraft.when)}</span>
            <span class="btn-row" style="margin:0"><button class="btn btn--ghost" type="button" data-action="tab" data-tab="draft">View draft board</button><button class="btn btn--accent" type="button" data-action="restart">Restart demo draft</button></span></div>
        </section>`;
    } else {
      const who = memberIdForPick(n);
      const next = upcomingMembers(3).map(memberName);
      status = `
        <section class="g-status ${clockStateClass()}" data-clock-root>
          <div class="g-status__row"><span class="g-pill"><i></i>Draft active</span><span class="g-eyebrow">${esc(g.slate)} · Snake draft · ${CONFIG.rounds} rounds</span></div>
          <div class="g-status__row g-status__row--end">
            <div>
              <h2 class="g-status__big">Round ${roundOf(n)} · Pick ${n} of ${total}</h2>
              <div class="g-status__who">${avatar(who, "g-av--lg")}<div><span class="g-otc"><i></i>${state.clock.expired ? "Turn ended" : "On the clock"}</span><b>${esc(memberName(who))}</b></div></div>
            </div>
            ${ringHTML(92)}
          </div>
          <div class="g-progress">${progress}</div>
          <div class="g-status__foot">
            <span class="g-muted g-small">${state.picks.length} of ${total} picks made${next.length ? ` · Up next: <b style="color:var(--text)">${esc(next[0])}</b>${next.slice(1).map((x) => ", " + esc(x)).join("")}` : ""}</span>
            <button class="btn btn--accent" type="button" data-action="tab" data-tab="draft">Enter draft room${icon("chevron")}</button>
          </div>
        </section>`;
    }

    const games = GAMES.map((gm) => {
      const picks = state.picks.filter((p) => prop(p.propId).game === gm.id).length;
      const open = PROPS.filter((p) => p.game === gm.id && !takenBy(p.id)).length;
      const tag = picks ? `${picks} group pick${picks === 1 ? "" : "s"}` : `${open} prop${open === 1 ? "" : "s"} open`;
      const team = (t) => `<div class="g-game__team"><img src="${logo(t)}" alt="">${t}<span>${esc(TEAM_NAMES[t].split(" ").pop())}</span></div>`;
      return `<div class="g-game"><div class="g-game__teams">${team(gm.away)}${team(gm.home)}</div>
        <div class="g-game__side"><span class="g-game__time">${gm.time}</span><span class="g-tag">${tag}</span></div></div>`;
    }).join("");

    const board = ranked().map((m, i) => `<li><span class="g-rank">${i < 3 ? medal(i + 1) : i + 1}</span>${avatar(m.id)}<span class="g-name">${esc(m.name)}<small>${m.wins}–${m.losses}</small></span><b class="g-mono">${fmtNet(m.net)}</b></li>`).join("");

    return `
      <div class="g-ov">
        <div class="g-col">
          ${status}
          <div class="g-next">${icon("cal")}<p><b>Next scheduled draft · ${esc(g.nextDraft.when)}</b><span class="g-muted g-small">${esc(g.nextDraft.label)} · ${total} picks · order re-randomized each draft</span></p></div>
          <section>
            <header class="block__head"><h2 class="block__title">Tonight's games</h2><span class="g-muted g-small">${esc(g.slateDate)}</span></header>
            <div class="g-games">${games}</div>
          </section>
        </div>
        <div class="g-col">
          <section class="g-panel"><div class="g-panel__head"><h2 class="g-panel__title">Leaderboard</h2><button class="g-linkbtn" type="button" data-action="tab" data-tab="leaderboard">Full board</button></div><ol class="g-lbmini">${board}</ol></section>
          <section class="g-panel"><div class="g-panel__head"><h2 class="g-panel__title">Recent activity</h2></div>${feedHTML(9)}</section>
        </div>
      </div>`;
  }

  function feedHTML(limit) {
    const items = state.activity.slice(0, limit).map((a) => {
      const pic = a.memberId ? avatar(a.memberId, "g-av--sm") : `<span class="g-sys">${icon("bolt")}</span>`;
      return `<li>${pic}<span>${a.text}</span><time>${timeAgo(a)}</time></li>`;
    }).join("");
    return `<ul class="g-feed">${items}</ul>`;
  }

  /* ---------- Draft ---------- */
  function draftClockHTML() {
    const g = group();
    const total = totalPicks();
    if (isComplete()) {
      return `
        <section class="g-clock is-done">
          <div class="g-clock__meta"><span class="g-eyebrow">Snake draft · ${esc(g.slate)}</span><div class="g-rp">${total} of ${total} picks</div><p>Next draft · ${esc(g.nextDraft.when)}</p></div>
          <div class="g-clock__who"><span class="g-otc"><i></i>Draft complete</span><div class="g-clock__name"><b>Picks locked</b></div></div>
          <div class="g-clock__right"><button class="btn btn--accent" type="button" data-action="restart">${icon("shuffle")}Restart demo draft</button></div>
        </section>`;
    }
    const n = currentPickNo();
    const who = memberIdForPick(n);
    const next = upcomingMembers(3).map(memberName);
    const paused = state.clock.pausedLeft !== null && !state.confirming;
    return `
      <section class="g-clock ${clockStateClass()}" data-clock-root aria-live="polite">
        <div class="g-clock__meta"><span class="g-eyebrow">Snake draft · ${esc(g.slate)}</span><div class="g-rp">Round ${roundOf(n)} · Pick ${n} of ${total}</div><p>${next.length ? `Up next: ${next.map(esc).join(" → ")}` : "Final pick of the draft"}</p></div>
        <div class="g-clock__who"><span class="g-otc"><i></i>${state.clock.expired ? "Turn ended" : "On the clock"}</span>
          <div class="g-clock__name">${avatar(who, "g-av--xl")}<b>${esc(memberName(who))}</b></div>
          ${state.clock.expired ? `<span class="g-expired">${icon("clock")}Time expired · auto-pick coming</span>` : ""}</div>
        <div class="g-clock__right">${ringHTML(104)}
          <div class="g-clock__ctl">
            <button class="g-mini" type="button" data-action="pause" data-key="pause" ${state.clock.expired || state.confirming ? "disabled" : ""}>${icon(paused ? "play" : "pause")}${paused ? "Resume" : "Pause"}</button>
            <span class="g-mini">${CONFIG.pickSeconds}s per pick</span>
          </div>
        </div>
      </section>`;
  }

  function boardHTML() {
    const len = state.order.length;
    const head = `<div class="g-board__row"><div class="g-board__lab"><span>DRAFT BOARD</span></div>${state.order.map((id, i) => `<div class="g-board__hd">${avatar(id, "g-av--sm")}${esc(memberName(id))}<small>#${i + 1}</small></div>`).join("")}</div>`;
    let rows = "";
    for (let r = 1; r <= CONFIG.rounds; r++) {
      const forward = r % 2 === 1;
      const first = (r - 1) * len + 1;
      rows += `<div class="g-board__row"><div class="g-board__lab"><b>RD ${r}</b><span>${forward ? "→" : "←"} ${first}–${first + len - 1}</span></div>`;
      state.order.forEach((id, col) => {
        const n = (r - 1) * len + (forward ? col + 1 : len - col);
        const pk = state.picks[n - 1];
        const tag = `<span class="no">${r}.${pickInRound(n)} · #${n}</span>`;
        if (pk) {
          const p = prop(pk.propId);
          const res = pk.result ? ` <span class="g-res g-res--${pk.result}">${pk.result === "win" ? "✓" : "✗"}</span>` : "";
          rows += `<div class="g-cell${n === freshPick ? " is-fresh" : ""}">${tag}<span class="pl">${esc(p.player.split(" ").slice(1).join(" ") || p.player)}${res}</span><span class="pk">${cap(pk.side)} ${p.line} ${STAT_SHORT[p.stat]}${pk.auto ? " · auto" : ""}</span></div>`;
        } else if (n === currentPickNo()) {
          rows += `<div class="g-cell is-now">${tag}<span class="pl">${state.clock.expired ? "TIME EXPIRED" : "ON THE CLOCK"}</span><span class="pk">${esc(memberName(id))}</span></div>`;
        } else {
          rows += `<div class="g-cell is-next">${tag}<span class="pl">Upcoming</span></div>`;
        }
      });
      rows += "</div>";
    }
    return `<div class="g-boardwrap"><div class="g-board" style="--cols:${len}" role="table" aria-label="Snake draft board">${head}${rows}</div></div>`;
  }

  function propCardHTML(p) {
    const pk = takenBy(p.id);
    const sel = state.selection && state.selection.propId === p.id ? state.selection.side : null;
    const disabled = !canPick();
    const mx = Math.max(...p.last5, p.line) * 1.12;
    const overs = p.last5.filter((v) => v > p.line).length;
    const bars = p.last5.map((v) => `<i class="${v > p.line ? "is-over" : ""}" style="height:${((v / mx) * 100).toFixed(0)}%"></i>`).join("");
    const side = (s) => `<button class="g-side" type="button" data-action="side" data-prop="${p.id}" data-side="${s}" data-key="side-${p.id}-${s}" aria-pressed="${sel === s}" ${disabled ? "disabled" : ""} aria-label="${s === "over" ? "Over" : "Under"} ${p.line} ${STAT_LABEL[p.stat]}, odds ${fmtOdds(oddsFor(p, s))}"><span>${s.toUpperCase()}</span><b>${fmtOdds(oddsFor(p, s))}</b></button>`;
    const action = pk
      ? `<div class="g-drafted">${avatar(pk.memberId, "g-av--sm")}<span><b>${esc(memberName(pk.memberId))}</b> drafted</span><em>${pk.side.toUpperCase()} ${fmtOdds(oddsFor(p, pk.side))}</em></div>`
      : `<div class="g-sides" role="group" aria-label="Pick a side">${side("over")}${side("under")}</div>`;
    return `
      <article class="g-prop${pk ? " is-taken" : ""}${sel ? " is-selected" : ""}">
        <div class="g-prop__head">${headshot(p)}<div><p class="g-prop__name">${esc(p.player)}</p><p class="g-prop__sub">${p.team} · vs ${p.opp} · ${GAMES.find((gm) => gm.id === p.game).time}</p></div></div>
        <div class="g-prop__mkt"><span class="g-prop__stat">${STAT_LABEL[p.stat]}</span><span class="g-prop__line"><span>LINE</span><b>${p.line}</b></span></div>
        ${action}
        <div class="g-form"><div class="g-form__top"><span>LAST 5</span><b>${overs} of 5 over</b></div>
          <div class="g-bars" aria-hidden="true">${bars}<span class="g-line" style="bottom:${((p.line / mx) * 100).toFixed(0)}%"></span></div>
          <div class="g-vals">${p.last5.map((v) => `<span>${v}</span>`).join("")}</div></div>
        <p class="g-prop__match">${esc(TEAM_NAMES[p.team])} vs. ${esc(TEAM_NAMES[p.opp])}</p>
      </article>`;
  }

  function slipHTML() {
    if (isComplete()) return "";
    const who = memberName(memberIdForPick(currentPickNo()));
    if (state.confirming) {
      const p = prop(state.confirming.propId);
      return `<div class="g-slip g-slip--done" role="status"><span class="g-slip__check">${icon("check")}</span>
        <div class="g-slip__txt"><b>Pick confirmed</b><p>${esc(memberName(state.confirming.memberId))} takes ${esc(pickLabel(p, state.confirming.side))} at ${fmtOdds(oddsFor(p, state.confirming.side))}</p></div></div>`;
    }
    if (state.selection) {
      const p = prop(state.selection.propId);
      const s = state.selection.side;
      const odds = oddsFor(p, s);
      return `<div class="g-slip" role="region" aria-label="Pick slip">${headshot(p, true)}
        <div class="g-slip__txt"><b>${esc(p.player)} · <em>${s.toUpperCase()} ${p.line} ${STAT_LABEL[p.stat]}</em> · ${fmtOdds(odds)}</b><p>Pick ${currentPickNo()} for ${esc(who)} · ${CONFIG.stake} Credits to win ${payout(odds)}</p></div>
        <div class="g-slip__btns"><button class="btn btn--ghost" type="button" data-action="cancel">Cancel</button><button class="btn btn--accent" type="button" data-action="confirm" data-key="confirm">${icon("check")}Confirm pick</button></div></div>`;
    }
    if (state.clock.expired) return `<div class="g-slip g-slip--hint">${esc(who)}'s time ran out. The best available prediction is being auto-drafted.</div>`;
    return `<div class="g-slip g-slip--hint">Select Over or Under on a prediction to make ${esc(who)}'s pick.</div>`;
  }

  function draftHTML() {
    const open = PROPS.filter((p) => !takenBy(p.id)).length;
    let list = PROPS.filter((p) => state.filter === "all" || p.stat === state.filter);
    if (state.hideDrafted) list = list.filter((p) => !takenBy(p.id));
    const chip = (key, label) => `<button class="chip${state.filter === key ? " is-active" : ""}" type="button" aria-pressed="${state.filter === key}" data-action="filter" data-filter="${key}" data-key="filter-${key}">${label}</button>`;
    const chips = `<div class="chips" role="group" aria-label="Filter predictions">${chip("all", "All props")}${chip("pts", "Points")}${chip("reb", "Rebounds")}${chip("ast", "Assists")}
      <button class="chip${state.hideDrafted ? " is-active" : ""}" type="button" aria-pressed="${state.hideDrafted}" data-action="hide-drafted" data-key="hide">Hide drafted</button></div>`;

    const cur = currentPickNo();
    const order = state.order.map((id, i) => {
      const made = state.picks.filter((p) => p.memberId === id).length;
      const nxt = nextPickFor(id);
      const isNow = !isComplete() && memberIdForPick(cur) === id;
      let note;
      if (isNow) note = state.clock.expired ? "Time expired" : "On the clock";
      else if (nxt === null) note = `Done · ${made} of ${CONFIG.rounds}`;
      else if (nxt === cur + 1) note = `Next · pick ${nxt}`;
      else note = `Pick ${nxt}`;
      const you = id === CONFIG.youId ? ` <span class="you">· You</span>` : "";
      return `<li class="${isNow ? "is-now" : nxt === null ? "is-dim" : ""}"><span class="pos">${i + 1}</span>${avatar(id)}<span class="nm">${esc(memberName(id))}${you}<small>${note}</small></span><span class="g-faint" style="font-size:12px">${made}/${CONFIG.rounds}</span></li>`;
    }).join("");

    const hist = state.picks.length
      ? state.picks.slice().reverse().map((pk) => {
        const p = prop(pk.propId);
        const res = pk.result ? `<span class="g-res g-res--${pk.result}">${pk.result === "win" ? "Won" : "Lost"}</span>` : "";
        return `<li><span class="no">#${pk.n}</span><span>${esc(p.player)} <span class="g-muted">${cap(pk.side)} ${p.line} ${STAT_SHORT[p.stat]}</span><br><span class="who">${esc(memberName(pk.memberId))}${pk.auto ? '<span class="g-auto">AUTO</span>' : ""}</span></span><span class="odds">${fmtOdds(oddsFor(p, pk.side))}${res}</span></li>`;
      }).join("")
      : `<li class="g-faint">No picks yet.</li>`;

    return `
      ${draftClockHTML()}
      ${boardHTML()}
      <div class="g-draft">
        <div>
          <div class="g-sectionhead"><div><h2 class="block__title">Available predictions</h2><p class="g-muted g-small">${open} of ${PROPS.length} open · Each pick risks ${CONFIG.stake} Credits</p></div>${chips}</div>
          ${slipHTML()}
          ${list.length ? `<div class="g-props">${list.map(propCardHTML).join("")}</div>` : `<div class="g-empty">No predictions match this filter.</div>`}
        </div>
        <aside class="g-col g-col--tight">
          <section class="g-panel"><div class="g-panel__head g-panel__head--stack"><h2 class="g-panel__title">Draft order</h2><span class="g-snake">${icon("snake")}Snake · reverses each round</span></div><ol class="g-order">${order}</ol></section>
          <section class="g-panel"><div class="g-panel__head"><h2 class="g-panel__title">Pick history</h2><span class="g-faint" style="font-size:12px">${state.picks.length} pick${state.picks.length === 1 ? "" : "s"}</span></div><ol class="g-hist">${hist}</ol></section>
        </aside>
      </div>`;
  }

  /* ---------- Leaderboard ---------- */
  function leaderboardHTML() {
    const list = ranked();
    const pod = (place) => {
      const m = list[place - 1];
      return `<div class="g-pod g-pod--${place}">${medal(place, true)}${avatar(m.id, "g-av--xl")}
        <p class="g-pod__name">${esc(m.name)}</p><p class="g-pod__net">${fmtNet(m.net)} <small>CR</small></p>
        <p class="g-pod__rec">${m.wins}–${m.losses} · ${winPct(m).toFixed(1)}%</p></div>`;
    };
    const moveTag = (id) => {
      const mv = state.moves[id];
      if (!mv) return "";
      return ` <span class="g-move g-move--${mv > 0 ? "up" : "down"}">${mv > 0 ? "▲" : "▼"} ${Math.abs(mv)}</span>`;
    };
    const rows = list.map((m, i) => `
      <tr class="${i === 0 ? "is-first" : ""}">
        <td class="rk">${i < 3 ? medal(i + 1) : `<span>${i + 1}</span>`}</td>
        <td><span class="g-who">${avatar(m.id)}${esc(m.name)}${m.id === CONFIG.youId ? "<small>You</small>" : ""}${moveTag(m.id)}</span></td>
        <td class="r net">${fmtNet(m.net)}</td><td class="r">${m.wins}</td><td class="r">${m.losses}</td>
        <td class="r"><span class="g-winbar"><i style="--w:${winPct(m).toFixed(0)}%"></i>${winPct(m).toFixed(1)}%</span></td>
      </tr>`).join("");
    const unsettled = state.picks.filter((p) => !p.result).length;

    return `
      <div class="g-sectionhead" style="margin-bottom:var(--s-5)">
        <div><h2 class="block__title">Season standings</h2><p class="g-muted g-small">Nov–Dec 2026 · Ranked by net Credits · ${CONFIG.stake} Credits risked per pick</p></div>
        <button class="btn btn--ghost" type="button" data-action="simulate" data-key="simulate" ${unsettled ? "" : "disabled"}>${icon("bolt")}Simulate tonight's results${unsettled ? ` (${unsettled})` : ""}</button>
      </div>
      <div class="g-podium">${pod(2)}${pod(1)}${pod(3)}</div>
      <div class="g-lbwrap"><table class="g-lb"><caption class="visually-hidden">Group leaderboard</caption>
        <thead><tr><th scope="col">Rank</th><th scope="col">Member</th><th scope="col" class="r">Net Credits</th><th scope="col" class="r">W</th><th scope="col" class="r">L</th><th scope="col" class="r">Win %</th></tr></thead>
        <tbody>${rows}</tbody></table></div>
      <p class="g-note">Demo: “Simulate” settles drafted picks with random results weighted by each player's last 5 games. Wins pay at the listed odds.</p>`;
  }

  /* ---------- Members ---------- */
  function membersHTML() {
    const g = group();
    const rows = state.members.map((m) => `
      <li>${avatar(m.id, "g-av--lg")}
        <span class="nm">${esc(m.name)}${m.id === CONFIG.youId ? "<small>You</small>" : ""}<span>${m.wins}–${m.losses} this season</span></span>
        <span class="g-role${m.role === "Owner" ? " g-role--owner" : ""}">${m.role}</span>
        <span class="g-muted g-small g-joined">${esc(m.joined)}</span>
        <span class="bal">${(CONFIG.startingBalance + m.net).toLocaleString()} <small>CR</small></span>
      </li>`).join("");
    return `
      <div class="g-mem">
        <section>
          <header class="block__head"><h2 class="block__title">Members</h2><span class="g-muted g-small">${state.members.length} of 5 spots filled</span></header>
          <ul class="g-mlist"><li class="g-mlist__hd"><span></span><span>Member</span><span>Role</span><span>Joined</span><span style="text-align:right">Balance</span></li>${rows}</ul>
        </section>
        <aside class="g-col g-col--tight">
          <section class="g-panel"><div class="g-panel__head"><h2 class="g-panel__title">Invite friends</h2></div>
            <p class="g-muted g-small" style="margin-bottom:var(--s-3)">Share this code. Groups hold up to five members.</p>
            <div class="g-code"><b>${esc(g.inviteCode)}</b><button class="btn btn--ghost" type="button" data-action="copy-code" data-key="copy">${icon("copy")}Copy</button></div>
            <div class="g-act" style="margin-top:var(--s-4)"><button class="btn btn--primary" type="button" data-action="invite">${icon("userplus")}Invite members</button></div>
          </section>
          <section class="g-panel"><div class="g-panel__head"><h2 class="g-panel__title">Group settings</h2></div>
            <div class="g-act">
              <button class="btn btn--ghost" type="button" data-action="soon" data-msg="Draft settings are coming soon.">${icon("settings")}Draft settings<span class="g-faint">${CONFIG.pickSeconds}s · ${CONFIG.rounds} rounds</span></button>
              <button class="btn btn--ghost" type="button" data-action="soon" data-msg="Credit rules are coming soon.">${icon("coin")}Credit rules<span class="g-faint">${CONFIG.stake} / pick</span></button>
              <button class="btn btn--danger" type="button" data-action="leave">${icon("door")}Leave group</button>
            </div>
          </section>
        </aside>
      </div>`;
  }

  /* ---------- Render ---------- */
  function render() {
    const root = app();
    if (!mounted || !root || !state) return;
    const focusKey = document.activeElement && root.contains(document.activeElement) ? document.activeElement.dataset.key : null;

    const panels = { overview: overviewHTML, draft: draftHTML, leaderboard: leaderboardHTML, members: membersHTML };
    root.innerHTML = `${headerHTML()}<div id="g-panel" role="tabpanel" aria-labelledby="g-tab-${state.tab}">${panels[state.tab]()}</div>`;
    freshPick = 0;

    if (focusKey) {
      const el = root.querySelector(`[data-key="${focusKey}"]`);
      if (el && !el.disabled) el.focus({ preventScroll: true });
    }
  }

  // Lightweight per-tick update: only the countdown text, ring and state class.
  function updateClocks() {
    const root = app();
    if (!mounted || !root) return;
    const sec = secondsLeft();
    const c = 2 * Math.PI * 44;
    root.querySelectorAll("[data-clock]").forEach((el) => {
      el.querySelector(".g-timer__text b").textContent = fmtClock(sec);
      el.querySelector(".prog").setAttribute("stroke-dashoffset", (c * (1 - sec / CONFIG.pickSeconds)).toFixed(1));
    });
    const cls = clockStateClass();
    root.querySelectorAll("[data-clock-root]").forEach((el) => {
      el.classList.remove("is-low", "is-expired", "is-paused");
      if (cls && cls !== "is-done") el.classList.add(cls);
    });
  }

  /* ---------- Toast + screen-reader announcements ---------- */
  let toastEl = null;
  let toastTimer = null;
  function toast(msg) {
    if (!toastEl) {
      toastEl = document.createElement("div");
      toastEl.className = "g-toast";
      toastEl.setAttribute("role", "status");
      document.body.appendChild(toastEl);
    }
    toastEl.innerHTML = `${icon("check")}<span>${esc(msg)}</span>`;
    toastEl.classList.add("is-on");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toastEl.classList.remove("is-on"), 2800);
  }

  let liveEl = null;
  function announce(msg) {
    if (!liveEl) {
      liveEl = document.createElement("div");
      liveEl.className = "visually-hidden";
      liveEl.setAttribute("aria-live", "assertive");
      document.body.appendChild(liveEl);
    }
    liveEl.textContent = msg;
  }

  function copyInviteCode() {
    const code = group().inviteCode;
    const done = () => toast(`Invite code ${code} copied`);
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(code).then(done, () => toast(`Invite code: ${code}`));
    } else {
      toast(`Invite code: ${code}`);
    }
  }

  /* =======================================================
     6. EVENTS
     ======================================================= */
  function setTab(tab) {
    if (!TABS.includes(tab)) return;
    state.tab = tab;
    state.menuOpen = false;
    // replaceState: update the address without triggering app.js's hashchange scroll reset
    history.replaceState(null, "", `#groups/${state.groupId}/${tab}`);
    render();
    const tabs = app().querySelector(".g-tabs");
    if (tabs) {
      const top = tabs.getBoundingClientRect().top + window.scrollY - 80;
      if (window.scrollY > top) window.scrollTo({ top });
    }
  }

  document.addEventListener("click", (e) => {
    const root = app();
    if (!mounted || !root) return;

    const found = e.target.closest("[data-action]");
    const el = found && root.contains(found) ? found : null;
    const a = el ? el.dataset.action : null;

    // Close the group menu on any click outside it (without swallowing the click)
    if (state.menuOpen && !e.target.closest(".g-menu") && a !== "menu") {
      state.menuOpen = false;
      if (!a) { render(); return; }
    }
    if (!el) return;

    if (a === "tab") setTab(el.dataset.tab);
    else if (a === "menu") { state.menuOpen = !state.menuOpen; render(); }
    else if (a === "side") selectSide(el.dataset.prop, el.dataset.side);
    else if (a === "cancel") { state.selection = null; render(); }
    else if (a === "confirm") confirmSelection();
    else if (a === "pause") togglePause();
    else if (a === "restart") restartDraft();
    else if (a === "filter") { state.filter = el.dataset.filter; render(); }
    else if (a === "hide-drafted") { state.hideDrafted = !state.hideDrafted; render(); }
    else if (a === "simulate") simulateResults();
    else if (a === "copy-code") { state.menuOpen = false; render(); copyInviteCode(); }
    else if (a === "invite") { state.menuOpen = false; render(); toast(`Invites are coming soon. Share code ${group().inviteCode} for now.`); }
    else if (a === "leave") { state.menuOpen = false; render(); toast("Leaving a group is disabled in this prototype."); }
    else if (a === "soon") { state.menuOpen = false; render(); toast(el.dataset.msg); }
  });

  document.addEventListener("keydown", (e) => {
    if (!mounted || !state) return;
    if (e.key === "Escape" && state.menuOpen) { state.menuOpen = false; render(); }
    // Arrow keys move between tabs when a tab has focus
    if ((e.key === "ArrowRight" || e.key === "ArrowLeft") && e.target.classList && e.target.classList.contains("g-tab")) {
      const i = TABS.indexOf(state.tab) + (e.key === "ArrowRight" ? 1 : -1);
      setTab(TABS[(i + TABS.length) % TABS.length]);
      app().querySelector(`#g-tab-${state.tab}`).focus();
    }
  });

  // Draft clock: one interval for the whole prototype
  setInterval(() => {
    if (!state) return;
    if (!isComplete() && !state.clock.expired && !state.confirming && state.clock.pausedLeft === null && secondsLeft() <= 0) {
      onExpire();
      return;
    }
    updateClocks();
  }, 250);

  /* =======================================================
     7. ROUTING (#groups/<id>[/<tab>])
     ======================================================= */
  function parseHash() {
    const parts = (location.hash || "").slice(1).split("/");
    if (parts[0] !== "groups" || !parts[1]) return null;
    return { groupId: parts[1], tab: TABS.includes(parts[2]) ? parts[2] : "overview" };
  }

  function onRoute() {
    const route = parseHash();
    const root = app();
    if (!route || !root) { mounted = false; return; }

    if (!GROUPS[route.groupId]) {
      mounted = false;
      root.innerHTML = `<div class="g-missing"><a class="g-back" href="#groups">${icon("chevron")}Your Groups</a><h1 class="page-title">Group not found</h1><p class="page-lede">This group doesn't exist or you're not a member.</p></div>`;
      return;
    }

    if (!state || state.groupId !== route.groupId) createState(route.groupId);
    state.tab = route.tab;
    state.menuOpen = false;
    mounted = true;
    document.title = `${group().name} — Bluff`;
    render();
  }

  window.addEventListener("hashchange", onRoute);
  onRoute();
})();
