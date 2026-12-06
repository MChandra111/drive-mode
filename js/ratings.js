// Road ratings after a drive (taste-model Phase 2, docs/taste-model.md). Pure logic, no DOM,
// so it runs in Node tests too. The app keeps ratings on the phone and exports them as a file
// that `python scripts/ratings.py import <file>` turns into data/ratings.json entries.
import * as G from "./geo.js";

export const EXPORT_KIND = "drive-mode-ratings";
export const MIN_SECTION_M = 0.75 * G.M_PER_MI; // shorter bits of road aren't worth asking about
export const MAX_SECTIONS = 10;
export const CURVY_DEG_PER_MI = 40;

// The three buttons and the score each saves (1 never again, 3 fine, 5 the reason to go).
export const SCORES = [
  { score: 2, emoji: "👎", label: "Skip it" },
  { score: 4, emoji: "👍", label: "Good" },
  { score: 5, emoji: "🔥", label: "Loved it" },
];

// Quick reasons: what the driver taps, and the tag it saves (tags from docs/taste-model.md).
export const REASONS = [
  { tag: "sweepers", label: "Good curves" },
  { tag: "tight", label: "Tight turns" },
  { tag: "hills", label: "Hills" },
  { tag: "wooded", label: "Trees" },
  { tag: "view", label: "Views" },
  { tag: "straight", label: "Too straight" },
  { tag: "town", label: "Town" },
  { tag: "traffic", label: "Traffic" },
  { tag: "stop-signs", label: "Stop signs" },
  { tag: "rough-pavement", label: "Rough road" },
];

const DIRS = new Set(["N", "S", "E", "W", "NORTH", "SOUTH", "EAST", "WEST"]);
// 'W FM 455', 'FM-455' and 'fm 455 e' -> 'FM 455' (same rule as scripts/ratings.py norm_road).
export function normRoad(name = "") {
  const w = name.toUpperCase().replace(/[-/]/g, " ").split(/\s+/).filter(Boolean);
  while (w.length > 2 && DIRS.has(w[0])) w.shift();
  while (w.length > 2 && DIRS.has(w[w.length - 1])) w.pop();
  return w.join(" ");
}

// The name to show for a turn: the signed route number if there is one ("FM 1830"), else the street.
function roadOf(ins) {
  const num = (ins.roads || []).find((r) => /^(FM|RM|SH|TX|US|CR|PR|OK|SR|PW|PARK)[- ]?\d/i.test(r));
  if (num) return normRoad(num);
  return ins.street || (ins.roads || [])[0] || "";
}

// Bend per mile, roughly as the builder counts it: headings over 60 m chords every 20 m, summed;
// sharp corners (junction turns) left out. Only a hint for the list ("Curvy"); the real features
// are worked out by scripts/ratings.py on import.
export function degPerMile(coords, fromM, toM) {
  const cum = G.cumulative(coords);
  const len = toM - fromM;
  if (len < 200) return 0;
  const step = 20, chord = 60;
  let turn = 0, prev = null;
  for (let d = fromM; d + chord <= toM; d += step) {
    const h = G.bearing(G.pointAt(coords, cum, d), G.pointAt(coords, cum, d + chord));
    if (prev != null) {
      const t = G.angleDiff(prev, h);
      if (t < 25) turn += t; // a jump of 25+ deg in 20 m is a junction corner, not a bend
    }
    prev = h;
  }
  return (turn * step) / chord / (len / G.M_PER_MI);
}

// The roads of a built route worth rating: its turn list merged by road, in driving order.
// [{ road, fromM, toM, degPerMi, curvy }]. Short pieces are left out; if there are too many,
// the shortest go first.
export function routeSections(route, { min = MIN_SECTION_M, max = MAX_SECTIONS } = {}) {
  const ins = route.instructions || [];
  const total = route.lengthM || (route.coords?.length ? G.cumulative(route.coords).at(-1) : 0);
  const spans = [];
  for (let i = 0; i < ins.length; i++) {
    const road = roadOf(ins[i]);
    const a = ins[i].d, z = i + 1 < ins.length ? ins[i + 1].d : total;
    if (!road || z <= a) continue;
    const last = spans[spans.length - 1];
    if (last && normRoad(last.road) === normRoad(road) && last.toM === a) last.toM = z;
    else spans.push({ road, fromM: a, toM: z });
  }
  // A run of short roads in a row (a subdivision maze, a town) is one section: "Summit, Knollridge, …".
  let keep = [], run = [];
  const flush = () => {
    if (run.length && run.at(-1).toM - run[0].fromM >= min) {
      const names = [...new Set(run.map((s) => s.road))];
      keep.push({ road: names.slice(0, 3).join(", ") + (names.length > 3 ? ", …" : ""), fromM: run[0].fromM, toM: run.at(-1).toM });
    }
    run = [];
  };
  for (const s of spans) {
    if (s.toM - s.fromM >= min) { flush(); keep.push(s); continue; }
    if (run.length && run.at(-1).toM !== s.fromM) flush();
    run.push(s);
  }
  flush();
  if (keep.length > max) {
    const longest = new Set([...keep].sort((a, b) => (b.toM - b.fromM) - (a.toM - a.fromM)).slice(0, max));
    keep = keep.filter((s) => longest.has(s));
  }
  return keep.map((s) => {
    const dpm = route.coords?.length > 1 ? degPerMile(route.coords, s.fromM, s.toM) : 0;
    return { ...s, fromM: Math.round(s.fromM), toM: Math.round(s.toM), degPerMi: Math.round(dpm), curvy: dpm >= CURVY_DEG_PER_MI };
  });
}

// The route between two distances, 5 decimals (what the rating is really about; survives rebuilds).
export function sectionCoords(coords, fromM, toM) {
  const cum = G.cumulative(coords);
  const r5 = (p) => [Math.round(p[0] * 1e5) / 1e5, Math.round(p[1] * 1e5) / 1e5];
  const pts = [r5(G.pointAt(coords, cum, fromM))];
  for (let i = 0; i < coords.length; i++) if (cum[i] > fromM && cum[i] < toM) pts.push(r5(coords[i]));
  pts.push(r5(G.pointAt(coords, cum, toM)));
  return pts;
}

export const localDate = (d = new Date()) =>
  `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

// Same section of the same drive on the same day: a new tap replaces the old rating.
export const sameSection = (a, b) =>
  a.date === b.date && a.route === b.route && (a.direction || null) === (b.direction || null) && a.fromM === b.fromM && a.toM === b.toM;

// Put (or replace) a rating in the list. Returns a new list.
export function upsert(list, r) {
  const out = list.filter((x) => !sameSection(x, r));
  out.push(r);
  return out;
}

export function removeRating(list, r) {
  return list.filter((x) => !sameSection(x, r));
}

// One saved rating, in the shape scripts/ratings.py import reads.
export function makeRating({ loop, section, score, why = "", tags = [], date = localDate(), coords = null }) {
  const r = { date, route: loop.id };
  if (loop.kind === "stretch") r.direction = loop.rev ? "rev" : "fwd";
  Object.assign(r, { fromM: section.fromM, toM: section.toM, buildKey: loop.buildKey ?? null, road: section.road, score, why: why.trim(), tags: [...tags] });
  if (coords) r.coords = coords;
  return r;
}

export function exportDoc(list, now = new Date()) {
  return { kind: EXPORT_KIND, version: 1, exportedAt: now.toISOString(), ratings: list };
}

export const exportName = (now = new Date()) => `drive-mode-ratings-${localDate(now)}.json`;

// ---------------------------------------------------------------- "rate your last drive" reminders
// A drive that ended without ratings is remembered as { id, rev, at } (newest first), so the list
// page can ask once, gently, the next time it opens. Rating any of its roads, Not now, or a week
// going by clears it.
export const REMIND_MAX_MS = 7 * 24 * 3600 * 1000;
const sameDrive = (a, b) => a.id === b.id && !!a.rev === !!b.rev;
const direction = (d, stretch) => (stretch ? (d.rev ? "rev" : "fwd") : null);

// Any rating of this drive's roads made the day of the drive or later.
export function ratedSince(ratings, d, stretch = false) {
  const day = localDate(new Date(d.at));
  return ratings.some((r) => r.route === d.id && (r.direction || null) === direction(d, stretch) && r.date >= day);
}

// Remember a drive that just ended. Replaces an older reminder for the same drive; keeps 5.
export function addReminder(list, d, now = Date.now()) {
  return [{ id: d.id, rev: !!d.rev, at: d.at ?? now }, ...list.filter((x) => !sameDrive(x, d) && now - x.at < REMIND_MAX_MS)].slice(0, 5);
}

// Drop the reminder for this drive (it was rated).
export const clearReminder = (list, d) => list.filter((x) => !sameDrive(x, d));

// Not now: drop this one and anything older, so the next list page doesn't bring up an older drive.
export const dismissReminder = (list, d) => {
  const i = list.findIndex((x) => sameDrive(x, d));
  return i < 0 ? list : list.slice(0, i);
};

// The one reminder to show: the newest that's under a week old, still a known drive and not rated yet.
// isStretch(id) -> true/false, or null when the drive no longer exists.
export function pickReminder(list, ratings, isStretch, now = Date.now()) {
  for (const d of list) {
    if (now - d.at >= REMIND_MAX_MS) continue;
    const stretch = isStretch(d.id);
    if (stretch == null || ratedSince(ratings, d, stretch)) continue;
    return d;
  }
  return null;
}
