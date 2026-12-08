// The 2K Matchups photo list matches the folders: every listed file exists, every photo is listed once,
// folder names are the 30 team slugs, and each photo says which way the player faces.
const { test } = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const path = require("node:path");

const DIR = path.join(__dirname, "..", "assets", "2k-photos");
const LOGOS = path.join(__dirname, "..", "assets", "logos");
const manifest = JSON.parse(fs.readFileSync(path.join(DIR, "manifest.json"), "utf8"));

test("every team folder is a real team slug", () => {
  const slugs = fs.readdirSync(LOGOS).map((f) => f.replace(/\.svg$/, "")).sort();
  assert.equal(slugs.length, 30);
  const folders = fs.readdirSync(DIR).filter((f) => fs.statSync(path.join(DIR, f)).isDirectory()).sort();
  for (const f of folders) assert.ok(slugs.includes(f), `unknown team folder ${f}`);
  for (const t of Object.keys(manifest.teams)) assert.ok(slugs.includes(t), `unknown team in manifest ${t}`);
});

test("listed files exist, every photo is listed once, names are lowercase-hyphen", () => {
  const seen = new Set();
  for (const [team, list] of Object.entries(manifest.teams)) {
    for (const p of list) {
      assert.match(p.file, /^[a-z0-9]+(-[a-z0-9]+)*\.(webp|png)$/, p.file);
      assert.ok(fs.existsSync(path.join(DIR, team, p.file)), `${team}/${p.file} missing`);
      assert.ok(["left", "right", "front"].includes(p.faces), `${team}/${p.file} faces`);
      assert.ok(p.player && p.player.trim(), `${team}/${p.file} player name`);
      const key = `${team}/${p.file}`;
      assert.ok(!seen.has(key), `duplicate ${key}`);
      seen.add(key);
    }
    for (const f of fs.readdirSync(path.join(DIR, team))) {
      if (/\.(webp|png|jpe?g)$/i.test(f)) assert.ok(seen.has(`${team}/${f}`), `${team}/${f} is not in manifest.json`);
    }
  }
});
