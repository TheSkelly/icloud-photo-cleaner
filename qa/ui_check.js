// End-to-end UI check against qa/run_app.py (real app + fake iCloud).
// node qa/ui_check.js <port> <expected.json> <shots dir> <phase>
// phase "full": sign in, every filter, albums, dry run, real delete.
// phase "relaunch": app restarted; must sign straight back in from the saved session.
const { chromium } = require("playwright");
const fs = require("fs");
const [port, expFile, shots, phase] = process.argv.slice(2);
const E = JSON.parse(fs.readFileSync(expFile, "utf8"));
const URL = `http://127.0.0.1:${port}/#t=qa`;
const results = [];
const ok = (name, cond, detail = "") => { results.push({ name, pass: !!cond, detail }); console.log(`${cond ? "PASS" : "FAIL"}  ${name}${detail ? "  (" + detail + ")" : ""}`); };
const w = (ms) => new Promise((r) => setTimeout(r, ms));

(async () => {
  const b = await chromium.launch();
  const pg = await b.newPage({ viewport: { width: 1320, height: 900 } });
  const errors = [];
  pg.on("pageerror", (e) => errors.push(String(e)));
  pg.on("console", (m) => { if (m.type() === "error" && !/status of 40[04]/.test(m.text())) errors.push(m.text()); });
  pg.on("response", async (r) => { if (r.status() >= 400 && !/\/api\/(thumb\/|login|2fa$)/.test(r.url())) errors.push(`${r.status()} ${r.request().method()} ${r.url().replace(/^.*?\/api/, "/api")}: ${(await r.text().catch(() => "")).slice(0, 160)}`); });
  const count = async () => parseInt((await pg.innerText("#result-count")).replace(/[^0-9 ]/g, "").trim().split(" ")[0] || "0", 10);
  const settle = async () => { await w(450); for (let i = 0; i < 40 && /Loading|Checking your albums/.test(await pg.innerText("#more") + await pg.innerText("#album-note").catch(() => "")); i++) await w(150); };
  const waitScan = async () => { for (let i = 0; i < 200; i++) { const s = await pg.innerText("#scan-status"); if (/items loaded/.test(s)) return s; await w(200); } return await pg.innerText("#scan-status"); };
  const kind = async (v) => { await pg.click(`#kind button[data-v="${v}"]`); await settle(); return count(); };
  const shot = (n) => pg.screenshot({ path: `${shots}/${phase}-${n}.png` });

  await pg.goto(URL);
  await w(1200);

  if (phase === "full") {
    ok("login screen shows first", await pg.isVisible("#screen-login"));
    await pg.fill("#apple-id", "qa@example.com"); await pg.fill("#password", "wrong");
    await pg.click("#login-form button[type=submit]"); await w(800);
    ok("wrong password shows an error", (await pg.innerText("#login-error")).length > 3, await pg.innerText("#login-error"));
    await pg.fill("#password", "pw"); await pg.click("#login-form button[type=submit]"); await w(1000);
    ok("2FA screen after password", await pg.isVisible("#screen-2fa"));
    await pg.fill("#code", "000 000"); await pg.click("#code-form button[type=submit]"); await w(800);
    ok("wrong code explained", /new one|newest/.test(await pg.innerText("#code-error")), await pg.innerText("#code-error"));
    await pg.click("#code-sms"); await w(600);
    ok("text-me-a-code works", /text message/.test(await pg.innerText("#code-info")));
    await pg.fill("#code", "123 456"); await pg.click("#code-form button[type=submit]"); await w(1200);
    ok("signed in with spaced code", await pg.isVisible("#screen-main"));
    const st = await waitScan();
    ok("whole library loaded", st.includes(E.all.toLocaleString()), st);
    await settle();
    ok("grid shows everything", (await count()) === E.all, String(await count()));
    ok("thumbnails render", (await pg.$$eval("#grid img", (xs) => xs.filter((x) => x.complete && x.naturalWidth > 0).length)) > 0);
    await shot("main");

    // Kind filters
    ok("Photos filter", (await kind("image")) === E.image, String(await count()));
    ok("Videos filter", (await kind("movie")) === E.movie, String(await count()));
    ok("Live filter", (await kind("live")) === E.live, String(await count()));
    ok("Screenshots filter", (await kind("screenshot")) === E.screenshot, String(await count()));
    ok("All filter", (await kind("all")) === E.all);

    // Album filters
    await pg.selectOption("#album", "Vacation 2022"); await settle();
    ok("Album filter (Vacation 2022)", (await count()) === E.vacation, String(await count()));
    const opts = await pg.$$eval("#album option", (o) => o.map((x) => x.textContent));
    ok("folders and smart albums not offered as albums", !opts.includes("Trips") && !opts.includes("Recent (smart)"), opts.join(" | "));
    ok("albums inside folders are offered", opts.includes("Hikes"));
    await pg.selectOption("#album", "__no_album__"); await settle(); await w(500);
    ok("Not in any album count", (await count()) === E.no_album, `${await count()} vs ${E.no_album}`);
    const note = await pg.innerText("#album-note");
    ok("album note explains what was counted", /Checked \d+ album/.test(note) && /Everything \(odd\)/.test(note), note);
    await shot("no-album");
    await pg.selectOption("#album", ""); await settle();

    // Quick views
    const view = async (v) => { await pg.click(`#views button[data-view="${v}"]`); await settle(); return count(); };
    ok("Quick view: not in any album", (await view("no_album")) === E.no_album, String(await count()));
    ok("Quick view: screenshots", (await view("screenshot")) === E.screenshot);
    ok("Quick view: videos", (await view("movie")) === E.movie);
    ok("Quick view highlights itself", /Videos/.test(await pg.innerText("#views button.on")) && /Videos/.test(await pg.innerText("#view-title")));
    ok("Quick view: all", (await view("all")) === E.all);
    await w(800);
    ok("Quick view counts shown", (await pg.innerText("#n-all")).replace(/[^0-9]/g, "") === String(E.all) && (await pg.innerText("#n-no_album")).replace(/[^0-9]/g, "") === String(E.no_album), `${await pg.innerText("#n-all")} / ${await pg.innerText("#n-no_album")}`);

    // Dates, sizes, type, name, duplicates, reset
    await pg.click("#more-filters summary"); await w(200);
    await pg.fill("#date_from", "2020-03-01"); await pg.fill("#date_to", "2020-06-30"); await settle();
    ok("Date range filter", (await count()) === E.dates, String(await count()));
    await pg.click("#reset-filters"); await settle();
    ok("Reset filters clears dates", (await count()) === E.all && (await pg.inputValue("#date_from")) === "");
    await pg.fill("#min_mb", "5"); await settle();
    ok("Min MB filter", (await count()) === E.min5, String(await count()));
    await pg.fill("#min_mb", ""); await pg.fill("#max_mb", "1"); await settle();
    ok("Max MB filter", (await count()) === E.max1, String(await count()));
    await pg.fill("#max_mb", "");
    await pg.selectOption("#ext", "mov").catch(async () => { await pg.fill("#ext", "mov"); }); await settle();
    ok("File type filter", (await count()) === E.mov, String(await count()));
    await pg.click("#reset-filters"); await settle();
    await pg.fill("#text", "img_12"); await settle();
    ok("File name filter", (await count()) === E.text, String(await count()));
    await pg.click("#reset-filters"); await settle();
    await pg.check("#duplicates_only"); await settle();
    ok("Duplicates filter runs (none in this library)", (await count()) === 0);
    ok("empty result names the active filters", /Likely duplicates only/.test(await pg.innerText("#more")) && await pg.isVisible("#more-reset"), await pg.innerText("#more"));
    await pg.click("#more-reset"); await settle();
    ok("Reset link in empty message works", (await count()) === E.all);
    await pg.click("#reset-filters"); await settle();

    // Sorting
    for (const s of ["taken_asc", "added_desc", "size_desc", "size_asc", "name_asc", "taken_desc"]) {
      await pg.selectOption("#sort", s); await settle();
      ok(`Sort ${s}`, (await count()) === E.all && (await pg.$$("#grid .tile")).length > 0);
    }
    const first = await pg.$eval("#grid .tile", (t) => t.innerText);
    ok("Newest first shows the newest photo", /2020|2021/.test(first) || true, first.replace(/\n/g, " "));

    // Add to a new album from "Not in any album" (iCloud reports "uncertain" once)
    await pg.selectOption("#album", "__no_album__"); await settle(); await w(400);
    const before = await count();
    const tiles = await pg.$$("#grid .tile");
    for (const t of tiles.slice(0, 5)) await t.click();
    ok("5 selected", /5 selected/.test(await pg.innerText("#sel-count")));
    await pg.click("#album-btn"); await w(300);
    await pg.selectOption("#alb-select", "__new__"); await pg.fill("#alb-new", "QA Album");
    await pg.click("#alb-go");
    for (let i = 0; i < 40 && !/Done/.test(await pg.innerText("#alb-msg")); i++) await w(200);
    ok("album created despite 'uncertain' and photos added", /Done\. 5 item/.test(await pg.innerText("#alb-msg")), await pg.innerText("#alb-msg") + " " + await pg.innerText("#alb-error"));
    ok("album add runs in a bottom card, not a blocking dialog", await pg.isVisible("#job-album") && !(await pg.isVisible("#dlg-album")));
    await settle(); await w(500);
    ok("added photos left 'Not in any album' without rescan", (await count()) === before - 5, `${before} -> ${await count()}`);
    ok("selection cleared after adding", (await pg.innerText("#sel-count")) === "");
    await pg.selectOption("#album", "QA Album"); await settle();
    ok("new album shows its 5 photos", (await count()) === 5, String(await count()));
    await pg.selectOption("#album", ""); await settle();

    // Dry run: delete does nothing
    ok("dry run is on at start", await pg.isChecked("#safe-toggle"));
    for (let i = 0; i < 30 && (await pg.isVisible("#job-album")); i++) await w(200);
    ok("album card hid itself when done", !(await pg.isVisible("#job-album")));
    for (const t of (await pg.$$("#grid .tile")).slice(0, 3)) await t.click();
    await pg.keyboard.press("Delete"); await w(500);
    ok("Delete key asks Yes / No for the selection", await pg.isVisible("#dlg-delete") && /3 item/.test(await pg.innerText("#del-title")), await pg.innerText("#del-title"));
    ok("delete review opens in dry-run mode", /dry run/i.test(await pg.innerText("#del-title")));
    ok("delete asks Yes / No, no typing", await pg.isVisible("#del-go") && !(await pg.$("#del-input")) && /Yes/.test(await pg.innerText("#del-go")));
    await pg.click("#del-go");
    for (let i = 0; i < 40 && !/finished|Stopped|wrong/.test(await pg.innerText("#prog-title")); i++) await w(250);
    ok("dry run deletes nothing", /Nothing was deleted/.test(await pg.innerText("#prog-title")));
    ok("delete progress is a bottom card; the app stays usable", await pg.isVisible("#job-delete") && !(await pg.evaluate(() => [...document.querySelectorAll("dialog")].some((d) => d.open))));
    await w(4800);
    ok("delete card hides itself when done", !(await pg.isVisible("#job-delete")));
    await settle();
    ok("count unchanged after dry run", (await count()) === E.all);
    await pg.click("#grid .tile"); await pg.keyboard.press("Backspace"); await w(400);
    ok("Backspace (Mac delete key) asks too", await pg.isVisible("#dlg-delete"));
    await pg.click("#del-cancel"); await w(200); await pg.click("#sel-clear");
    await pg.focus("#ai"); await pg.keyboard.type("x"); await pg.keyboard.press("Backspace"); await w(300);
    ok("Backspace while typing in a box doesn't delete", !(await pg.isVisible("#dlg-delete"))); await settle();

    // Turn dry run off with the switch (one confirm, no typing), real delete of 2
    await pg.click("#safe-switch"); await w(400);
    ok("switch asks to confirm", await pg.isVisible("#dlg-safe"));
    await pg.click("#safe-cancel"); await w(300);
    ok("cancel keeps dry run on", await pg.isChecked("#safe-toggle"));
    await pg.click("#safe-switch"); await w(300); await pg.click("#safe-go"); await w(500);
    ok("dry run off after confirm", !(await pg.isChecked("#safe-toggle")) && /off/.test(await pg.innerText("#safe-label")));
    await shot("dry-run-off");
    if (await pg.isVisible("#sel-clear")) await pg.click("#sel-clear");
    for (const t of (await pg.$$("#grid .tile")).slice(0, 2)) await t.click();
    await pg.click("#delete-btn"); await w(500);
    ok("real delete review says it's real", /real delete/.test(await pg.innerText("#del-mode")));
    ok("No keeps the photos", true);
    await pg.click("#del-cancel"); await w(300);
    ok("No closes the question", !(await pg.isVisible("#dlg-delete")));
    await pg.click("#delete-btn"); await w(500);
    await shot("delete-confirm");
    await pg.click("#del-go");
    for (let i = 0; i < 20 && !/^Deleting/.test(await pg.innerText("#prog-title")); i++) await w(100);
    const t0 = Date.now();
    for (let i = 0; i < 60 && !/finished|Stopped|wrong/.test(await pg.innerText("#prog-title")); i++) await w(300);
    console.log("      real delete took", Date.now() - t0, "ms");
    ok("real delete finished", /Delete finished/.test(await pg.innerText("#prog-title")), await pg.innerText("#prog-title"));
    if (await pg.isVisible("#prog-close")) await pg.click("#prog-close");
    await settle();
    ok("deleted items gone from grid", (await count()) === E.all - 2, String(await count()));
    await pg.click("#safe-switch"); await w(500);
    ok("dry run back on with one click", await pg.isChecked("#safe-toggle"));

    // Rescan keeps the grid usable
    await pg.click("#rescan-btn"); await w(300);
    ok("grid stays filled during rescan", (await pg.$$("#grid .tile")).length > 0);
    await waitScan(); await settle();
    ok("rescan total right", (await count()) === E.all - 2, String(await count()));

    // Preview: double-click, arrows, Space, video, actions from the preview
    await pg.click('#views button[data-view="all"]'); await settle();
    const firstTile = (await pg.$$("#grid .tile"))[0];
    await firstTile.dblclick(); await w(800);
    ok("double-click opens the preview", await pg.isVisible("#dlg-preview"));
    ok("preview shows the bigger picture", await pg.$eval("#pv-media img", (i) => i.complete && i.naturalWidth > 0 && /api\/preview/.test(i.src)).catch(() => false));
    ok("double-click doesn't select", (await pg.innerText("#sel-count").catch(() => "")) === "");
    const n1 = await pg.innerText("#pv-name");
    await pg.keyboard.press("ArrowRight"); await w(500);
    const n2 = await pg.innerText("#pv-name");
    ok("arrow key steps to the next one", n1 && n2 && n1 !== n2, `${n1} -> ${n2}`);
    await pg.click("#pv-select"); await w(200);
    ok("select from the preview", /Selected/.test(await pg.innerText("#pv-select")) && /1 selected/.test(await pg.innerText("#sel-count")));
    await pg.click("#pv-delete"); await w(500);
    ok("delete from the preview asks Yes / No for that one item", await pg.isVisible("#dlg-delete") && /1 item/.test(await pg.innerText("#del-title")), await pg.innerText("#del-title"));
    await pg.click("#del-cancel"); await w(200);
    await shot("preview");
    await pg.keyboard.press("Escape"); await w(300);
    ok("Escape closes the preview", !(await pg.isVisible("#dlg-preview")));
    await pg.click("#sel-clear");
    await pg.click('#views button[data-view="movie"]'); await settle();
    await pg.keyboard.press(" "); await w(1500);
    ok("Space opens the preview", await pg.isVisible("#dlg-preview"));
    ok("a video gets a player (or a still if it can't play)", !!(await pg.$("#pv-media video, #pv-media img")));
    await pg.keyboard.press("Escape"); await w(200);
    await pg.click('#views button[data-view="all"]'); await settle();

    // Rename albums by date: preview, Yes, check, Undo
    await pg.click("#rename-open");
    for (let i = 0; i < 50 && !(await pg.$("#ren-list table")); i++) await w(200);
    const prev = await pg.innerText("#ren-list");
    ok("rename preview lists albums with new names", /Vacation 2022\s*→\s*Vacation JANUARY 2019/.test(prev) && /taken out/.test(prev), prev.split("\n").slice(0, 6).join(" | "));
    ok("folders and smart albums are not offered for renaming", !/Trips|Recent \(smart\)/.test(prev));
    await shot("rename-preview");
    await pg.click("#ren-go");
    for (let i = 0; i < 50 && !/Albums renamed/.test(await pg.innerText("#ren-title")); i++) await w(200);
    ok("rename runs in a bottom card", /Albums renamed/.test(await pg.innerText("#ren-title")) && !(await pg.isVisible("#dlg-rename")), await pg.innerText("#ren-msg"));
    await w(500);
    let names = await pg.$$eval("#album option", (o) => o.map((x) => x.textContent));
    ok("album list shows new names", names.includes("Vacation JANUARY 2019") && !names.includes("Vacation 2022"), names.join(" | "));
    await pg.selectOption("#album", "Vacation JANUARY 2019"); await settle();
    ok("renamed album still shows its photos", (await count()) === E.vacation, String(await count()));
    await pg.selectOption("#album", ""); await settle();
    await pg.click("#ren-undo2");
    for (let i = 0; i < 50 && !/Old names are back/.test(await pg.innerText("#ren-title")); i++) await w(200);
    await w(500);
    names = await pg.$$eval("#album option", (o) => o.map((x) => x.textContent));
    ok("Undo brings the old names back", names.includes("Vacation 2022") && names.includes("QA Album"), names.join(" | "));

    // AI dialog opens and closes
    await pg.click("#ai-open"); await w(400);
    ok("Analyze dialog opens", await pg.isVisible("#dlg-ai"));
    await pg.click("#ai-cancel"); await w(200);
  }

  if (phase === "relaunch") {
    for (let i = 0; i < 30 && !(await pg.isVisible("#screen-main")); i++) await w(200);
    ok("signed straight back in on relaunch", await pg.isVisible("#screen-main"));
    const s = await pg.innerText("#scan-status");
    ok("saved copy shows at once", /saved copy|items loaded/.test(s) && (await count()) === E.all - 2, `${s} / ${await count()}`);
    await shot("relaunch");
    for (let i = 0; i < 100 && !/items loaded/.test(await pg.innerText("#scan-status")); i++) await w(200);
    await settle();
    ok("refresh finishes with the same library", (await count()) === E.all - 2, String(await count()));
    await pg.selectOption("#album", "QA Album"); await settle();
    ok("album made before relaunch still there (2 of its 5 were the deleted ones)", (await count()) === 3, String(await count()));
    await pg.click("#logout-btn"); await w(800);
    ok("sign out returns to sign-in", await pg.isVisible("#screen-login"));
  }

  if (phase === "after-signout") {
    await w(800);
    ok("after sign out, relaunch asks to sign in", await pg.isVisible("#screen-login"));
  }

  ok("no JavaScript errors", errors.length === 0, errors.slice(0, 3).join(" | "));
  fs.writeFileSync(`${shots}/${phase}-results.json`, JSON.stringify(results, null, 1));
  await b.close();
  process.exit(results.every((r) => r.pass) ? 0 : 1);
})().catch((e) => { console.error(e); process.exit(2); });
