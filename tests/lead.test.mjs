// Run with: node --test tests/*.test.mjs
// All positions are made up, in open country near Davis, OK.
import { test } from "node:test";
import assert from "node:assert/strict";
import * as G from "../js/geo.js";
import { LoopNavigator } from "../js/nav.js";
import { LeadIn, fetchLead, leadUrl, parseLead, stepCue } from "../js/lead.js";

const S = [-97.12, 34.5]; // the first pin
const at = (x, y) => [S[0] + x / (111320 * Math.cos((34.5 * Math.PI) / 180)), S[1] + y / 110574]; // metres east, north of it
const line = (...pts) => {
  const out = [at(...pts[0])];
  for (let i = 1; i < pts.length; i++) {
    const [a, b] = [pts[i - 1], pts[i]], n = Math.ceil(Math.hypot(b[0] - a[0], b[1] - a[1]) / 100);
    for (let k = 1; k <= n; k++) out.push(at(a[0] + ((b[0] - a[0]) * k) / n, a[1] + ((b[1] - a[1]) * k) / n));
  }
  return out;
};
// A square loop: east, north, west, then home down the road from the north.
const LOOP = line([0, 0], [5000, 0], [5000, 3000], [0, 3000], [0, 0]);
const fixes = (coords, speed = 20) => {
  const cum = G.cumulative(coords), out = [];
  for (let d = 0; d <= cum[cum.length - 1]; d += speed) {
    const p = G.pointAt(coords, cum, d), q = G.pointAt(coords, cum, d + 10), back = G.pointAt(coords, cum, d - 10);
    out.push({ lng: p[0], lat: p[1], accuracy: 8, speed, heading: G.bearing(back, q) });
  }
  return out;
};
const parked = (x, y, accuracy = 8) => ({ lng: at(x, y)[0], lat: at(x, y)[1], accuracy, speed: 0, heading: null });
const step = (type, modifier, coords, extra = {}) => ({ name: "", maneuver: { type, modifier }, geometry: { coordinates: coords }, ...extra });
// South along a farm road, then east to the pin.
const doc = () => ({ code: "Ok", routes: [{ duration: 300, distance: 5000, legs: [{ steps: [
  step("depart", "left", line([-3000, 2000], [-3000, 0]), { name: "Farm Road" }),
  step("turn", "left", line([-3000, 0], [-20, 0]), { name: "Main Street", ref: "FM 9" }),
  step("arrive", "", [at(-20, 0), at(-20, 0)]),
] }] }] });
const HOME = at(-3060, 2000); // 60 m off the road

test("the request carries only the two points", () => {
  assert.equal(leadUrl([-97.1234567, 34.5], S),
    "https://routing.openstreetmap.de/routed-car/route/v1/driving/-97.12346,34.50000;-97.12000,34.50000?overview=false&steps=true&geometries=geojson");
});

test("router steps become spoken cues", () => {
  const cue = (type, modifier, extra) => stepCue(step(type, modifier, [], extra))?.msg ?? null;
  assert.equal(cue("turn", "left", { name: "Main Street", ref: "FM 9" }), "Turn left onto Main Street/FM 9");
  assert.equal(cue("end of road", "slight right", { name: "FM 9", ref: "FM 9" }), "Bear right onto FM 9");
  assert.equal(cue("on ramp", "straight", { destinations: "I 35E South, US 77 South" }), "Take the ramp toward I 35E South");
  assert.equal(cue("off ramp", "slight right", { exits: "29", destinations: "15th Street" }), "Take exit 29 toward 15th Street");
  assert.equal(cue("fork", "slight left", { destinations: "US 75 North: Historic Downtown, McKinney" }), "Keep left toward US 75 North");
  assert.equal(cue("merge", "slight left", { ref: "I 35E; US 77" }), "Merge onto I 35E");
  assert.equal(cue("continue", "uturn"), "Make a U-turn");
  assert.equal(cue("new name", "straight", { name: "Elm" }), null);
  assert.equal(cue("continue", "slight left", { name: "Elm" }), null);
  const r = stepCue({ name: "Elm", maneuver: { type: "roundabout", modifier: "right", exit: 2 } });
  assert.deepEqual(r, { maneuver: "ROUNDABOUT_CROSS", msg: "At the roundabout, take the 2nd exit onto Elm" });
});

test("the path runs from the car to the pin, cues measured along it", () => {
  const p = parseLead(doc(), HOME, S);
  assert.deepEqual(p.coords[0], HOME);
  assert.deepEqual(p.coords[p.coords.length - 1], S);
  assert.deepEqual(p.instructions.map((i) => i.maneuver), ["TURN_LEFT", "ARRIVE"]);
  assert.ok(Math.abs(p.instructions[0].d - 2060) < 21, `turn at ${p.instructions[0].d}`);
  assert.ok(Math.abs(p.instructions[1].d - 5060) < 51);
  assert.throws(() => parseLead({ code: "NoRoute" }, HOME, S));
  assert.throws(() => parseLead(doc(), HOME, at(0, 9000)), /misses/);
});

test("a failed, slow or abandoned request rejects after one try", async () => {
  let calls = 0;
  const reply = (r) => ({ fetchFn: async () => { calls++; return r; } });
  const hang = (_, { signal }) => new Promise((_, no) => { if (signal.aborted) no(new Error("aborted")); signal.addEventListener("abort", () => no(new Error("aborted"))); });
  assert.equal((await fetchLead(HOME, S, reply({ ok: true, json: async () => doc() }))).timeS, 300);
  await assert.rejects(fetchLead(HOME, S, reply({ ok: false, status: 429 })), /429/);
  assert.equal(calls, 2);
  await assert.rejects(fetchLead(HOME, S, { fetchFn: async () => { throw new TypeError("Failed to fetch"); } }));
  await assert.rejects(fetchLead(HOME, S, { fetchFn: hang, timeoutMs: 5 }), /aborted/);
  await assert.rejects(fetchLead(HOME, S, { fetchFn: hang, signal: AbortSignal.abort() }), /aborted/);
});

test("far away: asks once, follows the path, hands over at the pin with nothing driven", () => {
  const nav = new LoopNavigator({ coords: LOOP }), lead = new LeadIn(nav);
  assert.equal(lead.update(parked(-3060, 2000)).ask, true);
  assert.equal(lead.update(parked(-3060, 2000)).ask, false);
  const p = parseLead(doc(), HOME, S);
  lead.setPath(p);
  const said = [];
  let how = null;
  for (const f of fixes(p.coords)) {
    const l = lead.update(f);
    assert.equal(l.ask, false);
    if (l.path?.announce) said.push(l.path.announce);
    if ((how = l.handover)) break;
    assert.equal(nav.along, null);
    assert.equal(nav.maxAlong, 0);
  }
  assert.equal(how, "arrived");
  assert.ok(said.includes("Turn left onto Main Street/FM 9"), said.join(" | "));
  assert.equal(nav.maxAlong, 0);
});

test("leaving the path points at the start and never asks again; coming back resumes it", () => {
  const lead = new LeadIn(new LoopNavigator({ coords: LOOP }));
  lead.update(parked(-3060, 2000));
  lead.setPath(parseLead(doc(), HOME, S));
  let l;
  for (const f of fixes(line([-3000, 1900], [-3000, 1000], [-4500, 1000]))) { l = lead.update(f); assert.equal(l.ask, false); }
  assert.equal(l.path.offRoute, true);
  assert.equal(G.compass(l.bearing), "E");
  for (const f of fixes(line([-4500, 1000], [-3000, 1000], [-3000, 500]))) l = lead.update(f);
  assert.equal(l.path.offRoute, false);
});

test("already at the start: no request", () => {
  const l = new LeadIn(new LoopNavigator({ coords: LOOP })).update(parked(-120, 0));
  assert.equal(l.handover, "here");
  assert.equal(l.ask, false);
});

test("a rough first fix waits, then is good enough after 8 s", () => {
  const lead = new LeadIn(new LoopNavigator({ coords: LOOP }));
  assert.equal(lead.update(parked(-60, 0, 800), 0).handover, null); // could be anywhere near: don't call it arrived
  assert.equal(lead.update(parked(-3060, 2000, 800), 5000).ask, false);
  assert.equal(lead.update(parked(-3060, 2000, 800), 8000).ask, true);
  assert.equal(new LeadIn(new LoopNavigator({ coords: LOOP })).update(parked(-3060, 2000, 3000), 9e9).ask, false);
});

test("a reversed stretch leads to its own first pin", () => {
  const road = line([0, 0], [6000, 0]);
  const rev = new LeadIn(new LoopNavigator({ coords: [...road].reverse() }));
  assert.equal(rev.update(parked(0, 0)).ask, true); // the other end is 6 km away
  assert.equal(new LeadIn(new LoopNavigator({ coords: [...road].reverse() })).update(parked(6000, 0)).handover, "here");
});

test("joining the route partway hands over there", () => {
  const nav = new LoopNavigator({ coords: LOOP }), lead = new LeadIn(nav);
  lead.update(parked(2000, -3000));
  lead.fail();
  let how = null;
  for (const f of fixes(line([2000, -3000], [2000, 0], [4000, 0]))) if ((how = lead.update(f).handover)) break;
  assert.equal(how, "joined");
  assert.ok(nav.along > 2250 && nav.along < 2450, `joined at ${nav.along}`);
});

test("crossing the route, or driving it backwards or home along its last stretch, isn't joining it", () => {
  for (const way of [line([2000, -3000], [2000, 2500]), line([4000, 0], [300, 0]), line([0, 2900], [0, 300])]) {
    const nav = new LoopNavigator({ coords: LOOP }), lead = new LeadIn(nav);
    lead.update(parked(2000, -3000));
    lead.fail();
    for (const f of fixes(way)) assert.equal(lead.update(f).handover, null);
  }
});

test("reaching a loop's start down its own last road starts the loop instead of finishing it", () => {
  const nav = new LoopNavigator({ coords: LOOP }), lead = new LeadIn(nav);
  lead.update(parked(0, 2000));
  lead.fail();
  let on = false, s = null;
  for (const f of fixes(line([0, 2000], [0, 0], [1500, 0]))) {
    on ||= !!lead.update(f).handover;
    if (on) { s = nav.update(f); assert.equal(s.done, false); assert.ok(s.along < 1600); }
  }
  assert.ok(s.along > 1400, `on the loop at ${s.along}`);
});
