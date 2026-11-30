// Slow-iCloud check: switching views stays quick, and photos moved to an
// album leave "Not in any album" at once, even while album checks run.
// QA_ALBUM_DELAY=0.4 QA_THUMB_DELAY=0.3 python qa/run_app.py --home H, then:
// node qa/slow_check.js <port> <expected.json> <shots dir>
const { chromium } = require("playwright");
const fs = require("fs");
const [port, expFile, shots] = process.argv.slice(2);
const E = JSON.parse(fs.readFileSync(expFile, "utf8"));
const results = [];
const ok = (n, c, d = "") => { results.push({ name: n, pass: !!c, detail: d }); console.log(`${c ? "PASS" : "FAIL"}  ${n}${d ? "  (" + d + ")" : ""}`); };
const w = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  const b = await chromium.launch();
  const pg = await b.newPage({ viewport: { width: 1320, height: 900 } });
  const errors = [];
  pg.on("pageerror", (e) => errors.push(String(e)));
  const count = async () => parseInt((await pg.innerText("#result-count")).replace(/[^0-9 ]/g, "").trim().split(" ")[0] || "0", 10);
  const tiles = async () => (await pg.$$("#grid .tile")).length;
  const waitTiles = async (max = 300) => { for (let i = 0; i < max && !(await tiles()); i++) await w(100); };
  const scanDone = async () => { for (let i = 0; i < 400 && !/items loaded/.test(await pg.innerText("#scan-status").catch(() => "")); i++) await w(200); };

  await pg.goto(`http://127.0.0.1:${port}/#t=qa`); await w(1000);
  if (await pg.isVisible("#screen-login")) {
    await pg.fill("#apple-id", "qa@example.com"); await pg.fill("#password", "pw");
    await pg.click("#login-form button[type=submit]"); await w(900);
    if (await pg.isVisible("#screen-2fa")) { await pg.fill("#code", "123456"); await pg.click("#code-form button[type=submit]"); }
  }
  await scanDone();

  // "Not in any album" is slow (every album is read). Switch to a small album straight away.
  await pg.click('#views button[data-view="no_album"]'); await w(300);
  const t0 = Date.now();
  await pg.selectOption("#album", "Family");
  await waitTiles(100);
  const ms = Date.now() - t0;
  ok("small album shows while 'Not in any album' is still being checked",
     (await tiles()) === E.family && (await count()) === E.family && /Family/.test(await pg.innerText("#view-title")),
     `${await tiles()} tiles, title ${await pg.innerText("#view-title")}, after ${ms} ms`);
  ok("and it shows quickly", ms < 4000, `${ms} ms`);

  await pg.click('#views button[data-view="no_album"]');
  await waitTiles(); await w(300);
  const before = await count();
  ok("Not in any album count", before === E.no_album, `${before} vs ${E.no_album}`);

  // Refresh (albums get re-checked in the background) and move 4 photos meanwhile.
  await pg.click("#rescan-btn"); await w(2000); await waitTiles();
  for (const t of (await pg.$$("#grid .tile")).slice(0, 4)) await t.click();
  await pg.click("#album-btn"); await w(300);
  ok("4 selected while the refresh runs", /4 selected/.test(await pg.innerText("#sel-count")), await pg.innerText("#sel-count"));
  await pg.selectOption("#alb-select", "Vacation 2022");
  await pg.click("#alb-go");
  for (let i = 0; i < 80 && !/Done/.test(await pg.innerText("#alb-msg")); i++) await w(200);
  await w(1500);
  ok("moved photos leave at once", (await count()) === before - 4, `${before} -> ${await count()}`);

  await scanDone(); await w(15000);  // let the background album check finish
  await pg.click('#views button[data-view="all"]'); await waitTiles(); await w(300);
  await pg.click('#views button[data-view="no_album"]'); await waitTiles(); await w(500);
  ok("they stay gone after the refresh and its album check", (await count()) === before - 4, String(await count()));
  await pg.screenshot({ path: `${shots}/slow-after.png` });
  ok("no JavaScript errors", errors.length === 0, errors.join(" | "));
  await b.close();
  process.exit(results.every((r) => r.pass) ? 0 : 1);
})().catch((e) => { console.error(e); process.exit(2); });
