// Guidance to the start of a drive: one fastest path from where you are to the route's first pin,
// followed until you get there. Asked for once; leaving the path never asks again.
// No DOM here, so it runs in Node tests and can be fed simulated fixes.

import { angleDiff, bearing, cumulative, haversine } from "./geo.js";
import { LoopNavigator } from "./nav.js";

// OpenStreetMap's public routing server, run by FOSSGIS (no key, light use, 1 request a second at most).
// It receives the phone's position. The owner agreed to that for this one request per drive; see CLAUDE.md.
export const ROUTER = "https://routing.openstreetmap.de/routed-car/route/v1/driving/";
export const ROUTER_CREDIT = 'Way to the start: <a href="https://routing.openstreetmap.de/about.html" target="_blank" rel="noopener">OSRM / FOSSGIS</a> · <a href="https://www.openstreetmap.org/fixthemap" target="_blank" rel="noopener">Fix the map</a>';

export const AT_START_M = 150; // this close when you tap Start: you're there, no path needed
export const ARRIVE_M = 50; // on the way: hand over this close to the pin (or at the end of the path)
const GOOD_FIX_M = 100; // the first fixes can be a mile out; wait for one this accurate…
const ROUGH_FIX_M = 1000; // …or after LOCATE_MS settle for this
export const LOCATE_MS = 8000;
const JOIN_M = 300; // driving this far along the route, off the path: you've joined it partway

const xy = (p) => `${p[0].toFixed(5)},${p[1].toFixed(5)}`;
export const leadUrl = (from, to) => `${ROUTER}${xy(from)};${xy(to)}?overview=false&steps=true&geometries=geojson`;

// ---------- The router's steps -> the cue format nav.js speaks ----------

function roadName(step) {
  const name = step.name || "", ref = (step.ref || "").split(";")[0].trim();
  if (!name || !ref || name.toLowerCase().includes(ref.toLowerCase())) return name || ref;
  return `${name}/${ref}`;
}
// "US 75 North: Historic Downtown, McKinney" -> "US 75 North"
const toward = (step) => (step.destinations || "").split(":")[0].split(",")[0].trim();
const ordinal = (n) => `${n}${["th", "st", "nd", "rd"][n % 100 > 10 && n % 100 < 14 ? 0 : n % 10] || "th"}`;

const TURNS = {
  left: ["TURN_LEFT", "Turn left"], right: ["TURN_RIGHT", "Turn right"],
  "slight left": ["BEAR_LEFT", "Bear left"], "slight right": ["BEAR_RIGHT", "Bear right"],
  "sharp left": ["SHARP_LEFT", "Turn sharp left"], "sharp right": ["SHARP_RIGHT", "Turn sharp right"],
  uturn: ["MAKE_UTURN", "Make a U-turn"],
};

// {maneuver, msg} for one step, or null when there's nothing to do (the road just changes name).
export function stepCue(step) {
  const { type = "", modifier = "", exit } = step.maneuver || {};
  const road = roadName(step), dest = toward(step);
  const onto = road ? ` onto ${road}` : dest ? ` toward ${dest}` : "";
  const signed = dest ? ` toward ${dest}` : onto;
  const side = modifier.includes("left") ? "left" : modifier.includes("right") ? "right" : "";
  const keep = side ? `KEEP_${side.toUpperCase()}` : "STRAIGHT";
  switch (type) {
    case "depart": case "notification": case "use lane": case "new name":
    case "exit roundabout": case "exit rotary":
      return null;
    case "arrive": return { maneuver: "ARRIVE", msg: "The start is ahead" };
    case "on ramp": return { maneuver: keep, msg: `Take the ramp${side ? ` on the ${side}` : ""}${signed}` };
    case "off ramp": return { maneuver: keep, msg: `Take ${step.exits ? `exit ${step.exits.split(";")[0]}` : `the exit${side ? ` on the ${side}` : ""}`}${signed}` };
    case "fork": return { maneuver: keep, msg: `Keep ${side || "straight"}${signed}` };
    case "merge": return { maneuver: "STRAIGHT", msg: `Merge${onto}` };
    case "roundabout": case "rotary":
      return { maneuver: "ROUNDABOUT_CROSS", msg: `At the roundabout, ${exit ? `take the ${ordinal(exit)} exit` : "go round"}${onto}` };
    default: { // turn, end of road, continue, roundabout turn
      const t = TURNS[modifier];
      if (!t || (type === "continue" && modifier.startsWith("slight"))) return type === "continue" || !road ? null : { maneuver: "STRAIGHT", msg: `Continue${onto}` };
      return { maneuver: t[0], msg: `${t[1]}${onto}` };
    }
  }
}

// The router's answer as a route nav.js can follow. Throws when there's no usable path in it.
export function parseLead(doc, from, to) {
  const r = doc?.code === "Ok" && doc.routes?.[0];
  const steps = r && r.legs?.flatMap((l) => l.steps || []);
  if (!steps?.length) throw new Error("no path");
  // Begin at the car and finish on the pin, so a long driveway or a car park is part of the path.
  const coords = [from.slice()], cues = [];
  const add = (p) => { const q = coords[coords.length - 1]; if (p[0] !== q[0] || p[1] !== q[1]) coords.push([p[0], p[1]]); };
  for (const s of steps) {
    const pts = s.geometry?.coordinates || [];
    if (pts.length) add(pts[0]);
    const cue = stepCue(s);
    if (cue) cues.push({ ...cue, at: coords.length - 1 });
    pts.forEach(add);
  }
  if (coords.length < 3 || haversine(coords[coords.length - 1], to) > 2000) throw new Error("path misses the start");
  add(to);
  const cum = cumulative(coords);
  return { coords, timeS: r.duration, instructions: cues.map(({ at, ...c }) => ({ ...c, d: c.maneuver === "ARRIVE" ? cum[cum.length - 1] : cum[at] })) };
}

// One request, no retry. Rejects on no signal, a slow or failed answer, or when `signal` aborts.
export async function fetchLead(from, to, { signal, timeoutMs = 12000, fetchFn = (...a) => fetch(...a) } = {}) {
  const ctl = new AbortController();
  const stop = () => ctl.abort();
  if (signal?.aborted) stop();
  signal?.addEventListener("abort", stop);
  const t = setTimeout(stop, timeoutMs);
  try {
    const res = await fetchFn(leadUrl(from, to), { signal: ctl.signal, credentials: "omit", cache: "no-store" });
    if (!res.ok) throw new Error(`router ${res.status}`);
    return parseLead(await res.json(), from, to);
  } finally {
    clearTimeout(t);
    signal?.removeEventListener("abort", stop);
  }
}

// ---------- Following it ----------

/**
 * Takes the GPS fixes until the drive itself begins; the route's own navigator sees none of them, so
 * nothing on the way there counts as driving the route. update() says what to show and, once, `handover`:
 *   "here"    at the start already when you tapped Start
 *   "arrived" reached the start
 *   "joined"  turned onto the route partway (first half) and drove along it, off the path
 * By then `nav` is set to begin from that spot.
 */
export class LeadIn {
  constructor(nav) {
    this.nav = nav;
    this.start = nav.coords[0];
    this.phase = "locating"; // -> loading -> path | arrow
    this.path = null; // LoopNavigator over the path
    this.since = null;
    this.joinFrom = null;
  }

  setPath(route) { this.path = new LoopNavigator(route); this.phase = "path"; }
  fail() { this.phase = "arrow"; }

  update(fix, now = Date.now()) {
    const p = [fix.lng, fix.lat], acc = fix.accuracy ?? 20;
    const out = { handover: null, ask: false, path: null, toStart: haversine(p, this.start), bearing: bearing(p, this.start) };
    const good = acc <= GOOD_FIX_M;
    this.since ??= now;
    if (this.phase === "locating") {
      if (good && out.toStart <= AT_START_M) return this._begin(out, "here");
      if (good || (acc <= ROUGH_FIX_M && now - this.since >= LOCATE_MS)) { this.phase = "loading"; out.ask = true; }
    }
    if (good && out.toStart <= ARRIVE_M) return this._begin(out, "arrived");
    if (this.path) {
      const s = (out.path = this.path.update(fix));
      if (good && s.onLine && s.remaining < 30) return this._begin(out, "arrived");
    }
    const along = this._joined(fix, p, !!out.path?.onLine);
    if (along != null) { this.nav.restore({ along }); out.handover = "joined"; }
    return out;
  }

  _begin(out, how) { this.nav.reset({ atStart: true }); out.handover = how; return out; }

  // Metres along the route once you've clearly set off along it; null until then. While you're on the path
  // it doesn't count (the path may use the same road), nor in the second half: that's a loop's way home.
  _joined(fix, p, onPath) {
    const m = !onPath && fix.speed > 3 && fix.heading != null && !Number.isNaN(fix.heading) ? this.nav.match(p, fix.heading) : null;
    if (!m || m.dist > 45 || angleDiff(fix.heading, this.nav.segBearing[m.i]) > 60 || m.along > this.nav.total / 2) { this.joinFrom = null; return null; }
    if (this.joinFrom == null || m.along < this.joinFrom) this.joinFrom = m.along;
    return m.along - this.joinFrom >= JOIN_M ? m.along : null;
  }
}
