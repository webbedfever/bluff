// Run with: node --test frontend/tests/*.test.cjs
// The service worker's push handling: what a notification shows, and where tapping it goes.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const SCOPE = "https://bluffsports.app/";

function load({ windows = [] } = {}) {
  const handlers = {};
  const shown = [];
  const opened = [];
  const self = {
    location: new URL(SCOPE),
    registration: { scope: SCOPE, showNotification: async (title, options) => { shown.push({ title, options }); } },
    clients: {
      matchAll: async () => windows,
      openWindow: async (url) => { opened.push(url); },
      claim: async () => {},
    },
    addEventListener: (type, fn) => { handlers[type] = fn; },
    skipWaiting: async () => {},
  };
  const context = { self, URL, caches: { open: async () => ({}), keys: async () => [] }, fetch: async () => ({}), Request: function () {}, Promise, JSON, console };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "..", "sw.js"), "utf8"), context);
  const fire = async (type, event) => {
    let wait = Promise.resolve();
    handlers[type]({ ...event, waitUntil: (p) => { wait = p; } });
    await wait;
  };
  return { fire, shown, opened };
}

test("a push shows the announcement title, a short preview and the Bluff icon, tagged so repeats replace", async () => {
  const sw = load();
  const data = { title: "Playoff Groups are live", body: "Start a Group with friends.", url: "./#announcements/7", tag: "announcement-7" };
  await sw.fire("push", { data: { json: () => data, text: () => JSON.stringify(data) } });
  assert.equal(sw.shown.length, 1);
  const { title, options } = sw.shown[0];
  assert.equal(title, "Playoff Groups are live");
  assert.equal(options.body, "Start a Group with friends.");
  assert.equal(options.tag, "announcement-7");
  assert.equal(options.icon, SCOPE + "assets/icons/icon-192.png");
  assert.equal(options.data.url, SCOPE + "#announcements/7");
});

test("tapping opens Bluff at the announcement when Bluff isn't open", async () => {
  const sw = load();
  let closed = false;
  await sw.fire("notificationclick", { notification: { close: () => { closed = true; }, data: { url: SCOPE + "#announcements/7" } } });
  assert.equal(closed, true);
  assert.deepEqual(sw.opened, [SCOPE + "#announcements/7"]);
});

test("tapping focuses an open Bluff window and takes it to the announcement (no second window)", async () => {
  const visits = [];
  const win = { url: SCOPE + "#home", focus: async () => { visits.push("focus"); }, navigate: async (u) => { visits.push(u); } };
  const other = { url: "https://example.com/", focus: async () => { visits.push("wrong"); } };
  const sw = load({ windows: [other, win] });
  await sw.fire("notificationclick", { notification: { close() {}, data: { url: SCOPE + "#announcements/9" } } });
  assert.deepEqual(visits, ["focus", SCOPE + "#announcements/9"]);
  assert.deepEqual(sw.opened, []);
});

test("a push without data still shows something sensible", async () => {
  const sw = load();
  await sw.fire("push", { data: null });
  assert.equal(sw.shown[0].title, "Bluff");
  assert.equal(sw.shown[0].options.data.url, SCOPE + "#notifications");
});
