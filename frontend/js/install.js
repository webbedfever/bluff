/* Bluff as an installed app (PWA): the service worker, the mobile install banner, "Open in Bluff",
   and the install tutorial (#install).

   Three situations are told apart:
     1. In the installed app (standalone): no banner, ever.
     2. In a mobile browser, app installed: "Open in Bluff". Only shown when the browser itself says the
        app is installed (navigator.getInstalledRelatedApps, Chrome on Android, or the appinstalled event
        on this page). That answer comes from the browser on every visit, so after the app is removed it
        is simply no longer reported and the banner goes back to "Download Bluff".
     3. In a mobile browser, not installed (or the browser can't say): "Download Bluff for a better
        experience", which opens the tutorial.
   Nothing here ever stores "installed" in localStorage (an app can be removed while the flag stays).
   Only dismissals are remembered, with an expiry. Installing or removing the app never touches the
   Bluff account: sign-in lives on the server, and the app is just another way to open the website. */
(function (root) {
  "use strict";

  const KEYS = { install: "bluff_install_banner_dismissed", open: "bluff_open_banner_dismissed", attempt: "bluff_open_attempt",
    launched: "bluff_open_launched", fallback: "bluff_open_fallback" };
  const DAY = 86400000;
  const SNOOZE = { install: 14 * DAY, open: 7 * DAY, already: 90 * DAY };
  const OPEN_MARK = "open-in-app";

  /* ---------- Pure logic (unit-tested in frontend/tests/install-state.test.mjs) ---------- */

  // Which device and browser, from what the browser reports. Unknown browsers get "other" so the
  // tutorial falls back to general directions instead of naming menus that may not exist.
  function detectPlatform(env) {
    const ua = env.userAgent || "";
    const iPadOS = /Macintosh/.test(ua) && (env.maxTouchPoints || 0) > 1;      // iPad asking for the desktop site
    const ios = /iPhone|iPod|iPad/.test(ua) || iPadOS;
    const android = /Android/i.test(ua);
    const inapp = /FBAN|FBAV|FB_IAB|Instagram|Line\/|TikTok|musical_ly|Snapchat|Twitter|LinkedInApp|Pinterest|GSA\//.test(ua);
    let browser = "other";
    if (inapp) browser = "inapp";
    else if (ios) {
      if (/CriOS/.test(ua)) browser = "chrome";
      else if (/FxiOS/.test(ua)) browser = "firefox";
      else if (/EdgiOS/.test(ua)) browser = "edge";
      else if (/OPiOS|OPT\//.test(ua)) browser = "opera";
      else if (/Safari/.test(ua) && /Version\//.test(ua)) browser = "safari";
    } else {
      if (/SamsungBrowser/.test(ua)) browser = "samsung";
      else if (/EdgA?\//.test(ua)) browser = "edge";
      else if (/OPR\/|Opera/.test(ua)) browser = "opera";
      else if (/Firefox\//.test(ua)) browser = "firefox";
      else if (/Chrome\//.test(ua) && !/wv\)/.test(ua)) browser = "chrome";
      else if (/Safari/.test(ua) && /Version\//.test(ua)) browser = "safari";
    }
    const safari = /Version\/(\d+)/.exec(ua);
    const device = ios ? (/iPad/.test(ua) || iPadOS ? "tablet" : "phone")
      : android ? (/Mobile/.test(ua) ? "phone" : "tablet") : "desktop";
    return { os: ios ? "ios" : android ? "android" : "desktop", browser, device, mobile: device !== "desktop",
      safariMajor: safari ? Number(safari[1]) : null };
  }

  // What the banner shows: null (nothing), "install" or "open".
  //   installed: true (the browser reports Bluff installed), false (it reports not installed, or it
  //   offered its own install prompt, which it only does for apps that aren't installed) or null (unknown).
  function decideBanner(s) {
    if (s.standalone || !s.mobile || s.route === "install") return null;
    const recent = (at, span) => Boolean(at) && s.now - at < span;
    if (s.installed === true) {
      if (s.openFailed || recent(s.dismissedOpenAt, SNOOZE.open)) return null;
      return "open";
    }
    if (recent(s.dismissedInstallAt, s.alreadyInstalledSaid ? SNOOZE.already : SNOOZE.install)) return null;
    return "install";
  }

  // The tutorial for this device and browser. Each step: [icon, text]. Steps only name menus and
  // options that exist in that browser; anything unknown gets the general version.
  function tutorialFor(p, canPrompt) {
    const T = (title, steps, extra) => Object.assign({ title, steps }, extra || {});
    if (p.browser === "inapp") {
      return T("Open Bluff in your browser first", [
        ["dots", "This page is open inside another app, which can't add Bluff to your home screen."],
        ["browser", p.os === "ios" ? "Tap the menu (••• or the compass icon) and choose Open in Safari, or copy the link below and paste it into Safari."
          : "Tap the menu (⋮ or •••) and choose Open in browser, or copy the link below and paste it into Chrome."],
        ["check", "Then come back to this page for the steps."],
      ], { key: "inapp", copyLink: true });
    }
    if (p.os === "ios") {
      const where = p.device === "tablet" ? "at the top of the screen" : "at the bottom of the screen";
      if (p.browser === "safari" && (p.safariMajor || 0) >= 26) {
        return T("Add Bluff to your Home Screen", [
          // Safari's menu button looks like ••• or ☰ depending on the iPhone and the toolbar layout the person
          // picked (Safari doesn't tell websites which), so both are shown side by side.
          ["dotsOrLines", `Tap the menu button next to the address bar (${p.device === "tablet" ? "top" : "bottom"} of the screen). It looks like three dots ••• or three lines ☰, depending on your iPhone. If you see the Share button (a square with an arrow pointing up) right in the toolbar, tap that instead and skip to step 3.`],
          ["share", "Tap Share."],
          ["addbox", "Scroll down and tap Add to Home Screen. If it isn't in the list, tap View More."],
          ["toggle", "Leave Open as Web App switched on, then tap Add in the top-right corner."],
        ], { key: "ios-safari-26", iosNote: true });
      }
      if (p.browser === "safari") {
        return T("Add Bluff to your Home Screen", [
          ["share", `Tap the Share button (a square with an arrow pointing up) ${where}. If you don't see the toolbar, scroll up a little. No Share button? Tap the menu button by the address bar (three dots ••• or three lines ☰), then Share.`],
          ["addbox", "Scroll down the list and tap Add to Home Screen. Not there? Tap Edit Actions… at the bottom and add it."],
          ["check", "Tap Add in the top-right corner."],
        ], { key: "ios-safari", iosNote: true });
      }
      if (p.browser === "chrome") {
        return T("Add Bluff to your Home Screen", [
          ["share", "Tap the Share button (a square with an arrow pointing up) at the right end of the address bar."],
          ["addbox", "Scroll down and tap Add to Home Screen. If you don't see it, tap More or Edit Actions… and add it."],
          ["check", "Tap Add in the top-right corner."],
        ], { key: "ios-chrome", iosNote: true, safariHint: true });
      }
      return T("Add Bluff to your Home Screen", [
        ["share", "Open your browser's Share menu (usually a square with an arrow pointing up)."],
        ["addbox", "Tap Add to Home Screen if it's listed, then tap Add."],
        ["browser", "Don't see it? Open this page in Safari and follow the steps there."],
      ], { key: "ios-other", iosNote: true, copyLink: true });
    }
    if (p.os === "android") {
      const native = canPrompt ? { native: true } : {};
      if (p.browser === "chrome") {
        return T("Install Bluff on your phone", [
          ["kebab", "Tap the ⋮ menu (three dots) in the top-right corner of Chrome."],
          ["addbox", "Tap Add to Home screen. On some phones it's called Install app."],
          ["check", "Choose Install (not Create shortcut) and confirm. Bluff appears with your apps."],
        ], Object.assign({ key: "android-chrome" }, native));
      }
      if (p.browser === "samsung") {
        return T("Install Bluff on your phone", [
          ["menu", "Tap the ≡ menu (three lines) at the bottom-right of Samsung Internet. If you see an install icon (an arrow pointing down) in the address bar, you can tap that instead."],
          ["addbox", "Tap Add page to, then Home screen. Newer versions may show Install app or Add to Home screen instead."],
          ["check", "Tap Add (or Install) to confirm."],
        ], Object.assign({ key: "android-samsung" }, native));
      }
      if (p.browser === "firefox") {
        return T("Install Bluff on your phone", [
          ["kebab", "Tap the ⋮ menu (three dots) in Firefox's toolbar (top-right, or bottom-right if your toolbar is at the bottom)."],
          ["addbox", "Tap Add app to Home screen (or Install / Add to Home screen, depending on your version)."],
          ["check", "Tap Add to confirm."],
        ], Object.assign({ key: "android-firefox" }, native));
      }
      return T("Install Bluff on your phone", [
        ["kebab", "Open your browser's menu (often ⋮ or ≡)."],
        ["addbox", "Look for Install app or Add to Home screen and tap it, then confirm."],
        ["browser", "Don't see either one? Open this page in Chrome and follow the steps there."],
      ], Object.assign({ key: "android-other", copyLink: true }, native));
    }
    return T("Bluff works best on your phone", [
      ["phone", "Open bluffsports.app in your phone's browser and tap the Download Bluff banner for the steps."],
      ...(canPrompt ? [["addbox", "Or install it on this computer with the Install button below."]]
        : p.browser === "safari" ? [["addbox", "On a Mac with Safari 17 or later you can also choose File > Add to Dock."]]
          : p.browser === "chrome" || p.browser === "edge" ? [["addbox", "In Chrome or Edge you can also use the install icon at the right end of the address bar, when it's shown."]] : []),
    ], Object.assign({ key: "desktop" }, canPrompt ? { native: true } : {}));
  }

  const api = { detectPlatform, decideBanner, tutorialFor, SNOOZE, KEYS };
  if (typeof module === "object" && module.exports) { module.exports = api; return; }
  root.BluffInstall = api;
  if (typeof document === "undefined") return;

  /* ---------- Browser wiring ---------- */

  const store = {
    get(k) { try { return Number(localStorage.getItem(k)) || 0; } catch (e) { return 0; } },
    set(k, v) { try { localStorage.setItem(k, String(v)); } catch (e) { /* private mode: just don't remember */ } },
    del(k) { try { localStorage.removeItem(k); } catch (e) { /* ignore */ } },
  };
  const session = {
    get(k) { try { return sessionStorage.getItem(k); } catch (e) { return null; } },
    set(k, v) { try { sessionStorage.setItem(k, v); } catch (e) { /* ignore */ } },
  };
  const platform = detectPlatform({ userAgent: navigator.userAgent, maxTouchPoints: navigator.maxTouchPoints });
  const standalone = () => ["standalone", "fullscreen", "minimal-ui"].some((m) => root.matchMedia && root.matchMedia(`(display-mode: ${m})`).matches)
    || navigator.standalone === true;
  const route = () => (location.hash || "#home").slice(1).split(/[/?]/)[0];
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

  let installed = null;           // what the browser reports this visit: true, false or null (can't tell)
  let deferredPrompt = null;      // the browser's own install prompt, when it offers one

  // Service worker: only on HTTPS (or localhost for development). Failure is harmless.
  if ("serviceWorker" in navigator && (location.protocol === "https:" || ["localhost", "127.0.0.1"].includes(location.hostname))) {
    root.addEventListener("load", () => {
      navigator.serviceWorker.register("sw.js", { scope: "./", updateViaCache: "none" }).catch(() => {});
    });
  }

  root.addEventListener("beforeinstallprompt", (e) => {
    e.preventDefault();             // keep the browser's mini-infobar quiet; Bluff offers its own button
    deferredPrompt = e;
    installed = false;              // browsers only offer this for apps that aren't installed
    render();
  });
  root.addEventListener("appinstalled", () => {
    deferredPrompt = null;
    installed = true;
    render();
  });

  async function checkInstalled() {
    if (standalone() || typeof navigator.getInstalledRelatedApps !== "function") return;
    try {
      const apps = await navigator.getInstalledRelatedApps();
      if (deferredPrompt) return;   // the install prompt is the stronger "not installed" signal
      installed = apps.some((a) => a.platform === "webapp");
    } catch (e) { installed = null; }
    render();
  }

  // "Open in Bluff": hand the home page to the installed app. Android opens an installed app for links
  // it owns when they're opened as a new page; if the browser keeps it in a tab instead, that tab notices
  // (the open-in-app mark, outside the app), closes itself, and this page shows the manual way.
  function openInApp() {
    store.set(KEYS.attempt, Date.now());
    const url = new URL(`./?source=${OPEN_MARK}#home`, location.href).href;
    const w = root.open(url, "_blank", "noopener");
    if (!w) location.href = "#install";
    setTimeout(() => { if (document.visibilityState === "visible") checkOpenResult(); }, 1800);
  }

  function checkOpenResult() {
    const at = store.get(KEYS.attempt);
    if (!at || Date.now() - at > 120000) return;
    if (store.get(KEYS.launched) >= at) { store.del(KEYS.attempt); return; }   // the app opened (it shares storage on Android)
    if (store.get(KEYS.fallback) >= at || Date.now() - at > 1500) {
      store.del(KEYS.attempt);
      session.set("bluff_open_failed", "1");
      showOpenHelp();
      render();
    }
  }
  document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") checkOpenResult(); });

  // A page opened with the open-in-app mark: in the app, record that it worked; in the browser, it
  // didn't hand off, so close this extra tab (or explain, if the browser won't let it close).
  (function handleOpenMark() {
    const params = new URLSearchParams(location.search);
    if (params.get("source") !== OPEN_MARK) return;
    params.delete("source");
    const clean = location.pathname + (params.toString() ? `?${params}` : "") + (location.hash || "#home");
    try { history.replaceState(null, "", clean); } catch (e) { /* ignore */ }
    if (standalone()) { store.set(KEYS.launched, Date.now()); return; }
    store.set(KEYS.fallback, Date.now());
    session.set("bluff_open_failed", "1");
    root.close();
    setTimeout(showOpenHelp, 300);   // still here: the browser kept the tab open
  })();

  function showOpenHelp() {
    if (document.getElementById("openHelp")) return;
    const samsung = platform.browser === "samsung";
    const box = document.createElement("div");
    box.id = "openHelp";
    box.className = "install-sheet";
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-labelledby", "openHelpTitle");
    box.innerHTML = `<div class="install-sheet__card">
        <h2 id="openHelpTitle" class="install-sheet__title">Open Bluff from your phone</h2>
        <p>${samsung ? "Your browser kept Bluff in this tab. Tap the Bluff icon on your home screen or in your apps." :
          "Your browser kept Bluff in this tab. Tap the Bluff icon on your home screen or in your app drawer, or tap ⋮ and choose Open in app (Chrome shows it for installed apps)."}</p>
        <button class="btn btn--primary install-sheet__ok" type="button" data-install="close-help">OK</button>
      </div>`;
    document.body.appendChild(box);
    box.querySelector("button").focus();
  }

  /* ---------- Banner ---------- */

  function bannerState() {
    return decideBanner({
      mobile: platform.mobile, standalone: standalone(), route: route(), installed, now: Date.now(),
      dismissedInstallAt: store.get(KEYS.install), dismissedOpenAt: store.get(KEYS.open),
      alreadyInstalledSaid: store.get("bluff_install_already") > 0, openFailed: session.get("bluff_open_failed") === "1",
    });
  }

  function render() {
    const host = document.getElementById("installBanner");
    if (!host) return;
    document.documentElement.classList.toggle("is-installed-app", standalone());
    document.body.dataset.route = route();
    const kind = bannerState();
    if (host.dataset.kind === (kind || "")) return;            // unchanged: no redraw while browsing
    host.dataset.kind = kind || "";
    host.hidden = !kind;
    if (!kind) { host.innerHTML = ""; return; }
    const open = kind === "open";
    host.innerHTML = `<button class="install-banner__main" type="button" data-install="${open ? "open" : "tutorial"}">
        <img class="install-banner__icon" src="assets/icons/apple-touch-icon.png" alt="" width="36" height="36">
        <span class="install-banner__text"><b>${open ? "Open in Bluff" : "Download Bluff for a better experience"}</b>
          <span>${open ? "Bluff is installed on this phone" : "Add it to your home screen. It's free, no app store needed."}</span></span>
        <span class="install-banner__cta" aria-hidden="true">${open ? "Open" : "Get"}</span>
      </button>
      <button class="install-banner__close" type="button" data-install="dismiss" aria-label="Dismiss">
        <svg class="icon" aria-hidden="true"><use href="#i-x"/></svg></button>`;
  }

  /* ---------- Tutorial (#install) ---------- */

  const ICONS = {
    share: '<path d="M12 3.5v11M8 7.5l4-4 4 4"/><path d="M8.5 10.5H6.5a1 1 0 0 0-1 1v8a1 1 0 0 0 1 1h11a1 1 0 0 0 1-1v-8a1 1 0 0 0-1-1h-2"/>',
    dots: '<circle cx="12" cy="12" r="9"/><circle cx="7.8" cy="12" r="1" fill="currentColor"/><circle cx="12" cy="12" r="1" fill="currentColor"/><circle cx="16.2" cy="12" r="1" fill="currentColor"/>',
    kebab: '<circle cx="12" cy="5.5" r="1.4" fill="currentColor"/><circle cx="12" cy="12" r="1.4" fill="currentColor"/><circle cx="12" cy="18.5" r="1.4" fill="currentColor"/>',
    menu: '<path d="M4.5 7h15M4.5 12h15M4.5 17h15"/>',
    addbox: '<rect x="4" y="4" width="16" height="16" rx="3.5"/><path d="M12 8.5v7M8.5 12h7"/>',
    toggle: '<rect x="3" y="7.5" width="18" height="9" rx="4.5"/><circle cx="16.5" cy="12" r="3" fill="currentColor"/>',
    check: '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
    browser: '<rect x="3.5" y="4.5" width="17" height="15" rx="2"/><path d="M3.5 8.5h17"/><circle cx="6.3" cy="6.5" r=".6" fill="currentColor"/>',
    phone: '<rect x="7" y="3" width="10" height="18" rx="2.2"/><path d="M10.5 18h3"/>',
  };
  const one = (k) => `<svg class="install-step__icon" viewBox="0 0 24 24" aria-hidden="true">${ICONS[k] || ICONS.check}</svg>`;
  // "dotsOrLines": the two looks of Safari's menu button, with "or" between them.
  const icon = (k) => (k === "dotsOrLines"
    ? `<span class="install-step__icons" aria-hidden="true">${one("dots")}<small>or</small>${one("menu")}</span>`
    : one(k));

  // A small picture of the phone with the button to tap marked, so "bottom-right" is never a guess.
  function phonePicture(t) {
    const spots = { "ios-safari-26": ["bottom", "right", "dotsOrLines"], "ios-safari": ["bottom", "center", "share"], "ios-chrome": ["top", "right", "share"],
      "android-chrome": ["top", "right", "kebab"], "android-samsung": ["bottom", "right", "menu"], "android-firefox": ["top", "right", "kebab"] };
    const s = spots[t.key];
    if (!s) return "";
    if (platform.device === "tablet" && t.key.startsWith("ios-safari")) s[0] = "top";
    const [edge, side, k] = s;
    return `<figure class="install-phone install-phone--${edge} install-phone--${side}" aria-hidden="true">
        <div class="install-phone__screen"><span class="install-phone__bar"><span class="install-phone__url">bluffsports.app</span>
          <span class="install-phone__target">${icon(k)}</span></span>
          <img class="install-phone__app" src="assets/icons/icon-192.png" alt=""></div>
      </figure>`;
  }

  function renderTutorial() {
    const view = document.getElementById("installRoot");
    if (!view) return;
    if (standalone()) {
      view.innerHTML = `<h1 class="install-title">You're using the Bluff app</h1>
        <p class="install-lede">Bluff is installed and open as an app. Nothing else to do.</p>`;
      return;
    }
    const t = tutorialFor(platform, Boolean(deferredPrompt));
    const nativeBtn = t.native && deferredPrompt
      ? `<button class="btn btn--primary install-native" type="button" data-install="prompt">Install Bluff</button>
         <p class="install-or">or do it yourself:</p>` : "";
    view.innerHTML = `<div class="install-head">
        <img class="install-head__icon" src="assets/icons/apple-touch-icon.png" alt="Bluff app icon" width="64" height="64">
        <div><h1 class="install-title">${esc(t.title)}</h1>
        <p class="install-lede">Bluff opens full screen from your ${platform.os === "desktop" ? "phone" : "home screen"}, like any other app. Free, nothing from the App Store or Play Store.</p></div>
      </div>
      ${phonePicture(t)}
      ${nativeBtn}
      <ol class="install-steps" data-tutorial="${esc(t.key)}">
        ${t.steps.map(([k, text], i) => `<li class="install-step"><span class="install-step__num">${i + 1}</span>${icon(k)}<p>${esc(text)}</p></li>`).join("")}
      </ol>
      ${t.copyLink ? `<p class="install-copy"><button class="btn btn--ghost btn--sm" type="button" data-install="copy">Copy link to Bluff</button></p>` : ""}
      ${t.iosNote ? `<p class="install-note">Already added Bluff? Open it from your Home Screen. iPhone doesn't let websites check whether it's installed, so this banner can't tell.
          <button class="text-link install-already" type="button" data-install="already">I've already added it</button></p>
          <p class="install-note">The Home Screen app keeps its own sign-in, so you'll sign in once inside it. Your account, groups and Credits are the same either way.</p>` : ""}
      ${t.safariHint ? `<p class="install-note">If Add to Home Screen isn't offered, open this page in Safari and follow the Safari steps.</p>` : ""}`;
  }

  /* ---------- Events ---------- */

  document.addEventListener("click", async (e) => {
    const btn = e.target.closest("[data-install]");
    if (!btn) return;
    const what = btn.dataset.install;
    if (what === "tutorial") location.hash = "#install";
    else if (what === "open") openInApp();
    else if (what === "dismiss") {
      store.set(bannerState() === "open" ? KEYS.open : KEYS.install, Date.now());
      render();
    } else if (what === "prompt" && deferredPrompt) {
      const p = deferredPrompt;
      deferredPrompt = null;
      p.prompt();
      const choice = await p.userChoice.catch(() => null);
      if (choice && choice.outcome === "accepted") installed = true;
      renderTutorial();
      render();
    } else if (what === "already") {
      store.set(KEYS.install, Date.now());
      store.set("bluff_install_already", Date.now());
      location.hash = "#home";
    } else if (what === "copy") {
      const link = location.origin + location.pathname;
      try { await navigator.clipboard.writeText(link); btn.textContent = "Link copied"; }
      catch (err) { btn.textContent = link; }
    } else if (what === "done") location.hash = "#home";
    else if (what === "close-help") { const h = document.getElementById("openHelp"); if (h) h.remove(); }
  });

  function onRoute() {
    render();
    if (route() === "install") renderTutorial();
  }
  root.addEventListener("hashchange", onRoute);
  root.addEventListener("pageshow", () => { checkInstalled(); });     // back/forward cache: ask again
  document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") checkInstalled(); });
  if (root.matchMedia) {
    const mq = root.matchMedia("(display-mode: standalone)");
    if (mq.addEventListener) mq.addEventListener("change", onRoute);
  }
  onRoute();
  checkInstalled();
})(typeof window !== "undefined" ? window : globalThis);
