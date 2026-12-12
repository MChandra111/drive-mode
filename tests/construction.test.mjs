// Run with: node --test tests/
import { test } from "node:test";
import assert from "node:assert/strict";
import { constructionNote, STALE_MS } from "../js/construction.js";

const MI = 1609.344, AT = "2026-12-12T10:00:00+00:00", NOW = Date.parse(AT) + 3600000;
const doc = (works) => ({ checkedAt: AT, routes: { a: works } });
const w = (road, from, to) => ({ road, fromM: from * MI, toM: to * MI });
const note = (d, now = NOW) => constructionNote(d, "a", now, () => "Dec 12");

test("names each road once, with whole miles", () => {
  assert.equal(note(doc([w("FM 1827", 25.2, 26.4), w("FM 2933", 34.1, 35.9), w("FM 2933", 39.6, 39.7)])),
    "Construction reported on FM 1827 (miles 25–27) and FM 2933 (miles 34–36 and 39–40), as of Dec 12. Watch for loose gravel and lane closures.");
});
test("miles that touch are one range, and a nameless road still reads", () => {
  assert.match(note(doc([w(null, 1.2, 2.5), w(null, 3.1, 3.5)])), /on part of this drive \(miles 1–4\)/);
});
test("works not listed lately carry the day they last were; a road's newest sighting counts", () => {
  const day = (ms) => new Date(ms).toISOString().slice(5, 10);
  const old = "2026-12-10T10:00:00+00:00";
  const text = constructionNote(doc([{ ...w("FM 1", 1, 2), seenAt: old }, { ...w("FM 2", 4, 5), seenAt: old }, { ...w("FM 2", 4.5, 6), seenAt: AT }]), "a", NOW, day);
  assert.match(text, /FM 1 \(miles 1–2, last listed 12-10\) and FM 2 \(miles 4–6\), as of 12-12\./);
});
test("says nothing without works, without data, or when the data is old", () => {
  assert.equal(note(doc([])), null);
  assert.equal(note(null), null);
  assert.equal(constructionNote(doc([w("X", 1, 2)]), "other", NOW, String), null);
  assert.equal(note(doc([w("X", 1, 2)]), Date.parse(AT) + STALE_MS + 1), null);
});
