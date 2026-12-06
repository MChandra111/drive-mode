// Run with: node --test tests/
import { test } from "node:test";
import assert from "node:assert/strict";
import * as G from "../js/geo.js";
import * as RT from "../js/ratings.js";

// A synthetic route: 3 km straight on Farm Rd, 3 km wiggly on FM 455 (two turns),
// three short streets in a row (a subdivision), then 2 km straight on Oak Ln.
const S = [-97.12, 33.5];
const dLng = 1 / (111320 * Math.cos((S[1] * Math.PI) / 180)), dLat = 1 / 110574;
const xy = (x, y) => [S[0] + x * dLng, S[1] + y * dLat];
const coords = [];
for (let x = 0; x <= 3000; x += 50) coords.push(xy(x, 0));
for (let x = 3010; x <= 6000; x += 10) coords.push(xy(x, 60 * Math.sin((2 * Math.PI * x) / 400)));
for (let x = 6050; x <= 10000; x += 50) coords.push(xy(x, 0));
const cum = G.cumulative(coords);
const at = (x) => { // metres along the route where it reaches x metres east
  let i = coords.findIndex((p) => p[0] >= xy(x, 0)[0]);
  return Math.round(cum[i]);
};
const route = {
  coords, lengthM: Math.round(cum.at(-1)),
  instructions: [
    { d: 0, street: "Farm Rd" },
    { d: at(3000), street: "W FM 455", roads: ["FM-455"] },
    { d: at(4500), street: "Main St", roads: ["FM-455"] }, // same road, new name: merged
    { d: at(6000), street: "Summit Dr" },
    { d: at(6500), street: "Knollridge Dr" },
    { d: at(7200), street: "Woodglen Dr" },
    { d: at(7600), street: "Woodland Dr" },
    { d: at(8000), street: "Oak Ln" },
  ],
};

test("normRoad matches the Python rule", () => {
  assert.equal(RT.normRoad("W FM 455"), "FM 455");
  assert.equal(RT.normRoad("FM-455"), "FM 455");
  assert.equal(RT.normRoad("fm 455 e"), "FM 455");
  assert.equal(RT.normRoad("N Main"), "N MAIN");
});

test("routeSections merges a road, groups short streets, drops short bits", () => {
  const secs = RT.routeSections(route);
  assert.deepEqual(secs.map((s) => s.road), ["Farm Rd", "FM 455", "Summit Dr, Knollridge Dr, Woodglen Dr, …", "Oak Ln"]);
  const fm = secs[1];
  assert.equal(fm.fromM, at(3000));
  assert.equal(fm.toM, at(6000));
  assert.ok(fm.curvy && fm.degPerMi > 100, `FM 455 ${fm.degPerMi} deg/mi`);
  assert.ok(!secs[0].curvy && secs[0].degPerMi < 5, `Farm Rd ${secs[0].degPerMi} deg/mi`);
  assert.equal(secs[3].toM, route.lengthM);
  // only the longest when there are too many
  assert.deepEqual(RT.routeSections(route, { max: 2 }).map((s) => s.road), ["Farm Rd", "FM 455"]);
  // a route with no turn list has nothing to rate
  assert.deepEqual(RT.routeSections({ coords, instructions: [] }), []);
});

test("sectionCoords has exact ends", () => {
  const c = RT.sectionCoords(coords, 1000, 2000);
  assert.ok(Math.abs(G.haversine(c[0], xy(1000, 0))) < 5);
  assert.ok(Math.abs(G.haversine(c.at(-1), xy(2000, 0))) < 5);
  assert.ok(c.every((p) => p.every((v) => Math.round(v * 1e5) / 1e5 === v)));
});

test("ratings: make, replace, remove, export", () => {
  const loop = { id: "loop-test", buildKey: "aaa111" };
  const sec = RT.routeSections(route)[1];
  const r = RT.makeRating({ loop, section: sec, score: 5, why: "  climbs ", tags: ["hills"], date: "2026-12-14" });
  assert.deepEqual(r, { date: "2026-12-14", route: "loop-test", fromM: sec.fromM, toM: sec.toM, buildKey: "aaa111", road: "FM 455", score: 5, why: "climbs", tags: ["hills"] });
  const stretch = RT.makeRating({ loop: { id: "stretch-x", kind: "stretch", rev: true }, section: sec, score: 2, date: "2026-12-14" });
  assert.equal(stretch.direction, "rev");
  assert.equal(stretch.buildKey, null);
  let list = RT.upsert([], r);
  list = RT.upsert(list, { ...r, score: 4 });
  assert.equal(list.length, 1);
  assert.equal(list[0].score, 4);
  list = RT.upsert(list, stretch);
  assert.equal(list.length, 2);
  assert.equal(RT.removeRating(list, r).length, 1);
  const doc = RT.exportDoc(list, new Date("2026-12-14T20:00:00Z"));
  assert.equal(doc.kind, "drive-mode-ratings");
  assert.equal(doc.version, 1);
  assert.equal(RT.exportName(new Date(2026, 11, 14, 20)), "drive-mode-ratings-2026-12-14.json");
  assert.ok(RT.SCORES.every((s) => s.score >= 1 && s.score <= 5));
  assert.ok(RT.REASONS.every((o) => /^[a-z0-9]+(-[a-z0-9]+)*$/.test(o.tag)));
});
