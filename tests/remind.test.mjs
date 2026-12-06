// "Rate your last drive" reminders (js/ratings.js). Run with: node --test tests/
import { test } from "node:test";
import assert from "node:assert/strict";
import * as RT from "../js/ratings.js";

const H = 3600 * 1000, DAY = 24 * H;
const now = new Date(2026, 11, 6, 18, 0).getTime();
const kinds = { "loop-a": false, "loop-b": false, "stretch-c": true };
const isStretch = (id) => (id in kinds ? kinds[id] : null);
const rating = (route, date, direction) => ({ route, date, ...(direction ? { direction } : {}), fromM: 0, toM: 2000, score: 4 });

test("addReminder puts the newest first, replaces the same drive, forgets old ones", () => {
  let list = RT.addReminder([], { id: "loop-a", at: now - 9 * DAY }, now - 9 * DAY);
  list = RT.addReminder(list, { id: "loop-b", at: now - 2 * H }, now - 2 * H);
  list = RT.addReminder(list, { id: "stretch-c", rev: true, at: now - H }, now - H);
  list = RT.addReminder(list, { id: "loop-b", at: now }, now);
  assert.deepEqual(list.map((d) => d.id), ["loop-b", "stretch-c"]); // loop-a was over a week old
  assert.equal(list[0].at, now);
  assert.equal(list[1].rev, true);
});

test("addReminder keeps at most five", () => {
  let list = [];
  for (let i = 0; i < 8; i++) list = RT.addReminder(list, { id: `loop-${i}`, at: now + i }, now + i);
  assert.equal(list.length, 5);
  assert.equal(list[0].id, "loop-7");
});

test("pickReminder shows the newest unrated drive", () => {
  const list = [{ id: "loop-b", rev: false, at: now - H }, { id: "loop-a", rev: false, at: now - DAY }];
  assert.equal(RT.pickReminder(list, [], isStretch, now).id, "loop-b");
  // Rating any road of loop-b that day clears it, so the older drive comes up.
  assert.equal(RT.pickReminder(list, [rating("loop-b", "2026-12-06")], isStretch, now).id, "loop-a");
  // A rating from an earlier drive of the same loop doesn't count.
  assert.equal(RT.pickReminder(list, [rating("loop-b", "2026-11-20")], isStretch, now).id, "loop-b");
});

test("pickReminder skips old reminders and drives that are gone", () => {
  assert.equal(RT.pickReminder([{ id: "loop-a", at: now - 8 * DAY }], [], isStretch, now), null);
  assert.equal(RT.pickReminder([{ id: "loop-gone", at: now - H }], [], isStretch, now), null);
});

test("a stretch is rated per direction", () => {
  const list = [{ id: "stretch-c", rev: true, at: now - H }];
  assert.equal(RT.pickReminder(list, [rating("stretch-c", "2026-12-06", "fwd")], isStretch, now).id, "stretch-c");
  assert.equal(RT.pickReminder(list, [rating("stretch-c", "2026-12-06", "rev")], isStretch, now), null);
});

test("Not now drops that drive and older ones; clearReminder drops only that drive", () => {
  const list = [{ id: "loop-b", rev: false, at: now - H }, { id: "stretch-c", rev: true, at: now - 2 * H }, { id: "loop-a", rev: false, at: now - DAY }];
  assert.deepEqual(RT.dismissReminder(list, { id: "stretch-c", rev: true }).map((d) => d.id), ["loop-b"]);
  assert.deepEqual(RT.dismissReminder(list, { id: "stretch-c", rev: false }), list); // other direction: not in the list
  assert.deepEqual(RT.clearReminder(list, { id: "loop-b" }).map((d) => d.id), ["stretch-c", "loop-a"]);
});
