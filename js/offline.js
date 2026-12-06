// "Save for offline": keeps one drive's route files and the map along it on this phone.
// Saved files live in their own cache (SAVED), which sw.js reads when the network can't answer.
// The everyday tile cache (dm-tiles) is trimmed by sw.js; this one only shrinks when a drive is removed.
// What each drive saved is listed in localStorage "dm-offline":
//   { [loopId]: { savedAt, usedAt, want, tiles: { "z/x/y": bytes }, files: [url], key0 } , _assets: bytes }
import * as T from "./tiles.js";

export const SAVED = "dm-saved";
const TILES = "dm-tiles";
const META = "dm-offline";
export const KEEP_DAYS = 30; // a saved drive goes away this long after it was last opened
const PARALLEL = 4; // OpenFreeMap: at most 4 downloads at once

const readMeta = () => { try { return JSON.parse(localStorage.getItem(META) || "{}"); } catch { return {}; } };
const writeMeta = (m) => { try { localStorage.setItem(META, JSON.stringify(m)); } catch {} };
const drives = (m) => Object.keys(m).filter((k) => !k.startsWith("_"));
const sum = (o) => Object.values(o || {}).reduce((a, b) => a + b, 0);
export const supported = () => typeof caches !== "undefined" && typeof localStorage !== "undefined";

// null when nothing is saved; otherwise how far it got.
export function status(id) {
  const d = readMeta()[id];
  if (!d) return null;
  const count = Object.keys(d.tiles).length;
  return { complete: count >= d.want, count, want: d.want, bytes: sum(d.tiles), usedAt: d.usedAt };
}

// "Saved maps: N drives, X MB" (tiles shared by two drives counted once).
export function summary() {
  const m = readMeta();
  const seen = {};
  for (const id of drives(m)) Object.assign(seen, m[id].tiles);
  const ids = drives(m);
  return { drives: ids.length, bytes: ids.length ? sum(seen) + (m._assets || 0) : 0 };
}

export function touch(id) {
  const m = readMeta();
  if (m[id]) { m[id].usedAt = Date.now(); writeMeta(m); }
}

export const estimate = (coords) => {
  const { tiles } = T.planTiles(coords);
  return { tiles: tiles.length, bytes: T.estimateBytes(tiles) };
};

// Bytes not yet saved for this drive, from the estimate.
export function bytesLeft(id, coords) {
  const d = readMeta()[id];
  const { tiles } = T.planTiles(coords);
  return T.estimateBytes(d ? tiles.filter((t) => !(t in d.tiles)) : tiles);
}

async function putFetched(cache, url, key = url, signal) {
  const res = await fetch(url, { cache: "no-store", signal }); // no-store: sw.js passes it straight through
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const size = (await res.clone().arrayBuffer()).byteLength;
  await cache.put(key, res);
  return size;
}

// The map style for day and night, its data description, icons and label fonts (shared by all drives).
async function saveAssets(cache, styleUrls, signal) {
  let bytes = 0, tileTemplate = null;
  const extra = new Set();
  for (const url of styleUrls) {
    const res = await fetch(url, { cache: "no-store", signal });
    if (!res.ok) continue;
    const style = await res.clone().json();
    bytes += JSON.stringify(style).length;
    await cache.put(url, res);
    for (const src of Object.values(style.sources || {})) {
      if (src.type !== "vector" || !src.url) continue;
      const tj = await (await fetch(src.url, { cache: "no-store", signal })).json();
      await cache.put(src.url, new Response(JSON.stringify(tj), { headers: { "Content-Type": "application/json" } }));
      tileTemplate ??= tj.tiles[0];
    }
    for (const s of [style.sprite].flat().filter(Boolean)) {
      const base = typeof s === "string" ? s : s.url;
      for (const v of ["", "@2x"]) for (const ext of [".json", ".png"]) extra.add(`${base}${v}${ext}`);
    }
    const stacks = new Set();
    for (const l of style.layers || []) { const f = l.layout?.["text-font"]; if (Array.isArray(f) && f.every((x) => typeof x === "string")) stacks.add(f.join(",")); }
    if (style.glyphs) for (const st of stacks) extra.add(style.glyphs.replace("{fontstack}", st).replace("{range}", "0-255"));
  }
  for (const url of extra) { try { bytes += await putFetched(cache, url, url, signal); } catch (e) { if (e.name === "AbortError") throw e; } }
  if (!tileTemplate) throw new Error("no map data source");
  return { bytes, tileTemplate };
}

// Save (or finish saving) one drive. files: absolute URLs of its route files (and loops.json).
// onProgress({ done, total, bytes }). Cancel with signal. Resolves to status(id).
export async function save(id, coords, files, styleUrls, { onProgress = () => {}, signal } = {}) {
  const cache = await caches.open(SAVED);
  const tilesCache = await caches.open(TILES);
  const m = readMeta();
  const { bytes: assetBytes, tileTemplate } = await saveAssets(cache, styleUrls, signal);
  for (const f of files) await putFetched(cache, f, f, signal);
  const { tiles } = T.planTiles(coords);
  const key0 = T.savedTileKey(T.tileUrl(tileTemplate, "0/0/0")); // how saved tiles are named, for remove()
  const d = (m[id] ??= { savedAt: Date.now(), tiles: {} });
  Object.assign(d, { usedAt: Date.now(), want: tiles.length, files, key0 });
  m._assets = Math.max(m._assets || 0, assetBytes);
  // Tiles another saved drive already has don't need downloading again.
  const elsewhere = {};
  for (const o of drives(m)) if (o !== id) Object.assign(elsewhere, m[o].tiles);
  const todo = [];
  for (const t of tiles) {
    if (t in d.tiles) continue;
    if (t in elsewhere) d.tiles[t] = elsewhere[t];
    else todo.push(t);
  }
  writeMeta(m);
  const total = tiles.length;
  const report = () => onProgress({ done: Object.keys(d.tiles).length, total, bytes: sum(d.tiles) });
  report();
  let failed = 0, sinceWrite = 0;
  const worker = async () => {
    while (todo.length && !signal?.aborted) {
      const t = todo.shift();
      const url = T.tileUrl(tileTemplate, t);
      const key = T.savedTileKey(url);
      try {
        // Seen on the map online already? Move it over instead of downloading it again.
        const seen = await tilesCache.match(url);
        let size;
        if (seen) { size = (await seen.clone().arrayBuffer()).byteLength; await cache.put(key, seen); tilesCache.delete(url); }
        else size = await putFetched(cache, url, key, signal);
        d.tiles[t] = size;
        if (++sinceWrite >= 25) { sinceWrite = 0; patch(id, d); }
      } catch (e) {
        if (e.name === "AbortError") break;
        failed++;
      }
      report();
    }
  };
  await Promise.all(Array.from({ length: PARALLEL }, worker));
  patch(id, d);
  if (signal?.aborted) throw new DOMException("Cancelled", "AbortError");
  return { ...status(id), failed };
}

// Write one drive's entry without losing changes made to others meanwhile.
function patch(id, d) { const m = readMeta(); m[id] = d; writeMeta(m); }

export async function remove(id) {
  const m = readMeta();
  const d = m[id];
  if (!d) return;
  delete m[id];
  if (!drives(m).length) return removeAll();
  writeMeta(m);
  const cache = await caches.open(SAVED);
  const keep = new Set(drives(m).flatMap((o) => Object.keys(m[o].tiles)));
  const keepFiles = new Set(drives(m).flatMap((o) => m[o].files || []));
  await Promise.all([
    ...Object.keys(d.tiles).filter((t) => !keep.has(t)).map((t) => cache.delete(d.key0.replace(/0\/0\/0(\.\w+)$/, `${t}$1`))),
    ...(d.files || []).filter((f) => !keepFiles.has(f)).map((f) => cache.delete(f)),
  ]);
}

export async function removeAll() {
  try { localStorage.removeItem(META); } catch {}
  if (typeof caches !== "undefined") await caches.delete(SAVED);
}

// Drop drives not opened for KEEP_DAYS. Returns how many went.
export async function expire(now = Date.now()) {
  const m = readMeta();
  const old = drives(m).filter((id) => now - (m[id].usedAt || m[id].savedAt || 0) > KEEP_DAYS * 864e5);
  for (const id of old) await remove(id);
  return old.length;
}
