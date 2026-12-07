/* Bluff service worker.

   What it does, and on purpose does not do:
   - Only same-origin GET requests for the website's own files are handled. Everything else, including
     every request to Bluff's API (a different origin: live scores, stats, odds, stories, accounts) and
     any request carrying credentials, goes straight to the network, untouched and never cached.
   - Pages, scripts and styles are network-first: an online user always gets the current version, and the
     cached copy is only used when the network fails (offline, or the server is unreachable).
   - Images, icons and logos are cache-first (they rarely change, and a stale logo is harmless).
   - A new version takes over at once and deletes old caches, so nobody is stuck on an old app.
   If this file fails to install, or the browser has no service workers, the site works exactly as before. */

const VERSION = "bluff-sw-v1";
const SHELL = `${VERSION}-shell`;
const MEDIA = `${VERSION}-media`;
const SHELL_FILES = ["./", "index.html", "manifest.json", "assets/icons/icon-192.png", "assets/icons/apple-touch-icon.png"];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(SHELL)
      .then((cache) => cache.addAll(SHELL_FILES.map((p) => new Request(p, { cache: "reload" }))))
      .catch(() => {})                       // a failed pre-cache never blocks the site
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k.startsWith("bluff-sw-") && !k.startsWith(VERSION)).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

function handled(request) {
  if (request.method !== "GET") return false;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return false;            // the API and every other host: hands off
  if (!url.pathname.startsWith(new URL(self.registration.scope).pathname)) return false;
  if (request.headers.has("Authorization")) return false;          // anything account-specific: never cached
  if (/\/(api|__test__)\//.test(url.pathname)) return false;
  if (url.pathname.endsWith("/sw.js")) return false;
  return true;
}

const isMedia = (url) => /\.(png|jpe?g|webp|gif|svg|ico)$/i.test(url.pathname);

async function networkFirst(request) {
  const cache = await caches.open(SHELL);
  try {
    const response = await fetch(request);
    if (response.ok && response.type === "basic") cache.put(request, response.clone());
    return response;
  } catch (err) {
    const cached = await cache.match(request, { ignoreSearch: request.mode === "navigate" });
    if (cached) return cached;
    if (request.mode === "navigate") {
      const shell = await cache.match("index.html");
      if (shell) return shell;
    }
    throw err;
  }
}

async function cacheFirst(request) {
  const cache = await caches.open(MEDIA);
  const cached = await cache.match(request);
  if (cached) return cached;
  const response = await fetch(request);
  if (response.ok && response.type === "basic") cache.put(request, response.clone());
  return response;
}

self.addEventListener("fetch", (event) => {
  const { request } = event;
  if (!handled(request)) return;                                   // the browser does what it always did
  const url = new URL(request.url);
  event.respondWith(isMedia(url) ? cacheFirst(request) : networkFirst(request));
});
