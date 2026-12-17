// Run with: node --test tests/
import { test } from "node:test";
import assert from "node:assert/strict";
import * as P from "../js/pick.js";

const NOW = Date.UTC(2026, 11, 6, 18, 0); // noon-ish local
const SUNSET = new Date(NOW + 5 * 3600000); // five hours of light left
const DAY = 24 * 3600000;

const loop = (id, approachMin, loopMin, twisty, extra = {}) => ({ id, approachMin, loopMin, twisty, order: 0, ...extra });
const stretch = (id, a, b, loopMin, backMin, twisty, extra = {}) =>
  ({ id, kind: "stretch", approachMin: a, approachEndMin: b, loopMin, backMin, twisty, order: 0, ...extra });

test("trip time: loops go out and back, stretches use the nearer end and both directions", () => {
  assert.deepEqual(P.tripPlan(loop("a", 30, 60, 3)), { approach: 30, total: 120, rev: false });
  assert.deepEqual(P.tripPlan(stretch("s", 50, 40, 20, 22, 4)), { approach: 40, total: 122, rev: true });
  assert.deepEqual(P.tripPlan(stretch("s", 40, 50, 20, null, 4)), { approach: 40, total: 120, rev: false });
  assert.equal(P.tripPlan(loop("x", null, 60, 3)), null);
});

test("only drives that fit the time", () => {
  const picks = P.rankPicks([loop("short", 20, 40, 2), loop("long", 60, 90, 5)], { now: NOW, budgetMin: 120, sunset: SUNSET });
  assert.deepEqual(picks.map((p) => p.drive.id), ["short"]);
});

test("home before sunset unless night driving is fine", () => {
  const ds = [loop("late", 60, 200, 5), loop("early", 30, 60, 1)];
  const opts = { now: NOW, budgetMin: 400, sunset: SUNSET };
  assert.deepEqual(P.rankPicks(ds, opts).map((p) => p.drive.id), ["early"]);
  const night = P.rankPicks(ds, { ...opts, allowDark: true });
  assert.deepEqual(night.map((p) => p.drive.id), ["late", "early"]);
  assert.equal(night[0].afterDark, true);
  assert.equal(night[1].afterDark, false);
  // After sunset (no sunset left today), nothing unless night driving is fine.
  assert.equal(P.rankPicks(ds, { ...opts, sunset: null }).length, 0);
  assert.equal(P.rankPicks(ds, { ...opts, sunset: null, allowDark: true }).length, 2);
});

test("not driven first, then not driven lately, then Curves", () => {
  const ds = [loop("recent5", 20, 40, 5), loop("old4", 20, 40, 4), loop("new2", 20, 40, 2), loop("new3", 20, 40, 3)];
  const lastDriven = { recent5: NOW - 3 * DAY, old4: NOW - 60 * DAY };
  const picks = P.rankPicks(ds, { now: NOW, budgetMin: 120, sunset: SUNSET, lastDriven });
  assert.deepEqual(picks.map((p) => p.drive.id), ["new3", "new2", "old4", "recent5"]);
  assert.deepEqual(picks.map((p) => p.fresh), [0, 0, 1, 2]);
});

test("ties: least recently driven, then less time getting there", () => {
  const ds = [loop("far", 50, 40, 4), loop("near", 10, 40, 4)];
  assert.deepEqual(P.rankPicks(ds, { now: NOW, budgetMin: 200, sunset: SUNSET }).map((p) => p.drive.id), ["near", "far"]);
  const lastDriven = { near: NOW - 40 * DAY, far: NOW - 90 * DAY };
  assert.deepEqual(P.rankPicks(ds, { now: NOW, budgetMin: 200, sunset: SUNSET, lastDriven }).map((p) => p.drive.id), ["far", "near"]);
});

test("stretches that don't qualify are left out; sunset can be per drive", () => {
  const ds = [stretch("no", 10, 12, 20, 20, 5, { qualifies: false }), stretch("yes", 10, 12, 20, 20, 3)];
  const picks = P.rankPicks(ds, { now: NOW, budgetMin: 120, sunset: (d) => (d.id === "yes" ? SUNSET : null) });
  assert.deepEqual(picks.map((p) => p.drive.id), ["yes"]);
});

test("reason line", () => {
  const fmt = { fmtClock: () => "5:40 PM", fmtDay: () => "Oct 3" };
  const [p] = P.rankPicks([loop("a", 20, 40, 4)], { now: NOW, budgetMin: 120, sunset: SUNSET });
  assert.equal(P.pickReason(p, fmt), "Not driven yet · Curves 4 · home by 5:40 PM");
  const [q] = P.rankPicks([loop("a", 20, 40, 4)], { now: NOW, budgetMin: 120, sunset: null, allowDark: true, lastDriven: { a: NOW - 60 * DAY } });
  assert.equal(P.pickReason(q, fmt), "Last driven Oct 3 · Curves 4 · home by 5:40 PM, after dark");
});

test("day trips: home from the far end, and the drive-length slider doesn't hide them", () => {
  const trip = loop("d", 100, 300, 4, { dayTrip: true, approachEndMin: 170 });
  assert.deepEqual(P.tripPlan(trip), { approach: 100, total: 570, rev: false });
  assert.deepEqual(P.tripPlan(loop("d", 100, 300, 4, { dayTrip: true })), { approach: 100, total: 500, rev: false });
  assert.equal(P.fitsLimits(trip, { loopMax: 60, approachMax: 120 }), true);
  assert.equal(P.fitsLimits(trip, { loopMax: 60, approachMax: 90 }), false); // too far to the start
  assert.equal(P.fitsLimits(loop("l", 100, 300, 4), { loopMax: 60, approachMax: 180 }), false);
  const away = { ...loop("a", 240, 60, 3), area: "Spring, TX" }; // staying there: far from home on purpose
  assert.equal(P.fitsLimits(away, { loopMax: 180, approachMax: 180 }), true);
  assert.equal(P.fitsLimits(away, { loopMax: 180, approachMax: 150 }), false);
  assert.equal(P.fitsLimits({ ...away, area: undefined }, { loopMax: 180, approachMax: 180 }), false);
  assert.equal(P.fitsLimits(loop("l", 100, 300, 4), { loopMax: 180, approachMax: 180 }), true);
  assert.equal(P.fitsLimits(loop("l", 184, 60, 4), { loopMax: 180, approachMax: 180 }), true);
  assert.equal(P.fitsLimits(loop("l", 190, 60, 4), { loopMax: 180, approachMax: 180 }), false);
});
