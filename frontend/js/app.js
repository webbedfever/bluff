
/* =========================================================
   Bluff — static prototype interactions
   ========================================================= */
(function () {
  "use strict";

  /* ---------- Backend API location ---------- */
  const LOCAL_API_BASE = "http://127.0.0.1:8000";
  const PRODUCTION_API_BASE = "https://bluff-api.onrender.com";

  const API_BASE = ["localhost", "127.0.0.1", ""].includes(location.hostname)
    ? LOCAL_API_BASE
    : PRODUCTION_API_BASE;

  /* ---------- Hash routing between views ---------- */
  const ROUTES = ["home", "scores", "stats", "groups", "predictions", "matchup"];
  const views = document.querySelectorAll("[data-view]");
  const navLinks = document.querySelectorAll("[data-route]");
  const main = document.getElementById("main");

  function showRoute() {
    const hash = (location.hash || "#home").slice(1);
    const route = ROUTES.includes(hash) ? hash : "notfound";

    views.forEach((v) => {
      v.hidden = v.dataset.view !== route;
    });

    navLinks.forEach((a) => {
      const active = a.dataset.route === route;
      a.classList.toggle("is-active", active);

      if (active) a.setAttribute("aria-current", "page");
      else a.removeAttribute("aria-current");
    });

    const title = route === "home"
      ? "Bluff — NBA hub"
      : `${capitalize(route === "matchup" ? "2K Matchups" : route)} — Bluff`;

    document.title = title;
  }

  function capitalize(s) {
    return s.charAt(0).toUpperCase() + s.slice(1);
  }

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

    if (focusFirst) menuItems()[0].focus();
  }

  function closeMenu(returnFocus) {
    profileMenu.hidden = true;
    profileBtn.setAttribute("aria-expanded", "false");

    if (returnFocus) profileBtn.focus();
  }

  profileBtn.addEventListener("click", (e) => {
    e.stopPropagation();

    profileMenu.hidden
      ? openMenu(e.detail === 0)
      : closeMenu(false);
  });

  document.addEventListener("click", (e) => {
    if (!profileMenu.hidden && !profileMenu.contains(e.target)) {
      closeMenu(false);
    }
  });

  profileMenu.addEventListener("click", (e) => {
    if (e.target.closest('[role="menuitem"]')) {
      closeMenu(false);
    }
  });

  profileMenu.addEventListener("keydown", (e) => {
    const items = menuItems();
    const i = items.indexOf(document.activeElement);

    if (e.key === "ArrowDown") {
      e.preventDefault();
      items[(i + 1) % items.length].focus();
    }

    if (e.key === "ArrowUp") {
      e.preventDefault();
      items[(i - 1 + items.length) % items.length].focus();
    }

    if (e.key === "Home") {
      e.preventDefault();
      items[0].focus();
    }

    if (e.key === "End") {
      e.preventDefault();
      items[items.length - 1].focus();
    }

    if (e.key === "Tab") closeMenu(false);
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !profileMenu.hidden) {
      closeMenu(true);
    }

    if (
      e.key === "/" &&
      !/input|textarea/i.test(document.activeElement.tagName)
    ) {
      e.preventDefault();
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

  const userTimeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;

  let selectedDateOffset = 0;

  function setDate(offset) {
    selectedDateOffset = offset;

    const d = new Date();
    d.setDate(d.getDate() + offset);

    dateEl.textContent = fmt.format(d);

    renderGames(offset);
  }

  /* ---------- Segmented controls ---------- */
  document.querySelectorAll(".segmented").forEach((group) => {
    group.addEventListener("click", (e) => {
      const btn = e.target.closest(".segmented__btn");
      if (!btn) return;

      group.querySelectorAll(".segmented__btn").forEach((b) => {
        b.setAttribute("aria-selected", String(b === btn));
      });

      if (btn.dataset.day !== undefined) {
        setDate(Number(btn.dataset.day));
      }

      if (btn.dataset.conference) {
        renderStandings(btn.dataset.conference);
      }
    });
  });

  /* ---------- Filter chips ---------- */
  document.querySelectorAll(".chips").forEach((group) => {
    group.addEventListener("click", (e) => {
      const chip = e.target.closest(".chip");
      if (!chip) return;

      group.querySelectorAll(".chip").forEach((c) => {
        const on = c === chip;

        c.classList.toggle("is-active", on);
        c.setAttribute("aria-pressed", String(on));
      });
    });
  });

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

      renderStandings(selectedButton?.dataset.conference || "East");
    } catch (error) {
      console.error("Error loading standings:", error);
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
              src="assets/logos/${logo || ""}"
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

  standingsToggle.addEventListener("click", (e) => {
    e.preventDefault();

    showAllStandings = !showAllStandings;

    const selectedButton = document.querySelector(
      '[data-conference][aria-selected="true"]'
    );

    renderStandings(selectedButton?.dataset.conference || "East");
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

      renderGames(selectedDateOffset);
    } catch (error) {
      console.error("Error loading games:", error);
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
      Number.isFinite(previousScore) &&
      Number.isFinite(currentScore) &&
      currentScore > previousScore
    ) {
      const pointsAdded = currentScore - previousScore;

      const existingIndicator = scoreElement.parentElement.querySelector(
        ".score-change"
      );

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
  function addWinnerTrophy(teamElement) {
    // Prevent duplicate trophies when the card refreshes.
    if (teamElement.querySelector(".winner-trophy")) return;

    teamElement.insertAdjacentHTML(
      "beforeend",
      ` <span class="winner-trophy" aria-label="Winner" title="Winner">
          <svg viewBox="0 0 24 24" aria-hidden="true">
            <path
              d="M7 4h10v5a5 5 0 0 1-10 0V4Z"
              fill="currentColor"
              stroke="none"
            />
            <path
              d="M7 6H4v2a4 4 0 0 0 4 4M17 6h3v2a4 4 0 0 1-4 4M8 21h8M12 17v4"
              fill="none"
              stroke="currentColor"
            />
          </svg>
        </span>`
    );
  }

  /* ---------- Render Games ---------- */
  function renderGames(offset) {
    const rail = document.getElementById("boardRail");
    const emptyState = document.getElementById("boardEmpty");
    const tpl = document.getElementById("slotTemplate");

    const selectedDate = new Date();
    selectedDate.setDate(selectedDate.getDate() + offset);

    const dateString = [
      selectedDate.getFullYear(),
      String(selectedDate.getMonth() + 1).padStart(2, "0"),
      String(selectedDate.getDate()).padStart(2, "0")
    ].join("-");

    const filteredGames = gamesData.filter((game) => {
      return game.date === dateString;
    });

    if (rail.dataset.date !== dateString) {
      rail.innerHTML = "";
      rail.dataset.date = dateString;
    }

    emptyState.hidden = filteredGames.length > 0;

    filteredGames.forEach((game) => {
      let node = rail.querySelector(
        `[data-game-id="${game.id}"]`
      );

      const isNewCard = !node;

      if (isNewCard) {
        node = tpl.content.firstElementChild.cloneNode(true);
        node.dataset.gameId = game.id;
      }

      // Determine the winner only for completed games with valid scores.
      const isFinal = game.status_state === "final";

      const homeScore = Number(game.home_team_score);
      const visitorScore = Number(game.visitor_team_score);

      const hasValidScores =
        game.home_team_score !== null &&
        game.home_team_score !== undefined &&
        game.home_team_score !== "" &&
        game.visitor_team_score !== null &&
        game.visitor_team_score !== undefined &&
        game.visitor_team_score !== "" &&
        Number.isFinite(homeScore) &&
        Number.isFinite(visitorScore);

      const homeWon = isFinal && hasValidScores && homeScore > visitorScore;
      const visitorWon = isFinal && hasValidScores && visitorScore > homeScore;

      const homeLogo = node.querySelector(
        '[data-field="home-logo"]'
      );

      const visitorLogo = node.querySelector(
        '[data-field="visitor-logo"]'
      );

      // Display the away team in the top row.
      homeLogo.src = `assets/logos/${TEAM_LOGOS[game.visitor_abbreviation] || ""}`;
      homeLogo.alt = `${game.visitor_team} logo`;

      const visitorTeamElement = node.querySelector(
        '[data-field="home-team"]'
      );

      visitorTeamElement.textContent = game.visitor_team;

      if (visitorWon) {
        addWinnerTrophy(visitorTeamElement);
      }

      // Display the home team in the bottom row.
      visitorLogo.src = `assets/logos/${TEAM_LOGOS[game.home_abbreviation] || ""}`;
      visitorLogo.alt = `${game.home_team} logo`;

      const homeTeamElement = node.querySelector(
        '[data-field="visitor-team"]'
      );

      homeTeamElement.textContent = game.home_team;

      if (homeWon) {
        addWinnerTrophy(homeTeamElement);
      }

      // The top row now represents the away team.
      updateTeamScore(
        node,
        "home-score",
        game.visitor_team_score,
        isNewCard,
        !isFinal
      );

      // The bottom row now represents the home team.
      updateTeamScore(
        node,
        "visitor-score",
        game.home_team_score,
        isNewCard,
        !isFinal
      );

      const status = node.querySelector(
        '[data-field="status"]'
      );

      const time = node.querySelector(
        '[data-field="time"]'
      );

      if (game.status_state === "final") {
        status.textContent = "Final";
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
          timeoutIndicator.textContent = `Timeout - ${game.timeout_team}`;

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

          time.textContent = `${overtimeLabel} · ${game.time || ""}`;

        } else {
          const quarterLabels = {
            1: "1st",
            2: "2nd",
            3: "3rd",
            4: "4th"
          };

          const quarterLabel = quarterLabels[period] || `Q${period}`;

          time.textContent = `${quarterLabel} QTR · ${game.time || ""}`;
        }
      }

      if (isNewCard) {
        rail.appendChild(node);
      }
    });
  }

    /* ---------- Mobile App Download Popup ---------- */
  const appDownloadPopup = document.getElementById("appDownloadPopup");
  const closeAppDownload = document.getElementById("closeAppDownload");
  const downloadAppButton = document.getElementById("downloadAppButton");

  if (appDownloadPopup && closeAppDownload && downloadAppButton) {
    const APP_STORE_URL = "https://apps.apple.com/";
    const GOOGLE_PLAY_URL = "https://play.google.com/store";

    const userAgent = navigator.userAgent || "";

    // Detect iPhones, iPads, and iPadOS devices.
    const isIPad =
      /iPad/i.test(userAgent) ||
      (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);

    const isIOS = /iPhone|iPod/i.test(userAgent) || isIPad;
    const isAndroid = /Android/i.test(userAgent);

    const isMobileDevice = isIOS || isAndroid;

    const dismissedKey = "bluffAppPopupDismissed";

    let hasDismissed = false;

    try {
      hasDismissed = localStorage.getItem(dismissedKey) === "true";
    } catch (error) {
      console.warn("Could not access localStorage:", error);
    }

    // Only show the popup on mobile devices that haven't dismissed it.
    if (isMobileDevice && !hasDismissed) {
      appDownloadPopup.hidden = false;
      appDownloadPopup.classList.add("is-visible");
    }

    // Close the popup and remember the user's choice.
    closeAppDownload.addEventListener("click", () => {
      appDownloadPopup.classList.remove("is-visible");
      appDownloadPopup.hidden = true;

      try {
        localStorage.setItem(dismissedKey, "true");
      } catch (error) {
        console.warn("Could not save popup dismissal:", error);
      }
    });

    // Redirect to the appropriate app store.
    downloadAppButton.addEventListener("click", () => {
      const destination = isIOS
        ? APP_STORE_URL
        : GOOGLE_PLAY_URL;

      window.location.href = destination;
    });
  }
  
  /* ---------- Initial Data Loading ---------- */
  loadStandings();
  loadGames();

  /* ---------- Automatic Dashboard Refresh ---------- */
  setInterval(loadGames, 7000);
  setInterval(loadStandings, 300000);

})();
