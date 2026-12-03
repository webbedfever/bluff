/* =========================================================
   Bluff — static prototype interactions
   Visual behavior only: routing between placeholder views,
   profile menu, toggles, and empty structural slots.
   No data fetching, no game/stat/credit logic.
   ========================================================= */
(function () {
  "use strict";

  /* ---------- Hash routing between views ---------- */
  const ROUTES = ["home", "scores", "stats", "groups", "predictions", "matchup"];
  const views = document.querySelectorAll("[data-view]");
  const navLinks = document.querySelectorAll("[data-route]");
  const main = document.getElementById("main");

  function showRoute() {
    const hash = (location.hash || "#home").slice(1);
    const route = ROUTES.includes(hash) ? hash : "notfound";

    views.forEach((v) => { v.hidden = v.dataset.view !== route; });
    navLinks.forEach((a) => {
      const active = a.dataset.route === route;
      a.classList.toggle("is-active", active);
      if (active) a.setAttribute("aria-current", "page");
      else a.removeAttribute("aria-current");
    });

    const title = route === "home" ? "Bluff — NBA hub" : `${capitalize(route === "matchup" ? "2K Matchups" : route)} — Bluff`;
    document.title = title;
  }

  function capitalize(s) { return s.charAt(0).toUpperCase() + s.slice(1); }

  window.addEventListener("hashchange", () => {
    showRoute();
    window.scrollTo({ top: 0 });
    main.focus({ preventScroll: true });
  });
  showRoute();

  /* ---------- Profile dropdown ---------- */
  const profileBtn = document.getElementById("profileButton");
  const profileMenu = document.getElementById("profileMenu");
  const menuItems = () => Array.from(profileMenu.querySelectorAll('[role="menuitem"]'));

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
    profileMenu.hidden ? openMenu(e.detail === 0) : closeMenu(false);
  });

  document.addEventListener("click", (e) => {
    if (!profileMenu.hidden && !profileMenu.contains(e.target)) closeMenu(false);
  });

  profileMenu.addEventListener("click", (e) => {
    if (e.target.closest('[role="menuitem"]')) closeMenu(false);
  });

  profileMenu.addEventListener("keydown", (e) => {
    const items = menuItems();
    const i = items.indexOf(document.activeElement);
    if (e.key === "ArrowDown") { e.preventDefault(); items[(i + 1) % items.length].focus(); }
    if (e.key === "ArrowUp") { e.preventDefault(); items[(i - 1 + items.length) % items.length].focus(); }
    if (e.key === "Home") { e.preventDefault(); items[0].focus(); }
    if (e.key === "End") { e.preventDefault(); items[items.length - 1].focus(); }
    if (e.key === "Tab") closeMenu(false);
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !profileMenu.hidden) closeMenu(true);
    // "/" focuses search, like most sports/media apps
    if (e.key === "/" && !/input|textarea/i.test(document.activeElement.tagName)) {
      e.preventDefault();
      document.querySelector(".search input").focus();
    }
  });

  /* ---------- Date line (display only) ---------- */
  const dateEl = document.getElementById("todayDate");
  const fmt = new Intl.DateTimeFormat(undefined, { weekday: "long", month: "long", day: "numeric" });

  function setDate(offset) {
    const d = new Date();
    d.setDate(d.getDate() + offset);
    dateEl.textContent = fmt.format(d);
  }
  setDate(0);

 /* ---------- Segmented controls ---------- */
document.querySelectorAll(".segmented").forEach((group) => {
    group.addEventListener("click", (e) => {
        const btn = e.target.closest(".segmented__btn");
        if (!btn) return;

        group.querySelectorAll(".segmented__btn").forEach((b) =>
            b.setAttribute("aria-selected", String(b === btn))
        );

        if (btn.dataset.day !== undefined) {
            setDate(Number(btn.dataset.day));
        }

        if (btn.dataset.conference) {
            renderStandings(btn.dataset.conference);
        }
    });
});

  /* ---------- Filter chips (visual toggle only) ---------- */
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

let standingsData = [];
let showAllStandings = false;

async function loadStandings() {
    const response = await fetch("http://127.0.0.1:8000/api/standings");

    if (!response.ok) {
        throw new Error("Failed to fetch standings");
    }

    standingsData = await response.json();

    renderStandings("East");
}

function renderStandings(conference) {
    const body = document.getElementById("standingsBody");

    const apiConference = conference === "East" ? "Eastern" : "Western";

    const teams = standingsData
        .filter((team) => team.conference === apiConference)
        .sort((a, b) => a.conference_rank - b.conference_rank);
        const visibleTeams = showAllStandings ? teams : teams.slice(0, 6);

    body.innerHTML = "";
    const standingsToggle = document.getElementById("standingsToggle");

    standingsToggle.textContent = showAllStandings
        ? "Show less"
        : "Show full standings";

    visibleTeams.forEach((team) => {
        const row = document.createElement("tr");

        const abbreviation = team.team.abbreviation;
        const logo = TEAM_LOGOS[abbreviation];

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
            <td class="num">${team.games_behind === 0 ? "-" : team.games_behind}</td>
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

    renderStandings(selectedButton.dataset.conference);
});

  async function loadGames() {
      const response = await fetch("http://127.0.0.1:8000/api/games");

      if (!response.ok) {
          throw new Error("Failed to fetch games");
      }

      const games = await response.json();
      const rail = document.getElementById("boardRail");
      const emptyState = document.getElementById("boardEmpty");
      const tpl = document.getElementById("slotTemplate");

      rail.innerHTML = "";
      emptyState.hidden = games.length > 0;

      games.forEach((game) => {
          const node = tpl.content.firstElementChild.cloneNode(true);
          const homeLogo = node.querySelector('[data-field="home-logo"]');
          const visitorLogo = node.querySelector('[data-field="visitor-logo"]');
          console.log(game.home_abbreviation, TEAM_LOGOS[game.home_abbreviation]);
          console.log(game.visitor_abbreviation, TEAM_LOGOS[game.visitor_abbreviation]);

          homeLogo.src = `assets/logos/${TEAM_LOGOS[game.home_abbreviation]}`;
          visitorLogo.src = `assets/logos/${TEAM_LOGOS[game.visitor_abbreviation]}`;

          homeLogo.alt = `${game.home_team} logo`;
          visitorLogo.alt = `${game.visitor_team} logo`;

          node.querySelector('[data-field="home-team"]').textContent = game.home_team;
          node.querySelector('[data-field="visitor-team"]').textContent = game.visitor_team;

          node.querySelector('[data-field="home-score"]').textContent = game.home_team_score;
          node.querySelector('[data-field="visitor-score"]').textContent = game.visitor_team_score;

          node.querySelector('[data-field="status"]').textContent =
              game.status_state === "scheduled" ? "Upcoming" : game.status_state;

          const gameTime = new Date(game.scheduled_start);

          node.querySelector('[data-field="time"]').textContent =
              gameTime.toLocaleTimeString([], {
                  hour: "numeric",
                  minute: "2-digit"
              });
          rail.appendChild(node);
      });

      console.log(games);
  }

loadStandings();
loadGames();

})();
