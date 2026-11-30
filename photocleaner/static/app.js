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
  sizes: new Map(), plan: null, pollTimer: null, lastLoaded: -1,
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
  if (!st.signed_in) return show("screen-login");
  show("screen-main");
  $("account").textContent = st.mode === "demo" ? "Demo library" : st.apple_id;
  const safe = $("safe-btn");
  safe.className = "badge " + (st.safe_mode ? "safe" : "live");
  safe.textContent = st.safe_mode ? "Safe mode: on (dry run)" : "Safe mode: OFF, deletes are real";
  const sc = st.scan || {};
  $("scan-status").textContent =
    sc.state === "scanning" ? `Loading library… ${sc.loaded.toLocaleString()}${sc.total ? " of " + sc.total.toLocaleString() : ""}` :
    sc.state === "error" ? `Loading failed: ${sc.error}` :
    sc.state === "done" ? `${sc.loaded.toLocaleString()} items loaded` : "";
  return st;
}

async function poll() {
  clearTimeout(S.pollTimer);
  try {
    const st = await refreshState();
    if (st && st.signed_in) {
      const sc = st.scan;
      if (sc && sc.loaded !== S.lastLoaded && (sc.state !== "scanning" || sc.loaded - S.lastLoaded >= 500 || S.lastLoaded < 0)) {
        S.lastLoaded = sc.loaded;
        reload(true);
      }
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
  try { await api("/api/2fa", { body: { code: $("code").value } }); $("code").value = ""; await afterSignIn(); }
  catch (ex) { err($("code-error"), ex.message); }
});
$("logout-btn").onclick = async () => { await api("/api/logout", { body: {} }); S.selected.clear(); S.lastLoaded = -1; refreshState(); };
$("rescan-btn").onclick = async () => { await api("/api/scan", { body: {} }); S.selected.clear(); S.lastLoaded = -1; updateSel(); poll(); };

async function afterSignIn() {
  const st = await refreshState();
  if (!st || !st.signed_in) return;
  S.lastLoaded = -1;
  try {
    const { albums } = await api("/api/albums");
    $("album").innerHTML = '<option value="">Whole library</option>' +
      albums.map((a) => `<option>${escapeHtml(a)}</option>`).join("");
  } catch (e) { console.warn(e); }
  poll();
}

function escapeHtml(s) { return s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }

// ---------- filters ----------
const FIELDS = ["album", "date_from", "date_to", "min_mb", "max_mb", "ext", "text"];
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
$("reset-filters").onclick = () => {
  FIELDS.forEach((k) => $(k).value = ""); $("duplicates_only").checked = false; $("sort").value = "taken_desc";
  document.querySelectorAll("#kind button").forEach((x) => x.classList.toggle("on", x.dataset.v === "all"));
  reload();
};

// ---------- grid ----------
async function reload(keepScroll = false) {
  readFilters();
  S.offset = 0; S.order = [];
  if (!keepScroll) window.scrollTo(0, 0);
  $("grid").innerHTML = "";
  await loadMore();
}

async function loadMore() {
  if (S.loading) return;
  S.loading = true;
  try {
    const q = new URLSearchParams({ ...S.filters, sort: S.sort, offset: S.offset, limit: PAGE });
    const data = await api("/api/items?" + q);
    S.total = data.total;
    $("result-count").textContent = `${data.total.toLocaleString()} items, ${fmtSize(data.total_size)}`;
    const frag = document.createDocumentFragment();
    data.items.forEach((it) => { frag.appendChild(tile(it)); S.order.push(it.id); S.sizes.set(it.id, it.size); });
    $("grid").appendChild(frag);
    S.offset += data.items.length;
    $("more").textContent = S.offset < S.total ? "Scroll for more…" : (S.total ? "" : "Nothing matches these filters.");
  } catch (e) { $("more").textContent = e.message; }
  finally { S.loading = false; }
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
    <div class="tick"></div>
    <div class="meta"><span>${fmtDate(it.taken)}</span><span>${fmtSize(it.size)}</span></div>`;
  el.title = `${it.filename}\n${new Date(it.taken).toLocaleString()}\n${it.width || "?"}×${it.height || "?"}, ${fmtSize(it.size)}`;
  el.onclick = (e) => toggle(it.id, e.shiftKey);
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
  $("delete-btn").disabled = n === 0;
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

function alertBox(msg) { $("more").textContent = msg; }

// ---------- delete flow ----------
$("delete-btn").onclick = async () => {
  try {
    const plan = await api("/api/delete/plan", { body: { ids: [...S.selected] } });
    S.plan = plan;
    const s = plan.summary;
    $("del-title").textContent = plan.dry_run ? "Dry run: review what would be deleted" : "Review before deleting";
    $("del-mode").innerHTML = plan.dry_run
      ? `<div class="mode dry"><b>Safe mode is on.</b> Nothing will be deleted. You'll get a list of what would have been.</div>`
      : `<div class="mode real"><b>This is a real delete.</b> Items go to Recently Deleted in iCloud, where Apple keeps them for about 30 days. This affects every device using this iCloud account.</div>`;
    $("del-summary").innerHTML = `
      <li><b>${s.count.toLocaleString()}</b> items (${s.photos.toLocaleString()} photos, ${s.videos.toLocaleString()} videos)</li>
      <li><b>${fmtSize(s.total_size)}</b> in total</li>
      <li>Taken between ${fmtDate(s.oldest)} and ${fmtDate(s.newest)}</li>
      ${s.missing ? `<li class="error">${s.missing} selected items are no longer in the library and will be skipped</li>` : ""}`;
    $("del-sample").innerHTML = plan.sample.map((it) =>
      `<img loading="lazy" title="${escapeHtml(it.filename)}" src="/api/thumb/${encodeURIComponent(it.id)}?t=${TOKEN}">`).join("") +
      (s.count > plan.sample.length ? `<div class="muted small">+${(s.count - plan.sample.length).toLocaleString()} more</div>` : "");
    $("del-phrase").textContent = plan.phrase;
    $("del-input").value = ""; $("del-go").disabled = true; err($("del-error"));
    $("del-go").textContent = plan.dry_run ? "Run dry run" : `Delete ${s.count.toLocaleString()} items`;
    $("dlg-delete").showModal();
    $("del-input").focus();
  } catch (e) { alertBox(e.message); }
};
$("del-input").addEventListener("input", () => { $("del-go").disabled = $("del-input").value.trim() !== S.plan.phrase; });
$("del-cancel").onclick = () => $("dlg-delete").close();
$("del-go").onclick = async () => {
  try {
    const job = await api("/api/delete/execute", { body: { plan_id: S.plan.plan_id, phrase: $("del-input").value } });
    $("dlg-delete").close();
    openProgress(job);
  } catch (e) { err($("del-error"), e.message); }
};

function openProgress(job) {
  $("prog-title").textContent = job.dry_run ? "Dry run…" : "Deleting…";
  $("prog-close").hidden = true; $("prog-stop").hidden = false;
  $("prog-log").textContent = job.log;
  $("dlg-progress").showModal();
  tickProgress();
}
async function tickProgress() {
  const st = await refreshState();
  const j = st.job; if (!j) return;
  $("prog-bar").max = j.total || 1; $("prog-bar").value = j.done;
  const verb = j.dry_run ? "checked" : "deleted";
  $("prog-text").textContent = `${j.done.toLocaleString()} of ${j.total.toLocaleString()} ${verb}` + (j.failed ? `, ${j.failed} failed` : "");
  if (j.state === "running") return setTimeout(tickProgress, 700);
  $("prog-title").textContent =
    j.state === "done" ? (j.dry_run ? "Dry run finished. Nothing was deleted." : "Delete finished") :
    j.state === "cancelled" ? "Stopped" : `Something went wrong: ${j.error}`;
  $("prog-stop").hidden = true; $("prog-close").hidden = false;
  if (!j.dry_run) { S.selected.clear(); updateSel(); reload(true); }
}
$("prog-stop").onclick = () => api("/api/delete/cancel", { body: {} });
$("prog-close").onclick = () => $("dlg-progress").close();

// ---------- safe mode ----------
$("safe-btn").onclick = async () => {
  if (!S.state.safe_mode) { await api("/api/safe-mode", { body: { enabled: true } }); return refreshState(); }
  $("safe-input").value = ""; err($("safe-error")); $("dlg-safe").showModal();
};
$("safe-cancel").onclick = () => $("dlg-safe").close();
$("safe-go").onclick = async () => {
  try { await api("/api/safe-mode", { body: { enabled: false, confirm: $("safe-input").value } }); $("dlg-safe").close(); refreshState(); }
  catch (e) { err($("safe-error"), e.message); }
};

// ---------- start ----------
if (!TOKEN) {
  document.body.innerHTML = '<p style="padding:24px">Open the app from the link shown in its window.</p>';
} else {
  afterSignIn().catch(() => show("screen-login"));
}
