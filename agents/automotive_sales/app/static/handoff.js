"use strict";
// Milestone 04: the Muse package card on the review screen. Uses $, api, copyText, toast, current,
// photoFiles and photoUrl from app.js.

const FORM_ROWS = [
  ["category", "Category"], ["vehicle_type", "Vehicle type"], ["price", "Price (follows the price tab)"],
  ["year", "Year"], ["make", "Make"], ["model", "Model"], ["trim", "Trim (description only)"],
  ["mileage_km", "Kilometres"], ["body_type", "Body type"], ["exterior_colour", "Exterior colour"],
  ["fuel_type", "Fuel type"], ["condition", "Condition"], ["location", "Location"],
  ["engine", "Engine (description only)"], ["drivetrain", "Drivetrain (description only)"],
  ["vin", "VIN (app records only)"], ["stock_number", "Stock # (app records only)"],
  ["carfax_no_accidents", "Carfax: no reported accidents"], ["carfax_one_owner", "Carfax: one owner"],
];
let handoffState = null;

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((c) => c !== null && c !== undefined));
  return node;
}

function fieldText(value) {
  if (value === true) return "Yes";
  if (value === false) return "No";
  if (typeof value === "number") return value.toLocaleString("en-CA");
  return value || "";
}

async function renderHandoff(draft) {
  const card = $("handoff");
  if (!card) return;
  card.hidden = !(draft.status === "draft" || draft.status === "approved");
  if (card.hidden) return;
  try {
    paintHandoff(await api("GET", `/api/drafts/${draft.id}/package`));
  } catch (error) {
    $("handoff-status").textContent = error.message;
  }
}

function paintHandoff(state) {
  handoffState = state;
  const pkg = state.package;
  const approved = current.status === "approved";
  const posting = state.posting;
  const locked = posting && posting.status !== "ready";

  let status;
  if (!approved) status = "Approve the ad to make the package for Muse.";
  else if (state.ready) status = posting && posting.status !== "ready"
    ? `${state.statuses[posting.status]}${posting.live_url ? "" : "."}` : "Ready to send to Muse.";
  else status = "Not ready yet. Fix the items marked ✗ below.";
  $("handoff-status").textContent = status;
  $("handoff-status").className = `handoff-status ${state.ready && approved ? "ok" : "hold"}`;

  // Stops: pacing, Facebook blocks, duplicates
  const stops = [...state.holds, ...state.duplicates];
  $("handoff-stops").hidden = stops.length === 0;
  $("handoff-stops-list").replaceChildren(...stops.map((m) => el("li", { textContent: m })));
  const canOverride = approved && state.duplicates.length > 0 && !state.duplicate_override;
  $("handoff-override").hidden = !canOverride;
  $("handoff-replace").hidden = !(canOverride && (state.replaceable || []).length > 0);
  const override = state.duplicate_override;
  const replaced = (override && override.replaces) || [];
  $("handoff-override-note").hidden = !override;
  if (override) $("handoff-override-note").textContent = replaced.length
    ? `Replacement: Muse deletes ${replaced.map((r) => r.title).join(", ")} first, then posts this one.`
    : `You said this is not a duplicate: ${override.reason}`;

  // Checklist
  $("handoff-checks").replaceChildren(...state.checks.map((c) => el("li", { className: c.ok ? "ok" : "bad" },
    el("span", { className: "mark", textContent: c.ok ? "✓" : "✗" }), ` ${c.label}`,
    c.ok ? null : el("div", { className: "muted small", textContent: c.detail }))));

  // Package-only details the owner can set
  for (const name of ["vin", "stock_number", "location"]) {
    const input = $(`vehicle-${name}`);
    input.value = state.vehicle[name] || "";
    input.disabled = locked;
  }
  for (const [name, options] of [["fuel_type", state.fuel_types], ["condition", state.conditions]]) {
    const select = $(`vehicle-${name}`);
    select.replaceChildren(el("option", { value: "", textContent: "Not set" }),
      ...options.map((o) => el("option", { value: o, textContent: o })));
    select.value = state.vehicle[name] || "";
    select.disabled = locked;
  }
  const fuelHint = $("vehicle-fuel-hint");
  if (fuelHint) fuelHint.hidden = !state.fuel_from_ai;
  $("vehicle-save").disabled = locked;

  // What Muse fills in on Facebook
  $("handoff-form").replaceChildren(...FORM_ROWS.map(([key, label]) => {
    const value = pkg[key];
    const empty = value === null || value === undefined || value === "";
    return el("div", { className: `form-row${empty ? " missing" : ""}` },
      el("span", { textContent: label }), el("strong", { textContent: empty ? "missing" : fieldText(value) }));
  }));
  const extra = pkg.photos_after_publish.length;
  $("handoff-photos").textContent = `Muse gets photos 1 to ${pkg.photos.length}` +
    (extra ? `. Muse takes at most ${state.muse_photo_limit} at once, so photos ${state.muse_photo_limit + 1} to ${state.muse_photo_limit + extra} are added after publishing.` : ".");

  $("copy-package").disabled = !(approved && state.ready);
  $("share-muse-photos").disabled = !(approved && state.ready);

  // Result from Muse
  $("posting").hidden = !approved;
  const select = $("posting-status");
  select.replaceChildren(...Object.entries(state.statuses).filter(([k]) => k !== "ready")
    .map(([value, text]) => el("option", { value, textContent: text })));
  select.value = posting && posting.status !== "ready" ? posting.status : "sent";
  $("posting-url").value = (posting && posting.live_url) || "";
  $("posting-note").value = (posting && posting.note) || "";
  const link = $("posting-link");
  link.hidden = !(posting && posting.live_url);
  if (posting && posting.live_url) {
    link.href = posting.live_url;
    link.textContent = `Listing ${posting.listing_id}`;
  }
  $("resend").hidden = !(approved && state.inbox_on && posting && posting.status !== "ready");
}

async function saveVehicle() {
  const body = {};
  for (const name of ["vin", "stock_number", "location", "fuel_type", "condition"]) body[name] = $(`vehicle-${name}`).value;
  try {
    paintHandoff(await api("PUT", `/api/drafts/${current.id}/vehicle`, body));
    toast("Details saved");
  } catch (error) { toast(error.message, "error"); }
}

async function overrideDuplicate() {
  const reason = prompt("This could already be on Marketplace. Why is it not a duplicate?");
  if (!reason) return;
  try {
    paintHandoff(await api("POST", `/api/drafts/${current.id}/duplicate-override`, { reason }));
  } catch (error) { toast(error.message, "error"); }
}

async function replaceLiveListing() {
  const targets = (handoffState && handoffState.replaceable) || [];
  const names = targets.map((t) => t.title).join(", ");
  if (!confirm(`Replace ${names}? Muse deletes the live listing first, then posts this ad in its place.`)) return;
  try {
    paintHandoff(await api("POST", `/api/drafts/${current.id}/duplicate-override`, { replace: true }));
    toast("Muse will replace the live listing");
  } catch (error) { toast(error.message, "error"); }
}

async function recordPosting() {
  const body = { status: $("posting-status").value, url: $("posting-url").value.trim(), note: $("posting-note").value };
  try {
    paintHandoff(await api("POST", `/api/drafts/${current.id}/posting`, body));
    toast("Saved");
  } catch (error) { toast(error.message, "error"); }
}

async function resendToMuse() {
  const note = prompt("Resend this car to Muse. Anything Muse should know? For example: delete the old listing first, then post this one.", "");
  if (note === null) return;
  try {
    paintHandoff(await api("POST", `/api/drafts/${current.id}/resend`, { note }));
    toast("Sent to Muse again");
  } catch (error) { toast(error.message, "error"); }
}

async function shareMusePhotos() {
  const limit = handoffState ? handoffState.muse_photo_limit : 10;
  const files = photoFiles ? photoFiles.slice(0, limit) : null;
  if (files && navigator.canShare && navigator.canShare({ files })) {
    try { await navigator.share({ files }); return; } catch (error) { if (error.name === "AbortError") return; }
  }
  toast("Use Download Photos above, then pick photos 1 to " + limit, "info");
}

document.addEventListener("DOMContentLoaded", () => {
  if (!$("handoff")) return;
  $("copy-package").addEventListener("click", () => copyText(JSON.stringify(handoffState.package, null, 2)));
  $("share-muse-photos").addEventListener("click", shareMusePhotos);
  $("vehicle-save").addEventListener("click", saveVehicle);
  $("handoff-override").addEventListener("click", overrideDuplicate);
  $("handoff-replace").addEventListener("click", replaceLiveListing);
  $("posting-save").addEventListener("click", recordPosting);
  $("resend-muse").addEventListener("click", resendToMuse);
});
