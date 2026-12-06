// Drive Mode: curvy-road loop finder and on-the-road loop follower.
import * as G from "./geo.js";
import { LoopNavigator } from "./nav.js";

// ---------------------------------------------------------------- config
const STYLES = {
  day: ["https://tiles.openfreemap.org/styles/liberty"],
  night: ["https://tiles.openfreemap.org/styles/dark", "https://tiles.openfreemap.org/styles/liberty"],
};
const BLANK_STYLE = { version: 8, sources: {}, layers: [{ id: "bg", type: "background", paint: { "background-color": "#efe9dd" } }] };
const COLORS = { maroon: "#7a1f2b", red: "#c8102e", gold: "#d4a017", done: "#9a948a" };
const TILE_CACHE = "dm-tiles";
const MAX_OFFLINE_TILES = 2900; // OpenFreeMap allows 3,000 tiles per user-started download

const app = document.getElementById("app");
const $ = (sel, root = app) => root.querySelector(sel);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

// ---------------------------------------------------------------- settings (localStorage can throw)
const settings = (() => {
  const defaults = { loopMax: 180, approachMax: 180, voice: true, theme: "auto", mapsApp: "apple" };
  let s = { ...defaults };
  try { s = { ...defaults, ...JSON.parse(localStorage.getItem("dm-settings") || "{}") }; } catch {}
  return new Proxy(s, {
    set(t, k, v) { t[k] = v; try { localStorage.setItem("dm-settings", JSON.stringify(t)); } catch {} return true; },
  });
})();
// Auto = dark from about sunset to sunrise. One point near Dallas is close enough for every loop (minutes).
const SUN_AT = [-96.8, 32.9];
const isNight = () => settings.theme === "night" || (settings.theme === "auto" && G.isDark(new Date(), ...SUN_AT));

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

// A loop's route: built file if present, otherwise straight lines between its points.
async function getRoute(loop) {
  if (routeCache.has(loop.id)) return routeCache.get(loop.id);
  let route = null;
  if (loop.routeBuilt) {
    try {
      const r = await fetch(`data/routes/${loop.id}.json`);
      if (r.ok) {
        const doc = await r.json();
        const coords = G.extractCoords(doc.coords);
        if (coords.length > 1) route = { ...doc, coords, fallback: false };
      }
    } catch {}
  }
  if (!route) {
    const pts = [loop.start, ...loop.via, loop.start];
    const coords = [];
    for (let i = 0; i < pts.length - 1; i++) {
      const n = Math.max(1, Math.ceil(G.haversine(pts[i], pts[i + 1]) / 100));
      for (let k = 0; k < n; k++) coords.push([pts[i][0] + ((pts[i + 1][0] - pts[i][0]) * k) / n, pts[i][1] + ((pts[i + 1][1] - pts[i][1]) * k) / n]);
    }
    coords.push(loop.start.slice());
    route = { coords, instructions: [], timeS: loop.loopMin * 60, fallback: true, spurs: [] };
  }
  routeCache.set(loop.id, route);
  return route;
}

const wholeTrip = (l) => (l.approachMin ?? 0) * 2 + l.loopMin;
const isLoop = (l) => l.isLoop !== false;
const kind = (l) => (isLoop(l) ? "Loop" : "One way");
function chipsHtml(l, extra = "") {
  return `<span class="chip accent">${kind(l)} ${G.fmtDuration(l.loopMin)} · ${l.loopMi} mi</span>
      ${l.approachMin != null ? `<span class="chip">${G.fmtDuration(l.approachMin)} to the start</span>
      <span class="chip">~${G.fmtDuration(wholeTrip(l))} whole trip</span>` : `<span class="chip">Drive to start not timed</span>`}
      ${l.source === "gpx" ? `<span class="chip">From GPX</span>` : ""}${extra}`;
}
const roadsLine = (l) => l.blurb || (l.roads && l.roads.length ? `Roads: ${l.roads.join(", ")}.` : "");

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
  const [view, id, opt] = h.split("/");
  const loop = loops.find((l) => l.id === id);
  currentView = (view === "loop" || view === "drive") && loop ? view : "list";
  if (currentView === "loop") await renderLoop(loop);
  else if (currentView === "drive") await renderDrive(loop, opt === "sim");
  else renderList();
  scrollTo(0, currentView === "list" ? listScrollY : 0);
}window.addEventListener("hashchange", route);
const go = (hash) => { location.hash = hash; };
const back = () => (history.length > 1 ? history.back() : go("#/"));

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
    <p class="note">Every route skips tolls, and the loops skip highways.</p>
    <section class="filters">
      <label class="slider"><span class="row">Loop length <output id="loopOut"></output></span>
        <input id="loopMax" type="range" min="30" max="180" step="30" value="${settings.loopMax}" aria-label="Loop length"></label>
      <label class="slider"><span class="row">Drive to the start <output id="apprOut"></output></span>
        <input id="apprMax" type="range" min="30" max="180" step="30" value="${settings.approachMax}" aria-label="Drive to the start"></label>
    </section>
    <p class="count" id="count"></p>
    <div class="cards" id="cards"></div>
    <section class="settings" aria-label="Settings">
      <div class="opt"><span>Night mode<span class="hint">Auto goes dark at sunset</span></span><span class="seg" id="theme">
        ${["auto", "day", "night"].map((t) => `<button data-v="${t}" aria-pressed="${settings.theme === t}">${t[0].toUpperCase() + t.slice(1)}</button>`).join("")}</span></div>
      <div class="opt"><span>Directions to the start in</span><span class="seg" id="mapsApp">
        <button data-v="apple" aria-pressed="${settings.mapsApp === "apple"}">Apple</button><button data-v="google" aria-pressed="${settings.mapsApp === "google"}">Google</button></span></div>
    </section>
  </div>`;

  const loopIn = $("#loopMax"), apprIn = $("#apprMax");
  const draw = () => {
    settings.loopMax = +loopIn.value; settings.approachMax = +apprIn.value;
    $("#loopOut").textContent = sliderLabel(settings.loopMax, "loop");
    $("#apprOut").textContent = sliderLabel(settings.approachMax, "approach");
    const fits = loops
      .filter((l) => (settings.loopMax >= 180 || l.loopMin <= settings.loopMax) && (l.approachMin ?? 0) <= (settings.approachMax >= 180 ? 185 : settings.approachMax))
      .sort((a, b) => wholeTrip(a) - wholeTrip(b) || a.order - b.order);
    $("#count").textContent = `${fits.length} of ${loops.length} loops · sorted by whole-trip time`;
    $("#cards").innerHTML = fits.length ? fits.map(card).join("") : `<div class="empty">Nothing fits those limits. Slide one of them up.</div>`;
  };
  loopIn.addEventListener("input", draw);
  apprIn.addEventListener("input", draw);
  draw();

  $("#cards").addEventListener("click", async (e) => {
    const b = e.target.closest("button[data-act]");
    if (!b) return;
    const loop = loops.find((l) => l.id === b.dataset.id);
    if (b.dataset.act === "show") go(`#/loop/${loop.id}`);
    if (b.dataset.act === "maps") openExactRoute(loop, b);
  });
  for (const id of ["theme", "mapsApp"]) {
    $(`#${id}`).addEventListener("click", (e) => {
      const b = e.target.closest("button"); if (!b) return;
      settings[id] = b.dataset.v;
      if (id === "theme") applyTheme();
      $(`#${id}`).querySelectorAll("button").forEach((x) => x.setAttribute("aria-pressed", x === b));
    });
  }
}

function card(l) {
  const text = roadsLine(l);
  return `<article class="card">
    <h2>${esc(l.name)}</h2>
    <div class="chips">
      ${chipsHtml(l, l.routeBuilt ? "" : `<span class="chip warn">No turn cues yet</span>`)}
    </div>
    ${text ? `<p class="blurb">${esc(text)}</p>` : ""}
    <p class="starts">Starts in ${esc(l.startName)}</p>
    <div class="actions">
      <button class="btn primary" data-act="show" data-id="${l.id}">Show the route</button>
      <button class="btn" data-act="maps" data-id="${l.id}">Open in Maps</button>
    </div>
  </article>`;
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
  };
  map.on("style.load", install);
  if (map.isStyleLoaded()) install();
}
const lineOf = (coords = []) => ({ type: "Feature", geometry: { type: "LineString", coordinates: coords } });
const setLine = (map, id, coords) => { (map._dmLines ??= {})[id] = coords; map.getSource(id)?.setData(lineOf(coords)); };

function fitRoute(map, coords, pad = 40) {
  const [w, s, e, n] = G.bbox(coords);
  map.fitBounds([[w, s], [e, n]], { padding: pad, duration: 0 });
}

// ---------------------------------------------------------------- loop detail view
async function renderLoop(loop) {
  document.title = `${loop.name} · Drive mode`;
  const route = await getRoute(loop);
  const notes = driverNotes(loop, route);
  const mapsName = settings.mapsApp === "apple" ? "Apple Maps" : "Google Maps";
  app.innerHTML = `
  <div class="page">
    <div class="bar"><button class="back" aria-label="Back" id="back">‹</button><h1 class="small">${esc(loop.name)}</h1></div>
    <div class="chips" style="margin-top:8px">
      ${chipsHtml(loop, route.instructions?.length ? `<span class="chip">${route.instructions.length} spoken turns</span>` : "")}
    </div>
    <div class="mapbox" id="map"></div>
    <p class="caption">Gold dot = start${route.fallback ? " · dashed = rough shape" : ""}.</p>
    ${route.fallback ? `<div class="notice"><b>Directions aren't ready for this loop yet.</b> The dashed line shows its rough shape, and there are no spoken turns.</div>` : ""}
    ${notes.length ? `<ul class="tips">${notes.map((n) => `<li>${n}</li>`).join("")}</ul>` : ""}
    ${roadsLine(loop) ? `<p class="blurb" style="margin-top:12px">${esc(roadsLine(loop))}</p>` : ""}
    <p class="starts" style="margin-top:6px">Starts in ${esc(loop.startName)}</p>
    <div class="stack">
      <button class="btn primary big" id="start">Start driving the ${isLoop(loop) ? "loop" : "route"}</button>
      <button class="btn" id="toStart">Directions to ${esc(loop.startName)} (${mapsName})</button>
      <button class="btn" id="exact">Open exact route in Google Maps</button>
      <p class="small">Opens best in the Google Maps app: mobile browsers only take 3 of the 9 pins, and Google can still drift a little between pins.</p>
      <button class="btn" id="offline">Save map for offline</button>
      <div class="progress hidden" id="offProg"><div></div></div>
      <p class="small" id="offMsg">Saves the map tiles along this loop on this device for areas with no signal.</p>
      <div class="pair">
        <button class="btn" id="gpx">Save GPX file</button>
        <button class="btn" id="sim">Preview drive</button>
      </div>
      <p class="small">GPX is for Kurviger or GPX Viewer. Preview drive plays the loop with simulated GPS so you can try the cues at home.</p>
    </div>
    ${loop.warnings?.length ? `<details class="buildnotes"><summary>Route build notes</summary>
      <p>For whoever edits the loops in <code>data/loops.json</code>. They don't affect driving.</p>
      <ul>${loop.warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul></details>` : ""}
  </div>`;

  $("#back").onclick = back;
  $("#start").onclick = () => go(`#/drive/${loop.id}`);
  $("#sim").onclick = () => go(`#/drive/${loop.id}/sim`);
  $("#toStart").onclick = () => { location.href = G.directionsToUrl(loop.start, loop.startName, settings.mapsApp === "apple"); };
  $("#exact").onclick = (e) => openExactRoute(loop, e.currentTarget);
  $("#gpx").onclick = () => saveGpx(loop, route);
  $("#offline").onclick = (e) => saveOffline(route, e.currentTarget);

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
  const repeat = G.repeatedMeters(route.spurs);
  if (repeat >= G.M_PER_MI) notes.push(`About ${mi(repeat)} mi of this ${isLoop(loop) ? "loop" : "route"} is the same road out and back.`);
  for (const w of loop.warnings || []) {
    const m = /uses ~([\d.]+) km of (toll road|highway)/.exec(w);
    if (m) notes.push(`Includes about ${mi(m[1] * 1000)} mi of ${m[2]}.`);
  }
  return notes;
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

// ---------------------------------------------------------------- offline tiles
function tileXY(lng, lat, z) {
  const n = 2 ** z;
  const x = Math.floor(((lng + 180) / 360) * n);
  const r = (lat * Math.PI) / 180;
  const y = Math.floor(((1 - Math.log(Math.tan(r) + 1 / Math.cos(r)) / Math.PI) / 2) * n);
  return [Math.min(n - 1, Math.max(0, x)), Math.min(n - 1, Math.max(0, y))];
}

function corridorTiles(coords, maxZoom) {
  const cum = G.cumulative(coords);
  const total = cum[cum.length - 1];
  const pts = [];
  for (let d = 0; d <= total; d += 150) pts.push(G.pointAt(coords, cum, d));
  const plan = [];
  for (let z = 6; z <= maxZoom; z++) {
    const ring = z >= 12 ? 1 : 0;
    const set = new Set();
    for (const [lng, lat] of pts) {
      const [x, y] = tileXY(lng, lat, z);
      for (let dx = -ring; dx <= ring; dx++) for (let dy = -ring; dy <= ring; dy++) set.add(`${z}/${x + dx}/${y + dy}`);
    }
    plan.push([...set]);
  }
  // Drop the outer ring at the highest zoom first if we're over the per-download limit.
  let all = plan.flat();
  if (all.length > MAX_OFFLINE_TILES) {
    const top = new Set(pts.map(([lng, lat]) => tileXY(lng, lat, maxZoom).join("/")).map((k) => `${maxZoom}/${k}`));
    plan[plan.length - 1] = [...top];
    all = plan.flat().slice(0, MAX_OFFLINE_TILES);
  }
  return all;
}

async function saveOffline(route, btn) {
  const msg = $("#offMsg"), bar = $("#offProg");
  if (!("caches" in window)) { msg.textContent = "This browser can't store maps offline."; return; }
  btn.disabled = true; bar.classList.remove("hidden");
  try {
    const cache = await caches.open(TILE_CACHE);
    const urls = [];
    for (const styleUrl of [...new Set([...STYLES.day, ...STYLES.night])]) {
      const res = await fetch(styleUrl); if (!res.ok) continue;
      await cache.put(styleUrl, res.clone());
      const style = await res.json();
      for (const src of Object.values(style.sources || {})) {
        if (src.type !== "vector" || !src.url) continue;
        const tj = await (await fetch(src.url)).json();
        await cache.put(src.url, new Response(JSON.stringify(tj), { headers: { "Content-Type": "application/json" } }));
        const tmpl = tj.tiles[0];
        for (const t of corridorTiles(route.coords, Math.min(14, tj.maxzoom ?? 14))) {
          const [z, x, y] = t.split("/");
          urls.push(tmpl.replace("{z}", z).replace("{x}", x).replace("{y}", y));
        }
      }
    }
    const todo = [...new Set(urls)].slice(0, MAX_OFFLINE_TILES);
    let done = 0, failed = 0;
    const worker = async () => {
      while (todo.length) {
        const u = todo.pop();
        try {
          if (!(await cache.match(u))) { const r = await fetch(u); if (r.ok) await cache.put(u, r); else failed++; }
        } catch { failed++; }
        done++;
        bar.firstElementChild.style.width = `${(100 * done) / (done + todo.length)}%`;
        msg.textContent = `Saving map… ${done} tiles`;
      }
    };
    await Promise.all([worker(), worker(), worker(), worker()]); // OpenFreeMap: max 4 parallel
    msg.textContent = failed ? `Saved ${done - failed} tiles (${failed} failed). Try again with better signal.` : `Saved ${done} map tiles for this loop. Labels appear offline once you've viewed the map here online.`;
  } catch (e) {
    msg.textContent = `Couldn't save the map: ${e.message}. You need a connection to download it.`;
  } finally {
    btn.disabled = false;
  }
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

function speak(text) {
  if (!settings.voice || !("speechSynthesis" in window) || !text) return;
  const u = new SpeechSynthesisUtterance(text);
  u.lang = "en-US"; u.rate = 1.0;
  window.speechSynthesis.speak(u);
}

async function renderDrive(loop, sim) {
  document.title = `Driving · ${loop.name}`;
  const route = await getRoute(loop);
  const nav = new LoopNavigator(route);
  app.innerHTML = `
  <div class="drive">
    <div class="mapfull" id="map"></div>
    <div class="banner quiet" id="banner">${LOOPICON}<div><div class="dist" id="bDist">${esc(loop.startName)}</div><div class="msg" id="bMsg">Waiting for GPS…</div></div></div>
    <div class="hud">
      <div class="stats">
        <div><b id="sLeft">${(route.coords.length && G.fmtMiles(nav.total)) || "–"}</b><span>loop left</span></div>
        <div><b id="sTime">${G.fmtDuration(nav.timeS / 60)}</b><span>time left</span></div>
        <div><b id="sSpeed">–</b><span>mph</span></div>
        <div id="gpsBox"><b id="sGps">–</b><span>GPS ±ft</span></div>
      </div>
      <div class="controls">
        <button class="btn" id="voice">${settings.voice ? "Voice on" : "Voice off"}</button>
        <button class="btn hidden" id="recenter">Recenter</button>
        <button class="btn hidden" id="rejoinBtn">Route me back</button>
        <button class="btn primary" id="end">End</button>
      </div>
    </div>
    <div class="overlay" id="startOv"><div class="box">
      <h2>${esc(loop.name)}</h2>
      <p>${sim ? "Preview: simulated GPS drives the loop at 6× speed." : "Mount your phone and keep this screen open. It stays awake while you drive; locking it or switching apps pauses tracking."}</p>
      ${route.fallback ? `<p><b>Rough shape only:</b> no turn cues until the route is built.</p>` : ""}
      <button class="btn primary big" id="go">${sim ? "Start preview" : "Start"}</button>
      <button class="btn" id="cancel">Back</button>
    </div></div>
  </div>`;

  let lastRaw = null;
  let map = null, me = null, meShown = false, follow = true, lastFix = null, lastHeading = 0, wasOff = false, finished = false;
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

  $("#cancel").onclick = back;
  // End takes two taps, so a bump on the mount can't throw away the drive.
  let endTimer = null;
  $("#end").onclick = (e) => {
    const b = e.currentTarget;
    if (b.classList.contains("confirm")) return go(`#/loop/${loop.id}`);
    b.classList.add("confirm"); b.textContent = "Tap again to end";
    clearTimeout(endTimer);
    endTimer = setTimeout(() => { b.classList.remove("confirm"); b.textContent = "End"; }, 3000);
  };
  cleanup.push(() => clearTimeout(endTimer));

  // Tell the CSS how tall the HUD is so map attribution sits above it, not under the buttons.
  const hud = $(".hud"), driveEl = $(".drive");
  const ro = new ResizeObserver(() => driveEl.style.setProperty("--hud-h", `${hud.offsetHeight + (innerHeight - hud.getBoundingClientRect().bottom)}px`));
  ro.observe(hud);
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
    const ahead = from.along != null && to.along != null ? to.along - from.along : null;
    if (ahead != null && ahead >= 0 && ahead < 3000) pos = G.pointAt(nav.coords, nav.cum, lerp(from.along, to.along, k));
    else pos = [lerp(from.pos[0], to.pos[0], k), lerp(from.pos[1], to.pos[1], k)];
    const st = {
      pos, along: ahead != null ? lerp(from.along, to.along, k) : to.along,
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

  function onFix(fix) {
    const s = nav.update(fix);
    const raw = [fix.lng, fix.lat];
    const pos = s.onLine && (fix.accuracy ?? 99) < 60 ? s.snapped : raw;
    // Heading: GPS course when moving; else from our own movement; else the road's direction.
    let moved = null;
    if (lastRaw && G.haversine(lastRaw, raw) > 12) { moved = G.bearing(lastRaw, raw); lastRaw = raw; }
    if (!lastRaw) lastRaw = raw;
    const gpsHeading = fix.speed > 3 && fix.heading != null && !Number.isNaN(fix.heading) ? fix.heading : null;
    const heading = gpsHeading ?? moved ?? s.routeHeading ?? lastHeading;
    lastHeading = heading;
    lastFix = { pos, speed: fix.speed };

    if (me && map) {
      if (!meShown) { me.addTo(map); meShown = true; }
      glide.drawDone = s.locked && s.onLine;
      glideTo({ pos, heading, zoom: zoomFor(fix.speed), along: s.onLine && pos === s.snapped ? s.along : null });
    }
    if (map) setLine(map, "rejoin", s.offRoute && s.rejoin ? [raw, s.rejoin.point] : []);

    $("#sLeft").textContent = G.fmtMiles(s.remaining);
    $("#sTime").textContent = G.fmtDuration(s.remainingS / 60);
    $("#sSpeed").textContent = fix.speed != null ? Math.round(fix.speed * 2.23694) : "–";
    $("#sGps").textContent = fix.accuracy != null ? Math.round(fix.accuracy * G.FT_PER_M) : "–";
    $("#gpsBox").classList.toggle("gps-bad", (fix.accuracy ?? 0) > 50);

    const banner = $("#banner");
    const set = (cls, icon, dist, msg) => {
      banner.className = `banner ${cls}`;
      banner.querySelector(".arrow").outerHTML = icon;
      $("#bDist").textContent = dist; $("#bMsg").textContent = msg;
    };

    $("#rejoinBtn").classList.toggle("hidden", !s.offRoute);
    if (s.done) {
      if (!finished) { finished = true; speak(isLoop(loop) ? `Loop complete. You're back in ${loop.startName.replace(/, [A-Z]{2}$/, "")}.` : "Route complete. You've arrived."); }
      set("done", FLAG, isLoop(loop) ? "Loop complete" : "Route complete", isLoop(loop) ? `Back in ${loop.startName}` : "You've arrived");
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
      const toStart = G.haversine(raw, loop.start);
      set("quiet", ARROW(G.bearing(raw, loop.start) - heading), G.fmtShort(toStart), `To the start in ${loop.startName}`);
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

  $("#go").onclick = () => {
    $("#startOv").classList.add("hidden");
    speak(sim ? "Preview started." : `Drive mode on. ${route.fallback ? "This loop has no turn cues yet." : "Follow the loop."}`); // first speech must come from a tap on iOS
    wake();
    follow = true;
    if (sim) return startSim();
    if (!("geolocation" in navigator)) { $("#bMsg").textContent = "This browser has no GPS access."; return; }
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
  };

  function startSim() {
    const cum = G.cumulative(route.coords);
    const total = cum[cum.length - 1];
    const speed = 22; // m/s ≈ 49 mph
    let d = -200; // start a little before the start point
    const timer = setInterval(() => {
      d += speed * 6;
      if (d > total + 50) { clearInterval(timer); return; }
      const dd = Math.max(0, Math.min(total, d));
      const p = G.pointAt(route.coords, cum, dd);
      const q = G.pointAt(route.coords, cum, Math.min(total, dd + 15));
      onFix({ lng: p[0] + (Math.random() - 0.5) * 0.00006, lat: p[1] + (Math.random() - 0.5) * 0.00006, accuracy: 8, speed, heading: G.bearing(p, q) });
    }, 1000);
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
  route();
  if ("serviceWorker" in navigator && location.protocol === "https:") navigator.serviceWorker.register("sw.js").catch(() => {});
})();
