// Run with: node --test tests/
import { test } from "node:test";
import assert from "node:assert/strict";
import * as G from "../js/geo.js";
import { LoopNavigator, pitCue } from "../js/nav.js";

// Synthetic loop near Davis, OK: east 5 km, then a 1 km out-and-back spur south,
// then north 3 km, then back west and south to the start.
function makeLoop() {
  const s = [-97.12, 34.50];
  const dLng = 1 / (111320 * Math.cos((34.5 * Math.PI) / 180)); // degrees per metre
  const dLat = 1 / 110574;
  const pts = [];
  const go = (dx, dy, steps) => {
    const [x0, y0] = pts.length ? pts[pts.length - 1] : s;
    if (!pts.length) pts.push(s);
    for (let k = 1; k <= steps; k++) pts.push([x0 + (dx * dLng * k) / steps, y0 + (dy * dLat * k) / steps]);
  };
  go(5000, 0, 50);    // east
  go(0, -1000, 10);   // spur south
  go(0, 1000, 10);    // back north over the same road
  go(0, 3000, 30);    // north
  go(-5000, 0, 50);   // west
  go(0, -3000, 30);   // south to start
  return pts;
}

test("haversine and formatting basics", () => {
  const d = G.haversine([-96.767786, 33.1526481], [-97.1197, 34.5034]);
  assert.ok(d > 150000 && d < 160000, `got ${d}`);
  assert.equal(G.fmtDuration(94), "1 h 34 min");
  assert.equal(G.fmtDuration(45), "45 min");
  assert.equal(G.fmtDuration(120), "2 h");
  assert.equal(G.spokenDistance(800), "half a mile");
  assert.equal(G.spokenDistance(150), "500 feet");
});

test("extractCoords keeps only number pairs in order", () => {
  const fc = { features: [{ geometry: { type: "LineString", coordinates: [[1, 2], [3, 4], ["x", 5]] } }, { geometry: { type: "LineString", coordinates: [[5, 6]] } }] };
  assert.deepEqual(G.extractCoords(fc), [[1, 2], [3, 4], [5, 6]]);
});

test("exact Google Maps link has start + 8 pins as lat,lng", () => {
  const coords = makeLoop();
  const url = G.exactMapsUrl(coords[0], coords);
  const wp = decodeURIComponent(url.split("waypoints=")[1].split("&")[0]).split("|");
  assert.equal(wp.length, 9);
  assert.match(wp[0], /^34\.50000,-97\.12000$/);
  assert.ok(url.includes("destination=34.50000,-97.12000"));
});

test("GPX escapes the name and writes 6-decimal points", () => {
  const gpx = G.buildGpx(`Tom & Jerry's <loop>`, [[-97.1, 34.5]]);
  assert.ok(gpx.includes("<name>Tom &amp; Jerry&apos;s &lt;loop&gt;</name>"));
  assert.ok(gpx.includes('<trkpt lat="34.500000" lon="-97.100000"/>'));
});

// Drive the loop with simulated fixes every 20 m, with GPS heading.
function drive(nav, coords, { noise = 0, from = 0, to = Infinity } = {}) {
  const cum = G.cumulative(coords);
  const total = cum[cum.length - 1];
  const states = [];
  for (let d = from; d <= Math.min(total, to); d += 20) {
    const p = G.pointAt(coords, cum, d);
    const q = G.pointAt(coords, cum, Math.min(total, d + 5));
    const h = G.bearing(p, q);
    const n = noise * 0.00001;
    states.push(nav.update({ lng: p[0] + n, lat: p[1] - n, accuracy: 10, speed: 20, heading: h }));
  }
  return { states, total };
}

test("progress increases monotonically through the out-and-back spur", () => {
  const coords = makeLoop();
  const nav = new LoopNavigator({ coords, timeS: 1800 });
  const { states, total } = drive(nav, coords, { noise: 1 });
  let last = -1;
  for (const s of states) {
    assert.ok(s.onLine, "should stay on the line");
    assert.ok(s.along >= last - 5, `progress went backwards: ${last} -> ${s.along}`);
    last = s.along;
  }
  assert.ok(states.at(-1).done, "loop should finish");
  assert.ok(Math.abs(states.at(-1).remaining) < 80);
  assert.ok(Math.abs(total - 18000) < 50, `total ${total}`);
});

test("first fix at the shared start/end point locks to the beginning", () => {
  const coords = makeLoop();
  const nav = new LoopNavigator({ coords });
  const s = nav.update({ lng: coords[0][0], lat: coords[0][1], accuracy: 10, speed: 0, heading: null });
  assert.ok(s.locked);
  assert.ok(s.along < 50, `locked at ${s.along}`);
  assert.ok(!s.done);
});

test("leaving the route flags off-route and points back to the loop ahead", () => {
  const coords = makeLoop();
  const nav = new LoopNavigator({ coords });
  drive(nav, coords, { to: 2000 });
  // Drive 400 m north, away from the eastbound road.
  const cum = G.cumulative(coords);
  const base = G.pointAt(coords, cum, 2000);
  let s;
  for (let k = 1; k <= 8; k++) s = nav.update({ lng: base[0], lat: base[1] + k * 0.0005, accuracy: 10, speed: 15, heading: 0 });
  assert.ok(s.offRoute, "should be off route");
  assert.ok(s.rejoin && s.rejoin.dist > 300, "should give a rejoin target");
  assert.ok(["S", "SE", "SW"].includes(G.compass(s.rejoin.bearing)), `rejoin bearing ${s.rejoin.bearing}`);
  // Come back to the road: back on route.
  s = nav.update({ lng: base[0], lat: base[1], accuracy: 10, speed: 15, heading: 90 });
  assert.ok(!s.offRoute && s.onLine);
});

test("turn cues: far cue once, near cue once, in order", () => {
  const coords = makeLoop();
  const instructions = [{ d: 5000, msg: "Turn right onto FM 7", maneuver: "TURN_RIGHT" }];
  const nav = new LoopNavigator({ coords, instructions });
  const { states } = drive(nav, coords, { to: 5100 });
  const said = states.map((s) => s.announce).filter(Boolean);
  assert.deepEqual(said, ["In half a mile, turn right onto FM 7", "Turn right onto FM 7"]);
});

test("isDark follows the sun in North Texas (Dallas, CST = UTC-6)", () => {
  const dal = [-96.8, 32.8];
  const at = (iso) => G.isDark(new Date(iso), ...dal);
  // June: sunset ~8:38 pm CDT (01:38 UTC), sunrise ~6:16 am CDT (11:16 UTC)
  assert.equal(at("2026-06-21T23:00:00Z"), false); // 6 pm CDT, still bright
  assert.equal(at("2026-06-22T02:30:00Z"), true); // 9:30 pm CDT
  assert.equal(at("2026-06-22T12:00:00Z"), false); // 7 am CDT
  // December: sunset ~5:22 pm CST (23:22 UTC), sunrise ~7:25 am CST (13:25 UTC)
  assert.equal(at("2026-12-05T18:00:00Z"), false); // noon CST
  assert.equal(at("2026-12-05T23:45:00Z"), true); // 5:45 pm CST
  assert.equal(at("2026-12-06T13:00:00Z"), true); // 7 am CST, before sunrise
  assert.equal(at("2026-12-06T14:30:00Z"), false); // 8:30 am CST
});

test("repeatedMeters merges overlapping out-and-back stretches", () => {
  assert.equal(G.repeatedMeters([]), 0);
  assert.equal(G.repeatedMeters([{ atM: 100, lengthM: 500 }]), 500);
  assert.equal(G.repeatedMeters([{ atM: 0, lengthM: 1000 }, { atM: 400, lengthM: 200 }]), 1000); // inside
  assert.equal(G.repeatedMeters([{ atM: 0, lengthM: 1000 }, { atM: 800, lengthM: 500 }]), 1300); // overlapping
  assert.equal(G.repeatedMeters([{ atM: 5000, lengthM: 300 }, { atM: 0, lengthM: 200 }]), 500); // unordered
});

test("sunTimes: Dallas sunrise/sunset within a few minutes of published times", () => {
  // Dallas, 2026-12-05: sunrise ~7:14 am CST (13:14Z), sunset ~5:21 pm CST (23:21Z).
  // Both fall in the same local calendar day for any timezone from UTC-10 to UTC+0.
  const near = (d, iso, min = 5) => assert.ok(d && Math.abs(d - new Date(iso)) < min * 60000, `${d?.toISOString()} vs ${iso}`);
  const { rise, set } = G.sunTimes(new Date("2026-12-05T18:00:00Z"), -96.8, 32.78);
  near(rise, "2026-12-05T13:14:00Z");
  near(set, "2026-12-05T23:21:00Z");
});

test("restore picks a drive back up where it left off", () => {
  const nav = new LoopNavigator({ coords: makeLoop(), instructions: [] });
  nav.restore({ along: 5500, maxAlong: 5600 });
  const s0 = G.cumulative(nav.coords);
  // A fix right on the route ~5.7 km in should match near there, not at the start of the loop.
  const p = G.pointAt(nav.coords, s0, 5700);
  const st = nav.update({ lng: p[0], lat: p[1], accuracy: 5, speed: 20, heading: null });
  assert.ok(st.locked && st.onLine);
  assert.ok(Math.abs(st.along - 5700) < 50, `along ${st.along}`);
  assert.equal(st.done, false);
  nav.restore({}); // nothing saved -> fresh start
  assert.equal(nav.along, null);
});

test("limitAt finds the posted limit for a spot on the route", () => {
  const L = [[0, 1000, 35], [1000, 5000, 65], [5200, 6000, 45]];
  assert.equal(G.limitAt(L, 0), 35);
  assert.equal(G.limitAt(L, 999), 35);
  assert.equal(G.limitAt(L, 3000), 65);
  assert.equal(G.limitAt(L, 5100), null); // gap: unknown
  assert.equal(G.limitAt(L, 5999), 45);
  assert.equal(G.limitAt(L, 7000), null);
  assert.equal(G.limitAt(undefined, 10), null);
  assert.equal(G.limitAt(L, null), null);
});

test("pit stops get one spoken heads-up about a mile before, after any turn cue", () => {
  const coords = makeLoop();
  const cum = G.cumulative(coords);
  const pitStops = [
    { kind: "gas", name: "Valero", town: "Davis", atM: 4000, gapM: 72000 },
    { kind: "food", name: "Davis Diner", town: "Davis", atM: 9000 },
  ];
  const nav = new LoopNavigator({ coords, instructions: [{ d: 3000, msg: "Turn left", maneuver: "TURN_LEFT" }], pitStops });
  const said = [];
  for (let m = 0; m <= 12000; m += 100) {
    const p = G.pointAt(coords, cum, m);
    const st = nav.update({ lng: p[0], lat: p[1], accuracy: 5, speed: 20, heading: null });
    if (st.announce) said.push([m, st.announce]);
  }
  const pits = said.filter(([, a]) => /gas|Food/.test(a));
  assert.equal(pits.length, 2);
  assert.match(pits[0][1], /^Last gas for 45 miles is in .*: Valero in Davis\.$/);
  assert.ok(pits[0][0] >= 4000 - 1600 && pits[0][0] < 4000);
  assert.match(pits[1][1], /^Food stop about halfway, in .*: Davis Diner\.$/); // town already in the name
  assert.ok(said.some(([, a]) => a === "Turn left"));
  assert.equal(pitCue({ kind: "food", name: "Joe's", town: "" }, 1600), "Food stop about halfway, in 1 mile: Joe's.");
});
