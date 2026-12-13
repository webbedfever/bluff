// Run with: node --test frontend/tests/*.test.cjs
// The install banner's and tutorial's decisions, for every device / browser / install state combination.
const test = require("node:test");
const assert = require("node:assert/strict");
const { detectPlatform, decideBanner, tutorialFor, SNOOZE } = require("../js/install.js");

const UA = {
  iphoneSafari26: "Mozilla/5.0 (iPhone; CPU iPhone OS 18_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.0 Mobile/15E148 Safari/604.1",
  iphoneSafari17: "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1",
  iphoneChrome: "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) CriOS/126.0.6478.54 Mobile/15E148 Safari/604.1",
  iphoneFirefox: "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) FxiOS/127.0 Mobile/15E148 Safari/605.1.15",
  iphoneInstagram: "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 Instagram 330.0.0.0",
  ipadDesktopMode: "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15",
  androidChrome: "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36",
  androidSamsung: "Mozilla/5.0 (Linux; Android 14; SM-S921U) AppleWebKit/537.36 (KHTML, like Gecko) SamsungBrowser/26.0 Chrome/122.0.0.0 Mobile Safari/537.36",
  androidFirefox: "Mozilla/5.0 (Android 14; Mobile; rv:132.0) Gecko/132.0 Firefox/132.0",
  androidEdge: "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36 EdgA/131.0.0.0",
  desktopChrome: "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
  desktopSafari: "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Safari/605.1.15",
  desktopFirefox: "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:132.0) Gecko/20100101 Firefox/132.0",
};
const P = (ua, touch = 5) => detectPlatform({ userAgent: UA[ua], maxTouchPoints: ua.startsWith("desktop") ? 0 : touch });
const NOW = 1_800_000_000_000;
const base = { mobile: true, standalone: false, route: "home", installed: null, now: NOW, dismissedInstallAt: 0, dismissedOpenAt: 0 };

test("platform detection", () => {
  assert.deepEqual([P("iphoneSafari26").os, P("iphoneSafari26").browser, P("iphoneSafari26").safariMajor], ["ios", "safari", 26]);
  assert.equal(P("iphoneChrome").browser, "chrome");
  assert.equal(P("iphoneFirefox").browser, "firefox");
  assert.equal(P("iphoneInstagram").browser, "inapp");
  assert.deepEqual([P("ipadDesktopMode").os, P("ipadDesktopMode").device], ["ios", "tablet"]);   // iPad asking for the desktop site
  assert.deepEqual([P("androidChrome").os, P("androidChrome").browser, P("androidChrome").mobile], ["android", "chrome", true]);
  assert.equal(P("androidSamsung").browser, "samsung");
  assert.equal(P("androidFirefox").browser, "firefox");
  assert.equal(P("androidEdge").browser, "edge");
  for (const d of ["desktopChrome", "desktopSafari", "desktopFirefox"]) assert.equal(P(d).mobile, false, d);
});

test("banner: mobile browser, not installed -> Download", () => {
  assert.equal(decideBanner(base), "install");
  assert.equal(decideBanner({ ...base, installed: false }), "install");
});

test("banner: never on desktop, never in the installed app, never on the tutorial", () => {
  assert.equal(decideBanner({ ...base, mobile: false }), null);
  assert.equal(decideBanner({ ...base, mobile: false, installed: true }), null);
  assert.equal(decideBanner({ ...base, standalone: true }), null);
  assert.equal(decideBanner({ ...base, standalone: true, installed: true }), null);
  assert.equal(decideBanner({ ...base, route: "install" }), null);
});

test("banner: installed (reported by the browser) -> Open in Bluff", () => {
  assert.equal(decideBanner({ ...base, installed: true }), "open");
});

test("banner: after the app is removed the browser stops reporting it -> back to Download", () => {
  const before = decideBanner({ ...base, installed: true });
  const after = decideBanner({ ...base, installed: false });   // getInstalledRelatedApps() now returns []
  assert.deepEqual([before, after], ["open", "install"]);
  // Unknown (a browser that can't say) never shows "Open in Bluff": no false claim it's installed.
  assert.equal(decideBanner({ ...base, installed: null }), "install");
});

test("banner: dismissals are remembered, then expire", () => {
  assert.equal(decideBanner({ ...base, dismissedInstallAt: NOW - 1000 }), null);
  assert.equal(decideBanner({ ...base, dismissedInstallAt: NOW - SNOOZE.install - 1 }), "install");
  assert.equal(decideBanner({ ...base, installed: true, dismissedOpenAt: NOW - 1000 }), null);
  assert.equal(decideBanner({ ...base, installed: true, dismissedOpenAt: NOW - SNOOZE.open - 1 }), "open");
  // Dismissing Download doesn't hide Open in Bluff (a different question), and vice versa.
  assert.equal(decideBanner({ ...base, installed: true, dismissedInstallAt: NOW - 1000 }), "open");
  assert.equal(decideBanner({ ...base, installed: false, dismissedOpenAt: NOW - 1000 }), "install");
  // "I've already added it" (iPhone) hides Download for longer.
  assert.equal(decideBanner({ ...base, dismissedInstallAt: NOW - SNOOZE.install - 1, alreadyInstalledSaid: true }), null);
});

test("banner: a failed Open in Bluff isn't offered again this visit (no loop)", () => {
  assert.equal(decideBanner({ ...base, installed: true, openFailed: true }), null);
});

test("tutorial matches the device and browser", () => {
  const key = (ua, prompt = false) => tutorialFor(P(ua), prompt).key;
  assert.equal(key("iphoneSafari26"), "ios-safari-26");
  assert.equal(key("iphoneSafari17"), "ios-safari");
  assert.equal(key("iphoneChrome"), "ios-chrome");
  assert.equal(key("iphoneFirefox"), "ios-other");
  assert.equal(key("iphoneInstagram"), "inapp");
  assert.equal(key("androidChrome"), "android-chrome");
  assert.equal(key("androidSamsung"), "android-samsung");
  assert.equal(key("androidFirefox"), "android-firefox");
  assert.equal(key("androidEdge"), "android-other");
  assert.equal(key("desktopChrome"), "desktop");
  const text = (ua, prompt = false) => tutorialFor(P(ua), prompt).steps.map((s) => s[1]).join(" ");
  assert.match(text("iphoneSafari17"), /Share button \(a square with an arrow pointing up\)/);
  assert.match(text("iphoneSafari17"), /Add to Home Screen/);
  assert.match(text("iphoneSafari26"), /•••/);
  assert.match(text("iphoneSafari26"), /Open as Web App/);
  // Newer iPhones: Safari's menu button can be three dots or three lines; both are named, and step 1 shows both icons.
  assert.match(text("iphoneSafari26"), /three dots ••• or three lines ☰/);
  assert.equal(tutorialFor(P("iphoneSafari26"), false).steps[0][0], "dotsOrLines");
  assert.match(text("iphoneSafari17"), /three dots ••• or three lines ☰/);    // in case Safari hides its Share button
  assert.doesNotMatch(text("androidChrome"), /☰/);                           // Android steps unchanged
  assert.match(text("androidChrome"), /⋮/);
  assert.match(text("androidChrome"), /Install app/);
  assert.match(text("androidSamsung"), /≡/);
  assert.doesNotMatch(text("androidSamsung"), /⋮/);
  assert.doesNotMatch(text("iphoneSafari17"), /⋮|Install app/);
  for (const ua of Object.keys(UA)) assert.doesNotMatch(text(ua), /\bclick/i, ua);         // touch words: tap
  // The browser's own install prompt is offered where it exists.
  assert.equal(tutorialFor(P("androidChrome"), true).native, true);
  assert.equal(tutorialFor(P("androidChrome"), false).native, undefined);
  assert.equal(tutorialFor(P("iphoneSafari17"), true).native, undefined);                  // iPhone has none
});
