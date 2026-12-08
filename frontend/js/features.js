/* Bluff — private features for accounts that have them.
 *
 * Some tools exist only for accounts with a matching entry in user.features (from /api/auth/me).
 * Nothing about them is in this website: their script and styles come from the API, which only
 * serves them to an account that has the feature (anyone else gets 404). This file just loads
 * whatever the signed-in account has. For everyone else it does nothing. */
(function () {
  "use strict";

  const loaded = new Map();                  // feature -> Promise
  const auth = () => window.BluffAuth;

  async function text(path) {
    const a = auth();
    const res = await fetch(`${a.API_BASE}${path}`, { headers: { Authorization: `Bearer ${a.token}` }, cache: "no-store" });
    if (!res.ok) throw new Error(String(res.status));
    return res.text();
  }

  function load(feature) {
    if (!/^[a-z0-9_]+$/.test(feature) || loaded.has(feature)) return;
    const job = (async () => {
      const base = `/api/features/${feature}`;
      const [css, js] = await Promise.all([text(`${base}/client.css`), text(`${base}/client.js`)]);
      const style = document.createElement("style");
      style.dataset.feature = feature;
      style.textContent = css;
      document.head.appendChild(style);
      const script = document.createElement("script");
      script.dataset.feature = feature;
      script.textContent = js;
      document.body.appendChild(script);
    })().catch(() => loaded.delete(feature));   // try again on the next sign-in or refresh
    loaded.set(feature, job);
  }

  function sync() {
    const a = auth();
    const list = (a && a.user && a.user.features) || [];
    list.forEach(load);
  }
  window.addEventListener("bluff:auth", sync);
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", sync); else sync();
})();
