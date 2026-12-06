// Run with: node --test tests/
import { test } from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import * as T from "../js/tiles.js";

const route = (id) => JSON.parse(fs.readFileSync(new URL(`../data/routes/${id}.json`, import.meta.url), "utf8")).coords;
const zoomOf = (t) => +t.split("/")[0];

test("tileXY matches the standard slippy-map numbers", () => {
  assert.deepEqual(T.tileXY(0, 0, 0), [0, 0]);
  assert.deepEqual(T.tileXY(0, 0, 1), [1, 1]);
  assert.deepEqual(T.tileXY(-97.1197, 34.5034, 14), [3771, 6517]); // Davis, OK
  assert.deepEqual(T.tileXY(180, -90, 2), [3, 3]); // clamped at the edges
});

test("bboxTiles covers the box", () => {
  assert.deepEqual(T.bboxTiles([-0.1, -0.1, 0.1, 0.1], 1).sort(), ["1/0/0", "1/0/1", "1/1/0", "1/1/1"]);
  assert.equal(T.bboxTiles([-97.13, 34.5, -97.12, 34.51], 14).length >= 1, true);
});

test("densify keeps points no further apart than the step", () => {
  const pts = T.densify([[-97, 34], [-97, 34.01]], 100); // ~1.1 km
  assert.equal(pts.length, 13);
  assert.deepEqual(pts[0], [-97, 34]);
  assert.deepEqual(pts.at(-1), [-97, 34.01]);
});

test("corridor reaches about a kilometre either side, no further", () => {
  const z = 14;
  const line = [[-97.2, 34.5], [-97.1, 34.5]]; // ~9 km east-west
  const tiles = T.corridorTiles(line, z, 1000);
  const ys = new Set(tiles.map((t) => +t.split("/")[2]));
  // A z14 tile is ~2 km tall here, so a 2 km band spans 2 or 3 rows.
  assert.ok(ys.size >= 2 && ys.size <= 3, `rows: ${[...ys]}`);
  const [, y] = T.tileXY(-97.15, 34.5, z);
  assert.ok(ys.has(y));
  // Wider buffer: more tiles.
  assert.ok(T.corridorTiles(line, z, 5000).length > tiles.length);
});

test("fitZoom picks the zoom the loop page shows, clamped to 6..12", () => {
  assert.equal(T.fitZoom([-97.2, 34.4, -97.0, 34.6]), 9); // ~20 km box
  assert.equal(T.fitZoom([-97.15, 34.45, -97.05, 34.55]), 10); // ~10 km box
  assert.equal(T.fitZoom([-99, 32, -94, 35]), 6);
  assert.equal(T.fitZoom([-97.001, 34.5, -97, 34.501]), 12);
});

test("planTiles: one overview zoom plus the drive zooms, no duplicates", () => {
  const coords = route("stretch-preston");
  const { tiles, overview } = T.planTiles(coords);
  const zooms = new Set(tiles.map(zoomOf));
  assert.deepEqual([...zooms].sort((a, b) => a - b), [overview, ...T.DRIVE_ZOOMS].sort((a, b) => a - b));
  assert.equal(new Set(tiles).size, tiles.length);
  assert.ok(!tiles.some((t) => zoomOf(t) < overview));
});

test("planTiles stays under the download limit by narrowing the z14 corridor", () => {
  const coords = route("loop-talimena");
  const full = T.planTiles(coords);
  const capped = T.planTiles(coords, { maxTiles: 200 });
  assert.ok(full.tiles.length > 200);
  assert.ok(capped.tiles.length <= 200);
  // The road itself is still covered at z14.
  const z14 = new Set(capped.tiles.filter((t) => zoomOf(t) === 14));
  const [x, y] = T.tileXY(...coords[Math.floor(coords.length / 2)], 14);
  assert.ok(z14.has(`14/${x}/${y}`) || capped.tiles.length === 200);
});

test("real drives: short and long ones estimate well under 20 MB", () => {
  for (const id of ["stretch-preston", "loop-arbuckles", "loop-pk-west", "loop-talimena"]) {
    const { tiles } = T.planTiles(route(id));
    const mb = T.estimateBytes(tiles) / 1e6;
    assert.ok(tiles.length <= T.MAX_TILES, id);
    assert.ok(mb > 0.1 && mb < 20, `${id}: ${mb} MB`);
  }
});

test("estimateBytes and fmtSize", () => {
  assert.equal(T.estimateBytes(["14/1/1", "14/1/2", "10/0/0"]), 2 * T.AVG_TILE_BYTES[14] + T.AVG_TILE_BYTES[10]);
  assert.equal(T.fmtSize(400000), "Under 1 MB");
  assert.equal(T.fmtSize(1640000), "About 1.6 MB");
  assert.equal(T.fmtSize(12400000), "About 12 MB");
});

test("savedTileKey drops OpenFreeMap's weekly version, and only that", () => {
  const a = "https://tiles.openfreemap.org/planet/20261122_124456_pt/14/3771/6517.pbf";
  const b = "https://tiles.openfreemap.org/planet/20261129_101010_pt/14/3771/6517.pbf";
  const key = "https://tiles.openfreemap.org/planet/14/3771/6517.pbf";
  assert.equal(T.savedTileKey(a), key);
  assert.equal(T.savedTileKey(b), key);
  assert.equal(T.savedTileKey(key), key);
  const font = "https://tiles.openfreemap.org/fonts/Noto%20Sans%20Regular/0-255.pbf";
  assert.equal(T.savedTileKey(font), font);
  assert.equal(T.tileUrl("https://x/{z}/{x}/{y}.pbf", "14/1/2"), "https://x/14/1/2.pbf");
});

test("sw.js carries the same savedTileKey", () => {
  const sw = fs.readFileSync(new URL("../sw.js", import.meta.url), "utf8");
  const src = T.savedTileKey.toString();
  assert.ok(sw.includes(src.slice(src.indexOf("url.replace"))), "copy the savedTileKey body into sw.js");
});
