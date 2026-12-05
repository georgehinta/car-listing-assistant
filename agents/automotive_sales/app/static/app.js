"use strict";

const HEADERS = { "X-Car-Agent": "1" };
const FACT_LABELS = {
  year: "Year", make: "Make", model: "Model", trim: "Trim", kilometres: "Kilometres",
  engine: "Engine", drivetrain: "Drivetrain", colour: "Colour", body: "Body", history: "History",
};
const STATUS_MARK = { confirmed: "✓", uncertain: "?", missing: "–" };
const $ = (id) => document.getElementById(id);

let current = null;        // draft being reviewed
let order = [];            // processed photo names in ad order
let excluded = new Set();  // photos left out of the ad
let photoFiles = null;     // prefetched File objects for the share sheet
let pollTimer = null;
let progressTimer = null;  // refreshes the review screen's progress bar
let recentTimer = null;    // refreshes the Recent ads bars while any ad is still on its way
let pricing = null;        // {rules, modes} from /api/pricing
const SUFFIX = { full: "", weekly: "/ week", biweekly: "/ 2 weeks", monthly: "/ month" };

// ---------- helpers ----------
function show(view) {
  for (const id of ["view-new", "view-processing", "view-review", "view-calculator", "view-videos", "view-all", "view-stats"]) $(id).hidden = id !== view;
  $("new-link").hidden = view === "view-new";
  document.body.dataset.view = view.replace("view-", "");
  window.scrollTo(0, 0);
}

const haptic = (kind) => window.feel && feel.haptic(kind);
const ERROR_WORDS = /fail|error|could not|can't|cannot|invalid|not found/i;

// kind: "success" | "error" | "info"; guessed from the wording when not given.
function toast(message, kind) {
  const el = $("toast");
  kind = kind || (ERROR_WORDS.test(message) ? "error" : "success");
  el.textContent = message;
  el.className = `toast ${kind}`;
  void el.offsetWidth; // restart the entrance animation
  el.classList.add("show");
  haptic(kind === "error" ? "error" : kind === "success" ? "success" : "tap");
  if (window.feel) feel.confirmPress(kind);
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => el.classList.remove("show"), 2200);
}

function setMessage(id, text) {
  const el = $(id);
  el.textContent = text || "";
  el.hidden = !text;
  if (text && el.classList.contains("error")) {
    haptic("error");
    if (window.feel) feel.shake(el);
  }
}

async function api(method, path, body) {
  const options = { method, headers: { ...HEADERS } };
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `Request failed (${response.status})`);
  return data;
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const area = document.createElement("textarea");
    area.value = text;
    document.body.appendChild(area);
    area.select();
    document.execCommand("copy");
    area.remove();
  }
  toast("Copied");
}

function thumbs(container, files) {
  container.replaceChildren();
  for (const file of files) {
    const img = document.createElement("img");
    img.src = URL.createObjectURL(file);
    img.alt = file.name;
    img.onload = () => URL.revokeObjectURL(img.src);
    container.appendChild(img);
  }
}

// ---------- new ad ----------
function updateGenerate() {
  const ready = $("photos").files.length > 0 && $("screenshot").files.length === 1 && /^\d*$/.test($("payment").value.trim());
  $("generate").disabled = !ready;
}

function initNewForm() {
  $("photos").addEventListener("change", () => {
    const n = $("photos").files.length;
    $("photos-hint").textContent = n ? `${n} photo${n === 1 ? "" : "s"} selected · tap to change` : "Tap to choose photos";
    $("photos").closest(".drop").classList.toggle("filled", n > 0);
    thumbs($("photos-preview"), $("photos").files);
    updateGenerate();
  });
  $("screenshot").addEventListener("change", () => {
    const has = $("screenshot").files.length === 1;
    $("screenshot-hint").textContent = has ? "Screenshot selected · tap to change" : "Tap to choose the dealer listing screenshot";
    $("screenshot").closest(".drop").classList.toggle("filled", has);
    thumbs($("screenshot-preview"), $("screenshot").files);
    updateGenerate();
  });
  $("payment").addEventListener("input", () => {
    $("payment").value = $("payment").value.replace(/[^\d]/g, "");
    updateGenerate();
  });
  $("new-form").addEventListener("submit", (event) => {
    event.preventDefault();
    upload();
  });
}

function upload() {
  const form = new FormData();
  for (const file of $("photos").files) form.append("photos", file, file.name);
  form.append("screenshot", $("screenshot").files[0], $("screenshot").files[0].name);
  form.append("payment", $("payment").value.trim());

  setMessage("new-error", "");
  $("generate").disabled = true;
  $("upload-progress").hidden = false;
  const xhr = new XMLHttpRequest();
  xhr.open("POST", "/api/drafts");
  xhr.setRequestHeader("X-Car-Agent", "1");
  xhr.upload.onprogress = (e) => { if (e.lengthComputable) $("upload-fill").style.width = `${(100 * e.loaded) / e.total}%`; };
  xhr.onload = () => {
    $("upload-progress").hidden = true;
    let data = {};
    try { data = JSON.parse(xhr.responseText); } catch { /* ignore */ }
    if (xhr.status === 202 && data.id) {
      haptic("success");
      $("new-form").reset();
      for (const drop of document.querySelectorAll(".drop.filled")) drop.classList.remove("filled");
      thumbs($("photos-preview"), []);
      thumbs($("screenshot-preview"), []);
      location.hash = `#/draft/${data.id}`;
    } else {
      setMessage("new-error", data.error || `Upload failed (${xhr.status}).`);
      updateGenerate();
    }
  };
  xhr.onerror = () => {
    $("upload-progress").hidden = true;
    setMessage("new-error", "Upload failed. Check the connection and try again.");
    updateGenerate();
  };
  xhr.send(form);
}

const RECENT_COUNT = 10;
let allDrafts = [];
let allFilter = "all";

// One ad in a list: title, status, its bar (with the posted date once it is on Facebook), quick Approve and delete.
function adRow(d) {
  const li = document.createElement("li");
  const a = document.createElement("a");
  a.href = `#/draft/${d.id}`;
  const row = document.createElement("span");
  row.className = "recent-row";
  const name = document.createElement("span");
  name.textContent = d.title || "Untitled";
  const badge = document.createElement("span");
  badge.className = `badge ${d.status}`;
  badge.textContent = d.status;
  if (d.status === "processing") badge.classList.add("live");
  row.append(name, badge);
  a.append(row);
  if (d.progress) { a.classList.add("with-bar"); a.append(progressBar(d.progress, true)); }
  const del = document.createElement("button");
  del.type = "button";
  del.className = "icon-delete";
  del.textContent = "✕";
  del.setAttribute("aria-label", `Delete ${d.title || "untitled ad"}`);
  del.addEventListener("click", () => deleteDraft(d.id, d.title));
  const actions = document.createElement("div");
  actions.className = "row-actions";
  const ok = quickApproveButton(d);
  if (ok) actions.append(ok);
  actions.append(del);
  li.append(a, actions);
  return li;
}

async function loadRecent() {
  try {
    const drafts = await api("GET", "/api/drafts");
    allDrafts = drafts;
    $("recent").hidden = drafts.length === 0;
    $("all-link").hidden = drafts.length <= RECENT_COUNT;
    $("all-link").textContent = `All ads (${drafts.length})`;
    $("recent-list").replaceChildren(...drafts.slice(0, RECENT_COUNT).map(adRow));
    if (!$("view-all").hidden) renderAll();
    // Each ad moves on its own (writing, video, Dropbox, Muse), so keep the list current while any still moves.
    clearTimeout(recentTimer);
    const moving = drafts.slice(0, RECENT_COUNT).some((d) => d.progress && d.progress.step < 5 && d.progress.state !== "error"
      && !(d.progress.step === 2 && d.progress.state === "waiting"));
    if (moving) recentTimer = setTimeout(() => { if (!location.hash.startsWith("#/draft/")) loadRecent(); }, 30000);
  } catch { $("recent").hidden = true; }
  loadTrash();
}

// ---------- all ads ----------
// Every ad ever made (not deleted), newest first, with a search box and filters.
const ALL_FILTERS = {
  all: () => true,
  posted: (d) => d.progress && d.progress.step === 5 && d.progress.posted_at,
  waiting: (d) => d.status === "approved" && !(d.progress && d.progress.step === 5),
  drafts: (d) => d.status === "draft" || d.status === "processing",
};

function renderAll() {
  const q = $("all-search").value.trim().toLowerCase();
  const shown = allDrafts.filter((d) => ALL_FILTERS[allFilter](d) && (!q || (d.title || "").toLowerCase().includes(q)));
  for (const chip of document.querySelectorAll("#all-filters button")) {
    const key = chip.dataset.filter;
    chip.classList.toggle("on", key === allFilter);
    chip.querySelector("span").textContent = allDrafts.filter(ALL_FILTERS[key]).length;
  }
  $("all-list").replaceChildren(...shown.map(adRow));
  $("all-empty").hidden = shown.length > 0;
}

async function showAll() {
  show("view-all");
  if (!allDrafts.length) {
    try { allDrafts = await api("GET", "/api/drafts"); } catch (error) { toast(error.message, "error"); }
  }
  renderAll();
  loadRecent();   // refresh in the background; it re-renders this list when done
}

// ---------- progress bar ----------
// Steps from agents/automotive_sales/progress.py: written, approval, video, Dropbox, live.
function progressBar(p, compact) {
  const box = document.createElement("div");
  box.className = `adbar ${p.state}${compact ? " compact" : ""}`;
  const stageName = p.stage || p.steps[p.step - 1];
  const steps = document.createElement("ol");
  steps.setAttribute("aria-hidden", "true");
  p.steps.forEach((label, i) => {
    const li = document.createElement("li");
    const n = i + 1;
    li.className = n < p.step || (n === p.step && p.state === "done") ? "done" : n === p.step ? "current" : "";
    if (!compact) li.textContent = label;
    steps.append(li);
  });
  // Under the bar, in words: "Step 3 of 5 · Approved · Making video", then the detail line.
  const stage = Object.assign(document.createElement("p"), { className: "adbar-stage",
    textContent: `Step ${p.step} of ${p.steps.length} · ${stageName}` });
  const detail = Object.assign(document.createElement("p"), { className: "adbar-label", textContent: p.label });
  box.append(steps, stage, detail);
  if (p.posted_at) box.append(Object.assign(document.createElement("p"), { className: "adbar-posted",
    textContent: postedText(p.posted_at) }));
  return box;
}

// "Posted Fri, Nov 28 · 3 days ago", in the phone's own time zone.
function postedText(iso) {
  const when = new Date(iso);
  if (isNaN(when)) return "";
  const day = when.toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" });
  const start = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate());
  const days = Math.round((start(new Date()) - start(when)) / 86400000);
  const ago = days <= 0 ? "today" : days === 1 ? "yesterday" : `${days} days ago`;
  return `Posted ${day} · ${ago}`;
}

function showProgress(p) {
  $("progress-card").hidden = !p;
  $("progress").replaceChildren(...(p ? [progressBar(p, false)] : []));
}

// Keep the bar current while the ad waits on the video, Dropbox or Muse.
function watchProgress(id, wait = 30000) {
  clearTimeout(progressTimer);
  progressTimer = setTimeout(async () => {
    if (location.hash !== `#/draft/${id}`) return;
    try {
      const draft = await api("GET", `/api/drafts/${id}`);
      if (location.hash !== `#/draft/${id}`) return;
      showProgress(draft.progress);
      const p = draft.progress;
      if (p && p.step < 5 && p.state !== "error") watchProgress(id);
    } catch { watchProgress(id); }
  }, wait);
}

// ---------- processing ----------
function poll(id, startedAt) {
  clearTimeout(pollTimer);
  pollTimer = setTimeout(async () => {
    try {
      const draft = await api("GET", `/api/drafts/${id}`);
      if (location.hash !== `#/draft/${id}`) return;
      if (draft.status === "processing") {
        $("processing-elapsed").textContent = `${Math.round((Date.now() - startedAt) / 1000)} s`;
        poll(id, startedAt);
      } else {
        renderReview(draft);
        toast("Your ad is ready", "success");
      }
    } catch (error) {
      $("processing-detail").textContent = error.message;
      poll(id, startedAt);
    }
  }, 2000);
}

// ---------- review ----------
function renderReview(draft) {
  current = draft;
  show("view-review");
  showProgress(draft.progress);
  if (draft.status === "approved") watchProgress(draft.id, draft.progress ? 30000 : 300);  // approve replies have no bar
  setMessage("review-error", "");
  if (pendingReviewError && pendingReviewError.id === draft.id) setMessage("review-error", pendingReviewError.text);
  pendingReviewError = null;
  setMessage("review-ok", draft.status === "approved" ? "Approved and saved. Ready to post." : "");

  const messages = [...(draft.warnings || []), ...(draft.problems || [])];
  $("warnings").hidden = messages.length === 0;
  $("warning-list").replaceChildren(...messages.map((m) => Object.assign(document.createElement("li"), { textContent: m })));

  $("title").value = draft.title || "";
  $("description").value = draft.description || "";
  renderPrice(draft);
  $("photo-note").textContent = draft.photo_note || "";

  const known = new Set((draft.photos || []).map((p) => p.processed_name));
  order = (draft.photo_order || []).filter((n) => known.has(n));
  excluded = new Set([...known].filter((n) => !order.includes(n)));
  renderPhotos();
  renderFacts(draft);

  const shotUrl = `/api/drafts/${draft.id}/source/${encodeURIComponent(draft.screenshot)}`;
  $("shot").src = shotUrl;
  $("shot-link").href = shotUrl;

  const approved = draft.status === "approved";
  const editable = draft.status === "draft";
  $("title").disabled = approved;
  $("description").disabled = approved;
  for (const id of ["save", "approve", "update-facts"]) $(id).disabled = !editable;
  $("reopen").hidden = !approved;
  $("update-facts").textContent = draft.rewrite_failed ? "Retry the description" : "Update description from details";
  if (typeof renderHandoff === "function") renderHandoff(draft);
}

// ---------- quick approve (Recent ads list) ----------
// Green check: approve the saved ad as it is. Grey while it is still being built. Amber "!" when something must be
// fixed first; that one opens the ad and says what. Nothing once approved or failed.
let pendingReviewError = null;
const CHECK_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>';
const ALERT_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 6v8M12 18h.01"/></svg>';

function quickApproveButton(d) {
  if (d.status !== "draft" && d.status !== "processing") return null;
  const name = d.title || "untitled ad";
  const b = document.createElement("button");
  b.type = "button";
  b.className = "icon-approve";
  if (d.status === "processing") {
    b.innerHTML = CHECK_SVG;
    b.disabled = true;
    b.setAttribute("aria-label", `${name} is still being built`);
  } else if (d.approve_block) {
    b.classList.add("blocked");
    b.innerHTML = ALERT_SVG;
    b.setAttribute("aria-label", `Fix ${name} before approving: ${d.approve_block}`);
    b.addEventListener("click", () => {
      pendingReviewError = { id: d.id, text: d.approve_block };   // shown once the ad screen opens
      location.hash = `#/draft/${d.id}`;
    });
  } else {
    b.classList.add("ready");
    b.innerHTML = CHECK_SVG;
    b.setAttribute("aria-label", `Approve ${name}`);
    b.addEventListener("click", () => quickApprove(d, b));
  }
  return b;
}

async function quickApprove(d, button) {
  button.disabled = true;
  button.classList.add("busy");
  try {
    const draft = await api("POST", `/api/drafts/${d.id}/approve`, {});
    toast(draft.video_error ? `Approved. Video could not start: ${draft.video_error}` : "Approved", "success");
    offerUndo(d.id);
  } catch (error) {
    toast(error.message, "error");
  }
  loadRecent();
}

// A short Undo on the toast after a quick approve: puts the ad back to draft with the same Reopen the ad screen uses.
function offerUndo(id) {
  const undo = document.createElement("button");
  undo.type = "button";
  undo.className = "toast-undo";
  undo.textContent = "Undo";
  undo.addEventListener("click", async () => {
    $("toast").classList.remove("show");
    try {
      await api("POST", `/api/drafts/${id}/reopen`);
      toast("Back to draft", "info");
    } catch (error) { toast(error.message, "error"); }
    loadRecent();
  });
  const el = $("toast");
  el.append(undo);
  el.classList.add("with-action");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => el.classList.remove("show"), 5000);
}

async function deleteDraft(id, title) {
  const label = title ? `"${title}"` : "this ad";
  if (!confirm(`Move ${label} to Recently deleted? You can restore it from there.`)) return;
  try {
    await api("DELETE", `/api/drafts/${id}`);
    toast("Moved to Recently deleted", "info");
    if (location.hash === "#/draft/" + id) location.hash = "";
    else loadRecent();
  } catch (error) {
    if (location.hash === "#/draft/" + id) setMessage("review-error", error.message);
    else toast(error.message, "error");
  }
}

async function loadTrash() {
  try {
    const items = await api("GET", "/api/trash");
    $("trash").hidden = items.length === 0;
    $("trash-list").replaceChildren(...items.map((d) => {
      const li = document.createElement("li");
      const info = document.createElement("div");
      info.className = "trash-info";
      const name = document.createElement("span");
      name.textContent = d.title || "Untitled";
      const when = document.createElement("span");
      when.className = "muted small";
      when.textContent = d.deleted_at ? `Deleted ${new Date(d.deleted_at).toLocaleString()}` : "";
      info.append(name, when);
      const restore = document.createElement("button");
      restore.type = "button";
      restore.className = "secondary";
      restore.textContent = "Restore";
      restore.addEventListener("click", () => restoreDraft(d.id));
      const del = document.createElement("button");
      del.type = "button";
      del.className = "icon-delete";
      del.textContent = "✕";
      del.setAttribute("aria-label", `Delete ${d.title || "untitled ad"} permanently`);
      del.addEventListener("click", () => purgeDraft(d.id, d.title));
      li.append(info, restore, del);
      return li;
    }));
  } catch { $("trash").hidden = true; }
}

async function restoreDraft(id) {
  try {
    await api("POST", `/api/trash/${id}/restore`);
    toast("Restored", "success");
    loadRecent();
    loadTrash();
  } catch (error) { toast(error.message, "error"); }
}

async function purgeDraft(id, title) {
  const label = title ? `"${title}"` : "this ad";
  if (!confirm(`Permanently delete ${label}? Its photos are removed and this cannot be undone.`)) return;
  try {
    await api("DELETE", `/api/trash/${id}`);
    toast("Deleted for good", "info");
    loadTrash();
  } catch (error) { toast(error.message, "error"); }
}

async function purgeAll() {
  if (!confirm("Permanently delete everything in Recently deleted? This cannot be undone.")) return;
  try {
    const result = await api("DELETE", "/api/trash");
    toast(`Deleted ${result.deleted} for good`, "info");
    loadTrash();
  } catch (error) { toast(error.message, "error"); }
}

async function reopenDraft() {
  try {
    renderReview(await api("POST", `/api/drafts/${current.id}/reopen`));
    toast("Editing again", "info");
  } catch (error) {
    setMessage("review-error", error.message);
  }
}

function editedOn(photo) {
  return Boolean(photo && photo.polished && photo.use_polish !== false);
}

// The version that goes into the ad: the edited photo when it exists and is switched on.
function photoUrl(name, version) {
  const photo = (current.photos || []).find((p) => p.processed_name === name);
  const kind = (version || (editedOn(photo) ? "polished" : "photos"));
  return `/api/drafts/${current.id}/${kind}/${encodeURIComponent(name)}`;
}

async function setEdited(name, use) {
  try {
    const data = await api("POST", `/api/drafts/${current.id}/photo-polish`, { name, use });
    current.photos = data.photos;
    renderPhotos();
  } catch (error) {
    toast(error.message, "error");
  }
}

function renderPhotos() {
  const byName = Object.fromEntries((current.photos || []).map((p) => [p.processed_name, p]));
  const rows = [...order, ...excluded].map((name) => {
    const photo = byName[name];
    const isExcluded = excluded.has(name);
    const li = document.createElement("li");
    li.className = `photo-item${isExcluded ? " excluded" : ""}`;
    li.dataset.key = name.replace(/[^A-Za-z0-9_-]/g, "_");

    const num = document.createElement("span");
    num.className = "photo-num";
    num.textContent = isExcluded ? "–" : String(order.indexOf(name) + 1);

    const img = document.createElement("img");
    img.src = photoUrl(name);
    img.alt = photo.original_name;
    img.loading = "lazy";
    if (photo.polished) {
      // Press and hold to see the other version (before/after).
      const other = editedOn(photo) ? "photos" : "polished";
      const show = (version) => () => { img.src = photoUrl(name, version); };
      img.addEventListener("pointerdown", show(other));
      for (const ev of ["pointerup", "pointerleave", "pointercancel"]) img.addEventListener(ev, show());
      img.title = "Press and hold to compare with the " + (editedOn(photo) ? "original" : "edited version");
    }

    const meta = document.createElement("div");
    meta.className = "photo-meta";
    meta.textContent = (photo.view || "photo").replace(/_/g, " ");
    if (photo.polished) {
      const edit = document.createElement("button");
      edit.type = "button";
      edit.className = `edit-toggle${editedOn(photo) ? " on" : ""}`;
      edit.textContent = editedOn(photo) ? "Edited ✓" : "Original";
      edit.setAttribute("aria-pressed", String(editedOn(photo)));
      edit.setAttribute("aria-label", editedOn(photo) ? "Using the edited photo. Tap to use the original." : "Using the original. Tap to use the edited photo.");
      edit.disabled = current.status !== "draft";
      edit.addEventListener("click", () => setEdited(name, !editedOn(photo)));
      meta.appendChild(edit);
    }
    if (photo.duplicate_kind) {
      const dup = document.createElement("div");
      dup.className = "dup";
      dup.textContent = photo.duplicate_kind === "exact" ? "Duplicate" : "Looks like a duplicate";
      meta.appendChild(dup);
    }

    const buttons = document.createElement("div");
    buttons.className = "photo-buttons";
    const add = (label, title, handler, disabled) => {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = label;
      b.setAttribute("aria-label", title);
      b.disabled = disabled || current.status === "approved";
      b.addEventListener("click", handler);
      buttons.appendChild(b);
    };
    if (isExcluded) {
      add("+", "Add back to ad", () => { excluded.delete(name); order.push(name); renderPhotos(); });
    } else {
      const i = order.indexOf(name);
      add("↑", "Move up", () => { [order[i - 1], order[i]] = [order[i], order[i - 1]]; renderPhotos(); }, i === 0);
      add("↓", "Move down", () => { [order[i + 1], order[i]] = [order[i], order[i + 1]]; renderPhotos(); }, i === order.length - 1);
      add("✕", "Leave out of ad", () => { order.splice(i, 1); excluded.add(name); renderPhotos(); });
    }
    li.append(num, img, meta, buttons);
    return li;
  });
  const list = $("photo-list");
  const apply = () => list.replaceChildren(...rows);
  if (document.startViewTransition && list.children.length && !(window.feel && feel.reduceMotion)) {
    // Name rows by photo so each one glides to its new place.
    rows.forEach((row) => { row.style.viewTransitionName = `ph-${row.dataset.key}`; });
    [...list.children].forEach((row) => { row.style.viewTransitionName = `ph-${row.dataset.key}`; });
    document.startViewTransition(apply);
  } else apply();
  $("photo-links").hidden = true;
  prefetchPhotos();
}

async function prefetchPhotos() {
  // The share sheet must open straight from the tap, so photos are fetched ahead of time.
  photoFiles = null;
  const draft = current;
  const names = [...order];
  try {
    const files = await Promise.all(names.map(async (name, i) => {
      const response = await fetch(photoUrl(name));
      if (!response.ok) return null;
      const blob = await response.blob();
      return new File([blob], `${String(i + 1).padStart(2, "0")}.jpg`, { type: "image/jpeg" });
    }));
    if (draft === current && files.every(Boolean) && names.length === order.length &&
        names.every((name, index) => name === order[index])) photoFiles = files;
  } catch { /* The download button offers individual links when prefetch fails. */ }
}

async function downloadPhotos() {
  if (photoFiles && navigator.canShare && navigator.canShare({ files: photoFiles })) {
    try {
      await navigator.share({ files: photoFiles });
      return;
    } catch (error) {
      if (error.name === "AbortError") return;
    }
  }
  // Fallback: plain links (tap and hold > Save to Photos on iPhone)
  const links = order.map((name, i) => {
    const a = document.createElement("a");
    a.href = photoUrl(name);
    a.download = `${String(i + 1).padStart(2, "0")}.jpg`;
    a.target = "_blank";
    a.textContent = `Photo ${i + 1}`;
    return a;
  });
  $("photo-links").replaceChildren(...links);
  $("photo-links").hidden = false;
  toast("Tap and hold each photo to save it", "info");
}

function renderFacts(draft) {
  const fields = (draft.extraction && draft.extraction.fields) || {};
  $("facts").replaceChildren(...Object.entries(FACT_LABELS).map(([name, label]) => {
    const field = fields[name] || { value: null, status: "missing" };
    const row = document.createElement("div");
    row.className = `fact ${field.status}`;
    const mark = document.createElement("span");
    mark.className = `status ${field.status}`;
    mark.textContent = STATUS_MARK[field.status] || "";
    mark.title = field.note || field.status;
    const lab = document.createElement("label");
    lab.textContent = label;
    lab.htmlFor = `fact-${name}`;
    const input = document.createElement("input");
    input.id = `fact-${name}`;
    input.dataset.name = name;
    input.dataset.original = field.value ?? "";
    input.value = field.value ?? "";
    input.placeholder = "not shown";
    input.disabled = draft.status !== "draft";
    if (name === "year" || name === "kilometres") input.inputMode = "numeric";
    row.append(mark, lab, input);
    if (field.status === "uncertain") {
      const confirmation = document.createElement("label");
      confirmation.className = "fact-confirm";
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.value = name;
      checkbox.disabled = input.disabled;
      confirmation.append(checkbox, ` Confirm ${label.toLowerCase()}`);
      row.append(confirmation);
    }
    return row;
  }));
}

function factUpdate() {
  const facts = {};
  for (const input of $("facts").querySelectorAll("input[data-name]")) {
    const value = input.value.trim();
    if (value !== input.dataset.original.trim()) facts[input.dataset.name] = value;
  }
  const confirm = Array.from($("facts").querySelectorAll(".fact-confirm input:checked"), input => input.value);
  return { facts, confirm };
}

async function save(action) {
  setMessage("review-error", "");
  const body = { title: $("title").value, description: $("description").value, photo_order: order };
  try {
    const draft = await api(action === "approve" ? "POST" : "PUT",
      action === "approve" ? `/api/drafts/${current.id}/approve` : `/api/drafts/${current.id}`, body);
    renderReview(draft);
    if (draft.video_error) setMessage("review-error", `Ad approved. Video could not start: ${draft.video_error}`);
    toast(action === "approve" ? "Approved" : "Draft saved");
  } catch (error) {
    setMessage("review-error", error.message);
  }
}

async function updateFacts() {
  const update = factUpdate();
  if (!current.rewrite_failed && Object.keys(update.facts).length === 0 && update.confirm.length === 0) {
    toast("Change or confirm a detail first", "info");
    return;
  }
  try {
    await api("POST", `/api/drafts/${current.id}/facts`, update);
    show("view-processing");
    $("processing-title").textContent = "Rewriting the description…";
    poll(current.id, Date.now());
  } catch (error) {
    setMessage("review-error", error.message);
  }
}

// ---------- price: full price or a payment, one tab per mode ----------
const adPrice = (draft) => draft.ad_price ?? draft.weekly_payment ?? null;   // older ads stored weekly_payment
const modeOf = (draft) => draft.price_mode || "weekly";
const shown = (mode, amount) => mode === "full" ? `$${Number(amount).toLocaleString("en-CA")}` : `$${amount} ${SUFFIX[mode]}`;

async function loadPricing() {
  try { pricing = await api("GET", "/api/pricing"); } catch { pricing = null; }
  if (pricing) $("payment-new-suffix").textContent = SUFFIX[pricing.rules.default_mode] || "";
  return pricing;
}

function renderPrice(draft) {
  const mode = modeOf(draft), amount = adPrice(draft), estimate = draft.payment_estimate;
  const editable = draft.status === "draft";
  const modes = (pricing && pricing.modes) || { full: "Full price", weekly: "Weekly", biweekly: "Bi-weekly", monthly: "Monthly" };
  $("price-tabs").replaceChildren(...Object.entries(modes).map(([key, label]) => {
    const button = Object.assign(document.createElement("button"), { type: "button", textContent: label, disabled: !editable });
    button.setAttribute("aria-pressed", String(key === mode));
    button.addEventListener("click", () => { if (key !== modeOf(current)) changePayment({ mode: key }); });
    return button;
  }));
  $("payment-view").textContent = amount ? shown(mode, amount) : "Not set yet";
  $("payment-all").textContent = estimate && estimate.biweekly_payment
    ? `Full $${estimate.listing_price.toLocaleString("en-CA")} · weekly $${estimate.weekly_payment} · bi-weekly $${estimate.biweekly_payment} · monthly $${estimate.monthly_payment}`
    : "";
  $("payment-explain").textContent = draft.payment_source === "calculator" && estimate
    ? `Calculated: ${estimate.explanation}` : (amount ? "Typed by you." : "");
  $("payment-edit").value = amount || "";
  $("payment-edit-suffix").textContent = SUFFIX[mode];
  $("price-edit").value = (estimate && estimate.listing_price) || "";
  for (const id of ["payment-edit", "payment-save", "price-edit", "payment-calc"]) $(id).disabled = !editable;
}

async function changePayment(body) {
  setMessage("review-error", "");
  try {
    renderReview(await api("POST", `/api/drafts/${current.id}/payment`, body));
    toast("Price updated in the description");
  } catch (error) { setMessage("review-error", error.message); }
}

// ---------- my pricing rules (Settings) ----------
function renderRules() {
  if (!pricing) return;
  const r = pricing.rules;
  $("s-mode").replaceChildren(...Object.entries(pricing.modes).map(([key, label]) =>
    Object.assign(document.createElement("option"), { value: key, textContent: label, selected: key === r.default_mode })));
  $("s-markup").value = r.price_markup;
  $("s-tax").value = r.tax;
  $("s-rate").value = r.rate;
  $("s-cash").value = r.cash_price_below;
  $("s-terms").value = r.terms.map(([year, months]) => `${year}:${months}`).join(", ");
  $("s-default-term").value = r.default_term;
  const terms = r.terms.map(([year, months]) => `${year}+ ${months} mo`).join(", ");
  $("r-summary").textContent = `Listing price + $${Number(r.price_markup).toLocaleString("en-CA")}, ${r.tax}% tax, $0 down, ${r.rate}% interest, `
    + `term by model year (${terms}, older ${r.default_term} mo). Cars under $${Number(r.cash_price_below).toLocaleString("en-CA")} show the full price.`;
}

async function saveRules() {
  setMessage("s-error", "");
  const terms = $("s-terms").value.split(",").map((part) => part.trim()).filter(Boolean).map((part) => part.split(":").map((n) => n.trim()));
  try {
    pricing = await api("PUT", "/api/pricing", {
      default_mode: $("s-mode").value, price_markup: $("s-markup").value, tax: $("s-tax").value, rate: $("s-rate").value,
      cash_price_below: $("s-cash").value, terms, default_term: $("s-default-term").value,
    });
    renderRules();
    $("payment-new-suffix").textContent = SUFFIX[pricing.rules.default_mode] || "";
    toast("Pricing rules saved. New ads use them.");
  } catch (error) { setMessage("s-error", error.message); }
}

// ---------- calculator (same maths as Scotiabank's; the server computes it) ----------
const money = (n) => `$${Number(n).toLocaleString("en-CA", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

async function calculate() {
  setMessage("c-error", "");
  const q = new URLSearchParams({ price: $("c-price").value, trade_in: $("c-trade").value, owing: $("c-owing").value,
    down: $("c-down").value, months: $("c-months").value, tax: $("c-tax").value, rate: $("c-rate").value });
  try {
    const { result } = await api("GET", `/api/payment-calculator?${q}`);
    $("c-rows").replaceChildren(...[["Monthly", "monthly"], ["Bi-weekly", "biweekly"], ["Weekly", "weekly"]].map(([label, key]) => {
      const tr = document.createElement("tr");
      for (const text of [label, money(result[key]), money(result[`${key}_interest`])]) {
        tr.appendChild(Object.assign(document.createElement("td"), { textContent: text }));
      }
      return tr;
    }));
    $("c-result").hidden = false;
    $("c-financed").textContent = `Total amount to be financed: ${money(result.amount_financed)}`;
  } catch (error) { setMessage("c-error", error.message); }
}

let lastEstimate = null;
async function ruleEstimate() {
  const q = new URLSearchParams({ mode: "rules", price: $("r-price").value, year: $("r-year").value });
  try {
    lastEstimate = (await api("GET", `/api/payment-calculator?${q}`)).estimate;
    const e = lastEstimate;
    $("r-result").textContent = `$${e.weekly_payment} / week · $${e.biweekly_payment} / 2 weeks · $${e.monthly_payment} / month`;
    $("r-explain").textContent = lastEstimate.explanation;
    $("r-fill").hidden = false;
  } catch (error) {
    $("r-result").textContent = "";
    $("r-explain").textContent = error.message;
    $("r-fill").hidden = true;
  }
}

function fillCalculator() {
  if (!lastEstimate) return;
  for (const [id, value] of [["c-price", lastEstimate.price], ["c-trade", 0], ["c-owing", 0], ["c-down", 0],
    ["c-months", lastEstimate.months], ["c-tax", lastEstimate.tax_pct], ["c-rate", lastEstimate.rate_pct]]) $(id).value = value;
  calculate();
}

// ---------- routing ----------
async function route() {
  clearTimeout(pollTimer);
  if (location.hash === "#/calculator") {
    show("view-calculator");
    loadPricing().then(renderRules);
    $("new-link").hidden = false;
    return;
  }
  if (location.hash.startsWith('#/videos')) return videoRoute();
  if (location.hash === "#/stats") { show("view-stats"); $("new-link").hidden = false; return window.statsRoute(); }
  if (location.hash === "#/all") { $("new-link").hidden = false; return showAll(); }
  const match = location.hash.match(/^#\/draft\/([\w-]+)$/);
  if (!match) {
    show("view-new");
    updateGenerate();
    loadRecent();
    return;
  }
  try {
    const draft = await api("GET", `/api/drafts/${match[1]}`);
    if (draft.status === "processing") {
      show("view-processing");
      $("processing-title").textContent = "Building your ad…";
      poll(draft.id, Date.now());
    } else {
      renderReview(draft);
    }
  } catch (error) {
    show("view-new");
    setMessage("new-error", error.message);
  }
}

document.addEventListener("DOMContentLoaded", () => {
  initNewForm();
  $("all-search").addEventListener("input", renderAll);
  $("all-filters").addEventListener("click", (e) => {
    const chip = e.target.closest("button[data-filter]");
    if (chip) { allFilter = chip.dataset.filter; renderAll(); }
  });
  $("make-video").addEventListener("click", async () => {
    try {
      await api('POST', `/api/videos/${current.id}/make`, {});
      location.hash = `#/videos/${current.id}`;
    } catch (error) { setMessage('review-error', error.message); }
  });
  $("copy-title").addEventListener("click", () => copyText($("title").value));
  $("payment-save").addEventListener("click", () => changePayment({ payment: $("payment-edit").value }));
  $("payment-calc").addEventListener("click", () => changePayment({ calculate: true, price: $("price-edit").value }));
  $("c-go").addEventListener("click", calculate);
  $("r-go").addEventListener("click", ruleEstimate);
  $("r-fill").addEventListener("click", fillCalculator);
  $("s-save").addEventListener("click", saveRules);
  loadPricing();
  $("copy-description").addEventListener("click", () => copyText($("description").value));
  $("download-photos").addEventListener("click", downloadPhotos);
  $("save").addEventListener("click", () => save("save"));
  $("approve").addEventListener("click", () => save("approve"));
  $("update-facts").addEventListener("click", updateFacts);
  $("delete").addEventListener("click", () => deleteDraft(current.id, current.title));
  $("reopen").addEventListener("click", reopenDraft);
  $("start-another").addEventListener("click", () => { location.hash = "#/"; });
  $("trash-delete-all").addEventListener("click", purgeAll);
  window.addEventListener("hashchange", route);
  route();
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
});
