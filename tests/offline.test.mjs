// Run with: node --test tests/
// js/offline.js bookkeeping with in-memory stand-ins for localStorage and the Cache API.
import { test, beforeEach } from "node:test";
import assert from "node:assert/strict";

const mem = new Map();
globalThis.localStorage = { getItem: (k) => (mem.has(k) ? mem.get(k) : null), setItem: (k, v) => mem.set(k, String(v)), removeItem: (k) => mem.delete(k) };
const stores = new Map();
globalThis.caches = {
  async open(name) {
    if (!stores.has(name)) stores.set(name, new Map());
    const m = stores.get(name);
    return { delete: async (k) => m.delete(k), put: async (k, v) => m.set(k, v), match: async (k) => m.get(k) };
  },
  delete: async (name) => stores.delete(name),
};
const OFF = await import("../js/offline.js");

const KEY0 = "https://t/planet/0/0/0.pbf";
const key = (t) => `https://t/planet/${t}.pbf`;
async function seed(id, tiles, usedAt = Date.now(), files = [`https://app/data/routes/${id}.json`]) {
  const meta = JSON.parse(mem.get("dm-offline") || "{}");
  meta[id] = { savedAt: usedAt, usedAt, want: Object.keys(tiles).length, tiles, files, key0: KEY0 };
  meta._assets = 500;
  mem.set("dm-offline", JSON.stringify(meta));
  const c = await caches.open(OFF.SAVED);
  for (const t of Object.keys(tiles)) await c.put(key(t), "tile");
  for (const f of files) await c.put(f, "file");
}

beforeEach(() => { mem.clear(); stores.clear(); });

test("status and summary count shared tiles once", async () => {
  await seed("a", { "14/1/1": 100, "14/1/2": 200 });
  await seed("b", { "14/1/2": 200, "14/1/3": 50 });
  assert.deepEqual(OFF.status("a"), { complete: true, count: 2, want: 2, bytes: 300, usedAt: OFF.status("a").usedAt });
  assert.equal(OFF.status("zzz"), null);
  assert.deepEqual(OFF.summary(), { drives: 2, bytes: 350 + 500 });
});

test("remove keeps tiles another saved drive still uses", async () => {
  await seed("a", { "14/1/1": 100, "14/1/2": 200 });
  await seed("b", { "14/1/2": 200, "14/1/3": 50 });
  await OFF.remove("a");
  const c = stores.get(OFF.SAVED);
  assert.equal(c.has(key("14/1/1")), false);
  assert.equal(c.has(key("14/1/2")), true);
  assert.equal(c.has("https://app/data/routes/a.json"), false);
  assert.equal(OFF.status("a"), null);
  // Removing the last drive drops the whole cache, shared style and fonts too.
  await OFF.remove("b");
  assert.equal(stores.has(OFF.SAVED), false);
  assert.deepEqual(OFF.summary(), { drives: 0, bytes: 0 });
});

test("expire removes drives not opened for 30 days; touch keeps one", async () => {
  const day = 864e5, now = Date.now();
  await seed("old", { "14/1/1": 1 }, now - 31 * day);
  await seed("new", { "14/1/2": 1 }, now - 2 * day);
  await seed("touched", { "14/1/3": 1 }, now - 40 * day);
  OFF.touch("touched");
  assert.equal(await OFF.expire(now), 1);
  assert.equal(OFF.status("old"), null);
  assert.ok(OFF.status("new"));
  assert.ok(OFF.status("touched"));
});

test("a partial save shows as not complete", async () => {
  await seed("p", { "14/1/1": 1 });
  const meta = JSON.parse(mem.get("dm-offline"));
  meta.p.want = 5;
  mem.set("dm-offline", JSON.stringify(meta));
  assert.equal(OFF.status("p").complete, false);
  assert.ok(OFF.bytesLeft("p", [[-97, 34], [-96.9, 34]]) > 0);
});
