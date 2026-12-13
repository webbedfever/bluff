
/* =========================================================
   Bluff — static prototype interactions
   ========================================================= */
/* Tipoff has passed but the server hasn't seen the game start yet: say "Starting soon…" instead of
   repeating a time that's already gone. The server's game status decides (still "scheduled", not
   postponed); the clock is the server's (BluffAuth.now), so it's the same in every time zone. */
window.BluffTime = {
  now() { return window.BluffAuth && window.BluffAuth.now ? window.BluffAuth.now() : Date.now(); },
  startingSoon(start, state, postponed) {
    const t = typeof start === "number" ? start : Date.parse(start);
    const waiting = !state || ["scheduled", "pre", "upcoming"].includes(String(state).toLowerCase());
    return waiting && !postponed && Number.isFinite(t) && this.now() >= t;
  },
  LABEL: "Starting soon…",
};

(function () {
  "use strict";

  /* ---------- Backend API location ---------- */
  const LOCAL_API_BASE = "http://127.0.0.1:8000";
  const PRODUCTION_API_BASE = "https://bluff-api.onrender.com";
  
  let playersCache = [];

  const API_BASE = ["localhost", "127.0.0.1", ""].includes(location.hostname)
    ? LOCAL_API_BASE
    : PRODUCTION_API_BASE;

  /* ---------- Hash routing between views ---------- */
  const ROUTES = ["home", "scores", "stats", "groups", "predictions", "login", "register", "account",
    "notifications", "settings", "friends", "following", "stories", "studio", "install", "announcements", "unsubscribe", "analytics"];

  // "#groups/<id>" opens a group; "#scores/<id>" opens one game on the Scores tab.
  const DETAIL_VIEWS = { groups: "group", scores: "scores", teams: "team", players: "player", compare: "compare",
    predictions: "predictions", users: "user", stories: "stories", studio: "studio", announcements: "announcements", analytics: "analytics" };
  // Team and player pages live under the Stats tab; people's profiles under Friends.
  const NAV_FOR = { teams: "stats", players: "stats", compare: "stats", users: "friends", stories: "home" };

  // Pages added later by a feature an account has (js/features.js) register here.
  const EXTRA_TITLES = {};
  const extraRoutes = new Set();
  const main = document.getElementById("main");

  function showRoute() {
    const hash = (location.hash || "#home").slice(1).split("?")[0];   // "#studio?x=connected" -> "studio"
    const [section, detail] = hash.split("/");

    const isDetail =
      Boolean(detail) &&
      Object.prototype.hasOwnProperty.call(DETAIL_VIEWS, section);

    const route = isDetail
      ? DETAIL_VIEWS[section]
      : ROUTES.includes(hash) || extraRoutes.has(hash)
        ? hash
        : "notfound";

    const navRoute = isDetail ? (NAV_FOR[section] || section) : route;

    const views = document.querySelectorAll("[data-view]");
    const navLinks = document.querySelectorAll("[data-route]");
    views.forEach((view) => {
      view.hidden = view.dataset.view !== route;
    });

    navLinks.forEach((link) => {
      const active = link.dataset.route === navRoute;

      link.classList.toggle("is-active", active);

      if (active) {
        link.setAttribute("aria-current", "page");
      } else {
        link.removeAttribute("aria-current");
      }
    });

    const title = route === "home"
      ? "Bluff — NBA hub"
      : `${capitalize(EXTRA_TITLES[route] || (route === "notifications" ? "Inbox" : route))} — Bluff`;

    document.title = title;
    trackPage(section, detail, isDetail);
    revealActiveTab();
  }

  /* ---------- Phone tab bar: sideways scrolling ----------
     The active tab is scrolled into view, and a faded edge shows when more tabs sit off to a side. */
  const tabbar = document.querySelector(".tabbar");
  function tabEdges() {
    if (!tabbar) return;
    const max = tabbar.scrollWidth - tabbar.clientWidth;
    tabbar.classList.toggle("has-more-left", tabbar.scrollLeft > 2);
    tabbar.classList.toggle("has-more-right", tabbar.scrollLeft < max - 2);
  }
  function revealActiveTab() {
    if (!tabbar || getComputedStyle(tabbar).display === "none") return;   // desktop: no tab bar
    const tab = tabbar.querySelector(".tabbar__item.is-active");
    if (tab) {
      const left = tab.offsetLeft, right = left + tab.offsetWidth;
      if (left < tabbar.scrollLeft) tabbar.scrollLeft = left - 4;
      else if (right > tabbar.scrollLeft + tabbar.clientWidth) tabbar.scrollLeft = right - tabbar.clientWidth + 4;
    }
    tabEdges();
  }
  if (tabbar) {
    tabbar.addEventListener("scroll", tabEdges, { passive: true });
    window.addEventListener("resize", tabEdges);
    new MutationObserver(tabEdges).observe(tabbar, { childList: true });
  }

  /* ---------- Google Analytics: one page_view per route (see index.html) ----------
     The URL sent is rebuilt from known route names only, so tokens in email links (#verify:<token>,
     ?query strings) never reach Analytics, and private ids (groups, people, Studio) are collapsed. */
  const PUBLIC_DETAIL = ["scores", "teams", "players", "compare", "stories"];
  let lastTracked = null;
  function trackPage(section, detail, isDetail) {
    if (typeof window.gtag !== "function") return;
    const name = (section || "home").split(":")[0].replace(/[^a-z0-9-]/gi, "") || "home";
    const known = ROUTES.includes(name) || Object.prototype.hasOwnProperty.call(DETAIL_VIEWS, name);
    let path = "/" + (known ? name : "other");
    if (isDetail) path += PUBLIC_DETAIL.includes(name) ? "/" + encodeURIComponent(detail) : "/detail";
    if (path === lastTracked) return;          // same screen again: no duplicate page_view
    lastTracked = path;
    const pageLocation = location.origin + path;
    window.gtag("set", { page_location: pageLocation, page_title: document.title });
    window.gtag("event", "page_view", { page_location: pageLocation, page_title: document.title });
  }

  function capitalize(value) {
    return value.charAt(0).toUpperCase() + value.slice(1);
  }

  window.BluffRoutes = {
    add(name, title) { extraRoutes.add(name); EXTRA_TITLES[name] = title; showRoute(); },
    remove(name) { extraRoutes.delete(name); delete EXTRA_TITLES[name]; showRoute(); },
  };

  window.addEventListener("hashchange", () => {
    showRoute();
    window.scrollTo({ top: 0 });
    main.focus({ preventScroll: true });
  });

  showRoute();

  /* ---------- Profile dropdown ---------- */
  const profileBtn = document.getElementById("profileButton");
  const profileMenu = document.getElementById("profileMenu");

  const menuItems = () => Array.from(
    profileMenu.querySelectorAll('[role="menuitem"]')
  );

  function openMenu(focusFirst) {
    profileMenu.hidden = false;
    profileBtn.setAttribute("aria-expanded", "true");

    if (focusFirst) {
      menuItems()[0].focus();
    }
  }

  function closeMenu(returnFocus) {
    profileMenu.hidden = true;
    profileBtn.setAttribute("aria-expanded", "false");

    if (returnFocus) {
      profileBtn.focus();
    }
  }

  profileBtn.addEventListener("click", (event) => {
    event.stopPropagation();

    profileMenu.hidden
      ? openMenu(event.detail === 0)
      : closeMenu(false);
  });

  document.addEventListener("click", (event) => {
    if (
      !profileMenu.hidden &&
      !profileMenu.contains(event.target)
    ) {
      closeMenu(false);
    }
  });

  profileMenu.addEventListener("click", (event) => {
    if (event.target.closest('[role="menuitem"]')) {
      closeMenu(false);
    }
  });

  profileMenu.addEventListener("keydown", (event) => {
    const items = menuItems();
    const index = items.indexOf(document.activeElement);

    if (event.key === "ArrowDown") {
      event.preventDefault();
      items[(index + 1) % items.length].focus();
    }

    if (event.key === "ArrowUp") {
      event.preventDefault();
      items[(index - 1 + items.length) % items.length].focus();
    }

    if (event.key === "Home") {
      event.preventDefault();
      items[0].focus();
    }

    if (event.key === "End") {
      event.preventDefault();
      items[items.length - 1].focus();
    }

    if (event.key === "Tab") {
      closeMenu(false);
    }
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !profileMenu.hidden) {
      closeMenu(true);
    }

    if (
      event.key === "/" &&
      !/input|textarea/i.test(document.activeElement.tagName)
    ) {
      event.preventDefault();
      document.querySelector(".search input").focus();
    }
  });

  /* ---------- Date selection ---------- */
  const dateEl = document.getElementById("todayDate");

  const fmt = new Intl.DateTimeFormat(undefined, {
    weekday: "long",
    month: "long",
    day: "numeric"
  });

  const userTimeZone = Intl.DateTimeFormat()
    .resolvedOptions()
    .timeZone;

  let selectedDateOffset = 0;

  function setDate(offset) {
    selectedDateOffset = offset;

    const date = new Date();
    date.setDate(date.getDate() + offset);

    dateEl.textContent = fmt.format(date);

    renderGames(offset);
  }

  /* ---------- Segmented controls ---------- */
  document.querySelectorAll(".segmented").forEach((group) => {
    group.addEventListener("click", (event) => {
      const button = event.target.closest(".segmented__btn");

      if (!button) return;

      group.querySelectorAll(".segmented__btn").forEach((item) => {
        item.setAttribute(
          "aria-selected",
          String(item === button)
        );
      });

      if (button.dataset.day !== undefined) {
        setDate(Number(button.dataset.day));
      }

      if (button.dataset.conference) {
        renderStandings(button.dataset.conference);
      }
    });
  });

  /* ---------- Filter chips ---------- */
  // Today in the NBA: All games / Live / Upcoming / Final.
  let gameFilter = "all";

  document.querySelectorAll(".chips").forEach((group) => {
    group.addEventListener("click", (event) => {
      const chip = event.target.closest(".chip");

      if (!chip) return;

      group.querySelectorAll(".chip").forEach((item) => {
        const active = item === chip;

        item.classList.toggle("is-active", active);
        item.setAttribute("aria-pressed", String(active));
      });

      if (chip.dataset.filter) {
        gameFilter = chip.dataset.filter;
        renderGames(selectedDateOffset);
      }
    });
  });

  // Uses each game's status from the backend (ESPN): scheduled → in_progress → final.
  function matchesGameFilter(game) {
    if (gameFilter === "live") return game.status_state === "in_progress";
    if (gameFilter === "upcoming") return game.status_state === "scheduled" && !game.postponed;
    if (gameFilter === "final") return game.status_state === "final";
    return true;
  }

  const EMPTY_MESSAGES = {
    all: ["No games scheduled", "Live scores, tip-off times, and final results will appear here once games are scheduled."],
    live: ["No live games right now", "Games show up here as soon as they tip off."],
    upcoming: ["No upcoming games", "Every game on this day has already tipped off."],
    final: ["No final scores yet", "Finished games and results show up here."]
  };

  /* ---------- Team logos ---------- */
  const TEAM_LOGOS = {
    ATL: "atlanta-hawks.svg",
    BOS: "boston-celtics.svg",
    BKN: "brooklyn-nets.svg",
    CHA: "charlotte-hornets.svg",
    CHI: "chicago-bulls.svg",
    CLE: "cleveland-cavaliers.svg",
    DAL: "dallas-mavericks.svg",
    DEN: "denver-nuggets.svg",
    DET: "detroit-pistons.svg",
    GSW: "golden-state-warriors.svg",
    HOU: "houston-rockets.svg",
    IND: "indiana-pacers.svg",
    LAC: "los-angeles-clippers.svg",
    LAL: "los-angeles-lakers.svg",
    MEM: "memphis-grizzlies.svg",
    MIA: "miami-heat.svg",
    MIL: "milwaukee-bucks.svg",
    MIN: "minnesota-timberwolves.svg",
    NOP: "new-orleans-pelicans.svg",
    NYK: "new-york-knicks.svg",
    OKC: "oklahoma-city-thunder.svg",
    ORL: "orlando-magic.svg",
    PHI: "philadelphia-76ers.svg",
    PHX: "phoenix-suns.svg",
    POR: "portland-trail-blazers.svg",
    SAC: "sacramento-kings.svg",
    SAS: "san-antonio-spurs.svg",
    TOR: "toronto-raptors.svg",
    UTA: "utah-jazz.svg",
    WAS: "washington-wizards.svg"
  };

  // Shared with group.js so the logo list lives in one place.
  window.BluffTeamLogos = TEAM_LOGOS;

  /* ---------- Standings ---------- */
  let standingsData = [];
  let showAllStandings = false;

  async function loadStandings() {
    try {
      const response = await fetch(`${API_BASE}/api/standings`);

      if (!response.ok) {
        throw new Error("Failed to fetch standings");
      }

      standingsData = await response.json();

      const selectedButton = document.querySelector(
        '[data-conference][aria-selected="true"]'
      );

      renderStandings(
        selectedButton?.dataset.conference || "East"
      );
    } catch (error) {
      console.error("Unable to load standings:", error);
    }
  }

  function renderStandings(conference) {
    const body = document.getElementById("standingsBody");

    const apiConference = conference === "East"
      ? "Eastern"
      : "Western";

    const teams = standingsData
      .filter((team) => team.conference === apiConference)
      .sort((a, b) => a.conference_rank - b.conference_rank);

    const visibleTeams = showAllStandings
      ? teams
      : teams.slice(0, 6);

    const conferenceLeader = [...teams].sort((a, b) => {
      const aWinPct = a.wins / (a.wins + a.losses);
      const bWinPct = b.wins / (b.wins + b.losses);

      return bWinPct - aWinPct;
    })[0];

    body.innerHTML = "";

    const standingsToggle = document.getElementById("standingsToggle");

    standingsToggle.textContent = showAllStandings
      ? "Show less"
      : "Show full standings";

    visibleTeams.forEach((team) => {
      const row = document.createElement("tr");

      const abbreviation = team.team.abbreviation;
      const logo = TEAM_LOGOS[abbreviation];

      const gamesBehind = conferenceLeader
        ? (
            (conferenceLeader.wins - team.wins) +
            (team.losses - conferenceLeader.losses)
          ) / 2
        : 0;

      row.innerHTML = `
        <td class="num">${team.conference_rank}</td>
        <td>
          <span class="team-cell">
            <img
              class="slot__logo slot__logo--sm"
              src="assets/logos/${logo}"
              alt="${team.team.name} logo"
            />
            <span>${team.team.name}</span>
          </span>
        </td>
        <td class="num">${team.wins}</td>
        <td class="num">${team.losses}</td>
        <td class="num pct">${(team.win_pct * 100).toFixed(1)}%</td>
        <td class="num">${gamesBehind === 0 ? "-" : gamesBehind}</td>
      `;

      if (team.conference_rank === 7) {
        row.classList.add("is-cut");
      }

      body.appendChild(row);
    });
  }

  const standingsToggle = document.getElementById("standingsToggle");

  standingsToggle.addEventListener("click", (event) => {
    event.preventDefault();

    showAllStandings = !showAllStandings;

    const selectedButton = document.querySelector(
      '[data-conference][aria-selected="true"]'
    );

    renderStandings(
      selectedButton?.dataset.conference || "East"
    );
  });

  /* ---------- Games ---------- */
  let gamesData = [];

  async function loadGames() {
    try {
      const response = await fetch(`${API_BASE}/api/games`);

      if (!response.ok) {
        throw new Error("Failed to fetch games");
      }

      gamesData = await response.json();
      window.BluffGames = { list: gamesData, updatedAt: Date.now() };
      window.dispatchEvent(new CustomEvent("bluff:games", { detail: { games: gamesData } }));

      renderGames(selectedDateOffset);
    } catch (error) {
      console.error("Unable to load games:", error);
    }
  }

  /* ---------- Player Stats ---------- */
  async function loadPlayers() {
  try {
    const response = await fetch(`${API_BASE}/api/players`);

    if (!response.ok) {
      throw new Error(`Players request failed: ${response.status}`);
    }

    const players = await response.json();

    if (!Array.isArray(players)) {
      throw new Error("Unexpected players response format.");
    }

    playersCache = players;

    console.log(`Loaded ${playersCache.length} players.`);
  } catch (error) {
    console.error("Failed to load players:", error);
  }
}

function setupPlayerSearch() {
  const searchInput = document.getElementById("statsPlayerSearch");
  const resultsContainer = document.getElementById("statsPlayerResults");

  if (!searchInput || !resultsContainer) return;

  searchInput.addEventListener("input", () => {
    const query = searchInput.value.trim().toLowerCase();

    resultsContainer.innerHTML = "";

    if (!query) return;

    const matches = playersCache
      .filter(player => player.name.toLowerCase().includes(query))
      .slice(0, 10);

    if (matches.length === 0) {
      resultsContainer.innerHTML = "<p>No players found.</p>";
      return;
    }

    matches.forEach(player => {
      const result = document.createElement("button");

      result.type = "button";
      result.className = "stats-player-result";
      result.innerHTML = `
        <span class="stats-player-result__name">${player.name}</span>
        <span class="stats-player-result__team">${player.team}</span>
      `;

      result.addEventListener("click", () => {
        searchInput.value = player.name;
        resultsContainer.innerHTML = "";

        loadPlayerStats(player);
      });

      resultsContainer.appendChild(result);
    });
  });
}

async function loadPlayerStats(player) {
  const profileContainer = document.getElementById("statsPlayerProfile");

  if (!profileContainer) return;

  profileContainer.hidden = false;
  profileContainer.innerHTML = "<p>Loading player stats...</p>";

  try {
    const response = await fetch(
      `${API_BASE}/api/players/${encodeURIComponent(player.player_id)}/stats`
    );

    if (!response.ok) {
      throw new Error(`Player stats request failed: ${response.status}`);
    }

    const stats = await response.json();

    profileContainer.innerHTML = `
      <h2>${player.name}</h2>
      <p>${player.team}</p>

      <div class="stats-player-averages">
        <div>
          <span>PPG</span>
          <strong>${stats.averages.points ?? "N/A"}</strong>
        </div>

        <div>
          <span>RPG</span>
          <strong>${stats.averages.rebounds ?? "N/A"}</strong>
        </div>

        <div>
          <span>APG</span>
          <strong>${stats.averages.assists ?? "N/A"}</strong>
        </div>
      </div>

      <p>Based on ${stats.games_played} completed games.</p>
    `;
  } catch (error) {
    console.error("Failed to load player stats:", error);
    profileContainer.innerHTML = "<p>Unable to load player stats.</p>";
  }
}

  /* ---------- Score change indicator ---------- */
  function updateTeamScore(
    node,
    field,
    newScore,
    isNewCard,
    allowIndicator = true
  ) {
    const scoreElement = node.querySelector(
      `[data-field="${field}"]`
    );

    const previousScore = Number(scoreElement.textContent);
    const currentScore = Number(newScore);

    if (
      allowIndicator &&
      !isNewCard &&
      currentScore > previousScore
    ) {
      const pointsAdded = currentScore - previousScore;

      const existingIndicator =
        scoreElement.parentElement.querySelector(".score-change");

      if (existingIndicator) {
        existingIndicator.remove();
      }

      const indicator = document.createElement("span");

      indicator.className = "score-change";
      indicator.textContent = `+${pointsAdded}`;

      scoreElement.parentElement.appendChild(indicator);

      setTimeout(() => {
        indicator.remove();
      }, 1800);
    }

    scoreElement.textContent = currentScore;
  }

  /* ---------- Winner trophy ---------- */
  function updateWinnerTrophy(node, winnerField) {
    const homeTeam = node.querySelector(
      '[data-field="home-team"]'
    );

    const visitorTeam = node.querySelector(
      '[data-field="visitor-team"]'
    );

    // Remove any previous trophy before updating the result.
    node.querySelectorAll(".winner-trophy").forEach((trophy) => {
      trophy.remove();
    });

    if (!winnerField) return;

    const winner = winnerField === "home"
      ? homeTeam
      : visitorTeam;

    const trophy = document.createElement("span");

    trophy.className = "winner-trophy";
    trophy.setAttribute("aria-label", "Winner");
    trophy.title = "Game winner";

    // Filled cup with outlined handles, stem, and base.
    trophy.innerHTML = `
      <svg
        viewBox="0 0 24 24"
        xmlns="http://www.w3.org/2000/svg"
        aria-hidden="true"
      >
        <path
          d="M7 3.5h10v5a5 5 0 0 1-10 0z"
          fill="currentColor"
          stroke="currentColor"
          stroke-width="1.4"
          stroke-linejoin="round"
        />
        <path
          d="M7 5.5H4.5c0 3.2 1.3 4.8 3.6 5.2M17 5.5h2.5c0 3.2-1.3 4.8-3.6 5.2"
          fill="none"
          stroke="currentColor"
          stroke-width="1.7"
          stroke-linecap="round"
        />
        <path
          d="M12 13.5v4M8.5 20.5h7M10 17.5h4l.5 3h-5z"
          fill="none"
          stroke="currentColor"
          stroke-width="1.7"
          stroke-linecap="round"
          stroke-linejoin="round"
        />
      </svg>
    `;

    winner.appendChild(trophy);
  }

  /* ---------- Render Games ---------- */
  function renderGames(offset) {
    const rail = document.getElementById("boardRail");
    const emptyState = document.getElementById("boardEmpty");
    const template = document.getElementById("slotTemplate");

    const selectedDate = new Date();
    selectedDate.setDate(selectedDate.getDate() + offset);

    const dateString = [
      selectedDate.getFullYear(),
      String(selectedDate.getMonth() + 1).padStart(2, "0"),
      String(selectedDate.getDate()).padStart(2, "0")
    ].join("-");

    const dayGames = gamesData.filter((game) => {
      return game.date === dateString;
    });

    const filteredGames = dayGames.filter(matchesGameFilter);

    if (rail.dataset.date !== dateString) {
      rail.innerHTML = "";
      rail.dataset.date = dateString;
    }

    // Remove cards that no longer match the selected filter (or day).
    const visibleIds = new Set(filteredGames.map((game) => String(game.id)));
    rail.querySelectorAll("[data-game-id]").forEach((card) => {
      if (!visibleIds.has(card.dataset.gameId)) card.remove();
    });

    emptyState.hidden = filteredGames.length > 0;

    // With no cards the row collapses; this lets the message sit in normal flow
    // instead of floating over the filter chips.
    const board = rail.closest(".board");
    if (board) board.classList.toggle("is-empty", filteredGames.length === 0);

    if (!emptyState.hidden) {
      // An empty filter on a day that has games gets a filter-specific message.
      const [title, copy] = EMPTY_MESSAGES[dayGames.length ? gameFilter : "all"] || EMPTY_MESSAGES.all;
      const titleEl = emptyState.querySelector(".board__empty-title");
      const copyEl = emptyState.querySelector(".board__empty-copy");
      if (titleEl) titleEl.textContent = title;
      if (copyEl) copyEl.textContent = copy;
    }

    filteredGames.forEach((game) => {
      let node = rail.querySelector(
        `[data-game-id="${game.id}"]`
      );

      const isNewCard = !node;

      if (isNewCard) {
        node = template.content.firstElementChild.cloneNode(true);
        node.dataset.gameId = game.id;
      }

      /* ---------- Team elements ---------- */
      const homeLogo = node.querySelector(
        '[data-field="home-logo"]'
      );

      const visitorLogo = node.querySelector(
        '[data-field="visitor-logo"]'
      );

      const homeTeam = node.querySelector(
        '[data-field="home-team"]'
      );

      const visitorTeam = node.querySelector(
        '[data-field="visitor-team"]'
      );

      homeLogo.src =
        `assets/logos/${TEAM_LOGOS[game.home_abbreviation]}`;

      visitorLogo.src =
        `assets/logos/${TEAM_LOGOS[game.visitor_abbreviation]}`;

      homeLogo.alt = `${game.home_team} logo`;
      visitorLogo.alt = `${game.visitor_team} logo`;

      homeTeam.textContent = game.home_team;
      visitorTeam.textContent = game.visitor_team;

      /* ---------- Team order ---------- */
      // Keep the visitor (away) team above the home team.
      // Moving the complete rows keeps each logo and score together.
      const homeRow = homeTeam.closest(".slot__team");
      const visitorRow = visitorTeam.closest(".slot__team");

      if (homeRow && visitorRow) {
        node.insertBefore(visitorRow, homeRow);
      }

      /* ---------- Scores ---------- */
      updateTeamScore(
        node,
        "home-score",
        game.home_team_score,
        isNewCard,
        game.status_state !== "final"
      );

      updateTeamScore(
        node,
        "visitor-score",
        game.visitor_team_score,
        isNewCard,
        game.status_state !== "final"
      );

      /* ---------- Winner trophy ---------- */
      let winnerField = null;

      const homeScore = Number(game.home_team_score);
      const visitorScore = Number(game.visitor_team_score);

      if (
        game.status_state === "final" &&
        homeScore !== visitorScore
      ) {
        winnerField = homeScore > visitorScore
          ? "home"
          : "visitor";
      }

      updateWinnerTrophy(node, winnerField);

      /* ---------- Game status ---------- */
      const status = node.querySelector(
        '[data-field="status"]'
      );

      const time = node.querySelector(
        '[data-field="time"]'
      );

      if (game.status_state === "final") {
        status.textContent = "Final";
        time.textContent = "";

      } else if (game.status_state === "scheduled" && window.BluffTime.startingSoon(game.scheduled_start, game.status_state, game.postponed)) {
        status.textContent = window.BluffTime.LABEL;
        time.textContent = "";

      } else if (game.status_state === "scheduled") {
        status.textContent = "Upcoming";

        const gameTime = new Date(game.scheduled_start);

        time.textContent = isNaN(gameTime.getTime())
          ? ""
          : gameTime.toLocaleTimeString([], {
              hour: "numeric",
              minute: "2-digit",
              timeZone: userTimeZone
            });

      } else {
        // Game is currently in progress.
        const period = Number(game.period);

        status.innerHTML = `
          <span class="live-indicator">
            <span class="live-indicator__dot"></span>
            LIVE
          </span>
        `;

        // Display the active timeout next to LIVE.
        if (game.is_timeout && game.timeout_team) {
          const timeoutIndicator = document.createElement("span");

          timeoutIndicator.className = "timeout-indicator";
          timeoutIndicator.textContent =
            `Timeout - ${game.timeout_team}`;

          status.appendChild(timeoutIndicator);
        }

        // Keep the existing quarter and clock display.
        if (game.time === "Halftime") {
          time.textContent = "Halftime";

        } else if (game.time === "End of Period") {
          time.textContent = `End Q${period}`;

        } else if (period > 4) {
          const overtimeNumber = period - 4;

          const overtimeLabel = overtimeNumber === 1
            ? "OT"
            : `OT${overtimeNumber}`;

          time.textContent =
            `${overtimeLabel} · ${game.time || ""}`;

        } else {
          const quarterLabels = {
            1: "1st",
            2: "2nd",
            3: "3rd",
            4: "4th"
          };

          const quarterLabel =
            quarterLabels[period] || `Q${period}`;

          time.textContent =
            `${quarterLabel} QTR · ${game.time || ""}`;
        }
      }

      if (isNewCard) {
        rail.appendChild(node);
      }
    });

    // Keep cards in schedule order when a filter brings some back.
    const current = [...rail.querySelectorAll("[data-game-id]")].map((card) => card.dataset.gameId);
    const wanted = filteredGames.map((game) => String(game.id));
    if (current.join(",") !== wanted.join(",")) {
      wanted.forEach((id) => {
        const card = rail.querySelector(`[data-game-id="${id}"]`);
        if (card) rail.appendChild(card);
      });
    }

    // Lets home-games.js add the bell and the play-by-play panel to the cards.
    window.dispatchEvent(new CustomEvent("bluff:games-rendered", { detail: { games: filteredGames } }));
  }

  /* ---------- Initial Data Loading ---------- */
  loadStandings();
  loadGames();
  loadPlayers();
  setupPlayerSearch();


  // Set the initial date label.
  setDate(0);

  /* ---------- Automatic Dashboard Refresh ---------- */
  // Scores refresh: every 7 s on Home and Scores while a game is live, every 15 s on other pages
  // during live games, every minute when nothing is live, and not at all in a background tab
  // (it refreshes the moment you come back). The server answers "not modified" when nothing changed.
  function gamesPollMs() {
    const live = (gamesData || []).some((g) => g && g.status_state === "in_progress");
    if (!live) return 60000;
    const page = (location.hash || "#home").slice(1).split("/")[0];
    return page === "home" || page === "" || page === "scores" ? 7000 : 15000;
  }
  let gamesTimer = null;
  let gamesAt = Date.now();
  function scheduleGames() {
    clearTimeout(gamesTimer);
    gamesTimer = setTimeout(async () => {
      if (!document.hidden) { await loadGames(); gamesAt = Date.now(); }
      scheduleGames();
    }, gamesPollMs());
  }
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && Date.now() - gamesAt > 5000) { loadGames(); gamesAt = Date.now(); scheduleGames(); }
  });
  window.addEventListener("hashchange", () => scheduleGames());
  scheduleGames();
  setInterval(() => { if (!document.hidden) loadStandings(); }, 300000);

})();
