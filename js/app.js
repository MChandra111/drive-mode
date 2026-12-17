// Drive Mode: curvy-road loop finder and on-the-road loop follower.
import * as G from "./geo.js";
import { LoopNavigator, pitPlace } from "./nav.js";
import { LeadIn, LOCATE_MS, ROUTER_CREDIT, fetchLead } from "./lead.js";
import * as RT from "./ratings.js";
import * as OFF from "./offline.js";
import { fmtSize } from "./tiles.js";
import * as PK from "./pick.js";
import { constructionNote } from "./construction.js";

// ---------------------------------------------------------------- config
const STYLES = {
  day: ["https://tiles.openfreemap.org/styles/liberty"],
  night: ["https://tiles.openfreemap.org/styles/dark", "https://tiles.openfreemap.org/styles/liberty"],
};
const BLANK_STYLE = { version: 8, sources: {}, layers: [{ id: "bg", type: "background", paint: { "background-color": "#efe9dd" } }] };
const COLORS = { maroon: "#7a1f2b", red: "#c8102e", gold: "#d4a017", done: "#9a948a", lead: "#2b7de9" };

const app = document.getElementById("app");
const $ = (sel, root = app) => root.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

// ---------------------------------------------------------------- settings (localStorage can throw)
const settings = (() => {
  const defaults = { loopMax: 180, approachMax: 180, voice: true, theme: "auto", mapsApp: "apple", sort: "trip", hideDriven: false, tab: "loops", pickDark: false };
  let s = { ...defaults };
  try { s = { ...defaults, ...JSON.parse(localStorage.getItem("dm-settings") || "{}") }; } catch {}
  return new Proxy(s, {
    set(t, k, v) { t[k] = v; try { localStorage.setItem("dm-settings", JSON.stringify(t)); } catch {} return true; },
  });
})();
// Auto = dark from about sunset to sunrise. One point near Dallas is close enough for every loop (minutes).
const SUN_AT = [-96.8, 32.9];
const isNight = () => settings.theme === "night" || (settings.theme === "auto" && G.isDark(new Date(), ...SUN_AT));

// ---------------------------------------------------------------- per-device stores (this phone only)
const store = {
  get(k, d) { try { const v = localStorage.getItem(k); return v == null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { if (v == null) localStorage.removeItem(k); else localStorage.setItem(k, JSON.stringify(v)); } catch {} },
};
// Drive history: { loopId: [{ at, done }] }, newest first. done = drove the whole loop.
const driveLog = {
  all: () => store.get("dm-history", {}),
  of: (id) => driveLog.all()[id] || [],
  driven: (id) => driveLog.of(id).some((e) => e.done),
  lastDone: (id) => driveLog.of(id).find((e) => e.done),
  add(id, done) { const a = driveLog.all(); a[id] = [{ at: Date.now(), done }, ...(a[id] || [])].slice(0, 20); store.set("dm-history", a); },
  clear(id) { const a = driveLog.all(); delete a[id]; store.set("dm-history", a); },
};
// A drive in progress, so it can be picked up again after iOS closes the app in the background.
const RESUME_MAX_MS = 12 * 3600 * 1000;
const savedDrive = {
  get() { const d = store.get("dm-drive", null); return d && Date.now() - d.at < RESUME_MAX_MS && loops.some((l) => l.id === d.id) ? d : null; },
  for: (id, rev = false) => { const d = savedDrive.get(); return d && d.id === id && !!d.rev === rev ? d : null; },
  set: (d) => store.set("dm-drive", d),
  clear: () => store.set("dm-drive", null),
};
// Road ratings (taste-model Phase 2): [{ date, route, direction?, fromM, toM, buildKey, road, score, why, tags, coords }].
// Exported as a file for `python scripts/ratings.py import`.
const ratingStore = {
  all: () => store.get("dm-ratings", []),
  set: (list) => store.set("dm-ratings", list),
};
// Drives that ended without ratings, newest first: the list page asks "Rate the roads on …?" once.
const unrated = {
  all: () => store.get("dm-unrated", []),
  add(l) { if (!RT.ratedSince(ratingStore.all(), { id: l.id, rev: l.rev, at: Date.now() }, isStretch(l))) store.set("dm-unrated", RT.addReminder(unrated.all(), { id: l.id, rev: l.rev })); },
  clear: (l) => store.set("dm-unrated", RT.clearReminder(unrated.all(), l)),
  dismiss: (d) => store.set("dm-unrated", RT.dismissReminder(unrated.all(), d)),
  pick() { return RT.pickReminder(unrated.all(), ratingStore.all(), (id) => { const l = loops.find((x) => x.id === id); return l ? isStretch(l) : null; }); },
};
const fmtClock = (d) => d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
const fmtDay = (ms) => new Date(ms).toLocaleDateString([], { month: "short", day: "numeric" });
const fmtAgo = (ms) => { const m = Math.round((Date.now() - ms) / 60000); return m < 2 ? "just now" : m < 60 ? `${m} min ago` : `${Math.round(m / 60)} h ago`; };

// Where you are, for "Nearest" (asked only when you pick that sort).
let here = null; // { pos: [lng, lat], at }

// ---------------------------------------------------------------- theme (whole app, maps included)
const THEME_COLOR = { day: "#7a1f2b", night: "#110d0c" };
const liveMaps = new Set();
let nightNow = null;
function applyTheme() {
  const night = isNight();
  if (night === nightNow) return;
  nightNow = night;
  document.documentElement.dataset.theme = night ? "night" : "day";
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", THEME_COLOR[night ? "night" : "day"]);
  for (const map of liveMaps) map.setStyle(STYLES[night ? "night" : "day"][0], { diff: false });
}
applyTheme();
setInterval(applyTheme, 60 * 1000); // Auto flips at dusk, even mid-drive
document.addEventListener("visibilitychange", () => document.visibilityState === "visible" && applyTheme());

// ---------------------------------------------------------------- data
let loops = [];
const routeCache = new Map();

async function loadLoops() {
  const r = await fetch("data/loops.json", { cache: "no-cache" });
  const doc = await r.json();
  loops = doc.loops;
}

// Construction reported along the drives, checked daily when the site is published. Missing is fine.
// Asked for once, when a drive's page first needs it; the page waits at most 1.5 s for it.
let works = null;
const getWorks = () => {
  works ??= fetch("data/construction.json", { cache: "no-cache" }).then((r) => (r.ok ? r.json() : null)).catch(() => null);
  return Promise.race([works, new Promise((res) => setTimeout(res, 1500, null))]);
};

// A loop's route: built file if present, otherwise straight lines between its points.
async function getRoute(loop) {
  const file = loop.rev ? `${loop.id}-rev` : loop.id;
  if (routeCache.has(file)) return routeCache.get(file);
  let route = null;
  if (loop.routeBuilt) {
    try {
      const r = await fetch(`data/routes/${file}.json`);
      if (r.ok) {
        const doc = await r.json();
        const coords = G.extractCoords(doc.coords);
        if (coords.length > 1) route = { ...doc, coords, fallback: false };
      }
    } catch {}
  }
  if (!route) {
    const pts = [loop.start, ...loop.via, loop.end || loop.start];
    const coords = [];
    for (let i = 0; i < pts.length - 1; i++) {
      const n = Math.max(1, Math.ceil(G.haversine(pts[i], pts[i + 1]) / 100));
      for (let k = 0; k < n; k++) coords.push([pts[i][0] + ((pts[i + 1][0] - pts[i][0]) * k) / n, pts[i][1] + ((pts[i + 1][1] - pts[i][1]) * k) / n]);
    }
    coords.push(pts[pts.length - 1].slice());
    route = { coords, instructions: [], timeS: loop.loopMin * 60, fallback: true, spurs: [] };
  }
  routeCache.set(file, route);
  return route;
}

const isStretch = (l) => l.kind === "stretch";
// A stretch driven the other way: same road, ends swapped. Its route file is <id>-rev.json.
function oriented(l, rev) {
  if (!isStretch(l) || !rev) return l;
  return { ...l, rev: true, start: l.end, end: l.start, startName: l.endName, endName: l.startName, via: [...l.via].reverse(),
    loopMin: l.backMin ?? l.loopMin, approachMin: l.approachEndMin ?? l.approachMin, approachEndMin: l.approachMin };
}
const dirPath = (l) => (l.rev ? `${l.id}/rev` : l.id);
const nearEnd = (l) => Math.min(l.approachMin ?? Infinity, l.approachEndMin ?? Infinity);
const wholeTrip = (l) => (isStretch(l) ? (Number.isFinite(nearEnd(l)) ? nearEnd(l) : 0) * 2 + l.loopMin * 2
  : (l.approachMin ?? 0) + l.loopMin + (l.dayTrip ? l.approachEndMin ?? l.approachMin ?? 0 : l.approachMin ?? 0));
const isLoop = (l) => l.isLoop !== false;
const kind = (l) => (isStretch(l) ? "Stretch" : l.dayTrip ? "Day trip" : isLoop(l) ? "Loop" : "One way");
const what = (l) => (isStretch(l) ? "stretch" : isLoop(l) ? "loop" : "route");
const twistyChip = (l) => (l.twisty ? `<span class="chip twisty" aria-label="Twistiness ${l.twisty} of 5" title="How twisty: ${l.twisty} of 5">Curves <i>${"●".repeat(l.twisty)}<s>${"●".repeat(5 - l.twisty)}</s></i></span>` : "");
const curvyText = (l) => (l.curvyMi == null ? "" : l.curvyMi < 1 ? "Hardly any curvy miles" : `About ${Math.round(l.curvyMi)} of ${l.loopMi} mi curvy`);
const curvyChip = (l) => (curvyText(l) ? `<span class="chip">${curvyText(l)}</span>` : "");
const savedChip = (l) => { const st = OFF.status(l.id); return st ? `<span class="chip saved">${st.complete ? "Saved offline" : "Partly saved offline"}</span>` : ""; };
const drivenChip = (l) => (driveLog.driven(l.id) ? `<span class="chip done">✓ Driven ${fmtDay(driveLog.lastDone(l.id).at)}</span>` : "");
function chipsHtml(l, extra = "") {
  if (isStretch(l)) {
    const near = nearEnd(l);
    return `<span class="chip accent">Stretch ${G.fmtDuration(l.loopMin)} each way · ${l.loopMi} mi</span>${twistyChip(l)}${curvyChip(l)}${drivenChip(l)}
      ${Number.isFinite(near) ? `<span class="chip">${G.fmtDuration(near)} from home</span>` : `<span class="chip">Drive there not timed</span>`}${extra}`;
  }
  if (l.area) return `<span class="chip accent">${kind(l)} ${G.fmtDuration(l.loopMin)} · ${l.loopMi} mi</span>${twistyChip(l)}${curvyChip(l)}${drivenChip(l)}
      <span class="chip">Around ${esc(l.area)}</span>${l.approachMin != null ? `<span class="chip">${G.fmtDuration(l.approachMin)} from home</span>` : ""}${extra}`;
  return `<span class="chip accent">${kind(l)} ${G.fmtDuration(l.loopMin)} · ${l.loopMi} mi</span>${twistyChip(l)}${curvyChip(l)}${drivenChip(l)}
      ${l.approachMin != null ? `<span class="chip">${G.fmtDuration(l.approachMin)} to the start</span>
      <span class="chip">~${G.fmtDuration(wholeTrip(l))} whole trip</span>` : `<span class="chip">Drive to start not timed</span>`}
      ${l.source === "gpx" ? `<span class="chip">From GPX</span>` : ""}${extra}`;
}
const roadsLine = (l) => l.blurb || (l.roads && l.roads.length ? `Roads: ${l.roads.join(", ")}.` : "");
// Parks, lakes and viewpoints the route passes (from the build), in the order you reach them.
// A day trip's suggested day: [time, what] rows written with its plan in docs/trips/. Only for the way it was planned.
const scheduleHtml = (l) => (l.schedule?.length && !l.rev ? `<details class="schedule" open><summary>Suggested day</summary>
  <table>${l.schedule.map(([t, what]) => `<tr><th scope="row">${esc(t)}</th><td>${esc(what)}</td></tr>`).join("")}</table></details>` : "");
const stopsLine = (l) => (l.stops?.length ? `Along the way: ${(l.rev ? [...l.stops].reverse() : l.stops).join(", ")}` : "");

// ---------------------------------------------------------------- router
let cleanup = [];
function teardown() { cleanup.forEach((fn) => { try { fn(); } catch {} }); cleanup = []; }

// Each view opens at the top, except the list, which comes back to where you left it.
if ("scrollRestoration" in history) history.scrollRestoration = "manual";
let currentView = null, listScrollY = 0;
async function route() {
  if (currentView === "list") listScrollY = scrollY;
  teardown();
  applyTheme();
  const h = location.hash.replace(/^#\/?/, "");
  const [view, id, ...opts] = h.split("/");
  const found = loops.find((l) => l.id === id);
  const loop = found && oriented(found, opts.includes("rev"));
  currentView = (view === "loop" || view === "drive" || view === "rate") && loop ? view : "list";
  if (currentView === "loop") await renderLoop(loop);
  else if (currentView === "rate") await renderRate(loop);
  else if (currentView === "drive") await renderDrive(loop, opts.includes("sim"));
  else renderList();
  scrollTo(0, currentView === "list" ? listScrollY : 0);
}
window.addEventListener("hashchange", route);
const go = (hash) => { location.hash = hash; };
// Swap the current page for another in history, so Back skips it (used to open a drive from a loop page:
// Back from the drive then returns to the list, not to a page that just leads back into the drive).
const swap = (hash) => { location.replace(hash); };
const back = () => (history.length > 1 ? history.back() : go("#/"));

// ---------------------------------------------------------------- "continue your drive" banner
function resumeHtml() {
  const d = savedDrive.get();
  const found = d && loops.find((x) => x.id === d.id);
  const l = found && oriented(found, !!d.rev);
  if (!l) return "";
  return `<div class="resume" id="resume"><div class="txt"><b>Continue ${esc(l.name)}${isStretch(l) ? ` toward ${esc(l.endName)}` : ""}?</b><span>${G.fmtMiles(d.left)} left · paused ${fmtAgo(d.at)}</span></div>
    <button class="btn primary" id="resumeGo">Continue</button><button class="x" id="resumeX" aria-label="Forget this drive">×</button></div>`;
}
function wireResume() {
  const d = savedDrive.get();
  if (!d || !$("#resume")) return;
  $("#resumeGo").onclick = () => go(`#/drive/${d.id}${d.rev ? "/rev" : ""}`);
  $("#resumeX").onclick = () => { savedDrive.clear(); $("#resume").remove(); };
}

// ---------------------------------------------------------------- "rate your last drive" banner
// Shown on the list page for the newest drive that ended without ratings (not while a drive can be continued).
const drovewhen = (ms) => { const days = Math.round((new Date().setHours(0, 0, 0, 0) - new Date(ms).setHours(0, 0, 0, 0)) / 864e5); return days < 1 ? "today" : days < 2 ? "yesterday" : `on ${fmtDay(ms)}`; };
function remindHtml() {
  const d = !savedDrive.get() && unrated.pick();
  const found = d && loops.find((x) => x.id === d.id);
  const l = found && oriented(found, !!d.rev);
  if (!l) return "";
  return `<div class="resume remind" id="remind"><div class="txt"><b>Rate the roads on ${esc(l.name)}${isStretch(l) ? ` toward ${esc(l.endName)}` : ""}?</b><span>You drove it ${drovewhen(d.at)}. A tap or two per road helps pick better drives.</span></div>
    <button class="btn gold" id="remindGo">Rate</button><button class="x" id="remindX" aria-label="Not now">×</button></div>`;
}
function wireRemind() {
  const d = $("#remind") && unrated.pick();
  if (!d) return;
  $("#remindGo").onclick = () => go(`#/rate/${d.id}${d.rev ? "/rev" : ""}`);
  $("#remindX").onclick = () => { unrated.dismiss(d); $("#remind").remove(); };
}

// ---------------------------------------------------------------- list view
function sliderLabel(v, kind) {
  if (v >= 180) return kind === "loop" ? "any" : "any (up to ~3 h)";
  return `up to ${G.fmtDuration(v)}`;
}

function renderList() {
  document.title = "Drive mode";
  app.innerHTML = `
  <div class="page">
    <div class="bar"><h1>Drive mode</h1></div>
    ${resumeHtml()}${remindHtml()}
    ${pickHtml()}
    <div class="seg tabs" id="tab" role="tablist">
      <button data-v="loops" role="tab" aria-pressed="${settings.tab !== "stretches"}">Loops</button>
      <button data-v="stretches" role="tab" aria-pressed="${settings.tab === "stretches"}">Stretches</button>
    </div>
    <p class="note" id="tabNote"></p>
    <section class="filters">
      <div id="sliders">
      <label class="slider"><span class="row">Loop length <output id="loopOut"></output></span>
        <input id="loopMax" type="range" min="30" max="180" step="30" value="${settings.loopMax}" aria-label="Loop length"></label>
      <label class="slider"><span class="row">Drive to the start <output id="apprOut"></output></span>
        <input id="apprMax" type="range" min="30" max="180" step="30" value="${settings.approachMax}" aria-label="Drive to the start"></label>
      </div>
      <div class="sortrow"><span>Sort by</span><span class="seg" id="sort">
        ${[["trip", "Trip time"], ["twisty", "Curviest"], ["near", "Nearest"]].map(([v, t]) => `<button data-v="${v}" aria-pressed="${settings.sort === v}">${t}</button>`).join("")}</span></div>
      <label class="check"><input type="checkbox" id="hideDriven" ${settings.hideDriven ? "checked" : ""}> <span id="hideLabel">Hide loops I've driven</span></label>
    </section>
    <p class="count" id="count"></p>
    <div class="cards" id="cards"></div>
    <section class="settings" aria-label="Settings">
      <div class="opt"><span>Night mode<span class="hint">Auto goes dark at sunset</span></span><span class="seg" id="theme">
        ${["auto", "day", "night"].map((t) => `<button data-v="${t}" aria-pressed="${settings.theme === t}">${t[0].toUpperCase() + t.slice(1)}</button>`).join("")}</span></div>
      <div class="opt"><span>Directions to the start in</span><span class="seg" id="mapsApp">
        <button data-v="apple" aria-pressed="${settings.mapsApp === "apple"}">Apple</button><button data-v="google" aria-pressed="${settings.mapsApp === "google"}">Google</button></span></div>
      ${ratingsOptHtml()}
      <div class="opt" id="savedOpt"></div>
    </section>
  </div>`;

  const loopIn = $("#loopMax"), apprIn = $("#apprMax");
  const draw = () => {
    settings.loopMax = +loopIn.value; settings.approachMax = +apprIn.value;
    $("#loopOut").textContent = sliderLabel(settings.loopMax, "loop");
    $("#apprOut").textContent = sliderLabel(settings.approachMax, "approach");
    const stretches = settings.tab === "stretches";
    const word = stretches ? "stretches" : "loops";
    $("#sliders").classList.toggle("hidden", stretches);
    $("#tabNote").textContent = stretches
      ? "Single roads worth driving end to end, either way: at least 15 minutes long and among the curviest near home."
      : "The drives skip tolls and the loops skip highways. Times to the start allow toll roads.";
    $("#hideLabel").textContent = `Hide ${word} I've driven`;
    const away = (l) => (here ? Math.min(G.haversine(here.pos, l.start), l.end ? G.haversine(here.pos, l.end) : Infinity) : 0);
    const bySort = {
      trip: (a, b) => wholeTrip(a) - wholeTrip(b),
      twisty: (a, b) => (b.twisty ?? 0) - (a.twisty ?? 0) || wholeTrip(a) - wholeTrip(b),
      near: (a, b) => away(a) - away(b),
    };
    const sort = settings.sort === "near" && !here ? "trip" : settings.sort;
    const pool = loops.filter((l) => (stretches ? isStretch(l) && l.qualifies !== false : !isStretch(l)));
    const fits = pool
      .filter((l) => stretches || PK.fitsLimits(l, settings))
      .filter((l) => !settings.hideDriven || !driveLog.driven(l.id))
      .sort((a, b) => bySort[sort](a, b) || a.order - b.order);
    const how = { trip: "sorted by whole-trip time", twisty: "curviest first", near: "nearest to you first" }[sort];
    $("#count").textContent = listMsg || `${fits.length} of ${pool.length} ${word} · ${how}`;
    $("#cards").innerHTML = fits.length
      ? fits.map((l) => card(l, sort === "near" ? `<span class="chip">${Math.max(1, Math.round(away(l) / G.M_PER_MI))} mi away</span>` : "")).join("")
      : `<div class="empty">${settings.hideDriven && pool.some((l) => driveLog.driven(l.id)) ? `Nothing left. Untick “Hide ${word} I've driven”${stretches ? "" : " or slide a limit up"}.` : stretches ? "No stretches yet." : "Nothing fits those limits. Slide one of them up."}</div>`;
  };
  let listMsg = "";
  const locate = () => {
    if (here && Date.now() - here.at < 10 * 60000) return draw();
    if (!("geolocation" in navigator)) { listMsg = "This browser can't share your location."; settings.sort = "trip"; return redraw(); }
    listMsg = "Finding where you are…"; draw();
    navigator.geolocation.getCurrentPosition(
      (p) => { here = { pos: [p.coords.longitude, p.coords.latitude], at: Date.now() }; listMsg = ""; if (currentView === "list") draw(); },
      (err) => {
        listMsg = err.code === 1 ? "Location is off for this site, so loops can't be sorted by distance." : "Couldn't find your location. Try again in a moment.";
        settings.sort = "trip"; if (currentView === "list") redraw();
      },
      { enableHighAccuracy: false, timeout: 15000, maximumAge: 10 * 60000 }
    );
  };
  const redraw = () => { $("#sort").querySelectorAll("button").forEach((x) => x.setAttribute("aria-pressed", x.dataset.v === settings.sort)); draw(); setTimeout(() => { listMsg = ""; }, 0); };
  loopIn.addEventListener("input", draw);
  apprIn.addEventListener("input", draw);
  $("#hideDriven").addEventListener("change", (e) => { settings.hideDriven = e.target.checked; draw(); });
  $("#tab").addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return;
    settings.tab = b.dataset.v;
    $("#tab").querySelectorAll("button").forEach((x) => x.setAttribute("aria-pressed", x === b));
    draw();
  });
  $("#sort").addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return;
    settings.sort = b.dataset.v; listMsg = "";
    $("#sort").querySelectorAll("button").forEach((x) => x.setAttribute("aria-pressed", x === b));
    if (settings.sort === "near") locate(); else draw();
  });
  if (settings.sort === "near") locate(); else draw();
  wireResume();
  wireRemind();
  wirePick();

  $("#cards").addEventListener("click", async (e) => {
    const b = e.target.closest("button[data-act]");
    if (!b) return;
    const loop = loops.find((l) => l.id === b.dataset.id);
    if (b.dataset.act === "show") go(`#/loop/${loop.id}`);
    if (b.dataset.act === "maps") openExactRoute(loop, b);
  });
  wireRatingsExport();
  wireSavedMaps(draw);
  for (const id of ["theme", "mapsApp"]) {
    $(`#${id}`).addEventListener("click", (e) => {
      const b = e.target.closest("button"); if (!b) return;
      settings[id] = b.dataset.v;
      if (id === "theme") applyTheme();
      $(`#${id}`).querySelectorAll("button").forEach((x) => x.setAttribute("aria-pressed", x === b));
    });
  }
}

function card(l, extra = "") {
  const text = roadsLine(l);
  return `<article class="card">
    <h2>${esc(l.name)}</h2>
    <div class="chips">
      ${chipsHtml(l, extra + savedChip(l) + (l.routeBuilt ? "" : `<span class="chip warn">No turn cues yet</span>`))}
    </div>
    ${text ? `<p class="blurb">${esc(text)}</p>` : ""}
    ${stopsLine(l) ? `<p class="stops">${esc(stopsLine(l))}</p>` : ""}
    <p class="starts">${isStretch(l) ? `${esc(l.startName)} ↔ ${esc(l.endName)}` : `Starts in ${esc(l.startName)}`}</p>
    <div class="actions">
      <button class="btn primary" data-act="show" data-id="${l.id}">Show the ${isStretch(l) ? "stretch" : "route"}</button>
      <button class="btn" data-act="maps" data-id="${l.id}">Open in Maps</button>
    </div>
  </article>`;
}

// ---------------------------------------------------------------- "What should I drive today?"
const PICK_TIMES = [[60, "1 h"], [120, "2 h"], [180, "3 h"], [300, "Half day"]];
function pickHtml() {
  return `<section class="pick" id="pick">
    <button class="btn gold big" id="pickGo">What should I drive today?</button>
    <div class="pickbox hidden" id="pickBox">
      <div class="pickhead"><b>How long have you got?</b><button class="x" id="pickX" aria-label="Close">×</button></div>
      <p class="hint">There and back, plus the drive.</p>
      <div class="seg tabs" id="pickTime">${PICK_TIMES.map(([v, t]) => `<button data-v="${v}" aria-pressed="false">${t}</button>`).join("")}</div>
      <label class="check"><input type="checkbox" id="pickDark" ${settings.pickDark ? "checked" : ""}> <span>Fine to drive after dark</span></label>
      <div id="pickOut"></div>
    </div>
  </section>`;
}

function wirePick() {
  const box = $("#pickBox"), out = $("#pickOut");
  let budget = null, picks = [], i = 0;
  const show = () => {
    if (!budget) { out.innerHTML = ""; return; }
    if (!picks.length) {
      const now = new Date(), { set } = G.sunTimes(now, ...SUN_AT);
      const msg = settings.pickDark ? "Nothing fits in that time. Try more time."
        : !set || set < now || G.isDark(now, ...SUN_AT) ? "It's dark out. Tick “Fine to drive after dark” to see drives."
        : `Sunset is at ${fmtClock(set)}, so nothing fits before dark. Try more time, or tick “Fine to drive after dark”.`;
      out.innerHTML = `<div class="empty">${msg}</div>`;
      return;
    }
    const p = picks[i], d = p.drive;
    const loop = PK.tripPlan(d).rev ? oriented(d, true) : d;
    out.innerHTML = `<article class="card pickcard">
      <h2>${esc(d.name)}</h2>
      <p class="why">${esc(PK.pickReason(p, { fmtClock, fmtDay }))}</p>
      <p class="starts">${kind(d)} · ${G.fmtDuration(p.total)} in all${isStretch(d) ? ` · start at ${esc(loop.startName)}` : ` · starts in ${esc(d.startName)}`}</p>
      <div class="actions">
        <button class="btn primary" data-act="open" data-path="${dirPath(loop)}">Open</button>
        <button class="btn" data-act="next" ${picks.length < 2 ? "disabled" : ""}>Another</button>
      </div>
      ${picks.length > 1 ? `<p class="count">Pick ${i + 1} of ${picks.length}</p>` : ""}
    </article>`;
  };
  const rank = () => {
    const last = {};
    for (const d of loops) { const e = driveLog.lastDone(d.id); if (e) last[d.id] = e.at; }
    picks = PK.rankPicks(loops, {
      now: Date.now(), budgetMin: budget, lastDriven: last, allowDark: settings.pickDark,
      sunset: (d) => { const { set } = G.sunTimes(new Date(), ...d.start); return set && set > new Date() ? set : null; },
    });
    i = 0; show();
  };
  $("#pickGo").addEventListener("click", () => { box.classList.toggle("hidden"); $("#pickGo").classList.toggle("hidden"); });
  $("#pickX").addEventListener("click", () => { box.classList.add("hidden"); $("#pickGo").classList.remove("hidden"); });
  $("#pickTime").addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return;
    budget = +b.dataset.v;
    $("#pickTime").querySelectorAll("button").forEach((x) => x.setAttribute("aria-pressed", x === b));
    rank();
  });
  $("#pickDark").addEventListener("change", (e) => { settings.pickDark = e.target.checked; if (budget) rank(); });
  out.addEventListener("click", (e) => {
    const b = e.target.closest("button[data-act]"); if (!b) return;
    if (b.dataset.act === "open") go(`#/loop/${b.dataset.path}`);
    if (b.dataset.act === "next") { i = (i + 1) % picks.length; show(); }
  });
}

async function openExactRoute(loop, btn) {
  if (btn) btn.disabled = true;
  const r = await getRoute(loop);
  // Navigating (not a popup) keeps iOS from blocking it after the await.
  location.href = r.fallback ? G.townMapsUrl(loop) : G.exactMapsUrl(loop.start, r.coords, isLoop(loop) ? loop.start : r.coords[r.coords.length - 1]);
}

// ---------------------------------------------------------------- map helpers
function makeMap(container, opts = {}) {
  applyTheme();
  const night = nightNow;
  const candidates = [...STYLES[night ? "night" : "day"]];
  const map = new maplibregl.Map({
    container, style: candidates.shift(), attributionControl: { compact: true },
    center: opts.center, zoom: opts.zoom ?? 9, pitch: opts.pitch ?? 0, dragRotate: !!opts.rotate,
    fadeDuration: 0,
  });
  let styled = false;
  const fallback = () => {
    if (styled) return;
    const next = candidates.shift();
    map.setStyle(next || BLANK_STYLE);
    if (!next) styled = true;
  };
  map.on("style.load", () => { styled = true; });
  map.on("error", (e) => { if (!styled && /style|Failed to fetch|NetworkError|404/i.test(String(e?.error?.message || e?.error || ""))) fallback(); });
  const t = setTimeout(() => { if (!styled) { candidates.length = 0; fallback(); } }, 9000);
  map.once("load", () => clearTimeout(t));
  liveMaps.add(map);
  map.on("remove", () => liveMaps.delete(map));
  return map;
}

// Add the route layers whenever a style (re)loads.
function addRouteLayers(map, loop, route) {
  map._dmLines ??= {};
  const install = () => {
    if (map.getSource("route")) return;
    const casing = nightNow ? "#1c1716" : "#ffffff"; // a white halo glares on the dark map
    map.addSource("route", { type: "geojson", data: { type: "Feature", geometry: { type: "LineString", coordinates: route.coords } } });
    map.addSource("done", { type: "geojson", data: lineOf(map._dmLines.done) });
    map.addSource("rejoin", { type: "geojson", data: lineOf(map._dmLines.rejoin) });
    map.addSource("start", { type: "geojson", data: { type: "Feature", geometry: { type: "Point", coordinates: loop.start } } });
    map.addLayer({ id: "route-casing", type: "line", source: "route", layout: { "line-join": "round", "line-cap": "round" }, paint: { "line-color": casing, "line-width": ["interpolate", ["linear"], ["zoom"], 8, 5, 15, 12] } });
    map.addLayer({ id: "route-line", type: "line", source: "route", layout: { "line-join": "round", "line-cap": "round" }, paint: { "line-color": COLORS.red, "line-width": ["interpolate", ["linear"], ["zoom"], 8, 3, 15, 8], ...(route.fallback ? { "line-dasharray": [2, 1.5] } : {}) } });
    map.addLayer({ id: "done-line", type: "line", source: "done", layout: { "line-join": "round", "line-cap": "round" }, paint: { "line-color": COLORS.done, "line-width": ["interpolate", ["linear"], ["zoom"], 8, 3, 15, 8] } });
    map.addLayer({ id: "rejoin-line", type: "line", source: "rejoin", paint: { "line-color": COLORS.red, "line-width": 3, "line-dasharray": [1, 1.2] } });
    map.addLayer({ id: "start-dot", type: "circle", source: "start", paint: { "circle-radius": 8, "circle-color": COLORS.gold, "circle-stroke-color": casing, "circle-stroke-width": 3 } });
    if (map._dmLines.lead?.length) setLeadLine(map, map._dmLines.lead);
  };
  map.on("style.load", install);
  if (map.isStyleLoaded()) install();
}
const lineOf = (coords = []) => ({ type: "Feature", geometry: { type: "LineString", coordinates: coords } });
const setLine = (map, id, coords) => { (map._dmLines ??= {})[id] = coords; map.getSource(id)?.setData(lineOf(coords)); };
// The blue path to the start. Added when there is one, removed after, so the router is only credited while it's in use.
function setLeadLine(map, coords) {
  (map._dmLines ??= {}).lead = coords;
  if (!map.getSource("route")) return; // style still loading: addRouteLayers draws it then
  if (map.getLayer("lead-line")) { map.removeLayer("lead-line"); map.removeSource("lead"); }
  if (!coords.length) return;
  map.addSource("lead", { type: "geojson", data: lineOf(coords), attribution: ROUTER_CREDIT });
  map.addLayer({ id: "lead-line", type: "line", source: "lead", layout: { "line-join": "round", "line-cap": "round" }, paint: { "line-color": COLORS.lead, "line-width": ["interpolate", ["linear"], ["zoom"], 8, 3, 15, 8] } }, "start-dot");
}

function fitRoute(map, coords, pad = 40) {
  const [w, s, e, n] = G.bbox(coords);
  map.fitBounds([[w, s], [e, n]], { padding: pad, duration: 0 });
}

// ---------------------------------------------------------------- loop detail view
async function renderLoop(loop) {
  document.title = `${loop.name} · Drive mode`;
  const [route, worksDoc] = await Promise.all([getRoute(loop), getWorks()]);
  const notes = driverNotes(loop, route);
  const digging = constructionNote(worksDoc, loop.rev ? `${loop.id}-rev` : loop.id, Date.now(), fmtDay);
  if (digging) notes.unshift(esc(digging));
  const mapsName = settings.mapsApp === "apple" ? "Apple Maps" : "Google Maps";
  const chipRow = () => chipsHtml(loop, (route.instructions?.length ? `<span class="chip">${route.instructions.length} spoken turns</span>` : "") + savedChip(loop));
  OFF.touch(loop.id);
  app.innerHTML = `
  <div class="page">
    <div class="bar"><button class="back" aria-label="Back" id="back">‹</button><h1 class="small">${esc(loop.name)}</h1></div>
    ${resumeHtml()}
    <div class="chips" id="chips" style="margin-top:8px">${chipRow()}</div>
    ${isStretch(loop) ? (() => {
      const base = loops.find((l) => l.id === loop.id);
      return `<div class="seg dir" id="dir" aria-label="Direction">
        <button data-rev="0" aria-pressed="${!loop.rev}">${esc(base.startName)} → ${esc(base.endName)}</button>
        <button data-rev="1" aria-pressed="${!!loop.rev}">${esc(base.endName)} → ${esc(base.startName)}</button></div>`;
    })() : ""}
    <div class="mapbox" id="map"></div>
    <p class="caption">Gold dot = start${route.fallback ? " · dashed = rough shape" : ""}.</p>
    ${route.fallback ? `<div class="notice"><b>Directions aren't ready for this ${what(loop)} yet.</b> The dashed line shows its rough shape, and there are no spoken turns.</div>` : ""}
    ${notes.length ? `<ul class="tips">${notes.map((n) => `<li>${n}</li>`).join("")}</ul>` : ""}
    ${roadsLine(loop) ? `<p class="blurb" style="margin-top:12px">${esc(roadsLine(loop))}</p>` : ""}
    ${stopsLine(loop) ? `<p class="stops" style="margin-top:6px">${esc(stopsLine(loop))}</p>` : ""}
    ${scheduleHtml(loop)}
    <p class="starts" style="margin-top:6px">Starts in ${esc(loop.startName)}${isStretch(loop) ? `, ends in ${esc(loop.endName)}` : ""}</p>
    <div class="stack">
      <button class="btn primary big" id="start">Start driving the ${what(loop)}</button>
      <button class="btn" id="toStart">Directions to ${esc(loop.startName)} (${mapsName})</button>
      <button class="btn" id="exact">Open exact route in Google Maps</button>
      <p class="small">Opens best in the Google Maps app: mobile browsers only take 3 of the 9 pins, and Google can still drift a little between pins.</p>
      <div class="stack" id="offline" style="margin-top:0"></div>
      <div class="pair">
        <button class="btn" id="gpx">Save GPX file</button>
        <button class="btn" id="sim">Preview drive</button>
      </div>
      <p class="small">GPX is for Kurviger or GPX Viewer. Preview drive plays the loop with simulated GPS so you can try the cues at home.</p>
      ${route.fallback ? "" : `<button class="btn" id="rate">Rate the roads${ratedCount(loop) ? ` (${ratedCount(loop)} rated)` : ""}</button>`}
    </div>
    <div class="history" id="history"></div>
    ${loop.warnings?.length ? `<details class="buildnotes"><summary>Route build notes</summary>
      <p>For whoever edits the loops in <code>data/loops.json</code>. They don't affect driving.</p>
      <ul>${loop.warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul></details>` : ""}
  </div>`;

  $("#back").onclick = back;
  $("#start").onclick = () => swap(`#/drive/${dirPath(loop)}`);
  $("#sim").onclick = () => swap(`#/drive/${dirPath(loop)}/sim`);
  $("#rate")?.addEventListener("click", () => go(`#/rate/${dirPath(loop)}`));
  $("#dir")?.addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b || b.getAttribute("aria-pressed") === "true") return;
    swap(`#/loop/${loop.id}${b.dataset.rev === "1" ? "/rev" : ""}`);
  });
  $("#toStart").onclick = () => { location.href = G.directionsToUrl(loop.start, loop.startName, settings.mapsApp === "apple"); };
  $("#exact").onclick = (e) => openExactRoute(loop, e.currentTarget);
  $("#gpx").onclick = () => saveGpx(loop, route);
  wireOffline(loop, route, () => { $("#chips").innerHTML = chipRow(); });
  wireResume();
  const drawHistory = () => {
    const done = driveLog.of(loop.id).filter((e) => e.done);
    $("#history").innerHTML = done.length
      ? `<span>✓ You drove this ${done.slice(0, 3).map((e) => fmtDay(e.at)).join(", ")}${done.length > 3 ? ` and ${done.length - 3} more` : ""}.</span><button class="linkbtn" id="unmark">Clear</button>`
      : `<span>Not driven yet.</span><button class="linkbtn" id="mark">Mark as driven</button>`;
    $("#mark")?.addEventListener("click", () => { driveLog.add(loop.id, true); drawHistory(); });
    $("#unmark")?.addEventListener("click", () => { driveLog.clear(loop.id); drawHistory(); });
  };
  drawHistory();

  if (!window.maplibregl) { $("#map").innerHTML = `<p class="caption" style="padding:12px">Map library didn't load. Check your connection.</p>`; return; }
  const map = makeMap($("#map"), { center: loop.start, zoom: 9 });
  cleanup.push(() => map.remove());
  map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
  addRouteLayers(map, loop, route);
  map.once("load", () => fitRoute(map, route.coords));
  fitRoute(map, route.coords);
}

// What's worth telling a driver before they set off, in plain words and miles.
// The build's technical warnings stay in the collapsed "Route build notes" at the bottom.
function driverNotes(loop, route) {
  const notes = [];
  const mi = (m) => Math.max(1, Math.round(m / G.M_PER_MI));
  const kept = (s) => !!s.kept || (s.kept === undefined && (s.curves || 0) >= 3); // out-and-backs the build kept on purpose
  const good = G.repeatedMeters(route.spurs.filter(kept));
  const dull = G.repeatedMeters(route.spurs.filter((s) => !kept(s)));
  const places = [...new Set(route.spurs.filter(kept).map((s) => s.leadsTo).filter(Boolean))];
  if (good >= G.M_PER_MI) notes.push(`Includes about ${mi(good)} mi driven out and back${places.length ? ` to ${places.join(" and ")}` : " on curvy road"}. Go further down it if you like.`);
  if (dull >= G.M_PER_MI) notes.push(`About ${mi(dull)} mi of this ${what(loop)} is the same road out and back.`);
  for (const w of loop.warnings || []) {
    const m = /uses ~([\d.]+) km of (toll road|highway)/.exec(w);
    if (m) notes.push(`Includes about ${mi(m[1] * 1000)} mi of ${m[2]}.`);
  }
  notes.push(...pitNotes(route), ...fuelNotes(loop, route));
  const sun = daylightNote(loop.start, (loop.approachMin ?? 0) + loop.loopMin, loop.approachMin != null ? "Leaving home now" : "Starting now");
  if (sun) notes.unshift(sun);
  return notes;
}

// Pit stops picked by the build: the last gas before a long stretch without any, and food about halfway.
function pitNotes(route) {
  const mile = (m) => `mile ${Math.max(1, Math.round(m / G.M_PER_MI))}`;
  const off = (p) => (p.detourS >= 120 ? `, about ${Math.round(p.detourS / 60)} min off the route` : "");
  return (route.pitStops || []).map((p) => p.kind === "gas"
    ? `<b>Last gas for about ${Math.max(1, Math.round(p.gapM / G.M_PER_MI))} mi:</b> ${esc(pitPlace(p))} (${mile(p.atM)}${off(p)}).`
    : `<b>Food about halfway:</b> ${esc(pitPlace(p))} (${mile(p.atM)}${off(p)}).`);
}

// Gas: only worth mentioning on longer loops, or when there's none close by.
function fuelNotes(loop, route) {
  if (!Array.isArray(route.fuel)) return []; // not looked up yet
  const word = what(loop);
  const total = route.lengthM || G.cumulative(route.coords).at(-1);
  const mi = (m) => Math.max(1, Math.round(m / G.M_PER_MI));
  if (!route.fuel.length) return [`No gas stations close to this ${word}. Fill up before you start.`];
  const stops = [];
  for (const f of route.fuel) if (!stops.some((s) => s.place === (f.town || f.name))) stops.push({ place: f.town || f.name, atM: f.atM });
  let gap = 0, after = null;
  const marks = [{ atM: 0, place: null }, ...stops, { atM: total, place: null }];
  for (let i = 1; i < marks.length; i++) if (marks[i].atM - marks[i - 1].atM > gap) { gap = marks[i].atM - marks[i - 1].atM; after = marks[i - 1].place; }
  const out = [];
  if (total >= 50 * G.M_PER_MI || gap >= 30 * G.M_PER_MI)
    out.push(`Gas along the way: ${stops.slice(0, 4).map((s) => `${esc(s.place)} (mile ${Math.round(s.atM / G.M_PER_MI)})`).join(", ")}${stops.length > 4 ? ", and more" : ""}.`);
  const lastGas = (route.pitStops || []).some((p) => p.kind === "gas"); // already says it, with the station
  if (gap >= 30 * G.M_PER_MI && !lastGas) out.push(`Longest stretch without gas: about ${mi(gap)} mi${after ? ` after ${esc(after)}` : " from the start"}.`);
  return out;
}

// Sunset heads-up: these are unlit country roads, often with deer.
function daylightNote(at, finishInMin, leaving) {
  const now = new Date();
  if (G.isDark(now, ...at)) return "It's dark out. These are unlit country roads, so watch for deer.";
  const { set } = G.sunTimes(now, ...at);
  if (!set || set < now) return null;
  const finish = new Date(now.getTime() + finishInMin * 60000);
  if (finish > set) return `Sunset is at ${fmtClock(set)}. ${leaving}, you'd finish around ${fmtClock(finish)}, after dark.`;
  if (set - finish < 45 * 60000) return `Sunset is at ${fmtClock(set)}. ${leaving}, you'd finish around ${fmtClock(finish)}, just before dark.`;
  return null;
}

async function saveGpx(loop, route) {
  const gpx = G.buildGpx(loop.name, route.coords);
  const name = `${loop.id}.gpx`;
  const file = new File([gpx], name, { type: "application/gpx+xml" });
  try {
    if (navigator.canShare && navigator.canShare({ files: [file] })) {
      await navigator.share({ files: [file], title: loop.name });
      return;
    }
  } catch (e) {
    if (e && e.name === "AbortError") return; // user closed the share sheet
  }
  const url = URL.createObjectURL(file);
  const a = Object.assign(document.createElement("a"), { href: url, download: name });
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}

// ---------------------------------------------------------------- save for offline (js/offline.js)
function wireOffline(loop, route, onChange) {
  const box = $("#offline");
  if (!OFF.supported()) { box.innerHTML = `<p class="small">This browser can't keep maps offline.</p>`; return; }
  const w = what(loop);
  const abs = (f) => new URL(f, location.href).href;
  const routeFiles = loop.routeBuilt ? (isStretch(loop) ? [loop.id, `${loop.id}-rev`] : [loop.id]).map((f) => abs(`data/routes/${f}.json`)) : [];
  const files = [abs("data/loops.json"), ...routeFiles];
  const styles = [...new Set([...STYLES.day, ...STYLES.night])];
  let ctrl = null;
  cleanup.push(() => ctrl?.abort()); // leaving the page stops it; what's saved stays
  const draw = (note = "") => {
    const st = OFF.status(loop.id);
    box.innerHTML = !st
      ? `<button class="btn" id="offSave">Save for offline · ${fmtSize(OFF.estimate(route.coords).bytes)}</button>
        <p class="small">${note || `Keeps the map along this ${w} and its turn cues on this phone, for places with no signal.`}</p>`
      : !st.complete
      ? `<div class="pair"><button class="btn" id="offSave">Finish saving · ${fmtSize(OFF.bytesLeft(loop.id, route.coords))}</button><button class="btn" id="offRemove">Remove</button></div>
        <p class="small">${note || `Partly saved (${st.count} of ${st.want} map pieces). Finish it while you have signal.`}</p>`
      : `<div class="history" style="margin-top:0"><span>✓ Saved for offline · ${fmtSize(st.bytes, false)}</span><button class="linkbtn" id="offRemove">Remove</button></div>
        <p class="small">${note || `Works with no signal. Goes away ${OFF.KEEP_DAYS} days after you last open this ${w}.`}</p>`;
    $("#offSave", box)?.addEventListener("click", start);
    $("#offRemove", box)?.addEventListener("click", async () => { await OFF.remove(loop.id); draw(); onChange(); });
  };
  async function start() {
    ctrl = new AbortController();
    box.innerHTML = `<div class="progress"><div></div></div><p class="small" id="offMsg">Starting…</p><button class="btn" id="offCancel">Cancel</button>`;
    $("#offCancel", box).onclick = () => ctrl.abort();
    const bar = $(".progress > div", box), msg = $("#offMsg", box);
    let note = "";
    try {
      const r = await OFF.save(loop.id, route.coords, files, styles, {
        signal: ctrl.signal,
        onProgress: ({ done, total, bytes }) => {
          bar.style.width = `${(100 * done) / Math.max(1, total)}%`;
          msg.textContent = `Saving the map… ${done} of ${total} pieces · ${fmtSize(bytes, false)}. Keep this page open.`;
        },
      });
      if (r.failed) note = `${r.failed} map pieces didn't download. Tap Finish saving with better signal.`;
    } catch (e) {
      note = e.name === "AbortError" ? "Stopped. What's saved so far stays; Finish saving gets the rest." : `Couldn't save: ${e.message}. It needs signal to download.`;
    }
    ctrl = null;
    if (!box.isConnected) return;
    draw(note);
    onChange();
  }
  draw();
}

// ---------------------------------------------------------------- rate the roads (after a drive)
const ratedCount = (loop) => ratingStore.all().filter((r) => r.route === loop.id && (r.direction ?? null) === (isStretch(loop) ? (loop.rev ? "rev" : "fwd") : null)).length;

async function renderRate(loop) {
  document.title = `Rate the roads · ${loop.name}`;
  const route = await getRoute(loop);
  const sections = route.fallback ? [] : RT.routeSections(route);
  const today = RT.localDate();
  const dir = isStretch(loop) ? (loop.rev ? "rev" : "fwd") : null;
  // Today's ratings for this drive, by section, so coming back shows what you tapped.
  const mine = (s) => ratingStore.all().find((r) => RT.sameSection(r, { date: today, route: loop.id, direction: dir, fromM: s.fromM, toM: s.toM }));
  const mi = (m) => (m / G.M_PER_MI).toFixed(1);
  app.innerHTML = `
  <div class="page rate">
    <div class="bar"><button class="back" aria-label="Back" id="back">‹</button><h1 class="small">Rate the roads<span class="sub">${esc(loop.name)}${isStretch(loop) ? ` · toward ${esc(loop.endName)}` : ""}</span></h1></div>
    ${sections.length ? `<p class="note">How was each road? Rate the ones you remember and skip the rest. Tap a road to see it on the map.</p>
    <div class="mapbox short" id="map"></div>
    <div class="rsecs" id="secs">${sections.map((s, i) => `
      <article class="rsec" data-i="${i}">
        <button class="rname" data-act="show"><b>${esc(s.road)}</b><span>Mile ${mi(s.fromM)}–${mi(s.toM)} · ${mi(s.toM - s.fromM)} mi${s.curvy ? " · curvy" : ""}</span></button>
        <div class="rscore">${RT.SCORES.map((o) => `<button data-act="score" data-score="${o.score}" aria-pressed="false" aria-label="${o.label}"><span>${o.emoji}</span>${o.label}</button>`).join("")}</div>
        <div class="rwhy hidden">
          <div class="rtags">${RT.REASONS.map((o) => `<button data-act="tag" data-tag="${o.tag}" aria-pressed="false">${o.label}</button>`).join("")}</div>
          <input type="text" data-act="why" maxlength="140" placeholder="Anything else? (optional)" enterkeyhint="done" autocomplete="off">
        </div>
      </article>`).join("")}</div>` : `<div class="empty">This ${what(loop)} has no turn list yet, so there are no roads to rate.</div>`}
    <section class="settings rexport" aria-label="Your ratings">${ratingsOptHtml(true)}</section>
  </div>`;
  $("#back").onclick = back;
  wireRatingsExport();

  const save = (card) => {
    const s = sections[+card.dataset.i];
    const pressed = card.querySelector(".rscore [aria-pressed=true]");
    const key = { date: today, route: loop.id, direction: dir, fromM: s.fromM, toM: s.toM };
    if (!pressed) { ratingStore.set(RT.removeRating(ratingStore.all(), key)); }
    else {
      const tags = [...card.querySelectorAll(".rtags [aria-pressed=true]")].map((b) => b.dataset.tag);
      const r = RT.makeRating({ loop, section: s, score: +pressed.dataset.score, tags, why: card.querySelector("input").value, date: today, coords: RT.sectionCoords(route.coords, s.fromM, s.toM) });
      ratingStore.set(RT.upsert(ratingStore.all(), r));
      unrated.clear(loop);
    }
    refreshRatingsOpt();
  };
  const paint = (card, r) => {
    card.querySelectorAll(".rscore button").forEach((b) => b.setAttribute("aria-pressed", !!r && +b.dataset.score === r.score));
    card.querySelectorAll(".rtags button").forEach((b) => b.setAttribute("aria-pressed", !!r && r.tags.includes(b.dataset.tag)));
    card.querySelector("input").value = r?.why || "";
    card.querySelector(".rwhy").classList.toggle("hidden", !r);
    card.classList.toggle("rated", !!r);
  };
  document.querySelectorAll(".rsec").forEach((card) => paint(card, mine(sections[+card.dataset.i])));

  let map = null;
  const show = (i) => {
    document.querySelectorAll(".rsec").forEach((c) => c.classList.toggle("on", +c.dataset.i === i));
    if (!map) return;
    const s = sections[i];
    const coords = RT.sectionCoords(route.coords, s.fromM, s.toM);
    setLine(map, "pick", coords);
    fitRoute(map, coords, 50);
  };
  $("#secs")?.addEventListener("click", (e) => {
    const b = e.target.closest("button[data-act]"); if (!b) return;
    const card = b.closest(".rsec");
    if (b.dataset.act === "show") return show(+card.dataset.i);
    if (b.dataset.act === "score") {
      const on = b.getAttribute("aria-pressed") !== "true"; // tap the same one again to take it back
      card.querySelectorAll(".rscore button").forEach((x) => x.setAttribute("aria-pressed", on && x === b));
      card.querySelector(".rwhy").classList.toggle("hidden", !on);
      card.classList.toggle("rated", on);
    }
    if (b.dataset.act === "tag") b.setAttribute("aria-pressed", b.getAttribute("aria-pressed") !== "true");
    save(card);
  });
  $("#secs")?.addEventListener("change", (e) => { if (e.target.matches("input")) save(e.target.closest(".rsec")); });
  $("#secs")?.addEventListener("keydown", (e) => { if (e.key === "Enter" && e.target.matches("input")) e.target.blur(); });

  if (!sections.length || !window.maplibregl) { $("#map")?.remove(); return; }
  map = makeMap($("#map"), { center: loop.start, zoom: 9 });
  cleanup.push(() => map.remove());
  addRouteLayers(map, loop, route);
  const pick = () => {
    if (map.getSource("pick")) return;
    map.addSource("pick", { type: "geojson", data: lineOf(map._dmLines?.pick) });
    map.addLayer({ id: "pick-line", type: "line", source: "pick", layout: { "line-join": "round", "line-cap": "round" }, paint: { "line-color": COLORS.gold, "line-width": ["interpolate", ["linear"], ["zoom"], 8, 5, 15, 11] } });
  };
  map.on("style.load", pick);
  if (map.isStyleLoaded()) pick();
  map.once("load", () => fitRoute(map, route.coords));
  fitRoute(map, route.coords);
}

// "Saved maps" row: how much "Save for offline" keeps on this phone, and Remove all.
function wireSavedMaps(onChange) {
  const row = $("#savedOpt");
  const draw = () => {
    const s = OFF.supported() ? OFF.summary() : { drives: 0 };
    row.innerHTML = `<span>Saved maps<span class="hint">${s.drives
      ? `${s.drives} drive${s.drives > 1 ? "s" : ""}, ${fmtSize(s.bytes, false)}. Each goes ${OFF.KEEP_DAYS} days after you last open it.`
      : "None. Save for offline is on each drive's page."}</span></span>${s.drives ? `<button class="linkbtn" id="savedClear">Remove all</button>` : ""}`;
    let t = null;
    $("#savedClear", row)?.addEventListener("click", async (e) => {
      const b = e.currentTarget;
      if (!b.dataset.armed) { b.dataset.armed = "1"; b.textContent = "Tap again to remove"; t = setTimeout(draw, 3000); return; }
      clearTimeout(t); await OFF.removeAll(); draw(); onChange();
    });
  };
  draw();
}

// "Your road ratings" row: how many are on this phone, and Share / Copy / Clear.
function ratingsOptHtml(always = false) {
  const n = ratingStore.all().length;
  if (!n && !always) return "";
  return `<div class="opt" id="ratingsOpt"><span>Road ratings<span class="hint" id="ratingsHint">${ratingsHint(n)}</span></span>
    <span class="rbtns"><button class="btn" id="rShare" ${n ? "" : "disabled"}>Share</button><button class="btn" id="rCopy" ${n ? "" : "disabled"}>Copy</button><button class="linkbtn" id="rClear" ${n ? "" : "disabled"}>Clear</button></span></div>`;
}
const ratingsHint = (n) => (n ? `${n} saved on this phone. Share the file with Claude to add them to the taste model.` : "None yet. Ratings stay on this phone until you share them.");
function refreshRatingsOpt() {
  const n = ratingStore.all().length;
  const hint = $("#ratingsHint"); if (hint) hint.textContent = ratingsHint(n);
  for (const id of ["rShare", "rCopy", "rClear"]) { const b = $(`#${id}`); if (b) b.disabled = !n; }
}
function wireRatingsExport() {
  if (!$("#ratingsOpt")) return;
  const text = () => JSON.stringify(RT.exportDoc(ratingStore.all()), null, 1) + "\n";
  const flash = (msg) => { const h = $("#ratingsHint"); if (h) { h.textContent = msg; setTimeout(refreshRatingsOpt, 4000); } };
  $("#rShare").onclick = async () => {
    const name = RT.exportName();
    const file = new File([text()], name, { type: "application/json" });
    try {
      if (navigator.canShare && navigator.canShare({ files: [file] })) { await navigator.share({ files: [file], title: "Drive Mode road ratings" }); return; }
    } catch (e) { if (e && e.name === "AbortError") return; }
    const url = URL.createObjectURL(file);
    const a = Object.assign(document.createElement("a"), { href: url, download: name });
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
  };
  $("#rCopy").onclick = async () => {
    try { await navigator.clipboard.writeText(text()); flash("Copied. Paste it into a chat with Claude."); }
    catch { flash("Couldn't copy here. Use Share instead."); }
  };
  // Two taps, like End: the ratings exist nowhere else until they're shared.
  let t = null;
  $("#rClear").onclick = (e) => {
    const b = e.currentTarget;
    if (b.dataset.armed) { ratingStore.set([]); delete b.dataset.armed; b.textContent = "Clear"; refreshRatingsOpt(); document.querySelectorAll(".rsec.rated").forEach((c) => { c.classList.remove("rated"); c.querySelector(".rwhy").classList.add("hidden"); c.querySelectorAll("[aria-pressed=true]").forEach((x) => x.setAttribute("aria-pressed", false)); }); return; }
    b.dataset.armed = "1"; b.textContent = "Tap again to delete";
    clearTimeout(t); t = setTimeout(() => { delete b.dataset.armed; b.textContent = "Clear"; }, 3000);
  };
}

// ---------------------------------------------------------------- driving view
const ARROW = (deg) => `<svg class="arrow" viewBox="0 0 56 56" aria-hidden="true"><g transform="rotate(${deg} 28 28)"><path d="M28 6 L44 24 H34 V48 H22 V24 H12 Z" fill="currentColor"/></g></svg>`;
const FLAG = `<svg class="arrow" viewBox="0 0 56 56" aria-hidden="true"><path d="M16 50 V8 M16 10 H42 L36 18 L42 26 H16" stroke="currentColor" stroke-width="4" fill="none" stroke-linejoin="round"/></svg>`;
const LOOPICON = `<svg class="arrow" viewBox="0 0 56 56" aria-hidden="true"><path d="M28 10 a18 18 0 1 1 -16 10" stroke="currentColor" stroke-width="5" fill="none" stroke-linecap="round"/><path d="M6 14 L14 22 L20 12 Z" fill="currentColor"/></svg>`;
function maneuverIcon(m = "") {
  if (m.startsWith("ARRIVE")) return FLAG;
  const map = { TURN_LEFT: -90, TURN_RIGHT: 90, BEAR_LEFT: -45, BEAR_RIGHT: 45, KEEP_LEFT: -25, KEEP_RIGHT: 25, SHARP_LEFT: -135, SHARP_RIGHT: 135, MAKE_UTURN: 180, STRAIGHT: 0 };
  if (m.startsWith("ROUNDABOUT")) return ARROW(m.includes("LEFT") ? -60 : m.includes("RIGHT") ? 60 : 0);
  return ARROW(map[m] ?? 0);
}
const ME_ICON = `<svg class="me" viewBox="0 0 34 34"><circle cx="17" cy="17" r="15" fill="#fff" opacity=".9"/><path d="M17 4 L27 28 L17 22 L7 28 Z" fill="${COLORS.maroon}" stroke="#fff" stroke-width="1.5" stroke-linejoin="round"/></svg>`;

let speakOver = false; // preview: a new cue cuts off the last one instead of queueing behind it
function speak(text) {
  if (!settings.voice || !("speechSynthesis" in window) || !text) return;
  if (speakOver) window.speechSynthesis.cancel();
  const u = new SpeechSynthesisUtterance(text);
  u.lang = "en-US"; u.rate = 1.0;
  window.speechSynthesis.speak(u);
}

const SIM_X = 15; // preview plays this many times faster than real driving

async function renderDrive(loop, sim) {
  speakOver = !!sim;
  document.title = `Driving · ${loop.name}`;
  const route = await getRoute(loop);
  if (!sim) OFF.touch(loop.id);
  const nav = new LoopNavigator(route);
  const resumable = sim ? null : savedDrive.for(loop.id, !!loop.rev);
  const sunNow = daylightNote(loop.start, resumable ? (resumable.left / nav.total) * (nav.timeS / 60) : nav.timeS / 60, resumable ? "Continuing now" : "Starting now");
  app.innerHTML = `
  <div class="drive">
    <div class="mapfull" id="map"></div>
    <div class="banner quiet" id="banner">${LOOPICON}<div><div class="dist" id="bDist">${esc(loop.startName)}</div><div class="msg" id="bMsg">Waiting for GPS…</div></div></div>
    <div class="gpswarn hidden" id="gpsWarn" role="status">Weak GPS signal: position may be off</div>
    <div class="hud">
      <div class="stats">
        <div><b id="sLeft">${(route.coords.length && G.fmtMiles(nav.total)) || "–"}</b><span id="lLeft">loop left</span></div>
        <div><b id="sTime">${G.fmtDuration(nav.timeS / 60)}</b><span id="lTime">time left</span></div>
        <div id="speedBox"><b id="sSpeed">–</b><span>mph</span></div>
        <div id="limitBox" class="limit hidden" aria-label="Speed limit"><small>LIMIT</small><b id="sLimit"></b><span>mph</span></div>
      </div>
      <div class="controls">
        <button class="btn" id="voice">${settings.voice ? "Voice on" : "Voice off"}</button>
        <button class="btn hidden" id="recenter">Recenter</button>
        <button class="btn hidden" id="skipLead">Skip to the ${what(loop)}</button>
        <button class="btn hidden" id="rejoinBtn">Route me back</button>
        <button class="btn gold hidden" id="rateBtn">Rate the roads</button>
        <button class="btn primary" id="end">End</button>
      </div>
    </div>
    <div class="overlay" id="startOv"><div class="box">
      <h2>${esc(loop.name)}</h2>
      <p>${sim ? `Preview: simulated GPS drives the loop at the speed limit, ${SIM_X}× faster than real time.` : "Mount your phone and keep this screen open. It stays awake while you drive; locking it or switching apps pauses tracking."}</p>
      ${sim ? "" : `<p class="fine">Not at the start yet? Your position goes once to OpenStreetMap's routing server to find the fastest way there.</p>`}
      ${route.fallback ? `<p><b>Rough shape only:</b> no turn cues until the route is built.</p>` : ""}
      ${!sim && sunNow ? `<p class="sun">${sunNow}</p>` : ""}
      ${resumable ? `<button class="btn primary big" id="go">Continue · ${G.fmtMiles(resumable.left)} left</button>
      <button class="btn" id="fresh">Start from the beginning</button>` : `<button class="btn primary big" id="go">${sim ? "Start preview" : "Start"}</button>`}
      <button class="btn" id="cancel">Back</button>
    </div></div>
  </div>`;

  let lastRaw = null, savedAt = 0, overCount = 0;
  let map = null, me = null, meShown = false, follow = true, lastFix = null, lastHeading = 0, wasOff = false, finished = false;
  let lead = null, lastGps = null, leadOff = false, joinedAt = 0; // lead: still on the way to the start; joinedAt: metres along the route if joined partway
  if (window.maplibregl) {
    map = makeMap($("#map"), { center: loop.start, zoom: 13, rotate: true });
    cleanup.push(() => map.remove());
    addRouteLayers(map, loop, route);
    fitRoute(map, route.coords, 80);
    const el = document.createElement("div"); el.innerHTML = ME_ICON;
    me = new maplibregl.Marker({ element: el, rotationAlignment: "map", pitchAlignment: "map" }).setLngLat(loop.start);
    const stopFollow = () => { if (lastFix) { follow = false; $("#recenter").classList.remove("hidden"); } };
    map.on("dragstart", stopFollow);
    map.on("rotatestart", (e) => { if (e.originalEvent) stopFollow(); });
  }

  $("#cancel").onclick = () => swap(`#/loop/${dirPath(loop)}`); // not started yet: back to the loop's page
  // End takes two taps, so a bump on the mount can't throw away the drive.
  let endTimer = null;
  $("#end").onclick = (e) => {
    const b = e.currentTarget;
    if (b.classList.contains("confirm")) {
      if (!sim && !lead) savedDrive.clear(); // you ended it on purpose, so don't offer to continue it
      // Drove some of it: straight on to rating the roads while they're fresh. Replace the drive in history, so Back doesn't reopen it.
      const drove = !sim && !route.fallback && (nav.maxAlong ?? 0) - joinedAt >= RT.MIN_SECTION_M;
      if (drove) unrated.add(loop); // in case the rating page gets skipped
      return swap(`#/${drove ? "rate" : "loop"}/${dirPath(loop)}`);
    }
    b.classList.add("confirm"); b.textContent = "Tap again to end";
    clearTimeout(endTimer);
    endTimer = setTimeout(() => { b.classList.remove("confirm"); b.textContent = "End"; }, 3000);
  };
  cleanup.push(() => clearTimeout(endTimer));
  $("#rateBtn").onclick = () => swap(`#/rate/${dirPath(loop)}`);

  // Tell the CSS how tall the HUD is so map attribution sits above it, not under the buttons.
  const hud = $(".hud"), driveEl = $(".drive");
  // …and how far down the banner reaches, so the weak-GPS note sits just under it however many lines it wraps to.
  const bannerEl = $("#banner");
  const ro = new ResizeObserver(() => {
    driveEl.style.setProperty("--hud-h", `${hud.offsetHeight + (innerHeight - hud.getBoundingClientRect().bottom)}px`);
    driveEl.style.setProperty("--banner-bottom", `${bannerEl.getBoundingClientRect().bottom}px`);
  });
  ro.observe(hud);
  ro.observe(bannerEl);
  cleanup.push(() => ro.disconnect());
  $("#voice").onclick = (e) => { settings.voice = !settings.voice; e.currentTarget.textContent = settings.voice ? "Voice on" : "Voice off"; if (!settings.voice) speechSynthesis?.cancel(); };
  $("#recenter").onclick = (e) => { follow = true; e.currentTarget.classList.add("hidden"); if (glide.shown) flyTo(glide.shown); };

  // Screen wake lock (re-acquired when the page becomes visible again).
  let lock = null;
  const wake = async () => { try { if ("wakeLock" in navigator && document.visibilityState === "visible") lock = await navigator.wakeLock.request("screen"); } catch {} };
  const onVis = () => { if (document.visibilityState === "visible" && $("#startOv")?.classList.contains("hidden")) wake(); };
  document.addEventListener("visibilitychange", onVis);
  cleanup.push(() => { document.removeEventListener("visibilitychange", onVis); lock?.release?.().catch(() => {}); speechSynthesis?.cancel?.(); });

  // ---- Smooth following. GPS gives about one fix a second; instead of jumping the arrow there,
  // glide it (and the camera with it) from where it's drawn now to the new fix, every animation frame.
  // On the loop it slides along the route itself, so it follows curves instead of cutting corners.
  const zoomFor = (speed) => (speed == null ? 15 : speed > 22 ? 13.6 : speed > 12 ? 14.4 : 15.2);
  const lerp = (a, b, k) => a + (b - a) * k;
  const turn = (a, b) => ((b - a + 540) % 360) - 180; // shortest signed turn a -> b
  const glide = { from: null, to: null, shown: null, t0: 0, dur: 1000, lastAt: 0, raf: 0, flyUntil: 0, doneAt: 0, drawDone: false };
  const view = (st) => ({ center: st.pos, bearing: st.heading, zoom: st.zoom, pitch: 50, padding: { top: map.getContainer().clientHeight * 0.38 } });
  function flyTo(st) { // big moves (first fix, recenter, GPS jump): one eased camera move, then resume gliding
    if (!map || !follow) return;
    glide.flyUntil = performance.now() + 900;
    map.easeTo({ ...view(st), duration: 900 });
  }
  function glideTo(target) {
    const now = performance.now();
    const gap = glide.lastAt ? now - glide.lastAt : 1000;
    glide.lastAt = now;
    const jump = !glide.shown || G.haversine(glide.shown.pos, target.pos) > 400 || gap > 5000;
    if (jump) {
      glide.from = glide.to = glide.shown = target;
      me.setLngLat(target.pos).setRotation(target.heading);
      flyTo(target);
      return;
    }
    glide.from = glide.shown;
    glide.to = target;
    glide.t0 = now;
    glide.dur = Math.min(1600, Math.max(300, gap)); // match the real fix rate, so it never stalls or races
    if (!glide.raf) glide.raf = requestAnimationFrame(frame);
  }
  function frame(now) {
    const { from, to } = glide;
    const k = Math.min(1, (now - glide.t0) / glide.dur);
    let pos;
    const ahead = from.line === to.line && from.along != null && to.along != null ? to.along - from.along : null;
    if (ahead != null && ahead >= 0 && ahead < 3000) pos = G.pointAt(to.line.coords, to.line.cum, lerp(from.along, to.along, k));
    else pos = [lerp(from.pos[0], to.pos[0], k), lerp(from.pos[1], to.pos[1], k)];
    const st = {
      pos, line: to.line, along: ahead != null ? lerp(from.along, to.along, k) : to.along,
      heading: (from.heading + turn(from.heading, to.heading) * k + 360) % 360,
      zoom: lerp(from.zoom, to.zoom, k),
    };
    glide.shown = st;
    me.setLngLat(st.pos).setRotation(st.heading);
    if (follow && now > glide.flyUntil) map.jumpTo(view(st));
    // Keep the grey "driven" line's tip on the arrow, ~10 times a second (cheap enough on a phone).
    if (glide.drawDone && st.along != null && now - glide.doneAt > 100) {
      glide.doneAt = now;
      setLine(map, "done", nav.coords.slice(0, nav._segIndexAt(st.along) + 1).concat([st.pos]));
    }
    glide.raf = k < 1 ? requestAnimationFrame(frame) : 0;
  }
  cleanup.push(() => cancelAnimationFrame(glide.raf));

  // Move the arrow (and camera) to a fix, snapped to `line` (the route's navigator, or the path to the start's)
  // when `s` says it's on it. Returns the heading.
  function place(fix, s, line) {
    const raw = [fix.lng, fix.lat];
    const pos = s?.onLine && (fix.accuracy ?? 99) < 60 ? s.snapped : raw;
    // Heading: GPS course when moving; else from our own movement; else the road's direction.
    let moved = null;
    if (lastRaw && G.haversine(lastRaw, raw) > 12) { moved = G.bearing(lastRaw, raw); lastRaw = raw; }
    if (!lastRaw) lastRaw = raw;
    const gpsHeading = fix.speed > 3 && fix.heading != null && !Number.isNaN(fix.heading) ? fix.heading : null;
    const heading = gpsHeading ?? moved ?? s?.routeHeading ?? lastHeading;
    lastHeading = heading;
    lastFix = { pos, speed: fix.speed };

    if (me && map) {
      if (!meShown) { me.addTo(map); meShown = true; }
      glide.drawDone = line === nav && s.locked && s.onLine;
      glideTo({ pos, heading, zoom: zoomFor(fix.speed), line, along: s?.onLine && pos === s.snapped ? s.along : null });
    }
    $("#gpsWarn").classList.toggle("hidden", !((fix.accuracy ?? 0) > 50));
    return heading;
  }
  const mphOf = (fix) => (fix.speed != null ? Math.round(fix.speed * 2.23694) : null);
  const set = (cls, icon, dist, msg) => {
    const banner = $("#banner");
    banner.className = `banner ${cls}`;
    banner.querySelector(".arrow").outerHTML = icon;
    $("#bDist").textContent = dist; $("#bMsg").textContent = msg;
  };

  // ---- On the way to the start (js/lead.js). `nav` sees none of these fixes, so nothing here counts as driving the route.
  const leadAbort = new AbortController();
  cleanup.push(() => leadAbort.abort());
  function startLead() {
    lead = new LeadIn(nav);
    $("#skipLead").classList.remove("hidden");
    // A parked phone can go quiet after its first rough fix: look at that one again once the wait is up.
    const t = setTimeout(() => { if (lead?.phase === "locating" && lastGps) onFix(lastGps); }, LOCATE_MS + 100);
    cleanup.push(() => clearTimeout(t));
  }
  async function askPath(fix) {
    const mine = lead;
    let path = null;
    try { path = await fetchLead([fix.lng, fix.lat], nav.coords[0], { signal: leadAbort.signal }); } catch {}
    if (lead !== mine || leadAbort.signal.aborted) return; // got there, skipped it or left the page meanwhile
    if (path) {
      mine.setPath(path);
      if (map) setLeadLine(map, path.coords);
      speak(`The start is ${G.spokenDistance(mine.path.total)} away. Follow the blue line.`);
    } else {
      mine.fail();
      const d = [lastGps.lng, lastGps.lat];
      speak(`Couldn't load the way to the start. It's ${G.spokenDistance(G.haversine(d, mine.start))} to the ${dirWord(G.bearing(d, mine.start))}. Follow the arrow.`);
    }
    onFix(lastGps);
  }
  function endLead(how) {
    lead = null;
    $("#skipLead").classList.add("hidden");
    $("#lLeft").textContent = "loop left"; $("#lTime").textContent = "time left";
    if (map) setLeadLine(map, []);
    const follow = route.fallback ? `This ${what(loop)} has no turn cues yet.` : `Follow the ${what(loop)}.`;
    if (how === "here") speak(follow);
    if (how === "arrived") speak(`You're at the start. ${follow}`);
    if (how === "joined") joinedAt = nav.along;
    if (how === "joined") speak(`You've joined the ${what(loop)} partway. ${follow}`);
  }
  $("#skipLead").onclick = () => { if (!lead) return; nav.reset(); endLead("skipped"); if (lastGps) onFix(lastGps); };
  function showLead(fix, l) {
    const s = l.path, onPath = !!s && s.locked && !s.offRoute;
    const heading = place(fix, s, lead.path);
    $("#sLeft").textContent = G.fmtMiles(onPath ? s.remaining : l.toStart);
    $("#lLeft").textContent = "to the start";
    $("#sTime").textContent = onPath ? G.fmtDuration(s.remainingS / 60) : "–";
    $("#lTime").textContent = "to get there";
    $("#sSpeed").textContent = mphOf(fix) ?? "–";
    const arrow = (msg) => set("quiet", ARROW(l.bearing - heading), G.fmtShort(l.toStart), msg);
    const there = `the start in ${loop.startName}`;
    if (lead.phase === "locating") return arrow(`To ${there}. Waiting for a better GPS fix…`);
    if (lead.phase === "loading") return arrow(`To ${there}. Finding the fastest way…`);
    if (onPath) {
      if (leadOff) { leadOff = false; speak("Back on the way to the start."); }
      if (s.next) set("", maneuverIcon(s.next.maneuver), G.fmtShort(s.next.dist), s.next.msg);
      else set("quiet", FLAG, G.fmtShort(s.remaining), `To ${there}`);
      return s.announce && speak(s.announce);
    }
    if (s && !leadOff) { leadOff = true; speak(`You've left the blue line. The start is ${G.spokenDistance(l.toStart)} to the ${dirWord(l.bearing)}.`); }
    arrow(s ? `Off the blue line. ${G.compass(l.bearing)} to ${there}` : `To ${there}`);
  }

  function onFix(fix) {
    lastGps = fix;
    if (lead) {
      const l = lead.update(fix);
      if (l.ask) askPath(fix);
      if (!l.handover) return showLead(fix, l);
      endLead(l.handover);
    }
    const s = nav.update(fix);
    const raw = [fix.lng, fix.lat];
    const heading = place(fix, s, nav);
    if (map) setLine(map, "rejoin", s.offRoute && s.rejoin ? [raw, s.rejoin.point] : []);

    $("#sLeft").textContent = G.fmtMiles(s.remaining);
    $("#sTime").textContent = G.fmtDuration(s.remainingS / 60);
    const mph = mphOf(fix);
    $("#sSpeed").textContent = mph ?? "–";
    // Posted limit for this stretch, and a quiet visual nudge when you've been 5+ over it for a few seconds.
    const limit = s.onLine ? G.limitAt(route.limits, s.along) : null;
    $("#limitBox").classList.toggle("hidden", limit == null);
    if (limit != null) $("#sLimit").textContent = limit;
    if (limit == null || mph == null || mph <= limit + 2) overCount = 0; // back under (with a little slack so it doesn't flicker)
    else if (mph >= limit + 5) overCount++;
    const over = overCount >= 3;
    $("#speedBox").classList.toggle("over", over);
    if (!sim && s.locked && !s.done && Date.now() - savedAt > 5000) {
      savedAt = Date.now();
      savedDrive.set({ id: loop.id, rev: !!loop.rev, along: nav.along, maxAlong: nav.maxAlong, left: s.remaining, at: savedAt });
    }

    $("#rejoinBtn").classList.toggle("hidden", !s.offRoute);
    if (s.done) {
      if (!finished && !sim) { driveLog.add(loop.id, true); savedDrive.clear(); if (!route.fallback) unrated.add(loop); }
      if (!finished && !route.fallback) $("#rateBtn").classList.remove("hidden");
      if (!finished) { finished = true; speak(isStretch(loop) ? `End of the stretch. You're in ${loop.endName}.` : isLoop(loop) ? `Loop complete. You're back in ${loop.startName.replace(/, [A-Z]{2}$/, "")}.` : "Route complete. You've arrived."); }
      set("done", FLAG, isStretch(loop) ? "Stretch complete" : isLoop(loop) ? "Loop complete" : "Route complete",
        isStretch(loop) ? `In ${loop.endName}. Drive it back the other way?` : isLoop(loop) ? `Back in ${loop.startName}` : "You've arrived");
      return;
    }
    if (s.offRoute) {
      const r = s.rejoin;
      if (!wasOff) speak(r ? `You've left the loop. It's ${G.spokenDistance(r.dist)} to the ${dirWord(r.bearing)}.` : "You've left the loop.");
      wasOff = true;
      $("#rejoinBtn").onclick = () => r && (location.href = G.directionsToUrl(r.point, "Back to the loop", settings.mapsApp === "apple"));
      set("off", ARROW(r ? r.bearing - heading : 0), r ? G.fmtShort(r.dist) : "Off route", r ? `Back to the loop, ${G.compass(r.bearing)}` : "Head back to the red line");
      return;
    }
    if (wasOff && s.onLine) { speak("Back on the loop."); wasOff = false; }
    if (!s.locked) {
      const toStart = G.haversine(raw, nav.coords[0]);
      set("quiet", ARROW(G.bearing(raw, nav.coords[0]) - heading), G.fmtShort(toStart), `To the start in ${loop.startName}`);
      return;
    }
    if (s.next) {
      set("", maneuverIcon(s.next.maneuver), G.fmtShort(s.next.dist), s.next.msg);
    } else {
      set("quiet", LOOPICON, G.fmtMiles(s.remaining), route.fallback ? "Follow the dashed line" : "Follow the loop");
    }
    if (s.announce) speak(s.announce);
  }

  const dirWord = (b) => ({ N: "north", NE: "northeast", E: "east", SE: "southeast", S: "south", SW: "southwest", W: "west", NW: "northwest" }[G.compass(b)]);

  $("#fresh")?.addEventListener("click", () => { savedDrive.clear(); start(false); });
  $("#go").onclick = () => start(!!resumable);
  function start(resume) {
    if (resume) nav.restore(resumable); else nav.reset();
    $("#startOv").classList.add("hidden");
    speak(sim ? "Preview started." : resume ? `Welcome back. ${G.spokenDistance(resumable.left)} to go.` : "Drive mode on."); // first speech must come from a tap on iOS
    wake();
    follow = true;
    if (sim) return startSim();
    if (!("geolocation" in navigator)) { $("#bMsg").textContent = "This browser has no GPS access."; return; }
    if (!resume) startLead(); // picking a drive back up carries on from where it stopped
    const id = navigator.geolocation.watchPosition(
      (p) => onFix({ lng: p.coords.longitude, lat: p.coords.latitude, accuracy: p.coords.accuracy, speed: p.coords.speed, heading: p.coords.heading }),
      (err) => {
        $("#bDist").textContent = "No GPS";
        $("#bMsg").textContent = err.code === 1
          ? "Location is blocked. Settings → Privacy & Security → Location Services → Safari Websites → While Using."
          : "Still looking for a GPS signal…";
      },
      { enableHighAccuracy: true, maximumAge: 0, timeout: 20000 }
    );
    cleanup.push(() => navigator.geolocation.clearWatch(id));
  }

  function startSim() {
    const cum = G.cumulative(route.coords);
    const total = cum[cum.length - 1];
    // Drive at the posted limit (45 mph where there's no data), easing between limits like a real car.
    // A fix every half second (each SIM_X / 2 s of driving), so the arrow glides instead of jumping.
    const MPH = 0.44704, TICK_MS = 500, TICK_S = SIM_X * TICK_MS / 1000;
    const target = (at) => (G.limitAt(route.limits, Math.max(0, at)) ?? 45) * MPH;
    let d = -200; // start a little before the start point
    let speed = target(0);
    const timer = setInterval(() => {
      const want = Math.min(target(d), target(d + speed * TICK_S)); // slow down before a lower limit, not after
      speed += Math.max(-2.5 * TICK_S, Math.min(1.5 * TICK_S, want - speed)); // brake harder than you accelerate (m/s²)
      d += speed * TICK_S;
      if (d > total + 50) { clearInterval(timer); return; }
      const dd = Math.max(0, Math.min(total, d));
      const p = G.pointAt(route.coords, cum, dd);
      const q = G.pointAt(route.coords, cum, Math.min(total, dd + 15));
      onFix({ lng: p[0] + (Math.random() - 0.5) * 0.00006, lat: p[1] + (Math.random() - 0.5) * 0.00006, accuracy: 8, speed, heading: G.bearing(p, q) });
    }, TICK_MS);
    cleanup.push(() => clearInterval(timer));
  }
}

// ---------------------------------------------------------------- boot
(async function boot() {
  try {
    await loadLoops();
  } catch (e) {
    app.innerHTML = `<div class="page"><div class="empty">Couldn't load the loops (${esc(e.message)}).</div></div>`;
    return;
  }
  if (!window.maplibregl) await new Promise((r) => window.addEventListener("load", r, { once: true }));
  if (OFF.supported()) await OFF.expire().catch(() => {}); // saved drives not opened in 30 days
  route();
  if ("serviceWorker" in navigator && location.protocol === "https:") navigator.serviceWorker.register("sw.js").catch(() => {});
})();
