"use strict";

// The launcher opens http://127.0.0.1:PORT/#t=TOKEN. Keep the token in
// memory and tidy the address bar.
const TOKEN = (() => {
  const m = location.hash.match(/t=([\w-]+)/);
  if (m) { try { sessionStorage.setItem("t", m[1]); } catch {} history.replaceState(null, "", "/"); return m[1]; }
  try { return sessionStorage.getItem("t") || ""; } catch { return ""; }
})();

const $ = (id) => document.getElementById(id);
const PAGE = 200;
const S = {
  state: null, filters: {}, sort: "taken_desc", offset: 0, total: 0,
  loading: false, selected: new Set(), order: [], lastClicked: null,
  sizes: new Map(), meta: new Map(), plan: null, pollTimer: null, lastLoaded: -1,
};

async function api(path, opts = {}) {
  const res = await fetch(path, {
    method: opts.method || (opts.body ? "POST" : "GET"),
    headers: { "Content-Type": "application/json", "X-App-Token": TOKEN },
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `Error ${res.status}`);
  return data;
}

const fmtSize = (b) => {
  if (!b) return "0 B";
  const u = ["B", "KB", "MB", "GB", "TB"]; let i = 0;
  while (b >= 1000 && i < u.length - 1) { b /= 1000; i++; }
  return `${b.toFixed(b < 10 && i ? 1 : 0)} ${u[i]}`;
};
const fmtDate = (iso) => iso ? new Date(iso).toLocaleDateString() : "";
const show = (id) => ["screen-login", "screen-2fa", "screen-main"].forEach((s) => $(s).hidden = s !== id);
const err = (el, msg) => { el.textContent = msg || ""; el.hidden = !msg; };

// ---------- state & screens ----------
async function refreshState() {
  const st = await api("/api/state");
  S.state = st;
  if (st.needs_2fa) return show("screen-2fa");
  if (st.resuming) {
    show("screen-login"); err($("login-error"));
    $("resume-note").hidden = false;
    setTimeout(() => afterSignIn().catch(() => {}), 800);
    return st;
  }
  $("resume-note").hidden = true;
  if (!st.signed_in) {
    if (st.remembered_id && !$("apple-id").value) $("apple-id").value = st.remembered_id;
    return show("screen-login");
  }
  show("screen-main");
  $("account").textContent = st.mode === "demo" ? "Demo library" : st.apple_id;
  $("safe-toggle").checked = !!st.safe_mode;
  $("safe-switch").className = "switch " + (st.safe_mode ? "safe" : "live");
  $("safe-label").textContent = st.safe_mode ? "Dry run: on" : "Dry run: off, deletes are real";
  const sc = st.scan || {};
  $("scan-status").textContent =
    sc.state === "scanning" && sc.from_cache ? `${sc.loaded.toLocaleString()} items (saved copy). Checking iCloud for changes… ${sc.fetched.toLocaleString()}${sc.total ? " of " + sc.total.toLocaleString() : ""}` :
    sc.state === "scanning" ? `Loading library… ${sc.loaded.toLocaleString()}${sc.total ? " of " + sc.total.toLocaleString() : ""}` :
    sc.state === "error" ? `Loading failed: ${sc.error}` :
    sc.state === "done" ? `${sc.loaded.toLocaleString()} items loaded` : "";
  const scanning = sc.state === "scanning";
  $("scan-bar-wrap").hidden = !scanning;
  if (scanning) {
    const got = sc.from_cache ? sc.fetched : sc.loaded;
    $("scan-bar").style.width = sc.total ? `${Math.min(100, (100 * got) / sc.total)}%` : "8%";
  }
  return st;
}

async function poll() {
  clearTimeout(S.pollTimer);
  try {
    const st = await refreshState();
    if (st && st.signed_in) {
      const sc = st.scan;
      const finished = S.lastScanState === "scanning" && sc && sc.state !== "scanning";
      if (finished || (S.lastScanState == null && sc && sc.state === "done")) refreshCounts();
      if (sc && (finished || (sc.loaded !== S.lastLoaded && (sc.state !== "scanning" || sc.loaded - S.lastLoaded >= 500 || S.lastLoaded < 0)))) {
        S.lastLoaded = sc.loaded;
        reload(true);
      }
      S.lastScanState = sc ? sc.state : null;
      if (sc && sc.state === "scanning") S.pollTimer = setTimeout(poll, 1500);
    }
  } catch (e) { console.error(e); }
}

// ---------- sign in ----------
$("login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  err($("login-error"));
  const btn = e.submitter; btn.disabled = true; btn.textContent = "Signing in…";
  try {
    await api("/api/login", { body: { apple_id: $("apple-id").value, password: $("password").value } });
    $("password").value = "";
    await afterSignIn();
  } catch (ex) { err($("login-error"), ex.message); }
  finally { btn.disabled = false; btn.textContent = "Sign in to iCloud"; }
});
$("demo-btn").onclick = async () => { await api("/api/demo", { body: {} }); await afterSignIn(); };
$("code-form").addEventListener("submit", async (e) => {
  e.preventDefault(); err($("code-error"));
  err($("code-info"));
  const btn = e.submitter || $("code-form").querySelector("button");
  btn.disabled = true;
  try { await api("/api/2fa", { body: { code: $("code").value } }); $("code").value = ""; await afterSignIn(); }
  catch (ex) { $("code").value = ""; err($("code-error"), ex.message); }
  finally { btn.disabled = false; }
});
async function resendCode(sms) {
  err($("code-error")); err($("code-info"));
  try {
    await api("/api/2fa/resend", { body: { sms } });
    err($("code-info"), sms ? "A code is on its way by text message. Enter it above."
                            : "Apple is sending a new code to your devices. Enter the newest one.");
  } catch (ex) { err($("code-error"), ex.message); }
}
$("code-resend").onclick = () => resendCode(false);
$("code-sms").onclick = () => resendCode(true);
$("logout-btn").onclick = async () => { await api("/api/logout", { body: {} }); S.selected.clear(); S.lastLoaded = -1; refreshState(); };
$("rescan-btn").onclick = async () => { await api("/api/scan", { body: {} }); S.selected.clear(); S.lastLoaded = -1; updateSel(); poll(); };

async function afterSignIn() {
  const st = await refreshState();
  if (!st || !st.signed_in) return;
  S.lastLoaded = -1;
  await loadAlbums();
  refreshAI();
  poll();
}

let ALBUMS = [];
async function loadAlbums() {
  try {
    const { albums } = await api("/api/albums");
    ALBUMS = albums;
    const cur = $("album").value;
    $("album").innerHTML = '<option value="">Whole library</option>' +
      '<option value="__no_album__">Not in any album</option>' +
      albums.map((a) => `<option>${escapeHtml(a)}</option>`).join("");
    $("album").value = cur;
  } catch (e) { console.warn(e); }
}

function escapeHtml(s) { return s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }

// ---------- filters ----------
const FIELDS = ["ai", "album", "date_from", "date_to", "min_mb", "max_mb", "ext", "text"];
function readFilters() {
  const f = { kind: document.querySelector("#kind .on").dataset.v };
  FIELDS.forEach((k) => { const v = $(k).value; if (v) f[k] = v; });
  if ($("duplicates_only").checked) f.duplicates_only = "1";
  S.filters = f; S.sort = $("sort").value;
}
document.querySelectorAll("#kind button").forEach((b) => b.onclick = () => {
  document.querySelectorAll("#kind button").forEach((x) => x.classList.toggle("on", x === b));
  reload();
});
let debounce;
[...FIELDS, "sort", "duplicates_only"].forEach((k) => {
  $(k).addEventListener("input", () => { clearTimeout(debounce); debounce = setTimeout(reload, 300); });
});
function clearFilters() {
  FIELDS.forEach((k) => $(k).value = ""); $("duplicates_only").checked = false;
  document.querySelectorAll("#kind button").forEach((x) => x.classList.toggle("on", x.dataset.v === "all"));
}
$("reset-filters").onclick = () => { clearFilters(); $("sort").value = "taken_desc"; reload(); };

// Quick views: one click sets up a common clean-up filter.
const VIEWS = {
  all: { title: "All items", f: {} },
  no_album: { title: "Not in any album", f: { album: "__no_album__" } },
  screenshot: { title: "Screenshots", f: { kind: "screenshot" } },
  movie: { title: "Videos", f: { kind: "movie" } },
  saved: { title: "Saved from apps", f: { kind: "saved" } },
  dups: { title: "Likely duplicates", f: { duplicates_only: "1" } },
  large: { title: "Large files", f: { min_mb: "25" } },
};
function applyView(name) {
  clearFilters();
  const f = VIEWS[name].f;
  Object.entries(f).forEach(([k, v]) => {
    if (k === "kind") document.querySelectorAll("#kind button").forEach((x) => x.classList.toggle("on", x.dataset.v === v));
    else if (k === "duplicates_only") $("duplicates_only").checked = true;
    else $(k).value = v;
  });
  reload();
}
document.querySelectorAll("#views button").forEach((b) => b.onclick = () => applyView(b.dataset.view));
function currentView() {
  const f = { ...S.filters }; if (f.kind === "all") delete f.kind;
  const same = (a, b) => { const ka = Object.keys(a), kb = Object.keys(b); return ka.length === kb.length && ka.every((k) => a[k] === b[k]); };
  return Object.keys(VIEWS).find((n) => same(f, VIEWS[n].f)) || null;
}
function paintView() {
  const v = currentView();
  document.querySelectorAll("#views button").forEach((b) => b.classList.toggle("on", b.dataset.view === v));
  const f = S.filters;
  $("view-title").textContent = v ? VIEWS[v].title
    : f.ai ? `“${f.ai}”`
    : f.album && f.album !== "__no_album__" ? f.album
    : "Filtered";
  const advanced = ["date_from", "date_to", "min_mb", "max_mb", "ext", "text"].some((k) => f[k]) && v !== "large";
  if (advanced) $("more-filters").open = true;
}
async function refreshCounts() {
  for (const [name, v] of Object.entries(VIEWS)) {
    try {
      const q = new URLSearchParams({ kind: "all", ...v.f, offset: 0, limit: 1 });
      const d = await api("/api/items?" + q);
      $("n-" + name).textContent = d.total.toLocaleString();
    } catch { $("n-" + name).textContent = ""; }
  }
}

// "Not in any album": show which albums were counted, so surprises are visible.
async function showAlbumNote() {
  const note = $("album-note");
  if ($("album").value !== "__no_album__") { note.hidden = true; return; }
  note.hidden = false; note.textContent = "Checking your albums…";
  try {
    const r = await api("/api/albums/report");
    const used = r.albums.filter((a) => !a.skipped);
    const skipped = r.albums.filter((a) => a.skipped);
    let html = `Checked ${used.length} album${used.length === 1 ? "" : "s"}. ${r.in_any.toLocaleString()} of ${r.library.toLocaleString()} photos are in at least one.`;
    if (skipped.length) html += ` Ignored ${skipped.map((a) => "“" + escapeHtml(a.name) + "”").join(", ")} because ${skipped.length === 1 ? "it holds" : "they hold"} almost your whole library.`;
    html += ` <a href="#" id="album-note-more">Details</a><ul id="album-note-list" hidden>` +
      r.albums.map((a) => `<li>${escapeHtml(a.name)}: ${a.photos.toLocaleString()}${a.skipped ? " (ignored)" : ""}</li>`).join("") + "</ul>";
    note.innerHTML = html;
    $("album-note-more").onclick = (e) => { e.preventDefault(); $("album-note-list").hidden = !$("album-note-list").hidden; };
  } catch (e) { note.textContent = e.message; }
}

// ---------- grid ----------
async function reload(keepScroll = false) {
  readFilters();
  if (S.noteFor !== S.filters.album) { S.noteFor = S.filters.album; showAlbumNote(); }
  paintView();
  S.offset = 0; S.order = [];
  S.gen = (S.gen || 0) + 1;  // any answer for the previous view is now stale
  S.loading = false;
  if (!keepScroll) window.scrollTo(0, 0);
  // Stop thumbnails of the old view still downloading, so they don't hold up
  // the new view.
  $("grid").querySelectorAll("img").forEach((img) => { img.src = ""; });
  $("grid").innerHTML = "";
  await loadMore();
}

async function loadMore() {
  if (S.loading) return;
  const gen = S.gen;
  S.loading = true;
  if (!S.offset) $("more").textContent = "Loading…";
  try {
    const q = new URLSearchParams({ ...S.filters, sort: S.sort, offset: S.offset, limit: PAGE });
    const data = await api("/api/items?" + q);
    if (gen !== S.gen) return;  // the view changed while this was loading
    S.total = data.total;
    $("result-count").textContent = `${data.total.toLocaleString()} items, ${fmtSize(data.total_size)}`;
    const frag = document.createDocumentFragment();
    data.items.forEach((it) => { frag.appendChild(tile(it)); S.order.push(it.id); S.sizes.set(it.id, it.size); S.meta.set(it.id, it); });
    $("grid").appendChild(frag);
    S.offset += data.items.length;
    if (S.offset < S.total) $("more").textContent = "Scroll for more…";
    else if (S.total) $("more").textContent = "";
    else {
      // Say exactly which filters are on, so an empty grid is never a mystery.
      const names = { ai: "AI search", album: "Album", date_from: "Taken from", date_to: "Taken to", min_mb: "Min MB", max_mb: "Max MB", ext: "File type", text: "File name" };
      const on = Object.entries(S.filters).filter(([k]) => k !== "kind" || S.filters.kind !== "all")
        .map(([k, v]) => k === "duplicates_only" ? "Likely duplicates only" : k === "kind" ? `Show: ${v}` :
          `${names[k] || k}: ${k === "album" && v === "__no_album__" ? "Not in any album" : v}`);
      $("more").innerHTML = `Nothing matches these filters.` + (on.length ? `<br><span class="small">${on.map(escapeHtml).join(" · ")}</span> <a href="#" id="more-reset">Reset filters</a>` : "");
      const r = $("more-reset"); if (r) r.onclick = (e) => { e.preventDefault(); $("reset-filters").click(); };
    }
  } catch (e) { if (gen === S.gen) $("more").textContent = e.message; }
  finally { if (gen === S.gen) S.loading = false; }
}

function tile(it) {
  const el = document.createElement("div");
  el.className = "tile" + (S.selected.has(it.id) ? " sel" : "");
  el.dataset.id = it.id;
  const tags = [];
  if (it.kind === "movie") tags.push("VIDEO");
  if (it.live) tags.push("LIVE");
  if (it.dup_count) tags.push(`×${it.dup_count}`);
  el.innerHTML = `<img loading="lazy" alt="" src="/api/thumb/${encodeURIComponent(it.id)}?t=${TOKEN}">
    <div class="tags">${tags.map((t) => `<span>${t}</span>`).join("")}</div>
    ${it.caption ? `<div class="cap">${escapeHtml(it.caption)}</div>` : ""}
    <div class="tick"></div>
    <button class="zoom" title="Preview" aria-label="Preview">⤢</button>
    <div class="meta"><span>${fmtDate(it.taken)}</span><span>${fmtSize(it.size)}</span></div>`;
  el.title = (it.caption ? it.caption + "\n" : "") + `${it.filename}\n${new Date(it.taken).toLocaleString()}\n${it.width || "?"}×${it.height || "?"}, ${fmtSize(it.size)}`;
  el.onclick = (e) => {
    if (e.target.closest(".zoom")) { e.stopPropagation(); return openPreview(it.id); }
    if (e.detail === 2) { toggle(it.id, false); return openPreview(it.id); }  // double-click: undo the first click's toggle, then preview
    toggle(it.id, e.shiftKey);
  };
  return el;
}

function toggle(id, range) {
  if (range && S.lastClicked) {
    const a = S.order.indexOf(S.lastClicked), b = S.order.indexOf(id);
    if (a >= 0 && b >= 0) {
      const [lo, hi] = a < b ? [a, b] : [b, a];
      S.order.slice(lo, hi + 1).forEach((x) => S.selected.add(x));
    }
  } else if (S.selected.has(id)) S.selected.delete(id);
  else S.selected.add(id);
  S.lastClicked = id;
  paintSel();
}

function paintSel() {
  document.querySelectorAll(".tile").forEach((t) => t.classList.toggle("sel", S.selected.has(t.dataset.id)));
  updateSel();
}
function updateSel() {
  const n = S.selected.size;
  $("sel-count").textContent = n ? `${n.toLocaleString()} selected` : "";
  let bytes = 0; S.selected.forEach((i) => { bytes += S.sizes.get(i) || 0; });
  $("sel-size").textContent = n ? fmtSize(bytes) : "";
  $("actionbar").hidden = n === 0;
  $("delete-btn").disabled = n === 0;
  $("album-btn").disabled = n === 0;
}

window.addEventListener("scroll", () => {
  if (window.innerHeight + window.scrollY > document.body.offsetHeight - 800 && S.offset < S.total) loadMore();
});

$("sel-all").onclick = async () => {
  const { ids } = await api("/api/select", { body: { filters: S.filters } });
  ids.forEach((i) => S.selected.add(i)); paintSel();
};
$("sel-dups").onclick = async () => {
  const { ids } = await api("/api/select-duplicates", { body: {} });
  if (!ids.length) return alertBox("No likely duplicates found.");
  ids.forEach((i) => S.selected.add(i)); paintSel();
};
$("sel-clear").onclick = () => { S.selected.clear(); paintSel(); };

function alertBox(msg) {
  const t = $("toast"); t.textContent = msg; t.hidden = false;
  clearTimeout(alertBox.timer); alertBox.timer = setTimeout(() => { t.hidden = true; }, 3500);
}

// ---------- delete flow ----------
$("delete-btn").onclick = () => startDelete([...S.selected]);
async function startDelete(ids) {
  try {
    const plan = await api("/api/delete/plan", { body: { ids } });
    S.deleteIds = ids;
    S.plan = plan;
    const s = plan.summary;
    const n = s.count.toLocaleString(), items = s.count === 1 ? "item" : "items";
    $("del-title").textContent = plan.dry_run ? `Try deleting ${n} ${items}? (dry run)` : `Delete ${n} ${items}?`;
    $("del-mode").innerHTML = plan.dry_run
      ? `<div class="mode dry"><b>Dry run is on.</b> Nothing will be deleted. You'll see what would have been.</div>`
      : `<div class="mode real"><b>This is a real delete.</b> They go to Recently Deleted in iCloud, where Apple keeps them for about 30 days, and disappear from all your devices.</div>`;
    $("del-sample").innerHTML = plan.sample.map((it) =>
      `<img loading="lazy" title="${escapeHtml(it.filename)}" src="/api/thumb/${encodeURIComponent(it.id)}?t=${TOKEN}">`).join("") +
      (s.count > plan.sample.length ? `<div class="muted small">+${(s.count - plan.sample.length).toLocaleString()} more</div>` : "");
    $("del-summary").innerHTML = `
      <li>${s.photos.toLocaleString()} photos and ${s.videos.toLocaleString()} videos, <b>${fmtSize(s.total_size)}</b></li>
      <li>Taken between ${fmtDate(s.oldest)} and ${fmtDate(s.newest)}</li>
      ${s.missing ? `<li class="error">${s.missing} selected items are no longer in the library and will be skipped</li>` : ""}`;
    err($("del-error"));
    $("del-go").disabled = false;
    $("del-go").textContent = plan.dry_run ? "Yes, do a dry run" : `Yes, delete ${n}`;
    $("dlg-delete").showModal();
    $("del-cancel").focus();  // the safe choice is the default
  } catch (e) { alertBox(e.message); }
}
$("del-cancel").onclick = () => $("dlg-delete").close();
$("del-go").onclick = async () => {
  $("del-go").disabled = true;
  try {
    // The server still requires the plan's confirmation phrase; answering Yes supplies it.
    const job = await api("/api/delete/execute", { body: { plan_id: S.plan.plan_id, phrase: S.plan.phrase } });
    $("dlg-delete").close();
    // It runs in the background: free the selection so you can keep working.
    if (!job.dry_run) { (S.deleteIds || []).forEach((i) => S.selected.delete(i)); paintSel(); }
    if ($("dlg-preview").open && !job.dry_run) $("dlg-preview").close();
    openProgress(job);
  } catch (e) { err($("del-error"), e.message); $("del-go").disabled = false; }
};

// Delete progress sits in a small card at the bottom; the app stays usable.
function openProgress(job) {
  clearTimeout(S.delHide);
  $("prog-title").textContent = job.dry_run ? "Dry run…" : "Deleting…";
  $("prog-close").hidden = true; $("prog-stop").hidden = false;
  $("prog-log").textContent = job.log; $("prog-log").title = job.log;
  $("prog-bar").value = 0; $("prog-text").textContent = "";
  $("job-delete").hidden = false;
  tickProgress();
}
async function tickProgress() {
  let st;
  try { st = await refreshState(); } catch { return setTimeout(tickProgress, 1500); }
  const j = st.job; if (!j) return;
  $("prog-bar").max = j.total || 1; $("prog-bar").value = j.done;
  const verb = j.dry_run ? "checked" : "deleted";
  $("prog-text").textContent = `${j.done.toLocaleString()} of ${j.total.toLocaleString()} ${verb}` + (j.failed ? `, ${j.failed} failed` : "");
  if (j.state === "running") return setTimeout(tickProgress, 700);
  $("prog-title").textContent =
    j.state === "done" ? (j.dry_run ? "Dry run finished. Nothing was deleted." : "Delete finished") :
    j.state === "cancelled" ? "Stopped" : `Something went wrong: ${j.error}`;
  $("prog-stop").hidden = true; $("prog-close").hidden = false;
  if (!j.dry_run) { reload(true); refreshCounts(); }
  // Finished cleanly (or stopped by you): the card goes away by itself. Problems stay until you close them.
  if ((j.state === "done" && !j.failed) || j.state === "cancelled") S.delHide = setTimeout(() => { $("job-delete").hidden = true; }, 4000);
}
$("prog-stop").onclick = () => api("/api/delete/cancel", { body: {} });
$("prog-close").onclick = () => { $("job-delete").hidden = true; };

// ---------- safe mode ----------
$("safe-toggle").onchange = async (e) => {
  if (e.target.checked) { await api("/api/safe-mode", { body: { enabled: true } }); return refreshState(); }
  e.target.checked = true;  // stays on until confirmed
  err($("safe-error")); $("dlg-safe").showModal();
};
$("safe-cancel").onclick = () => $("dlg-safe").close();
$("safe-go").onclick = async () => {
  try { await api("/api/safe-mode", { body: { enabled: false } }); $("dlg-safe").close(); refreshState(); }
  catch (e) { err($("safe-error"), e.message); }
};

// ---------- albums ----------
const NEW_ALBUM = "__new__";
const SMART = ["Favorites", "Screenshots", "Videos", "Live", "Panoramas", "Bursts", "Slo-mo", "Time-lapse"];
$("album-btn").onclick = () => openAlbumDialog([...S.selected]);
function openAlbumDialog(ids) {
  S.albumIds = ids;
  $("alb-count").textContent = `${ids.length.toLocaleString()} item${ids.length === 1 ? "" : "s"}`;
  const mine = ALBUMS.filter((a) => !SMART.includes(a));
  $("alb-select").innerHTML = `<option value="${NEW_ALBUM}">+ New album…</option>` +
    mine.map((a) => `<option>${escapeHtml(a)}</option>`).join("");
  $("alb-select").value = mine.length ? mine[0] : NEW_ALBUM;
  $("alb-new-wrap").hidden = $("alb-select").value !== NEW_ALBUM;
  $("alb-new").value = ""; err($("alb-error"));
  $("alb-go").disabled = false;
  $("dlg-album").showModal();
}
$("alb-select").onchange = () => { $("alb-new-wrap").hidden = $("alb-select").value !== NEW_ALBUM; };
$("alb-cancel").onclick = () => $("dlg-album").close();
$("alb-go").onclick = async () => {
  err($("alb-error"));
  try {
    let name = $("alb-select").value;
    if (name === NEW_ALBUM) {
      name = $("alb-new").value.trim();
      if (!name) return err($("alb-error"), "Give the new album a name.");
      await api("/api/albums/create", { body: { name } });
      await loadAlbums();
    }
    $("alb-go").disabled = true;
    const ids = S.albumIds || [...S.selected];
    await api("/api/albums/add", { body: { album: name, ids } });
    // Runs in the background with progress at the bottom; keep browsing.
    $("dlg-album").close();
    ids.forEach((i) => S.selected.delete(i)); paintSel();
    clearTimeout(S.albHide);
    $("alb-title").textContent = `Adding to “${name}”…`;
    $("alb-msg").textContent = ""; $("alb-bar").value = 0; $("alb-dismiss").hidden = true;
    $("job-album").hidden = false;
    tickAlbum();
  } catch (e) { err($("alb-error"), e.message); $("alb-go").disabled = false; }
};
$("alb-dismiss").onclick = () => { $("job-album").hidden = true; };
async function tickAlbum() {
  let job;
  try { ({ job } = await api("/api/albums/job")); } catch { return setTimeout(tickAlbum, 1500); }
  if (!job) return;
  $("alb-bar").max = job.total || 1; $("alb-bar").value = job.done;
  $("alb-msg").textContent = `${job.done.toLocaleString()} of ${job.total.toLocaleString()}` + (job.failed ? `, ${job.failed} failed` : "");
  if (job.state === "running") return setTimeout(tickAlbum, 600);
  if (job.state === "done") {
    const n = job.done - job.failed;
    $("alb-title").textContent = `Added to “${job.album}”`;
    $("alb-msg").textContent = `Done. ${n.toLocaleString()} item${n === 1 ? " is" : "s are"} in “${job.album}”.` + (job.failed ? ` ${job.failed} couldn't be added.` : "");
    // Photos just added drop out of "Not in any album" (and show up in that album) right away.
    S.noteFor = null;  // refresh the album counts too
    reload(true); refreshCounts();
    if (!job.failed) S.albHide = setTimeout(() => { $("job-album").hidden = true; }, 4000);
    else $("alb-dismiss").hidden = false;
  } else {
    $("alb-title").textContent = "Couldn't add to the album";
    $("alb-msg").textContent = job.error || "Something went wrong.";
    $("alb-dismiss").hidden = false;
  }
}

// ---------- preview ----------
const PV = { id: null };
function openPreview(id) {
  PV.id = id;
  if (!$("dlg-preview").open) $("dlg-preview").showModal();
  showPreview();
}
function showPreview() {
  const id = PV.id, it = S.meta.get(id) || {};
  const i = S.order.indexOf(id);
  $("pv-prev").disabled = i <= 0;
  $("pv-next").disabled = i < 0 || (i >= S.order.length - 1 && S.offset >= S.total);
  $("pv-name").textContent = it.filename || "";
  $("pv-info").textContent = [it.taken ? new Date(it.taken).toLocaleString() : "", it.width ? `${it.width}×${it.height}` : "", fmtSize(it.size || 0), i >= 0 ? `${i + 1} of ${S.total.toLocaleString()}` : ""].filter(Boolean).join(" · ");
  $("pv-caption").textContent = it.caption || "";
  paintPreviewSel();
  const thumb = `/api/thumb/${encodeURIComponent(id)}?t=${TOKEN}`;
  const full = `/api/preview/${encodeURIComponent(id)}?t=${TOKEN}`;
  const box = $("pv-media");
  box.querySelectorAll("video").forEach((v) => { v.pause(); v.removeAttribute("src"); v.load(); });
  if (it.kind === "movie") {
    box.innerHTML = `<video controls autoplay playsinline poster="${thumb}"></video><span class="pv-loading">Loading video…</span>`;
    const v = box.querySelector("video");
    v.onloadeddata = () => box.querySelector(".pv-loading")?.remove();
    v.onerror = () => {  // not playable here: show the still instead
      if (PV.id !== id) return;
      box.innerHTML = `<img src="${full}" alt=""><span class="pv-loading">This video can't play here; showing a still.</span>`;
    };
    v.src = full;
  } else {
    box.innerHTML = `<img src="${thumb}" alt=""><span class="pv-loading">Loading full size…</span>`;
    const big = new Image();
    big.onload = () => { if (PV.id === id) box.innerHTML = `<img src="${full}" alt="">`; };
    big.onerror = () => { if (PV.id === id) box.querySelector(".pv-loading")?.remove(); };
    big.src = full;
  }
}
function paintPreviewSel() {
  const on = S.selected.has(PV.id);
  $("pv-select").textContent = on ? "✓ Selected" : "Select";
  $("pv-select").classList.toggle("on", on);
}
async function stepPreview(d) {
  let i = S.order.indexOf(PV.id) + d;
  if (i >= S.order.length && S.offset < S.total) { await loadMore(); }
  if (i < 0 || i >= S.order.length) return;
  PV.id = S.order[i]; showPreview();
  document.querySelector(`.tile[data-id="${CSS.escape(PV.id)}"]`)?.scrollIntoView({ block: "nearest" });
}
$("pv-prev").onclick = () => stepPreview(-1);
$("pv-next").onclick = () => stepPreview(1);
$("pv-close").onclick = () => $("dlg-preview").close();
$("dlg-preview").addEventListener("close", () => { $("pv-media").querySelectorAll("video").forEach((v) => v.pause()); $("pv-media").innerHTML = ""; });
$("pv-select").onclick = () => { toggle(PV.id, false); paintPreviewSel(); };
$("pv-delete").onclick = () => startDelete([PV.id]);
$("pv-album").onclick = () => openAlbumDialog([PV.id]);
document.addEventListener("keydown", (e) => {
  const typing = /^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement?.tagName || "");
  if ($("dlg-delete").open || $("dlg-album").open) return;
  if ($("dlg-preview").open) {
    if (e.key === "ArrowRight") { e.preventDefault(); stepPreview(1); }
    else if (e.key === "ArrowLeft") { e.preventDefault(); stepPreview(-1); }
    else if (e.key === " " && document.activeElement?.tagName !== "VIDEO") { e.preventDefault(); $("dlg-preview").close(); }
    else if (e.key === "Delete" || e.key === "Backspace") { e.preventDefault(); startDelete([PV.id]); }
    return;
  }
  if (typing || document.querySelector("dialog[open]")) return;
  // Delete (or Backspace, the Mac "delete" key) asks the same Yes / No as the Delete button.
  if ((e.key === "Delete" || e.key === "Backspace") && !$("screen-main").hidden && S.selected.size) {
    e.preventDefault();
    startDelete([...S.selected]);
    return;
  }
  if (e.key === " " && !$("screen-main").hidden && S.order.length) {
    e.preventDefault();
    openPreview(S.lastClicked && S.order.includes(S.lastClicked) ? S.lastClicked : S.order[0]);
  }
});

// ---------- rename albums by date ----------
let REN = null;
async function loadRenamePlan() {
  $("ren-list").innerHTML = '<p class="muted" style="padding:10px">Checking your albums… (the first time can take a minute)</p>';
  $("ren-go").disabled = true; err($("ren-error"));
  try {
    const q = new URLSearchParams({ fmt: $("ren-fmt").value || "MONTH yyyy", range: 0 });
    REN = await api("/api/albums/rename/plan?" + q);
  } catch (e) { $("ren-list").innerHTML = ""; return err($("ren-error"), e.message); }
  if (!$("ren-fmt").options.length) {
    $("ren-fmt").innerHTML = Object.entries(REN.formats).map(([k, v]) => `<option value="${k}">${escapeHtml(v)}</option>`).join("");
  }
  $("ren-undo").hidden = !REN.can_undo;
  const rows = REN.rows;
  if (!rows.length) { $("ren-list").innerHTML = '<p class="muted" style="padding:10px">You have no albums of your own yet.</p>'; return; }
  $("ren-list").innerHTML = "<table>" + rows.map((r, i) => r.skip
    ? `<tr class="skip"><td></td><td>${escapeHtml(r.old)}</td><td class="arrow"></td><td class="new">left as is (${escapeHtml(r.skip)})</td><td class="n">${r.photos.toLocaleString()}</td></tr>`
    : `<tr data-i="${i}"><td><input type="checkbox" checked data-id="${escapeHtml(r.id)}"></td><td>${escapeHtml(r.old)}</td><td class="arrow">→</td>` +
      `<td class="new">${escapeHtml(r.new)}${r.stripped ? '<span class="why">A date or year was taken out of the old name. Untick if it should stay.</span>' : ""}</td>` +
      `<td class="n">${r.photos.toLocaleString()} photo${r.photos === 1 ? "" : "s"}</td></tr>`).join("") + "</table>";
  $("ren-list").querySelectorAll("input[type=checkbox]").forEach((c) => c.onchange = () => { c.closest("tr").classList.toggle("off", !c.checked); countRename(); });
  countRename();
}
function countRename() {
  const n = $("ren-list").querySelectorAll("input[type=checkbox]:checked").length;
  $("ren-go").disabled = n === 0;
  $("ren-go").textContent = n ? `Yes, rename ${n} album${n === 1 ? "" : "s"}` : "Yes, rename";
}
$("rename-open").onclick = () => { $("dlg-rename").showModal(); loadRenamePlan(); };
$("ren-fmt").onchange = loadRenamePlan;
$("ren-cancel").onclick = () => $("dlg-rename").close();
$("ren-go").onclick = async () => {
  const ids = [...$("ren-list").querySelectorAll("input[type=checkbox]:checked")].map((c) => c.dataset.id);
  $("ren-go").disabled = true;
  try {
    await api("/api/albums/rename", { body: { fmt: $("ren-fmt").value, range: false, ids } });
    $("dlg-rename").close();
    startRenameCard("Renaming albums…");
  } catch (e) { err($("ren-error"), e.message); $("ren-go").disabled = false; }
};
async function undoRename() {
  try {
    await api("/api/albums/rename/undo", { body: {} });
    if ($("dlg-rename").open) $("dlg-rename").close();
    startRenameCard("Putting the old names back…");
  } catch (e) { alertBox(e.message); }
}
$("ren-undo").onclick = undoRename;
$("ren-undo2").onclick = undoRename;
$("ren-dismiss").onclick = () => { $("job-rename").hidden = true; };
function startRenameCard(title) {
  clearTimeout(S.renHide);
  $("ren-title").textContent = title; $("ren-msg").textContent = ""; $("ren-bar").value = 0;
  $("ren-undo2").hidden = true; $("ren-dismiss").hidden = true;
  $("job-rename").hidden = false;
  tickRename();
}
async function tickRename() {
  let job;
  try { ({ job } = await api("/api/albums/rename/job")); } catch { return setTimeout(tickRename, 1500); }
  if (!job) return;
  $("ren-bar").max = job.total || 1; $("ren-bar").value = job.done;
  $("ren-msg").textContent = `${job.done.toLocaleString()} of ${job.total.toLocaleString()}` + (job.failed ? `, ${job.failed} failed` : "");
  if (job.state === "running") return setTimeout(tickRename, 500);
  const ok = job.done - job.failed;
  $("ren-title").textContent = job.state === "error" ? "Renaming stopped" : job.undo ? "Old names are back" : "Albums renamed";
  $("ren-msg").textContent = job.state === "error" ? job.error
    : `${ok.toLocaleString()} album${ok === 1 ? "" : "s"} ${job.undo ? "restored" : "renamed"}.` + (job.failed ? ` ${job.failed} couldn't be changed: ${job.errors.slice(0, 2).join("; ")}` : "");
  $("ren-undo2").hidden = job.undo || ok === 0;
  $("ren-dismiss").hidden = false;
  // A clean rename hides itself after a bit (long enough to hit Undo; Undo is also in the rename window).
  clearTimeout(S.renHide);
  if (job.state !== "error" && !job.failed) S.renHide = setTimeout(() => { $("job-rename").hidden = true; }, job.undo ? 4000 : 10000);
  // Show the new names everywhere; keep the album you're looking at selected.
  const cur = $("album").value;
  await loadAlbums();
  if (cur && cur !== "__no_album__" && ![...$("album").options].some((o) => o.value === cur)) { $("album").value = ""; }
  S.noteFor = null; reload(true);
}

// ---------- AI search ----------
function fmtEta(s) {
  if (s < 90) return "1 minute";
  if (s < 3600) return `${Math.round(s / 60)} minutes`;
  const h = Math.floor(s / 3600), m = Math.round((s % 3600) / 60);
  return `${h} hour${h > 1 ? "s" : ""}${m ? ` ${m} min` : ""}`;
}
let AI = null;
async function refreshAI() {
  try { AI = await api("/api/ai"); } catch { return; }
  const j = AI.job;
  const running = j && j.state === "running";
  $("ai-status").textContent = running
    ? `Analyzing… ${j.done.toLocaleString()} of ${j.total.toLocaleString()}` +
      (j.eta_seconds != null ? ` · about ${fmtEta(j.eta_seconds)} left (${j.per_minute.toLocaleString()}/min)` : "") +
      (j.notice ? ` · ${j.notice}` : "") + ". Search works on what's done so far."
    : (j && j.state === "error") ? `Analysis stopped: ${j.error}`
    : AI.analyzed ? `${AI.analyzed.toLocaleString()} of ${AI.images.toLocaleString()} photos analyzed`
    : "Photos need analyzing once before AI search works.";
  $("ai-stop").hidden = !running; $("ai-open").hidden = running;
  if (running) setTimeout(async () => { await refreshAI(); if (S.filters.ai) reload(true); }, 1500);
  else if (j && j.state === "done" && S.filters.ai && !refreshAI.reloaded) { refreshAI.reloaded = true; reload(true); }
}
$("ai-stop").onclick = async () => { await api("/api/ai/cancel", { body: {} }); refreshAI(); };
function paintAIHow() {
  const local = $("ai-model").value === "on-device";
  $("ai-key-wrap").hidden = AI.has_key || AI.demo || local;
  $("ai-key-ok").hidden = !AI.has_key || AI.demo || local;
  $("ai-how").textContent = AI.demo ? "The demo uses a pretend AI."
    : local ? "Runs on this Mac with Apple's built-in recognition, the same kind the Photos app uses. Free, private (nothing is sent anywhere), and it reads text in memes and screenshots. Videos are included using their preview frame."
    : "Sends a small thumbnail of each photo to Claude (Anthropic). Usually a little more accurate, but it costs money on your Anthropic account. Videos are skipped to keep the cost down.";
}
$("ai-open").onclick = async () => {
  await refreshAI();
  $("ai-model").innerHTML = AI.models.map((m) => `<option value="${m.id}">${escapeHtml(m.label)}</option>`).join("");
  $("ai-model").value = AI.model; $("ai-model").disabled = AI.demo;
  paintAIHow();
  $("ai-key").value = ""; err($("ai-error"));
  await estimate();
  $("dlg-ai").showModal();
};
async function estimate() {
  const { ai, ...filters } = S.filters;
  const e = await api("/api/ai/estimate", { body: { filters } });
  $("ai-est").innerHTML = AI.demo
    ? `${e.count.toLocaleString()} demo photos to analyze. The demo uses a fake AI, so it's free.`
    : e.count && e.local
      ? `<b>${e.count.toLocaleString()}</b> photos and videos not analyzed yet (matching your current filters). <b>Free.</b>`
    : e.count
      ? `<b>${e.count.toLocaleString()}</b> photos not analyzed yet (matching your current filters). Estimated cost with ${escapeHtml(e.label)}: <b>about $${e.cost.toFixed(2)}</b>, billed to your Anthropic account.`
      : "Every photo matching your current filters is already analyzed.";
  $("ai-go").disabled = e.count === 0;
}
$("ai-model").onchange = async () => { const r = await api("/api/ai/model", { body: { model: $("ai-model").value } }); AI.model = r.model; AI.local = r.local; paintAIHow(); estimate(); };
$("ai-key-clear").onclick = async () => { await api("/api/ai/key", { body: { key: "" } }); AI.has_key = false; paintAIHow(); };
$("ai-cancel").onclick = () => $("dlg-ai").close();
$("ai-go").onclick = async () => {
  err($("ai-error"));
  try {
    const key = $("ai-key").value.trim();
    if (!AI.has_key && !AI.demo && !AI.local) {
      if (!key) return err($("ai-error"), "Paste your Anthropic API key first.");
      await api("/api/ai/key", { body: { key } });
    }
    const { ai, ...filters } = S.filters;
    await api("/api/ai/analyze", { body: { filters } });
    $("dlg-ai").close();
    refreshAI.reloaded = false;
    refreshAI();
  } catch (e) { err($("ai-error"), e.message); }
};

// ---------- updates ----------
async function checkUpdate(tries = 0) {
  let u;
  try { u = await api("/api/update"); } catch { return; }
  if (u.from_dmg) {
    $("update-banner").hidden = false;
    $("upd-text").textContent = "You're running the app from the installer window. Quit, then drag iCloud Photo Cleaner into your Applications folder and open it from there, so it stays installed and can update itself.";
    $("upd-go").hidden = true;
    return;
  }
  if (!u.latest && tries < 5) return setTimeout(() => checkUpdate(tries + 1), 3000);
  if (!u.available) return;
  S.updLatest = u.latest;
  $("update-banner").hidden = false;
  if (u.status === "downloading") $("upd-text").textContent = `Downloading version ${u.latest}… ${u.progress}%`;
  else if (u.status === "installing") $("upd-text").textContent = "Installing the update…";
  else if (u.status === "restarting") $("upd-text").textContent = "Restarting with the new version…";
  else if (u.status === "error") $("upd-text").textContent = `Update failed: ${u.error}`;
  else $("upd-text").textContent = `A new version (${u.latest}) is available. You have ${u.current}.`;
  const busy = ["downloading", "installing", "restarting"].includes(u.status);
  $("upd-go").hidden = busy;
  $("upd-go").textContent = u.can_install ? "Update and restart" : "Download";
  if (busy) setTimeout(() => checkUpdate(tries), 700);
}
$("upd-go").onclick = async () => {
  const u = await api("/api/update");
  if (!u.can_install) { await api("/api/open-release", { body: {} }); return; }
  if (S.state && S.state.job && S.state.job.state === "running") return alert("Wait for the current delete to finish first.");
  await api("/api/update/install", { body: {} });
  checkUpdate();
};
$("upd-later").onclick = () => { $("update-banner").hidden = true; S.updLater = S.updLatest; };
$("upd-check").onclick = async () => {
  const b = $("upd-check"); b.disabled = true; b.textContent = "Checking…";
  try {
    const u = await api("/api/update/check", { body: {} });
    if (u.check_error) alertBox(u.check_error);
    else if (u.available) { S.updLater = null; checkUpdate(); }
    else alertBox(`You're up to date (version ${u.current}).`);
  } catch (e) { alertBox(e.message); }
  b.disabled = false; b.textContent = "Check for update";
};
// The app also checks by itself every few hours; show the banner if it found one.
setInterval(async () => {
  try {
    const u = await api("/api/update");
    if (u.available && u.status === "idle" && S.updLater !== u.latest && $("update-banner").hidden) checkUpdate();
  } catch { /* offline */ }
}, 10 * 60 * 1000);

// ---------- start ----------
if (!TOKEN) {
  document.body.innerHTML = '<p style="padding:24px">Open the app from the link shown in its window.</p>';
} else {
  afterSignIn().catch(() => show("screen-login"));
  checkUpdate();
}
