// Loop navigation engine: matches GPS fixes to the route, tracks progress,
// detects leaving the route and decides when to speak turn cues.
// Pure logic (no DOM), so it can be tested in Node and fed simulated fixes.

import { cumulative, projectOnSegment, bearing, angleDiff, haversine, spokenDistance, M_PER_MI } from "./geo.js";

const lowerFirst = (s) => (s ? s[0].toLowerCase() + s.slice(1) : s);

// A pit stop's name and town, for the drive page and the spoken heads-up.
export const pitPlace = (p) => (p.town && !p.name.toLowerCase().includes(p.town.toLowerCase()) ? `${p.name} in ${p.town}` : p.name);

// The spoken heads-up for a pit stop (from the build: last gas before a long gap, food about halfway).
export function pitCue(p, dist) {
  const where = `in ${spokenDistance(dist)}: ${pitPlace(p)}`;
  if (p.kind === "gas") return `Last gas for ${Math.max(1, Math.round(p.gapM / M_PER_MI))} miles is ${where}.`;
  return `Food stop about halfway, ${where}.`;
}

export class LoopNavigator {
  /**
   * @param {{coords:number[][], instructions?:object[], timeS?:number, pitStops?:object[]}} route
   */
  constructor(route, opts = {}) {
    this.coords = route.coords;
    this.cum = cumulative(this.coords);
    this.total = this.cum[this.cum.length - 1];
    this.timeS = route.timeS || this.total / 15;
    this.instructions = (route.instructions || [])
      .filter((i) => typeof i.d === "number" && i.msg)
      .sort((a, b) => a.d - b.d);
    this.pitStops = (route.pitStops || []).filter((p) => typeof p.atM === "number" && p.name);
    this.segBearing = [];
    for (let i = 0; i < this.coords.length - 1; i++) this.segBearing.push(bearing(this.coords[i], this.coords[i + 1]));
    this.opts = { offRouteM: 45, offRouteFixes: 3, backOnM: 30, ...opts };
    this.reset();
  }

  // atStart: the driver is at the first pin, so the first match is never the route's last stretch
  // (a loop often comes home on the road you arrive by, and matching there would finish it).
  reset({ atStart = false } = {}) {
    this.atStart = atStart;
    this.along = null;      // metres along the route of the last good match
    this.maxAlong = 0;
    this.offCount = 0;
    this.offRoute = false;
    this.spoken = new Map(); // instruction index -> Set of stages spoken
    this.pitSaid = new Set(); // pit stops already announced
    this.done = false;
  }

  // Pick up a drive that was interrupted (app closed, phone restarted): matching resumes around
  // the saved spot, cues already passed stay quiet, and the finish still needs most of the loop driven.
  restore({ along, maxAlong } = {}) {
    this.reset();
    if (typeof along !== "number" || !Number.isFinite(along)) return;
    this.along = Math.max(0, Math.min(this.total, along));
    this.maxAlong = Math.max(this.along, Math.min(this.total, maxAlong || 0));
  }

  // Best match among segments [i0, i1]. Returns {i, along, dist, point, score}.
  _search(p, i0, i1, heading, moving) {
    let best = null;
    for (let i = Math.max(0, i0); i <= Math.min(this.coords.length - 2, i1); i++) {
      const pr = projectOnSegment(p, this.coords[i], this.coords[i + 1]);
      const along = this.cum[i] + (this.cum[i + 1] - this.cum[i]) * pr.t;
      let score = pr.dist;
      // Out-and-back stretches overlap: use direction of travel to pick the right side.
      if (moving && heading != null && angleDiff(heading, this.segBearing[i]) > 100) score += 500;
      // Prefer staying near the previous position (or near the start when not locked yet).
      score += this.along == null ? along * 0.002 : Math.abs(along - this.along) * 0.01;
      if (!best || score < best.score) best = { i, along, dist: pr.dist, point: pr.point, score };
    }
    return best;
  }

  // Nearest spot on the whole route for a moving car, without touching the tracking state.
  match(p, heading) { return this._search(p, 0, this.coords.length - 2, heading, true); }

  _segIndexAt(dist) {
    let lo = 0, hi = this.cum.length - 1;
    while (hi - lo > 1) { const mid = (lo + hi) >> 1; if (this.cum[mid] <= dist) lo = mid; else hi = mid; }
    return lo;
  }

  /**
   * @param {{lng:number, lat:number, accuracy?:number, speed?:number|null, heading?:number|null}} fix
   */
  update(fix) {
    const p = [fix.lng, fix.lat];
    const speed = fix.speed ?? null;
    const moving = speed != null && speed > 3;
    const heading = moving && fix.heading != null && !Number.isNaN(fix.heading) ? fix.heading : null;
    const acc = Math.min(fix.accuracy ?? 20, 100);
    const offM = Math.max(this.opts.offRouteM, acc * 1.2);
    const n = this.coords.length - 2;

    let m;
    if (this.along == null) {
      m = this.atStart ? this._search(p, 0, this._segIndexAt(1500), heading, moving) : null;
      if (!m || m.dist > offM) m = this._search(p, 0, this.atStart ? this._segIndexAt(this.total * 0.9) : n, heading, moving);
    } else {
      const ahead = Math.max(1500, (speed || 0) * 40 + 500);
      m = this._search(p, this._segIndexAt(this.along - 300), this._segIndexAt(this.along + ahead) + 1, heading, moving);
      if (!m || m.dist > offM) {
        // Maybe they skipped ahead or took a shortcut onto another part of the loop.
        const g = this._search(p, 0, n, heading, moving);
        if (g && g.dist <= offM) m = g;
      }
    }

    const onLine = m && m.dist <= (this.offRoute ? this.opts.backOnM + acc * 0.5 : offM);
    if (onLine) {
      this.offCount = 0;
      this.offRoute = false;
      this.along = m.along;
      this.maxAlong = Math.max(this.maxAlong, m.along);
    } else if (this.along != null) {
      this.offCount++;
      if (this.offCount >= this.opts.offRouteFixes) this.offRoute = true;
    }

    const along = this.along ?? 0;
    const remaining = Math.max(0, this.total - along);
    if (this.along != null && this.maxAlong > this.total * 0.5 && remaining < 80) this.done = true;

    const state = {
      locked: this.along != null,
      onLine: !!onLine,
      offRoute: this.offRoute,
      distFromRoute: m ? m.dist : null,
      snapped: onLine ? m.point : null,
      routeHeading: onLine ? this.segBearing[m.i] : null,
      along,
      remaining,
      remainingS: (this.timeS * remaining) / this.total,
      progress: this.total ? along / this.total : 0,
      done: this.done,
      next: null,
      rejoin: null,
      announce: null,
    };

    if (this.offRoute) {
      // Nearest point of the loop ahead of where we left it.
      const r = this._search(p, this._segIndexAt(along), this._segIndexAt(along + 8000) + 1, null, false);
      if (r) state.rejoin = { point: r.point, dist: haversine(p, r.point), bearing: bearing(p, r.point) };
      return state;
    }
    if (!state.locked || this.done) return state;

    const idx = this.instructions.findIndex((ins) => ins.d > along + 10);
    if (idx >= 0) {
      const ins = this.instructions[idx];
      const dist = ins.d - along;
      state.next = { ...ins, index: idx, dist };
      const v = speed ?? 15;
      const near = Math.max(120, v * 12);
      const far = Math.max(600, v * 45);
      const said = this.spoken.get(idx) || new Set();
      if (dist <= near && !said.has("near")) {
        said.add("near"); said.add("far");
        state.announce = ins.msg;
      } else if (dist <= far && dist > near + 150 && !said.has("far") && ins.maneuver !== "STRAIGHT") {
        said.add("far");
        state.announce = `In ${spokenDistance(dist)}, ${lowerFirst(ins.msg)}`;
      }
      this.spoken.set(idx, said);
    }
    // One heads-up about a mile before a pit stop, unless a turn cue has this fix (it waits for the next).
    if (!state.announce) {
      const v = speed ?? 15;
      const i = this.pitStops.findIndex((p, k) => !this.pitSaid.has(k) && p.atM - along > 100 && p.atM - along <= Math.max(1600, v * 60));
      if (i >= 0) {
        this.pitSaid.add(i);
        state.announce = pitCue(this.pitStops[i], this.pitStops[i].atM - along);
      }
    }
    return state;
  }
}
